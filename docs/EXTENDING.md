# 扩展指南（EXTENDING）

> ai-agent-mvp 文档套件 · 三条扩展路径，全部遵守一个原则：**`run_agent()` 循环零改动**。
> 它只认一个接口：`backend.chat(messages, tools) -> {content, reasoning, tool_calls, usage}`；
> 可选实现 `stream_chat()` 生成器即自动获得 token 级流式（见 §二）。

## 一、加工具（三步）

> **`write_file` 已作为第 4 个工具实现**（`_resolve_write()` + `tool_write_file()`，
> 写沙箱仅 `output/`，见 SECURITY.md §2）——它是下面三步法的现成样例，
> 也是「写工具必须先设计安全模型」的参照。

以再加一个新工具为例（如 `http_get`）：

1. **写 JSON Schema**：`TOOL_SPECS`（`agent_mvp.py` 顶部）里加一条
   `{"type":"function","function":{name, description, parameters}}`。
2. **写实现**：`def tool_xxx(args):` —— 路径参数**一律先过 `_resolve()`**
   （写操作再过 `_resolve_write()`），返回字符串；失败也返回字符串给模型（`错误：…`），
   **别抛异常**（抛了会被 `call_tool` 兜住，但模型看到的信息更弱）。
3. **注册**：加进 `TOOL_FUNCS` 字典；可选：`test_tools.py` / `smoke_test.py` 加断言。

注意：`SYSTEM_PROMPT`（`agent_mvp.py` 顶部）里列了工具清单与规则，加工具后记得同步。

## 二、加后端

新类实现 `.chat(messages, tools)`，返回：

```python
{"content": str, "reasoning": str,
 "tool_calls": [...],          # 形如 OpenAI：id/type/function{name, arguments(字符串)}
 "usage": {"prompt": int, "completion": int}}
```

失败一律 `raise LLMError("…")`（`run_agent` 和 `do_POST` 都只认它）。然后在
`build_backend()`（`agent_mvp.py:396`）加一个 `type` 分支即可。

现成可参考：`OpenAICompatBackend` 已经通吃 Ollama `/v1`、DeepSeek、OpenAI、月之暗面、DeepSeek
——它们只差 `base_url/key/model` 三个参数（`normalize_base_url()` 会把粘贴的
`api.openai.com`、`…/v1/chat/completions` 统一成 `…/v1`）。
`normalize_tool_calls()`（`agent_mvp.py:380`）负责把各家不规范的 `tool_calls` 拉回 OpenAI 形状。

**可选流式**：新后端再实现 `stream_chat(messages, tools)` 生成器（yield `{"delta"}` /
`{"reasoning_delta"}` / 末帧 `{"final": chat同形状}`），`run_agent` 探测到就自动走
token 级 SSE；不实现则回退 `.chat()` 整段返回——参考 `OpenAICompatBackend.stream_chat()`。

**换 Anthropic**：新增 `AnthropicBackend` 类（协议不同：`/v1/messages`、`tool_use` 内容块），
在 `build_backend()` 加 `type == "anthropic"` 分支，`run_agent` 一行不用改。

## 三、改 UI（`static/index.html` + `static/app.js`）

> P3 起 UI 从 `agent_mvp.py` 的内嵌字符串拆到 `static/`；服务端启动时校验文件存在，
> `do_GET` 读盘分发（`/` → index.html，`/app.js` → app.js）。一条命令启动不变。

| 想改什么 | 改哪里 |
| --- | --- |
| 新事件类型 | `static/app.js` 第 4 段 `handle()` 加一个 `else if`（`token`/`stopped` 是现成样例） |
| 新配置项持久化 | `static/app.js` 第 0 段 `saveCfg()` —— **注意 key 永不进 localStorage** |
| 发送请求体字段 | `static/app.js` 第 5 段 `send()` 里的 `body` 组装 |
| 健康检查展示 | `static/app.js` 第 1 段 `fetch("/api/health")` 回调（预填逻辑也在这） |
| 会话侧栏 / 回放 | `static/app.js` 第 3 段（`loadSessions/openSession/renderMessage`） |
| 样式 / 主题 | `static/index.html` 的 `<style>` 段：`:root` 深色变量、`[data-theme]` 显式覆盖、`prefers-color-scheme` 跟随系统 |
| 渲染器 | `renderStep/renderFinal/renderError/renderMessage`（`static/app.js` 第 2 段）；历史回放走 `renderMessage` |

所有要进 `innerHTML` 的动态内容必须先过 `esc()`；最终答案气泡用 `textContent` 填充（`static/app.js`）。

## 四、接新 provider / 改 config.json

`config.json` 是**快照文件**，代码只读不写。换模型厂商时：

1. 在 `providers` 下加一段（照抄 deepseek 的结构）：`baseURL`、`apiKeyEnv`（**只写变量名**）、
   `models[]`（要生效的那个标 `"current": true`）。
2. 把 `default.provider` 指向新 provider 的 key。
3. `export <apiKeyEnv>=sk-…`（对应第 2 步写的变量名）。
4. `python3 test_config.py` 确认兜底链仍全绿；重启服务，`/api/health` 应显示新的
   `local_config`，UI 选「自定义 API」后 base/model 已预填，**零输入即可发送**。

结构不对不会崩：加载器把任何异常降级成 `loaded:false`，你只会看到表单没预填 +
`local_config.error` 给出原因（见 [CONFIG.md](CONFIG.md)）。

## 五、安全相关的后续方向

- **token 鉴权**：当前进门防线 = 415/403 双门（见 [SECURITY.md §1](SECURITY.md)），
  同机信任模型；暴露到局域网前必须加 token。
- **工具写权限**：`write_file` 已限定 `output/`，绝不能放开到 `DATA_DIR` 全域。

## 六、原有后续方向（本轮已完成的划掉，其余是超出 MVP 边界的候选）

- ~~对话历史持久化 / 多轮上下文裁剪~~ → 已实现（SessionStore + 40 条窗口）
- ~~流式输出 token~~ → 已实现（`stream_chat` + `token` SSE 帧）
- ~~停止按钮~~ → 已实现（`/api/stop` + 检查点）
- 换 Anthropic 后端：加一个 `AnthropicBackend` 类
- 会话导出 / 搜索 / 改名；上下文摘要压缩（超长会话不裁历史而是摘要）
- WebSocket 替代 SSE；多用户与 0.0.0.0 部署（需先做鉴权）
