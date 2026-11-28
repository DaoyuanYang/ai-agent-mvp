#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""config.json 兜底配置验证：加载器健壮性 + 三级优先级 + key 链 + key 不泄漏。

用法：python3 test_config.py
特点：零依赖、无网络、不依赖 Ollama —— 只测配置读取与 build_backend 的取值顺序。

断言依据（与 docs/CONFIG.md 一致）：
  1. load_local_config 是「可选增强」：文件缺失 / 非法 JSON / 结构不符一律 loaded=False，不抛异常
  2. 自定义 API 三级兜底：请求体 > 环境变量 MVP_* > config.json
  3. api_key 额外一级：请求体 > MVP_API_KEY > config.json.api_key_env 指向的环境变量
  4. 归一化结果与健康检查响应里永远没有 key 明文
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_mvp
from agent_mvp import LLMError, build_backend, load_local_config

VALID = {
    "_comment": "快照，只存非敏感参数",
    "savedAt": "2026-11-07T23:07:44+08:00",
    "default": {"provider": "deepseek", "model": "deepseek-chat"},
    "providers": {
        "deepseek": {
            "display_name": "DeepSeek",
            "api": "openai-completions",
            "baseURL": "https://api.deepseek.com/v1",
            "apiKeyEnv": "DEMO_API_KEY",
            "models": [
                {"id": "deepseek-chat", "current": True},
                {"id": "deepseek-reasoner", "current": False},
            ],
        }
    },
}


def write_cfg(tmpdir: str, obj) -> Path:
    """把 obj（或原始字符串）写进临时 config.json，返回路径。"""
    p = Path(tmpdir) / "config.json"
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False),
                 encoding="utf-8")
    return p


