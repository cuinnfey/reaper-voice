"""The microphone, as the REAPER HUD window sees and sets it. One small thread (tick every 0.25 s) does four things:

  * follows REAPER's audio device: when DeviceWatcher reports a new one, the stream is closed and opened on it
  * reads <spool>/voice_input.json (written by reaper_voice_hud.lua): channel, pair (1 = two channels averaged), talk
    (1 = the Apollo TALK button is push-to-talk), meter (1 = the channel list is open). Changes are applied at once and
    channel / pair / talk are saved to <user dir>/config.toml (input_channel, input_channels, talk_button)
  * writes <spool>/voice_levels.txt: device, rate, the choice, and while meter = 1 a peak level per channel (4 Hz).
    Plain "key=value" lines and "ch<TAB>n<TAB>name<TAB>dB" lines, so the Lua window needs no JSON parser.
  * never changes the stream while a clip is being recorded; it tries again on the next tick.
Only the wanted channels are opened, except while meter = 1 (all of them, so each can be shown).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from ..config import save_user_values
from .capture import MicError, default_input, resolve_device
from .follow import input_devices, pick_input
from .inputs import channel_names
from .talkback import find_talkback

log = logging.getLogger("reaper_voice.audio")


class InputControl:
    def __init__(self, cfg, rec, spool_dir, watcher, gate=None, hud=None, devices_fn=input_devices, names_fn=channel_names,
                 save_fn=save_user_values, clock=time.monotonic):
        self.cfg, self.rec, self.dir, self.watcher, self.gate, self.hud = cfg, rec, Path(spool_dir) if spool_dir else None, watcher, gate, hud
        self.devices_fn, self.names_fn, self.save_fn, self.clock = devices_fn, names_fn, save_fn, clock
        self.state = {"channel": max(int(cfg.input_channel or 1), 1), "pair": int(cfg.input_channels) > 1,
                      "talk": bool(cfg.talk_button), "meter": False}
        self.names: list[str] = []
        self.why = ""
        self.note = ""                                 # a problem to show next to the device (bad channel, no TALKBACK)
        self.talk_channel = 0
        self._sig = None                               # what the stream is open on
        self._failed = None                            # a signature that did not open: not retried until something changes
        self._in_mtime = None
        self._last_pub = 0.0
        self._gate_started = False
        self._names_cache: dict = {}
        self._clear = False                            # a mode change happened: replace a stale HUD error on the next apply
        self._last_gate_log = 0.0
        self._zero_warned = None
        self._stop = threading.Event()

    # ---- what to open --------------------------------------------------------------------------------
    def _plan(self) -> dict:
        devices = self.devices_fn()
        spec, self.why, _ = pick_input(self.cfg.input_device, self.watcher.info if self.watcher else {}, devices)
        index, name = resolve_device(spec, devices)
        if index is None:                              # macOS default input
            import sounddevice as sd
            index = default_input(devices, sd.default.device[0])          # never a phone mic
            name = devices[index]["name"] if index is not None else None
        max_ch = devices[index]["max_input_channels"] if index is not None and index >= 0 else 1
        channel, n, tap, self.note, self.talk_channel = self.state["channel"], 2 if self.state["pair"] else 1, None, "", 0
        if self.state["talk"] and name:
            try:
                _, self.talk_channel = find_talkback(name, self.cfg.talkback_channel, devices, self.names_fn)
                channel, n, tap = self.talk_channel, 1, (self.gate.tap(lambda: self.rec.native_sr) if self.gate else None)
            except MicError as e:
                self.note = str(e)
        if not tap and name:
            try:
                for c in range(channel, channel + n):
                    if "talkback" in (self._names(name, max_ch) or [""] * c)[c - 1].lower():
                        self.note = f"Channel {c} is a TALKBACK channel: it has sound only while TALK is on. Pick a mic channel, or turn on the TALK button switch."
            except (IndexError, MicError):
                pass
        if channel + n - 1 > max_ch:
            self.note = (self.note + " " if self.note else "") + f"{name!r} has {max_ch} input channel(s): using channel 1."
            channel, n = 1, min(n, max_ch)
        return {"device": spec, "name": name, "channel": channel, "channels": n, "tap": tap, "meter": self.state["meter"],
                "sig": (name, channel, n, tap is not None, self.state["meter"])}

    def apply(self) -> bool:
        """Open (or reopen) the stream when anything it depends on changed. Returns True when it was (re)opened."""
        try:
            plan = self._plan()
        except MicError as e:
            self._report(str(e))
            return False
        if plan["sig"] == self._sig and self._clear and self.hud and not self.rec.recording:
            self._clear = False                        # same stream, new mode flags: still drop an old error line
            if getattr(self.hud, "status", "") == "error":
                self.hud.write("ready", self._ready_text(plan))
        if plan["sig"] == self._sig or plan["sig"] == self._failed:
            return False
        if self.rec.recording:
            return False                               # a clip is being recorded: the next tick
        first = self._sig is None
        try:
            self.rec.reconfigure(device=plan["device"], channel=plan["channel"], channels=plan["channels"], tap=plan["tap"],
                                 meter=plan["meter"])
        except MicError as e:
            self._failed = plan["sig"]
            self._report(str(e))
            return False
        self._sig, self._failed, self._clear, self._zero_warned = plan["sig"], None, False, None
        if plan["tap"] is not None and self.gate and not self._gate_started:
            self.gate.start()
            self._gate_started = True
        if not plan["tap"] and self.gate and self.gate.is_on:
            self.gate.is_on = False
            self.gate.on_up()
        self.names = self.names_fn(self.rec.device_name, 256) if plan["meter"] or first else self.names
        log.info("input open: %s ch %s+%s (%s) %s", self.rec.device_name, plan["channel"], plan["channels"], self.why,
                 "TALK button" if plan["tap"] is not None else "")
        if not first and self.hud:
            self.hud.write("ready", self._ready_text(plan))
        return True

    def _names(self, name, max_ch):
        if (name, max_ch) not in self._names_cache:      # Core Audio lookup: once per device, not every tick
            self._names_cache[(name, max_ch)] = self.names_fn(name, max_ch)
        return self._names_cache[(name, max_ch)]

    def _ready_text(self, plan) -> str:
        if plan["tap"] is not None:
            return f"TALK button mode: hold TALK on the Apollo and speak. (TALKBACK channel {plan['channel']} of {self.rec.device_name})"
        return f"Microphone: {self.rec.device_name}, channel {plan['channel']}. ({self.why})"

    def _report(self, msg: str) -> None:
        self.note = msg
        log.warning("input: %s", msg)
        if self.hud:
            self.hud.write("error", msg)

    # ---- the HUD window's choices ---------------------------------------------------------------------
    def read_choice(self) -> bool:
        """Apply <spool>/voice_input.json when it changed. Saves channel / pair / talk when they changed."""
        if not self.dir:
            return False
        p = self.dir / "voice_input.json"
        try:
            m = p.stat().st_mtime_ns
            if m == self._in_mtime:
                return False
            self._in_mtime = m
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            return False
        new = dict(self.state)
        if isinstance(d.get("channel"), int) and d["channel"] >= 1:
            new["channel"] = d["channel"]
        for k in ("pair", "talk", "meter"):
            if k in d:
                new[k] = bool(d[k])
        changed = {k for k in new if new[k] != self.state[k]}
        self.state = new
        if changed - {"meter"}:
            try:
                self.save_fn({"input_channel": new["channel"], "input_channels": 2 if new["pair"] else 1,
                              "talk_button": new["talk"]})
            except OSError as e:
                log.warning("could not save the input choice: %s", e)
        return bool(changed)

    # ---- file for the window ------------------------------------------------------------------------
    def publish(self) -> None:
        if not self.dir:
            return
        s, lines = self.state, []
        lines += [f"ts={int(time.time())}", f"device={self.rec.device_name}", f"srate={self.rec.native_sr}", f"why={self.why}",
                  f"note={' '.join(self.note.split())[:200]}", f"channel={s['channel']}", f"pair={int(s['pair'])}",
                  f"talk={int(s['talk'])}", f"talkch={self.talk_channel}", f"meter={int(s['meter'])}",
                  f"blocks={self.rec.blocks}", f"nonzero_blocks={self.rec.nonzero_blocks}"]
        if self.gate and self.talk_channel and s["talk"]:
            lines += [f"gate={int(self.gate.is_on)}", f"gate_db={self.gate.level_db:.1f}", f"gate_floor={self.gate.floor_db:.1f}"]
        peaks = self.rec.take_peaks() if s["meter"] else None
        for i, db in enumerate(peaks or [], 1):
            name = self.names[i - 1] if i - 1 < len(self.names) and not self.names[i - 1].isdigit() else ""
            if "talkback" in name.lower():
                name += " (only while TALK is on)"
            lines.append(f"ch\t{i}\t{name or 'Input ' + str(i)}\t{db:.1f}")
        try:
            tmp = self.dir / "voice_levels.txt.tmp"
            tmp.write_text("\n".join(lines) + "\n")
            os.replace(tmp, self.dir / "voice_levels.txt")
        except OSError:
            pass

    def watch(self, now: float) -> None:
        """Log the gate state every 10 s, and say once when a normal microphone channel delivers only exact zeros."""
        r = self.rec
        if self.gate and self.talk_channel and self.state["talk"] and now - self._last_gate_log >= 10:
            self._last_gate_log = now
            log.info("gate: on=%s level=%.1f dB floor=%.1f dB open_db=%.1f fed=%d driver blocks=%d nonzero=%d ch=%s", self.gate.is_on,
                     self.gate.level_db, self.gate.floor_db, self.gate.open_db, self.gate.fed, r.blocks, r.nonzero_blocks, self.talk_channel)
        if (not self.state["talk"] and r.blocks > 50 and r.nonzero_blocks == 0 and self._zero_warned != self._sig
                and time.monotonic() - r.opened_at > 5):
            self._zero_warned = self._sig
            self._report(f"{r.device_name} channel {self.state['channel']} sends exact zeros (digital silence), not a quiet room. "
                         "Check the device in REAPER (Preferences > Audio) and its driver app; other inputs may still work.")

    def tick(self) -> None:
        if self.read_choice():
            self._clear = True
        self.apply()
        self.watch(self.clock())
        now = self.clock()
        if now - self._last_pub >= (0.24 if self.state["meter"] else 1.0):
            self._last_pub = now
            self.publish()

    def start(self) -> "InputControl":
        if self.dir:
            try:
                (self.dir / "voice_input.json").unlink(missing_ok=True)      # a leftover meter = 1 from a closed window
            except OSError:
                pass
        self.apply()

        def run():
            while not self._stop.wait(0.25):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - never end the thread
                    log.exception("input control")
        threading.Thread(target=run, name="input-control", daemon=True).start()
        return self

    def close(self) -> None:
        self._stop.set()
