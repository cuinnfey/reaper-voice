"""Spoken plugin-setting words -> real parameter names ("low mid gain" -> "LMF Gain", "threshold" -> "Thresh").

Tables live in data/fx_params.toml ([generic.words], [plugins.<name>], [steps]); the user's own copy
(~/.reaper_voice/fx_params.toml) merges over it. Order, first hit wins: the plugin table (own words, then band words),
then the generic words (a regex over the plugin's real names), then fuzzy name match. Real names are always read from
the plugin first, so a table entry that names a parameter the plugin does not have falls through: nothing is guessed."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..config import load_layered_cached
from .fx import parse_entry, spoken_numbers

SIZES = ("bit", "normal", "lot")
MULTIPLY = ("hz", "ms", "time_s", "q")          # steps are factors; the other kinds add a fixed amount
UNIT_WORDS = {"db": "db", "hz": "hz", "khz": "khz", "k": "khz", "ms": "ms", "s": "s", "sec": "s", "secs": "s", "seconds": "s",
              "second": "s", "milliseconds": "ms", "percent": "percent", "%": "percent", "x": "x"}
_SPOKEN_FILTER = ("high pass", "low pass")      # the filter intents own these words


def cfg() -> dict:
    return load_layered_cached("fx_params.toml")


@dataclass
class Hit:
    names: list[str]                 # real parameter names (H-EQ output = both channels)
    kind: str | None = None          # db hz ms time_s ratio percent q switch enum norm; None = read it from the display
    default: float | None = None
    verified: bool = False           # the table was read from the live plugin
    label: str = ""                  # what the reply calls it
    how: str = ""                    # plugin | band | generic | fuzzy
    extra: dict = field(default_factory=dict)


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("-", " ").replace("_", " ").split())


def plugin_table(fx_name: str) -> tuple[str, dict] | None:
    e = parse_entry(fx_name)
    for key, t in cfg().get("plugins", {}).items():
        rx = t.get("match")
        if rx and (re.search(rx, e.base.lower()) or re.search(rx, fx_name.lower())):
            return key, t
    return None


def _bands(t: dict) -> list[tuple[str, str]]:
    return sorted(((_norm(k), v) for k, v in t.get("bands", {}).items()), key=lambda kv: -len(kv[0]))


def vocabulary() -> list[str]:
    """Every phrase the fast path may treat as a plugin setting, longest first. Filter words stay with the filter intents."""
    c = cfg()
    words = set(c["generic"]["words"]) | set(c["generic"].get("aliases", {}))
    for t in c.get("plugins", {}).values():
        words |= set(t.get("params", {})) | set(t.get("words", {}))
        for b, _ in _bands(t):
            if b in _SPOKEN_FILTER:
                continue
            words |= {f"{b} {p}" for p in t.get("band_params", {})}
    return sorted({_norm(w) for w in words}, key=lambda w: (-len(w), w))


def band_words() -> list[str]:
    """Band names that mean the band's On/Off switch in "turn the low mid off" (not a setting on their own)."""
    out = set()
    for t in cfg().get("plugins", {}).values():
        for b, _ in _bands(t):
            if b not in _SPOKEN_FILTER:
                out |= {b, f"{b} band"}
    return sorted(out, key=lambda w: (-len(w), w))


def fx_words() -> list[str]:
    """Words for "the compressor", "the eq", "the h eq": the plugin kinds and every plugin table's name."""
    c = cfg()
    base = set(c.get("fx_words", {}).get("kinds", []))
    for k in c.get("plugins", {}):
        base.add(_norm(k))
    return sorted(base, key=lambda w: (-len(w), w))


def _entry_hit(t: dict, key: str, e: dict, names: list[str], how: str, label: str) -> Hit | None:
    have = {n.lower(): n for n in names}
    if "names" in e:
        found = [have[n.lower()] for n in e["names"] if n.lower() in have]
        if not found:
            return None
    else:
        rx = re.compile(e["re"], re.I)
        n = next((x for x in names if rx.search(x)), None)
        if n is None:
            return None
        found = [n]
    return Hit(found, e.get("kind"), e.get("default"), bool(t.get("verified")), label, how)