class LoaderTest(unittest.TestCase):
    """load_local_config 的健壮性：怎么坏都不能把服务带崩。"""

    def run_with(self, path: Path):
        with mock.patch.object(agent_mvp, "CONFIG_PATH", path):
            return load_local_config()

    def test_missing_file(self):
        out = self.run_with(Path("/nonexistent/nope.json"))
        self.assertFalse(out["loaded"])
        self.assertIn("未找到", out["error"])

    def test_malformed_json(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.run_with(write_cfg(d, "{ 这不是 json"))
        self.assertFalse(out["loaded"])
        self.assertIn("读取失败", out["error"])

    def test_structurally_wrong(self):
        with tempfile.TemporaryDirectory() as d:
            # default 不是对象 → AttributeError 被吞成结构不符
            out = self.run_with(write_cfg(d, {"default": "deepseek"}))
        self.assertFalse(out["loaded"])
        self.assertTrue(out["error"])

    def test_missing_provider_block(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.run_with(write_cfg(d, {"default": {"provider": "ghost"}}))
        self.assertFalse(out["loaded"])

    def test_valid_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.run_with(write_cfg(d, VALID))
        self.assertTrue(out["loaded"])
        self.assertEqual(out["provider"], "deepseek")
        self.assertEqual(out["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(out["model"], "deepseek-chat")   # current=true 那个
        self.assertEqual(out["api_key_env"], "DEMO_API_KEY")
        self.assertIsNone(out["error"])

    def test_no_current_model_falls_back_to_first(self):
        cfg = json.loads(json.dumps(VALID))
        for m in cfg["providers"]["deepseek"]["models"]:
            m["current"] = False
        with tempfile.TemporaryDirectory() as d:
            out = self.run_with(write_cfg(d, cfg))
        self.assertTrue(out["loaded"])
        self.assertEqual(out["model"], "deepseek-chat")   # 取第一个

    def test_key_never_leaks_even_if_written_in_file(self):
        cfg = json.loads(json.dumps(VALID))
        cfg["providers"]["deepseek"]["apiKey"] = "sk-super-secret"  # 有人违规塞了 key
        with tempfile.TemporaryDirectory() as d:
            out = self.run_with(write_cfg(d, cfg))
        self.assertNotIn("sk-super-secret", json.dumps(out, ensure_ascii=False))


class PrecedenceTest(unittest.TestCase):
    """build_backend 的三级兜底：请求体 > 环境变量 > config.json。"""

    def build(self, spec, env=None, cfg=None):
        env = dict(env or {})
        for k in ("MVP_BASE_URL", "MVP_API_KEY", "MVP_MODEL", "DEMO_API_KEY"):
            env.setdefault(k, "")          # 显式清空，避免宿主环境污染
        with mock.patch.object(agent_mvp, "CONFIG_PATH", self.cfg_path(cfg)), \
                mock.patch.dict("os.environ", env, clear=False):
            return build_backend(spec)

    def cfg_path(self, cfg):
        if cfg is None:
            return Path("/nonexistent/nope.json")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        return write_cfg(self._tmp.name, cfg)

    # --- 纯 config.json 兜底：请求体和环境变量全空也能建后端
    def test_file_only(self):
        be = self.build({"type": "api"}, cfg=VALID, env={"DEMO_API_KEY": "sk-from-env"})
        self.assertEqual(be.base_url, "https://api.deepseek.com/v1")
        self.assertEqual(be.model, "deepseek-chat")
        self.assertEqual(be.api_key, "sk-from-env")

    # --- 环境变量压过 config.json
    def test_env_beats_file(self):
        be = self.build({"type": "api"}, cfg=VALID,
                        env={"MVP_BASE_URL": "https://env.example.com",
                             "MVP_MODEL": "env-model",
                             "DEMO_API_KEY": "sk-from-env"})
        self.assertEqual(be.base_url, "https://env.example.com/v1")
        self.assertEqual(be.model, "env-model")

    # --- 请求体压过环境变量与 config.json
    def test_body_beats_env_and_file(self):
        be = self.build({"type": "api", "base_url": "https://body.example.com",
                         "model": "body-model", "api_key": "sk-body"},
                        cfg=VALID,
                        env={"MVP_BASE_URL": "https://env.example.com",
                             "MVP_MODEL": "env-model", "MVP_API_KEY": "sk-env"})
        self.assertEqual(be.base_url, "https://body.example.com/v1")
        self.assertEqual(be.model, "body-model")
        self.assertEqual(be.api_key, "sk-body")

    # --- key 的优先级：请求体 > MVP_API_KEY > apiKeyEnv 环境变量
    def test_api_key_chain(self):
        self.assertEqual(
            self.build({"type": "api", "api_key": "sk-body"},
                       cfg=VALID, env={"MVP_API_KEY": "sk-env",
                                       "DEMO_API_KEY": "sk-demo"}).api_key, "sk-body")
        self.assertEqual(
            self.build({"type": "api"}, cfg=VALID,
                       env={"MVP_API_KEY": "sk-env", "DEMO_API_KEY": "sk-demo"}).api_key,
            "sk-env")
        self.assertEqual(
            self.build({"type": "api"}, cfg=VALID, env={"DEMO_API_KEY": "sk-demo"}).api_key,
            "sk-demo")

    # --- 三级全空 → 仍是 LLMError，且文案指明 config.json / 环境变量名
    def test_missing_key_error_names_fallbacks(self):
        with self.assertRaises(LLMError) as cm:
            self.build({"type": "api"}, cfg=VALID, env={})
        self.assertIn("DEMO_API_KEY", str(cm.exception))
        self.assertIn("api_key", str(cm.exception))

    def test_missing_base_model_error(self):
        with self.assertRaises(LLMError) as cm:
            self.build({"type": "api"}, cfg=None, env={})
        self.assertIn("base_url", str(cm.exception))

    def test_unknown_backend_type(self):
        with self.assertRaises(LLMError) as cm:
            self.build({"type": "nope"}, cfg=None, env={})
        self.assertIn("未知后端类型", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)

