"""The voice input follows REAPER's own audio device (Preferences > Audio > Device).

Where the name comes from, in order:
  1. the bridge (op audio_device: reaper.GetAudioDeviceInfo "IDENT_IN" and "SRATE"): live, follows a change in REAPER at once
  2. reaper.ini, key coreaudioindevnew in [REAPER] (read only): when the bridge is down. Only as fresh as REAPER's last save.
  3. None: the caller uses the macOS default input.
config input_device: "" or "reaper" = follow REAPER; "default" = macOS default input; anything else = that device (name part
or index), whatever REAPER uses.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

from .capture import MicError, is_phone, resolve_device

log = logging.getLogger("reaper_voice.audio")

INI_KEY = "coreaudioindevnew"         # macOS CoreAudio input device in reaper.ini ([REAPER] section)
FOLLOW = ("", "reaper")


def is_follow(spec) -> bool:
    return str(spec or "").strip().lower() in FOLLOW


def resource_dir(spool_dir) -> Path:
    """REAPER's resource folder: env REAPER_RESOURCE_PATH, else two levels above the spool (<res>/Scripts/<spool>)."""
    if env := os.environ.get("REAPER_RESOURCE_PATH"):
        return Path(env).expanduser()
    return Path(spool_dir).parents[1]


def read_ini(resource: Path) -> str | None:
    """Input device name from <resource>/reaper.ini, or None. Never writes."""
    if not INI_KEY:
        return None
    try:
        text = (resource / "reaper.ini").read_text(errors="replace")
    except OSError:
        return None
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[REAPER]" and line.lower().startswith(INI_KEY + "="):
            return line.split("=", 1)[1].strip() or None
    return None


def reaper_device(client=None, spool_dir=None) -> dict:
    """{"name", "srate", "source": "reaper" | "ini" | "none"}. client: anything with call(op, args) (SpoolClient)."""
    if client is not None:
        try:
            r = client.call("audio_device", {})
            if r.get("ok") and r["result"].get("input"):
                res = r["result"]
                return {"name": res["input"], "srate": int(res["srate"]) if res.get("srate") else None, "source": "reaper"}
        except Exception as e:  # noqa: BLE001 - bridge down, busy or too old: fall through to the ini file
            log.debug("audio_device from the bridge failed: %s", e)
    if spool_dir is None and client is not None:
        spool_dir = getattr(client, "dir", None)
    if spool_dir is not None:
        name = read_ini(resource_dir(spool_dir))
        if name:
            return {"name": name, "srate": None, "source": "ini"}
    return {"name": None, "srate": None, "source": "none"}


def match_device(name: str | None, devices) -> tuple[int, str] | None:
    """Map REAPER's device name to a CoreAudio input device: exact, then case-insensitive, then one contains the other."""
    if not name:
        return None
    want = name.strip().lower()
    ins = [(i, d["name"]) for i, d in enumerate(devices)
           if d["max_input_channels"] > 0 and (not is_phone(d["name"]) or is_phone(want))]   # never fall back to a phone mic
    for test in (lambda n: n == name, lambda n: n.lower() == want,
                 lambda n: want in n.lower() or n.lower() in want):
        for i, n in ins:
            if test(n):
                return i, n
    return None


def pick_input(cfg_device, followed: dict, devices) -> tuple[object, str, str]:
    """-> (device spec for Recorder, why, source). spec None = macOS default input. Raises MicError for a bad explicit name."""
    spec = str(cfg_device or "").strip()
    if spec.lower() == "default":
        return None, "macOS default input (input_device = default)", "default"
    if not is_follow(spec):
        resolve_device(spec, devices)                       # raises MicError listing the inputs
        return spec, f"input_device = {spec}", "config"
    m = match_device(followed.get("name"), devices)
    if m:
        return m[0], f"follows REAPER ({followed['source']}): {followed['name']}", followed["source"]
    if followed.get("name"):
        return None, f"REAPER uses {followed['name']!r}, which is not an input here. Using the macOS default input.", "default"
    return None, "REAPER's device is unknown. Using the macOS default input.", "default"


class DeviceWatcher:
    """Asks REAPER which device it uses every `period_s` (own thread: the bridge call can take its time) and keeps the
    answer in .info. The voice loop compares .info["name"] with the device it opened and reopens when they differ."""

    def __init__(self, client_factory, spool_dir=None, period_s: float = 1.0, reader=reaper_device):
        self.client_factory, self.spool_dir, self.period, self.reader = client_factory, spool_dir, period_s, reader
        self.info: dict = {"name": None, "srate": None, "source": "none"}
        self._stop = threading.Event()

    def poll(self) -> dict:
        try:
            client = self._client
        except AttributeError:
            client = self._client = self.client_factory()
        self.info = self.reader(client, self.spool_dir)
        return self.info

    def start(self) -> "DeviceWatcher":
        def run():
            while not self._stop.is_set():
                try:
                    self.poll()
                except Exception:  # noqa: BLE001
                    log.exception("device watcher")
                self._stop.wait(self.period)
        self.poll()                                          # first answer before the stream opens
        threading.Thread(target=run, name="device-watch", daemon=True).start()
        return self

    def close(self) -> None:
        self._stop.set()


def input_devices(refresh: bool = False):
    """sounddevice's device list. refresh=True re-reads it (a device plugged in since start): only with NO stream open,
    because it restarts PortAudio."""
    import sounddevice as sd
    if refresh:
        sd._terminate()
        sd._initialize()
    return sd.query_devices()


if sys.platform != "darwin":
    INI_KEY = ""                                             # shortcut: only the macOS ini key is known; other systems use the live answer
