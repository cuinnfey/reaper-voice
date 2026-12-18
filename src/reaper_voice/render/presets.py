"""Render helpers (batch 2, chore 12): flag maths, bounds, saved presets, collision-free names. No REAPER calls.

RENDER_* keys and bit meanings are from the ReaScript page (GetSetProjectInfo). Nothing here is checked against a real render."""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

# GetSetProjectInfo RENDER_NORMALIZE: &1 on, &14 type, &64 brickwall limit, &128 limit on true peak
NORM_TYPES = {"lufs_i": 0, "rms": 2, "peak": 4, "true_peak": 6, "lufs_m": 8, "lufs_s": 10}
BOUNDS = {"project": 1, "selection": 2, "regions": 3, "items": 4, "selected_regions": 5}
# RENDER_SETTINGS: &3 == 0 master mix, &1 stems+master, &2 stems only, &128 selected tracks via master
WHAT = {"mix": (0, "project"), "stems": (2, "project"), "selected_tracks": (128, "project"),
        "regions": (0, "regions"), "selection": (0, "selection")}
TRANSIENT = ("RENDER_TARGETS", "RENDER_STATS", "RENDER_STATS_SUMMARY")


def db_to_lin(db: float) -> float:
    return 10 ** (db / 20)


def normalize_flags(kind: str = "lufs_i", limit: bool = False, limit_true_peak: bool = True) -> int:
    """RENDER_NORMALIZE value: normalize to `kind`, optionally with a brickwall limiter (true peak or sample peak)."""
    v = 1 | NORM_TYPES[kind]
    if limit:
        v |= 64 | (128 if limit_true_peak else 0)
    return v


def loudness_overlay(target: float, kind: str = "lufs_i", ceiling_db: float | None = -1.0) -> dict:
    """Settings overlay: normalize to `target` (LUFS or dB) and, when `ceiling_db` is set, limit true peak there."""
    s = {"RENDER_NORMALIZE": normalize_flags(kind, limit=ceiling_db is not None), "RENDER_NORMALIZE_TARGET": db_to_lin(target)}
    if ceiling_db is not None:
        s["RENDER_BRICKWALL"] = db_to_lin(ceiling_db)
    return s


# Loudness and peak targets only. They go on top of the format the project already has: bit depth and MP3 settings live
# in an encoded RENDER_FORMAT string that only REAPER's own render window can build.
BUILTIN = {
    "loudness -14 lufs-i": loudness_overlay(-14),
    "loudness -16 lufs-i": loudness_overlay(-16),
    "peak -1 dbtp": loudness_overlay(-1, "true_peak", None),
}


def describe_normalize(settings: dict) -> str:
    n = int(settings.get("RENDER_NORMALIZE", 0) or 0)
    if not n & 1:
        return "no normalizing"
    kind = {v: k for k, v in NORM_TYPES.items()}.get(n & 14, "?")
    unit = "LUFS" if kind.startswith("lufs") else "dB"
    tgt = settings.get("RENDER_NORMALIZE_TARGET", 1.0) or 1.0
    import math
    txt = f"normalize to {20 * math.log10(tgt):.1f} {unit} ({kind.replace('_', ' ')})"
    if n & 64:
        ceil = settings.get("RENDER_BRICKWALL", 1.0) or 1.0
        txt += f", {'true peak' if n & 128 else 'peak'} limit {20 * math.log10(ceil):.1f} dB"
    return txt


def what_overlay(what: str) -> dict:
    mode, bounds = WHAT[what]
    return {"RENDER_SETTINGS": mode, "RENDER_BOUNDSFLAG": BOUNDS[bounds]}


def with_pattern_suffix(pattern: str, n: int) -> str:
    return f"{pattern}_{n}"


def old_name(path: str, stamp: str) -> str:
    """Where an existing file is moved to before an overwrite render: name.old-<stamp>.ext"""
    p = PurePosixPath(path)
    return str(p.with_name(f"{p.stem}.old-{stamp}{p.suffix}"))


class RenderPresets:
    """Saved render settings: a JSON file of {name: {"settings": {...}, "strings": {...}}}. Names compare case-insensitively."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def names(self) -> list[str]:
        return sorted(self._load()) + [n for n in BUILTIN if n not in self._load()]

    def find(self, name: str) -> tuple[str, dict] | None:
        """(canonical name, preset) for a spoken name. Exact, then 'contains' when only one matches."""
        want = re.sub(r"\s+", " ", name.lower().strip())
        saved = {k.lower(): (k, v) for k, v in self._load().items()}
        pool = {**{k: (k, v) for k, v in BUILTIN_PRESETS.items()}, **saved}
        if want in pool:
            return pool[want]
        hits = [v for k, v in pool.items() if want and (want in k or k in want)]
        return hits[0] if len(hits) == 1 else None

    def save(self, name: str, settings: dict, strings: dict) -> None:
        d = self._load()
        d[name] = {"settings": {k: v for k, v in settings.items() if k not in TRANSIENT},
                   "strings": {k: v for k, v in strings.items() if k not in TRANSIENT}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(d, indent=1, sort_keys=True))

    def delete(self, name: str) -> bool:
        d = self._load()
        key = next((k for k in d if k.lower() == name.lower().strip()), None)
        if key is None:
            return False
        del d[key]
        self.path.write_text(json.dumps(d, indent=1, sort_keys=True))
        return True


BUILTIN_PRESETS = {k: {"settings": v, "strings": {}} for k, v in BUILTIN.items()}
