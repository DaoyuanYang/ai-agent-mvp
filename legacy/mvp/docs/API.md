# HTTP API 与 SSE 协议（API）

> ai-agent-mvp 文档套件 · 服务只绑 `127.0.0.1`，默认端口 **8899**（`--port` 可换）。
> 路由：`GET /`（静态 UI）、`GET /api/health`、`POST /api/chat`（SSE）、
> `POST /api/stop`（停止）、`GET /api/sessions`、`GET/DELETE /api/sessions/{id}`（会话 REST）。
> 路由实现见 `Handler`（`agent_mvp.py:850`），刻意不用框架，就几个 `if`。

## `GET /`

返回单页 UI（`static/index.html`，经 `STATIC_DIR`（`agent_mvp.py:840`）读盘）。
`/index.html` 等价；`GET /app.js` 返回前端逻辑（`static/app.js`，`application/javascript`）。
其余路径 → `404 {"error": "not found"}`。

## `GET /api/health`

本服务 + Ollama 存活探测（对 `http://127.0.0.1:11434/api/version` 打一次，2s 超时）。
页面顶栏圆点靠它点亮，自定义 API 表单的预填也靠它。

```json
{"ok": true, "ollama": true, "ollama_version": "0.34.4",
 "data_dir": "/path/to/workspace", "max_turns": 10,
 "local_config": {"loaded": true, "provider": "deepseek",
                   "base_url": "https://api.deepseek.com/v1",
                   "model": "deepseek-chat",
                   "api_key_env": "DEMO_API_KEY", "error": null}}
```

| 字段 | 含义 |
| --- | --- |
| `ok` | 本服务活着（能响应就算 true） |
| `ollama` / `ollama_version` | Ollama 是否在线及版本；离线时 `ollama_version` 为 `null` |
| `data_dir` | 沙箱根目录，所有工具路径必须落在其内 |
| `max_turns` | agent 循环上限（`MVP_MAX_TURNS`，默认 10） |
| `local_config` | 同目录 `config.json` 的归一化结果，**永远不含 key 明文**；见 [CONFIG.md](CONFIG.md) |
| `local_config.error` | 加载失败原因（文件缺失/非法 JSON/结构不符），成功时为 `null` |

## `POST /api/chat`

### 请求体

```json
{
  "message": "我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？",
  "session_id": null,
  "backend": {"type": "ollama"}
}
```

| 字段 | 含义 |
| --- | --- |
| `message` | 用户消息（必填，空白 → 400） |
| `session_id` | 续接的会话 id（`s_…`）。省略 / `null` / 未知 id → 服务端**新建**会话（不报错），首帧 `session` 回传真实 id |
| `backend` | 后端选择，见下 |

自定义 API 后端（二选一，UI 表单会自动带上）：

```json
{"message": "…",
 "backend": {"type": "api",
             "base_url": "https://api.deepseek.com",
             "api_key": "sk-…", "model": "deepseek-chat"}}
```

三个 backend 字段都可以省略，省略的部分按 **请求体 > 环境变量 > config.json** 三级兜底
（见 [CONFIG.md](CONFIG.md)）。

### 三种进门前失败（不开流）

| 触发 | 状态码 | Content-Type | 载荷 |
| --- | --- | --- | --- |
| 消息为空 / 缺 base_url / 缺 model / 缺 api_key / 未知后端类型 / 请求体不是 JSON | 400 | `application/json` | `{"error": "…"}` —— 浏览器弹红色气泡 |
| `Content-Type` 不是 `application/json`（跨站「简单请求」带不了该头） | 415 | `application/json` | `{"error": "Content-Type 必须是 application/json"}` |
| `Origin` 非本机白名单（127.0.0.1 / localhost 当前端口） | 403 | `application/json` | `{"error": "…"}` |

415 + 403 由 `_post_guard()`（`agent_mvp.py:946`）统一执行：跨站驱动式请求既带不了 JSON 头
也过不了 Origin 白名单，两道门都在建后端之前（详见 [SECURITY.md](SECURITY.md) §1）。

建后端成功 → `200 text/event-stream`，开 SSE 流，见下节。

400 文案示例（指明三级兜底的每一级）：

```json
{"error": "自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）"}
{"error": "自定义 API 缺少 base_url 或 model（可填输入框、设 MVP_BASE_URL/MVP_MODEL，或配置 config.json）"}
{"error": "未知后端类型：xxx"}
```

### 进入流之后

开流后**第一帧必是 `session`**（回传 `id`/`title`，浏览器记下供下一轮 `session_id` 续接）。
服务端定义 `emit(event, data)` 闭包（`agent_mvp.py:1023`）逐帧写入，任何失败都以
`error` 事件表达，**`done` 在 `finally` 里必发**（浏览器据此解锁按钮并刷新会话侧栏）。
`BrokenPipeError`（用户关了页面）直接静默返回，不刷错误。

同会话的两次 POST 由 per-session 锁串行（`STORE.lock()`），异会话并行；
每条消息落盘走 `on_persist` 回调（原子写，见 [ARCHITECTURE.md](ARCHITECTURE.md) 会话持久化一节）。

## 会话 REST

| 路由 | 返回 | 说明 |
| --- | --- | --- |
| `GET /api/sessions` | `{"sessions": [{id, title, updated_at, msg_count}, …]}` | 按 `updated_at` 倒序；坏文件跳过 |
| `GET /api/sessions/{id}` | 完整会话 JSON（`title`/`created_at`/`updated_at`/`messages`/`runs`） | 不存在或非法 id → `404 {"error": "会话不存在"}` |
| `DELETE /api/sessions/{id}` | `{"ok": true}` | 不存在 → 404；删除后锁一并释放 |

