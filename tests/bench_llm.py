"""Agent-fixture benchmark: python tests/bench_llm.py MODEL [--backup MODEL2] [--host URL] [--out file.json]
Runs the agent fixtures against a real Ollama, prints pass rate, misses by kind (no_tool / wrong_tool / wrong_args), latency, peak MB Ollama holds for loaded models."""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from reaper_voice.agent.reaper_agent import build_agent  # noqa: E402
from reaper_voice.agent.tools import Toolbox  # noqa: E402
from reaper_voice.config import load_settings  # noqa: E402
from reaper_voice.reaper_bridge.mock import MockReaperClient  # noqa: E402
from reaper_voice.stt.normalize import normalize  # noqa: E402
from test_fixtures import FIXTURES, match  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("model")
ap.add_argument("--backup", default="")
ap.add_argument("--host", default="http://127.0.0.1:11435")
ap.add_argument("--out", default="")
a = ap.parse_args()
cfg = load_settings()
cfg.llm_backend, cfg.ollama_host, cfg.llm_model, cfg.llm_backup_model = "ollama", a.host, a.model, a.backup
cfg.state_dir = tempfile.mkdtemp()
peak = [0]


def rss_mb() -> int:
    """Memory Ollama holds for loaded models (GET /api/ps, all models together). The sandbox forbids ps/top, so no process RSS."""
    import urllib.request
    try:
        with urllib.request.urlopen(a.host.rstrip("/") + "/api/ps", timeout=2) as r:
            return sum(m["size"] for m in json.load(r).get("models", [])) // 2**20
    except Exception:  # noqa: BLE001
        return 0


def poll():
    while True:
        peak[0] = max(peak[0], rss_mb())
        time.sleep(0.5)


threading.Thread(target=poll, daemon=True).start()
rows = []
for fx in [f for f in FIXTURES if f["route"] == "agent"]:
    box = Toolbox(MockReaperClient(), cfg)
    for s in fx.get("setup", []):
        box.run(s["tool"], s["args"])
    box.calls.clear()
    ag = build_agent(box, cfg)
    t0 = time.perf_counter()
    try:
        ag(normalize(fx["say"]))
    except Exception as e:  # noqa: BLE001
        print("EXC", fx["id"], type(e).__name__, e)
    ms = round((time.perf_counter() - t0) * 1000)
    got = [c[0] for c in box.calls]
    want = [c["tool"] if isinstance(c["tool"], str) else c["tool"][0] for c in fx["calls"]]
    kind = "ok"
    if got[: len(want)] != want:
        kind = "no_tool" if not got else "wrong_tool"
    else:
        for (tool, args), c in zip(box.calls, fx["calls"]):
            exp = {k: v for k, v in c["args"].items() if v is not None}
            if exp and not match({k: v for k, v in exp.items() if not isinstance(v, str)}, {k: args.get(k) for k in exp if not isinstance(exp[k], str)}):
                kind = "wrong_args"
    rows.append({"id": fx["id"], "say": fx["say"], "kind": kind, "ms": ms, "got": got, "want": want})
    print(fx["id"], kind, ms, flush=True)
ms = sorted(r["ms"] for r in rows)
kinds = {k: sum(r["kind"] == k for r in rows) for k in ("ok", "no_tool", "wrong_tool", "wrong_args")}
summ = {"model": a.model, "backup": a.backup, "n": len(rows), **kinds, "pass": round(kinds["ok"] / len(rows), 3),
        "median_ms": int(statistics.median(ms)), "p90_ms": ms[int(len(ms) * 0.9) - 1], "peak_loaded_mb": peak[0]}
print(json.dumps(summ))
if a.out:
    Path(a.out).write_text(json.dumps({"summary": summ, "rows": rows}, indent=1))
