# 安全与边界（SECURITY）

> ai-agent-mvp 文档套件 · 这是一个**跑在本机、把数据读给本地模型看**的原理验证型 agent。
> 安全模型三句话：**只绑回环地址、工具全只读 + 路径沙箱、key 不落盘不进日志**。

## 1. 网络暴露面

- 服务只绑 `127.0.0.1`（`HOST` 常量，`agent_mvp.py:40`），不监听 `0.0.0.0`，局域网内不可达。
- 出站请求只发往两处：配置的 LLM 端点（Ollama 或自定义 API）和 Ollama 的 `/api/version` 探活；
  没有任何其它网络调用。
- **已知边界（刻意未做）**：`POST /api/chat` 没有鉴权、没有校验 `Origin`。同机的其它进程可以直接调它，
  恶意网页也能以 `mode:"no-cors"` + `text/plain` 发出「简单请求」触发一次 agent 运行。
  影响评估：**只能消耗你的模型额度/算力，读不走任何数据**——响应是 SSE 流且跨域不可读，
  工具全只读、结果只回流到那条读不到的流里。若将来要暴露到局域网，先加 Origin 校验或 token（见 [EXTENDING.md](EXTENDING.md)）。

## 2. 路径沙箱（工具层）

防线只有一个函数 `_resolve()`（`agent_mvp.py:287`），**每个工具的第一行都必须先过它**：

```python
cand = (p if p.is_absolute() else (DATA_DIR / p)).resolve()   # 先把 ../ 和符号链接全部展开
if cand != DATA_DIR and DATA_DIR not in cand.parents:
    raise PermissionError("路径越界（沙箱仅允许 %s 内）：%s" % (DATA_DIR, path))
```

要点：

- **先 resolve 再比较**，所以 `../../etc/passwd`、`/etc`、`a/../../..`、符号链接逃逸全都被展开后拦下。
- 3 个工具**全部只读**：`list_dir` / `read_file` / `search_files`，没有 `write_file`、没有 `rm`、没有 `exec`。
- 越界抛出的 `PermissionError` 不会冒泡给用户，`call_tool()` 把它转成
  `错误：路径越界（沙箱仅允许 … 内）：<path>` **字符串回给模型**，模型看到错误可以换路径重试。
- `call_tool()` 对未知工具、内部异常同样降级为字符串，工具失败永远不会杀死 agent 循环。

## 3. 资源上限（防上下文爆炸 / 防死循环）

| 位置 | 上限 | 常量 / 说明 |
| --- | --- | --- |
| agent 循环 | 10 轮 | `MAX_TURNS`（`MVP_MAX_TURNS`），到顶报错并带 stats |
| 单次 LLM 调用 | 300s | `LLM_TIMEOUT`（`MVP_LLM_TIMEOUT`），见踩坑 1 |
| `read_file` 返回 | 8000 字符 | `MAX_TOOL_RESULT`，超出截断并标注文件总长 |
| `search_files` 命中 | 50 条 | `MAX_SEARCH_HITS`，到顶返回「命中已达上限」 |
| `search_files` 扫描量 | 3000 个文件 | 超过即停 |
| `search_files` 单文件 | 2MB | 超过跳过 |
| `list_dir` 展示 | 200 项 | 超出只列前 200 并标注总数 |
| 跳过目录 | `.git, node_modules, .venv, dist, build, __pycache__, .next` | `SKIP_DIRS`（`agent_mvp.py:110`） |
| 工具结果进上下文 | 全量（截断只发生在展示层） | 展示 ≤1200 字、reasoning ≤800 字 |

## 4. API key 完整边界

1. **浏览器内存**：key 只进 `apiKeyMem` 变量；`localStorage` 只记 `base_url`/`model`/后端类型。
2. **单次请求体**：key 只出现在那一次 `POST /api/chat` 的 body 里。
3. **服务端不落盘**：不写任何配置文件、不写数据库。
4. **服务端不打日志**：`Handler.log_message()` 覆盖成 `pass`（`agent_mvp.py:639`），
   默认访问日志（会记录请求行）整体关闭。
5. **config.json 只存变量名**：存的是 `apiKeyEnv: "DEMO_API_KEY"`，不是 key 本身；
   加载器即使看到 `apiKey` 字段也不读（`test_config.py` 有专门断言）。
6. **健康检查 / 启动打印**：只回/只印变量名与 provider 信息，不回值。

## 5. UI 层

- 所有进 `innerHTML` 的内容（用户输入、模型回答、工具结果、错误信息）都先过 `esc()`
  （`agent_mvp.py:567`）转义 `&` 和 `<`，防提示注入/ XSS。
- 时间线里模型给的 HTML 不会被当作标签渲染（同上，一律当文本）。

## 6. 失败路径验证表（必须逐条按预期报错）

| 场景 | 期望 |
| --- | --- |
| 自定义 API 不填 key（且环境变量、config.json 都没有） | `400` JSON：「自定义 API 缺少 api_key（可填输入框，或先设置环境变量 DEMO_API_KEY）」 |
| 假 key | SSE：`llm_call → error(401：API key 无效或未提供) → done` |
| 缺 base_url / model（三级全空） | `400` JSON：「自定义 API 缺少 base_url 或 model（…）」 |
| 未知 `backend.type` | `400` JSON：「未知后端类型：xxx」 |
| 空 `message` | `400` JSON：「消息为空」 |
| 工具传 `../../etc/passwd` 或 `/etc` | 工具返回「错误：路径越界（沙箱仅允许 … 内）」，agent 继续跑 |
| 请求体不是合法 JSON | `400` JSON：「请求解析失败：…」 |
| `config.json` 缺失/损坏 | 启动正常，`/api/health` 里 `local_config.loaded=false` + `error` |

逐条怎么跑见 [RUNBOOK.md](RUNBOOK.md) 的「失败路径验证」。
