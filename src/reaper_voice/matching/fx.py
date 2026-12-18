"""FX resolver. Builds a catalog of installed plugins that keeps every format and mono/stereo variant,
then resolves a spoken name: alias table, category default, token prefix, fuzzy. Never lets fuzzy pick a variant.

Entry strings are what REAPER's EnumInstalledFX returns, e.g. "VST3: Pro-Q 3 (FabFilter)". Insert with `raw`."""
from __future__ import annotations

import functools
import platform
import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz, process

from ..config import load_layered
from .tracks import aliases, role_of, tokens


@functools.cache
def fx_defaults() -> dict:
    return load_layered("fx_defaults.toml")


# ---------- parsing a REAPER FX string ----------
_PREFIX = re.compile(r"^\s*(VST3I|VST3|VSTI|VST|AUI|AU|JS|CLAPI|CLAP|DXI|DX|LV2I|LV2)\s*:\s*(.*)$", re.I)
_TAIL_GROUP = re.compile(r"\s*\(([^()]*)\)\s*$")
_VARIANT = {"m": "mono", "mono": "mono", "s": "stereo", "stereo": "stereo",
            "m->s": "ms", "m-s": "ms", "m/s": "ms", "mono/stereo": "ms"}
_WORD_VARIANT = re.compile(r"\s+(mono/stereo|mono|stereo)\s*$", re.I)
FORMAT_RANK = {"VST3": 0, "AU": 1, "VST": 2, "CLAP": 3, "DX": 4, "LV2": 5, "JS": 6, None: 2}
FORMAT_WORDS = {"vst3": "VST3", "vst": "VST", "au": "AU", "js": "JS", "clap": "CLAP"}


def clean_name(raw: str) -> str:
    """Same rule as clean_fx_name in the Lua bridge: drop the format prefix and ONE trailing (...) group.
    TrackFX_GetFXName on a track goes through that rule, so this is the name a track's fx list holds."""
    s = raw or ""
    m = _PREFIX.match(s)
    if m:
        s = m.group(2)
    return _TAIL_GROUP.sub("", s).strip() if _TAIL_GROUP.search(s) else s.strip()


@dataclass(frozen=True)
class FxEntry:
    raw: str                    # insert with this (format prefix included)
    name: str                   # as a track's fx list shows it
    base: str                   # name without variant and vendor groups
    format: str | None          # VST3, AU, VST, JS, CLAP
    variant: str | None         # mono, stereo, ms, or None
    vendor: str = ""
    intel_only: bool = False

    @property
    def key(self) -> str:
        return norm_key(self.base)


@functools.cache
def _intel_patterns() -> tuple[re.Pattern, ...]:
    return tuple(re.compile(p, re.I) for p in fx_defaults().get("arch", {}).get("intel_only", []))


def parse_entry(raw: str) -> FxEntry:
    m = _PREFIX.match(raw)
    fmt = None
    if m:
        fmt = m.group(1).upper()
        fmt = fmt[:-1] if fmt.endswith("I") and fmt not in ("VST3I",) and len(fmt) > 2 else fmt
        fmt = "VST3" if fmt == "VST3I" else fmt
    rest = m.group(2) if m else raw
    name = clean_name(raw)
    vendor_g = _TAIL_GROUP.search(rest)
    vendor = vendor_g.group(1) if vendor_g else ""
    intel = "x86_64" in raw.lower()
    base, variant = name, None
    while True:                                   # peel trailing (...) groups: variant, arch, vendor
        g = _TAIL_GROUP.search(base)
        if not g:
            break
        t = g.group(1).strip().lower()
        if t in _VARIANT and variant is None:
            variant = _VARIANT[t]
        elif t == "x86_64":
            intel = True
        elif t == "sc":
            break
        elif not vendor:
            vendor = g.group(1)
        base = base[:g.start()]
    w = _WORD_VARIANT.search(base)
    if w and variant is None:
        variant, base = _VARIANT[w.group(1).lower()], base[:w.start()]
    base = base.strip()
    if vendor.lower().startswith("waves") and fmt == "VST":
        intel = True                              # PLUGINS.md 1.3: every Waves VST2 shell is x86_64 only
    intel = intel or any(p.search(base) for p in _intel_patterns())
    return FxEntry(raw, name, base, fmt, variant, vendor, intel)


