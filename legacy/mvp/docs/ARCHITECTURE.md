# 架构（ARCHITECTURE）

> ai-agent-mvp 文档套件 · 本文讲「代码是怎么组织的、一次请求怎么流过整个系统」。
> 行号基于 **1116 行**版本的 `agent_mvp.py`（改代码后请用文末方法重新采集）。

## 一图流

```
浏览器 UI ──POST /api/chat (SSE, 带 session_id)──> ThreadingHTTPServer 127.0.0.1:8899
    │                                   │
    │                          STORE.get-or-create → 首帧 session(id)
    │                          run_agent(messages, history, on_persist, stop_event)
    │                                   │
    │                          call_llm()：stream_chat 流式（token×N）或 chat() 整段
    │                          ┌────────┴─────────┐
    │                    Ollama /v1          任意 OpenAI 兼容 API /v1
    │                    qwen3.8:27b         （base_url + key + model 三参数接入）
    │                                   │
    │              有 tool_calls → 执行沙箱工具 → 回填 role=tool 消息 → 下一轮
    │              无 tool_calls → 最终答案
    │              stop_event 置位（POST /api/stop）→ 检查点发 stopped 收尾
    │                                   │
    │                          on_persist → sessions/*.json 原子写（每条消息落盘）
    └──────── SSE 事件流：session → step(…) / token(×N) / final / error / stopped / done

旁路 REST：GET /api/sessions（侧栏列表）· GET/DELETE /api/sessions/{id}（回放/删除）· POST /api/stop
```

## 模块分层（单文件内的八个段落）

| 段落 | 职责 | 关键符号 |
| --- | --- | --- |
| 配置 | 所有可调参数集中在此，环境变量优先 | `HOST/PORT_DEFAULT/DATA_DIR/SESSIONS_DIR/MAX_TURNS/LLM_TIMEOUT/OLLAMA` |
| 本地配置 | 读同目录 `config.json` 作兜底默认值 | `CONFIG_PATH`、`load_local_config()` |
| 后端 | **全项目唯一**的 LLM 出口，抽象成 `.chat()` | `OpenAICompatBackend`、`build_backend()`、`normalize_base_url()`、`normalize_tool_calls()` |
| 沙箱工具 | 3 读 + 1 写工具（写限 `output/`）+ 路径防线 + 分发 | `_resolve()`、`_resolve_write()`、`tool_list_dir/read/search/write_file`、`TOOL_FUNCS`、`call_tool()` |
| 会话持久化 | 每会话一个 JSON，CRUD / 锁 / 窗口裁剪 | `SessionStore`、`STORE`、`messages_for_llm()`、`trim_messages()` |
| Agent 循环 | 状态机本体，核心逻辑可通读 | `run_agent()`（`history`/`on_persist`/`stop_event` 由 HTTP 层注入；`call_llm()` 管流式/回退/停止） |
| 静态 UI | 单页 HTML/CSS/JS（`static/`），含 SSE 解析、token 增量渲染、侧栏回放 | `static/index.html`、`static/app.js` |
| HTTP 服务 | 路由 + 会话 REST + `/api/stop` + SSE `emit()` + 进门防线 | `Handler`、`_post_guard()`、`ACTIVE_RUNS`、`emit()`、`main()` |

**依赖方向严格单向**：HTTP → agent 循环 → 后端 / 工具 → 配置。工具不依赖 HTTP，后端不依赖 UI；
持久化经 `on_persist` 回调注入，`run_agent` 不 import 任何 HTTP 符号，
所以 `smoke_test.py` 可以完全绕过 HTTP 直接调 `run_agent()`。

## Agent 状态机（`run_agent`，`agent_mvp.py:688`）

