"""Deterministic track and group resolver (PLAN section 5). No LLM."""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from ..config import load_layered
from ..focus import PRONOUNS

MODIFIERS = {"top", "bottom", "in", "out", "l", "r", "1", "2", "3", "4"}
ROLE_ORDER = ["drums", "bass", "guitars", "keys", "vocals", "fx", "busses"]
DRUM_ORDER = ["kick", "snare", "tom", "hat", "hihat", "overhead", "room", "perc"]


@functools.cache
def aliases() -> dict:
    return load_layered("aliases.toml")


_NUM = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())}


def _singular(w: str) -> str:
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss") and w not in ("keys",):
        return w[:-1]
    return w


def tokens(text: str) -> list[str]:
    """lowercase, split camelCase, drop punctuation and stop words, expand aliases, singularize."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    al = aliases()
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        w = _NUM.get(w, w)
        w = al["tokens"].get(w, w)
        if w in al["stop"]["words"]:
            continue
        w = al["tokens"].get(_singular(w), _singular(w))
        out.append(w)
    if "bv" in out and "vocal" in out:       # "backing vocals" = BV tracks, not every vocal
        out.remove("vocal")
    return out


def role_of(name: str) -> str | None:
    toks = tokens(name)
    roles = aliases()["roles"]
    if "bus" in toks:
        return "busses"
    for t in toks:
        if t in roles:
            return roles[t]
    return None


def is_folder(t: dict) -> bool:
    return t.get("depth", 0) > 0


def folder_children(tracks: list[dict], i: int) -> list[dict]:
    d, out = tracks[i]["depth"], []
    for t in tracks[i + 1:]:
        out.append(t)
        d += t["depth"]
        if d <= 0:
            break
    return out



# ---------- names in a real session: "Song1 20 kick in" is "kick in" when spoken ----------
class Names:
    """What most track names share: a first word ("Song1") and a track number after it ("20"). Neither is matched on, and
    neither is spoken, unless two tracks would then sound the same (then the number stays)."""

    def __init__(self, tracks: list[dict]):
        self.tracks = tracks
        firsts = [(re.findall(r"[A-Za-z0-9]+", t["name"]) or [""])[0].lower() for t in tracks]
        top = max(set(firsts), key=firsts.count) if firsts else ""
        self.prefix = top if top and len(tracks) >= 4 and firsts.count(top) >= 0.6 * len(tracks) and not top.isdigit() else ""
        self._clean = {id(t): self._split(t["name"]) for t in tracks}
        withnum = sum(1 for c, n in self._clean.values() if n is not None)
        self.numbered = bool(self.prefix) and withnum >= 0.5 * len(tracks)
        if not self.numbered:
            self._clean = {id(t): (c if self.prefix else t["name"], None) for t, c in
                           ((t, self._split(t["name"])[0]) for t in tracks)}
        self._tok = {id(t): tokens(self._clean[id(t)][0]) for t in tracks}
        counts: dict[str, int] = {}
        for t in tracks:
            k = self._clean[id(t)][0].lower()
            counts[k] = counts.get(k, 0) + 1
        self._dup = counts

    def _split(self, name: str) -> tuple[str, str | None]:
        n = name
        if self.prefix and re.match(rf"\s*{re.escape(self.prefix)}(?![A-Za-z0-9])", n, re.I):
            n = re.sub(rf"^\s*{re.escape(self.prefix)}[\s\-_]*", "", n, flags=re.I)
        elif self.prefix:
            return name, None
        m = re.match(r"(\d+)(?=[\s\-_]|$)[\s\-_]*", n)
        if m:
            return n[m.end():] or n, m.group(1)
        return n, None

    def tok(self, t: dict) -> list[str]:
        return self._tok[id(t)]

    def number(self, t: dict) -> str | None:
        return self._clean[id(t)][1]

    def spoken(self, t: dict) -> str:
        """The name to say aloud: no prefix, no number, except to tell two same-sounding tracks apart."""
        c, n = self._clean[id(t)]
        return f"{n} {c}" if n and self._dup.get(c.lower(), 0) > 1 else c

    def query(self, q: list[str]) -> list[str]:
        return [w for w in q if w != self.prefix] or q


def spoken_names(tracks: list[dict], all_tracks: list[dict]) -> list[str]:
    n = Names(all_tracks)
    by = {t["guid"]: t for t in all_tracks}
    return [n.spoken(by.get(t["guid"], t)) if t["guid"] in by else t["name"] for t in tracks]


def parent_map(tracks: list[dict]) -> dict[int, int | None]:
    """index in `tracks` -> index of its folder (None at top level)."""
    parent, stack = {}, []
    for i, t in enumerate(tracks):
        parent[i] = stack[-1] if stack else None
        d = t.get("depth", 0)
        if d > 0:
            stack.append(i)
        elif d < 0:
            for _ in range(-d):
                if stack:
                    stack.pop()
    return parent


def machine_words() -> set[str]:
    return {w for x in aliases().get("machine", {}).get("words", []) for w in tokens(x)}      # same form as tokens(): "tr8s" -> "tr8"


@dataclass
class Resolution:
    status: str                      # ok | ambiguous | none
    tracks: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    score: float = 0.0
    group: bool = False
    folder: str | None = None        # ambiguous, but every candidate is a child of this folder that the words name

    @property
    def ok(self):
        return self.status == "ok"


def _score(q: list[str], t: list[str]) -> float:
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    qs, ts = set(q), set(t)
    s = 0.9 if qs <= ts else fuzz.token_set_ratio(" ".join(q), " ".join(t)) / 100 * 0.9
    qm = qs & MODIFIERS
    if qm and not qm <= ts:
        s /= 2
    return s


_QUANT = {"all", "every", "each", "both"}            # "all the drums", "every vocal": the whole group, even when the noun is singular
_QUANT_LEAD = re.compile(r"^\s*(?:(?:all|both) of|all|every|each)\s+", re.I)


def _plural(query: str) -> bool:
    words = re.findall(r"[a-z]+", query.lower())
    if not words:
        return False
    w = words[-1]
    return w.endswith("s") and not w.endswith("ss") and len(w) > 3 or bool(_QUANT & set(words[:-1])) or (len(words) > 1 and words[0] in _QUANT)


@functools.cache
def _group_exclude() -> set[str]:
    return {w for x in aliases().get("group", {}).get("exclude", []) for w in tokens(x)}


def _grouped(hit: list[dict], q: list[str], kt) -> list[dict]:
    """A group never sweeps in junk, scratch, ref, guide, bounce or print tracks unless the words name them."""
    ex = _group_exclude() - set(q)
    return [t for t in hit if not ex & set(kt(t))]


def resolve(query: str, tracks: list[dict], focus: list[str] | None = None) -> Resolution:
    """focus: guids of the tracks the user just worked on. \"it\", \"them\", \"the same one\" mean those."""
    q_raw = query.strip()
    low = q_raw.lower()
    plain = [t for t in tracks if not is_folder(t)]
    if low in PRONOUNS:
        hit = [t for t in tracks if t["guid"] in (focus or [])]
        return Resolution("ok" if hit else "none", hit, group=len(hit) > 1, score=1.0)
    if low.startswith("guid:"):                                   # an earlier answer picked exact tracks ("both", "the out one")
        want = [g.strip() for g in q_raw[5:].split(",") if g.strip()]
        hit = [t for t in tracks if t["guid"] in want]
        return Resolution("ok" if hit else "none", hit, group=len(hit) > 1, score=1.0)
    if low in ("all", "everything", "all tracks", "every track"):
        return Resolution("ok", list(tracks), group=True, score=1.0)
    if low in ("selected", "selection", "this track", "these tracks", "selected tracks"):
        sel = [t for t in tracks if t.get("selected")]
        return Resolution("ok" if sel else "none", sel, group=len(sel) > 1, score=1.0)
    m = re.fullmatch(r"(?:track )?(\d+)", low)
    if m:
        i = int(m.group(1))
        hit = [t for t in tracks if t.get("index", 0) == i]
        return Resolution("ok" if hit else "none", hit, score=1.0)

    names = Names(tracks)
    plural = _plural(q_raw)
    q = names.query(tokens(_QUANT_LEAD.sub("", q_raw)))
    if not q:
        return Resolution("none")
    parent = parent_map(tracks)
    machine = machine_words()
    wants_machine = bool(machine & set(q))
    kt = names.tok

    def kids_of(i: int) -> list[dict]:
        return [c for c in folder_children(tracks, i) if not is_folder(c)]

    if plural:
        for i, t in enumerate(tracks):  # folder named like the query
            if is_folder(t) and kt(t) == q:
                kids = _grouped(kids_of(i), q, kt)
                if kids:
                    return Resolution("ok", kids, group=True, score=1.0)
        if len(q) == 1 and q[0] in {tokens(r)[0] for r in aliases()["roles"].values()}:
            role = aliases()["roles"].get(q[0], q[0])
            hit = _grouped([t for t in plain if role_of(names._clean[id(t)][0]) == role], q, kt)
            if hit:
                return Resolution("ok", hit, group=True, score=1.0)
        hit = _grouped([t for t in plain if set(q) <= set(kt(t))], q, kt)
        if not wants_machine and (acoustic := [t for t in hit if not machine & set(kt(t))]):
            hit = acoustic
        if len(hit) > 1:
            return Resolution("ok", hit, group=True, score=0.9)

    def score(t):
        is_machine = bool(machine & set(kt(t)))
        if wants_machine and is_machine:                          # "machine kick" / "drum machine kick" = tr8s bd
            return _score([w for w in q if w not in ("drum", "machine", "sample", "programmed") or w in kt(t)], kt(t))
        s = _score(q, kt(t))
        return s * 0.85 if (not wants_machine and is_machine) or (wants_machine and not is_machine) else s   # a drum machine only when asked for

    scored = sorted(((score(t), t) for t in plain), key=lambda x: -x[0])
    if not scored or scored[0][0] < 0.6:
        return Resolution("none", candidates=[t for _, t in scored[:3]], score=scored[0][0] if scored else 0)
    best = scored[0][0]
    if best < 1.0:                                                # "the kick" is the folder KICK: its children
        for i, t in enumerate(tracks):
            if is_folder(t) and kt(t) == q and (kids := kids_of(i)):
                return Resolution("ambiguous", candidates=kids, score=1.0, folder=names.spoken(t))
    if best == 1.0 and (len(scored) < 2 or scored[1][0] < 1.0):           # the words are exactly one track's name
        return Resolution("ok", [scored[0][1]], score=best)
    close = [t for s, t in scored if best - s < 0.1]
    if len(close) > 1:
        idx = {id(t): i for i, t in enumerate(tracks)}
        ps = {parent[idx[id(t)]] for t in close}
        if len(ps) == 1 and None not in ps:                       # all in one folder whose name fits the words
            p = next(iter(ps))
            if _score(q, kt(tracks[p])) >= 0.6:
                return Resolution("ambiguous", candidates=close, score=best, folder=names.spoken(tracks[p]))
        return Resolution("ambiguous", candidates=close, score=best)
    return Resolution("ok", [scored[0][1]], score=best)


