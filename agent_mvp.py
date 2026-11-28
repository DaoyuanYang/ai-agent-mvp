#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Agent MVP —— 单文件本地 Web Agent（原理验证型）

一个不依赖任何 agent 框架的最小 agent：
    LLM + 工具调用循环（≤10 轮） + 3 个只读沙箱工具 + 单页 Web UI（SSE 实时时间线）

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
import time
import traceback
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
    "3. 最终答案用中文，先给结论，再给依据，简洁不啰嗦。"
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
]

SKIP_DIRS = {".git", "node_modules", ".venv", "dist", "build", "__pycache__", ".next"}

# 同目录 config.json：provider 模型快照（DSH 会话所用模型的非敏感参数），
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


TOOL_FUNCS = {"list_dir": tool_list_dir, "read_file": tool_read_file, "search_files": tool_search}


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


# ---------------------------------------------------------------- Agent 循环（核心）
def run_agent(user_msg: str, backend, emit):
    """最小 agent 循环。emit(event: str, data: dict) 把每一步推给 UI。"""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
    stats = {"turns": 0, "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
             "model": backend.model}
    t0 = time.time()
    empty_retries = 0

    for turn in range(1, MAX_TURNS + 1):
        stats["turns"] = turn
        emit("step", {"type": "llm_call", "turn": turn, "model": backend.model})
        resp = backend.chat(messages, TOOL_SPECS)
        stats["prompt_tokens"] += resp["usage"]["prompt"]
        stats["completion_tokens"] += resp["usage"]["completion"]

        if resp["reasoning"]:
            emit("step", {"type": "reasoning", "turn": turn,
                          "text": resp["reasoning"][:MAX_REASONING_SHOW]})

        if resp["tool_calls"]:
            empty_retries = 0
            messages.append({
                "role": "assistant",
                "content": resp["content"] or "",
                "tool_calls": resp["tool_calls"],
            })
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
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.get("id", ""),
                        "name": name,
                        "content": err,
                    })
                    continue
                emit("step", {"type": "tool_call", "turn": turn, "name": name, "args": args})
                result = call_tool(name, args)
                stats["tool_calls"] += 1
                emit("step", {"type": "tool_result", "turn": turn, "name": name,
                              "text": result[:MAX_TOOL_RESULT_SHOW]})
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "name": name,
                    "content": result,
                })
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
        emit("final", {"text": resp["content"], "stats": dict(stats)})
        return

    stats["elapsed"] = round(time.time() - t0, 1)
    emit("error", {"message": "达到最大轮数 %d 仍未给出最终答案" % MAX_TURNS, "stats": stats})