```
                 ┌─────────────────────────────────────────────┐
                 ▼                                             │
  start → [每轮开始前 stop? → emit stopped]                     │
        → [emit llm_call] → call_llm() ──┬─ 流式：stream_chat() 逐 chunk → emit token×N
        │               （stream 开且后端有  │        起跑前失败 → 自动回退一次 chat()
        │                stream_chat，否则  │        chunk 间 stop? → emit stopped（半截不落盘）
        │                直接 chat()）      │
        │                                ├─ 有 tool_calls ─→ 解析 args → call_tool()
        │                                │                        │
        │                                │                  [emit tool_call / tool_result]
        │                                │                  回填 role=tool 消息 ──┘（continue 下一轮）
        │                                │
        │                                ├─ content 为空 ─→ empty_retries=1 → 重试一次
        │                                │                      再空 → emit error(带 stats) → return
        │                                │
        │                                └─ content 非空 ─→ emit final(text + stats) → return
        │
  轮数用尽（turn > MAX_TURNS=10）→ emit error("达到最大轮数 10 仍未给出最终答案") 
```

四个刻意的分支：

1. **空内容重试 1 次**（`agent_mvp.py:819`）：模型既不调工具也不回答时，先发一条 `note` 提示再重试，
   连续两次空才报错——避免模型偶发抽风导致整个任务失败。
2. **工具失败不抛异常**：`call_tool()` 把「未知工具 / 路径越界 / 内部异常」全部转成中文字符串回给模型，
   让模型有机会换参数重试，而不是杀死循环。
3. **统计与耗时在循环内累计**：`stats`（轮数/工具次数/prompt+completion tokens/elapsed）随每轮更新，
   `final` / `error` / `stopped` 都带 `stats`，顶栏指标在三种结局下都能填。
4. **停止只在检查点生效**（`stop_event`）：每轮开始前 + 每个流 chunk 后；不杀线程，
   半截 content 不进历史（`stopped` 帧单独表达，与 `error` 语义分离）。

## 一次请求的完整数据流

1. **浏览器**：`send()` 取后端单选值 + 三个输入框，组装 `{message, session_id, backend}` POST 到
   `/api/chat`（key 只在内存变量 `apiKeyMem` 里，见 `static/app.js` §5 `send()`）。
2. **进门防线**（`_post_guard()` + `Handler.do_POST`，`agent_mvp.py:946/965`）：
   Content-Type 必须是 JSON（否则 415）→ Origin 白名单（否则 403）→ 解析消息 →
   `build_backend()` 建后端。失败 → **400/415/403 JSON**，浏览器识别
   `content-type: application/json` 后弹红色气泡。
3. **定会话**：`session_id` 缺省/未知 → `STORE.create()` 新建；否则续接。
   开流后**第一帧 `session`** 回传 `{id, title, created}`，浏览器存 `mvp_last_session`。
4. **跑循环**：同会话持 `STORE.lock(id)`（两次 POST 串行不交叉写盘，异会话并行）；
   `history = STORE.messages_for_llm(sess)` 取 system + 近 40 条（user 边界裁剪）。
   `run_agent()` 每一步都通过 `emit` 推给前端——流式下先 `token`×N（content/reasoning 增量），
   非流式整段走 `step`——以及 `llm_call`、`tool_call`、`tool_result`、`note`，
   最后 `final` / `error` / `stopped`；每条消息经 `on_persist` 回调原子落盘。
5. **收尾**：`finally` 必发 `done`（浏览器据此解锁按钮 + 刷新侧栏），连接关闭定界
   （`protocol_version = "HTTP/1.0"`）。
6. **浏览器**：按 `\n\n` 切帧 → 剥 `data: ` 前缀 → `handle(event, data)` 分发到时间线/顶栏；
   所有内容进 `innerHTML` 前都过 `esc()` 转义（防注入）。

## 会话持久化（`SessionStore`，`agent_mvp.py:574`）

```
sessions/s_20261128_153012_ab12cd.json   ← 每会话一个文件（MVP_SESSIONS_DIR，刻意在 DATA_DIR 外）
{
  "id": "s_…", "title": "首条消息前 40 字", "created_at": "…", "updated_at": "…",
  "messages": [ OpenAI 形状的 user/assistant/tool 消息… ],
  "runs":     [ 每次 POST 的 stats 快照（回放时恢复顶栏指标） ]
}
```

