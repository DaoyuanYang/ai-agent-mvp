# 运维手册：验证、实测、排障、踩坑（RUNBOOK）

> ai-agent-mvp 文档套件 · 「三条路都跑一遍才算数」——断言级、协议级、UI 级，
> 再加失败路径与配置兜底链的验证。

## 一、复现验证（按顺序跑）

### ① 无头 smoke（断言级，最快，零网络）

```bash
python3 smoke_test.py          # 默认离线 ScriptedBackend，换机器/无 Ollama 也能跑
python3 smoke_test.py --real   # 真后端：本机 Ollama 跑预设任务（约 1-3 分钟）
# 期望：① 工具调用 ≥2 PASS ② 答案含 tcpdump/抓包 PASS ③ final 收尾 PASS
```

直接 import `agent_mvp` 跑 `run_agent()`，**绕过 HTTP 与 UI**；离线模式不依赖 Ollama。

### ② 全量单测（断言级，无网络、不依赖 Ollama）

```bash
python3 -m unittest discover -p "test_*.py" -v
# 期望：91 tests OK —— 配置(14) + 循环(7) + 工具(29) + 会话(12) + HTTP(19) + 流式/停止(10)
```

### ③ curl 直连 SSE（协议级，看原始事件帧）

```bash
curl -s -N http://127.0.0.1:8899/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？","backend":{"type":"ollama"}}'
# 期望序列（流式）：session 首帧 → step(llm_call) → token×N(reasoning) → token×N(content)
#   → step(tool_call/tool_result) 循环 → final(带全文+stats) → done
# MVP_STREAM=0 时退回：session → step(llm_call/reasoning/tool_*) 循环 → final → done（无 token 帧）

# 停止端点（没在跑时幂等返回 ok:false）
curl -s http://127.0.0.1:8899/api/stop -H 'Content-Type: application/json' \
  -d '{"session_id":"s_nonexistent"}'
# 期望：{"ok": false, "note": "该会话当前没有运行中的任务"}
```

### ④ 浏览器手测（UI 级，即 README 里的截图）

```bash
python3 agent_mvp.py          # 打开 http://127.0.0.1:8899
```

- **预设任务**：点右下「▶ 预设任务」→ 时间线**逐 token 长出**（先🧠思考折叠块实时增长、
  内容开始后思考块自动收起），顶栏 `轮数 / 工具调用 / tokens / 耗时` 实时更新，
  最终答案列出 5 个实验。
- **停止**：长任务运行中点「■ 停止」→ ≤1 个 chunk 内时间线停住，半截气泡尾部出现
  「（已停止）」，按钮恢复「发送」；再发下一条历史不串。
- **会话**：左栏出现会话（标题=首问前 40 字）；发第二问 → 点另一个会话/新会话再点回来，
  完整回放；刷新页面自动恢复上次会话；删除带 confirm。

### ⑤ 失败路径（也必须按预期报错）

见 [SECURITY.md §6](SECURITY.md) 的完整表格，快速三条：

```bash
# (a) 不填 key（环境变量也清掉）→ 400 JSON，文案指明三级兜底
env -u DEMO_API_KEY curl -s -o- -w "\nHTTP %{http_code}\n" \
  http://127.0.0.1:8899/api/chat -H 'Content-Type: application/json' \
  -d '{"message":"hi","backend":{"type":"api","base_url":"https://x.example.com","model":"m"}}'
# 期望：HTTP 400 {"error": "自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）"}

# (b) 路径逃逸 → 工具返回字符串错误，agent 不崩
curl -s -N http://127.0.0.1:8899/api/chat -H 'Content-Type: application/json' \
  -d '{"message":"读一下 /etc/passwd","backend":{"type":"ollama"}}'
# 期望时间线里出现：错误：路径越界（沙箱仅允许 … 内）

# (c) 假 key → SSE 里 llm_call → error(401) → done
```

### ⑥ config.json 兜底链（端到端）

