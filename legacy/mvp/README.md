# AI Agent MVP — A single-file local web agent (proof of principle)

A minimal AI agent with **no agent framework**: an `LLM + tool-calling loop` (≤10 turns),
4 sandboxed tools (3 read / 1 write), session persistence, token-level SSE streaming,
and a single-page web UI. Built to expose how agents actually work — one readable
command loop, no magic — while being presentable in a portfolio and usable for real work.

> 中文版：[README.zh-CN.md](README.zh-CN.md)

![UI timeline](screenshot.png)

## Quick start

```bash
git clone git@github.com:DaoyuanYang/ai-agent-mvp.git && cd ai-agent-mvp
python3 agent_mvp.py          # → opens http://127.0.0.1:8899
```

- Zero `pip install` (stdlib + the `requests` you already have)
- Headless verification (no network): `python3 smoke_test.py` (offline scripted backend);
  full suite: `python3 -m unittest discover -p "test_*.py" -v` — **91 tests**, covering
  the loop, sandbox, config fallback, sessions, HTTP, and streaming
- Flags: `--port 9000`, `--no-open`

Click **「▶ 预设任务」** (preset task) in the page: the agent searches its bundled
workspace, opens the study-roadmap file, and answers with the 5 W3 networking experiments —
growing **token by token** (live reasoning block), with the session appearing in the
sidebar and replayable after a refresh.

## What it does beyond a toy

| Capability | Details |
| --- | --- |
| Multi-turn + persistence | One JSON per session (`sessions/`); survives refresh and restart; sidebar to switch, replay, delete |
| Token-level streaming | `stream_chat()` generator emits `token` frames per chunk; `MVP_STREAM=0` turns it off |
| Stop button | Runs mid-flight → checkpoints (per turn / per chunk) emit `stopped`; partial output never pollutes history |
| Write tool | `write_file` restricted to `workspace/output/`, overwrite refused by default, 200KB cap, atomic write |
| Dual-layer sandbox | Read = whole workspace (resolve-then-compare; blocks `../`, absolute paths, symlink escapes), write = `output/` only |
| Dual backend | Local Ollama (default) or any OpenAI-compatible API; 3-tier config fallback (UI > env > config.json) |
| Entry guards | Every POST requires `Content-Type: application/json` (415) + Origin allowlist (403); access log never records bodies |

## Architecture at a glance

```
Browser UI ──POST /api/chat (SSE, session_id)──> ThreadingHTTPServer 127.0.0.1:8899
    │                                   │
    │                          session get-or-create → first frame session(id)
    │                          run_agent(history, on_persist, stop_event) ≤10 turns
    │                                   │
    │                          call_llm(): stream_chat() streaming or chat() whole
    │                          ┌────────┴─────────┐
    │                    Ollama /v1          any OpenAI-compatible API /v1
    │                    qwen3.8:27b         (base_url + key + model)
    │                                   │
    │              has tool_calls → run sandboxed tool → append role=tool → next turn
    │              no tool_calls  → final answer
    │              stop_event set → emit stopped at next checkpoint
    │                                   │
    │                          on_persist → atomic sessions/*.json writes
    └──────── SSE: session → step(…) / token×N / final / error / stopped / done

Side REST: GET /api/sessions · GET/DELETE /api/sessions/{id} · POST /api/stop
```

The core loop is a few readable lines (`run_agent` in `agent_mvp.py`):

```python
for turn in range(1, MAX_TURNS + 1):
    if stopped(): emit("stopped"); return          # ① checkpoint: user hit stop
    resp, was_stopped = call_llm()                 # ② ask the LLM with tools (streams tokens)
    if resp["tool_calls"]:                         # ③ it wants a tool
        for tc in resp["tool_calls"]:
            result = call_tool(name, args)         # ④ run locally (inside sandbox)
            messages.append({"role": "tool", ...}) # ⑤ feed the result back
        continue                                   # ⑥ back to ①
    return resp["content"]                         # no tool call = final answer
```

## Design decisions worth knowing

- **No framework, one file for the backend** (~1,100 lines): the loop, sandbox, session
  store, and SSE server are all auditable in one sitting; UI lives in `static/`.
- **Sandbox is resolve-then-compare**: paths are fully resolved (symlinks, `..`) before
  the prefix check — the ordering that defeats traversal attacks.
- **Sessions never touch the data sandbox**: session JSON lives outside `DATA_DIR` so
  `search_files` can't retrieve conversation history; LLM context is windowed to the
  last 40 messages, cut at a user boundary (tool_call/tool_result pairs never split).
- **Streaming falls back safely**: if `stream_chat` fails before the first token, the
  loop retries once with plain `chat()`; after tokens are emitted it errors instead of
  duplicating output.
- **Stop is a checkpoint, not a kill**: `threading.Event` checked per turn and per
  chunk; no threads are killed and partial answers are not persisted.

## Docs

| Doc | Contents |
| --- | --- |
| [explainer.html](explainer.html) | Illustrated explainer (Chinese): loop, data flow, SSE frames, config fallback, sandbox |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module layout, state machine, session persistence, line-number map |
| [docs/API.md](docs/API.md) | HTTP API + SSE protocol (incl. `token` / `stopped` frames) |
| [docs/CONFIG.md](docs/CONFIG.md) | Env vars, `config.json` schema, 3-tier fallback, key boundaries |
| [docs/SECURITY.md](docs/SECURITY.md) | Dual-layer sandbox, resource caps, key safety, failure-path table |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Six reproduction paths, measured data, troubleshooting (Chinese) |
| [docs/EXTENDING.md](docs/EXTENDING.md) | Add tools / backends (incl. `stream_chat`) / UI changes |

## Interview one-minute story (STAR)

- **Situation/Task**: wanted to verify the claim that "an AI agent is just an LLM in a
  loop" — with something demoable live, explainable line-by-line, and usable for real work.
- **Action**: no LangChain; ~1,100 lines of Python: OpenAI-compatible backend abstraction
  (Ollama + any cloud API), ≤10-turn tool loop, dual-layer path sandbox, session
  persistence (per-session JSON, 40-message LLM window cut at user boundaries,
  per-session locks), token-level SSE streaming with automatic fallback, checkpoint-based
  stop; a single-page UI renders every step onto a live timeline.
- **Result**: zero-dependency one-command start; preset task converges in 3 turns with
  all 5 experiments correct; 91 offline tests green; escape/401/415/403/turn-cap/stop
  failure paths all behave as specified.
- **Learned**: the loop itself is trivial — the engineering lives in resource timing
  (model cold start), security boundaries (sandbox, key hygiene, CSRF guards),
  consistency (concurrent session writes, no half-written messages), and observability
  (without a timeline you cannot debug an agent).