- **原子写**：`.json.tmp` 写完 `rename`，进程被杀也不会留半截文件；
  调用方必须已持 `lock(sid)`（同会话串行）。
- **上限**：启动 `prune()` 裁到 50 个会话；单会话 `trim_messages()` 裁到 500 条
  （裁剪永远从 user 边界开始，不拆 tool_call/tool_result 对）。
- **LLM 视角**：`messages_for_llm()` = system + 最近 40 条，同样 user 边界起切——
  上下文有界，历史文件可以无限攒。
- **id 防穿越**：`_path()` 白名单 `s_[0-9a-z_]+`，非法 id 在碰文件系统前即拒。
- **回放**：前端 `GET /api/sessions/{id}` 拿 `messages`，`renderMessage()` 从
  OpenAI 形状消息派生时间线（user→气泡、assistant+tool_calls→🔧、tool→📤、content→final）。

## 健康检查与配置预填

`GET /api/health` 一次给三样东西：本服务信息（`data_dir`/`max_turns`）、Ollama 存活（2s 超时探测）、
`local_config`（`config.json` 兜底配置，**不含 key**）。页面加载时：

- `ollama` 字段点亮顶栏圆点；
- `local_config.loaded` 为真且 localStorage 没有用户记录时，预填「自定义 API」的 base_url/model 两格，
  并把 key 输入框 placeholder 改成「留空则用服务端环境变量 DEMO_API_KEY」。

## 代码地图（行号表）

| 段落 | 行 | 内容 |
| --- | --- | --- |
| 配置 | 42–152 | `HOST/PORT_DEFAULT/DATA_DIR/SESSIONS_DIR/超时/截断上限/QUIET/STREAM`、`OLLAMA`、`SYSTEM_PROMPT`、`TOOL_SPECS`（4 个工具的 JSON Schema）、`SKIP_DIRS` |
| 本地配置 | 153–194 | `CONFIG_PATH`（可用 `MVP_CONFIG` 覆盖）、`load_local_config()`：坏文件一律降级为 `loaded=False` |
| 后端 | 195–426 | `LLMError`、`OpenAICompatBackend.chat()`（217）与 `.stream_chat()`（268）、`normalize_base_url/normalize_tool_calls`、`build_backend()`（三级兜底） |
| 沙箱工具 | 427–572 | `_resolve()`（读防线）、`_resolve_write()`（写限 output/）、`tool_list_dir/read_file/search/write_file`、`TOOL_FUNCS`、`call_tool()` 分发 |
| 会话持久化 | 573–686 | `SessionStore`：CRUD / 原子写 / 锁 / `messages_for_llm` / `trim_messages` / `prune`；模块级 `STORE`/`ACTIVE_RUNS` 在 HTTP 段（845/846） |
| Agent 循环 | 687–837 | `run_agent(user_msg, backend, emit, *, history, on_persist, stop_event)`；`call_llm()`（705）管流式/回退/停止检查点 |
| HTTP 服务 | 838–1079 | `STATIC_DIR`、`STORE`、`ACTIVE_RUNS`、`Handler`（`do_GET` 静态+health+sessions、`do_DELETE`、`_post_guard`、`do_POST` 含 `/api/stop` + `emit()` 闭包） |
| 入口 | 1080–1116 | `main()`：static 校验 / 端口 / 自动开浏览器 / `STORE.prune()` / 启动打印（含 config.json 加载结果与流式开关） |

静态资源在 `static/`（`index.html` 约 130 行、`app.js` 约 336 行），不在 `agent_mvp.py` 行数内。

**重新采集行号**（改完代码必做）：

```bash
grep -n "^# ---\|^def \|^class \|^TOOL_FUNCS\|^CONFIG_PATH\|^SKIP_DIRS\|^STATIC_DIR\|^SESSIONS_DIR\|^STORE\|^ACTIVE_RUNS\|^STREAM " agent_mvp.py
wc -l agent_mvp.py static/index.html static/app.js
```
