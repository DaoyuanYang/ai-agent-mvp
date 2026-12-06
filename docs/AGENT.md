# Agent 设计

Agent 是「问题 → 确定性路由 → 策展工具 → LLM 合成 → 落库」的一轮会话。实现为 `app/agent/graph.py:run_turn()` 这个 async generator，节点边界与方案里的 LangGraph 拓扑一致，替换驱动即可迁移（见 [ADR 0001](adr/0001-agent-orchestrator.md)）。运行时由 `app/agent/runtime.py` 的 `AgentRuntime` 协议选择，默认的 `NativeRuntime` 原样包装 `run_turn()`（见 [ADR 0002](adr/0002-agent-runtime.md)）。

核心纪律：**路由、实体、数字全部不经过 LLM**。LLM 只做最后一段自然语言合成。

## 0. 可替换的运行时

- `app/agent/runtime.py` 定义 `AgentRuntime` 协议：`run(ctx)` 逐条产出 `(SSE 事件, payload)`，`stop(run_id)` 请求取消；`RuntimeCapabilities` 声明该引擎是否提供流式 token、引用、图表、审批、用量与停止语义。
- `NativeRuntime` 只把现有 `run_turn()` 包了一层，因此默认路径的 SSE 帧、落库与停止行为不变。现有的 agent 端到端测试经由 `NativeRuntime` 收集事件，顺带覆盖适配器。
- `AGENT_RUNTIME` 选择引擎，默认 `native`；未知值回退 native，并打 `agent_runtime_unknown` 警告。
- `GET /api/agent/runtime` 返回 `runtime / requested / default / available / supported / capabilities`，供前端与服务排查使用。
- 当前只注册 `native`。DSH 适配器没有随本期落地，原因见 [ADR 0002](adr/0002-agent-runtime.md)：DSH 0.2.1-rc.2 的 SDK/headless 面没有实时 token 流、没有单 run 取消、也没有把审批回传给平台的通道，且其模型驱动的工具循环与「路由/数字不经过 LLM」冲突。
- 新增运行时必须产出同一套 `(event, data)`，并自行负责 run/step/message/usage 落库；`chat.py` 只做转发与断连落库。

## 1. 一轮请求的生命周期

1. `POST /api/chat` 校验/创建会话，插入 `agent.sessions`、`agent.runs(status=running)` 与用户消息，发 `session` 事件。
2. 加载历史（最近 12 条消息，`AGENT_MAX_HISTORY`）。
3. 计算数据锚点 `anchor = MAX(biz.customer_ai_quota.record_date)`（`get_anchor()`）。
4. `router.route(question, refs, anchor)` → `Route`，发 `step(router, done)` 并写 `run_steps(node=router)`。
5. 按意图顺序调用工具；每次调用写 `run_steps(node=tool)`，产出 `step` 事件；检索命中发 `citation`，图表发 `chart`。
6. 组装 prompt（系统提示 + 路由 + 工具结果 + 引用 + 历史），流式调用 LLM，发 `token`。
7. 报告意图：正文非空 → 建审批单 → 发 `approval_required`，`status=waiting_approval`。
8. `_finish()` 写 `runs` 的耗时/首 token/用量/成本，追加 assistant 消息（`{text,citations,charts,route,status}`），发 `final` 与 `done`。

## 2. 意图与优先级

`classify()` 按下列顺序取第一个命中的意图（`app/agent/router.py`）：

| 优先级 | 意图 | 触发词（任一） | 使用的工具 |
|---|---|---|---|
| 1 | `report` | 报告、写一份、生成一份、草稿、出一份 | 360 + usage(90d,图表) + 额度预警 + rag |
| 2 | `sql` | 直接贴 `select ...`；或含「SQL/查库」；或「数据库/数据表/底表/原始数据」+ 查询动词（查、列出、统计、多少、有哪些、明细、导出、读取、访问）。仅 admin/manager | `run_sql`（LLM 只生成 SQL） |
| 3 | `portfolio` | 红黄绿、分层、风险客户、哪些客户有风险、客户组合、健康度 | `portfolio_health` |
| 4 | `opportunity` | 商机、扩容、增购、cross-sell、升级机会 | `score_opportunity`（最多 3 家） |
| 5 | `knowledge`（定义类） | 含「标准/定义/口径/方法论」且不含「多少/目前/现在/哪些/哪几家/预测/未来」 | `rag_search` |
| 6 | `quota_alerts` | 同时含预测类词（预测/未来/接下来/预计/会超/将超/超用）与额度类词（额度/burn/预警/用完/配额/危险） | `get_quota_alerts` |
| 7 | `forecast` | 预测类词 | `forecast_usage` |
| 8 | `quota_alerts` | 额度类词 | `get_quota_alerts` |
| 9 | `usage_analysis` | 用了多少、用量、消耗、趋势、画、图表、对比、掉了、下降、上涨、涨了、环比、同比、明细、多少 | `query_usage`（+ 条件性 rag） |
| 10 | `customer_360` | 情况、画像、全貌、关键人、联系人、组织、背景、续约、合作历史 | `get_customer_360` + `rag_search` |
| 11 | `knowledge` | 兜底 | `rag_search` |

