#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沙箱工具单测：路径逃逸防线 + 三个读工具 + call_tool 降级。

零网络；DATA_DIR 用 mock 指向临时目录，不碰真实 workspace。
用法：python3 -m unittest test_tools -v   （或 discover 统一入口）
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_mvp
from agent_mvp import (_resolve, call_tool, tool_list_dir, tool_read_file,
                       tool_search)


class ResolveEscapeTest(unittest.TestCase):
    """_resolve：先 resolve 再前缀判断，四类逃逸全要拦。"""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        patcher = mock.patch.object(agent_mvp, "DATA_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_relative_inside_ok(self):
        (self.root / "a.md").write_text("x")
        self.assertEqual(_resolve("a.md"), self.root / "a.md")

    def test_dot_ok(self):
        self.assertEqual(_resolve(""), self.root)
        self.assertEqual(_resolve("."), self.root)

    def test_dotdot_escape_blocked(self):
        with self.assertRaises(PermissionError):
            _resolve("../../etc/passwd")

    def test_absolute_outside_blocked(self):
        with self.assertRaises(PermissionError):
            _resolve("/etc")

    def test_nested_dotdot_blocked(self):
        with self.assertRaises(PermissionError):
            _resolve("a/../../..")

    def test_symlink_escape_blocked(self):
        """符号链接指向沙箱外：resolve 展开后必须被前缀判断拦下。"""
        outside = Path(tempfile.mkdtemp())
        (outside / "secret.txt").write_text("s")
        os.symlink(outside, self.root / "link")
        with self.assertRaises(PermissionError):
            _resolve("link/secret.txt")


class CallToolTest(unittest.TestCase):
    """call_tool：一切失败降级为字符串返回给模型，绝不抛出。"""

    def test_unknown_tool(self):
        self.assertIn("未知工具", call_tool("nope", {}))

    def test_permission_error_becomes_string(self):
        with mock.patch.object(agent_mvp, "DATA_DIR", Path("/nonexistent-root-xyz")):
            out = call_tool("read_file", {"path": "/etc/passwd"})
        self.assertIsInstance(out, str)
        self.assertIn("错误", out)

    def test_internal_exception_becomes_string(self):
        with mock.patch.object(agent_mvp, "TOOL_FUNCS",
                               {"boom": lambda a: 1 / 0}):
            out = call_tool("boom", {})
        self.assertIsInstance(out, str)
        self.assertIn("工具异常", out)


class ReadFileTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        patcher = mock.patch.object(agent_mvp, "DATA_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_file(self):
        self.assertIn("不存在", tool_read_file({"path": "nope.md"}))

    def test_binary_rejected(self):
        (self.root / "b.bin").write_bytes(b"\x00\x01\x02binary")
        out = tool_read_file({"path": "b.bin"})
        self.assertIn("二进制", out)

    def test_truncation(self):
        (self.root / "big.md").write_text("字" * (agent_mvp.MAX_TOOL_RESULT + 500))
        out = tool_read_file({"path": "big.md"})
        self.assertTrue(out.startswith("字" * 100))
        self.assertIn("截断", out)
        self.assertIn(str(agent_mvp.MAX_TOOL_RESULT + 500), out)

    def test_normal_read(self):
        (self.root / "ok.md").write_text("hello 世界")
        self.assertEqual(tool_read_file({"path": "ok.md"}), "hello 世界")


class ListDirTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        patcher = mock.patch.object(agent_mvp, "DATA_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_not_a_dir(self):
        (self.root / "f.md").write_text("x")
        self.assertIn("不是目录", tool_list_dir({"path": "f.md"}))

    def test_dirs_first_then_files(self):
        (self.root / "zfile.md").write_text("")
        (self.root / "adir").mkdir()
        out = tool_list_dir({"path": "."})
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("adir"))
        self.assertTrue(lines[1].startswith("zfile.md"))

    def test_entry_cap(self):
        cap = agent_mvp.MAX_LIST_ENTRIES
        for i in range(cap + 20):
            (self.root / ("f%03d.md" % i)).write_text("")
        out = tool_list_dir({"path": "."})
        self.assertIn("仅显示前 %d" % cap, out)
        self.assertEqual(len([l for l in out.splitlines() if l.endswith(".md")]), cap)


class SearchTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        patcher = mock.patch.object(agent_mvp, "DATA_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_invalid_regex(self):
        out = tool_search({"pattern": "[unclosed"})
        self.assertIn("正则表达式无效", out)

    def test_no_hits(self):
        (self.root / "a.md").write_text("nothing here")
        out = tool_search({"pattern": "NEVERMATCH"})
        self.assertIn("无命中", out)

    def test_hit_format_has_relpath_line_text(self):
        (self.root / "a.md").write_text("line1\nW3 实验\nline3")
        out = tool_search({"pattern": "W3"})
        self.assertIn("a.md:2:", out)
        self.assertIn("W3 实验", out)

    def test_skip_dirs(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "cfg.md").write_text("W3 in git")
        out = tool_search({"pattern": "W3"})
        self.assertIn("无命中", out)


class WriteFileTest(unittest.TestCase):
    """写沙箱四路径：成功 / 越界拒 / 防覆盖 / 超限拒。"""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        patcher = mock.patch.object(agent_mvp, "DATA_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_write_success_into_output(self):
        out = call_tool("write_file", {"path": "output/a.md", "content": "你好"})
        self.assertIn("已写入", out)
        self.assertIn("output/a.md", out)
        self.assertEqual((self.root / "output" / "a.md").read_text("utf-8"), "你好")
        # 原子写不留临时文件
        self.assertEqual(list((self.root / "output").glob("*.tmp-write")), [])

    def test_write_nested_under_output(self):
        out = call_tool("write_file", {"path": "output/sub/deep.md", "content": "x"})
        self.assertIn("已写入", out)
        self.assertEqual((self.root / "output" / "sub" / "deep.md").read_text("utf-8"), "x")

    def test_write_outside_output_blocked(self):
        out = call_tool("write_file", {"path": "sneaky.md", "content": "x"})
        self.assertIn("写入仅允许", out)
        self.assertFalse((self.root / "sneaky.md").exists())

    def test_write_escape_blocked(self):
        out = call_tool("write_file", {"path": "output/../../evil.md", "content": "x"})
        self.assertIn("错误", out)
        self.assertFalse((self.root.parent / "evil.md").exists())

    def test_no_overwrite_by_default(self):
        call_tool("write_file", {"path": "output/a.md", "content": "v1"})
        out = call_tool("write_file", {"path": "output/a.md", "content": "v2"})
        self.assertIn("已存在", out)
        self.assertEqual((self.root / "output" / "a.md").read_text("utf-8"), "v1")

    def test_overwrite_when_explicit(self):
        call_tool("write_file", {"path": "output/a.md", "content": "v1"})
        out = call_tool("write_file", {"path": "output/a.md", "content": "v2",
                                       "overwrite": True})
        self.assertIn("已写入", out)
        self.assertEqual((self.root / "output" / "a.md").read_text("utf-8"), "v2")

    def test_oversize_rejected(self):
        big = "x" * (agent_mvp.MAX_WRITE_BYTES + 1)
        out = call_tool("write_file", {"path": "output/big.md", "content": big})
        self.assertIn("上限", out)
        self.assertFalse((self.root / "output" / "big.md").exists())

    def test_non_string_content_rejected(self):
        out = call_tool("write_file", {"path": "output/a.md", "content": {"k": 1}})
        self.assertIn("字符串", out)

    def test_target_is_dir_rejected(self):
        (self.root / "output").mkdir()
        out = call_tool("write_file", {"path": "output", "content": "x"})
        self.assertIn("目录", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
