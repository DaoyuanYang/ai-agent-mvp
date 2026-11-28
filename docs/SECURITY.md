# 安全与边界（SECURITY）

> ai-agent-mvp 文档套件 · 这是一个**跑在本机、把数据读给本地模型看**的原理验证型 agent。
> 安全模型四句话：**只绑回环地址、双层沙箱（读=工作区、写=仅 output/）、key 不落盘不进日志、访问日志只记请求行**。

## 1. 网络暴露面

- 服务只绑 `127.0.0.1`（`HOST` 常量，`agent_mvp.py:43`），不监听 `0.0.0.0`，局域网内不可达。
- 出站请求只发往两处：配置的 LLM 端点（Ollama 或自定义 API）和 Ollama 的 `/api/version` 探活；
  没有任何其它网络调用。
- **进门双门**（`_post_guard()`，`agent_mvp.py:946`）：所有 POST 必须带
  `Content-Type: application/json`（否则 415）+ `Origin` 白名单（本机端口，否则 403）——
  恶意网页的 `no-cors` 简单请求带不了 JSON 头，两道门都过不去。
- **已知边界（刻意未做）**：没有 token 鉴权。同机的其它进程可以直接调 API（同机信任模型）；
  SSE 响应跨域不可读、工具结果只回流到那条流里，**读不走数据**。若将来要暴露到局域网，
  先加 token（见 [EXTENDING.md](EXTENDING.md)）。

## 2. 路径沙箱（双层模型）

**读沙箱 = 整个 `DATA_DIR`，写沙箱 = 仅 `<DATA_DIR>/output/`。**

### 读层：`_resolve()`

每个工具的第一行都必须先过它：

```python
cand = (p if p.is_absolute() else (DATA_DIR / p)).resolve()   # 先把 ../ 和符号链接全部展开
if cand != DATA_DIR and DATA_DIR not in cand.parents:
    raise PermissionError("路径越界（沙箱仅允许 %s 内）：%s" % (DATA_DIR, path))
```

- **先 resolve 再比较**，所以 `../../etc/passwd`、`/etc`、`a/../../..`、符号链接逃逸全都被展开后拦下。
- 3 个读工具 `list_dir` / `read_file` / `search_files` 全部只读，没有 `rm`、没有 `exec`。

### 写层：`_resolve_write()`

第 4 个工具 `write_file` 先过 `_resolve()`（读沙箱同样拦逃逸），再强制结果落在
`<DATA_DIR>/output/` 之内；**工作区其余部分对写工具永远只读**（保护读语料不被篡改，
`search`/`read` 结果稳定）。配套三道闸：

1. **默认防覆盖**：目标已存在且未传 `overwrite=true` → 拒绝，不静默覆盖；
2. **单次上限**：`MAX_WRITE_BYTES`（200KB）；
3. **原子写**：tmp + `rename`，断电/异常不留半截文件。

刻意**不做**交互式确认弹窗：防线是「范围隔离 + 防覆盖 + 时间线在执行前就渲染
tool_call 参数 + 访问日志」。SYSTEM_PROMPT 同步约束「仅在用户明确要求时写」。

### 错误降级

- 越界（读/写）抛出的 `PermissionError` 不会冒泡给用户，`call_tool()` 转成
  `错误：…` **字符串回给模型**，模型看到错误可以换路径重试。
- `call_tool()` 对未知工具、内部异常同样降级为字符串，工具失败永远不会杀死 agent 循环。
- 工具参数不是合法 JSON 时**不执行工具**，直接回「工具参数不是合法 JSON…请修正参数后重试」。

## 3. 资源上限（防上下文爆炸 / 防死循环）

