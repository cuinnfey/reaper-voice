"""Velocity maths and the feel table. Pure functions; a seed makes humanize repeatable (the plan stores it)."""
from __future__ import annotations

import numpy as np

CURVES = {"harder": ("gamma", 0.7), "softer": ("gamma", 1.4), "compress": ("scale", 0.6), "expand": ("scale", 1.4)}

# Starting points, not measurements of any record. ms: + late, - early. jitter: standard deviation in ms.
FEEL = {
    "dilla": {"kick": -8, "snare": 16, "hats": -2, "other": 0, "jitter": 5, "swing": 58, "grid": "1/16", "strength": 70},
    "neo_soul": {"kick": -5, "snare": 12, "hats": 3, "other": 6, "jitter": 4, "swing": 54, "grid": "1/16", "strength": 70},
    "drunk": {"kick": -10, "snare": 20, "hats": 0, "other": 0, "jitter": 9, "swing": 50, "grid": "1/16q", "strength": 40,
              "random": {"hats": 12, "other": 8}},
    "tight": {"kick": 0, "snare": 0, "hats": 0, "other": 0, "jitter": 0, "swing": 50, "grid": "1/16", "strength": 100},
}


def clamp_vel(v) -> np.ndarray:
    return np.clip(np.rint(v), 1, 127).astype(int)


def humanize(vel: np.ndarray, amount: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    d = np.clip(rng.normal(0, max(amount, 0) / 2, len(vel)), -amount, amount)
    return clamp_vel(np.asarray(vel, float) + d)


def randomize(n: int, low: int, high: int, seed: int) -> np.ndarray:
    lo, hi = sorted((max(1, int(low)), min(127, int(high))))
    return np.random.default_rng(seed).integers(lo, hi + 1, n)


def curve(vel: np.ndarray, kind: str) -> np.ndarray:
    how, g = CURVES[kind]
    v = np.asarray(vel, float)
    return clamp_vel(127 * (v / 127) ** g if how == "gamma" else 64 + (v - 64) * g)


def feel_offsets_ms(roles: list[str], feel: str, seed: int) -> np.ndarray:
    """Per-note offset in ms: the role's push or drag, plus a random part (jitter, and for 'drunk' a uniform spread)."""
    f = FEEL[feel]
    rng = np.random.default_rng(seed)
    base = np.array([f.get(r, 0.0) for r in roles], float)
    jit = rng.normal(0, f["jitter"], len(roles)) if f["jitter"] else np.zeros(len(roles))
    spread = np.array([rng.uniform(-f.get("random", {}).get(r, 0), f.get("random", {}).get(r, 0)) for r in roles]) if f.get("random") else 0.0
    return base + jit + spread
