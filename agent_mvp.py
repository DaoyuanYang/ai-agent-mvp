#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Agent MVP —— 单文件本地 Web Agent（原理验证型）

一个不依赖任何 agent 框架的最小 agent：
    LLM + 工具调用循环（≤10 轮） + 4 个沙箱工具（3 读 1 写） + 会话持久化
    + token 级 SSE 流式时间线 + 单页 Web UI

运行：
    python3 agent_mvp.py            # → http://127.0.0.1:8899 （自动开浏览器）
    python3 agent_mvp.py --no-open  # 不自动开浏览器
    python3 agent_mvp.py --port 9000

后端：
    - 本地 Ollama（默认）：qwen3.8:27b @ 127.0.0.1:11434
    - 自定义 OpenAI 兼容 API：UI 表单 / 环境变量 MVP_BASE_URL、MVP_API_KEY、MVP_MODEL

安全：
    - 只绑 127.0.0.1；工具路径全部 resolve 后限制在 DATA_DIR 内（拒绝 ../ 逃逸）
    - API key 只存在于浏览器内存 + 单次请求体，服务端不落盘、不打日志
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
import uuid
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 本机 urllib3 + LibreSSL 组合会刷 NotOpenSSLWarning（纯噪音），在 import requests 前静音
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import requests

# ---------------------------------------------------------------- 配置
HOST = "127.0.0.1"
PORT_DEFAULT = 8899  # 8765 被本机另一个 Python 服务占用，避开
DATA_DIR = Path(
    # 默认 = 项目内置 demo 工作区（随仓库分发，开箱即跑）；
    # 业务真用时用 MVP_DATA_DIR 指向真实工作区
    os.environ.get("MVP_DATA_DIR", str(Path(__file__).with_name("workspace")))
).expanduser().resolve()
MAX_TURNS = int(os.environ.get("MVP_MAX_TURNS", "10"))
# 实测：Ollama 冷启动加载 19GB 模型 ~70s + qwen3.8 思考生成 ~5 tok/s，
# 单次调用可能到 2-4 分钟 → 默认 300s，别 120s 就误杀
LLM_TIMEOUT = int(os.environ.get("MVP_LLM_TIMEOUT", "300"))
MAX_TOKENS = int(os.environ.get("MVP_MAX_TOKENS", "2000"))   # 单次 LLM 调用上限
MAX_TOOL_RESULT = 8000          # read_file 单次返回上限（字符）
MAX_SEARCH_HITS = 50
MAX_REASONING_SHOW = 800        # 时间线上「模型思考片段」展示上限（字符）
MAX_TOOL_RESULT_SHOW = 1200     # 时间线上 tool_result 展示上限（字符）
MAX_LIST_ENTRIES = 200          # list_dir 单次返回上限（项）
QUIET = os.environ.get("MVP_QUIET") == "1"   # 1 = 静默访问日志
STREAM = os.environ.get("MVP_STREAM", "1") != "0"   # 0 = 关 token 级流式（退回整段返回）
OUTPUT_DIRNAME = "output"     # 写沙箱：write_file 只允许写 <DATA_DIR>/output/
MAX_WRITE_BYTES = 200_000     # write_file 单次写入上限（字节）
# 会话持久化：每会话一个 JSON 文件（不放 DATA_DIR 内，避免被 search_files 检索到）
SESSIONS_DIR = Path(
    os.environ.get("MVP_SESSIONS_DIR", str(Path(__file__).with_name("sessions")))
).expanduser().resolve()
MAX_SESSIONS = 50              # 保留最近 50 个会话，超出 prune 最旧
MAX_MESSAGES = 500             # 单会话消息硬上限（丢最旧，按 user 边界裁）
LLM_WINDOW = 40                # 每次请求只喂给 LLM 最近 40 条（user 边界裁剪）

OLLAMA = {
    "base_url": os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
    "api_key": os.environ.get("OLLAMA_API_KEY", "ollama"),
    "model": os.environ.get("OLLAMA_MODEL", "qwen3.8:27b"),
}

SYSTEM_PROMPT = (
    "你是一个运行在用户本机的最小 AI Agent（MVP）。\n"
    "规则：\n"
    "1. 涉及本机文件的问题，必须先用工具查证（list_dir / read_file / search_files），不要凭记忆回答。\n"
    "2. 工具路径相对于工作区根目录，禁止使用 ../ 逃逸。\n"
    "3. 最终答案用中文，先给结论，再给依据，简洁不啰嗦。\n"
    "4. 写文件（write_file）仅限 output/ 目录，且仅在用户明确要求时使用；"
    "工作区其余部分永远只读。"
)

TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "列出工作区内某个目录的文件与子目录（相对路径）",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根的路径，默认 '.'"}
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读取工作区内一个文本文件的内容（相对路径），超过 8000 字符会截断",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "相对工作区根的文件路径"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "在工作区文件内容里按正则表达式搜索，返回 文件:行号:行文本（最多 50 条）",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "正则表达式，如 W3|tcpdump"},
                    "path": {"type": "string", "description": "搜索起点相对路径，默认 '.'"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "把文本写入工作区 output/ 目录下的文件（仅允许 output/，路径如 output/notes.md；"
                           "默认不覆盖已存在文件，需覆盖时传 overwrite=true）",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根、必须位于 output/ 下的文件路径"},
                    "content": {"type": "string", "description": "要写入的文本内容"},
                    "overwrite": {"type": "boolean", "description": "目标已存在时是否覆盖，默认 false"},
                },
                "required": ["path", "content"],
            },
        },
    },
]