# ---------- the answer to "which one?" ----------
_ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "last": -1}
_ALL = {"both", "all", "all of them", "everything", "every one", "all of those", "the lot", "each", "each one", "them all"}
_NUMBER_LEAD = {"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "number", "no", "option", "choice", "track"}
_FILLER = {"the", "one", "ones", "please", "just", "uh", "um", "track", "tracks", "of", "them", "that", "this", "i", "mean", "say"}


def answer_choice(text: str, candidates: list[dict], all_tracks: list[dict]) -> list[dict] | None:
    """Pick from the candidates a spoken short answer names. Returns the picked tracks, or None when the words are not an
    answer (a new command). Understands: both/all, first/second/last, "number 2", the track number ("twenty", "20"),
    "in", "kick in", "the out one", "not the tr8s"."""
    from .fx import spoken_numbers
    t = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    ws, keep = t.split(), []
    for w in ws:                                    # "the out one": "one" is filler, but "twenty one" and "number one" are numbers
        if w in ("one", "ones") and keep and keep[-1] not in _NUMBER_LEAD:
            continue
        keep.append(w)
    t = " ".join(spoken_numbers(" ".join(keep)).split())
    t = re.sub(r"\b([2-9]0)\s+([1-9])\b", lambda m: str(int(m.group(1)) + int(m.group(2))), t)      # normalize leaves "sixty 9"
    if not t or not candidates:
        return None
    if t in _ALL or re.fullmatch(r"(?:yes )?(?:do )?(?:both|all)(?: of them| of those)?", t):
        return list(candidates)
    names = Names(all_tracks)
    by_id = {c["guid"]: c for c in candidates}
    cands = [by_id[c["guid"]] for c in candidates]
    kt = lambda c: names.tok(next((x for x in all_tracks if x["guid"] == c["guid"]), c)) if names.prefix else tokens(c["name"])  # noqa: E731
    neg = re.match(r"(?:not|except|without|but not|other than|anything but)\s+(.+)$", t)
    if neg:
        said = [w for w in neg.group(1).split() if w not in _FILLER]
        words = tokens(" ".join(said))
        if not words:
            return None
        if all(w.isdigit() for w in said):                          # "not the fifty five": by track number
            drop = [c for c in cands if names.number(next((x for x in all_tracks if x["guid"] == c["guid"]), c)) in said]
        else:
            drop = [c for c in cands if set(words) <= set(kt(c))]
        keep = [c for c in cands if c not in drop]
        return keep if drop and keep else None
    m = re.fullmatch(r"(?:the )?(first|1st|second|2nd|third|3rd|fourth|4th|last)(?: one)?", t)
    if m:
        n = _ORD[m.group(1)]
        return [cands[-1] if n == -1 else cands[n - 1]] if (n == -1 or n <= len(cands)) else None
    m = re.fullmatch(r"(?:(?:number|no|option|choice|track|the)\s+)*(\d+)(?: one)?", t)
    if m:
        n = m.group(1)
        hit = [c for c in cands if names.number(next((x for x in all_tracks if x["guid"] == c["guid"]), c)) == n]
        if hit:
            return hit
        return [cands[int(n) - 1]] if 1 <= int(n) <= len(cands) else None
    words = [w for w in t.split() if w not in _FILLER]
    q = [w for w in tokens(" ".join(words)) if w != names.prefix]
    if not q:
        return None
    hit = [c for c in cands if set(q) <= set(kt(c))]
    if not hit:
        hit = [c for c in cands if _score(q, kt(c)) >= 0.8]
    if len(hit) > 1:
        exact = [c for c in hit if kt(c) == q]                      # "kick in" beats "kick in 2"
        hit = exact or hit
    return hit or None


def classify(tracks: list[dict]) -> dict[str, str | None]:
    return {t["guid"]: role_of(t["name"]) for t in tracks}


def sort_key_in_role(t: dict) -> tuple:
    toks = tokens(t["name"])
    for i, k in enumerate(DRUM_ORDER):
        if k in toks:
            return (i, t.get("index", 0))
    return (len(DRUM_ORDER), t.get("index", 0))
