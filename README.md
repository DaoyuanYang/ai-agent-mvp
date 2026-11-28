# AI Agent MVP —— 单文件本地 Web Agent（原理验证型）

一个**不依赖任何 agent 框架**的最小 AI agent：`LLM + 工具调用循环`（≤10 轮）+ 3 个只读沙箱工具 + 单页 Web UI（SSE 实时时间线）。用途：把 agent 原理裸露出来，跑通一个真实任务，讲清「agent 到底是什么」。

![UI 时间线实测](screenshot.png)

## 快速运行

```bash
cd ~/Desktop/ai-agent-mvp
python3 agent_mvp.py          # → 自动打开 http://127.0.0.1:8899
```

- 零 `pip install`（只用标准库 + 本机已装的 `requests`）
- 无头验证（零网络）：`python3 smoke_test.py`（离线脚本后端跑预设任务并断言）、全量单测 `python3 -m unittest discover -p "test_*.py" -v`（41 条，覆盖循环/沙箱/配置）
- 命令行参数：`--port 9000` 换端口（8765 被本机另一个 Python 服务占用，故默认 8899）、`--no-open` 不自动开浏览器

打开页面后点右下 **「▶ 预设任务」**：

> 我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？

预期轨迹（实测）：`search_files 定位 →（有时再 list_dir）→ read_file 打开路线图 → 3 轮收敛，答出 5 个实验`。

## 架构（一图流）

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

核心循环就这十几行（`agent_mvp.py: run_agent`）：

```python
for turn in range(1, MAX_TURNS + 1):
    resp = backend.chat(messages, TOOL_SPECS)      # ① 带着工具清单问 LLM
    if resp["tool_calls"]:                          # ② 它要调工具
        for tc in resp["tool_calls"]:
            result = call_tool(name, args)          # ③ 本机执行（沙箱内）
            messages.append({"role": "tool", ...})  # ④ 结果塞回对话
        continue                                    # ⑤ 回到 ①
    return resp["content"]                          # 不调工具 = 给最终答案
```

## 文件

| 文件 | 作用 |
| --- | --- |
| `agent_mvp.py` | 全部：配置 + config.json 加载 + 后端 + agent 循环 + 3 个工具 + HTTP/SSE 服务 + 内嵌 UI（769 行） |
| `smoke_test.py` | 无头最小验证：断言 ≥2 次工具调用 + 答案含 tcpdump/抓包 |
| `test_config.py` | 配置兜底链验证：加载器健壮性 + 三级优先级 + key 链 + key 不泄漏（14 条，无网络） |
| `config.json` | 本机 provider 模型快照：给「自定义 API」兜底 base_url/model，**key 只写环境变量名不写明文**（见 [docs/CONFIG.md](docs/CONFIG.md)） |
| `README.md` | 本文件（入口） |
| `explainer.html` | **原理图解**：6 张 SVG 图讲清循环 / 数据流 / SSE / 配置兜底 / 沙箱（双击即开，零依赖） |
| `screenshot.png` | 浏览器实测时间线截图（见 [docs/RUNBOOK.md](docs/RUNBOOK.md)） |
| `docs/` | 完整文档套件，见下表 |

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [explainer.html](explainer.html) | **原理图解（HTML + 图示）**：全景一图流、agent 状态机、六步数据流、SSE 帧、三级兜底、路径沙箱 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 模块分层、agent 状态机、UI↔服务端数据流、代码地图（行号表） |
| [docs/API.md](docs/API.md) | HTTP API（`/`、`/api/health`、`/api/chat`）+ SSE 事件协议 + 两段式错误语义 |
| [docs/CONFIG.md](docs/CONFIG.md) | 环境变量全表、`config.json` schema、三级优先级链、key 的边界、双后端接入 |
| [docs/SECURITY.md](docs/SECURITY.md) | 路径沙箱、只读工具、资源上限、key 安全、失败路径验证表 |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | 六条复现验证路径 + 失败路径 + 实测数据 + 排障速查 + 踩坑记录 |
| [docs/EXTENDING.md](docs/EXTENDING.md) | 加工具 / 加后端 / 改 UI / 接新 provider / 后续方向 |

## 面试 1 分钟故事（STAR）

- **S/T**：想验证「AI agent 到底是不是就是一个 LLM 循环」，要一个能现场演示、能讲清原理的最小实现。
- **A**：不用 LangChain，手写 769 行 Python：OpenAI 兼容后端抽象（Ollama/云端 API 双后端可切）、≤10 轮工具调用循环、3 个路径沙箱只读工具、单文件 Web 服务用 SSE 把每一步（模型思考/工具参数/工具结果）实时回放到页面时间线上。
- **R**：零依赖一条命令启动；预设任务 3 轮收敛、2–3 次工具调用、答对全部 5 个实验；路径逃逸、假 key 401、10 轮上限、缺 key 400 等失败路径全部按预期报错。
- **学到什么**：agent 的本质 = 「LLM 决定下一步 + 工具执行 + 结果回填」的状态机；工程上真正的坑不在循环本身，而在**资源时序**（模型冷加载）、**安全边界**（路径沙箱、key 不落日志）和**可观测性**（没有时间线就调不动 agent）。