# ---------- normalising spoken text ----------
_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("x x twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "x"}


def spoken_numbers(text: str) -> str:
    """'eleven seventy six' -> '1176', 'seventy six' -> '76', 'l two' -> 'l 2'. Words only, digits stay."""
    ws, out, i = text.split(), [], 0
    while i < len(ws):
        w = ws[i]
        nxt = ws[i + 1] if i + 1 < len(ws) else ""
        nn = ws[i + 2] if i + 2 < len(ws) else ""
        if w in _ONES and 11 <= _ONES[w] <= 19 and nxt in _TENS:                # eleven seventy (six)
            v = _ONES[w] * 100 + _TENS[nxt]
            if nn in _ONES and _ONES[nn] < 10:
                v, i = v + _ONES[nn], i + 1
            out.append(str(v)); i += 2
        elif w in _TENS:
            v = _TENS[w]
            if nxt in _ONES and 0 < _ONES[nxt] < 10:
                v, i = v + _ONES[nxt], i + 1
            out.append(str(v)); i += 1
        elif w in _ONES:
            out.append(str(_ONES[w])); i += 1
        else:
            out.append(w); i += 1
    return " ".join(out)


# Letters as people say them, and as Whisper writes them ("age eq", "pro queue", "see six", "ell two").
_LETTER_WORDS = {"aitch": "h", "age": "h", "haitch": "h", "see": "c", "sea": "c", "cue": "q", "queue": "q", "el": "l", "ell": "l",
                 "ex": "x", "are": "r", "bee": "b", "dee": "d", "jay": "j", "kay": "k", "em": "m", "en": "n", "why": "y", "zee": "z"}


def normalize_spoken_fx(text: str) -> str:
    """Spoken plugin name -> written form: 'h e q' -> 'heq', 'aitch eq' -> 'h eq', 'pro q three' -> 'pro q 3', 'c 6' -> 'c6',
    'la two a' -> 'la 2a', 'eleven seventy six' -> '1176'. Letters that are said one by one are joined; a letter before a digit
    is joined only at the start ('c 6', not 'pro q 3'); a digit before one letter joins it ('2 a')."""
    ws = [_LETTER_WORDS.get(w, w) for w in re.sub(r"[^a-z0-9]+", " ", text.lower()).split() if w not in ("dash", "hyphen")]
    ws = spoken_numbers(" ".join(ws)).split()
    out: list[str] = []
    run = False                                                      # the last item is made of single letters
    for w in ws:
        prev = out[-1] if out else ""
        one = len(w) == 1 and w.isalpha()
        if one and prev and (run or (len(prev) == 1 and prev.isalpha())):
            out[-1], run = prev + w, True                            # h e q: single letters run together
        elif one and prev.isdigit():
            out[-1], run = prev + w, False                           # 2 a
        elif w.isdigit() and len(out) == 1 and len(prev) == 1 and prev.isalpha():
            out[-1], run = prev + w, False                           # c 6
        else:
            out.append(w)
            run = one
    return " ".join(out)


def norm_key(s: str) -> str:
    """Lowercase words, punctuation to spaces. Applied to a base name: variants are already split off."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def _compact(s: str) -> str:
    return normalize_spoken_fx(s).replace(" ", "")


def _norm(s: str) -> str:
    """Kept for callers of the old name. No longer drops parentheses content that is a variant."""
    return norm_key(clean_name(s))


# ---------- catalog ----------
@dataclass
class Catalog:
    entries: list[FxEntry]
    arm64: bool = field(default_factory=lambda: platform.machine().lower() in ("arm64", "aarch64"))

    def __post_init__(self):
        self.groups: dict[str, list[FxEntry]] = {}
        ok = [e for e in self.entries if "/" not in e.name and ".jsfx" not in e.name.lower()]   # JSFX paths: never a voice target
        for e in ok:
            self.groups.setdefault(e.key, []).append(e)
        for e in ok:                              # "FabFilter Pro-Q 3" (VST2 name) joins "Pro-Q 3" when that exists
            v = norm_key(e.vendor)
            short = e.key[len(v) + 1:] if v and e.key.startswith(v + " ") else ""
            if short in self.groups and e.key in self.groups:
                self.groups[short] += self.groups.pop(e.key, [])
        self.by_compact = {_compact(k): k for k in self.groups}
        self.names = {e.name for e in self.entries}

    @classmethod
    def from_reply(cls, result: dict, **kw) -> "Catalog":
        """`entries` (raw strings) when the bridge sends them, else the older plain name list."""
        raw = result.get("entries") or result.get("fx") or []
        return cls([parse_entry(r["raw"] if isinstance(r, dict) else r) for r in raw], **kw)

    def rank(self, e: FxEntry) -> tuple:
        return (e.intel_only if self.arm64 else False, FORMAT_RANK.get(e.format, 9), e.raw)

    def pick(self, key: str, variant: str | None = None, fmt: str | None = None) -> FxEntry | None:
        """Best entry in a group: wanted variant, then wanted format, then prefer rule (VST3 > AU > VST; Intel-only last)."""
        es = self.groups.get(key, [])
        if fmt and any(e.format == fmt for e in es):
            es = [e for e in es if e.format == fmt]
        have = {e.variant for e in es}
        for v in (variant, "ms", None, "stereo", "mono"):
            if v in have:
                es = [e for e in es if e.variant == v]
                break
        return min(es, key=self.rank) if es else None

    def variants(self, key: str) -> set:
        return {e.variant for e in self.groups.get(key, [])}

    def has_name(self, name: str) -> bool:
        return name in self.names


def catalog_of(installed) -> Catalog:
    return installed if isinstance(installed, Catalog) else Catalog([parse_entry(r) for r in installed])


@dataclass
class Resolution:
    entry: FxEntry | None = None
    candidates: list[str] = field(default_factory=list)       # base names to ask about when ambiguous
    why: str = ""                                              # alias, category, exact, prefix, fuzzy


# ---------- resolving ----------


@functools.cache
def _alias_map() -> dict[str, str]:
    out: dict[str, str] = {}
    for canon, spoken in aliases()["fx"].items():
        for s in [canon, *spoken]:
            out.setdefault(_compact(s), canon)
    return out


@functools.cache
def _category_map() -> dict[str, str]:
    return {_compact(w): cat for cat, ws in fx_defaults().get("category_words", {}).items() for w in ws}


MONO_WORDS = {"kick", "snare", "tom", "hat", "hihat", "bass", "vocal"}     # single-mic sources (tokens() form)


def want_variant(query_variant: str | None, channels: int | None, track_name: str | None) -> str | None:
    """Spoken variant wins, then the track's real channel count, then its name, else None (= Stereo)."""
    if query_variant:
        return query_variant
    if channels:
        return "mono" if channels == 1 else "stereo"
    if track_name:
        return "mono" if MONO_WORDS & set(tokens(track_name)) and "bus" not in tokens(track_name) else "stereo"
    return None


def category_of(query: str) -> str | None:
    return _category_map().get(_compact(spoken_numbers(norm_key(query))))


def category_default(cat: str, cat_installed: Catalog, role: str | None = None, style: str = "taste") -> str | None:
    """Base name to use for 'add an EQ'. taste = user's own go-to plugins that are installed, else the stock one."""
    d = fx_defaults()
    cands: list[str] = []
    if style == "taste":
        cands += d.get("category_role", {}).get(cat, {}).get(role or "", [])
        cands += d.get("category_default", {}).get(cat, [])
    cands += [d.get("category_stock", {}).get(cat)] if d.get("category_stock", {}).get(cat) else []
    for c in cands:
        if norm_key(c) in cat_installed.groups:
            return c
    return None


def _resolve(query: str, installed, track_name: str | None = None, channels: int | None = None,
                     style: str = "taste") -> Resolution:
    cat = catalog_of(installed)
    role = role_of(track_name) if track_name else None
    if not cat.groups:
        return Resolution()
    q = query.strip()
    m = _PREFIX.match(q)
    qfmt = None
    if m:
        qfmt, q = m.group(1).upper(), m.group(2)
    q = _TAIL_GROUP.sub("", q)
    words = norm_key(q).split()
    while len(words) > 1 and words[0] in ("the", "a", "an", "my", "plugin", "effect"):       # "the plugin h eq"
        words = words[1:]
    while len(words) > 1 and words[-1] in ("plugin", "effect"):
        words = words[:-1]
    if words and words[0] in FORMAT_WORDS and len(words) > 1:
        qfmt, words = FORMAT_WORDS[words[0]], words[1:]
    qvar = None
    if words and words[-1] in ("mono", "stereo") and len(words) > 1:
        qvar, words = _VARIANT[words[-1]], words[:-1]
    qn = normalize_spoken_fx(" ".join(words))
    qc = qn.replace(" ", "")
    if not qc:
        return Resolution()
    var = want_variant(qvar, channels, track_name)

    def hit(key: str, why: str) -> Resolution:
        return Resolution(cat.pick(key, var, qfmt), why=why)

    canon = _alias_map().get(qc)
    if canon:
        key = cat.by_compact.get(_compact(canon))
        return hit(key, "alias") if key else Resolution(why="alias-not-installed")
    c = _category_map().get(qc)
    if c:
        base = category_default(c, cat, role, style)
        return hit(norm_key(base), "category") if base else Resolution(why="category-none")
    if qc in cat.by_compact:
        return hit(cat.by_compact[qc], "exact")
    toks = qn.split()
    if len(qc) >= 3:                                             # token-prefix: "cla" -> CLA-76, CLA-2A, CLA-3A
        pre = [k for k in cat.groups if len(k.split()) >= len(toks) and all(b.startswith(t) for b, t in zip(k.split(), toks))]
        if len(pre) == 1:
            return hit(pre[0], "prefix")
        if 1 < len(pre) <= 30:
            return Resolution(candidates=sorted(cat.groups[k][0].base for k in pre)[:6], why="ambiguous")
    if len(qc) < 4:
        return Resolution(why="too-short")                       # 1 to 3 letters only match by alias
    scored = process.extract(qn, list(cat.groups), scorer=fuzz.WRatio, score_cutoff=85, limit=5)
    digits = {t for t in toks if any(ch.isdigit() for ch in t)}
    scored = [(k, s) for k, s, _ in scored if digits <= {t for t in k.split() if any(ch.isdigit() for ch in t)}
              and k.split()[0][:1] == toks[0][:1]]
    if scored:
        return hit(scored[0][0], "fuzzy")
    return Resolution()


def resolve_fx(query: str, installed: list[str] | Catalog) -> str | None:
    """Clean display name, as a track's fx list shows it, or None. Thin wrapper over resolve_fx_entry."""
    e = resolve_fx_entry(query, installed).entry
    return e.name if e else None


VENDOR_WORDS = {"uad", "waves", "wave", "fabfilter", "fab filter", "melda", "izotope", "cockos", "universal audio"}


def resolve_fx_entry(query: str, installed, track_name: str | None = None, channels: int | None = None,
                     style: str = "taste") -> Resolution:
    """Resolve a spoken plugin name. A leading vendor word ("fabfilter pro q", "uad 1176") is dropped when the full phrase fails."""
    r = _resolve(query, installed, track_name, channels, style)
    if r.entry or r.candidates:
        return r
    cat = catalog_of(installed)
    vendors = VENDOR_WORDS | {norm_key(e.vendor) for e in cat.entries if e.vendor}
    low = norm_key(query)
    for v in sorted(vendors, key=len, reverse=True):
        if v and low.startswith(v + " "):
            r2 = _resolve(low[len(v) + 1:], cat, track_name, channels, style)
            if r2.entry or r2.candidates:
                return r2
    return r
