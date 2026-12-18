"""Live ReaperClient. Talks to reaper_side/reaper_voice_bridge.lua through a spool directory.

<spool>/in/<ts>-<id>.json   requests (written here: tmp file + rename)
<spool>/out/<id>.json       replies from the Lua script
<spool>/state.json          {"ts", "state"} written by the script after every write and about once a second
<spool>/heartbeat           unix time written by the script every ~0.5 s
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from pathlib import Path

from . import protocol
from .client import BridgeOffline
from .protocol import error

log = logging.getLogger("reaper_voice.spool")

OFFLINE_HELP = ("REAPER bridge is not running. To reconnect: in REAPER open Actions > Show action list, "
                "run 'Script: reaper_voice_bridge.lua' (it may be listed as 'Custom: reaper_voice_bridge.lua'). Running it again "
                "restarts it. If nothing starts it, quit REAPER completely (Cmd+Q), start it again and run the action once. "
                "Errors are in <spool>/bridge.log.")

# Seconds to wait for a reply. Ops that open dialogs-free but heavy work get longer.
OP_TIMEOUT = {"apply_organization": 30.0, "copy_fx": 30.0, "save_as": 30.0, "save_template": 30.0,
              "open_project_in_tab": 30.0, "add_eq_band": 15.0, "get_fx_params": 15.0, "set_fx_param": 15.0,
              "preset_scan": 60.0, "preset_step": 15.0, "make_bus": 15.0, "stereo_fix": 15.0, "shift_volume": 15.0,
              "probe_fader": 15.0, "list_items": 30.0, "apply_edits": 60.0, "review_markers": 15.0, "add_eq_bands": 30.0, "read_notes": 30.0, "write_notes": 30.0, "render_run": 900.0, "render_set": 10.0, "render_get": 10.0}
DEFAULT_TIMEOUT = 5.0


def default_spool_dir() -> Path:
    """Same place the Lua script uses: <REAPER resource path>/Scripts/reaper_voice_spool."""
    if env := os.environ.get("REAPER_VOICE_SPOOL_DIR"):
        return Path(env).expanduser()
    if env := os.environ.get("REAPER_RESOURCE_PATH"):
        return Path(env).expanduser() / "Scripts" / "reaper_voice_spool"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "REAPER"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home())) / "REAPER"
    else:
        base = Path.home() / ".config" / "REAPER"
    return base / "Scripts" / "reaper_voice_spool"


def outdated_help(running: str | None, has_loader: bool, op: str | None = None) -> str:
    """What to tell the user when the script in REAPER is not the version this app needs."""
    what = f"The REAPER bridge script is version {running or 'unknown (older than 0.3)'}; this app needs {protocol.EXPECTED_BRIDGE_VERSION}"
    what += f" (it does not know '{op}')." if op else "."
    repo = Path(__file__).resolve().parents[3] / "reaper_side"
    if has_loader:
        return (f"{what} Install the new file and it reloads itself within 2 seconds, no restart: "
                f"cd {repo.parent} && .venv/bin/python -m reaper_voice.reaper_bridge.install")
    return (f"{what} That is the old single-file script, which cannot reload itself. One time only: "
            f"cd {repo.parent} && .venv/bin/python -m reaper_voice.reaper_bridge.install, then quit REAPER completely (Cmd+Q), "
            "start it again and run the action 'Script: reaper_voice_bridge.lua' once. After that, upgrades need no restart.")


class SpoolClient:
    def __init__(self, spool_dir: str | Path | None = None, *, timeout: float | None = None, poll_s: float = 0.005,
                 heartbeat_max_age: float = 3.0, state_max_age: float = 3.0, clock=time.time, sleep=time.sleep,
                 require_project: str | list[str] | tuple[str, ...] | None = None):
        self.dir = Path(spool_dir) if spool_dir else default_spool_dir()
        self.timeout, self.poll_s = timeout, poll_s
        self.heartbeat_max_age, self.state_max_age = heartbeat_max_age, state_max_age
        self.clock, self.sleep = clock, sleep
        # Opt-in guard. Every call (reads too) first checks the active project's name, and the bridge checks it again
        # inside REAPER right before it runs the op, so a tab switch between the two cannot slip through.
        self.require_project = [require_project] if isinstance(require_project, str) else list(require_project or [])
        self._warn_if_open()

    # ---- liveness ----
    def _warn_if_open(self) -> None:
        try:
            if self.dir.exists() and self.dir.stat().st_mode & 0o022:
                log.warning("spool dir %s is writable by others; run: chmod 700 '%s'", self.dir, self.dir)
        except OSError:
            pass

    def heartbeat_age(self) -> float | None:
        try:
            return self.clock() - int((self.dir / "heartbeat").read_text().strip())
        except (OSError, ValueError):
            return None

    def bridge_info(self) -> dict:
        """bridge section of state.json (version, loader), or {} when unreadable."""
        try:
            return json.loads((self.dir / "state.json").read_text())["state"].get("bridge") or {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def version_problem(self) -> str | None:
        """None when the running script is the version this app needs, else what to do."""
        b = self.bridge_info()
        if protocol.version_tuple(b.get("version")) >= protocol.version_tuple(protocol.MIN_BRIDGE_VERSION) and b.get("loader"):
            return None                                # older ops all work; a new op answers bridge_outdated with the fix
        return outdated_help(b.get("version"), bool(b.get("loader")))

    def alive(self) -> bool:
        age = self.heartbeat_age()
        return age is not None and age <= self.heartbeat_max_age

    def busy(self, max_stale_s: float = 60.0) -> bool:
        """The heartbeat is stale but not gone and a request is waiting in in/: the script is inside one long op."""
        age = self.heartbeat_age()
        if age is None or age <= self.heartbeat_max_age or age > max_stale_s:
            return False
        try:
            return any((self.dir / "in").iterdir())
        except OSError:
            return False

    # ---- ReaperClient ----
    def get_state(self) -> dict:
        if not self.alive():
            raise BridgeOffline(OFFLINE_HELP)
        state = self._fresh_state_file()
        if state is None:
            r = self._roundtrip("get_state", {}, None)
            if not r["ok"]:
                raise BridgeOffline(f"REAPER bridge did not return state: {r['error']['message']}")
            state = r["result"]["state"]
        state.setdefault("last_take", None)
        state.setdefault("last_touched", None)
        return state

    def project_problem(self) -> str | None:
        """None when no guard is set or the active project is an allowed one, else the refusal text."""
        if not self.require_project:
            return None
        try:
            name = str(self.get_state()["project"]["name"])
        except (BridgeOffline, KeyError, TypeError):
            name = ""
        if name.lower().startswith(tuple(p.lower() for p in self.require_project)):
            return None
        return (f"Refused: the active REAPER project is '{name}', this run may only touch a project named "
                f"{' or '.join(repr(p) for p in self.require_project)}. Nothing was sent.")

    def call(self, op: str, args: dict, undo_label: str | None = None) -> dict:
        bad = protocol.validate(op, args)
        if bad:
            return bad
        if not self.alive():
            return error("bridge_offline", OFFLINE_HELP)
        if (why := self.project_problem()):
            return error("wrong_project", why)
        if op == "get_state":
            try:
                return {"ok": True, "result": {"state": self.get_state()}}
            except BridgeOffline as e:
                return error("bridge_offline", str(e))
        return self._roundtrip(op, args, undo_label)

    # ---- internals ----
    def _fresh_state_file(self) -> dict | None:
        try:
            data = json.loads((self.dir / "state.json").read_text())
            if self.clock() - float(data["ts"]) <= self.state_max_age and isinstance(data["state"], dict) \
                    and "tracks" in data["state"]:
                return data["state"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _roundtrip(self, op: str, args: dict, undo_label: str | None) -> dict:
        req = protocol.Request(op=op, args=args, undo_label=undo_label, require_project=self.require_project or None)
        payload = req.model_dump()
        if payload.get("require_project") is None:
            payload.pop("require_project", None)
        payload["ts"] = self.clock()
        inbox, outbox = self.dir / "in", self.dir / "out"
        name = f"{time.time_ns():020d}-{req.id}.json"
        tmp = inbox / (name + ".tmp")
        try:
            tmp.write_text(json.dumps(payload))
            os.replace(tmp, inbox / name)
        except OSError as e:
            return error("bridge_offline", f"cannot write to the spool dir: {e}")
        reply_path = outbox / f"{req.id}.json"
        limit = self.timeout if self.timeout is not None else OP_TIMEOUT.get(op, DEFAULT_TIMEOUT)
        started = last_alive_check = self.clock()
        while True:
            reply = self._read_reply(reply_path)
            if reply is not None:
                return reply
            now = self.clock()
            if now - last_alive_check >= 0.5:
                last_alive_check = now
                # A stale heartbeat while the script holds our request (file gone from in/) means it is
                # busy on it: one long op blocks the defer loop. Keep waiting up to the op timeout.
                # Offline only when the heartbeat file is gone (script exited) or it never took the request.
                busy = self.heartbeat_age() is not None and not (inbox / name).exists()
                if not self.alive() and not busy:
                    self._drop(inbox / name)
                    return error("bridge_offline", OFFLINE_HELP)
            if now - started >= limit:
                self._drop(inbox / name)
                reply = self._read_reply(reply_path)       # it may have landed in the last instant
                if reply is not None:
                    return reply
                return error("timeout", f"REAPER did not answer {op} within {limit:g}s. Is a dialog open in REAPER?")
            self.sleep(self.poll_s)

    @staticmethod
    def _drop(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass

    def _read_reply(self, path: Path) -> dict | None:
        try:
            raw = path.read_text()
        except OSError:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None                                   # not fully visible yet; the writer renames atomically
        self._drop(path)
        if data.get("ok"):
            res = data.get("result")
            return {"ok": True, "result": res if isinstance(res, dict) else {}}
        e = data.get("error") or {}
        if e.get("code") == "unknown_op":
            b = self.bridge_info()
            op = str(e.get("message", "")).split("'")[1] if "'" in str(e.get("message", "")) else None
            return error("bridge_outdated", outdated_help(b.get("version"), bool(b.get("loader")), op))
        return error(str(e.get("code", "refused")), str(e.get("message", "unknown error")))
