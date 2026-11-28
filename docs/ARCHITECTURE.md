# 架构（ARCHITECTURE）

> ai-agent-mvp 文档套件 · 本文讲「代码是怎么组织的、一次请求怎么流过整个系统」。
> 行号基于 **769 行**版本的 `agent_mvp.py`（改代码后请用文末方法重新采集）。

## 一图流

```
浏览器 UI ──POST /api/chat (SSE)──> ThreadingHTTPServer 127.0.0.1:8899
    │                                   │
    │                          run_agent(messages) 循环 ≤10 轮
    │                                   │
    │                          Backend.chat(messages, tools)   ← 唯一后端接口
    │                          ┌────────┴─────────┐
    │                    Ollama /v1          任意 OpenAI 兼容 API /v1
    │                    qwen3.8:27b         （base_url + key + model 三参数接入）
    │                                   │
    │              有 tool_calls → 执行沙箱工具 → 回填 role=tool 消息 → 下一轮
    │              无 tool_calls → 最终答案
    └──────── SSE 事件流回放：step(llm_call/reasoning/tool_call/tool_result/note) / final / error / done
```

## 模块分层（单文件内的七个段落）

| 段落 | 职责 | 关键符号 |
| --- | --- | --- |
| 配置 | 所有可调参数集中在此，环境变量优先 | `HOST/PORT_DEFAULT/DATA_DIR/MAX_TURNS/LLM_TIMEOUT/MAX_TOOL_RESULT/OLLAMA` |
| 本地配置 | 读同目录 `config.json` 作兜底默认值 | `CONFIG_PATH`、`load_local_config()` |
| 后端 | **全项目唯一**的 LLM 出口，抽象成 `.chat()` | `OpenAICompatBackend`、`build_backend()`、`normalize_base_url()`、`normalize_tool_calls()` |
| 沙箱工具 | 3 个只读工具 + 路径防线 + 分发 | `_resolve()`、`tool_list_dir/read_file/search`、`call_tool()` |
| Agent 循环 | 状态机本体，十几行核心逻辑 | `run_agent()` |
| 内嵌 UI | 单页 HTML/CSS/JS，含 SSE 解析与渲染 | `INDEX_HTML` |
| HTTP 服务 | 三个路由 + SSE `emit()` | `Handler`、`emit()`、`main()` |

**依赖方向严格单向**：HTTP → agent 循环 → 后端 / 工具 → 配置。工具不依赖 HTTP，后端不依赖 UI，
所以 `smoke_test.py` 可以完全绕过 HTTP 直接调 `run_agent()`。

## Agent 状态机（`run_agent`，`agent_mvp.py:392`）

```
                 ┌─────────────────────────────────────────────┐
                 ▼                                             │
  start → [emit llm_call] → backend.chat() ─┬─ 有 tool_calls ─→ 解析 args → call_tool()
                                            │                        │
                                            │                  [emit tool_call / tool_result]
                                            │                  回填 role=tool 消息 ──┘（continue 下一轮）
                                            │
                                            ├─ content 为空 ─→ empty_retries=1 → 重试一次
                                            │                      再空 → emit error(带 stats) → return
                                            │
                                            └─ content 非空 ─→ emit final(text + stats) → return

  轮数用尽（turn > MAX_TURNS=10）→ emit error("达到最大轮数 10 仍未给出最终答案") 
```

三个刻意的分支：

1. **空内容重试 1 次**（`agent_mvp.py:443`）：模型既不调工具也不回答时，先发一条 `note` 提示再重试，
   连续两次空才报错——避免模型偶发抽风导致整个任务失败。
2. **工具失败不抛异常**：`call_tool()` 把「未知工具 / 路径越界 / 内部异常」全部转成中文字符串回给模型，
   让模型有机会换参数重试，而不是杀死循环。
3. **统计与耗时在循环内累计**：`stats`（轮数/工具次数/prompt+completion tokens/elapsed）随每轮更新，
   `final` 与 `error` 都带 `stats`，所以顶栏指标在成功和失败两种结局下都能填。

## 一次请求的完整数据流

1. **浏览器**：`send()` 取后端单选值 + 三个输入框，组装 `{message, backend}` POST 到 `/api/chat`
   （key 只在内存变量 `apiKeyMem` 里，见 `INDEX_HTML` 的 JS 第 4 段 `send()`，`agent_mvp.py:596`）。
2. **进门前校验**（`Handler.do_POST`，`agent_mvp.py:684`）：解析消息、`build_backend()` 建后端。
   失败 → **400 JSON** `{"error": …}`，浏览器识别 `content-type: application/json` 后弹红色气泡。
3. **开流**：成功则回 `200 text/event-stream`，定义 `emit(event, data)` 闭包
   （单帧 `data: {json}\n\n` + `flush()`）。
4. **跑循环**：`run_agent()` 每一步都通过 `emit` 推给前端——`llm_call`、`reasoning`、`tool_call`、
   `tool_result`、`note`，最后 `final` 或 `error`。
5. **收尾**：`finally` 必发 `done`（浏览器据此解锁按钮），连接关闭定界（`protocol_version = "HTTP/1.0"`）。
6. **浏览器**：按 `\n\n` 切帧 → 剥 `data: ` 前缀 → `handle(event, data)` 分发到时间线/顶栏；
   所有内容进 `innerHTML` 前都过 `esc()` 转义（防注入）。

## 健康检查与配置预填

`GET /api/health` 一次给三样东西：本服务信息（`data_dir`/`max_turns`）、Ollama 存活（2s 超时探测）、
`local_config`（`config.json` 兜底配置，**不含 key**）。页面加载时：

- `ollama` 字段点亮顶栏圆点；
- `local_config.loaded` 为真且 localStorage 没有用户记录时，预填「自定义 API」的 base_url/model 两格，
  并把 key 输入框 placeholder 改成「留空则用服务端环境变量 DEMO_API_KEY」。

## 代码地图（行号表）

| 段落 | 行 | 内容 |
| --- | --- | --- |
| 配置 | 39–112 | `HOST/PORT_DEFAULT/DATA_DIR/超时/截断上限`、`OLLAMA`、`SYSTEM_PROMPT`、`TOOL_SPECS`（3 个工具的 JSON Schema）、`SKIP_DIRS` |
| 本地配置 | 114–154 | `CONFIG_PATH`（可用 `MVP_CONFIG` 覆盖）、`load_local_config()`：坏文件一律降级为 `loaded=False` |
| 后端 | 156–284 | `LLMError`、`OpenAICompatBackend.chat()`、`normalize_base_url/normalize_tool_calls`、`build_backend()`（三级兜底） |
| 沙箱工具 | 286–389 | `_resolve()`（路径逃逸防线）、`tool_list_dir/read_file/search`、`TOOL_FUNCS`、`call_tool()` 分发 |
| Agent 循环 | 391–458 | `run_agent()`：轮数 / 空内容重试 / 统计 / emit 全在这 |
| 内嵌 UI | 461–630 | `INDEX_HTML`：HTML + CSS + JS（配置恢复、健康检查预填、渲染、SSE 解析） |
| HTTP 服务 | 632–739 | `Handler`：`GET /`、`GET /api/health`、`POST /api/chat` + `emit()` 闭包 |
| 入口 | 741–769 | `main()`：端口 / 自动开浏览器 / 启动打印（含 config.json 加载结果） |

**重新采集行号**（改完代码必做）：

```bash
grep -n "^# ---\|^def \|^class \|^INDEX_HTML\|^TOOL_FUNCS\|^CONFIG_PATH\|^SKIP_DIRS" agent_mvp.py
wc -l agent_mvp.py
```