# ---------------------------------------------------------------- HTTP 服务
INDEX_HTML = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Agent MVP · 原理验证</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e6e9ef;--dim:#8b93a7;
--accent:#4f8cff;--ok:#3fbf7f;--warn:#e6b450;--err:#e5534b;--tool:#9d7bff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.6 -apple-system,"PingFang SC",Menlo,monospace;display:flex;flex-direction:column;height:100vh}
header{display:flex;align-items:center;gap:14px;padding:12px 18px;border-bottom:1px solid var(--line);
background:var(--card);flex-wrap:wrap}
h1{font-size:15px;margin:0;font-weight:600}
h1 span{color:var(--dim);font-weight:400;margin-left:8px;font-size:12px}
.chip{font-size:12px;padding:2px 9px;border-radius:999px;background:#20242e;color:var(--dim);
border:1px solid var(--line)}
.chip b{color:var(--fg);font-weight:600}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:5px;background:var(--err)}
.dot.ok{background:var(--ok)}
.backend{display:flex;align-items:center;gap:10px;padding:9px 18px;border-bottom:1px solid var(--line);
background:#12151b;flex-wrap:wrap;font-size:13px}
.backend input[type=text],.backend input[type=password]{background:var(--card);border:1px solid var(--line);
color:var(--fg);padding:5px 8px;border-radius:6px;font-size:12px;width:230px}
.backend label{display:flex;align-items:center;gap:4px;cursor:pointer}
#ollamaInfo{color:var(--dim);font-size:12px}
main{flex:1;overflow-y:auto;padding:16px 18px;display:flex;flex-direction:column;gap:10px}
.msg{max-width:880px;padding:10px 14px;border-radius:10px;white-space:pre-wrap;word-break:break-word}
.msg.user{align-self:flex-end;background:#1c3252;border:1px solid #274a75}
.msg.final{align-self:flex-start;background:var(--card);border:1px solid var(--line)}
.msg.err{align-self:flex-start;background:#2a1517;border:1px solid var(--err);color:#ffb3ae}
.step{align-self:flex-start;max-width:880px;width:100%;background:#12151b;border:1px solid var(--line);
border-left:3px solid var(--accent);border-radius:8px;padding:7px 12px;font-size:12.5px;color:var(--dim)}
.step .t{color:var(--fg)}
.step.tool{border-left-color:var(--tool)}
.step.res{border-left-color:var(--ok)}
.step.note{border-left-color:var(--warn)}
.step pre{margin:5px 0 2px;padding:7px 9px;background:#0c0e12;border-radius:6px;overflow-x:auto;
white-space:pre-wrap;word-break:break-all;color:#c3cad9;font-size:12px;max-height:180px}
details{margin-top:3px}summary{cursor:pointer;color:var(--warn);font-size:12px}
footer{display:flex;gap:9px;padding:12px 18px;border-top:1px solid var(--line);background:var(--card)}
#q{flex:1;background:#0f1115;border:1px solid var(--line);color:var(--fg);padding:10px 12px;
border-radius:8px;font-size:14px}
button{background:var(--accent);border:0;color:#fff;padding:10px 16px;border-radius:8px;cursor:pointer;
font-size:14px;font-weight:600}
button.ghost{background:#242936;color:var(--dim);font-weight:400}
button:disabled{opacity:.5;cursor:not-allowed}
.muted{color:var(--dim)}
</style></head><body>
<header>
  <h1>AI Agent MVP<span>原理验证 · LLM + 工具调用循环 ≤10 轮</span></h1>
  <span class="chip" id="ollamaChip"><span class="dot" id="ollamaDot"></span>Ollama 检测中…</span>
  <span class="chip">轮数 <b id="mTurns">-</b></span>
  <span class="chip">工具调用 <b id="mTools">-</b></span>
  <span class="chip">tokens <b id="mTokens">-</b></span>
  <span class="chip">耗时 <b id="mTime">-</b></span>
</header>
<div class="backend">
  <b class="muted">后端</b>
  <label><input type="radio" name="be" value="ollama" checked>本地 Ollama</label>
  <label><input type="radio" name="be" value="api">自定义 API</label>
  <span id="ollamaInfo">qwen3.8:27b @127.0.0.1:11434</span>
  <span id="apiFields" style="display:none;gap:8px">
    <input type="text" id="baseUrl" placeholder="https://api.deepseek.com（留空用 MVP_BASE_URL）">
    <input type="password" id="apiKey" placeholder="api key（仅内存，不落盘）">
    <input type="text" id="model" placeholder="deepseek-chat">
  </span>
</div>
<main id="timeline">
  <div class="msg final muted">点击右下「▶ 预设任务」跑一次最小验证：agent 会自己 <b>list_dir → read_file</b> 找到你的学习路线图并回答 W3 的 5 个实验。</div>
</main>
<footer>
  <input id="q" placeholder="问点什么，例如：路线图里 W3 网络要做哪几个实验？">
  <button class="ghost" id="preset">▶ 预设任务</button>
  <button id="send">发送</button>
</footer>
<script>
// ---- 0. 基础工具与配置恢复（localStorage 只记 base_url/model/后端类型，key 不落存储）
const $=s=>document.querySelector(s);
const PRESET="我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？";
let busy=false, apiKeyMem="";
const cfg=JSON.parse(localStorage.getItem("mvp_cfg")||"{}");
if(cfg.type){document.querySelector('input[name=be][value='+cfg.type+']').checked=true;}
if(cfg.base)$("#baseUrl").value=cfg.base;
if(cfg.model)$("#model").value=cfg.model;
function toggleApi(){$("#apiFields").style.display=
  document.querySelector('input[name=be]:checked').value==="api"?"flex":"none";}
document.querySelectorAll('input[name=be]').forEach(r=>r.onchange=()=>{toggleApi();saveCfg();});
["baseUrl","model"].forEach(id=>$("#"+id).oninput=saveCfg);
function saveCfg(){localStorage.setItem("mvp_cfg",JSON.stringify({
  type:document.querySelector('input[name=be]:checked').value,
  base:$("#baseUrl").value,model:$("#model").value}));}
toggleApi();
$("#apiKey").oninput=e=>{apiKeyMem=e.target.value;};  // key 只进内存，不进 localStorage
// ---- 1. 健康检查：Ollama 状态点亮顶栏圆点；local_config 用来预填自定义 API 表单
fetch("/api/health").then(r=>r.json()).then(h=>{
  $("#ollamaDot").className="dot"+(h.ollama?" ok":"");
  $("#ollamaChip").lastChild.textContent=h.ollama?("Ollama 在线 "+h.ollama_version):"Ollama 未启动";
  const lc=h.local_config;               // config.json 兜底：仅在本地无记录时预填
  if(lc&&lc.loaded){
    if(!cfg.base&&lc.base_url)$("#baseUrl").value=lc.base_url;
    if(!cfg.model&&lc.model)$("#model").value=lc.model;
    if(lc.api_key_env)$("#apiKey").placeholder="留空则用服务端环境变量 "+lc.api_key_env;
  }
}).catch(()=>{});
// ---- 2. 渲染：所有用户/模型内容都过 esc() 转义后再进 innerHTML（防注入）
function el(html){const d=document.createElement("div");d.innerHTML=html.trim();return d.firstChild;}
function esc(s){return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;");}
function scroll(){const m=$("#timeline");m.scrollTop=m.scrollHeight;}
function add(html){$("#timeline").appendChild(el(html));scroll();}
function metrics(s){
  $("#mTurns").textContent=s.turns;$("#mTools").textContent=s.tool_calls;
  $("#mTokens").textContent=(s.prompt_tokens||0)+(s.completion_tokens||0);
  $("#mTime").textContent=(s.elapsed||0)+"s";
}
// ---- 3. SSE 事件分发：step 上时间线，final/error 填顶栏指标，done 解锁按钮
function handle(ev,d){
  if(ev==="step"){
    if(d.type==="llm_call")add('<div class="step">⚙ 第 <span class="t">'+d.turn+
      '</span> 轮 · 调用模型 <span class="t">'+esc(d.model)+'</span></div>');
    else if(d.type==="reasoning")add('<div class="step">🧠 <details><summary>模型思考片段</summary>'+
      esc(d.text)+'</details></div>');
    else if(d.type==="tool_call")add('<div class="step tool">🔧 第 '+d.turn+' 轮 · 工具 '+
      '<span class="t">'+esc(d.name)+'</span><pre>'+esc(JSON.stringify(d.args,null,2))+'</pre></div>');
    else if(d.type==="tool_result")add('<div class="step res">📤 '+esc(d.name)+' 返回<pre>'+
      esc(d.text)+'</pre></div>');
    else if(d.type==="note")add('<div class="step note">⚠ '+esc(d.text)+'</div>');
  }else if(ev==="final"){
    add('<div class="msg final">'+esc(d.text)+'</div>');metrics(d.stats);
  }else if(ev==="error"){
    add('<div class="msg err">✕ '+esc(d.message)+'</div>');if(d.stats)metrics(d.stats);
  }else if(ev==="done"){busy=false;$("#send").disabled=false;$("#preset").disabled=false;}
}
function stop(){busy=false;$("#send").disabled=false;$("#preset").disabled=false;}
// ---- 4. 发送与 SSE 解析：POST /api/chat，按 \n\n 切帧、data: 前缀取 JSON
//    content-type 是 application/json 说明进门前就失败（如缺 key），直接弹错误气泡
async function send(msg){
  if(busy||!msg.trim())return;busy=true;$("#send").disabled=true;$("#preset").disabled=true;
  add('<div class="msg user">'+esc(msg)+'</div>');
  $("#mTurns").textContent=$("#mTools").textContent=$("#mTokens").textContent=$("#mTime").textContent="-";
  const be=document.querySelector('input[name=be]:checked').value;
  if(be==="api"&&!apiKeyMem)apiKeyMem=$("#apiKey").value;
  const body={message:msg,backend:be==="ollama"?{type:"ollama"}:{type:"api",
    base_url:$("#baseUrl").value,api_key:apiKeyMem,model:$("#model").value}};
  try{
    const resp=await fetch("/api/chat",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const ct=resp.headers.get("content-type")||"";
    if(ct.includes("application/json")){           // 建后端失败：400 JSON，不是 SSE 流
      const j=await resp.json().catch(()=>({}));
      add('<div class="msg err">✕ '+esc(j.error||("HTTP "+resp.status))+'</div>');
      stop();return;
    }
    const reader=resp.body.getReader(),dec=new TextDecoder();let buf="";
    while(true){const{done,value}=await reader.read();if(done)break;
      buf+=dec.decode(value,{stream:true});
      let i;while((i=buf.indexOf("\n\n"))>=0){const chunk=buf.slice(0,i);buf=buf.slice(i+2);
        for(const line of chunk.split("\n"))
          if(line.startsWith("data: ")){try{const m=JSON.parse(line.slice(6));handle(m.event,m.data);}
            catch(e){}}}}
  }catch(e){add('<div class="msg err">✕ 请求失败：'+esc(e)+'</div>');}
  stop();
}
// ---- 5. 事件绑定：发送 / 预设任务 / 回车发送（Shift+Enter 换行）
$("#send").onclick=()=>{const v=$("#q").value;$("#q").value="";send(v);};
$("#preset").onclick=()=>send(PRESET);
$("#q").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();
  $("#send").click();}});
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    """单页应用 HTTP 服务：GET 出 HTML/健康检查，POST /api/chat 出 SSE 事件流。

    刻意不用框架：路由就三个 if，把「请求进来 → 跑 agent → 事件流回去」这条主干裸露出来。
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
        """`/` → 内嵌 UI；`/api/health` → 本服务 + Ollama 存活探测（2s 超时）。"""
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", INDEX_HTML.encode())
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
        else:
            self._json({"error": "not found"}, 404)

    # ---- POST
    def do_POST(self):
        """`POST /api/chat`：先建后端（失败→400 JSON），成功才开 SSE 流跑 agent。

        两段式是刻意的：key 缺失这类「进门前就能发现」的错误走普通 JSON，
        只有真正开跑才切到事件流，浏览器端据此区分渲染错误气泡还是时间线。
        """
        if self.path.split("?")[0] != "/api/chat":
            self._json({"error": "not found"}, 404)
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

        try:
            run_agent(msg, backend, emit)
        except LLMError as e:
            emit("error", {"message": str(e)})
        except BrokenPipeError:
            return  # 用户关了页面
        except Exception as e:
            traceback.print_exc()
            emit("error", {"message": "内部错误：%s: %s" % (type(e).__name__, e)})
        finally:
            try:
                emit("done", {})
            except Exception:
                pass


def main():
    """入口：解析 --port/--no-open，起 ThreadingHTTPServer（失败提示换端口）。"""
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
    print("  DATA_DIR = %s" % DATA_DIR)
    print("  后端默认 = Ollama %s @ %s" % (OLLAMA["model"], OLLAMA["base_url"]))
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
