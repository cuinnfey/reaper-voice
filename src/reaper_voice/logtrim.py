"""Keep the log files small: a file over MAX_BYTES is renamed to <name>.1 (the old .1 is dropped), so at most two files stay per log.

Only files named below, only inside the logs folder. Nothing else under ~/.reaper_voice is touched. Never raises."""
from __future__ import annotations

import logging
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
LOGS = ("voice.log", "ollama.log", "utterances.jsonl", "timing.jsonl")
log = logging.getLogger("reaper_voice.logtrim")


def rotate(path: Path, max_bytes: int = MAX_BYTES) -> bool:
    """Rotate one file if it is over max_bytes. True when it was rotated."""
    try:
        if not path.is_file() or path.stat().st_size <= max_bytes:
            return False
        old = path.with_name(path.name + ".1")
        old.unlink(missing_ok=True)
        path.rename(old)
        return True
    except OSError as e:
        log.warning("could not rotate %s: %s", path, e)
        return False


def trim_logs(log_dir: str | Path | None = None, max_bytes: int = MAX_BYTES) -> list[str]:
    """Rotate the known logs of the logs folder (default ~/.reaper_voice/logs). Returns the names rotated."""
    try:
        if log_dir is None:
            from .config import user_dir
            log_dir = user_dir() / "logs"
        d = Path(log_dir).expanduser()
        return [n for n in LOGS if rotate(d / n, max_bytes)]
    except Exception as e:                      # a log problem must never stop the app
        log.warning("log trim failed: %s", e)
        return []