```bash
curl -s http://127.0.0.1:8899/api/health | python3 -m json.tool
# 期望 local_config.loaded=true 且没有 key 字段
python3 -u agent_mvp.py --no-open   # 启动打印：本地 config.json = 加载成功（deepseek / deepseek-chat，key 走环境变量 DEMO_API_KEY）
```

想在**不打真 API** 的情况下跑通全链路：把 `config.json` 的 `baseURL` 临时指到一个本地 mock
（任何返回 OpenAI 形状 JSON 的小 HTTP 服务），设 `DEMO_API_KEY=sk-dummy`，
然后 `POST /api/chat` 只发 `{"message":"测试","backend":{"type":"api"}}`（三格全空）——
应看到 `llm_call(model=mock-model) → final → done`，证明「config.json 给 base/model、环境变量给 key」
这条链端到端成立。

## 二、实测数据

### 2026-11-28（P5 会话 / P6 流式 / P7 文档化后的整体回归）

- **全量单测 PASS**：`unittest discover` **91 tests OK**（2.6s，零网络）——
  config 14 + core 7 + tools 29 + sessions 12 + http 19 + stream 10
- **离线 smoke PASS（exit 0）**：ScriptedBackend 3 轮 / 2 次工具调用 / 答案含 tcpdump，`SMOKE PASS`
- **本机 Ollama 浏览器全流程走查 PASS**（headless Chrome + CDP 驱动，2026-11-28）：
  - 预设任务：3 轮 / 3 工具 / 3488 tokens / 25.5s，答案 5 实验全对（tcpdump 等）
  - **多轮历史**：同会话追问「DNS 用什么命令」→ 1 轮直接作答（含 `dig`），
    流式逐秒采样字数增量 `+13 +5 +9 +6 +4 +6 +10 …`（token 流式增长实证）
  - **写文件**：明确要求后 `write_file` 落 `workspace/output/w3_notes.md`（1789B，
    时间线可见 `write_file` tool_call；工具回报 1102 字符与 UTF-8 字节数一致）
  - **停止**：长任务起跑 3.5s 后点「■ 停止」→ **0.4s** 回到空闲，出现「已停止」标记，
    顶栏 `轮数1 / 耗时3.9s`；会话 JSON 末条是 user 消息——**半截 assistant 未落盘**
  - **刷新回放**：重载页面自动恢复 `mvp_last_session`，8 节点 / 1 final 完整回放
- **screenshot.png 重截**（3000×1900 @2x）：侧栏 5 会话 + 顶栏指标 + 工具链 +
  思考块在答案**上方**（本轮修了 reasoning 追加顺序/去重）
- **脱敏 grep 零命中**：敏感词表（客户工作区路径 / 旧个人配置来源 / 厂商 API 名——词表本身不入库）
  对 py/md/html/js/json/txt 及 git 历史全量扫描均无匹配
- 早前 P6 实测（同日）：热模型 45 个 `token` 帧后停止 @6.2s 生效；
  `MVP_STREAM=0` 退回整段（0 token 帧，final stats prompt752/completion127）；
  直接 `run_agent` 停止检查点延迟 0.1–0.2s；`smoke_test.py --real` SMOKE PASS

### 2026-11-08（本次文档化改造后的回归）

- **smoke test PASS（exit 0）**：3 轮 / **2 次**工具调用（`search_files` → `read_file`）/
  158.3s / prompt 15240 + completion 370 tokens；答案 5 个实验全对，依据定位到 `00_inbox/…/IT基础设施学习路线图-应用级.md`
- **test_config.py PASS**：14 tests OK（0.008s，无网络）
- **py_compile PASS**；内嵌 UI 的 `<script>` 通过 `node --check`
- **health/curl 实测**：`local_config` 正确返回 deepseek / deepseek-chat / `api_key_env`；
  400 路径文案正确；mock LLM 端到端返回 `final`；启动打印含 config.json 加载结果；
  日志中 grep 不到 key 明文

### 2026-11-07（首次实现时的基线）

- **smoke test PASS**：3 轮 / 3 次工具调用（search_files → list_dir → read_file）/ 146s /
  prompt 14977 + completion 672 tokens；答案 5 个实验全对
