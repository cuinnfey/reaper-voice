"""What the voice loop shows in REAPER when it runs without a terminal: <spool>/hud.json, read by reaper_voice_hud.lua.

A flat JSON object {ts, status, heard, reply, focus}. status: starting | ready | listening | thinking | error | off.
Also the pid file (the loop removes its own pid file when it ends) and the macOS permission check for a loop started by
REAPER: macOS asks about REAPER, not Terminal, for the Microphone and for Input Monitoring."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

MIC_HELP = ("No sound from the microphone. macOS gives the voice loop REAPER's permission: open System Settings > "
            "Privacy & Security > Microphone, switch REAPER on, quit REAPER (Cmd+Q) and open it again.")
KEYS_HELP = ("The push-to-talk key is blocked. Either give REAPER Input Monitoring and Accessibility in System Settings > "
             "Privacy & Security (then restart REAPER), or use the REAPER action 'reaper_voice_talk.lua' as push-to-talk "
             "(the toggle starts voice with --ptt spool, which needs no permission).")


class Hud:
    def __init__(self, spool: str | Path | None, echo=None):
        self.dir = Path(spool) if spool else None
        self.echo = echo                       # e.g. print, for a terminal
        self.status = ""                       # last status written
        self.focus = ""                        # "kick in, kick out": what "it" and "them" mean now; shown by the HUD window

    def write(self, status: str, reply: str = "", heard: str = "") -> None:
        self.status = status
        if self.echo:
            self.echo(f"[{status}] {('heard: ' + repr(heard) + ' | ') if heard else ''}{reply}")
        if not self.dir:
            return
        try:
            tmp = self.dir / "hud.json.tmp"
            tmp.write_text(json.dumps({"ts": int(time.time()), "status": status, "heard": heard[:300], "reply": reply[:600], "focus": self.focus[:200]}))
            os.replace(tmp, self.dir / "hud.json")
        except OSError:
            pass

    def drop_pid(self) -> None:
        """Remove <spool>/voice.pid if it names this process (the toggle wrote it)."""
        if not self.dir:
            return
        p = self.dir / "voice.pid"
        try:
            if p.read_text().strip() == str(os.getpid()):
                p.unlink()
                (self.dir / "voice.alive").unlink(missing_ok=True)
        except OSError:
            pass


def _exit_now(code: int = 0) -> None:
    """os._exit skips atexit, so stop the app's own Ollama (if we started one) first."""
    from . import ollama_runtime
    ollama_runtime.stop()
    os._exit(code)


class Liveness:
    """What the REAPER toggle reads instead of running `ps`: <spool>/voice.alive holds a unix time, rewritten every second
    from a daemon thread that starts before any model loads. <spool>/voice.stop (written by the toggle) makes this thread
    clean up and end the process at once with os._exit, so a stop never waits for Whisper or the LLM to unload."""

    def __init__(self, hud: Hud, period_s: float = 1.0, exit_fn=None):
        self.hud, self.period, self.exit_fn = hud, period_s, exit_fn or _exit_now

    def beat(self) -> bool:
        """One tick. Returns True when a stop was requested (after cleanup)."""
        d = self.hud.dir
        if not d:
            return False
        try:
            if (d / "voice.stop").exists():
                self.hud.write("off", "Voice control is off.")
                self.hud.drop_pid()
                (d / "voice.alive").unlink(missing_ok=True)
                (d / "voice.stop").unlink(missing_ok=True)
                return True
            tmp = d / "voice.alive.tmp"
            tmp.write_text(str(int(time.time())))
            os.replace(tmp, d / "voice.alive")
        except OSError:
            pass
        return False

    def start(self) -> None:
        import threading
        if not self.hud.dir:
            return
        try:
            (self.hud.dir / "voice.pid").write_text(str(os.getpid()))
        except OSError:
            pass

        def run():
            while True:
                if self.beat():
                    self.exit_fn(0)
                    return
                time.sleep(self.period)
        threading.Thread(target=run, name="voice-alive", daemon=True).start()


def silent(audio, threshold: float = 1e-6) -> bool:
    """A clip of pure digital silence means macOS gave us a muted microphone (permission denied), not a quiet room."""
    import numpy as np
    return len(audio) > 1600 and float(np.max(np.abs(audio))) < threshold


def probe_inputs(skip: str = "", seconds: float = 0.4) -> dict:
    """Peak (0..1) of every other input device, 1 channel for `seconds` each. Only called after a silent clip."""
    import sounddevice as sd
    from .audio_input.capture import is_phone
    out = {}
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] < 1 or d["name"] == skip or is_phone(d["name"]):   # a phone mic would light the phone's indicator
            continue
        buf = []
        try:
            with sd.InputStream(device=i, channels=1, dtype="float32", callback=lambda x, *_: buf.append(float(abs(x).max()))):
                time.sleep(seconds)
            out[d["name"]] = max(buf, default=0.0)
        except Exception:  # noqa: BLE001 - a device that cannot open says nothing about permission
            continue
    return out


def silence_help(info: dict, probe=probe_inputs) -> str:
    """Why a clip was digital silence. The macOS microphone permission belongs to the app (REAPER), not to a device, so it is
    named only when every input device reads exact zeros. When another device has sound, the fault is this device."""
    dev = info.get("device", "this device")
    try:
        others = probe(skip=dev)
    except Exception:  # noqa: BLE001
        others = {}
    live = [n for n, pk in others.items() if pk > 1e-6]
    if live or not others:
        if not live:
            return MIC_HELP
        return (f"{dev} sends exact zeros (digital silence). Other inputs work ({', '.join(live)}), so this is not the macOS "
                "microphone permission. On an Apollo: the TALKBACK channels have sound only while TALK is on; for a normal mic "
                "pick a mic channel in the Channels list, and check that REAPER and UA Console have the device open.")
    return MIC_HELP
