"""Whisper initial_prompt from the project's track and FX names (biases spelling of odd names).

A real session overflows 600 characters (52 tracks named "Song1 20 kick in"), so names are shortened first: the shared prefix and
track numbers go, duplicates go, "oh l" + "oh r" become "oh L/R". Folder names and the tracks the user works on most come first."""
from __future__ import annotations

import re

from ..matching.tracks import Names

MAX_CHARS = 600  # Whisper keeps ~224 prompt tokens; names beyond this are dropped
PLUGIN_CHARS = 100          # room kept for plugin names
_SIDE = re.compile(r"^(.*?)[\s_\-]*\b(l|r|left|right)$", re.I)


def short_names(tracks: list[dict], usage: dict | None = None) -> list[str]:
    """Spoken, short, unique names: folders first on equal use, most-used first."""
    usage = usage or {}
    names = Names(tracks)
    rows: list[tuple[int, int, int, str]] = []          # (-uses, is_leaf, order, name)
    for i, t in enumerate(tracks):
        c = re.sub(r"\b\d+\b", " ", names._clean[id(t)][0])            # numbers are not spoken to pick a track
        c = " ".join(re.sub(r"[_\-]+", " ", c).split())
        if c:
            rows.append((-usage.get(t.get("guid"), 0), 0 if t.get("depth", 0) > 0 else 1, i, c))
    groups: dict[str, dict] = {}
    for u, leaf, i, c in rows:
        m = _SIDE.match(c)
        base = (m.group(1).strip() if m and m.group(1).strip() else c).lower()
        g = groups.setdefault(base, {"key": (u, leaf, i), "sides": set(), "names": []})
        g["key"] = min(g["key"], (u, leaf, i))
        if m and m.group(1).strip():
            g["sides"].add(m.group(2)[0].lower())
            g.setdefault("text", m.group(1).strip())
        g["names"].append(c)
    out = []
    for base, g in sorted(groups.items(), key=lambda kv: kv[1]["key"]):
        if len(g["sides"]) == 2:
            name = g["text"] + " L/R"
        else:
            name = next(iter(dict.fromkeys(g["names"])))
        out.append(name)
    return list(dict.fromkeys(out))


def build_prompt(state: dict | None, max_chars: int = MAX_CHARS, usage: dict | None = None) -> str:
    if not state:
        return ""
    tracks = short_names(state.get("tracks", []), usage)
    fx: list[str] = []
    for t in state.get("tracks", []):
        for f in t.get("fx", []):
            if f and f not in fx:
                fx.append(f)
    head, plug = "REAPER commands.", ""
    if fx:
        plug = " Plugins: "
        for f in fx:
            if len(plug) + len(f) + 3 > PLUGIN_CHARS:
                break
            plug += f + ", "
        plug = plug.rstrip(", ") + "." if plug != " Plugins: " else ""
    room = max_chars - len(head) - len(plug) - len(" Tracks: .")
    picked, used = [], 0
    for n in tracks:
        if used + len(n) + 2 > room:
            break                                         # most-used first: what does not fit is the least used
        picked.append(n)
        used += len(n) + 2
    body = f" Tracks: {', '.join(picked)}." if picked else ""
    return (head + body + plug)[:max_chars]
