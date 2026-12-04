#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流式 + 停止测试：stream_chat 聚合 / token 事件 / 回退 / stop 检查点。

零网络：stream_chat 用 mock 的 requests.post（FakeResp 回放 SSE 行）；
run_agent 用内存 StreamBackend（不发真请求）。
用法：python3 -m unittest test_stream -v   （或 discover 统一入口）
"""
import unittest
from unittest import mock

import agent_mvp
from agent_mvp import LLMError, OpenAICompatBackend, run_agent
from scripted_backend import ScriptedBackend, final


def make_backend():
    return OpenAICompatBackend("http://127.0.0.1:1/v1", "k", "m")


class FakeResp:
    """替身 requests.Response：只回放 iter_lines。"""

    def __init__(self, lines, status=200, text=""):
        self.status_code = status
        self.text = text
        self._lines = lines

    def iter_lines(self):
        for l in self._lines:
            yield l.encode("utf-8") if isinstance(l, str) else l


def sse(*objs):
    """对象 → SSE data 行列表，末尾 [DONE]。"""
    import json
    return ["data: " + json.dumps(o, ensure_ascii=False) for o in objs] + ["data: [DONE]"]


class StreamBackend:
    """run_agent 用的流式假后端：按脚本吐 chunk，可中途抛错/执行副作用。"""

    model = "fake-stream"

    def __init__(self, chunks):
        self.chunks = chunks
        self.stream_calls = 0
        self.chat_calls = 0

    def stream_chat(self, messages, tools):
        self.stream_calls += 1
        for c in self.chunks:
            if callable(c):
                c()                      # 副作用钩子（如置位 stop_event）
                continue
            if isinstance(c, Exception):
                raise c
            yield c

    def chat(self, messages, tools):
        self.chat_calls += 1
        return {"content": "非流式回退答案", "reasoning": "", "tool_calls": [],
                "usage": {"prompt": 1, "completion": 2}}


def run_streamed(chunks, stop_event=None):
    events = []
    backend = StreamBackend(chunks)
    run_agent("问题", backend, lambda e, d: events.append((e, d)),
              stop_event=stop_event)
    return events, backend


class StreamChatTest(unittest.TestCase):
    """stream_chat：SSE 解析 + 三类字段归一化 + tool_calls 聚合。"""

    def test_assembles_content_reasoning_toolcalls_usage(self):
        lines = sse(
            {"choices": [{"delta": {"role": "assistant", "reasoning": "思考"}}]},
            {"choices": [{"delta": {"reasoning_content": "续"}}]},   # DeepSeek 字段名
            {"choices": [{"delta": {"content": "你"}}]},
            {"choices": [{"delta": {"content": "好"}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1",
                 "function": {"name": "list_dir", "arguments": '{"pa'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": 'th":"."}'}}]}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
        )
        with mock.patch.object(agent_mvp.requests, "post",
                               return_value=FakeResp(lines)):
            chunks = list(make_backend().stream_chat([{"role": "user", "content": "x"}], []))

        deltas = [c for c in chunks if "delta" in c]
        reason = [c for c in chunks if "reasoning_delta" in c]
        self.assertEqual("".join(c["delta"] for c in deltas), "你好")
        self.assertEqual("".join(c["reasoning_delta"] for c in reason), "思考续")
        fin = chunks[-1]["final"]
        self.assertEqual(fin["content"], "你好")
        self.assertEqual(fin["reasoning"], "思考续")
        self.assertEqual(len(fin["tool_calls"]), 1)
        self.assertEqual(fin["tool_calls"][0]["function"]["name"], "list_dir")
        self.assertEqual(fin["tool_calls"][0]["function"]["arguments"], '{"path":"."}')
        self.assertEqual(fin["usage"], {"prompt": 7, "completion": 3})

    def test_http_error_raises_llmerror(self):
        with mock.patch.object(agent_mvp.requests, "post",
                               return_value=FakeResp([], status=500, text="boom")):
            with self.assertRaises(LLMError):
                list(make_backend().stream_chat([], []))

    def test_missing_done_raises(self):
        lines = ["data: " + '{"choices":[{"delta":{"content":"半"}}]}']  # 无 [DONE]
        with mock.patch.object(agent_mvp.requests, "post",
                               return_value=FakeResp(lines)):
            with self.assertRaises(LLMError):
                list(make_backend().stream_chat([], []))


class RunAgentStreamTest(unittest.TestCase):
    """run_agent × 流式：token 事件 / 回退 / 停止检查点。"""

    def test_emits_token_events_then_final(self):
        events, be = run_streamed([
            {"reasoning_delta": "想"},
            {"delta": "答"},
            {"delta": "案"},
            {"final": {"content": "答案", "reasoning": "想", "tool_calls": [],
                       "usage": {"prompt": 3, "completion": 2}}},
        ])
        names = [e for e, _ in events]
        tokens = [d for e, d in events if e == "token"]
        self.assertEqual([t["kind"] for t in tokens], ["reasoning", "content", "content"])
        self.assertEqual([t["text"] for t in tokens], ["想", "答", "案"])
        self.assertEqual(names[0], "step")            # llm_call 仍先发
        self.assertIn("final", names)
        self.assertNotIn("error", names)
        finals = [d for e, d in events if e == "final"]
        self.assertEqual(finals[0]["text"], "答案")
        self.assertEqual(finals[0]["stats"]["prompt_tokens"], 3)
        self.assertEqual(be.chat_calls, 0)

    def test_stream_start_failure_falls_back_once(self):
        def boom(messages, tools):
            raise LLMError("起跑失败")
        be = StreamBackend([])
        be.stream_chat = boom
        events = []
        run_agent("问题", be, lambda e, d: events.append((e, d)))
        self.assertEqual(be.chat_calls, 1)            # 回退一次
        self.assertNotIn("token", [e for e, _ in events])
        finals = [d for e, d in events if e == "final"]
        self.assertEqual(finals[0]["text"], "非流式回退答案")

    def test_stream_break_after_tokens_does_not_fallback(self):
        """已吐 token 再断流 → 不回退（防时间线重复），异常直接上抛。"""
        be = StreamBackend([{"delta": "半"}, LLMError("中断")])
        with self.assertRaises(LLMError):
            run_agent("问题", be, lambda e, d: None)
        self.assertEqual(be.chat_calls, 0)

    def test_stop_mid_stream_emits_stopped(self):
        import threading
        ev = threading.Event()
        events, _ = run_streamed(
            [{"delta": "半句"}, ev.set, {"delta": "不该出现"},
             {"final": {"content": "x", "reasoning": "", "tool_calls": [],
                        "usage": {"prompt": 0, "completion": 0}}}],
            stop_event=ev)
        names = [e for e, _ in events]
        self.assertIn("stopped", names)
        self.assertNotIn("final", names)
        self.assertNotIn("error", names)
        tokens = [d for e, d in events if e == "token"]
        self.assertEqual([t["text"] for t in tokens], ["半句"])   # 停止后不再吐
        stopped = [d for e, d in events if e == "stopped"][0]
        self.assertIn("stats", stopped)

    def test_stop_before_first_turn(self):
        import threading
        ev = threading.Event()
        ev.set()
        events, be = run_streamed([], stop_event=ev)
        self.assertEqual([e for e, _ in events], ["stopped"])      # 连 llm_call 都没有
        self.assertEqual(be.stream_calls, 0)

    def test_non_stream_backend_emits_no_tokens(self):
        events = []
        run_agent("问题", ScriptedBackend([final("答案")]),
                  lambda e, d: events.append((e, d)))
        self.assertNotIn("token", [e for e, _ in events])

    def test_stream_disabled_uses_chat(self):
        with mock.patch.object(agent_mvp, "STREAM", False):
            events, be = run_streamed([
                {"delta": "不会被用"},
                {"final": {"content": "x", "reasoning": "", "tool_calls": [],
                           "usage": {"prompt": 0, "completion": 0}}},
            ])
        self.assertEqual(be.stream_calls, 0)
        self.assertEqual(be.chat_calls, 1)
        self.assertNotIn("token", [e for e, _ in events])
        finals = [d for e, d in events if e == "final"]
        self.assertEqual(finals[0]["text"], "非流式回退答案")


if __name__ == "__main__":
    unittest.main(verbosity=2)