id 白名单 `s_[0-9a-z_]+`，非法 id（如 `../../etc/passwd`）在触碰文件系统前就被拒
（`SessionStore._path`，`agent_mvp.py:592`）。侧栏回放由 `GET /api/sessions/{id}` 取
`messages`，前端 `renderMessage()` 从 OpenAI 形状消息派生时间线（`static/app.js` §3）。

## `POST /api/stop`

停止该会话运行中的任务（Content-Type / Origin 防线同 `/api/chat`）：

```json
{"session_id": "s_…"}
```

| 返回 | 含义 |
| --- | --- |
| `{"ok": true}` | 已置位 stop_event，agent 在**下一个检查点**（每轮开始前 / 每个流 chunk 后）发 `stopped` 收尾 |
| `{"ok": false, "note": "该会话当前没有运行中的任务"}` | 没在跑（幂等，不算错误，仍是 200） |

停止不杀线程：正在阻塞中的非流式 `chat()` 要等本次调用返回才到检查点；流式则 ≤1 个 chunk 生效。
半截 content **不落盘**（历史里不留残缺 assistant 消息），`stats` 随 `stopped` 帧带回并记入 `runs`。

## SSE 事件协议

每帧格式：`data: {"event": "<名>", "data": {…}}\n\n`（UTF-8，帧间空行分隔，HTTP/1.0 靠连接关闭定界）。

| event | data 字段 | 含义 |
| --- | --- | --- |
| `session` | `id`, `title`, `created` | **首帧**：本条消息所属会话（新建或续接同一个），浏览器记入 `mvp_last_session` |
| `step` | `type:"llm_call"`, `turn`, `model` | 第 N 轮开始调模型 |
| `step` | `type:"reasoning"`, `turn`, `text`（≤800 字） | 整段推理（非流式的唯一推理展示）。流式下推理先走 `token` 帧实时长出，此帧仍会发出，但**前端对已有实时思考块的轮次去重、不重复渲染** |
| `step` | `type:"tool_call"`, `turn`, `name`, `args` | 模型要调工具（args 已解析成对象；JSON 解析失败则为 `{"_invalid_json": true}` 且**不执行工具**） |
| `step` | `type:"tool_result"`, `turn`, `name`, `text`（≤1200 字） | 工具返回（**全量结果进上下文**，时间线只显示截断版） |
| `step` | `type:"note"`, `turn`, `text` | 提示（如「模型返回空内容，重试一次」） |
| `token` | `kind:"content"\|"reasoning"`, `text` | **流式增量**（`MVP_STREAM` 开且后端支持时）：content 逐字、reasoning 逐段；前端 `textContent +=` 增量渲染 |
| `final` | `text`, `stats{turns, tool_calls, prompt_tokens, completion_tokens, model, elapsed}` | 最终答案 + 统计（流式下 `text` 为全文，前端用它覆盖增量拼接结果），顶栏指标由此填充 |
| `error` | `message`, `stats?` | 失败（LLM 错误 / 连续空内容 / 达到最大轮数）；有 stats 时顶栏照样填 |
| `stopped` | `stats` | 用户点停止且检查点命中（每轮开始前 / 每个流 chunk 后）；**不发 final**，历史里也不留半截 assistant 消息 |
| `done` | `{}` | 流结束（服务端 `finally` 必发，浏览器据此解锁按钮 + 刷新会话侧栏） |

一次典型成功流（流式，实测）：`session → llm_call → token×N(reasoning) → token×N(content)
→ tool_call/tool_result（每轮重复）→ … → final → done`。
非流式（`MVP_STREAM=0` 或后端无 `stream_chat`）无 `token` 帧，reasoning 合并进 `step` 帧。

流式的回退语义（`run_agent.call_llm()`）：`stream_chat` **起跑前**失败（HTTP 错误等）自动回退
一次非流式 `chat()`；已吐过 `token` 再断流则直接 `error`，绝不重复渲染。

截断与上限一览（防止时间线/上下文爆炸）：

| 位置 | 上限 | 常量 |
| --- | --- | --- |
| `reasoning` 步骤展示 | 800 字符 | `MAX_REASONING_SHOW` |
| `tool_result` 步骤展示 | 1200 字符 | `MAX_TOOL_RESULT_SHOW`（上下文里仍是全量） |
| `read_file` 返回 | 8000 字符 | `MAX_TOOL_RESULT` |
| `search_files` 命中 | 50 条 | `MAX_SEARCH_HITS` |
| `write_file` 写入 | 200KB | `MAX_WRITE_BYTES` |

## 浏览器端解析（`static/app.js` 第 4 段）

```js
const reader = resp.body.getReader(), dec = new TextDecoder(); let buf = "";
// 按 \n\n 切帧 → 逐行取 "data: " 前缀 → JSON.parse → handle(event, data)
```

`handle()` 的分发规则：`session` 记会话 id（存 `mvp_last_session`）、`token` 增量长气泡
（`textContent +=`，绝不重建 innerHTML）、`step` 进时间线（所有内容先过 `esc()` 转义再进
`innerHTML`）、`final`/`error` 填顶栏指标（流式下用 `final.text` 覆盖增量拼接）、
`stopped` 把半截气泡标「已停止」、`done` 解锁按钮并刷新会话侧栏。
请求体的 `session_id` 取自当前会话（`static/app.js` §5 `send()`）。
