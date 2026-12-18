"""General MIDI drum map: which note numbers are a kick, a snare, hats... Many drum plugins use their own map, so the map
can be replaced in config.toml (midi_drum_map = {kick = [36], snare = [38, 40], ...}) and every plan lists pitch counts."""
from __future__ import annotations

GM = {"kick": [35, 36], "snare": [37, 38, 39, 40], "hats": [42, 44, 46], "ride": [51, 53, 59], "toms": [41, 43, 45, 47, 48, 50],
      "cymbals": [49, 52, 55, 57]}
ALIASES = {"kicks": "kick", "bass drum": "kick", "bd": "kick", "snares": "snare", "clap": "snare", "claps": "snare", "rim": "snare",
           "hat": "hats", "hi hat": "hats", "hi hats": "hats", "hihat": "hats", "hihats": "hats", "hh": "hats", "tom": "toms",
           "cymbal": "cymbals", "crash": "cymbals", "crashes": "cymbals", "rides": "ride"}
NOTE_NAMES = ["c", "c#", "d", "d#", "e", "f", "f#", "g", "g#", "a", "a#", "b"]


def drum_map(custom: dict | None = None) -> dict[str, list[int]]:
    m = {k: list(v) for k, v in GM.items()}
    for k, v in (custom or {}).items():
        m[k] = [int(x) for x in (v if isinstance(v, list) else [v])]
    return m


def role_of(pitch: int, dmap: dict[str, list[int]]) -> str:
    """kick | snare | hats | other (ride counts as hats for feel; toms and cymbals as other)."""
    for role in ("kick", "snare", "hats"):
        if pitch in dmap.get(role, []):
            return role
    if pitch in dmap.get("ride", []):
        return "hats"
    return "other"


def parse_note(name: str) -> int | None:
    """"36" -> 36, "c1" -> 36 (REAPER's default: middle C = C4 = 60), "f#2" -> 42."""
    s = str(name).strip().lower().replace(" sharp", "#")
    if s.isdigit():
        return int(s) if 0 <= int(s) <= 127 else None
    for n in sorted(NOTE_NAMES, key=len, reverse=True):
        if s.startswith(n) and s[len(n):].lstrip("-").isdigit():
            octave = int(s[len(n):])
            v = (octave + 1) * 12 + NOTE_NAMES.index(n)
            return v if 0 <= v <= 127 else None
    return None


def pitches_for(words, dmap: dict[str, list[int]]) -> tuple[set[int] | None, list[str]]:
    """(pitch set or None for all, unknown words)."""
    if not words:
        return None, []
    words = [words] if isinstance(words, (str, int)) else list(words)
    out, bad = set(), []
    for w in words:
        if isinstance(w, int):
            out.add(w)
            continue
        k = ALIASES.get(str(w).lower().strip(), str(w).lower().strip())
        if k in dmap:
            out |= set(dmap[k])
        elif (n := parse_note(k)) is not None:
            out.add(n)
        else:
            bad.append(str(w))
    return out, bad
