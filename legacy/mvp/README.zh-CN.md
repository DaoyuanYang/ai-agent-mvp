# AI Agent MVP —— 单文件本地 Web Agent（原理验证型）

一个**不依赖任何 agent 框架**的最小 AI agent：`LLM + 工具调用循环`（≤10 轮）+ 4 个沙箱工具（3 读 1 写）+ 会话持久化 + token 级 SSE 流式 + 单页 Web UI。用途：把 agent 原理裸露出来，跑通一个真实任务，讲清「agent 到底是什么」——同时能当作品集演示，也能在业务里真用。

> English version: [README.md](README.md)

![UI 时间线实测](screenshot.png)

## 快速运行

```bash
git clone git@github.com:DaoyuanYang/ai-agent-mvp.git && cd ai-agent-mvp
python3 agent_mvp.py          # → 自动打开 http://127.0.0.1:8899
```

- 零 `pip install`（只用标准库 + 本机已装的 `requests`）
- 无头验证（零网络）：`python3 smoke_test.py`（离线脚本后端跑预设任务并断言）、
  全量单测 `python3 -m unittest discover -p "test_*.py" -v`（91 条，覆盖循环/沙箱/配置/会话/HTTP/流式）
- 命令行参数：`--port 9000` 换端口（8765 被本机另一个 Python 服务占用，故默认 8899）、`--no-open` 不自动开浏览器

打开页面后点右下 **「▶ 预设任务」**：

> 我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？

预期轨迹（实测）：`search_files 定位 →（有时再 list_dir）→ read_file 打开路线图 → 3 轮收敛，答出 5 个实验`；
全程**逐 token 长出**（思考折叠块实时增长），左栏自动出现会话，刷新页面可回放。

## 能做什么（超出「玩具」的部分）

| 能力 | 说明 |
| --- | --- |
| 多轮对话 + 会话持久化 | 每会话一个 JSON 落盘（`sessions/`），刷新/重启历史都在；左栏切换、回放、删除 |
| token 级流式 | `stream_chat()` 生成器逐 chunk 发 `token` 帧，思考与答案实时长出；`MVP_STREAM=0` 一键关 |
| 停止按钮 | 运行中变「■ 停止」，检查点（每轮/每 chunk）即时收尾，半截内容不污染历史 |
| 写文件工具 | `write_file` 仅限 `workspace/output/`，默认防覆盖 + 200KB 上限 + 原子写 |
| 双层沙箱 | 读 = 整个工作区（resolve 后比对，拦 `../`/绝对路径/符号链接），写 = 仅 `output/` |
| 双后端 | 本地 Ollama（默认）/ 任何 OpenAI 兼容 API，三级配置兜底（UI > 环境变量 > config.json） |
| 进门防线 | 所有 POST 强制 JSON Content-Type（415）+ Origin 白名单（403）；访问日志永不记 body |

## 架构（一图流）

```
浏览器 UI ──POST /api/chat (SSE, session_id)──> ThreadingHTTPServer 127.0.0.1:8899
    │                                   │
    │                          会话 get-or-create → 首帧 session(id)
    │                          run_agent(history, on_persist, stop_event) 循环 ≤10 轮
    │                                   │
    │                          call_llm()：stream_chat 流式 或 chat() 整段
    │                          ┌────────┴─────────┐
    │                    Ollama /v1          任意 OpenAI 兼容 API /v1
    │                    qwen3.8:27b         （base_url + key + model 三参数接入）
    │                                   │
    │              有 tool_calls → 执行沙箱工具 → 回填 role=tool 消息 → 下一轮
    │              无 tool_calls → 最终答案
    │              stop_event → 检查点发 stopped 收尾
    │                                   │
    │                          on_persist → sessions/*.json 原子写
    └──────── SSE：session → step(…) / token×N / final / error / stopped / done

旁路 REST：GET /api/sessions · GET/DELETE /api/sessions/{id} · POST /api/stop
```

核心循环就这十几行（`agent_mvp.py: run_agent`）：

