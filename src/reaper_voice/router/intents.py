from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Intent:
    tool: str
    args: dict = field(default_factory=dict)
