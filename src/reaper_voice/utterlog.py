"""One JSON line per spoken command: what was heard, which route took it, each tool call with the tracks its words became
(and their scores), the reply, and how it ended. File: <log_dir>/utterances.jsonl (default ~/.reaper_voice/logs).
The replay harness (python -m reaper_voice.replay) and the done notes read the same shape."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

log = logging.getLogger("reaper_voice.utterlog")


def status_of(calls: list[dict], route: str) -> str:
    """ok | asked (a question back to the user) | failed | no_tool (the model made no call: not our matching)."""
    if not calls:
        return "no_tool" if route == "agent" else "failed"
    last = calls[-1]
    if last["ok"]:
        return "ok"
    return "asked" if last.get("needs") in ("choose", "confirm") else "failed"


def record(heard: str, norm: str, route: str, calls: list[dict], reply: str) -> dict:
    return {"ts": datetime.now().isoformat(timespec="seconds"), "heard": heard, "norm": norm, "route": route,
            "calls": calls, "reply": reply, "status": status_of(calls, route)}


def append(log_dir: str, rec: dict) -> None:
    """Never raises: a full disk must not stop a command."""
    try:
        p = Path(log_dir).expanduser() / "utterances.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        from .logtrim import rotate
        rotate(p)
        with p.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.exception("could not write utterances.jsonl")
