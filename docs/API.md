# HTTP API 与 SSE 协议（API）

> ai-agent-mvp 文档套件 · 服务只绑 `127.0.0.1`，默认端口 **8899**（`--port` 可换）。
> 三个路由：`GET /`、`GET /api/health`、`GET /api/chat`（SSE）。路由实现见 `Handler`
> （`agent_mvp.py:632`），刻意不用框架，就三个 `if`。

## `GET /`

返回内嵌单页 UI（`text/html`，内容即 `INDEX_HTML`，`agent_mvp.py:461`）。
`/index.html` 等价。其余路径 → `404 {"error": "not found"}`。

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
  "backend": {"type": "ollama"}
}
```

自定义 API 后端（二选一，UI 表单会自动带上）：

```json
{"message": "…",
 "backend": {"type": "api",
             "base_url": "https://api.deepseek.com",
             "api_key": "sk-…", "model": "deepseek-chat"}}
```

三个字段都可以省略，省略的部分按 **请求体 > 环境变量 > config.json** 三级兜底
（见 [CONFIG.md](CONFIG.md)）。

### 两种响应（两段式，刻意设计）

| 时机 | 状态码 | Content-Type | 载荷 |
| --- | --- | --- | --- |
| 进门前失败（消息为空 / 缺 base_url / 缺 model / 缺 api_key / 未知后端类型 / 请求体不是 JSON） | 400 | `application/json` | `{"error": "…"}` —— 浏览器弹红色气泡 |
| 建后端成功 | 200 | `text/event-stream` | SSE 事件流，见下节 |

两段式的意义：**key 缺失这类进门前就能发现的错误不必开流**，浏览器靠响应的 `content-type`
区分「渲染错误气泡」还是「时间线」（`send()` 里 `ct.includes("application/json")` 分支）。

400 文案示例（指明三级兜底的每一级）：

```json
{"error": "自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）"}
{"error": "自定义 API 缺少 base_url 或 model（可填输入框、设 MVP_BASE_URL/MVP_MODEL，或配置 config.json）"}
{"error": "未知后端类型：xxx"}
```

### 进入流之后

服务端定义 `emit(event, data)` 闭包（`agent_mvp.py:715`）逐帧写入，任何失败都以
`error` 事件表达，**`done` 在 `finally` 里必发**（浏览器据此解锁按钮）。
`BrokenPipeError`（用户关了页面）直接静默返回，不刷错误。

## SSE 事件协议

每帧格式：`data: {"event": "<名>", "data": {…}}\n\n`（UTF-8，帧间空行分隔，HTTP/1.0 靠连接关闭定界）。

| event | data 字段 | 含义 |
| --- | --- | --- |
| `step` | `type:"llm_call"`, `turn`, `model` | 第 N 轮开始调模型 |
| `step` | `type:"reasoning"`, `turn`, `text`（≤800 字） | 思考模型的推理片段 |
| `step` | `type:"tool_call"`, `turn`, `name`, `args` | 模型要调工具（args 已解析成对象；JSON 解析失败则为 `{"_invalid_json": true}` 且**不执行工具**） |
| `step` | `type:"tool_result"`, `turn`, `name`, `text`（≤1200 字） | 工具返回（**全量结果进上下文**，时间线只显示截断版） |
| `step` | `type:"note"`, `turn`, `text` | 提示（如「模型返回空内容，重试一次」） |
| `final` | `text`, `stats{turns, tool_calls, prompt_tokens, completion_tokens, model, elapsed}` | 最终答案 + 统计，顶栏指标由此填充 |
| `error` | `message`, `stats?` | 失败（LLM 错误 / 连续空内容 / 达到最大轮数）；有 stats 时顶栏照样填 |
| `done` | `{}` | 流结束（服务端 `finally` 必发，浏览器据此解锁按钮） |

一次典型成功流（实测 12 step）：`3×llm_call + 3×reasoning + 3×tool_call + 3×tool_result → final → done`。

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

`handle()` 的分发规则：`step` 进时间线（所有内容先过 `esc()` 转义再进 `innerHTML`）、
`final`/`error` 填顶栏指标、`done` 解锁按钮。
