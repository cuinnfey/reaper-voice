from __future__ import annotations

from typing import Protocol


class ReaperClient(Protocol):
    def get_state(self) -> dict: ...

    def call(self, op: str, args: dict, undo_label: str | None = None) -> dict:
        """Return {"ok": True, "result": {...}} or {"ok": False, "error": {"code","message"}}."""
        ...


class BridgeOffline(RuntimeError):
    pass


def make_client(settings, mock: bool = False, require_project=None):
    """Live SpoolClient by default. --mock gives the mock. REAPER_DRY_RUN=1 wraps a client so writes are only logged:
    the live one if the bridge is running, else the mock. Spool dir: settings.spool_dir, env REAPER_VOICE_SPOOL_DIR,
    else REAPER's resource path."""
    from .dry_run import DryRunClient
    from .mock import MockReaperClient
    from .spool import OFFLINE_HELP, SpoolClient
    live = SpoolClient(getattr(settings, "spool_dir", None), require_project=require_project)
    if settings.dry_run:
        return DryRunClient(live if live.alive() else MockReaperClient())
    if mock:
        return MockReaperClient()
    if not live.alive():
        raise BridgeOffline(OFFLINE_HELP + " Or pass --mock / set REAPER_DRY_RUN=1.")
    if (problem := live.version_problem()):
        import logging
        import sys
        logging.getLogger("reaper_voice.bridge").warning(problem)
        print("[bridge version] " + problem, file=sys.stderr)
    return live
