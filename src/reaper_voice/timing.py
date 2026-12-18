"""Stage timer. One JSON log line per command with all six timings (ms)."""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager

STAGES = ("vad", "stt", "route", "llm", "reaper")
log = logging.getLogger("reaper_voice.timing")


class StageTimer:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.ms: dict[str, float] = {f"{s}_ms": 0.0 for s in STAGES}

    @contextmanager
    def stage(self, name: str):
        if name not in STAGES:
            raise ValueError(f"unknown stage {name}")
        t = time.perf_counter()
        try:
            yield
        finally:
            self.ms[f"{name}_ms"] += (time.perf_counter() - t) * 1000

    def report(self, **extra) -> dict:
        out = {k: round(v, 2) for k, v in self.ms.items()}
        out["total_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        out.update(extra)
        return out

    def log(self, **extra) -> dict:
        rec = self.report(**extra)
        log.info(json.dumps(rec, ensure_ascii=False))
        return rec


def setup_logging(log_dir: str = "logs", level: str = "INFO") -> None:
    from pathlib import Path
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    h = logging.FileHandler(Path(log_dir) / "timing.jsonl")
    h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(h)
    log.setLevel(level)
    log.propagate = False                                # timing lines go to timing.jsonl only
    # everything else (input open, clips, gate state) goes to stderr = voice.log; before this nothing was written for INFO
    root = logging.getLogger("reaper_voice")
    if not any(getattr(x, "_rv_stderr", False) for x in root.handlers):
        sh = logging.StreamHandler()
        sh._rv_stderr = True
        sh.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        root.addHandler(sh)
    root.setLevel(level)
