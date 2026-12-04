#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent 循环（run_agent）单测：事件序 / 重试 / 轮数上限 / stats / 坏参数。

零网络：全部走 scripted_backend.ScriptedBackend。
用法：python3 -m unittest test_core -v   （或 discover 统一入口）
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_mvp
from agent_mvp import run_agent
from scripted_backend import ScriptedBackend, empty, final, tool_call


def run_scripted(responses):
    """跑一个脚本后端，返回 (events, backend)。DATA_DIR 指向空临时目录（工具不碰真实 workspace）。"""
    events = []
    backend = ScriptedBackend(responses)
    with tempfile.TemporaryDirectory() as td, \
            mock.patch.object(agent_mvp, "DATA_DIR", Path(td).resolve()):
        run_agent("测试问题", backend, lambda e, d: events.append((e, d)))
    return events, backend


def steps_of(events):
    return [d for e, d in events if e == "step"]


class LoopTest(unittest.TestCase):
    def test_normal_tool_loop_event_order(self):
        """正常轨迹：llm_call → tool_call → tool_result → … → final。"""
        events, _ = run_scripted([
            tool_call("search_files", {"pattern": "W3"}),
            final("答案"),
        ])
        kinds = [(e, d.get("type")) for e, d in events if e in ("step", "final")]
        self.assertEqual(kinds, [
            ("step", "llm_call"),
            ("step", "tool_call"),
            ("step", "tool_result"),
            ("step", "llm_call"),
            ("final", None),
        ])
        # tool_call 的 args 是解析后的 dict，不是字符串
        tc = [d for e, d in events if e == "step" and d.get("type") == "tool_call"][0]
        self.assertEqual(tc["args"], {"pattern": "W3"})

    def test_tool_message_appended_for_model(self):
        """工具结果必须以 role=tool 消息回填给模型（下一次调用能看到）。"""
        events, backend = run_scripted([
            tool_call("list_dir", {"path": "."}),
            final("答案"),
        ])
        second_call_msgs = backend.calls[1]
        tool_msgs = [m for m in second_call_msgs if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertEqual(tool_msgs[0]["name"], "list_dir")
        self.assertTrue(tool_msgs[0]["content"])

    def test_empty_content_retry_once_then_error(self):
        """空内容重试 1 次，再空 → error（带 stats）。"""
        events, _ = run_scripted([empty(), empty()])
        errors = [d for e, d in events if e == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("空内容", errors[0]["message"])
        self.assertIn("stats", errors[0])
        # 中间有一条 note 说明在重试
        notes = [d for e, d in events if e == "step" and d.get("type") == "note"]
        self.assertEqual(len(notes), 1)
        self.assertIn("重试", notes[0]["text"])

    def test_max_turns_error(self):
        """一直调工具不给答案 → 达到 MAX_TURNS 报错。"""
        with mock.patch.object(agent_mvp, "MAX_TURNS", 3):
            events, _ = run_scripted([tool_call("list_dir", {})] * 5)
        errors = [d for e, d in events if e == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("最大轮数", errors[0]["message"])
        llm_calls = [d for e, d in events
                     if e == "step" and d.get("type") == "llm_call"]
        self.assertEqual(len(llm_calls), 3)

    def test_stats_accumulate(self):
        """prompt/completion tokens 按调用累加，turns/tool_calls 计数正确。"""
        responses = [
            dict(tool_call("list_dir", {}),
                 usage={"prompt": 100, "completion": 10}),
            dict(tool_call("read_file", {"path": "a.md"}),
                 usage={"prompt": 200, "completion": 20}),
            dict(final("答完了"), usage={"prompt": 50, "completion": 30}),
        ]
        events, _ = run_scripted(responses)
        finals = [d for e, d in events if e == "final"]
        self.assertEqual(len(finals), 1)
        stats = finals[0]["stats"]
        self.assertEqual(stats["turns"], 3)
        self.assertEqual(stats["tool_calls"], 2)
        self.assertEqual(stats["prompt_tokens"], 350)
        self.assertEqual(stats["completion_tokens"], 60)
        self.assertEqual(stats["model"], "scripted-mock")
        self.assertIn("elapsed", stats)

    def test_invalid_tool_json_returns_error_to_model(self):
        """工具参数不是合法 JSON：不执行工具，把真实原因回给模型。"""
        events, backend = run_scripted([
            {"content": "", "reasoning": "",
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "read_file",
                                          "arguments": "{not json"}}]},
            final("纠正后"),
        ])
        # 没有产生 tool_result 之外的执行痕迹：工具没被真调（read_file 不在断言里，
        # 关键是回给模型的 content 是 JSON 解析错误）
        second_call = backend.calls[1]
        tool_msgs = [m for m in second_call if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("不是合法 JSON", tool_msgs[0]["content"])
        self.assertIn("not json", tool_msgs[0]["content"])
        # 时间线上的 tool_call 标记为 invalid，而不是伪装成正常调用
        tcs = [d for e, d in events if e == "step" and d.get("type") == "tool_call"]
        self.assertTrue(tcs[0]["args"].get("_invalid_json"))
        # 最终仍能正常收尾
        self.assertEqual([e for e, _ in events][-1], "final")

    def test_final_still_emitted_with_reasoning_step(self):
        """有 reasoning 的最终回答：先 reasoning step，再 final 全文。"""
        events, _ = run_scripted([final("最终", reasoning="想想…")])
        types = [d.get("type") for e, d in events if e == "step"]
        self.assertIn("reasoning", types)
        reasoning = [d for e, d in events
                     if e == "step" and d.get("type") == "reasoning"][0]
        self.assertEqual(reasoning["text"], "想想…")
        finals = [d for e, d in events if e == "final"]
        self.assertEqual(finals[0]["text"], "最终")


if __name__ == "__main__":
    unittest.main(verbosity=2)
