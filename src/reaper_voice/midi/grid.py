"""Grid parsing and quantize maths, all in quarter notes (QN). Pure functions, no REAPER."""
from __future__ import annotations

import math
import re

TUPLETS = {"": (1, 1), "t": (2, 3), "q": (4, 5), "s": (4, 7)}     # m/n: triplet 3 in 2, quintuplet 5 in 4, septuplet 7 in 4
WORDS = {"triplet": "t", "triplets": "t", "quintuplet": "q", "quintuplets": "q", "septuplet": "s", "septuplets": "s"}
NAMES = {"quarter": "1/4", "quarters": "1/4", "eighth": "1/8", "eighths": "1/8", "8th": "1/8", "8ths": "1/8",
         "sixteenth": "1/16", "sixteenths": "1/16", "16th": "1/16", "16ths": "1/16", "thirty second": "1/32", "32nd": "1/32",
         "32nds": "1/32", "half": "1/2", "bar": "1/1"}


def parse_grid(text: str) -> float:
    """Grid size in QN. "1/16" = 0.25, "1/16t" = 1/6, "1/16q" = 0.2, "1/16s" = 1/7, "eighth triplets" = 1/3.
    Raises ValueError for anything else."""
    t = " ".join(str(text).lower().replace("-", " ").split())
    suffix = ""
    for w, s in WORDS.items():
        if re.search(rf"\b{w}\b", t):
            suffix, t = s, re.sub(rf"\b{w}\b", "", t).strip()
    for w, g in sorted(NAMES.items(), key=lambda x: -len(x[0])):
        if re.fullmatch(rf"(?:the )?{w}(?: notes?)?", t):
            t = g
            break
    m = re.fullmatch(r"(?:1\s*/\s*)?(\d+)\s*([tqs]?)", t)
    if not m:
        raise ValueError(f"I do not know the grid {text!r}. Say 1/8, 1/16, 1/16 triplet, 1/16 quintuplet or 1/16 septuplet.")
    den, suffix = int(m.group(1)), m.group(2) or suffix
    if den not in (1, 2, 4, 8, 16, 32, 64):
        raise ValueError(f"I do not know the grid 1/{den}.")
    mm, nn = TUPLETS[suffix]
    return 4.0 / den * mm / nn


def grid_label(text: str) -> str:
    g = parse_grid(text)
    for den in (1, 2, 4, 8, 16, 32, 64):
        for suf, (m, n) in TUPLETS.items():
            if abs(4.0 / den * m / n - g) < 1e-9:
                return f"1/{den}" + {"": "", "t": " triplet", "q": " quintuplet", "s": " septuplet"}[suf]
    return str(text)


def target_qn(qn: float, bar_qn: float, grid: float, swing_percent: float = 50.0) -> float:
    """Nearest grid line for a note at `qn` in a bar that starts at `bar_qn`. Swing moves every second line later:
    at 66% the second of a pair sits at 2/3 of the pair (triplet swing); 50% is straight."""
    rel = qn - bar_qn
    k = math.floor(rel / grid)
    shift = (max(0.0, min(100.0, swing_percent)) / 100 - 0.5) * 2 * grid
    cands = []
    for j in (k - 1, k, k + 1, k + 2):
        line = j * grid + (shift if j % 2 else 0.0)
        cands.append(line)
    best = min(cands, key=lambda x: abs(x - rel))
    return bar_qn + best


def quantize(qn: float, bar_qn: float, grid: float, strength_percent: float = 100.0, swing_percent: float = 50.0) -> float:
    """New position: `strength` of the way from the note to its grid line."""
    s = max(0.0, min(100.0, strength_percent)) / 100
    return qn + s * (target_qn(qn, bar_qn, grid, swing_percent) - qn)


def ms_to_qn(ms: float, sec_per_qn: float) -> float:
    return ms / 1000.0 / sec_per_qn


def ms_to_ppq(ms: float, bpm: float, ppq_per_qn: float) -> float:
    """At 120 bpm with 960 ppq: 1.92 ppq per ms."""
    return ms / 1000.0 * (bpm / 60.0) * ppq_per_qn
