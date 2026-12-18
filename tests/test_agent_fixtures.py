"""Agent-level fixtures with a real LLM. Skipped (with the reason) when the backend (Ollama, or in-process MLX with REAPER_VOICE_LLM_BACKEND=mlx) or its model is unavailable."""
import json
import time
from pathlib import Path

import pytest

from reaper_voice.agent.reaper_agent import build_agent, llm_status
from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import load_settings
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.stt.normalize import normalize

from test_fixtures import FIXTURES, match

pytestmark = pytest.mark.llm
CFG = load_settings()
CFG.state_dir = __import__("tempfile").mkdtemp()      # saved render presets, favourites: never the real home folder
LAT: list = []
AGENT = [f for f in FIXTURES if f["route"] == "agent"]


def run_one(fx) -> tuple[bool, str]:
    m = MockReaperClient()
    box = Toolbox(m, CFG)
    for s in fx.get("setup", []):
        box.run(s["tool"], s["args"])
    box.calls.clear()
    agent = build_agent(box, CFG)
    t0 = time.perf_counter()
    agent(normalize(fx["say"]))
    LAT.append({"id": fx["id"], "say": fx["say"], "llm_ms": round((time.perf_counter() - t0) * 1000)})
    got = [c[0] for c in box.calls]
    want = [c["tool"] if isinstance(c["tool"], str) else c["tool"][0] for c in fx["calls"]]
    if got[: len(want)] != want:
        return False, f"tools {got} != {want}"
    for (tool, args), c in zip(box.calls, fx["calls"]):
        exp = {k: v for k, v in c["args"].items() if v is not None}
        if exp and not match({k: v for k, v in exp.items() if not isinstance(v, str)}, {k: args.get(k) for k in exp if not isinstance(exp[k], str)}):
            return False, f"args {args} vs {c['args']}"
    return True, ""


def test_agent_pass_rate():
    ok, why = llm_status(CFG)       # here, not at import: llm_backend "auto" may start Ollama, and only a run that wants it should
    if not ok:
        pytest.skip(f"LLM fixtures skipped: {why}")
    fails = []
    for fx in AGENT:
        ok, why = run_one(fx)
        if not ok:
            fails.append(f"#{fx['id']} {fx['say']!r}: {why}")
    out = Path(__file__).parent.parent / "logs" / f"agent_latency_{CFG.llm_backend}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(LAT, indent=1))
    rate = 1 - len(fails) / len(AGENT)
    print(f"agent pass rate {rate:.0%}", *fails, sep="\n")
    assert rate >= 0.9, fails