```python
for turn in range(1, MAX_TURNS + 1):
    if stopped(): emit("stopped"); return          # ① 检查点：用户按了停止
    resp, was_stopped = call_llm()                 # ② 带着工具清单问 LLM（流式逐 token emit）
    if resp["tool_calls"]:                         # ③ 它要调工具
        for tc in resp["tool_calls"]:
            result = call_tool(name, args)         # ④ 本机执行（沙箱内）
            messages.append({"role": "tool", ...}) # ⑤ 结果塞回对话
        continue                                   # ⑥ 回到 ①
    return resp["content"]                         # 不调工具 = 给最终答案
```

## 文件

| 文件 | 作用 |
| --- | --- |
| `agent_mvp.py` | 全部后端：配置 + 后端 + 工具 + SessionStore + agent 循环 + HTTP/SSE（1116 行） |
| `static/` | 单页 UI：`index.html`（样式/主题）+ `app.js`（SSE 解析、token 增量渲染、会话侧栏） |
| `smoke_test.py` | 无头最小验证：断言 ≥2 次工具调用 + 答案含 tcpdump/抓包（默认离线，`--real` 走 Ollama） |
| `test_*.py` | 6 个测试文件共 91 条：配置(14) 循环(7) 工具(29) 会话(12) HTTP(19) 流式(10) |
| `scripted_backend.py` | 离线脚本化后端（smoke/测试共用，零网络） |
| `config.json` | provider 示例配置：给「自定义 API」兜底 base_url/model，**key 只写环境变量名不写明文**（见 [docs/CONFIG.md](docs/CONFIG.md)） |
| `workspace/` | 内置 demo 工作区（学习路线图语料 + `output/` 写沙箱），`MVP_DATA_DIR` 可指向真实工作区 |
| `explainer.html` | **原理图解**：6 张 SVG 图讲清循环 / 数据流 / SSE / 配置兜底 / 沙箱（双击即开，零依赖） |
| `screenshot.png` | 浏览器实测时间线截图（见 [docs/RUNBOOK.md](docs/RUNBOOK.md)） |
| `docs/` | 完整文档套件，见下表 |

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [explainer.html](explainer.html) | **原理图解（HTML + 图示）**：全景一图流、agent 状态机、六步数据流、SSE 帧、三级兜底、路径沙箱 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 模块分层、agent 状态机、会话持久化、UI↔服务端数据流、代码地图（行号表） |
| [docs/API.md](docs/API.md) | HTTP API（chat/stop/sessions/health）+ SSE 事件协议（含 `token`/`stopped`）+ 进门三态错误 |
| [docs/CONFIG.md](docs/CONFIG.md) | 环境变量全表、`config.json` schema、三级优先级链、key 的边界、双后端接入 |
| [docs/SECURITY.md](docs/SECURITY.md) | 双层路径沙箱、资源上限、key 安全、进门双门（415/403）、失败路径验证表 |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | 六条复现验证路径 + 失败路径 + 实测数据 + 排障速查 + 踩坑记录 |
| [docs/EXTENDING.md](docs/EXTENDING.md) | 加工具 / 加后端（含 `stream_chat`）/ 改 UI / 接新 provider / 后续方向 |

## 面试 1 分钟故事（STAR）

- **S/T**：想验证「AI agent 到底是不是就是一个 LLM 循环」，要一个能现场演示、能讲清原理、
  业务里真能用的最小实现。
- **A**：不用 LangChain，手写 ~1100 行 Python：OpenAI 兼容后端抽象（Ollama/云端 API 双后端可切）、
  ≤10 轮工具调用循环、双层路径沙箱（读=工作区、写=仅 output/）、会话持久化（每会话一 JSON、
  40 条 LLM 窗口在 user 边界裁剪、per-session 锁）、token 级 SSE 流式（`stream_chat` 生成器，
  起跑失败自动回退）、`/api/stop` 检查点停止；单页 UI 把每一步实时回放到时间线。
- **R**：零依赖一条命令启动；预设任务 3 轮收敛、答对全部 5 个实验；91 条单测全绿（零网络）；
  路径逃逸、假 key、415/403、10 轮上限、缺 key 400、停止即停等失败/边界路径全部按预期。
- **学到什么**：agent 的本质 = 「LLM 决定下一步 + 工具执行 + 结果回填」的状态机；工程上真正的坑
  不在循环本身，而在**资源时序**（模型冷加载）、**安全边界**（双层沙箱、key 不进日志、CSRF 双门）、
  **一致性**（会话并发写盘、半截消息不污染历史）和**可观测性**（没有时间线就调不动 agent）。
