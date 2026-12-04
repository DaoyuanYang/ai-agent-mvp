# Xinqidian AI Operations Platform

鑫企点内部 AI 运营平台：客户 AI 用量看板 + 企业级 RAG + LangGraph Agent + 人工审批（HITL）。

- 后端：FastAPI · SQLAlchemy 2 (async) · PostgreSQL 16 + pgvector · Redis · LangGraph
- 前端：React 19 + Vite + TypeScript + ECharts（`web/`）
- 部署：Docker Compose（`deploy/`）
- 设计文档：见 `docs/`；早期原理验证版 MVP 归档在 [`legacy/mvp`](legacy/mvp/README.zh-CN.md)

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

页面：运营看板（客户切换 / 时间范围 / 堆叠面积图 / KPI / 产品结构 / 额度预警 / CSV 导出）、我的客户、客户对比（最多 5 家）。本地登录用登录页的「开发登录」，生产走飞书 OAuth。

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

## 数据推送（ingest，C360 契约）

```bash
curl -X POST http://localhost:8000/api/ingest/quota \
  -H 'Authorization: Bearer $INGEST_TOKEN' -H 'Content-Type: application/json' \
  -d '{"source":"c360","records":[{"recordId":"r1","customerName":"客户A","recordDate":"2026-07-20","total":120,"miaoda":80}]}'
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
uv run python -m scripts.seed_eval_cases              # 生成评测集 v1（40 客户 + 10 专题）
uv run python -m scripts.eval_rag                     # 跑评测，recall@10 ≥ 0.85 为 PASS
```

| 端点 | 说明 |
|---|---|
| `GET /api/knowledge/search?q=&limit=` | 三路召回（向量 + tsquery 关键词 + trigram 子串）RRF 融合，可选 rerank；按权限过滤 |
| `GET /api/knowledge/documents` | 文档列表（类型/关键词过滤，含切块数） |
| `GET /api/knowledge/stats` | 文档数 / 切块数 / 已向量化数 / 最后索引时间 |
| `POST /api/knowledge/reindex` | admin：补齐缺失向量的切块 |
| `DELETE /api/knowledge/documents/{id}` | admin：软删除文档 |

- 可见性：客户级文档只对名下用户可见；`team` 全团队可见；无法归属客户的文档仅 admin/manager 可见。
- embedding 走 OpenAI 兼容 `/v1/embeddings`（默认本地 Ollama bge-m3，1024 维）；不可用时降级为纯关键词检索。
- 前端 `/knowledge` 页：检索结果带来源/章节/路由/分数，文档表带可见性标签。

## 测试

```bash
uv run pytest -q                 # 单元测试
uv run pytest -q -m integration  # 需要本地 PostgreSQL / Redis
```
