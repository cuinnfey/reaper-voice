"""Runs reaper_side/reaper_voice_bridge.lua under lupa against tests/fake_reaper.lua.

Not REAPER: this checks the Lua's own logic and syntax, the JSON codec and the spool protocol.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa", reason="pip install lupa (dev extra) to run the Lua bridge tests")

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_LUA = ROOT / "reaper_side" / "reaper_voice_bridge_core.lua"
LOADER_LUA = ROOT / "reaper_side" / "reaper_voice_bridge.lua"
FAKE_LUA = Path(__file__).with_name("fake_reaper.lua")


def _tolist(t):
    """Lua table -> python (arrays become lists, others dicts)."""
    if lupa.lua_type(t) != "table":
        return t
    keys = list(t.keys())
    if keys and all(isinstance(k, int) for k in keys) and sorted(keys) == list(range(1, len(keys) + 1)):
        return [_tolist(t[k]) for k in sorted(keys)]
    return {k: _tolist(t[k]) for k in keys}


class LuaBridge:
    def __init__(self, tmp_path: Path, **fake_opts):
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        self.tmp = tmp_path
        self.spool = tmp_path / "spool"
        self.resource = tmp_path / "resource"
        self.resource.mkdir()
        g = self.lua.globals()
        g["__resource_path"] = str(self.resource)
        g["__mkdir"] = lambda p: os.makedirs(p, exist_ok=True)
        g["__listdir"] = lambda p: self.lua.table_from(sorted(os.listdir(p)) if os.path.isdir(p) else [])
        g["REAPER_VOICE_TEST"] = True
        fake = self.lua.execute(FAKE_LUA.read_text())
        opts = self.lua.table_from(fake_opts, recursive=True)
        self.R = fake.new(opts)
        g["reaper"] = self.R
        self.M = self.lua.execute(BRIDGE_LUA.read_text())
        # Poor man's luacheck: from here on, reading or writing an undefined global is an error (catches typos).
        self.lua.execute("setmetatable(_G, {__index = function(_, k) error('undefined global ' .. tostring(k), 2) end,"
                         " __newindex = function(_, k) error('global write ' .. tostring(k), 2) end})")
        self.M._internal.init_spool(str(self.spool))
        self.n = 0

    # ---- fake project building ----
    def tracks(self, *specs):
        """specs: names or (name, depth). Returns the Lua track objects."""
        out = []
        for s in specs:
            name, depth = (s, 0) if isinstance(s, str) else s
            out.append(self.R.add_track(name, depth))
        return out

    # ---- spool driving ----
    def send_raw(self, text: str, name: str | None = None) -> str:
        rid = uuid.uuid4().hex
        self.n += 1
        fn = name or f"{self.n:020d}-{rid}.json"
        (self.spool / "in" / fn).write_text(text)
        return rid

    def send(self, op, args=None, label=None, **extra):
        import time
        rid = uuid.uuid4().hex
        self.n += 1
        req = {"id": rid, "op": op, "args": args or {}, "undo_label": label, "ts": time.time(), **extra}
        (self.spool / "in" / f"{self.n:020d}-{rid}.json").write_text(json.dumps(req))
        self.M.step()
        out = self.spool / "out" / f"{rid}.json"
        assert out.exists(), f"no reply for {op}"
        return json.loads(out.read_text())

    def ok(self, op, args=None, label=None):
        r = self.send(op, args, label)
        assert r["ok"], r
        return r["result"]

    def err(self, op, args=None):
        r = self.send(op, args)
        assert not r["ok"], r
        return r["error"]

    def state(self):
        return self.ok("get_state")["state"]

    def calls(self):
        """Recorded REAPER calls that matter, as lists: ["Main_OnCommand", id] / ["Main_SaveProjectEx", path, opts]."""
        return _tolist(self.R.calls) if len(self.R.calls) else []

    def undo(self):
        return _tolist(self.R.undo) if len(self.R.undo) else []
