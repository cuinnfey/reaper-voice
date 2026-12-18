"""What a spoken target is made of: tracks, an effect on them, and how many (single, group, all).

    "the heq on the kick tracks"   -> effect "heq",  tracks "kick tracks"
    "the kick's heq"               -> effect "heq",  tracks "kick"
    "kick tracks"                  -> no effect,     tracks "kick tracks"

Only the split lives here. Which tracks the words mean is matching/tracks.py resolve(); which effect is
matching/fx.py resolve_fx_entry(). Prepositions come from data/targeting.toml [fx_split]."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .words import cfg

_LEAD = re.compile(r"^(?:the|my|a|an)\s+", re.I)


@dataclass
class Target:
    tracks: str | list[str] | None
    fx: str | None = None
    notes: list[str] = field(default_factory=list)


def _patterns() -> tuple[re.Pattern, re.Pattern | None]:
    c = cfg()["fx_split"]
    preps = "|".join(sorted(map(re.escape, c["prepositions"]), key=len, reverse=True))
    on = re.compile(rf"^(?P<fx>.+?)\s+(?:{preps})\s+(?P<trk>.+)$", re.I)
    poss = re.compile(r"^(?P<trk>.+?)(?:'s|s')\s+(?P<fx>.+)$", re.I) if c.get("possessive") else None
    return on, poss


def split_candidates(phrase: str) -> list[tuple[str, str]]:
    """Every way to read the phrase as (effect words, track words). The caller keeps the first one whose effect
    words are a plugin and whose track words are tracks."""
    t = _LEAD.sub("", phrase.strip())
    on, poss = _patterns()
    out = []
    if m := on.match(t):
        out.append((_LEAD.sub("", m["fx"]), m["trk"]))
    if poss and (m := poss.match(t)):
        out.append((_LEAD.sub("", m["fx"]), m["trk"]))
    return out
