"""Preset browsing helpers (batch 2, chore 9): name cache, fuzzy find, favourites. The bridge lists names by stepping."""
from __future__ import annotations

import json
import re
from pathlib import Path

from rapidfuzz import fuzz


def _key(fx_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", fx_name.lower()).strip("_") or "fx"


class PresetCache:
    """names per plugin in <state>/presets/<fx>.json, valid while the preset count is unchanged; favourites in
    <state>/favorites.json."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)

    def _file(self, fx: str) -> Path:
        return self.dir / "presets" / f"{_key(fx)}.json"

    def names(self, fx: str, count: int) -> list[str] | None:
        try:
            d = json.loads(self._file(fx).read_text())
        except (OSError, ValueError):
            return None
        return d["names"] if d.get("count") == count and len(d.get("names", [])) == count else None

    def store(self, fx: str, names: list[str]) -> None:
        f = self._file(fx)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"count": len(names), "names": names}))

    def favorites(self, fx: str) -> list[str]:
        try:
            return list(json.loads((self.dir / "favorites.json").read_text()).get(_key(fx), []))
        except (OSError, ValueError):
            return []

    def add_favorite(self, fx: str, name: str) -> bool:
        """True when it was new."""
        p = self.dir / "favorites.json"
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            d = {}
        cur = d.setdefault(_key(fx), [])
        if name in cur:
            return False
        cur.append(name)
        self.dir.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, indent=1))
        return True


def find_presets(names: list[str], query: str, limit: int = 5, cutoff: int = 60) -> list[int]:
    """Indexes of the best matches, best first. Words in the query that are in a name count most."""
    q = query.lower().strip()
    if not q:
        return []
    words = q.split()
    scored = []
    for i, n in enumerate(names):
        nl = n.lower()
        hit = sum(w in nl for w in words)
        s = fuzz.token_set_ratio(q, nl)
        if hit == len(words) or s >= cutoff:
            scored.append((hit, s, -i, i))
    scored.sort(reverse=True)
    return [i for *_, i in scored[:limit]]
