# Xinqidian AI Operations Platform

鑫企点内部 AI 运营平台：客户 AI 用量看板 + 企业级 RAG + 规则路由 Agent + 人工审批（HITL）。

- 后端：FastAPI · SQLAlchemy 2 (async) · PostgreSQL 16 + pgvector · Redis · arq
- Agent：自研 async generator（router → 工具 → synthesize → 审批闸门），见 [ADR 0001](docs/adr/0001-agent-orchestrator.md)
- 前端：React 19 + Vite + TypeScript + ECharts（`web/`）
- 部署：Docker Compose（`deploy/`）
- 文档入口：[docs/README.md](docs/README.md)；早期原理验证版 MVP 归档在 [`legacy/mvp`](legacy/mvp/README.zh-CN.md)

## 本地开发（macOS）

```bash
brew install postgresql@16 pgvector     # pgvector 需与 PG 16 匹配编译
createdb xinqidian_dev
psql xinqidian_dev -c 'CREATE EXTENSION vector; CREATE EXTENSION pg_trgm; CREATE EXTENSION pgcrypto;'

uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

`GET /api/health` 检视 DB / Redis / LLM / embedding 各组件状态。

### 前端（`web/`）

```bash
cd web
npm install
npm run dev     # http://localhost:5173，/api 代理到 http://localhost:8000
npm run build   # 类型检查 + 产物到 web/dist
```

页面：运营看板（客户切换 / 时间范围 / 堆叠面积图 / KPI / 产品结构 / 额度预警 / CSV 导出）、我的客户、客户对比（最多 5 家）、AI 助手、审批、知识库、运营指标（admin/manager）。本地登录用登录页的「开发登录」，生产走飞书 OAuth。

主题：支持浅色 / 深色模式，默认跟随系统；顶栏（登录页右上角）的太阳 / 月亮按钮可手动切换，偏好保存在浏览器 `localStorage`（键 `xq-theme`）。图表颜色随主题自动调整。

## 登录与权限

- 生产：飞书 OAuth（`GET /api/auth/feishu/login`，需配置 `FEISHU_APP_ID/SECRET`）
- 本地：`POST /api/auth/dev-login {"name":"local","role":"admin"}`（`APP_ENV=production` 时返回 404）
- 会话：httpOnly Cookie `xq_at`（JWT）；`GET /api/me` 查看当前用户与可见客户数
- 权限：`admin` / `manager` 全量；`member` 按 `biz.customer_assignments` 的 FDE/FDE-B/CSM/RM 做行级过滤
- 首个管理员：`uv run python -m scripts.set_user_role --name 张三 --role admin`

## 数据导入（2026-07-17 生产快照）

```bash
uv run python -m scripts.import_dashboard \
  --source ~/Desktop/feishuCLI_claude/xinqidian/03_topics/customer-ai-quota/snapshots/2026-07-17/customer_ai_dashboard_20260717
```

导入完成后脚本输出对账报告（行数、唯一键、total 合计），并写入 `biz.import_runs`。

## 看板接口（P2）

| 端点 | 说明 |
|---|---|
| `GET /api/dashboard/customers` | 客户列表 + 行业字典，支持 `industries_l1/l2`、`search` |
| `GET /api/dashboard/overview?from=&to=` | 全客户合计，返回 dates/series/kpi/peakDay/topProducts |
| `GET /api/dashboard/customers/{name}?from=&to=` | 单客户看板数据（同旧妙搭契约） |
| `GET /api/dashboard/customers/{name}/quota-summary` | C360 配额快照 + burn rate |
| `GET /api/dashboard/compare?names=a,b` | 最多 5 家客户对比 |
| `GET /api/my-customers` | 当前用户名下客户（含角色矩阵与配额严重度） |

所有接口按登录用户做行级过滤；`member` 只能看到 `customer_assignments` 中与自己相关的客户。

> 客户名称在所有 API 响应、SSE、导出与报告草稿中统一替换为拟真假名（如 `深圳星海科技有限公司`）；数值、日期与图表口径不变。路径/查询参数可传假名，服务端会还原为真实名称再查询。详见 [SECURITY.md §10](docs/SECURITY.md#10-客户名称脱敏)。

## 数据推送（ingest，C360 契约）

```bash
curl -X POST http://localhost:8000/api/ingest/quota \
  -H 'Authorization: Bearer $INGEST_TOKEN' -H 'Content-Type: application/json' \
  -d '{"source":"c360","records":[{"recordId":"r1","customerName":"示例客户有限公司","recordDate":"2026-07-20","total":120,"miaoda":80}]}'
