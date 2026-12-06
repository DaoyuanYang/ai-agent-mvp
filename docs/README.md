# 文档索引

鑫企点 AI 运营平台（`ai-agent-mvp`）的技术文档。代码是最终事实来源；文档与代码冲突时以代码为准，并请顺手修文档。

## 先读这三篇

| 文档 | 内容 |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | 组件、请求链路、数据流、设计取舍、已知边界 |
| [DATA_MODEL.md](DATA_MODEL.md) | `biz` / `agent` 全部表、枚举、数据来源与口径 |
| [RUNBOOK.md](RUNBOOK.md) | 日常运维、故障排查、上线清单 |

## 按主题

| 文档 | 内容 |
|---|---|
| [API.md](API.md) | 全部 HTTP 端点、参数、响应结构、SSE 事件协议、权限矩阵 |
| [AGENT.md](AGENT.md) | 意图路由、实体/时间抽取、工具清单、prompt、停止与失败语义、token 预算 |
| [ANALYTICS.md](ANALYTICS.md) | 预测算法、额度预警阈值、商机 L1/L2/L3、红黄绿分层、SQL 守卫 |
| [RAG.md](RAG.md) | 语料、切块、embedding、索引、三路召回与 RRF、权限过滤、调参 |
| [EVAL.md](EVAL.md) | 评测集设计、指标、命令、门禁、基线及其局限 |
| [SECURITY.md](SECURITY.md) | 认证、RBAC、行级权限、文档可见性、SQL 安全、审批、审计、已知缺口 |
| [DEPLOYMENT.md](DEPLOYMENT.md) | 环境变量、Compose 服务、首次部署、升级、备份恢复、扩缩容、故障表 |
| [FRONTEND.md](FRONTEND.md) | 路由、页面、API 客户端、SSE 处理、渲染、构建 |
| [adr/0001-agent-orchestrator.md](adr/0001-agent-orchestrator.md) | 为什么用自研 async generator 而不是 LangGraph 运行时 |

## 代码地图（快速定位）

| 想改什么 | 去哪里 |
|---|---|
| 路由/意图关键词 | `app/agent/router.py` |
| 工具与 SQL 口径 | `app/agent/tools.py` |
| 一轮对话的编排 | `app/agent/graph.py` |
| prompt 与回答约束 | `app/agent/prompts.py` |
| 预测/商机/分层 | `app/analytics/` |
| 检索/索引 | `app/rag/` |
| 看板聚合 | `app/services/dashboard.py` |
| 审批状态机 | `app/services/approvals.py` |
| ingest 清洗与去重 | `app/services/ingest.py` |
| 数据库表 | `app/db/models/` + `app/migrations/versions/` |
| 客户名称脱敏 | `app/core/masking.py` + `app/services/masking.py` |
| 页面 | `web/src/pages/` |

## 约定

- 所有业务数字以数据截止日 `dataMaxDate` 为锚点，不依赖系统时间。
- 数字只来自 SQL；LLM 只合成文字。新增能力时保持这条边界。
- 改动检索、切块、embedding 后必须重跑 `scripts.eval_rag`。
- 文档中的接口以 `app/api/routers/` 为准；SSE 事件以 `app/agent/graph.py` 的 `yield` 为准。