第 5 条的存在是为了让「额度 burn rate 的判断标准是什么」走知识库，而不是当成实时预警。

`sql` 是显式直连数据库的逃生口，不抢普通业务问题：`谷雨上个月用了多少` 仍走 `usage_analysis`；`数据库为什么没有数据` 仍走 `knowledge`。member 不会命中该意图（`route(..., allow_sql=False)`），即使命中 `run_sql` 也会拒绝。

`usage_analysis` / `customer_360` / `forecast` / `opportunity` 四类**必须有主体**：未匹配到客户且未出现全量词时降级为 `clarify`，直接返回澄清话术（不调 LLM、不产生数字）。

## 3. 实体抽取

### 客户匹配（三遍，`match_customers`）

1. 标准名与别名在问题中的**字面子串**命中，按名字长度倒序（「上海新黄浦」优先于「新黄浦」），最多 5 家。
2. 归一化后（`normalize_customer_name`，去空格/标点/公司后缀）包含匹配，要求归一化名 ≥3 字。
3. jieba 分词后，客户名中的**独特 token**（≥2 字且不在 `GENERIC_NAME_TOKENS`）命中。通用词表覆盖城市、行业后缀与「未来/上个月」等时间词——后者防止「未来 30 天」误命中「芯未来」。

全量词：全部客户、所有客户、整体、全量、哪几家、哪些客户，或正则 `\d+\s*家客户`。

**假名输入**：用户问题里的拟真假名（如 `深圳星海科技有限公司`）会先由 `NameMasker.unmask_text()` 还原为真实名称，再进入上述三遍匹配；真实名称只用于服务端查询，不进入 prompt。

### 时间解析（`parse_timeframe`，锚点 = 数据截止日）

| 说法 | 区间 |
|---|---|
| 上个月 / 上月 | 上一自然月首日 → 上一自然月末日 |
| 本月 / 这个月 | 当前月首日 → anchor |
| 今年 | 当年 1/1 → anchor |
| 最近/近/过去 N 天 | anchor−(N−1) → anchor |
| 未来/接下来/今后 N 天 | anchor+1 → anchor+N（`future=true`） |
| 最近/近/过去 N 个月 | 往前第 N 个自然月首日 → anchor |
| 未来/接下来 N 个月 | anchor+1 → anchor+30N 天 |

未来区间不会用于用量查询（无数据），只用于预测；未写时间时 `usage_analysis` 默认最近 30 天。

### 产品识别（`detect_product`）

先按 12 个图表产品名（最长优先）匹配，再按别名：纪要→智能纪要、多维表格→多维表格 AI、openclaw→飞书 OpenClaw、apaas→飞书 aPaaS、aily→飞书 aily 智能体、文档ai→文档 AI 速览。识别到具体产品时用量只算该列，否则算 12 列合计。

图表意图：问题含「画/图/趋势/曲线」→ `want_chart=true`，工具返回 ECharts line option。

## 4. 工具清单

所有工具都做 scope 过滤：`member` 的 scope 是客户 id 集合，查询一律 `WHERE customer_id IN (...)`；按客户名取数的工具先 `_assert_visible`，不可见抛 `PermissionError`，上层转成工具错误文本而不是 500。

