#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP 层集成测试：真起 ThreadingHTTPServer(port=0) 打真请求。

覆盖：静态文件 / health / 400 家族 / 415 Content-Type / SSE 帧格式 /
session 首帧 / 会话 CRUD / 多轮历史回填。
零外网：build_backend 被 mock 成 ScriptedBackend；Ollama 探活失败无妨。
用法：python3 -m unittest test_http -v   （或 discover 统一入口）
"""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import agent_mvp
from agent_mvp import Handler, SessionStore, ThreadingHTTPServer
from scripted_backend import ScriptedBackend, final, tool_call


def parse_sse(body: str):
    """按 data: 前缀 + \n\n 切帧，返回 [(event, data), …]。"""
    out = []
    for chunk in body.split("\n\n"):
        for line in chunk.split("\n"):
            if line.startswith("data: "):
                m = json.loads(line[6:])
                out.append((m["event"], m["data"]))
    return out


class HttpTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.store = SessionStore(Path(cls._td.name) / "sessions")
        cls._patches = [
            mock.patch.object(agent_mvp, "STORE", cls.store),
            mock.patch.object(agent_mvp, "build_backend", cls._fake_build),
        ]
        for p in cls._patches:
            p.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @staticmethod
    def _fake_build(spec):
        """替身后端：保持 build_backend 的类型校验，其余一律给脚本后端。"""
        t = (spec or {}).get("type", "ollama")
        if t not in ("ollama", "api"):
            raise agent_mvp.LLMError("未知后端类型：%s" % t)
        if t == "api":
            # 模拟缺 key 的进门前失败
            if not (spec or {}).get("api_key"):
                raise agent_mvp.LLMError("自定义 API 缺少 api_key")
        return ScriptedBackend([tool_call("list_dir", {"path": "."}),
                                final("答：tcpdump 抓包")])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for p in cls._patches:
            p.stop()
        cls._td.cleanup()

    def request(self, method, path, body=None, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if ctype is not None:
            headers["Content-Type"] = ctype
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        conn.close()
        return resp.status, resp.getheader("Content-Type") or "", data

    def chat(self, body, ctype="application/json"):
        return self.request("POST", "/api/chat", body, ctype=ctype)


class BasicsTest(HttpTestBase):
    def test_index_200(self):
        status, ctype, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("AI Agent MVP", data)

    def test_app_js_200(self):
        status, ctype, data = self.request("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", ctype)

    def test_health_shape(self):
        status, _, data = self.request("GET", "/api/health")
        h = json.loads(data)
        self.assertEqual(status, 200)
        self.assertTrue(h["ok"])
        self.assertIn("data_dir", h)
        self.assertIn("local_config", h)

    def test_404(self):
        status, _, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)


class ErrorFamilyTest(HttpTestBase):
    def test_empty_message_400(self):
        status, ctype, data = self.chat({"message": "  "})
        self.assertEqual(status, 400)
        self.assertIn("application/json", ctype)
        self.assertIn("消息为空", data)

    def test_bad_json_400(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/chat", body=b"{not json",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read().decode()
        conn.close()
        self.assertEqual(resp.status, 400)
        self.assertIn("请求解析失败", data)

    def test_missing_content_type_415(self):
        """跨站简单请求带不了 application/json → 415 挡在门外。"""
        status, _, data = self.chat({"message": "hi"}, ctype=None)
        self.assertEqual(status, 415)
        self.assertIn("Content-Type", data)

    def test_wrong_origin_403(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/chat",
                     body=json.dumps({"message": "hi"}).encode(),
                     headers={"Content-Type": "application/json",
                              "Origin": "https://evil.example.com"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 403)

    def test_unknown_backend_type_400(self):
        status, _, data = self.chat({"message": "hi",
                                     "backend": {"type": "nope"}})
        self.assertEqual(status, 400)
        self.assertIn("未知后端类型", data)


class SseTest(HttpTestBase):
    def test_session_first_frame_and_final_done(self):
        status, ctype, data = self.chat({"message": "W3 有哪些实验？"})
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", ctype)
        events = parse_sse(data)
        names = [e for e, _ in events]
        step_types = [d.get("type") for e, d in events if e == "step"]
        # 首帧 session，末帧 done，中间有 llm_call/tool/final
        self.assertEqual(names[0], "session")
        self.assertEqual(names[-1], "done")
        self.assertIn("llm_call", step_types)
        self.assertIn("tool_call", step_types)
        self.assertIn("final", names)
        self.assertNotIn("error", names)
        # session 帧带回 id/title
        sess = dict(events)[ "session"]
        self.assertTrue(sess["id"].startswith("s_"))
        self.assertIn("W3", sess["title"])

    def test_frame_format_is_data_prefix_json(self):
        _, _, data = self.chat({"message": "hi"})
        first = data.split("\n\n")[0]
        self.assertTrue(first.startswith("data: "))
        obj = json.loads(first[len("data: "):])
        self.assertIn("event", obj)
        self.assertIn("data", obj)

    def test_second_message_same_session_sees_history(self):
        _, _, data1 = self.chat({"message": "第一问"})
        sess_id = dict(parse_sse(data1))["session"]["id"]
        status, _, data2 = self.chat({"message": "第二问",
                                      "session_id": sess_id})
        self.assertEqual(status, 200)
        events = parse_sse(data2)
        self.assertEqual(dict(events)["session"]["id"], sess_id)
        # 落盘：两轮 user 都在，tool 对完整，runs 记了 2 条
        sess = self.store.get(sess_id)
        users = [m for m in sess["messages"] if m["role"] == "user"]
        self.assertEqual([u["content"] for u in users], ["第一问", "第二问"])
        for i, m in enumerate(sess["messages"]):
            if m["role"] == "tool":
                self.assertEqual(sess["messages"][i - 1]["role"], "assistant")
                self.assertTrue(sess["messages"][i - 1].get("tool_calls"))
        self.assertEqual(len(sess["runs"]), 2)

    def test_unknown_session_id_creates_new(self):
        _, _, data = self.chat({"message": "hi",
                                "session_id": "s_99999999_000000_deadbeef"})
        sess_id = dict(parse_sse(data))["session"]["id"]
        self.assertNotEqual(sess_id, "s_99999999_000000_deadbeef")
        self.assertIsNotNone(self.store.get(sess_id))


class StopApiTest(HttpTestBase):
    def test_stop_unknown_session_ok_false(self):
        status, ctype, data = self.request("POST", "/api/stop",
                                           {"session_id": "s_x_1_nope00"})
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype)
        self.assertFalse(json.loads(data)["ok"])

    def test_stop_registered_session_sets_event(self):
        import threading
        sid = "s_test_000000_stop01"
        ev = threading.Event()
        with agent_mvp.ACTIVE_GUARD:
            agent_mvp.ACTIVE_RUNS[sid] = ev
        try:
            status, _, data = self.request("POST", "/api/stop", {"session_id": sid})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(data)["ok"])
            self.assertTrue(ev.is_set())
        finally:
            with agent_mvp.ACTIVE_GUARD:
                agent_mvp.ACTIVE_RUNS.pop(sid, None)

    def test_chat_flow_registers_and_clears_active_run(self):
        """跑一轮后 ACTIVE_RUNS 必须清干净（finally 弹出）。"""
        with agent_mvp.ACTIVE_GUARD:
            before = set(agent_mvp.ACTIVE_RUNS)
        self.chat({"message": "触发一轮"})
        with agent_mvp.ACTIVE_GUARD:
            after = set(agent_mvp.ACTIVE_RUNS)
        self.assertEqual(before, after)


class SessionsApiTest(HttpTestBase):
    def _create(self, msg):
        _, _, data = self.chat({"message": msg})
        return dict(parse_sse(data))["session"]["id"]

    def test_list_get_delete(self):
        sid = self._create("会话标题甲")
        status, _, data = self.request("GET", "/api/sessions")
        self.assertEqual(status, 200)
        items = json.loads(data)["sessions"]
        self.assertTrue(any(s["id"] == sid for s in items))

        status, _, data = self.request("GET", "/api/sessions/" + sid)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["title"], "会话标题甲")

        status, _, _ = self.request("DELETE", "/api/sessions/" + sid)
        self.assertEqual(status, 200)
        self.assertIsNone(self.store.get(sid))
        status, _, _ = self.request("GET", "/api/sessions/" + sid)
        self.assertEqual(status, 404)

    def test_delete_unknown_404(self):
        status, _, _ = self.request("DELETE", "/api/sessions/s_x_1_nope00")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
