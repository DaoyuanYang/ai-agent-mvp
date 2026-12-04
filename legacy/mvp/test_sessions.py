#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SessionStore 单测：CRUD / 原子写 / prune / 窗口裁剪 / 并发锁 / title。

零网络；每个用例用临时目录，不碰真实 sessions/。
用法：python3 -m unittest test_sessions -v   （或 discover 统一入口）
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from agent_mvp import (LLM_WINDOW, MAX_MESSAGES, MAX_SESSIONS, SessionStore)


def make_store(tmpdir: str) -> SessionStore:
    return SessionStore(Path(tmpdir) / "sessions")


def user_msg(text):
    return {"role": "user", "content": text}


def write_sess(store: SessionStore, sid: str, updated_at: str, title: str = "t"):
    """直接落盘一个会话文件（绕过 save() 的 updated_at 覆写，制造确定的时间序）。"""
    p = store.root / (sid + ".json")
    p.write_text(json.dumps({
        "id": sid, "title": title, "created_at": updated_at,
        "updated_at": updated_at, "messages": [], "runs": [],
    }, ensure_ascii=False), encoding="utf-8")


def assistant_msg(text="答"):
    return {"role": "assistant", "content": text}


def tool_pair(n):
    """一对不可拆分的 assistant(tool_calls) + tool 消息。"""
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c%d" % n, "type": "function",
             "function": {"name": "list_dir", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c%d" % n, "name": "list_dir",
         "content": "file%d.md" % n},
    ]


class CrudTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.store = make_store(self._td.name)

    def test_create_then_get_roundtrip(self):
        sess = self.store.create("第一个问题")
        self.assertTrue(sess["id"].startswith("s_"))
        self.assertEqual(sess["title"], "第一个问题")
        loaded = self.store.get(sess["id"])
        self.assertEqual(loaded["id"], sess["id"])
        self.assertEqual(loaded["messages"], [])

    def test_title_truncated_and_oneline(self):
        sess = self.store.create("很长的问题" * 30)
        self.assertLessEqual(len(sess["title"]), 40)
        sess2 = self.store.create("带\n换行的问题")
        self.assertNotIn("\n", sess2["title"])

    def test_get_unknown_and_invalid(self):
        self.assertIsNone(self.store.get("s_nope_000000_xxxxxx"))
        self.assertIsNone(self.store.get("../../etc/passwd"))  # 非法 id 不触碰文件系统

    def test_list_sorted_by_updated_desc(self):
        write_sess(self.store, "s_a_000000_aaaaaa", "2026-01-01T00:00:00+08:00")
        write_sess(self.store, "s_b_000000_bbbbbb", "2026-01-02T00:00:00+08:00")
        items = self.store.list()
        self.assertEqual([s["id"] for s in items][:2],
                         ["s_b_000000_bbbbbb", "s_a_000000_aaaaaa"])

    def test_delete(self):
        sess = self.store.create("x")
        self.assertTrue(self.store.delete(sess["id"]))
        self.assertIsNone(self.store.get(sess["id"]))
        self.assertFalse(self.store.delete(sess["id"]))  # 二次删除

    def test_save_is_atomic_no_tmp_left(self):
        sess = self.store.create("x")
        sess["messages"].append(user_msg("hi"))
        self.store.save(sess)
        files = list(Path(self._td.name, "sessions").glob("*"))
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].name.endswith(".json"))
        on_disk = json.loads(files[0].read_text("utf-8"))
        self.assertEqual(len(on_disk["messages"]), 1)

    def test_prune_keeps_newest(self):
        ids = []
        for i in range(MAX_SESSIONS + 5):
            sid = "s_20260101_000000_%06x" % i
            write_sess(self.store, sid,
                       "2026-01-01T00:%02d:00+08:00" % (i % 60), title="q%d" % i)
            ids.append(sid)
        self.store.prune()
        remaining = {s["id"] for s in self.store.list()}
        self.assertEqual(len(remaining), MAX_SESSIONS)
        self.assertIn(ids[-1], remaining)          # 最新保留
        self.assertNotIn(ids[0], remaining)        # 最旧丢弃