| 工具 | 主要输入 | 输出要点 |
|---|---|---|
| `rag_search` | 问题、可选客户过滤、limit=6 | `results[{title,section,customer,snippet,sourceKey,url,score}]` + `citations` |
| `get_customer_360` | 客户名 | 画像热点字段、角色归属、近 90 天用量、配额快照、联系人/KDM 数、最近 3 张服务单、文档数 |
| `query_usage` | 客户列表/全量、起止、产品、want_chart | 合计、日均、天数、上一同长周期合计与 `changePct`、产品结构、Top10 客户（全量时）、日序列（>45 点降采样为周）、可选图表 |
| `get_quota_alerts` | anchor、limit | 每客户取 aiGeneral/ailySpecial 中较差者，按严重度输出 critical/warning/watch，排序后截断 |
| `forecast_usage` | 客户/全量、horizon_days | 用近 56 天拟合未来 1–180 天，含区间、置信度、方法、basis 与图表 |
| `score_opportunity` | 客户名 | L1/L2/L3 明细、保守/中性/激进三档、输入快照 |
| `portfolio_health` | anchor、limit=30 | 每客户红/黄/绿/未知 + 逐条原因 + burn/预测进度/30 天趋势/HHI/到期天数 |
| `run_sql` | 用户、SQL | 由 `sql` 意图触发；仅 admin/manager；LLM 依据 `app/agent/sql.py` 生成的表/列目录写一条 SELECT/WITH，数字由数据库计算；四层守卫详见 [ANALYTICS.md §7](ANALYTICS.md#7-自由-sql-守卫) |
| `portfolio` 汇总 | — | `rows` 按 红→黄→未知→绿、90 天用量倒序 |

`query_usage` 的同环比不是自然周期：上期 = 问询区间起始日前一天往前推「实际有数据的天数」天。全量时额外给 Top10 客户。

工具结果统一为 JSON-safe dict，既喂给 LLM，也原样存 `agent.run_steps.output`，可复算。

## 5. 合成（prompt 与 token 预算）

`app/agent/prompts.py`：

- `SYSTEM_PROMPT`：只陈述工具/引用里的事实；数字必须来自工具结果；用 `[n]` 标注引用；业务数字必须带数据截止日与口径；预测必须标注「预测」与置信度；300–600 字；不得编造客户、数字与文档。
- `REPORT_SYSTEM_PROMPT`：固定五段（现状 / 用量与趋势 / 风险与原因 / 商机 / 建议），600–1000 字，区分【事实】【推断】【建议】，供审批人复核。
- `INTENT_HINTS`：按意图给合成附加上下文要求。
- `build_messages()`：system + 历史（最多 12 条）+ 用户问题 + 「路由 JSON / 工具结果 JSON / 引用列表 / 数据锚点」。**所有客户名在进入 prompt 前已替换为拟真假名**；system prompt 明确要求模型只使用假名、不得还原真实名称。
- `clarify_answer()`：规则模板，不发 LLM。
- 模型输出会经过 `StreamingMasker` 逐 token 脱敏后再发送 SSE 和落库；报告草稿在创建审批单前同样脱敏。

预算（`app/core/config.py`）：

| 配置 | 默认 | 说明 |
|---|---|---|
| `LLM_MAX_TOKENS` | 2400 | 普通回答上限 |
| `LLM_MAX_TOKENS_REPORT` | 3200 | 报告草稿上限 |
| `AGENT_MAX_HISTORY` | 12 | 带入的历史消息条数 |

推理型模型（如本地 qwen 思考版）可能把预算耗在隐藏推理上，导致正文为空。`graph.py` 的守卫会把这种运行标为 `failed / empty_completion`，返回可读提示，且**不会**生成报告或发起审批。

## 6. 失败与停止语义

| 场景 | run 状态 | SSE | 说明 |
|---|---|---|---|
| 正常完成 | `done` | `final.status=done` | — |
| 报告待审批 | `waiting_approval` | `final.approvalId` | 审批被拒后由审批服务改为 `rejected` |
| 用户点停止 | `stopped` | `final.status=stopped` | 正文保留已生成部分 |
| 客户端断开 | `stopped`（`error_detail=client_disconnected`） | 无（连接已断） | `chat.py` 的 detached `_mark_stopped` 落库 |
| LLM 异常 | `failed`（`error_code=llm_error`） | `error` + `final` | 工具结果保留在 `run_steps` |
| 空正文 | `failed`（`error_detail=empty_completion`） | `error` | 见上 |
| 工具异常 | 不影响终态 | 工具 `step.summary.error` | 单工具失败不终止本轮；`PermissionError` 同理 |
| 澄清 | `done` | `token` + `final` | 不调 LLM，usage 为 0 |

停止的机制：

- 每个 run 在进程内注册一个 `asyncio.Event`（`app/agent/cancellation.py`）。`POST /api/chat/{run_id}/stop` 先确认 run 属于当前用户，然后置位；同时 best-effort 写 Redis `xq:stop:{run_id}`（留给未来多实例）。
- LLM 流用 `_stream_with_stop()` 包装，每 200ms 检查一次取消，因此停止延迟 <1s。
- 工具执行阶段不轮询取消；停止请求会在工具结束后、调用 LLM 前生效。
- **多 worker 限制**：stop 请求落到另一个 worker 时只能写 Redis 键，当前流不会立即中断。生产要么单实例，要么会话粘滞。

## 7. 审计与成本

- 每次运行写 `agent.runs`（状态、意图、模型、延迟、首 token、prompt/completion tokens、`cost_cny`、错误码/详情）。
- 每次路由与工具调用写 `agent.run_steps`（input/output/latency）。
- 成本：`estimate_cost()` 用 `LLM_PRICE_INPUT_PER_1M` / `LLM_PRICE_OUTPUT_PER_1M` 折算人民币；上游未返回 usage 时以字符数估算 completion。
- 审批的创建与决策写 `agent.audit_logs`；登录/登出也写审计。普通问答目前不逐条写 `audit_logs`，运行记录本身即审计来源。

## 8. 已知局限

- 路由是关键词规则：换一种完全不同的说法可能落到 `knowledge` 或触发误导性的意图；新增说法时改 `router.py` 的列表并补测试。
- `sql` 意图让 LLM 写 SQL：复杂的多步问题可能生成不合规或错误 SQL，被守卫拒绝后只返回可读错误，不自动重试或改写；需要稳定口径的问题应走策展工具。
- 一次只处理最多 5 家客户（opportunity 取前 3 家）。
- `portfolio_health` 与 `get_quota_alerts` 需要最新配额快照；快照过期时结论沿用旧快照，输出里带 `scrapeTime` 供核对。
- 工具 `step start/done` 事件在全部工具执行完后才成批发出，长工具链期间前端先看到的是「思考中」而非逐工具进度。
- 不支持跨会话记忆与用户画像，历史仅当前会话最近 12 条。
