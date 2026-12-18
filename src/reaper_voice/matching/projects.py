"""Cross-project track matcher (PLAN 4.9)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .tracks import role_of, tokens

ACCEPT, MAYBE = 0.80, 0.55
FAMILIES = {"kick", "snare", "tom", "overhead", "room", "bass", "guitar", "vocal", "keys", "hat", "perc"}


def norm_name(name: str) -> list[str]:
    return tokens(re.sub(r"\d+|trk", " ", name.lower()))


def family(toks: list[str]) -> str | None:
    return next((t for t in toks if t in FAMILIES), None)


def score(src: dict, dst: dict, src_pos: int, dst_pos: int) -> float:
    a, b = norm_name(src["name"]), norm_name(dst["name"])
    if not a or not b:
        return 0.0
    if a == b:
        s = 1.0
    else:
        s = 0.5 + 0.3 * fuzz.token_set_ratio(" ".join(a), " ".join(b)) / 100
        fa, fb = family(a), family(b)
        if fa and fa == fb:
            s = max(s, 0.85)
    if role_of(src["name"]) and role_of(src["name"]) == role_of(dst["name"]) and src_pos == dst_pos:
        s = min(1.0, s + 0.1)
    return s


@dataclass
class Match:
    src: dict
    dst: dict
    score: float


def match_tracks(src_tracks: list[dict], dst_tracks: list[dict], replace_existing: bool = False):
    """Return (accepted, maybe, skipped_has_fx, unmatched). One source per target, one target per source."""
    src = [t for t in src_tracks if t.get("fx")]
    cand = []
    for i, s in enumerate(src):
        for j, d in enumerate(dst_tracks):
            sc = score(s, d, s.get("index", 0), d.get("index", 0))
            if sc >= MAYBE:
                cand.append((-sc, abs(s.get("index", 0) - d.get("index", 0)), i, j))
    cand.sort()
    used_s, used_d, accepted, maybe, skipped = set(), set(), [], [], []
    for neg, _, i, j in cand:
        if i in used_s or j in used_d:
            continue
        used_s.add(i)
        used_d.add(j)
        m = Match(src[i], dst_tracks[j], -neg)
        if -neg < ACCEPT:
            maybe.append(m)
        elif dst_tracks[j].get("fx") and not replace_existing:
            skipped.append(m)
        else:
            accepted.append(m)
    unmatched = [s for i, s in enumerate(src) if i not in used_s]
    return accepted, maybe, skipped, unmatched