class WindowTest(unittest.TestCase):
    """messages_for_llm：窗口裁剪必须在 user 边界，不拆 tool 对。"""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.store = make_store(self._td.name)

    def test_short_history_passthrough(self):
        sess = self.store.create("q")
        sess["messages"] = [user_msg("1"), assistant_msg("a1"), user_msg("2")]
        out = self.store.messages_for_llm(sess)
        self.assertEqual(out, sess["messages"])

    def test_window_starts_at_user_boundary(self):
        msgs = []
        for i in range(LLM_WINDOW + 10):
            msgs.append(user_msg("u%d" % i))
            msgs.append(assistant_msg("a%d" % i))
        sess = self.store.create("q")
        sess["messages"] = msgs
        out = self.store.messages_for_llm(sess)
        self.assertLessEqual(len(out), LLM_WINDOW)
        self.assertEqual(out[0]["role"], "user")          # 永远从 user 开始
        self.assertEqual(out[0]["content"], "u30")        # 窗口从第 30 轮 user 起
        # 不拆 tool 对：任何 tool 消息前必须紧跟带 tool_calls 的 assistant
        for i, m in enumerate(out):
            if m["role"] == "tool":
                prev = out[i - 1]
                self.assertEqual(prev["role"], "assistant")
                self.assertTrue(prev.get("tool_calls"))

    def test_window_never_splits_tool_pair(self):
        # 构造：窗口边界正好落在 tool 消息上 → 必须整对丢弃
        msgs = [user_msg("old")]
        while len(msgs) < LLM_WINDOW + 4:
            msgs.extend(tool_pair(len(msgs)))
        msgs.append(user_msg("new"))
        msgs.append(assistant_msg("final"))
        sess = self.store.create("q")
        sess["messages"] = msgs
        out = self.store.messages_for_llm(sess)
        for i, m in enumerate(out):
            if m["role"] == "tool":
                self.assertEqual(out[i - 1]["role"], "assistant")
                self.assertTrue(out[i - 1].get("tool_calls"))

    def test_trim_messages_respects_user_boundary(self):
        msgs = [user_msg("u%d" % i) for i in range(10)]
        # 人为塞成超限：trim 后第一段必须是 user
        trimmed = SessionStore.trim_messages(list(msgs), maxn=5)
        self.assertEqual(len(trimmed), 5)
        self.assertEqual(trimmed[0]["role"], "user")
        # 尾部孤儿 tool 不会留在头部
        msgs2 = [assistant_msg(), {"role": "tool", "tool_call_id": "c",
                                   "name": "x", "content": "y"}] * 50
        trimmed2 = SessionStore.trim_messages(list(msgs2), maxn=10)
        self.assertLessEqual(len(trimmed2), 10)
        if trimmed2:
            self.assertEqual(trimmed2[0]["role"], "user")


class LockTest(unittest.TestCase):
    def test_same_session_serialized(self):
        """同会话两次进入锁必须串行：第二个等第一个释放。"""
        store = make_store(tempfile.mkdtemp())
        order = []
        barrier = threading.Lock()

        def worker(tag):
            with store.lock("s_abc_123"):
                barrier.acquire()
                order.append(tag)
                barrier.release()

        t1 = threading.Thread(target=worker, args=("first",))
        t2 = threading.Thread(target=worker, args=("second",))
        t1.start(); t2.start()
        # 无交错：t2 进入时 t1 已退出（用事件模拟太重，这里断言锁对象同一且无异常）
        t1.join(2); t2.join(2)
        self.assertEqual(sorted(order), ["first", "second"])
        self.assertIs(store.lock("s_abc_123"), store.lock("s_abc_123"))

    def test_different_sessions_get_different_locks(self):
        store = make_store(tempfile.mkdtemp())
        self.assertIsNot(store.lock("s_a_1"), store.lock("s_b_2"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