```

- `POST /api/ingest/quota`：clean → recordId 去重 → 业务键去重 → upsert（返回与旧看板一致的 stats）
- `POST /api/ingest/quota-summary`：按 recordId upsert 配额快照
- `POST /api/ingest/assignments`：按 recordId upsert 客户角色分配（立即生效到行级权限）
- 未配置 `INGEST_TOKEN` 时本地开放；`APP_ENV=production` 下必须配置

## 知识库 / RAG（P3）

语料来自本地 `xinqidian` 目录（79 份客户全景 + 专题/报告），标题感知切块（400–800 tokens，80 overlap），jieba 分词写 `content_tokens` + `ts_tokens`，bge-m3 向量入 pgvector（HNSW cosine）。

```bash
uv run python -m scripts.index_knowledge              # 全量/增量导入（hash 未变自动跳过，源文件消失则归档）
uv run python -m scripts.index_knowledge --no-embed   # 仅关键词索引，不调用 embedding
uv run python -m scripts.seed_eval_cases              # 生成评测集（100 题：80 客户 + 20 专题）
uv run python -m scripts.eval_rag                     # 跑评测，recall@10 ≥ 0.85 为 PASS
```

| 端点 | 说明 |
|---|---|
| `GET /api/knowledge/search?q=&limit=` | 三路召回（向量 + tsquery 关键词 + trigram 子串）RRF 融合，可选 rerank；按权限过滤 |
| `GET /api/knowledge/documents` | 文档列表（类型/关键词过滤，含切块数） |
| `GET /api/knowledge/stats` | 文档数 / 切块数 / 已向量化数 / 最后索引时间 |
| `POST /api/knowledge/reindex` | admin：补齐缺失向量的切块 |
| `DELETE /api/knowledge/documents/{id}` | admin：硬删除文档及其切块 |

- 可见性：客户级文档只对名下用户可见；`team` 全团队可见；无法归属客户的文档仅 admin/manager 可见。
- embedding 走 OpenAI 兼容 `/v1/embeddings`（默认本地 Ollama bge-m3，1024 维）；不可用时降级为纯关键词检索。
- 前端 `/knowledge` 页：检索结果带来源/章节/路由/分数，文档表带可见性标签。

## 测试

```bash
uv run pytest -q                 # 单元测试
uv run pytest -q -m integration  # 需要本地 PostgreSQL / Redis
```

## AI 助手（P4）

`POST /api/chat` 以 SSE 返回一次 agent 运行，事件序列：

`session` → `step`（`node=router|tool`，`status=start|done`）→ `token`(content\|reasoning) → `citation` → `chart` → `approval_required` → `final` → `done`；异常时 `error`。**没有独立的 `stopped` 事件**：停止/断连通过 `final.status=stopped` 表达，前端在点击停止时本地标记「已停止」。

| 端点 | 说明 |
|---|---|
| `POST /api/chat` | `{message, sessionId?}`；未带 sessionId 时自动建会话并先发 `session` 事件 |
| `POST /api/chat/{run_id}/stop` | 停止当前运行（进程内事件，200ms 轮询生效，实测 <1s） |
| `GET/POST /api/sessions` | 会话列表 / 新建 |
| `GET/DELETE /api/sessions/{id}` | 会话消息历史 / 软删除 |
| `POST /api/feedback` | `{runId, rating: 1\|0\|-1, reason?}` |

- 编排拓扑：`router → 意图工具 → synthesize → 审批闸门`（`app/agent/graph.py`，自研 async generator；见 [ADR 0001](docs/adr/0001-agent-orchestrator.md)）。
- 意图：知识问答、用量分析、额度预警、用量预测、报告生成、客户组合、商机测算、直连数据库；规则路由，实体（客户名/时间范围）抽取出错会走 clarify。
- 所有数字来自 SQL 工具（`biz` 只读），LLM 只负责叙述；回答中的 `[n]` 对应 `citation` 事件，前端可点击。
- 直连数据库：admin/manager 明确说「用 SQL / 直接查数据库 / 数据库里有多少…」或直接贴 `select ...` 时，走 `run_sql`（LLM 只生成 SQL，数字由数据库计算；只读连接 + 表白名单 + 超时 + LIMIT 200，见 [docs/ANALYTICS.md §7](docs/ANALYTICS.md#7-自由-sql-守卫)）。
- 权限：`member` 提问未授权客户会被工具拒绝并返回「不在你的可见范围内」；`run_sql` 仅 admin/manager。
- 停止/断连：客户端断开后由后台任务把 run 落库为 `stopped / client_disconnected`，不会残留 `running`。
- 成本：每个 run 记录 token 与 `cost_cny`（价目表见 `.env` 的 `LLM_PRICE_*`）。
- 前端 `/chat`：会话侧栏、步骤胶囊、思考过程折叠、ECharts 图表、引用列表、审批卡、点赞/点踩。

> 本地 `qwen3.8:27b` 是推理模型，会消耗 token 预算在隐藏推理上；预算由 `LLM_MAX_TOKENS`（默认 2400）与 `LLM_MAX_TOKENS_REPORT`（报告，3200）控制。空正文会显式失败并提示重试，不会生成空报告。

## 报告审批 / HITL（P5）

`report` 意图在生成草稿后创建审批单（幂等键 `report:{run_id}`，24h 过期），run 进入 `waiting_approval`；审批后 run 收尾为 `done`/`rejected`。

| 端点 | 说明 |
|---|---|
| `GET /api/approvals?status=pending` | 审批收件箱（manager/admin 看全部，member 看自己发起） |
| `GET /api/approvals/{id}` | 详情：草稿全文、引用、发起人、过期时间 |
| `POST /api/approvals/{id}/decide` | `{decision: "approved"|"rejected", comment?}`；仅 manager/admin，禁止审批自己的申请（admin 例外） |

- 审计：`approval.create` / `approval.approved` / `approval.rejected` 写入 `agent.audit_logs`。
- 通知：配置 `FEISHU_WEBHOOK_URL` 后审批结果发送飞书群机器人；未配置时 `sendStatus=disabled`（不阻塞审批）。
- 前端 `/approvals`：待办/全部两个视图，草稿预览、引用、审批意见、结果横幅（含通知状态）。

## 分析与预测（P6）

- **用量预测**：按客户×产品日序列做星期调整线性趋势，输出 7/30/90 天点预测 + 80% 区间；数据稀疏/置信度低时回答中显式标注。
- **额度预警**：`forecast_progress / time_progress` 排序，附 burn rate 与剩余额度。
- **商机测算**：L1 存量保盘（服务单 ARR × 续约系数）、L2 配额扩容（`AI 通包 ARR × (forecast/time − 1) × 紧迫度`，按 30% ARR 封顶）、L3 行业 cross-sell；输出保守/中性/激进三档与依据字段。**L3 的行业 SKU 矩阵尚未接入，当前恒为 0 并标注原因**。
- **客户组合红黄绿**：burn ratio ≥1.5 红 / ≥1.2 黄；预测进度 ≥100% 红 / ≥80% 黄；30 天趋势 ≤−50% 红 / ≤−30% 黄；HHI ≥0.6 单产品依赖；主协议 ≤90 天到期红 / ≤180 天黄；90 天无用量标为「未知」。
- 图表以 ECharts option 形式通过 `chart` 事件下发，前端直接渲染。

## 运营指标（P7）

| 端点 | 说明 |
|---|---|
| `GET /api/ops/summary?days=7` | runs / 成功率 / p50 / p95 / tokens / 成本 / 待审批数 |
| `GET /api/ops/quality?days=30` | 点赞率、审批通过率、知识库规模、最近一次评测指标（含分类别） |
| `GET /api/ops/costs?days=30` | 按日成本、按意图、按用户 |

- 前端 `/ops`（仅 admin/manager）：KPI 卡、质量卡、日成本折线、按意图/用户表。
- 准确率分三路展示、不混为一个数：用户点赞/点踩、评测集分数、数据类回答可复算性。
- 数据基准日以 `freshness()` 的 `dataMaxDate` 为准，不依赖系统时间。

## 评测（P7）

```bash
uv run python -m scripts.seed_eval_cases   # 100 题（80 客户 + 20 专题），幂等
uv run python -m scripts.eval_rag          # 混合检索 recall@10 / recall@5 / MRR
```

结果写入 `agent.eval_runs`，`/api/ops/quality` 与 `/ops` 页展示；`recall@10 < 0.85` 时脚本退出码 2，可作为 CI 门禁。当前基线：100 题 recall@10 = 1.000、MRR ≈ 0.98（模板化问题，属乐观基线；后续应补人工问题集）。

## 部署（Docker Compose）

```bash
cp deploy/.env.example deploy/.env      # 填真实值；密码三处保持一致
chmod +x deploy/*.sh deploy/postgres/*.sh
docker compose --env-file deploy/.env up -d --build
```

> `env_file` 只注入容器，不参与 compose 的 `${VAR}` 插值；三个数据库密码与端口必须用 `--env-file deploy/.env` 传入，否则会报 `POSTGRES_PASSWORD required`。

- 服务：`postgres`(pgvector) / `redis` / `api`(uvicorn×2，入口自动迁移+授权) / `worker`(arq 夜间索引) / `web`(nginx+SPA) / `backup`(每日 pg_dump，保留 14 天)。
- 首次空卷执行 `deploy/postgres/init-roles.sh`：装扩展并建 `app_rw` / `agent_readonly`。
- SSE 已在 `deploy/nginx.conf` 关闭缓冲；`/api/chat` 读超时 600s。
- 运维、故障排查、上线清单见 [docs/RUNBOOK.md](docs/RUNBOOK.md)；环境变量与备份恢复见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。
