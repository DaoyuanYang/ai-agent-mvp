# ADR 0002：引入可替换的 Agent 运行时边界，暂不嵌入 DSH sidecar

- 状态：已采纳（Phase 1）
- 日期：2026-12-06
- 关联：issue #2、[ADR 0001](0001-agent-orchestrator.md)

## 背景

issue #2 提议把写死在 `app/agent/graph.py` 的编排抽成 `AgentRuntime`，并新增 DeepSeek Harness（DSH）sidecar 适配器。评估时核对了当前安装的 DSH `0.2.1-rc.2` 的公开集成面：`dsh --profile sdk` 的 stdio JSON-RPC、`dsh --profile headless --json` 的事件流，以及两者随包文档。

## 决策

1. 先落地运行时边界：`app/agent/runtime.py` 定义 `AgentRuntime` 协议、`RuntimeCapabilities` 与 native 适配器。`NativeRuntime` 只包装现有 `run_turn()`，默认行为不变。
2. `AGENT_RUNTIME` 选择引擎，默认 `native`；未知值回退 native，并通过 `GET /api/agent/runtime` 暴露 `requested / available / capabilities`。
3. 本次不引入 DSH sidecar，也不注册 `dsh` 运行时。issue #2 中的 DSH 验收项留作后续独立决策。

## 理由：DSH 0.2.1-rc.2 的硬约束

- **没有实时 token 流**：SDK 的 `session.event` 转发已落库的 `assistant/message`；headless `--json` 的 `text` 也只在 step 提交时到达，不是逐 token。现有 `token` 帧会退化为整段到达。
- **无法只停一个 run**：SDK 协议没有 cancel / session-close 方法；官方说明客户端只能通过关闭 runtime 进程放弃回合。常驻 sidecar 无法满足「停止 <1s」；每请求 spawn 再杀进程又与多轮/常驻目标冲突。
- **审批无法回传**：SDK 没有 server→client request（文档标注为 dead capability），DSH 自身的 approval/ask 流程接不到平台 `agent.approvals`；一旦让 DSH 调工具，报告审批闸门就会被绕过或卡住。
- **工具与权限面过大**：SDK profile 默认挂载 bash/fs/jobs/skills/sandbox，approval 默认 ask；业务问答不应获得文件/Shell 能力。若经 MCP 暴露平台工具，MCP 调用不带平台用户身份，共享 sidecar 下行级权限无法按用户强制。
- **与确定性路由冲突**：不可妥协约束要求路由、实体、数字不经过 LLM，而 DSH 的 agent loop 由模型选择工具。可行折中是平台先路由/取数、DSH 只做合成；此时 DSH 的工具与 loop 都不参与，适配器退化为「另一个合成后端」，收益有限，却引入 Node 运行时与两套模型配置。
- **部署成本**：Python API 镜像之外还要维护 Node/DSH profile、模型凭据与升级链，镜像和运维面明显扩大。

## 后果

- 新增一层间接调用；native 路径经 `NativeRuntime` 与原有 `run_turn()` 等价，现有 agent 测试改为经由适配器收集事件，保持回归覆盖。
- 未来适配器必须产出同一套 `(event, data)`，并自行负责 run/step/message/usage 落库；`chat.py` 只负责转发与断连落库。
- 停止注册表独立为 `app/agent/cancellation.py`，让 `app/agent/runtime.py` 专指引擎选择，避免「runtime」同时指引擎与取消表。
- 若未来确认要接 DSH，建议先做合成型 spike（平台预取数、DSH 只生成正文），或把 DSH 作为独立模式（明确其工具、权限与 UX），而不是主问答路径的 drop-in runtime。
