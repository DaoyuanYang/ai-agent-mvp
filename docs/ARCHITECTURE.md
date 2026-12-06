# 架构说明

鑫企点 AI 运营平台把「客户用量看板」与「AI 助手」合并在一个 FastAPI 服务、一套 PostgreSQL、一套 React 前端里。本文描述实际运行的组件、数据流与关键边界；决策背景见 [`adr/`](adr/) 与方案文件。

## 1. 组件

| 组件 | 目录 | 职责 |
|---|---|---|
| Web | `web/` | React 19 + Vite 6 + TypeScript；看板、对话、审批、知识库、运营指标 |
| API | `app/` | FastAPI；认证、看板读接口、ingest 写接口、SSE 对话、审批、知识库、运营指标、健康检查 |
| Agent | `app/agent/` | 意图路由、策展工具、流式合成、报告审批闸门 |
| RAG | `app/rag/` | 语料加载、切块、embedding、混合检索、引用 |
| Analytics | `app/analytics/` | 预测、商机测算、客户组合分级、SQL 守卫 |
| Worker | `app/workers/` | arq：每日增量索引知识库 |
| PostgreSQL 16 | `deploy/` `app/migrations/` | `biz`（业务数据，只读）+ `agent`（应用状态）+ pgvector |
| Redis 7 | 配置项 `REDIS_URL` | arq 队列；停止信号冗余；健康检查 |

运行时请求链路：

```
浏览器 ──HTTP──▶ nginx (web 容器)
                   ├── /            → SPA 静态文件
                   └── /api/*       → uvicorn (api 容器, 默认 2 workers)
                                        ├── PostgreSQL (asyncpg)
                                        ├── LLM       (OpenAI 兼容 /v1/chat/completions)
                                        └── Embedding (OpenAI 兼容 /v1/embeddings)
```

nginx 对 `/api/chat` 关闭代理缓冲（`proxy_buffering off`、`proxy_read_timeout 600s`、`X-Accel-Buffering: no`），其余 `/api/` 正常代理。配置见 [`deploy/nginx.conf`](../deploy/nginx.conf)。

## 2. 应用启动

`app/main.py` 的 `create_app()` 注册路由；`lifespan` 只做日志初始化和进程退出时 `dispose_engine()`。

容器入口 `deploy/entrypoint.api.sh` 依次执行：

1. `alembic upgrade head`（迁移表在 `public.alembic_version`）
2. `python -m scripts.grant_readonly`（幂等授予 `agent_readonly` 对 `biz` 的 SELECT；角色不存在则跳过）
3. `uvicorn --workers ${API_WORKERS:-2} --proxy-headers`

本地开发直接 `uv run uvicorn app.main:app --reload`，迁移与授权手工执行。

## 3. 数据库与 schema

单一数据库（默认 `xinqidian_dev` / 部署为 `xinqidian`），三个 schema：

- `biz`：看板业务表，数据来自 C360 采集与生产快照导入；应用只读，写入只经 `/api/ingest/*`。
- `agent`：用户、会话、运行、审批、知识库、评测、审计、通知。
- `public`：扩展（vector / pg_trgm / pgcrypto）与 Alembic 版本表。

表结构详见 [DATA_MODEL.md](DATA_MODEL.md)。

### 数据口径锚点

所有「最近 N 天」「上个月」「未来 30 天」都相对**数据截止日**（`MAX(biz.customer_ai_quota.record_date)`）计算，而不是系统时钟。`app/services/dashboard.py:freshness()` 提供 `dataMaxDate` 与 `syncedAt`。

### 产品口径

图表与 KPI 使用 12 个产品列（`app/services/dashboard.py:SERIES`）。`feishu_project_ai` 入库但不进图表与合计，沿用旧妙搭看板的处理，用于保证新旧数字可比。

## 4. 认证与请求上下文

- 登录：飞书 OAuth 回调或本地 dev-login 后，签发 JWT 写入 httpOnly Cookie `xq_at`（SameSite=Lax，默认 7 天）。
- `get_current_user` 解析 Cookie → `agent.users`；`get_customer_scope` 计算可见客户（admin/manager 返回 `None` 表示全量，member 按 `biz.customer_assignments` 过滤）。
- 每个请求从 PostgreSQL 取用户与 scope，不信任 token 内的角色——角色变更即时生效。

详见 [SECURITY.md](SECURITY.md)。

## 5. 对话链路（SSE）

`POST /api/chat` 在一个请求内完成「落库 → 路由 → 工具 → 合流 → 落库」：

1. 校验/创建会话，插入 `agent.sessions`、`agent.runs`（`status=running`）与用户消息。
2. `StreamingResponse` 先发 `session` 事件；随后打开独立数据库会话，经 `app/agent/runtime.py` 选择的运行时执行 `run_turn()`（默认 `NativeRuntime`，`app/agent/graph.py`）。
3. 每个阶段发 SSE 事件；`final` 携带状态、token 与成本；最后固定发 `done`。
4. 客户端断开时生成器被取消，`finally` 中 detach 的 `_mark_stopped()` 把仍为 `running` 的 run 置为 `stopped / client_disconnected`。
5. 手动停止通过进程内 `asyncio.Event`（`app/agent/cancellation.py`）实现，200ms 轮询窗口；同时写 Redis 键 `xq:stop:{run_id}` 作为未来多实例的冗余。

