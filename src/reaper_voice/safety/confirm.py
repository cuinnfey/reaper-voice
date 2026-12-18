"""Pending-action state for spoken confirm. Pending actions expire (default 15 s)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class Pending:
    summary: str
    run: Callable[[], dict]
    expires: float
    plan_id: str | None = None


class ConfirmState:
    def __init__(self, timeout_s: float = 15, clock: Callable[[], float] = time.monotonic):
        self.timeout_s, self.clock = timeout_s, clock
        self._p: Pending | None = None

    def set(self, summary: str, run: Callable[[], dict], plan_id: str | None = None, timeout_s: float | None = None) -> Pending:
        self._p = Pending(summary, run, self.clock() + (timeout_s or self.timeout_s), plan_id)
        return self._p

    def take(self) -> Pending | None:
        """Return the live pending action and clear it, or None when absent or expired."""
        p, self._p = self._p, None
        return p if p and self.clock() <= p.expires else None

    @property
    def active(self) -> bool:
        return bool(self._p and self.clock() <= self._p.expires)
