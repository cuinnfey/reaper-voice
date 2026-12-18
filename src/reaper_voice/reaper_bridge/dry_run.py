from __future__ import annotations

import logging

from . import protocol

log = logging.getLogger("reaper_voice.dry_run")


class DryRunClient:
    """Reads pass through. Writes are logged as WOULD: and never reach the wrapped client."""

    def __init__(self, inner):
        self.inner = inner
        self.would: list[tuple[str, dict]] = []

    def get_state(self) -> dict:
        return self.inner.get_state()

    def call(self, op, args, undo_label=None):
        bad = protocol.validate(op, args)
        if bad:
            return bad
        if protocol.is_read(op):
            return self.inner.call(op, args, undo_label)
        self.would.append((op, args))
        log.info("WOULD: %s %s", op, args)
        return {"ok": True, "result": {"dry_run": True}}
