# Xinqidian AI Operations Platform

鑫企点内部 AI 运营平台：客户 AI 用量看板 + 企业级 RAG + LangGraph Agent + 人工审批（HITL）。

- 后端：FastAPI · SQLAlchemy 2 (async) · PostgreSQL 16 + pgvector · Redis · LangGraph
- 前端：React 19 + Vite + TypeScript + ECharts（`web/`，P2 起填充）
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

## 数据导入（2026-07-17 生产快照）

```bash
uv run python -m scripts.import_dashboard \
  --source ~/Desktop/feishuCLI_claude/xinqidian/03_topics/customer-ai-quota/snapshots/2026-07-17/customer_ai_dashboard_20260717
```

导入完成后脚本输出对账报告（行数、唯一键、total 合计），并写入 `biz.import_runs`。

## 测试

```bash
uv run pytest -q                 # 单元测试
uv run pytest -q -m integration  # 需要本地 PostgreSQL / Redis
```