| 位置 | 上限 | 常量 / 说明 |
| --- | --- | --- |
| agent 循环 | 10 轮 | `MAX_TURNS`（`MVP_MAX_TURNS`），到顶报错并带 stats |
| 单次 LLM 调用 | 300s | `LLM_TIMEOUT`（`MVP_LLM_TIMEOUT`），见踩坑 1 |
| `read_file` 返回 | 8000 字符 | `MAX_TOOL_RESULT`，超出截断并标注文件总长 |
| `search_files` 命中 | 50 条 | `MAX_SEARCH_HITS`，到顶返回「命中已达上限」 |
| `search_files` 扫描量 | 3000 个文件 | 超过即停 |
| `search_files` 单文件 | 2MB | 超过跳过 |
| `list_dir` 展示 | 200 项 | `MAX_LIST_ENTRIES`，超出只列前 200 并标注总数 |
| `write_file` 单次写入 | 200KB | `MAX_WRITE_BYTES`，超出拒绝 |
| 跳过目录 | `.git, node_modules, .venv, dist, build, __pycache__, .next` | `SKIP_DIRS`（`agent_mvp.py`） |
| 工具结果进上下文 | 全量（截断只发生在展示层） | 展示 ≤`MAX_TOOL_RESULT_SHOW` 字、reasoning ≤`MAX_REASONING_SHOW` 字 |

## 4. API key 完整边界

1. **浏览器内存**：key 只进 `apiKeyMem` 变量；`localStorage` 只记 `base_url`/`model`/后端类型。
2. **单次请求体**：key 只出现在那一次 `POST /api/chat` 的 body 里。
3. **服务端不落盘**：不写任何配置文件、不写数据库。
4. **服务端日志只记请求行**：访问日志由 `log_request()` 输出
   `IP "METHOD path 版本" 状态 字节 耗时`——**不记 body、不记 headers**，
   key 在物理上不可能进日志；`MVP_QUIET=1` 可整体静默。
   （`log_message()` 覆盖成 `pass`，连默认实现的请求行也一并不打。）
5. **config.json 只存变量名**：存的是 `apiKeyEnv: "DEMO_API_KEY"`，不是 key 本身；
   加载器即使看到 `apiKey` 字段也不读（`test_config.py` 有专门断言）。
6. **健康检查 / 启动打印**：只回/只印变量名与 provider 信息，不回值。

## 5. UI 层

- 所有进 `innerHTML` 的内容（用户输入、模型回答、工具结果、错误信息）都先过 `esc()`
  （`static/app.js`）转义 `&` 和 `<`，防提示注入/ XSS。
- 最终答案/错误气泡用 `textContent` 填充，双保险。
- 时间线里模型给的 HTML 不会被当作标签渲染（一律当文本）。

## 6. 失败路径验证表（必须逐条按预期报错）

| 场景 | 期望 |
| --- | --- |
| 自定义 API 不填 key（且环境变量、config.json 都没有） | `400` JSON：「自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）」 |
| 假 key | SSE：`llm_call → error(401：API key 无效或未提供) → done` |
| 缺 base_url / model（三级全空） | `400` JSON：「自定义 API 缺少 base_url 或 model（…）」 |
| 未知 `backend.type` | `400` JSON：「未知后端类型：xxx」 |
| 空 `message` | `400` JSON：「消息为空」 |
| 工具传 `../../etc/passwd` 或 `/etc` | 工具返回「错误：路径越界（沙箱仅允许 … 内）」，agent 继续跑 |
| `write_file` 写 `output/` 之外的路径 | 工具返回「错误：写入仅允许 … output 目录内」 |
| `write_file` 目标已存在且未传 `overwrite` | 工具返回「错误：文件已存在（如需覆盖传 overwrite=true）」 |
| `write_file` 内容超 200KB | 工具返回「错误：内容超过 … 字节上限」，不落盘 |
| 请求体不是合法 JSON | `400` JSON：「请求解析失败：…」 |
| POST 不带 `Content-Type: application/json` | `415` JSON：「Content-Type 必须是 application/json」 |
| POST 带非本机 `Origin` | `403` JSON：「Origin 不允许：…」 |
| `config.json` 缺失/损坏 | 启动正常，`/api/health` 里 `local_config.loaded=false` + `error` |

逐条怎么跑见 [RUNBOOK.md](RUNBOOK.md) 的「失败路径验证」。
