"""Short memory of what the user just worked on, so "it", "them", "louder" and "a bit more" need no guessing.

Kept in the Toolbox. It forgets after FOCUS_COMMANDS commands without a new target, or FOCUS_SECONDS seconds."""
from __future__ import annotations

import time
from typing import Callable

FOCUS_COMMANDS = 5
FOCUS_SECONDS = 120.0
PRONOUNS = {"it", "them", "they", "those", "these", "that", "this", "that track", "this track", "those tracks", "these tracks",
            "the same one", "same one", "the same", "same", "the same ones", "the same track", "the same tracks", "same track",
            "same tracks", "that one", "this one", "those ones", "them both", "both of them"}
REPEAT_TOOLS = ("adjust_volume_db", "set_fx_param")


class Focus:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.tracks: list[dict] = []          # [{guid, name}]
        self.fx: dict | None = None           # {guid, track, fx_index, fx, param}
        self.last: tuple[str, dict] | None = None    # the last repeatable change: (tool, args)
        self._t = 0.0
        self._cmds = 0

    # a new spoken command: age the memory
    def new_command(self) -> None:
        self._cmds += 1

    def _fresh(self) -> None:
        self._t, self._cmds = self.clock(), 0

    @property
    def active(self) -> bool:
        return bool(self.tracks or self.fx) and self._cmds < FOCUS_COMMANDS and self.clock() - self._t <= FOCUS_SECONDS

    def clear(self) -> None:
        self.tracks, self.fx, self.last = [], None, None

    def touch_tracks(self, tracks: list[dict]) -> None:
        self.tracks = [{"guid": t["guid"], "name": t["name"]} for t in tracks]
        self._fresh()

    def touch_fx(self, track: dict, fx_index: int, fx: str, param: str | None = None) -> None:
        self.fx = {"guid": track["guid"], "track": track["name"], "fx_index": fx_index, "fx": fx, "param": param}
        self.tracks = [{"guid": track["guid"], "name": track["name"]}]
        self._fresh()

    def remember_change(self, tool: str, args: dict) -> None:
        self.last = (tool, dict(args))

    def guids(self) -> list[str]:
        return [t["guid"] for t in self.tracks] if self.active else []

    def last_touched(self) -> dict:
        """Same shape as REAPER's last_touched, used when REAPER has none."""
        return {"guid": self.fx["guid"], "fx_index": self.fx["fx_index"]} if self.active and self.fx else {}

    def describe(self, names: list[str] | None = None) -> str:
        """Text for the HUD: 'kick in, kick out' (+ ' / ReaEQ: high pass freq')."""
        if not self.active:
            return ""
        out = ", ".join(names if names is not None else [t["name"] for t in self.tracks])
        if self.fx:
            out += f" | {self.fx['fx']}" + (f": {self.fx['param']}" if self.fx.get("param") else "")
        return out
