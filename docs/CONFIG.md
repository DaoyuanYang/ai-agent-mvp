# 配置（CONFIG）

> ai-agent-mvp 文档套件 · 所有配置只有两个来源：**环境变量** 和 **同目录 `config.json`**。
> 服务端零落盘、零配置文件写入；key 一律走环境变量。

## 环境变量全表

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `MVP_DATA_DIR` | 脚本同目录的 `workspace/` | 沙箱根：所有工具路径 resolve 后必须落在其内；业务真用时指向真实工作区 |
| `MVP_SESSIONS_DIR` | 脚本同目录的 `sessions/` | 会话 JSON 落盘目录（刻意放在 DATA_DIR **外**，避免会话语料被工具检索到）；启动时 prune 到 50 个 |
| `MVP_MAX_TURNS` | `10` | agent 循环上限 |
| `MVP_LLM_TIMEOUT` | `300` | 单次 LLM 调用超时（秒），见 [RUNBOOK.md](RUNBOOK.md) 踩坑 1 |
| `MVP_CONFIG` | 脚本同目录的 `config.json` | 指向别的兜底配置文件（测试用它做隔离） |
| `MVP_QUIET` | 未设置 | `1` = 静默访问日志（默认打一行 `IP "METHOD path" status bytes ms` 到 stderr，永不记 body/header） |
| `MVP_STREAM` | 开 | `0` = 关 token 级流式（退回 P5 整段返回；后端无 `stream_chat` 时也自动走非流式） |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434/v1` | Ollama 地址 |
| `OLLAMA_API_KEY` | `ollama` | Ollama 无需鉴权，占位即可 |
| `OLLAMA_MODEL` | `qwen3.8:27b` | 本地模型（可换 `qwen3.6:35b-mlx` 等已拉模型） |
| `MVP_BASE_URL` / `MVP_API_KEY` / `MVP_MODEL` | 空 | 自定义 API 的环境变量兜底（UI 输入优先于环境变量） |
| `DEMO_API_KEY` | 未设置 | **不是本项目硬编码的**，由 `config.json` 的 `apiKeyEnv` 指定，见下节 |

## `config.json`：provider 示例配置

同目录的 `config.json` 是一份**通用示例**，用来给
**自定义 API 后端**兜底 `base_url` / `model`，并告诉你 key 该从哪个环境变量取。
复制一份改成你自己的 provider 即可（key 只写环境变量名，不写明文）。

### Schema（实际文件）

```json
{
  "_comment": "示例配置：只存非敏感参数（provider/baseURL/apiKeyEnv），API key 一律走环境变量不落盘。",
  "default": { "provider": "deepseek", "model": "deepseek-chat" },
  "providers": {
    "deepseek": {
      "display_name": "DeepSeek",
      "api": "openai-completions",
      "baseURL": "https://api.deepseek.com/v1",
      "apiKeyEnv": "DEMO_API_KEY",
      "models": [
        { "id": "deepseek-chat", "contextWindow": 128000, "input": ["text"], "current": true },
        { "id": "deepseek-reasoner", "contextWindow": 128000, "input": ["text"], "current": false }
      ]
    }
  }
}
```

### 读取规则（`load_local_config()`，`agent_mvp.py:154`）

| 读什么 | 怎么读 |
| --- | --- |
| provider | `default.provider` → 作为 `providers` 的 key |
| base_url | `providers[provider].baseURL` |
| model | `providers[provider].models[]` 里 `current: true` 的 `id`；没有 `current` 就取第一个 |
| key 的**名字** | `providers[provider].apiKeyEnv`（只取变量名，不取值） |
| 忽略 | `_comment`、`savedAt`、`savedFrom`、`display_name`、`api`、`contextWindow`、`input` 等一切其它字段 |

**降级策略（关键）**：这是可选增强、不是必需配置。文件不存在 / 没有读权限 / JSON 非法 /
结构不符（比如 `default` 写成了字符串），一律返回 `loaded: false` + `error` 原因，
**绝不抛异常、绝不影响启动和请求**——现有行为零回退。

**key 明文永不进入返回值**：哪怕有人违规把 `apiKey: "sk-…"` 写进了文件，加载器也不会读它
（`test_config.py::test_key_never_leaks_even_if_written_in_file` 专门断言这一点）。

## 三级优先级链（自定义 API）

`build_backend()`（`agent_mvp.py:293`）对三个字段分别取值，**UI 输入 > 环境变量 > config.json**：

| 字段 | 优先级链 |
| --- | --- |
| `base_url` | 请求体 `backend.base_url` → `MVP_BASE_URL` → `config.json` 的 `baseURL` |
| `model` | 请求体 `backend.model` → `MVP_MODEL` → `config.json` 的 `models[current].id` |
| `api_key` | 请求体 `backend.api_key` → `MVP_API_KEY` → **`os.environ[config.api_key_env]`**（如 `DEMO_API_KEY`） |

三级全空才报错，且错误文案指明每一级去处：

```
自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）
自定义 API 缺少 base_url 或 model（可填输入框、设 MVP_BASE_URL/MVP_MODEL，或配置 config.json）
```

**默认后端类型仍是 `ollama`**：`config.json` 只填充「自定义 API」的表单字段，
不改变默认行为（`{"type":"ollama"}` 仍然走 `OLLAMA_*`，且带 `keep_alive:"1h"`）。

### 举例

| 场景 | 结果 |
| --- | --- |
| UI 三格全填 | 全用 UI 的值 |
| UI 只填 key，base/model 留空 + 设了 `MVP_MODEL` | base 来自 config.json，model 来自 `MVP_MODEL` |
| UI 三格全空 + 设了 `DEMO_API_KEY` | base/model 来自 config.json，key 来自环境变量 → **零输入即可发送** |
| `config.json` 被删 | 上面两列退化为「UI > 环境变量」，其它一切照旧 |

## key 的边界

- **浏览器**：key 只存在于 JS 内存变量 `apiKeyMem`；`localStorage` 只记 `base_url`/`model`/后端类型，
  永不记 key（`$("#apiKey").oninput` 只写内存，`saveCfg()` 里没有 key 字段）。
- **网络**：key 只出现在**单次** `POST /api/chat` 的请求体里。
- **服务端**：不落盘、不写 key——`Handler.log_message()` 被覆盖成 `pass`
  （`agent_mvp.py:704`），访问日志由 `log_request()` 单独输出，**只记方法/路径/状态/耗时**，
  永不记 body/header（key 在请求体里，所以不可能进日志；`MVP_QUIET=1` 可整体静默）。
- **健康检查**：`/api/health` 的 `local_config` 只回 `api_key_env`（变量名），不回值。
- **启动打印**：只打印「key 走环境变量 DEMO_API_KEY」，不打印值。

## 双后端

| 后端 | 接入方式 |
| --- | --- |
| 本地 Ollama（默认） | `qwen3.8:27b @ 127.0.0.1:11434/v1`，零配置；`OLLAMA_MODEL` 可换模型；请求带 `keep_alive:"1h"` |
| 自定义 API | UI 选「自定义 API」填 `base_url / api_key / model` 三格即通吃任何 OpenAI 兼容服务（DeepSeek/OpenAI/月之暗面/DeepSeek…）；三格可全部走上面的三级兜底 |

**换模型厂商**：新增一个实现 `.chat(messages, tools) -> {content, reasoning, tool_calls, usage}` 的类即可，
`run_agent` 循环零改动；在 `build_backend()` 加一个 `type` 分支（详见 [EXTENDING.md](EXTENDING.md)）。

## 验证配置

```bash
python3 test_config.py    # 14 条断言：加载器健壮性 + 三级优先级 + key 链 + key 不泄漏（无网络）
```