SKIP_DIRS = {".git", "node_modules", ".venv", "dist", "build", "__pycache__", ".next"}

# 同目录 config.json：provider 示例配置（只存非敏感参数），
# 作自定义 API 的兜底默认值；可用 MVP_CONFIG 指到别处（测试就靠它）
CONFIG_PATH = Path(os.environ.get("MVP_CONFIG", Path(__file__).with_name("config.json")))


def load_local_config() -> dict:
    """读 config.json，作自定义 API 的兜底默认值（base_url / model / key 的环境变量名）。

    只取非敏感字段：default.provider → providers[provider].baseURL / apiKeyEnv
    → models[] 中 current=true 的 id（没有 current 就取第一个）；其余字段（_comment、
    savedAt、display_name……）一律忽略，key 明文永不进入返回值。

    这是可选增强、不是必需配置：文件不存在 / 非法 JSON / 结构不符，都只返回
    loaded=False + error 原因，绝不抛异常、绝不影响启动与请求。
    """
    out = {"loaded": False, "provider": None, "base_url": None,
           "model": None, "api_key_env": None, "error": None}
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        out["error"] = "未找到 %s" % CONFIG_PATH
        return out
    except (OSError, ValueError) as e:
        out["error"] = "读取失败：%s" % e
        return out
    try:
        provider = (raw or {}).get("default", {}).get("provider")
        spec = ((raw or {}).get("providers") or {}).get(provider) or {}
        models = spec.get("models") or []
        current = next((m for m in models if m.get("current")), models[0] if models else {})
        ok = bool(provider and spec and current.get("id"))
        out.update({
            "loaded": ok,
            "provider": provider,
            "base_url": spec.get("baseURL"),
            "model": current.get("id"),
            "api_key_env": spec.get("apiKeyEnv"),
            "error": None if ok else "default.provider / providers / models 段缺失或不完整",
        })
    except AttributeError as e:  # 结构不符（如 default 是字符串不是对象）
        out["error"] = "结构不符：%s" % e
    return out


# ---------------------------------------------------------------- 后端（唯一接口留口）
class LLMError(Exception):
    """LLM 调用失败（网络 / 鉴权 / 响应结构）。"""


