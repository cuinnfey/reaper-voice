"""The Apollo TALK button as push-to-talk.

UA does not expose the TALK button state to the computer. What it does expose: the talkback mic is a Core Audio input
(channels 'TALKBACK 1' / 'TALKBACK 2') that carries sound only while TALK is on. So "sound on that channel" = "TALK is on".

TalkbackGate watches blocks from that channel and calls on_down / on_up:
  down: the level stays above the threshold for attack_s (default 0.15 s)
  up:   the level stays below it for release_s (default 0.6 s), so a pause between words does not end the clip
The threshold is max(open_db, noise floor + margin_db). The floor follows the room while the gate is closed, so a latched
(always on) talkback mic with a noisy room still ends when you stop speaking.
shortcut: energy-based, not Silero. Silero still trims the clip afterwards (process_clip). Upgrade if keyboard clatter
or music near the talkback mic opens the gate."""
from __future__ import annotations

import queue
import threading

import numpy as np

from .capture import FLOOR_DB, MicError, resolve_device, to_db
from .inputs import channel_names, find_channel


class TalkbackGate:
    def __init__(self, on_down, on_up, attack_s: float = 0.15, release_s: float = 0.6, open_db: float = -50.0,
                 margin_db: float = 10.0):
        self.on_down, self.on_up = on_down, on_up
        self.attack_s, self.release_s, self.open_db, self.margin_db = attack_s, release_s, open_db, margin_db
        self.is_on = False
        self.floor_db = FLOOR_DB
        self.level_db = FLOOR_DB                                  # last block, for the log and the HUD file
        self.fed = 0
        self._seeded = False
        self._above_s = 0.0
        self._below_s = 0.0
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def feed(self, block: np.ndarray, sr: int) -> None:
        """One block of mono audio at sample rate sr. Calls on_down / on_up when the gate changes."""
        if len(block) == 0:
            return
        dt = len(block) / sr
        level = to_db(float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))))
        self.level_db, self.fed = level, self.fed + 1
        if not self._seeded:                                     # first block: take it as the room
            self._seeded, self.floor_db = True, level
        threshold = max(self.open_db, self.floor_db + self.margin_db)
        if level > threshold:
            self._above_s += dt
            self._below_s = 0.0
        else:
            self._below_s += dt
            self._above_s = 0.0
            if not self.is_on:                                   # learn the room only while closed
                self.floor_db = 0.95 * self.floor_db + 0.05 * level
        if not self.is_on and self._above_s >= self.attack_s:
            self.is_on = True
            self.on_down()
        elif self.is_on and self._below_s >= self.release_s:
            self.is_on = False
            self.floor_db = max(FLOOR_DB, self.floor_db)
            self.on_up()

    # The audio callback only queues blocks; a thread runs the gate, so on_down / on_up never block the audio.
    def tap(self, sr_fn):
        """Return a function for Recorder(tap=...). sr_fn() gives the stream's sample rate."""
        return lambda block: self._q.put((block, sr_fn()))

    def start(self) -> None:
        def run():
            while not self._stop.is_set():
                try:
                    block, sr = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                try:
                    self.feed(block, sr)
                except Exception:  # noqa: BLE001  (never kill the gate thread)
                    import logging
                    logging.getLogger("reaper_voice").exception("talkback gate")
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()



def find_talkback(spec, channel: int = 0, devices=None, names_fn=channel_names) -> tuple[str, int]:
    """(device name, 1-based channel) that carries the talkback mic. spec = the input_device setting ('' = look at every
    input device). channel > 0 forces the channel. Raises MicError naming what was searched."""
    if devices is None:
        import sounddevice as sd
        devices = sd.query_devices()
    if spec in ("", None):
        cands = [d for d in devices if d["max_input_channels"] > 2]
    else:
        _, name = resolve_device(spec, devices)
        cands = [d for d in devices if d["name"] == name]
    for d in cands:
        if channel:
            if channel > d["max_input_channels"]:
                raise MicError(f"{d['name']!r} has {d['max_input_channels']} input channels, talkback_channel = {channel}")
            return d["name"], channel
        c = find_channel(names_fn(d["name"], d["max_input_channels"]), "talkback")
        if c:
            return d["name"], c
    where = ", ".join(repr(d["name"]) for d in cands) or "no multi-channel input device"
    raise MicError(f"no TALKBACK input channel on {where}. Only Apollo X models and Twin MkII have one. "
                   "Set input_device and talkback_channel, or run: reaper-voice --list-inputs")
