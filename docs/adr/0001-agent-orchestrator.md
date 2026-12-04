# ADR 0001：用自研 async-generator 编排器替代 LangGraph 运行时

- 状态：已采纳
- 日期：2026-12-04
- 关联：方案 §8（Agent）、P4 里程碑

## 背景

整体方案（`/Users/domeymacm4/.claude/plans/frolicking-purring-quiche.md`）规划用 LangGraph 承载 agent 图、checkpointer 与审批中断。实际实现时评估后改为 `app/agent/graph.py` 中的自研编排器，对外保留同一套拓扑与 SSE 语义：

```
router → intent 工具节点 → synthesize → (approval gate) → finalize
```

## 决策

- `graph.py` 用 async generator 按固定顺序执行节点，节点间通过 `AgentState` 传递数据；每个事件以 `(event, data)` 元组 yield，由 `app/api/routers/chat.py` 转成 SSE 帧。
- 路由是**确定性规则**（`app/agent/router.py`）：意图关键词 + 客户名/时间词实体抽取；LLM 只负责最终答案的组织与叙述，不做意图分类。
- 审批不是 LangGraph `interrupt()`，而是落库 `agent.approvals`（状态 `pending`，24h TTL），run 状态置 `waiting_approval`；审批通过/拒绝由 `POST /api/approvals/{id}/decide` 更新，run 收尾为 `done`/`rejected`。
- 停止依靠进程内 `asyncio.Event`（200ms 轮询）+ 前端 AbortController；客户端断连由生成器 `finally` 里 detach 的 `_mark_stopped(run_id)` 落库 `stopped / client_disconnected`。

## 理由

1. v1 的图是线性的单轮「路由→工具→合成」，无需 LangGraph 的并行分支、子图、循环与持久化状态机；自研约 200 行，行为可读、可测。
2. 所有业务数字来自 SQL 工具，LLM 不参与计算；规则路由让「客户实体 → 权限过滤 → 工具参数」链路完全确定，可写单测（现有 14 个 agent 测试即覆盖路由、权限、审批、空补全）。
3. 会话历史与审批状态已在 `agent.sessions/messages/runs/approvals` 落库，checkpointer 提供的恢复能力在本拓扑下没有额外收益，反而引入 Postgres checkpointer 表与版本耦合。
4. 内网部署依赖越少越好；去掉 `langgraph*` 后镜像更小、升级面更窄。

## 代价与迁移路径

- 多步工作流（如报告子图的「取数→归因→测算→草稿→审批」）目前是 `report` 意图节点内的顺序函数调用，不是独立可恢复的子图。若 P8 需要可中断的多轮工作流或并行工具调用，再引入 LangGraph：保持 `router/tools` 不变，把 `graph.py` 的节点函数包装成 LangGraph 节点即可，SSE 层无需改动。
- `pyproject.toml` 仍保留 LangGraph 依赖仅为后续迁移预留；当前运行时未使用。

## 其他偏差

- **推理模型 token 预算**：本地 `qwen3.8:27b` 会把 `max_tokens` 大量消耗在隐藏 reasoning 上，导致空正文。默认预算提到 2400，报告提到 3200；若仍空正文，`graph.py` 守卫将 run 标为 `failed / empty_completion` 并提示用户重试或拆小问题，不会静默生成空报告或发起审批。
- **自由 SQL**：`run_sql` 仅对 admin/manager 开放，走 `DATABASE_READONLY_URL`（`agent_readonly` 角色）、`SET TRANSACTION READ ONLY`、语句超时、`biz.*` 白名单与 LIMIT 200。
