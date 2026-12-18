"""Read the audio an item really plays, in project time. Python reads the source file (soundfile); REAPER is not asked.

Position map for an item without stretch markers or rate change: source_time = startoffs + (project_time - pos) * playrate.
What the item plays now = source * item volume * |take volume| (fades ignored). Items that cannot be read honestly are
rejected with a reason and listed in the plan, never guessed at."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

MIDI_TYPES = ("MIDI", "MIDIPOOL")


def reject_reason(it: dict) -> str | None:
    """Why this item cannot be analysed, or None."""
    if it.get("empty"):
        return "empty item"
    if not it.get("file"):
        return "no source file"
    t = str(it.get("source_type", "")).upper()
    if t in MIDI_TYPES or it.get("file", "").lower().endswith((".mid", ".midi")):
        return "MIDI"
    if it.get("stretch_markers", 0) > 0:
        return "has stretch markers"
    if it.get("reversed") or it.get("section"):
        return "reversed or a section of a file"
    if it.get("take_fx", 0) > 0:
        return "has take effects"
    if abs(it.get("playrate", 1.0) - 1.0) > 1e-6:
        return "plays at another rate"
    return None


def gain_of(it: dict) -> float:
    """Linear gain the item applies on top of the file (item volume times the size of the take volume)."""
    return abs(it.get("vol", 1.0)) * abs(it.get("take_vol", 1.0))


def db(x: float) -> float:
    return 20 * math.log10(x) if x > 1e-12 else -240.0


@dataclass
class Item:
    """One analysable item: its dict from the bridge plus a lazy reader."""
    info: dict
    sf_open: object = None                 # injectable for tests: callable(path) -> soundfile-like object

    @property
    def pos(self) -> float:
        return self.info["pos"]

    @property
    def end(self) -> float:
        return self.info["pos"] + self.info["len"]

    def read(self, t0: float | None = None, t1: float | None = None, mono: bool = True) -> tuple[np.ndarray, int]:
        """Mono float32 samples (or (frames, channels) with mono=False) for project time [t0, t1] clipped to the item, and the file's sample rate.
        Raises OSError when the file cannot be read."""
        import soundfile as sf
        i = self.info
        t0 = i["pos"] if t0 is None else max(t0, i["pos"])
        t1 = self.end if t1 is None else min(t1, self.end)
        with (self.sf_open or sf.SoundFile)(i["file"]) as f:
            sr = f.samplerate
            a = int(round((i.get("startoffs", 0.0) + (t0 - i["pos"])) * sr))
            n = max(0, int(round((t1 - t0) * sr)))
            f.seek(min(max(a, 0), f.frames))
            x = f.read(n, dtype="float32", always_2d=True)
        if not mono:
            return x, sr
        return (x.mean(axis=1) if x.size else np.zeros(0, np.float32)), sr


def usable(items: list[dict]) -> tuple[list[dict], list[str]]:
    """(items that can be analysed and are not muted, reasons for the rest as 'name: reason' strings)."""
    ok, skipped = [], []
    for it in items:
        if it.get("mute"):
            continue
        why = reject_reason(it)
        (skipped.append(f"{it.get('name') or it['guid']}: {why}") if why else ok.append(it))
    return ok, skipped


def timeline(items: list[dict], t0: float, t1: float, sr: int = 16000, sf_open=None) -> np.ndarray:
    """Mono audio of a whole track from project time t0 to t1, resampled to `sr`, zeros where no item plays.
    Later items win where items overlap. Applies each item's gain. Raises OSError for an unreadable file."""
    from scipy.signal import resample_poly
    out = np.zeros(max(0, int(round((t1 - t0) * sr))), np.float32)
    for it in sorted(items, key=lambda x: x["pos"]):
        if it["pos"] >= t1 or it["pos"] + it["len"] <= t0:
            continue
        a, b = max(t0, it["pos"]), min(t1, it["pos"] + it["len"])
        x, fsr = Item(it, sf_open).read(a, b)
        if fsr != sr and x.size:
            g = math.gcd(int(fsr), int(sr))
            x = resample_poly(x, sr // g, int(fsr) // g).astype(np.float32)
        x = x * gain_of(it)
        i0 = int(round((a - t0) * sr))
        n = min(len(x), len(out) - i0)
        if n > 0:
            out[i0:i0 + n] = x[:n]
    return out
