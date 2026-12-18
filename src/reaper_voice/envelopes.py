"""Pure helpers for batch 2: dB moves on envelope values and pan-law gains. The bridge does the real conversion with
ScaleFromEnvelopeMode / ScaleToEnvelopeMode; these functions are the same maths in Python so it can be tested and mocked."""
from __future__ import annotations

import math

ENV_MAX_DB = 12.0


def shift_amp(amp: float, db: float, max_db: float = ENV_MAX_DB) -> tuple[float, bool]:
    """Amplitude after a dB move, capped at max_db. Returns (new amplitude, was it capped). Zero stays zero."""
    new = amp * 10 ** (db / 20)
    cap = 10 ** (max_db / 20)
    return (cap, True) if new > cap else (new, False)


def pan_gains(pan: float, law: float) -> tuple[float, float]:
    """(left, right) gain for a mono source at `pan` (-1 left .. 1 right) under REAPER's pan law value.

    REAPER's D_PANLAW: 0.5 = -6 dB, 0.707 = -3 dB, 1.0 = 0 dB at the centre (the nearer side stays at 1.0); 1.414 and 2.0
    keep the centre at 1.0 and raise the nearer side by 3 / 6 dB (the "gain compensation" laws).
    shortcut: sine taper only. I_PANLAW_FLAGS (linear and hybrid tapers) are ignored; upgrade if the numbers sound off.
    """
    pan = max(-1.0, min(1.0, pan))
    centre = law if law <= 1.0 else 1.0
    near_hard = 1.0 if law <= 1.0 else law
    x = abs(pan) * math.pi / 2
    far = centre * math.cos(x)
    near = centre + (near_hard - centre) * math.sin(x)
    return (near, far) if pan <= 0 else (far, near)


def mono_comp_db(pan: float, law: float, lo: float = -6.0, hi: float = 6.0) -> float:
    """Gain that keeps the level of a (dual) mono source the same as when it played on both sides at full level.
    Energy match: 10*log10(2 / (gL^2 + gR^2)), clamped. 0.707 law at the centre gives +3.0 dB."""
    gl, gr = pan_gains(pan, law)
    p = gl * gl + gr * gr
    if p <= 0:
        return hi
    return max(lo, min(hi, 10 * math.log10(2 / p)))