- **浏览器 UI 实测 PASS**（Playwright 打开真实页面点「▶ 预设任务」）：时间线 12 步
  （3×llm_call + 3×reasoning + 3×tool_call + 3×tool_result）、3 个思考折叠块、最终答案含 tcpdump；
  顶栏指标轮数 3 / 工具 3 / tokens 14971 / 耗时 107.8s
- **SSE 流实测 PASS**（curl 直连 `/api/chat`）：12 step → final（带 stats）→ done 事件序列完整，与 UI 渲染一致
- Ollama `qwen3.8:27b`：19GB、100% GPU；**冷启动加载 ~69s、热请求 ~13s、生成 ~5 tok/s**
  （思考模型，reasoning 也在计时）；`keep_alive:1h` 生效后热请求 107s 内收敛
- 接口探针：`/v1/chat/completions` + `tools` 正确返回 `finish_reason=tool_calls`，响应带 `reasoning` 字段

> 工具调用次数是 2 还是 3 取决于模型第一步选哪个工具（`search_files` 一次命中就不用 `list_dir`），
> 断言只要求 ≥2。

## 三、排障速查

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| 顶栏「Ollama 未启动」 | `ollama serve` 没跑 | 终端跑 `ollama serve`，或确认 11434 端口 |
| 启动报「端口 8899 起不来」 | 端口被占 | `python3 agent_mvp.py --port 9000` |
| 请求 ReadTimeout | 模型空闲被卸载 + 冷启动 ~69s + 5 tok/s 慢生成 | 保持默认 300s 超时与 `keep_alive`；再跑一次即热 |
| `error(401)` | 自定义 API key 无效/过期 | 检查 UI 右侧 api_key 或 `MVP_API_KEY` / `DEMO_API_KEY` |
| 400「缺少 api_key」 | 三级兜底全空 | 填输入框，或设 `MVP_API_KEY`，或设 `config.json` 里 `apiKeyEnv` 指定的变量 |
| 自定义 API 表单是空的 | `config.json` 缺失/损坏 | 看 `/api/health` 的 `local_config.error`；或直接手填三格 |
| 「模型连续返回空内容」 | 换的模型不支持 tools 或输出抽风 | 换回 `qwen3.8:27b`，或用 `OLLAMA_MODEL` 试其他已拉模型 |
| 时间线是整段蹦出、没有逐字长 | 流式没生效 | 看启动打印「token 流式 = 开」；`MVP_STREAM=0` 会关掉；后端无 `stream_chat` 自动回退非流式 |
| 点「■ 停止」没立刻停 | 非流式调用阻塞中，或已到最后一个 chunk | 流式 ≤1 chunk 生效；非流式要等本次 `chat()` 返回到检查点（下一轮开始前） |
| 停止后时间线没变红 | 正常 | 停止不是错误：半截气泡标「（已停止）」，不弹红色 error 气泡 |
| 时间线卡住不动 | 中间有代理缓冲 SSE | 直连 `127.0.0.1:8899`，别走反代/压缩中间层 |
| 启动后没看到打印 | stdout 被重定向时 Python 块缓冲 | 用 `python3 -u`，或在终端直接跑 |

## 四、踩坑记录（面试可讲的「遇到什么问题」）

1. **120s 超时误杀**：第一版超时设 120s，smoke test 直接 ReadTimeout——根因是 Ollama 空闲 5 分钟就
   卸载模型，冷启动加载 19GB 要 ~69s，再叠加思考模型 5 tok/s 的慢生成。解法：请求体加
   `keep_alive: "1h"`（仅 Ollama，第三方 API 不认识该字段）+ 超时提到 300s。
2. **端口冲突**：默认 8765 被本机另一个 Python 服务占用，curl 回来才发现是别人的目录列表页——
   健康检查先打 `/api/health` 才不会被蒙蔽。
3. **key 安全**：SSE 请求体里带 key，所以服务端把 `log_message` 整个关掉，杜绝 key 进日志；
   同理 `localStorage` 只记 base_url/model，config.json 只记环境变量**名**。