class OpenAICompatBackend:
    """OpenAI 兼容协议后端：Ollama /v1、DeepSeek、OpenAI、月之暗面……同一个类全通吃。

    将来要接 Anthropic：新增一个实现 `.chat(messages, tools) -> dict` 的类即可，
    agent 循环零改动。
    """

    def __init__(self, base_url: str, api_key: str, model: str, keep_alive: bool = False):
        """四参即四配置：base_url 统一成 `…/v1` 形态，key 原样放内存不落盘。

        keep_alive 只给 Ollama 用（第三方 API 不认识该字段，传了会被忽略或报错）。
        """
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key
        self.model = model
        self.keep_alive = keep_alive  # 仅 Ollama 需要（第三方 API 不认识该字段）

    def chat(self, messages, tools):
        """唯一的一次 LLM 调用：POST {base_url}/chat/completions → 归一化响应 dict。

        返回契约（run_agent 只认这四个键）：
            {"content": str, "reasoning": str,
             "tool_calls": [...], "usage": {"prompt": int, "completion": int}}
        失败一律抛 LLMError（网络/非 200/结构异常），401 单独给中文提示。
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "max_tokens": MAX_TOKENS,
        }
        if self.keep_alive:
            # Ollama 扩展：让模型别 5 分钟就卸载，避免每次冷启动 70s
            payload["keep_alive"] = "1h"
        try:
            r = requests.post(
                self.base_url + "/chat/completions",
                headers={
                    "Authorization": "Bearer " + (self.api_key or ""),
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=LLM_TIMEOUT,
            )
        except requests.RequestException as e:
            raise LLMError("LLM 请求失败（%s）：%s" % (self.base_url, e)) from e
        if r.status_code == 401:
            raise LLMError("API key 无效或未提供（401）—— 检查右侧 api_key 输入")
        if r.status_code != 200:
            raise LLMError("LLM 返回 %s：%s" % (r.status_code, r.text[:300]))
        raw = r.text  # 先取原文：r.json() 失败时 except 里也要能引用，绝不碰可能未绑定的 data
        try:
            data = json.loads(raw)
            msg = data["choices"][0]["message"]
        except Exception as e:
            raise LLMError("响应结构异常：%s" % raw[:300]) from e
        usage = data.get("usage") or {}
        return {
            "content": msg.get("content") or "",
            # 思考模型：Ollama 叫 reasoning，DeepSeek 叫 reasoning_content
            "reasoning": msg.get("reasoning") or msg.get("reasoning_content") or "",
            "tool_calls": normalize_tool_calls(msg.get("tool_calls")),
            "usage": {
                "prompt": usage.get("prompt_tokens") or 0,
                "completion": usage.get("completion_tokens") or 0,
            },
        }

    def stream_chat(self, messages, tools):
        """流式版 chat()（生成器）：yield 归一化 chunk，末帧 `final` = chat() 同形状完整结果。

        chunk 契约（run_agent 只认这三类）：
            {"delta": str}           content 增量
            {"reasoning_delta": str} 思考增量（Ollama `delta.reasoning` / DeepSeek
                                     `delta.reasoning_content` 都归到这，前端只认 kind）
            {"final": {…}}           完整返回：content/reasoning 已拼接、tool_calls 已聚合、usage 已取

        实测（Ollama 0.34.4 /v1）：delta 同时带 content+reasoning；usage 在 finish_reason
        之后的独立帧（`stream_options.include_usage` 形态）；`data: [DONE]` 收尾。
        tool_calls 按 index 流内累积参数碎片，聚合完整才进 final。失败抛 LLMError。
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "max_tokens": MAX_TOKENS,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.keep_alive:
            payload["keep_alive"] = "1h"
        try:
            r = requests.post(
                self.base_url + "/chat/completions",
                headers={
                    "Authorization": "Bearer " + (self.api_key or ""),
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=LLM_TIMEOUT,
                stream=True,
            )
        except requests.RequestException as e:
            raise LLMError("LLM 请求失败（%s）：%s" % (self.base_url, e)) from e
        if r.status_code == 401:
            raise LLMError("API key 无效或未提供（401）—— 检查右侧 api_key 输入")
        if r.status_code != 200:
            raise LLMError("LLM 返回 %s：%s" % (r.status_code, r.text[:300]))

        content_parts, reasoning_parts = [], []
        tc_acc = {}            # index -> {"id", "name", "arguments": 逐段拼接}
        usage = {"prompt": 0, "completion": 0}
        saw_done = False
        try:
            for raw_line in r.iter_lines():
                if not raw_line:
                    continue
                # 不用 decode_unicode：SSE 响应头常缺 charset，自己按 UTF-8 解，避免 latin-1 乱码
                line = (raw_line.decode("utf-8", "replace")
                        if isinstance(raw_line, bytes) else raw_line)
                if not line.startswith("data: "):
                    continue
                data = line[6:].strip()
                if data == "[DONE]":
                    saw_done = True
                    break
                try:
                    ch = json.loads(data)
                except ValueError:
                    continue              # 半帧/脏帧忽略，等下一行
                u = ch.get("usage")
                if u:
                    usage = {"prompt": u.get("prompt_tokens") or 0,
                             "completion": u.get("completion_tokens") or 0}
                for choice in ch.get("choices") or []:
                    delta = choice.get("delta") or {}
                    for key in ("reasoning", "reasoning_content"):  # Ollama / DeepSeek 字段名不同
                        if delta.get(key):
                            reasoning_parts.append(delta[key])
                            yield {"reasoning_delta": delta[key]}
                    if delta.get("content"):
                        content_parts.append(delta["content"])
                        yield {"delta": delta["content"]}
                    for frag in delta.get("tool_calls") or []:
                        slot = tc_acc.setdefault(
                            frag.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        if frag.get("id"):
                            slot["id"] = frag["id"]
                        fn = frag.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
        except requests.RequestException as e:
            raise LLMError("LLM 流中断（%s）：%s" % (self.base_url, e)) from e

        if not saw_done:
            raise LLMError("流式响应提前结束（未收到 [DONE]）")
        tool_calls = normalize_tool_calls(
            [{"id": v["id"],
              "function": {"name": v["name"], "arguments": v["arguments"]}}
             for _, v in sorted(tc_acc.items())])
        yield {"final": {
            "content": "".join(content_parts),
            "reasoning": "".join(reasoning_parts),
            "tool_calls": tool_calls,
            "usage": usage,
        }}


def normalize_base_url(base_url: str) -> str:
    """用户可能粘 'api.openai.com' / '…/v1' / '…/v1/chat/completions'，统一成 '…/v1'。"""
    b = (base_url or "").strip().rstrip("/")
    if b.endswith("/chat/completions"):
        b = b[: -len("/chat/completions")]
    if "/v1" not in b:
        b += "/v1"
    return b


def normalize_tool_calls(raw):
    """把各家 tool_calls 规整成 OpenAI 形状（id/function/name/arguments 字符串）。"""
    out = []
    for i, tc in enumerate(raw or []):
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args or {}, ensure_ascii=False)
        out.append({
            "id": tc.get("id") or "call_%d" % i,
            "type": "function",
            "function": {"name": fn.get("name") or "", "arguments": args},
        })
    return out


def build_backend(spec) -> OpenAICompatBackend:
    """spec: {"type":"ollama"} 或 {"type":"api","base_url":…,"api_key":…,"model":…}

    自定义 API 三个字段各走三级兜底（详见 docs/CONFIG.md）：
        请求体（UI 输入） > 环境变量 MVP_* > 同目录 config.json
    api_key 额外多一级：config.json 里的 apiKeyEnv 指向的环境变量（如 DEMO_API_KEY）。
    """
    t = (spec or {}).get("type", "ollama")
    if t == "ollama":
        return OpenAICompatBackend(OLLAMA["base_url"], OLLAMA["api_key"], OLLAMA["model"],
                                   keep_alive=True)
    if t == "api":
        cfg = load_local_config()
        base = (spec.get("base_url") or os.environ.get("MVP_BASE_URL", "")
                or cfg.get("base_url") or "").strip()
        model = (spec.get("model") or os.environ.get("MVP_MODEL", "")
                 or cfg.get("model") or "").strip()
        key = (spec.get("api_key") or os.environ.get("MVP_API_KEY", "")).strip()
        if not key and cfg.get("api_key_env"):
            key = os.environ.get(cfg["api_key_env"], "").strip()
        if not base or not model:
            raise LLMError("自定义 API 缺少 base_url 或 model"
                           "（可填输入框、设 MVP_BASE_URL/MVP_MODEL，或配置 config.json）")
        if not key:
            hint = ("，或先设置环境变量 %s" % cfg["api_key_env"]) if cfg.get("api_key_env") \
                else "，或先设置环境变量 MVP_API_KEY"
            raise LLMError("自定义 API 缺少 api_key（可填输入框%s）" % hint)
        return OpenAICompatBackend(base, key, model)
    raise LLMError("未知后端类型：%s" % t)


# ---------------------------------------------------------------- 沙箱工具
def _resolve(path: str) -> Path:
    """路径逃逸防线：相对路径 resolve 到 DATA_DIR 内，越界即抛 PermissionError。

    安全模型：先 resolve（把 `../`、符号链接全部展开成绝对路径）再做前缀判断，
    所以 `../../etc/passwd`、`/etc`、`a/../../..` 都会被拦。抛出的异常不会冒泡给
    用户——call_tool 捕获 PermissionError，转成「错误：路径越界（…）」字符串回给模型。
    """
    raw = (path or ".").strip() or "."
    p = Path(raw)
    cand = (p if p.is_absolute() else (DATA_DIR / p)).resolve()
    if cand != DATA_DIR and DATA_DIR not in cand.parents:
        raise PermissionError("路径越界（沙箱仅允许 %s 内）：%s" % (DATA_DIR, path))
    return cand


def tool_list_dir(args):
    """列目录：目录在前文件在后，各按名排序，最多显示 200 项（防长目录刷屏）。"""
    d = _resolve(args.get("path", "."))
    if not d.is_dir():
        return "错误：不是目录 %s" % d
    entries = sorted(d.iterdir(), key=lambda x: (0 if x.is_dir() else 1, x.name.lower()))
    lines = [e.name + ("/" if e.is_dir() else "") for e in entries[:MAX_LIST_ENTRIES]]
    if len(entries) > MAX_LIST_ENTRIES:
        lines.append("… 共 %d 项，仅显示前 %d" % (len(entries), MAX_LIST_ENTRIES))
    return "\n".join(lines) or "（空目录）"


def tool_read_file(args):
    """读文本文件：先探二进制（前 4KB 含 \\x00 即拒），超 MAX_TOOL_RESULT 字符截断。"""
    p = _resolve(args.get("path", ""))
    if not p.is_file():
        return "错误：文件不存在 %s" % p
    data = p.read_bytes()
    if b"\x00" in data[:4096]:
        return "错误：这是二进制文件（%s），无法按文本读取" % p.name
    text = data.decode("utf-8", errors="replace")
    if len(text) > MAX_TOOL_RESULT:
        return text[:MAX_TOOL_RESULT] + "\n\n…[截断，文件共 %d 字符]" % len(text)
    return text


def tool_search(args):
    """正则搜文件内容：跳过 SKIP_DIRS、>2MB 大文件，最多扫 3000 文件 / 50 条命中。

    返回 `相对路径:行号: 行文本`，让模型能直接定位再去 read_file。
    """
    pattern = args.get("pattern", "")
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return "错误：正则表达式无效 %s" % e
    root = _resolve(args.get("path", "."))
    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = [f for f in root.rglob("*") if f.is_file()]
    else:
        return "错误：路径不存在 %s" % root
    hits, scanned = [], 0
    for f in files:
        if any(part in SKIP_DIRS for part in f.parts):
            continue
        scanned += 1
        if scanned > 3000:
            break
        try:
            if f.stat().st_size > 2_000_000:
                continue
            txt = f.read_text("utf-8", errors="ignore")
        except Exception:
            continue
        for i, line in enumerate(txt.splitlines(), 1):
            if rx.search(line):
                try:
                    rel = f.relative_to(DATA_DIR)
                except ValueError:
                    rel = f
                hits.append("%s:%d: %s" % (rel, i, line.strip()[:200]))
                if len(hits) >= MAX_SEARCH_HITS:
                    return "\n".join(hits) + "\n…[命中已达上限 %d 条]" % MAX_SEARCH_HITS
    if not hits:
        return "无命中（已扫描 %d 个文件，模式 %s）" % (scanned, pattern)
    return "\n".join(hits)


def _resolve_write(path: str) -> Path:
    """写沙箱：先过读沙箱（_resolve），再强制落在 <DATA_DIR>/output/ 之内。

    双层模型：DATA_DIR 其余部分对写工具永远只读（保护读语料不被篡改，
    search/read 结果稳定）；写入只进 output/。目录不存在时由调用方 mkdir。
    """
    p = _resolve(path)
    out_root = (DATA_DIR / OUTPUT_DIRNAME).resolve()
    if p != out_root and out_root not in p.parents:
        raise PermissionError("写入仅允许 %s 目录内：%s" % (out_root, path))
    return p


def tool_write_file(args):
    """写文本文件：仅限 output/、默认防覆盖、单次 ≤ MAX_WRITE_BYTES、tmp+rename 原子写。

    一切失败都返回错误字符串给模型（越界/已存在/超限/是目录），不抛出。
    """
    content = args.get("content")
    if not isinstance(content, str):
        return "错误：content 必须是字符串"
    if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
        return "错误：内容超过 %d 字节上限，请拆分或精简" % MAX_WRITE_BYTES
    p = _resolve_write(args.get("path", ""))
    if p.is_dir():
        return "错误：目标是目录 %s" % p
    overwrite = bool(args.get("overwrite", False))
    if p.exists() and not overwrite:
        return "错误：文件已存在（如需覆盖传 overwrite=true）：%s" % p.name
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp-write")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(p)                      # 原子替换，断电/异常不留半截文件
    try:
        rel = p.relative_to(DATA_DIR)
    except ValueError:
        rel = p
    return "已写入 %s（%d 字符）" % (rel, len(content))


TOOL_FUNCS = {"list_dir": tool_list_dir, "read_file": tool_read_file,
              "search_files": tool_search, "write_file": tool_write_file}


def call_tool(name, args):
    """工具分发：未知工具 / 路径越界 / 内部异常一律转成字符串返回给模型，不抛出。

    工具失败是 agent 的正常输入（模型可以换参数重试），不能让一次失败杀死整个循环。
    """
    fn = TOOL_FUNCS.get(name)
    if not fn:
        return "错误：未知工具 %s" % name
    try:
        return fn(args or {})
    except PermissionError as e:
        return "错误：%s" % e
    except Exception as e:
        return "工具异常：%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------- 会话持久化
class SessionStore:
    """会话存储：每会话一个 JSON 文件，原子写，per-session 锁。

    设计要点（业务真用：刷新不丢、多会话不串味）：
    - JSON 文件是唯一事实源；内存不做缓存，每次直接读盘（文件小，够快）
    - save() = 写临时文件 + rename，断电/异常不留半截 JSON
    - lock(sid)：同会话的两次 POST 串行，不同会话并行
    - 持久化保存全量 messages；LLM 视角由 messages_for_llm() 裁窗口
    - 会话文件放 SESSIONS_DIR（默认脚本旁 sessions/，.gitignore 已排除）
    """

    def __init__(self, root: Path = None):
        self.root = Path(root) if root else SESSIONS_DIR
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks = {}
        self._locks_guard = threading.Lock()

    # ---- 基础 CRUD
    def _path(self, sid: str) -> Path:
        # sid 只允许白名单字符，杜绝路径穿越
        if not re.fullmatch(r"s_[0-9a-z_]+", sid or ""):
            raise KeyError("非法会话 id")
        return self.root / (sid + ".json")

    def lock(self, sid: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(sid, threading.Lock())

    def create(self, first_user_msg: str) -> dict:
        now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        sess = {
            "id": "s_%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6]),
            "title": (first_user_msg or "新会话").strip().replace("\n", " ")[:40],
            "created_at": now,
            "updated_at": now,
            "messages": [],
            "runs": [],
        }
        self.save(sess)
        return sess

    def get(self, sid: str) -> dict:
        try:
            p = self._path(sid)
        except KeyError:
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self) -> list:
        """会话摘要，按 updated_at 倒序。坏文件跳过。"""
        out = []
        for p in self.root.glob("*.json"):
            try:
                s = json.loads(p.read_text(encoding="utf-8"))
                out.append({"id": s["id"], "title": s.get("title", ""),
                            "updated_at": s.get("updated_at", ""),
                            "msg_count": len(s.get("messages", []))})
            except (OSError, ValueError, KeyError):
                continue
        out.sort(key=lambda s: s["updated_at"], reverse=True)
        return out

    def delete(self, sid: str) -> bool:
        try:
            p = self._path(sid)
        except KeyError:
            return False
        if not p.is_file():
            return False
        p.unlink()
        with self._locks_guard:
            self._locks.pop(sid, None)
        return True

    def save(self, sess: dict) -> None:
        """原子写：临时文件 + rename。调用方需已持 lock(sid)（或单线程）。"""
        sess["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        p = self._path(sess["id"])
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sess, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(p)

    def prune(self) -> None:
        """启动时把会话数裁到 MAX_SESSIONS（丢最旧）。"""
        items = self.list()
        for s in items[MAX_SESSIONS:]:
            self.delete(s["id"])

    # ---- LLM 视角裁剪
    def messages_for_llm(self, sess: dict) -> list:
        """system + 最近 LLM_WINDOW 条，且只在 user 消息边界裁——
        绝不把 assistant(tool_calls) 与它的 tool 结果拆开（拆了协议就坏）。"""
        msgs = list(sess.get("messages") or [])
        if len(msgs) > LLM_WINDOW:
            msgs = msgs[-LLM_WINDOW:]
            while msgs and msgs[0].get("role") != "user":
                msgs.pop(0)
        return msgs

    @staticmethod
    def trim_messages(msgs: list, maxn: int = MAX_MESSAGES) -> list:
        """按 user 边界从头丢，保证不残留孤儿 tool 消息。"""
        while len(msgs) > maxn and msgs:
            msgs.pop(0)
        while msgs and msgs[0].get("role") != "user":
            msgs.pop(0)
        return msgs


# ---------------------------------------------------------------- Agent 循环（核心）
def run_agent(user_msg: str, backend, emit, *, history=None, on_persist=None,
              stop_event=None):
    """最小 agent 循环。emit(event, data) 把每一步推给 UI。

    history: 之前会话的 messages（OpenAI 形状，已由 SessionStore 裁好窗口）；
    on_persist: 每 append 一条消息就回调一次（Handler 用它写盘）——
    run_agent 本身不依赖 SessionStore，依赖方向保持 HTTP → 循环 → 后端/工具；
    stop_event: threading.Event，POST /api/stop 置位 → 检查点（每轮开始前 +
    每个流 chunk 后）命中就 emit stopped 收尾（不杀线程，半截内容不落盘）。
    """
    def persist(msg):
        if on_persist:
            on_persist(msg)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    def call_llm():
        """一次 LLM 调用，返回 (resp, was_stopped)。

        流式开着且后端有 stream_chat → 逐 chunk emit `token`；流式**起跑前**失败
        自动回退一次非流式（已吐过 token 就不回退，避免时间线重复）。
        """
        if not (STREAM and hasattr(backend, "stream_chat")):
            if stopped():
                return None, True
            return backend.chat(messages, TOOL_SPECS), False
        parts = {"content": [], "reasoning": []}
        emitted = False
        try:
            for chunk in backend.stream_chat(messages, TOOL_SPECS):
                if "final" in chunk:            # 已完成 → 即使刚按了停止也以完成为准
                    return chunk["final"], False
                if stopped():                   # 检查点：chunk 之间可中断
                    return {"content": "".join(parts["content"]),
                            "reasoning": "".join(parts["reasoning"]),
                            "tool_calls": [], "usage": {"prompt": 0, "completion": 0}}, True
                if "delta" in chunk:
                    parts["content"].append(chunk["delta"])
                    emitted = True
                    emit("token", {"kind": "content", "text": chunk["delta"]})
                elif "reasoning_delta" in chunk:
                    parts["reasoning"].append(chunk["reasoning_delta"])
                    emitted = True
                    emit("token", {"kind": "reasoning", "text": chunk["reasoning_delta"]})
            raise LLMError("流式响应未收到 final 帧")
        except LLMError:
            if emitted:
                raise
            return backend.chat(messages, TOOL_SPECS), False   # 起跑失败 → 回退一次

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history or [])
    user_msg_obj = {"role": "user", "content": user_msg}
    messages.append(user_msg_obj)
    persist(user_msg_obj)
    stats = {"turns": 0, "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
             "model": backend.model}
    t0 = time.time()
    empty_retries = 0

    for turn in range(1, MAX_TURNS + 1):
        if stopped():                     # 检查点：每轮开始前
            stats["elapsed"] = round(time.time() - t0, 1)
            emit("stopped", {"stats": dict(stats)})
            return
        stats["turns"] = turn
        emit("step", {"type": "llm_call", "turn": turn, "model": backend.model})
        resp, was_stopped = call_llm()
        if was_stopped:
            stats["elapsed"] = round(time.time() - t0, 1)
            emit("stopped", {"stats": dict(stats)})
            return
        stats["prompt_tokens"] += resp["usage"]["prompt"]
        stats["completion_tokens"] += resp["usage"]["completion"]

        if resp["reasoning"]:
            emit("step", {"type": "reasoning", "turn": turn,
                          "text": resp["reasoning"][:MAX_REASONING_SHOW]})

        if resp["tool_calls"]:
            empty_retries = 0
            assistant_msg = {
                "role": "assistant",
                "content": resp["content"] or "",
                "tool_calls": resp["tool_calls"],
            }
            messages.append(assistant_msg)
            persist(assistant_msg)
            for tc in resp["tool_calls"]:
                fn = tc.get("function", {})
                name = fn.get("name", "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    # 参数坏了就不执行工具，把真实原因回给模型让它自己纠正，
                    # 而不是让工具拿着缺字段的 dict 报「文件不存在」这类误导性错误
                    err = ("错误：工具参数不是合法 JSON（%s），请修正参数后重试"
                           % raw_args[:200])
                    emit("step", {"type": "tool_call", "turn": turn, "name": name,
                                  "args": {"_invalid_json": True}})
                    stats["tool_calls"] += 1
                    emit("step", {"type": "tool_result", "turn": turn, "name": name,
                                  "text": err})
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc.get("id", ""),
                        "name": name,
                        "content": err,
                    }
                    messages.append(tool_msg)
                    persist(tool_msg)
                    continue
                emit("step", {"type": "tool_call", "turn": turn, "name": name, "args": args})
                result = call_tool(name, args)
                stats["tool_calls"] += 1
                emit("step", {"type": "tool_result", "turn": turn, "name": name,
                              "text": result[:MAX_TOOL_RESULT_SHOW]})
                tool_msg = {
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "name": name,
                    "content": result,
                }
                messages.append(tool_msg)
                persist(tool_msg)
            continue

        if not (resp["content"] or "").strip():
            # 模型既不调用工具也不回答 → 重试 1 次，再失败就报错
            empty_retries += 1
            if empty_retries <= 1:
                emit("step", {"type": "note", "turn": turn,
                              "text": "模型返回空内容（无工具调用也无回答），重试一次…"})
                continue
            stats["elapsed"] = round(time.time() - t0, 1)
            emit("error", {"message": "模型连续返回空内容，请切换模型或后端", "stats": stats})
            return

        stats["elapsed"] = round(time.time() - t0, 1)
        final_msg = {"role": "assistant", "content": resp["content"]}
        persist(final_msg)
        emit("final", {"text": resp["content"], "stats": dict(stats)})
        return

    stats["elapsed"] = round(time.time() - t0, 1)
    emit("error", {"message": "达到最大轮数 %d 仍未给出最终答案" % MAX_TURNS, "stats": stats})


# ---------------------------------------------------------------- HTTP 服务
# UI 拆到 static/（P3）：Python 侧只负责读盘与校验，一条命令启动不变
STATIC_DIR = Path(__file__).with_name("static")
STATIC_FILES = {"index.html": "text/html; charset=utf-8",
                "app.js": "application/javascript; charset=utf-8"}

# 全局会话存储（测试用 mock.patch.object(agent_mvp, "STORE", …) 换成临时目录）
STORE = SessionStore()
ACTIVE_RUNS = {}              # sid -> threading.Event：停止按钮的落点（POST /api/stop 置位）
ACTIVE_GUARD = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    """单页应用 HTTP 服务：静态文件 + 健康检查 + 会话 CRUD + POST /api/chat 出 SSE。

    刻意不用框架：路由就几个 if，把「请求进来 → 跑 agent → 事件流回去」这条主干裸露出来。
    """
    protocol_version = "HTTP/1.0"  # SSE 用连接关闭定界，免手工 chunked

    def log_message(self, fmt, *args):
        """覆盖 BaseHTTPRequestHandler 的默认日志：整体静默。

        默认实现会把 requestline 打出来；这里一行都不走，访问日志由
        log_request 单独控制（只记方法/路径/状态/耗时，绝不记 body/header——
        POST /api/chat 的请求体里带着 API key）。
        """
        pass

    def handle_one_request(self):
        """记录请求起始时刻，供 log_request 算耗时。"""
        self._req_t0 = time.time()
        super().handle_one_request()

    def log_request(self, code="-", size="-"):
        """访问日志：`IP "METHOD path 版本" 状态 字节 耗时ms`，只写 stderr。

        只记请求行（方法+路径）与响应状态，不记 body、不记 headers，key 不可能
        出现在日志里。MVP_QUIET=1 可整体静默。
        """
        if QUIET:
            return
        dur_ms = int((time.time() - getattr(self, "_req_t0", time.time())) * 1000)
        sys.stderr.write('%s "%s" %s %s %dms\n' % (
            self.client_address[0], self.requestline, code, size, dur_ms))

    # ---- helpers
    def _send(self, code, ctype, body: bytes):
        """统一写响应三件套：状态码 + Content-Type/Length + Cache-Control，再写 body。"""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        """JSON 响应捷径：ensure_ascii=False 保住中文，code 默认 200 可覆盖 400/404。"""
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False).encode())

    # ---- GET
    def do_GET(self):
        """静态文件 / 健康检查 / 会话查询。"""
        path = self.path.split("?")[0]
        name = {"/": "index.html", "/index.html": "index.html",
                "/app.js": "app.js"}.get(path)
        if name:
            try:
                body = (STATIC_DIR / name).read_bytes()
            except OSError as e:
                self._json({"error": "静态文件缺失 %s/%s：%s" % (STATIC_DIR, name, e)}, 500)
                return
            self._send(200, STATIC_FILES[name], body)
        elif path == "/api/health":
            ver, ok = None, False
            try:
                r = requests.get("http://127.0.0.1:11434/api/version", timeout=2)
                if r.status_code == 200:
                    ver, ok = r.json().get("version"), True
            except Exception:
                pass
            self._json({"ok": True, "ollama": ok, "ollama_version": ver,
                        "data_dir": str(DATA_DIR), "max_turns": MAX_TURNS,
                        # config.json 兜底配置（不含 key 明文），供 UI 预填表单
                        "local_config": load_local_config()})
        elif path == "/api/sessions":
            self._json({"sessions": STORE.list()})
        elif path.startswith("/api/sessions/"):
            sess = STORE.get(path[len("/api/sessions/"):])
            if sess:
                self._json(sess)
            else:
                self._json({"error": "会话不存在"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    # ---- DELETE
    def do_DELETE(self):
        """`DELETE /api/sessions/{id}`：删除一个会话。"""
        path = self.path.split("?")[0]
        if path.startswith("/api/sessions/"):
            ok = STORE.delete(path[len("/api/sessions/"):])
            self._json({"ok": ok} if ok else {"error": "会话不存在"},
                       200 if ok else 404)
        else:
            self._json({"error": "not found"}, 404)

    # ---- POST
    def _post_guard(self) -> bool:
        """POST 共同防线：Content-Type 必须是 JSON（415）+ Origin 白名单（403）。

        跨站「简单请求」无法携带 application/json 头，415 顺带挡掉
        no-cors 驱动式攻击（SECURITY.md §1）；非空 Origin 只放行本机。
        """
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json({"error": "Content-Type 必须是 application/json"}, 415)
            return False
        origin = self.headers.get("Origin")
        if origin:
            allowed = {"http://127.0.0.1:%d" % self.server.server_address[1],
                       "http://localhost:%d" % self.server.server_address[1]}
            if origin not in allowed:
                self._json({"error": "Origin 不允许：%s" % origin}, 403)
                return False
        return True

    def do_POST(self):
        """`POST /api/chat`：建后端（失败→400 JSON）→ 开 SSE → 持锁跑 agent。

        两段式是刻意的：key 缺失这类「进门前就能发现」的错误走普通 JSON，
        只有真正开跑才切到事件流，浏览器端据此区分渲染错误气泡还是时间线。
        """
        path = self.path.split("?")[0]
        if path == "/api/stop":
            # 停止按钮：给该会话的运行中任务置 stop_event（幂等；没在跑也返回 200）
            if not self._post_guard():
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception as e:
                self._json({"error": "请求解析失败：%s" % e}, 400)
                return
            with ACTIVE_GUARD:
                ev = ACTIVE_RUNS.get((body.get("session_id") or "").strip())
            if ev is None:
                self._json({"ok": False, "note": "该会话当前没有运行中的任务"})
            else:
                ev.set()
                self._json({"ok": True})
            return
        if path != "/api/chat":
            self._json({"error": "not found"}, 404)
            return
        if not self._post_guard():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            msg = (body.get("message") or "").strip()
            if not msg:
                raise LLMError("消息为空")
            backend = build_backend(body.get("backend"))
        except LLMError as e:
            # 建后端失败：走普通 JSON 返回（还没开 SSE 流）
            self._json({"error": str(e)}, 400)
            return
        except Exception as e:
            self._json({"error": "请求解析失败：%s" % e}, 400)
            return

        # 会话：带 session_id 则续用（查不到就新建），否则新建
        sid = (body.get("session_id") or "").strip()
        sess = STORE.get(sid) if sid else None
        if sess is None:
            sess = STORE.create(msg)

        # 打开 SSE 流
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(event, data):
            """SSE 单帧写入：`data: {"event":…,"data":…}\\n\\n`，写完立刻 flush。

            每帧一个完整 JSON 对象（浏览器端按 \\n\\n 切帧、剥 `data: ` 前缀再解析）；
            flush 是时间线"逐步长出"的关键，不 flush 会被缓冲到流结束。
            """
            payload = json.dumps({"event": event, "data": data}, ensure_ascii=False)
            self.wfile.write(("data: %s\n\n" % payload).encode("utf-8"))
            self.wfile.flush()

        emit("session", {"id": sess["id"], "title": sess["title"],
                         "created": sess["created_at"]})
        stop_ev = threading.Event()
        with ACTIVE_GUARD:
            ACTIVE_RUNS[sess["id"]] = stop_ev      # 供 POST /api/stop 置位
        try:
            # 同会话串行（两次 POST 不会交叉写盘），异会话并行
            with STORE.lock(sess["id"]):
                history = STORE.messages_for_llm(sess)

                def on_persist(m):
                    sess["messages"].append(m)
                    sess["messages"] = STORE.trim_messages(sess["messages"])
                    STORE.save(sess)

                recorded = {}

                def emit_rec(event, data):
                    if event in ("final", "error", "stopped") and data.get("stats"):
                        recorded["stats"] = data["stats"]
                    emit(event, data)

                run_agent(msg, backend, emit_rec,
                          history=history, on_persist=on_persist,
                          stop_event=stop_ev)
                sess["runs"].append({
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                    "stats": recorded.get("stats"),
                    "user": msg[:80],
                })
                STORE.save(sess)
        except LLMError as e:
            emit("error", {"message": str(e)})
        except BrokenPipeError:
            return  # 用户关了页面
        except Exception as e:
            traceback.print_exc()
            emit("error", {"message": "内部错误：%s: %s" % (type(e).__name__, e)})
        finally:
            with ACTIVE_GUARD:
                ACTIVE_RUNS.pop(sess["id"], None)
            try:
                emit("done", {})
            except Exception:
                pass


def main():
    """入口：校验 static/ → 解析 --port/--no-open → 起 ThreadingHTTPServer。"""
    missing = [n for n in STATIC_FILES if not (STATIC_DIR / n).is_file()]
    if missing:
        print("启动失败：static/ 缺少 %s（期望目录 %s）" % (", ".join(missing), STATIC_DIR))
        sys.exit(1)
    STORE.prune()                      # 启动时把会话数裁到 MAX_SESSIONS
    port = PORT_DEFAULT
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    try:
        srv = ThreadingHTTPServer((HOST, port), Handler)
    except OSError as e:
        print("端口 %d 起不来：%s（换 --port）" % (port, e))
        sys.exit(1)
    url = "http://%s:%d" % (HOST, port)
    print("AI Agent MVP 已启动 → %s" % url)
    print("  DATA_DIR   = %s" % DATA_DIR)
    print("  STATIC     = %s" % STATIC_DIR)
    print("  SESSIONS   = %s" % SESSIONS_DIR)
    print("  后端默认 = Ollama %s @ %s" % (OLLAMA["model"], OLLAMA["base_url"]))
    print("  token 流式 = %s" % ("开" if STREAM else "关（MVP_STREAM=0）"))
    lc = load_local_config()
    print("  本地 config.json = %s" % (
        "加载成功（%s / %s，key 走环境变量 %s）" % (lc["provider"], lc["model"], lc["api_key_env"])
        if lc["loaded"] else "未加载（%s）" % lc["error"]))
    if "--no-open" not in sys.argv:
        import threading, webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n再见")


if __name__ == "__main__":
    main()