def resolve(fx_name: str, phrase: str, names: list[str]) -> Hit | None:
    """The parameter(s) a spoken phrase means on this plugin, from its real `names`. None = no setting I can use."""
    q = _norm(phrase)
    c = cfg()
    pt = plugin_table(fx_name)
    if pt:
        key, t = pt
        words = {_norm(k): v for k, v in t.get("words", {}).items()}
        q2 = words.get(q, q)
        params = {_norm(k): v for k, v in t.get("params", {}).items()}
        if q2 in params and (h := _entry_hit(t, key, params[q2], names, "plugin", q2)):
            return h
        bp = t.get("band_params", {})
        bare = q2.removesuffix(" band")
        if any(bare == b for b, _ in _bands(t)) and "on" in bp:      # "turn the low mid off" = the band's On/Off
            q2 = bare + " on"
        for b, short in _bands(t):                      # "low mid gain" = band LMF + word gain
            if q2.startswith(b + " "):
                w = q2[len(b) + 1:]
                if w in bp:
                    want = bp[w].replace("{b}", short)
                    have = next((n for n in names if n.lower() == want.lower()), None)
                    if have:
                        return Hit([have], {"gain": "db", "freq": "hz", "frequency": "hz", "q": "q", "on": "switch",
                                            "solo": "switch", "shape": "enum", "type": "enum"}.get(w), 0.0 if w == "gain" else None,
                                   bool(t.get("verified")), f"{b} {w}", "band")
    exact = next((n for n in names if _norm(n) == q), None)           # the plugin's own name, said as written ("hf q", "lf shape")
    if exact:
        return Hit([exact], None, None, bool(pt and pt[1].get("verified")), q, "exact")
    g = c["generic"]
    key = g.get("aliases", {}).get(q, q)
    gw = {_norm(k): v for k, v in g["words"].items()}
    if pt and pt[1].get("bands") and key in ("gain", "frequency", "q"):
        return Hit([], None, None, True, key, "which_band", {"bands": [b for b, _ in _bands(pt[1]) if b not in _SPOKEN_FILTER]})
    if key in gw:
        rx = re.compile(gw[key]["re"], re.I)
        # the exact-name match first ("Gain" before "Gain-reduction meter"), then the first regex hit
        n = next((x for x in names if _norm(x) == key), None) or next((x for x in names if rx.search(x)), None)
        if n:
            return Hit([n], gw[key].get("kind"), None, False, key, "generic", {"invert": bool(gw[key].get("invert"))})
    if q and names and not (pt and pt[1].get("bands")):       # a banded EQ: "mf on" must never land on LMF by similarity
        from rapidfuzz import fuzz, process
        hit = process.extractOne(q, names, scorer=fuzz.WRatio, processor=_norm, score_cutoff=75)
        if hit:
            return Hit([hit[0]], None, None, False, q, "fuzzy")
    return None


_BY_NAME = (("hz", r"freq|hz"), ("q", r"(?:^|\s)q$|bandwidth"), ("ratio", r"ratio"), ("db", r"gain|thresh|level|ceil|range|knee"),
            ("ms", r"attack|release|hold|delay"), ("percent", r"wet|mix|dry|depth|feedback|size|damp"))


def kind_for(name: str) -> str | None:
    """A plugin that is in no table: what a parameter is, from its own name."""
    n = name.lower()
    return next((k for k, rx in _BY_NAME if re.search(rx, n)), None)


def step(kind: str | None, size: str | None) -> float:
    s = cfg()["steps"].get(kind or "norm") or cfg()["steps"]["norm"]
    return float(s[size if size in SIZES else "normal"])


# ---------- numbers and units, as the fast path hears them ----------
_NUM = re.compile(r"^(-?\d+(?:\.\d+)?)$")


def parse_number(text: str) -> float | None:
    """"-18", "minus 18", "eighteen", "0.5", "4 to 1", "4:1", "4 1" (ratio words) -> number. None when it is not one."""
    t = spoken_numbers(" ".join(str(text).lower().split()))
    t = re.sub(r"^(?:minus|negative)\s+", "-", t)
    t = re.sub(r"\s*(?::|to)\s*1$", "", t)                      # a ratio: the number before the colon
    m = _NUM.match(t)
    return float(m.group(1)) if m else None


def display_unit(display: str) -> str | None:
    """"30 Hz" -> hz, "1.5 kHz" -> hz (the bridge already multiplied the k), "0.00 dB" -> db, "12 ms" -> ms, "1.2 s" -> s, "50 %" -> percent."""
    m = re.search(r"-?\d*\.?\d+\s*(khz|hz|k|db|ms|s|%)\b|-?\d*\.?\d+\s*(%)", display or "", re.I)
    u = (m.group(1) or m.group(2)).lower() if m else None
    return {"khz": "hz", "k": "hz", "%": "percent"}.get(u, u)


def to_display_unit(amount: float, said: str | None, shown: str | None) -> float:
    """A spoken amount in the unit the plugin shows: 1.5 khz -> 1500 (Hz), 0.3 s -> 300 (ms), 300 ms -> 0.3 (s)."""
    said = UNIT_WORDS.get((said or "").lower(), said)
    if said == "khz":
        amount, said = amount * 1000, "hz"
    if said == "s" and shown == "ms":
        return amount * 1000
    if said == "ms" and shown == "s":
        return amount / 1000
    return amount
