"""python -m reaper_voice.app            the window (what the .app opens)
python -m reaper_voice.app --setup    the same steps without a window, printed (for tests): [--no-download] [--no-mic] [--fallback-model]
"""
from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    if "--setup" in argv:
        from . import steps
        res = steps.run_setup(lambda s, t: print(f"[{s}] {t}", flush=True),
                              lambda f: None, mic="--no-mic" not in argv, download="--no-download" not in argv,
                              fallback_model="--fallback-model" in argv)
        print(res)
        return 0 if all(v == "ok" for v in res.values()) else 1
    from ..logtrim import trim_logs
    trim_logs()
    from .gui import main as gui
    return gui()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
