#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ScriptedBackend —— 离线脚本化 LLM 后端（smoke test 与单测共用）。

按预定序列返回响应，零网络、零模型、零 API key：
    - smoke_test 默认模式：search_files → read_file → final(含 tcpdump)
    - test_core / test_stream：空内容、超轮数、任意事件序列

只实现 `chat(messages, tools)`，**刻意不实现 stream_chat**——
这恰好覆盖 run_agent 的「非流式回退路径」。
"""
from __future__ import annotations

import copy


def tool_call(name: str, args: dict) -> dict:
    """构造一条「模型要调工具」的脚本响应。"""
    return {"content": "", "reasoning": "",
            "tool_calls": [{"id": "call_%s" % name, "type": "function",
                            "function": {"name": name,
                                         "arguments": _dumps(args)}}]}


def final(text: str, reasoning: str = "") -> dict:
    """构造一条「最终答案」的脚本响应。"""
    return {"content": text, "reasoning": reasoning, "tool_calls": []}


def empty() -> dict:
    """构造一条「既不调工具也不回答」的空响应（测重试逻辑用）。"""
    return {"content": "", "reasoning": "", "tool_calls": []}


def _dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


class ScriptedBackend:
    """按脚本依次返回响应的假后端。每次调用记录收到的 messages 供断言。"""

    def __init__(self, responses, model: str = "scripted-mock"):
        self._responses = [copy.deepcopy(r) for r in responses]
        self.model = model
        self.calls = []  # 每次 chat 收到的 messages 快照

    def chat(self, messages, tools):
        self.calls.append(copy.deepcopy(list(messages)))
        if not self._responses:
            # 脚本耗尽：当作模型直接给答案，避免测试莫名崩
            return final("（脚本已耗尽）")
        resp = self._responses.pop(0)
        usage = resp.get("usage") or {"prompt": 10, "completion": 5}
        return {
            "content": resp.get("content") or "",
            "reasoning": resp.get("reasoning") or "",
            "tool_calls": copy.deepcopy(resp.get("tool_calls") or []),
            "usage": dict(usage),
        }


def smoke_script():
    """smoke_test 的标准脚本：定位文件 → 读文件 → 答出 W3 实验。

    断言依据（与 workspace/IT基础设施学习路线图.md 一致）：
    路线图「W3 网络（本周重点）」小节共 5 个实验，其中实验 1 是
    「TCP 三次握手抓包（tcpdump / Wireshark）」——final 必须含 tcpdump/抓包。
    """
    return [
        tool_call("search_files", {"pattern": "W3|tcpdump"}),
        tool_call("read_file", {"path": "IT基础设施学习路线图.md"}),
        final("W3 网络本周 5 个实验：① TCP 三次握手抓包（tcpdump/Wireshark）"
              "② DNS 解析链路追踪 ③ 子网划分练习 ④ HTTP 请求排障 ⑤ 端口与防火墙。"
              "重点是用 tcpdump 抓完整握手与挥手，标注 SYN/SYN-ACK/ACK。"),
    ]