事件协议见 [API.md §3](API.md#3-sse-事件协议)。

## 6. Agent 拓扑

```
router（规则） ──▶ 意图工具节点 ──▶ synthesize（LLM 流式） ──▶ [report? 审批闸门] ──▶ finalize
```

- 路由与实体抽取完全确定性（`app/agent/router.py`），LLM 不参与分类、不产生数字。
- 工具在 SQL 中计算数字，且强制 scope 过滤（`app/agent/tools.py`）。
- 只有 `report` 意图在正文生成后创建审批单，run 进入 `waiting_approval`。
- 停止、断连、LLM 失败、空正文都有明确的落库状态与前端提示。

细节（意图优先级、工具清单、错误语义、token 预算）见 [AGENT.md](AGENT.md)。

## 7. RAG 链路

```
本地 Markdown 语料 ─loader─▶ LoadedDocument ─chunker─▶ Chunk ─embedding─▶ agent.chunks
                                                                      ├─ HNSW (cosine)
                                                                      └─ GIN (tsvector, jieba)
查询 ─▶ 向量 Top30 ┐
      ─▶ 关键词 Top30 ┤─ RRF(k=60) ─▶ Top30 ─(可选 rerank)─▶ Top N ─权限过滤─▶ 引用
      ─▶ trigram Top30 ┘
```

索引由 `scripts/index_knowledge.py` 手工触发，`worker` 每日 02:17 增量重跑（文件 hash 未变即跳过；语料中消失的文档归档）。检索细节见 [RAG.md](RAG.md)。

## 8. 报告审批

```
chat(report) ─▶ 草稿 ─▶ agent.approvals(pending, 24h) ─┬─ approved ─▶ 飞书通知(可选) ─▶ run=done
                                                        └─ rejected ─▶ run=rejected
```

- 幂等键 `report:{run_id}`；重复创建返回已有单据。
- 审批人：manager/admin；禁止审批自己发起的申请（admin 例外）。
- 每次创建/决定写 `agent.audit_logs` 与 `agent.notifications`（webhook 未配置时状态为 `disabled`）。
- v1 只有「报告发送」一种审批类型，不回写任何业务系统。

## 9. 运营指标

`/api/ops/*` 直接聚合 `runs`、`feedback`、`approvals`、`eval_runs` 与知识库表，不依赖预聚合表：

- `summary`：运行数、状态分布、成功率（done/waiting_approval ÷ 终态）、p50/p95、tokens、成本、待审批数。
- `quality`：点赞率、审批通过率、最近一次评测的总体与分类指标、知识库规模。
- `costs`：按日 / 按意图 / 按用户的成本与运行数。

## 10. 设计取舍（摘要）

| 决策 | 现状 | 说明 |
|---|---|---|
| Agent 运行时 | 自研 async generator，非 LangGraph | [ADR 0001](adr/0001-agent-orchestrator.md) |
| 路由 | 规则优先 | 可测、不会幻觉出客户；LLM 只合成 |
| SQL | 策展工具为主，`run_sql` 仅 admin/manager | 只读角色 + 白名单 + 超时 + LIMIT 200 |
| 停止 | 进程内事件 | 多 worker 需会话粘滞或改 Redis 取消（未实现） |
| 审批恢复 | 数据库状态机，非 checkpoint | 会话与审批均已落库，无需图状态恢复 |
| 知识库 | 本地 Markdown，无飞书在线同步 | v1 语料来自 `xinqidian` 目录 |

## 11. 已知边界

- **多实例停止**：`_cancels` 是进程内字典；`--workers 2` 时若 stop 请求落到另一个 worker，只会写 Redis 键而不会立即中断正在进行的流。生产建议单实例或前置粘滞会话，后续可用 Redis pub/sub 广播取消。
- **SSE 与代理**：任何中间代理（公司网关、负载均衡）都必须关闭响应缓冲，否则 token 会成块到达。
- **LLM 可用性**：LLM 不可用时 run 标记 failed，已取到的工具结果保留在 `run_steps`，但用户看不到完整答案。
- **评估集**：当前为模板化问法，指标偏乐观（见 [EVAL.md](EVAL.md)）。

## 12. 客户名称脱敏边界

```
biz.customers（真实名称）
        │
        ▼
NameMasker（进程内，按当前用户 scope 排序）
        │
        ├─ API 序列化：dashboard / my-customers / me/customers / sessions / approvals / knowledge
        ├─ SSE：step / citation / chart / token / final / approval_required
        ├─ Agent：prompt 输入、工具结果、引用、历史、模型输出、报告草稿
        └─ structlog 处理器：结构化日志字段与异常文本
```

- 真实名称只用于服务端 SQL、路由、权限校验与审计；对外一律是拟真假名。
- 请求参数可以是假名，路由层先用 `NameMasker.unmask_text` 还原为真实名称再查询，因此前端 URL、对比参数与知识库筛选不需要感知映射。
- 假名按“当前用户可见客户在前、其余客户在后”的顺序从合成名称池分配；同一响应/会话内稳定，跨请求也保持稳定，直到可见集合变化。
- 数值、日期、产品结构、图表 option 只做字符串替换，不做数值改写。

详见 [SECURITY.md §10](SECURITY.md#10-客户名称脱敏)。
