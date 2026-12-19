"""Where the high pass / low pass of an EQ plugin lives, by its own parameter names.

data/fx_params.toml (user copy ~/.reaper_voice/fx_params.toml) lists real names for known plugins. A plugin that is not
listed, or whose names are not on the track, is searched by name (HP, LP, high pass, low cut...). No hit = no usable filter."""
from __future__ import annotations

import re

from ..config import load_layered_cached
from .fx import parse_entry

KINDS = ("hp", "lp")
LABEL = {"hp": "High pass", "lp": "Low pass"}


def _cfg() -> dict:
    return load_layered_cached("fx_params.toml")


def table(fx_name: str) -> dict | None:
    base = parse_entry(fx_name).base.lower()
    for k, v in _cfg().get("filters", {}).items():
        if k.lower() == base:
            return v
    return None


def eq_names() -> str:
    """Regex (on a lower-case plugin base name) for plugins that are EQs although they have no table."""
    return _cfg()["eq"]["name_regex"]


def _search(names: list[str], kind: str) -> dict:
    s = _cfg()["search"]
    word = re.compile(s[f"{kind}_words"])
    out: dict = {}
    for role, rx in (("freq", s["freq_words"]), ("on", s["on_words"]), ("slope", s["slope_words"])):
        pat = re.compile(rx)
        hit = next((n for n in names if word.search(n.lower()) and pat.search(n.lower()) and (role == "freq" or not re.search(s["freq_words"], n.lower()))), None)
        if hit:
            out[role] = hit
    return out


def filter_map(fx_name: str, names: list[str]) -> dict[str, dict]:
    """{"hp": {"freq", "on"?, "slope"?}, "lp": {...}} with names that exist in `names`. A kind without a frequency is left out."""
    have, out = set(names), {}
    t = table(fx_name) or {}
    for kind in KINDS:
        listed = {k: v for k, v in t.get(kind, {}).items() if v in have}
        m = listed if "freq" in listed else _search(names, kind)
        if "freq" in m:
            out[kind] = m
    return out


def words_kind(query: str) -> tuple[str, str] | None:
    """"low pass" -> ("lp", "freq"); "high pass on" -> ("hp", "on"); "hpf slope" -> ("hp", "slope"). None for other words."""
    w, q = _cfg()["words"], " ".join(query.lower().replace("-", " ").split())
    for role, sfx in (("on", w["on_suffix"]), ("slope", w["slope_suffix"]), ("freq", [""])):
        for kind in KINDS:
            for word in sorted(w[kind], key=len, reverse=True):
                for s in sfx:
                    if q == (f"{word} {s}".strip()):
                        return kind, role
    return None


def filter_param(fx_name: str, names: list[str], query: str) -> str | None:
    """Parameter name for a spoken "the low pass" / "high pass on" on this plugin, or None."""
    wk = words_kind(query)
    if not wk:
        return None
    return filter_map(fx_name, names).get(wk[0], {}).get(wk[1])


def words_regex() -> str:
    """Regex alternation of every spoken filter word (data/fx_params.toml [words]), longest first. Hyphens are spaces."""
    w = _cfg()["words"]
    return "|".join(re.escape(x) for x in sorted({x for k in KINDS for x in w[k]}, key=len, reverse=True))


def spoken_kind(word: str) -> str | None:
    """"high pass filter" -> "hp", "low cut" -> "hp", "high cut" -> "lp". None for other words."""
    wk = words_kind(word.strip())
    return wk[0] if wk and wk[1] == "freq" else None
