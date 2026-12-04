#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI Agent MVP 无头最小验证。

用法：
    python3 smoke_test.py            # 默认：离线 ScriptedBackend，零网络零模型（CI/换机器可跑）
    python3 smoke_test.py --real     # 真后端：本机 Ollama 跑预设任务（需 19GB 模型，约 1-3 分钟）

断言（两种模式相同）：
    ① 事件序列 ≥2 次工具调用 ② 答案含 tcpdump/抓包 ③ 以 final 收尾

断言依据（与 workspace/IT基础设施学习路线图.md 一致）：
    预设问题对应路线图「W3 网络（本周重点）」小节，共 5 个实验，
    其中实验 1「TCP 三次握手抓包（tcpdump / Wireshark）」——final 必须命中。
    改语料必须同步改 scripted_backend.smoke_script() 与本文件断言。
"""
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import agent_mvp
from agent_mvp import run_agent
from scripted_backend import ScriptedBackend, smoke_script

QUESTION = "我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？"


def run_and_collect(backend, data_dir: Path):
    """在指定沙箱目录里跑一次 agent，返回事件列表。"""
    events = []
    with mock.patch.object(agent_mvp, "DATA_DIR", data_dir.resolve()):
        run_agent(QUESTION, backend, lambda e, d: events.append((e, d)))
    return events


def report(events, elapsed) -> bool:
    """打印轨迹并返回是否通过。"""
    steps = [d for e, d in events if e == "step"]
    tool_calls = [d for d in steps if d.get("type") == "tool_call"]
    finals = [d for e, d in events if e == "final"]
    errors = [d for e, d in events if e == "error"]

    print("\n--- 轨迹 ---")
    for d in steps:
        if d["type"] == "llm_call":
            print("  [LLM ] 第 %d 轮" % d["turn"])
        elif d["type"] == "tool_call":
            print("  [TOOL] %s(%s)" % (d["name"], d["args"]))
        elif d["type"] == "tool_result":
            first = d["text"].splitlines()[0][:100] if d["text"] else "(空)"
            print("        → %s" % first)
        elif d["type"] == "reasoning":
            print("  [THINK] %s" % d["text"][:80].replace("\n", " "))
    print("---------------")

    if errors:
        print("FAIL：agent 报错 —— %s" % errors[0]["message"])
        return False
    if not finals:
        print("FAIL：没有最终答案")
        return False

    text = finals[0]["text"]
    stats = finals[0]["stats"]
    ok_tools = len(tool_calls) >= 2
    ok_answer = ("tcpdump" in text) or ("抓包" in text)
    # run_agent 直接调用没有 done（那是 HTTP 层的收尾帧）；以 final 结尾即正常终止
    ok_done = bool(events) and events[-1][0] == "final"
    print("\n① 工具调用 ≥2：%s（实际 %d 次：%s）" % (
        "PASS" if ok_tools else "FAIL", len(tool_calls),
        ", ".join(d["name"] for d in tool_calls) or "无"))
    print("② 答对 W3 实验（含 tcpdump/抓包）：%s" % ("PASS" if ok_answer else "FAIL"))
    print("③ final 收尾（run_agent 正常终止）：%s" % ("PASS" if ok_done else "FAIL"))
    print("④ stats：%s" % stats)
    print("⑤ 耗时 %.1fs" % elapsed)
    print("\n--- 最终答案 ---\n%s" % text)
    return ok_tools and ok_answer and ok_done


def main() -> int:
    real = "--real" in sys.argv
    t0 = time.time()

    if real:
        print("模式：--real（本机 Ollama 真后端）")
        from agent_mvp import build_backend
        backend = build_backend({"type": "ollama"})
        # 真模式跑真实 DATA_DIR（内置 workspace），不拷贝
        events = run_and_collect(backend, agent_mvp.DATA_DIR)
    else:
        print("模式：离线 ScriptedBackend（零网络，换机器可跑；--real 切真后端）")
        backend = ScriptedBackend(smoke_script())
        # 拷贝 workspace 到临时目录，测试不弄脏仓库
        with tempfile.TemporaryDirectory() as td:
            tmp_ws = Path(td) / "workspace"
            shutil.copytree(agent_mvp.DATA_DIR, tmp_ws)
            events = run_and_collect(backend, tmp_ws)

    ok = report(events, time.time() - t0)
    print("\nSMOKE %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
