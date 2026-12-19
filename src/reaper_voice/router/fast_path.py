"""Regex grammar for the commands that need no LLM. Input is normalized text (stt.normalize). Target < 5 ms."""
from __future__ import annotations

import functools
import re

from ..matching import params as _params
from ..matching.filters import spoken_kind, words_regex
from ..matching.fx import spoken_numbers
from ..matching.words import cfg
from .intents import Intent

_FILLER = re.compile(r"^(?:(?:please|hey|ok|okay|reaper|can you|could you)\s+)+|\s+please$")
_T = r"(?:the |my )?(?:track )?"

TRANSPORT = {
    "play": "play", "start playback": "play", "stop": "stop", "pause": "pause", "record": "record",
    "start recording": "record", "rewind": "rewind", "go to start": "goto_start", "go to the start": "goto_start",
    "go to the beginning": "goto_start", "go to end": "goto_end", "go to the end": "goto_end",
    "toggle loop": "toggle_loop", "loop": "toggle_loop",
}
EDITS = {"undo": "undo", "undo that": "undo", "undo it": "undo", "undo the last one": "undo", "redo": "redo", "save": "save", "save project": "save", "select all": "select_all",
         "unselect all": "unselect_all", "deselect all": "unselect_all"}
_CONFIRM = cfg()["confirm"]                     # data/targeting.toml
YES, NO = set(_CONFIRM["yes"]), set(_CONFIRM["no"])


def is_yes(t: str) -> bool:
    """"yes", "go ahead", and "yes add it" / "yes do it please": a yes word, then only filler."""
    ws = t.split()
    return t in YES or bool(ws and ws[0] in _CONFIRM["yes_lead"] and all(w in _CONFIRM["filler"] for w in ws[1:]))

_SIZE = {"slightly": 0.5, "a bit": 1.0, "a little": 1.0, "a little bit": 1.0, "a lot": 3.0, "much": 3.0}
_LOUDER = re.compile(r"^(?:(?:make|turn|bring|put)\s+(?:it|that|them|those)\s+)?(?:(slightly|a bit|a little bit|a little|a lot|much)\s+)?(louder|quieter|softer|up|down)$")
_MORE = re.compile(r"^(?:(?:a bit|a little|a little bit|slightly|a lot)\s+)?(more|less)$|^(?:again|same again|do it again|once more)$")
_STATE = re.compile(rf"^(mute|unmute|solo|unsolo|arm|disarm)\s+{_T}(.+)$")
_DISARM_ALL = re.compile(r"^(?:disarm|unarm)\s+(?:everything|all(?: tracks)?)$")
_MARKER_ADD = re.compile(r"^(?:add|insert|drop)\s+(?:a\s+)?marker(?:\s+(?:called|named)\s+(.+))?$")
_MARKER_GO = re.compile(r"^go to marker\s+(.+)$")
_MARKER_STEP = re.compile(r"^(next|previous|prev)\s+marker$")
_METRO = re.compile(r"^(?:turn\s+)?(on|off)\s+(?:the\s+)?(?:metronome|click)$|^(?:turn\s+)?(?:the\s+)?(?:metronome|click)\s+(on|off)$")
_METRO_TOGGLE = re.compile(r"^toggle\s+(?:the\s+)?(?:metronome|click)$")
_VOL = re.compile(r"^(?:turn|bring|put|move|take|pull)\s+(?:the\s+)?(.+?)\s+(up|down)\s+(-?\d+(?:\.\d+)?)\s*db$")
_AUTO_VOL = re.compile(r"^(?:move|shift|pull|turn)\s+(?:the\s+)?automation\s+(?:on\s+(?:the\s+)?(.+?)\s+)?(up|down)\s+(-?\d+(?:\.\d+)?)\s*db(?:\s+on\s+(?:the\s+)?(.+))?$")
_CLEAR_ALL = re.compile(r"^(?:(unsolo|unmute)\s+(?:everything|all(?: tracks)?)|clear (?:all )?(solo|mute)s?(?: on all tracks)?)$")
_TEMPO = re.compile(r"^(?:what(?:'s| is)\s+(?:the\s+)?(?:tempo|bpm)|(?:the\s+)?tempo|how fast is (?:this|it))$")
_MARKERS = re.compile(r"^(?:list|show|what are)\s+(?:the\s+|my\s+)?markers$|^what markers do i have$")
_CLEAR_LOOP = re.compile(r"^(?:clear|remove|cancel)\s+(?:the\s+)?loop$|^turn off (?:the\s+)?loop$")
_N = r"(\d+|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[ -]\w+)?|\w+)"     # digits or a spoken number
_LOOP = re.compile(rf"^loop\s+(?:bars?\s+)?{_N}\s+(?:to|through)\s+(?:bar\s+)?{_N}$")
_GOTO_BAR = re.compile(rf"^(?:go to|goto|jump to)\s+bar\s+{_N}$")
_GOTO_REL = re.compile(rf"^(?:go\s+)?(back|forward)\s+{_N}\s+bars?$")
_RENAME = re.compile(rf"^rename\s+{_T}(.+?)\s+to\s+(.+)$")
_NEW_TRACK = re.compile(r"^(?:add|create|make|insert)\s+(?:a\s+|another\s+)?(?:new\s+)?track\s+(?:called|named)\s+(.+)$")
_PHASE = re.compile(rf"^(?:flip|invert|reverse)\s+(?:the\s+)?phase\s+(?:on|of)\s+{_T}(.+)$")
_BYPASS = re.compile(rf"^(bypass|unbypass|enable)\s+(?:the\s+)?(.+?)\s+on\s+{_T}(.+)$")
_SIDECHAIN = re.compile(r"^(?:(?:set up|setup|do|make|create)\s+)?(?:side ?chain(?:ing)?\s+(?:so\s+)?(?:that\s+)?|duck\s+)(?:the\s+)?(.+?)\s+(?:ducks?\s+)?(?:when|whenever)\s+(?:the\s+)?(.+?)\s+(?:hits?|plays?|kicks? in|comes? in|is playing)(?:\s+(?:using|with)\s+(?:the\s+)?(.+?))?$")
_WHICH_INPUT = re.compile(r"^(?:which|what)\s+input\s+is\s+(?:the\s+)?(.+?)\s+(?:on|plugged into|recorded on)$")
_PRESET_STEP = re.compile(r"^(?:go to the\s+|go to\s+)?(next|previous|prev|last)\s+preset$")
_PRESET_SET = re.compile(rf"^(?:(?:set|go to|jump to|use|load|select)\s+)?(?:the\s+)?preset(?:\s+(?:to|number))?\s+{_N}$")
_PRESET_FAV = re.compile(r"^(?:(?:mark|save|add)\s+(?:this|the current)\s+preset\s+(?:as\s+)?(?:a\s+)?favou?rite|favou?rite\s+(?:this\s+)?preset)$")
def _fw(n: str = "f") -> str:
    return rf"(?P<{n}>{words_regex()})(?: filter)?"
_FW = _fw()           # a spoken filter: high pass, low cut, hpf...
_FON = r"(?:on|from|in|for|of)"
# "drastic" is what Whisper heard for "add a" (2026-12-18 15:35): a word nobody says about a filter, so safe to accept.
_FILT_OFF = re.compile(rf"^(?:(?:remove|delete|disable|kill|bypass|get rid of|take off|take out|switch off|turn off|cut)\s+(?:the\s+|that\s+|my\s+)?{_FW}"
                       rf"|(?:turn|switch)\s+(?:the\s+|my\s+)?{_fw('g')}\s+off)\s+{_FON}\s+{_T}(?P<t>.+)$")
_FILT_ADD = re.compile(rf"^(?:add|put|insert|create|drastic)\s+(?:a\s+|an\s+|the\s+)?{_FW}(?:\s+at\s+(?P<h1>\d+(?:\.\d+)?)\s*hz)?\s+{_FON}\s+{_T}(?P<t>.+?)(?:\s+at\s+(?P<h2>\d+(?:\.\d+)?)\s*hz)?$")
_FILT_MOVE = re.compile(rf"^(?:move|turn|bring|put|push|pull|raise|lower|set|change)\s+(?:the\s+|my\s+)?{_FW}\s+(?P<d>up|down)(?:\s+(?P<s>a bit|a little bit|a little|slightly|a lot))?(?:\s+in frequency)?(?:\s+{_FON}\s+{_T}(?P<t>.+))?$")
_FILT_SET = re.compile(rf"^(?:set|move|put|bring|change|turn)\s+(?:the\s+|my\s+)?{_FW}\s+to\s+(?P<h>\d+(?:\.\d+)?)\s*(?:hz|hertz)?(?:\s+{_FON}\s+{_T}(?P<t>.+))?$")
_FSTEP = {"a bit": 0.1, "a little bit": 0.1, "a little": 0.1, "slightly": 0.1, "a lot": 0.3, None: 0.1}
_MIC_MOVED = re.compile(r"^(?:has|have|did)\s+(?:the\s+|a\s+|any\s+)?(.*?)\s*mics?\s+(?:moved|move|shifted)$")


def _filter_intent(t: str) -> Intent | None:
    """High pass / low pass: off, add, move, set. Words: data/fx_params.toml [words]."""
    t = t.replace("-", " ")
    if m := _FILT_OFF.match(t):
        return Intent("remove_filter", {"track": m.group("t").strip(), "kind": spoken_kind(m.group("f") or m.group("g") or "")})
    if m := _FILT_ADD.match(t):
        k = spoken_kind(m.group("f"))
        hz = m.group("h1") or m.group("h2")
        return Intent("add_eq_band", {"track": m.group("t").strip(), "band_type": "highpass" if k == "hp" else "lowpass", **({"freq_hz": float(hz)} if hz else {})})
    if m := _FILT_MOVE.match(t):
        d = _FSTEP[m.group("s")] * (1 if m.group("d") == "up" else -1)
        return Intent("set_fx_param", {"track": (m.group("t") or "").strip() or None, "fx": None, "param": m.group("f").removesuffix(" filter"), "value": d, "mode": "relative", "unit": "percent"})
    if m := _FILT_SET.match(t):
        return Intent("set_fx_param", {"track": (m.group("t") or "").strip() or None, "fx": None, "param": m.group("f").removesuffix(" filter"), "value": float(m.group("h")), "unit": "hz"})
    return None


# ---------- plugin settings and views (batch 3 part A) ----------
# The grammar only fires on a phrase from the parameter vocabulary (data/fx_params.toml: generic words, plugin words, band words),
# so "turn the snare up 3 db" stays a track volume and "turn the threshold up 3 db" is a plugin setting.
_SIZES = {"a bit": "bit", "a little bit": "bit", "a little": "bit", "slightly": "bit", "a lot": "lot", "much": "lot", "way": "lot"}
_UP = r"up|higher|more|raise|increase|bigger|longer|faster"
_DOWN = r"down|lower|less|reduce|decrease|smaller|shorter|slower"
_UNITS = {"db": "db", "hz": "hz", "khz": "khz", "ms": "ms", "millisecond": "ms", "milliseconds": "ms", "s": "s", "sec": "s", "secs": "s", "seconds": "s", "percent": "percent", "%": "percent", "x": "x"}


def _alt(words: list[str]) -> str:
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words)


@functools.cache
def _plug() -> dict:
    p, fx, band = _alt(_params.vocabulary()), _alt(_params.fx_words()), _alt(_params.band_words())
    size = r"(?P<s>a bit|a little bit|a little|slightly|a lot|much|way)"
    num = r"(?P<n>-?\d+(?:\.\d+)?)(?:\s*(?:to|:)\s*1)?(?:\s*(?P<u>khz|hz|db|milliseconds|millisecond|ms|seconds|secs|sec|percent|%|x|s)\b)?"
    tail = rf"(?:\s+(?:on|for|in|of|from)\s+{_T}(?P<t>.+))?"
    th = r"(?:the\s+|my\s+)?"
    c = re.compile
    return {
        "vocab": c(rf"^(?P<p>{p})$"),
        "move": c(rf"^(?:(?:turn|bring|push|pull|move|raise|lower|bump|nudge|take|put)\s+)?{th}(?P<p>{p})\s+(?P<d>{_UP}|{_DOWN})(?:\s+{size})?(?:\s+(?:by\s+)?{num})?{tail}$"),
        "move_up": c(rf"^(?:turn|bring|push|pull)\s+(?P<d>up|down)\s+{th}(?P<p>{p})(?:\s+{size})?(?:\s+(?:by\s+)?{num})?{tail}$"),
        "verb": c(rf"^(?P<d>raise|lower|increase|decrease|reduce|bump)\s+{th}(?P<p>{p})(?:\s+{size})?(?:\s+by\s+{num})?{tail}$"),
        "more": c(rf"^(?:{size}\s+)?(?P<d>more|less)\s+{th}(?P<p>{p}){tail}$"),
        "set": c(rf"^(?:(?:set|make|put|change|turn)\s+)?{th}(?P<p>{p})\s+(?:(?:to|at)\s+)?{num}{tail}$"),
        "shown": c(rf"^(?:set|make|put|change|turn)\s+{th}(?P<p>{p})\s+to\s+(?P<w>[a-z]+){tail}$"),
        "switch": c(rf"^(?:turn|switch)\s+{th}(?P<p>{p}|{band})\s+(?P<o>on|off){tail}$"),
        "switch2": c(rf"^(?:turn|switch)\s+(?P<o>on|off)\s+{th}(?P<p>{p}|{band}){tail}$"),
        "fx_onoff": c(rf"^(?:turn|switch)\s+{th}(?P<w>{fx})\s+(?P<o>on|off){tail}$"),
        "fx_onoff2": c(rf"^(?:turn|switch)\s+(?P<o>on|off)\s+{th}(?P<w>{fx}){tail}$"),
        "reset": c(rf"^reset\s+{th}(?P<w>{p}|{fx}){tail}$"),
        "ab": c(rf"^(?:a b|ab)(?:\s+{th}(?P<w>{fx}))?{tail}$"),
        "shown2": c(rf"^(?:make|set|turn)\s+{th}(?P<p>{p}|{band})\s+(?:on|for|in|of)\s+{_T}(?P<t>.+?)\s+(?:a\s+|an\s+)?(?P<w>[a-z]+)$"),
        "wet": c(r"^(?:make|set|put|turn)\s+(?:the\s+|my\s+)?(?P<t>.+?)\s+(?P<n>\d+(?:\.\d+)?)\s*(?:percent|%)\s+(?P<p>wet|dry)$"),
        "to_on": c(rf"^(?:bring|take|move|put|get|set|make|change|turn)\s+{th}(?P<p>{p})\s+(?:on|of|for|in)\s+{_T}(?P<t>.+?)\s+(?:up\s+|down\s+)?to\s+{num}$"),
        "show": c(rf"^(?P<v>show|open|hide|close)\s+{th}(?P<w>{fx})(?:\s+window)?{tail}$"),
    }


_MIXER = re.compile(r"^(?P<v>show|open|bring up|hide|close)\s+(?:the\s+)?mixer$|^(?P<v2>toggle)\s+(?:the\s+)?mixer$")
_WINDOWS = re.compile(rf"^(?:close|hide)\s+(?:all\s+)?(?:the\s+)?(?:(?:plugin|fx|effects?)\s+)?windows?(?:\s+(?:on|for|of)\s+{_T}(?P<t>.+))?$|^close\s+all\s+(?:the\s+)?(?:plugins|effects|fx)$")
_CHAIN = re.compile(rf"^(?P<v>show|open|hide|close)\s+(?:the\s+)?fx\s+chain\s+(?:on|for|of)\s+{_T}(?P<t>.+)$")


def _amount(m) -> dict:
    out: dict = {}
    if m.groupdict().get("n") is not None:
        out["amount"] = float(m.group("n"))
        if m.groupdict().get("u"):
            out["unit"] = _UNITS[m.group("u")]
    if m.groupdict().get("s"):
        out["size"] = _SIZES[m.group("s")]
    return out


_SHOWN_OK = frozenset(_params.vocabulary())


def _plugin_intent(t: str) -> Intent | None:
    t = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", t)
    if m := _MIXER.match(t):
        v = m.group("v") or m.group("v2")
        return Intent("show_view", {"what": "mixer", "state": "toggle" if v == "toggle" else "show" if v in ("show", "open", "bring up") else "hide"})
    if m := _WINDOWS.match(t):
        return Intent("show_view", {"what": "fx_windows", "state": "hide", **({"track": m.group("t").strip()} if m.groupdict().get("t") else {})})
    if m := _CHAIN.match(t):
        return Intent("show_view", {"what": "fx_chain", "state": "show" if m.group("v") in ("show", "open") else "hide", "track": m.group("t").strip()})
    g = _plug()
    where = lambda m: {"track": m.group("t").strip()} if m.groupdict().get("t") else {}          # noqa: E731
    for name in ("move", "move_up", "verb", "more"):
        if m := g[name].match(t):
            d = m.group("d")
            verb = "up" if d in ("up", "raise", "increase", "bump", "more") or re.fullmatch(_UP, d) else "down"
            return Intent("plugin_setting", {"param": " ".join(m.group("p").split()), "verb": verb, **_amount(m), **where(m)})
    for name in ("wet", "to_on"):
        if m := g[name].match(t):
            return Intent("plugin_setting", {"param": " ".join(m.group("p").split()), "verb": "set", **_amount(m), **where(m),
                                             **({"unit": "percent"} if name == "wet" else {})})
    if m := g["set"].match(t):
        return Intent("plugin_setting", {"param": " ".join(m.group("p").split()), "verb": "set", **_amount(m), **where(m)})
    if m := g["shown2"].match(t):
        pw = " ".join(m.group("p").split())
        return Intent("plugin_setting", {"param": pw if pw in _SHOWN_OK else f"{pw} shape", "verb": "set", "display": m.group("w"), **where(m)})
    if m := g["shown"].match(t):
        return Intent("plugin_setting", {"param": " ".join(m.group("p").split()), "verb": "set", "display": m.group("w"), **where(m)})
    for name in ("switch", "switch2"):
        if m := g[name].match(t):
            return Intent("plugin_setting", {"param": " ".join(m.group("p").split()), "verb": m.group("o"), **where(m)})
    for name in ("fx_onoff", "fx_onoff2"):
        if m := g[name].match(t):
            return Intent("plugin_setting", {"fx": " ".join(m.group("w").split()), "verb": m.group("o"), **where(m)})
    if m := g["reset"].match(t):
        w = " ".join(m.group("w").split())
        return Intent("plugin_setting", {("param" if g["vocab"].match(w) else "fx"): w, "verb": "reset", **where(m)})
    if m := g["ab"].match(t):
        trk = m.group("t").strip() if m.group("t") else None
        return Intent("browse_presets", {"action": "ab", **({"fx": m.group("w")} if m.group("w") else {}), **({"track": trk} if trk else {})})
    if m := g["show"].match(t):
        return Intent("plugin_setting", {"fx": " ".join(m.group("w").split()), "verb": "show" if m.group("v") in ("show", "open") else "hide", **where(m)})
    return None


# ---------- batch 3 part B: remove, inputs, record modes, takes, regions, tempo, automation ----------
_POS = r"(?:bar\s+)?\d+"
_RNAME = r"(?:called|named)\s+(?P<n>.+?)"
_RNAME2 = _RNAME.replace("<n>", "<n2>")
_NOT_TRACK = re.compile(r"\b(?:region|marker|recording|loop|selection|items?|take|last|that|this|it)\b")


def _bar(x: str) -> str:
    return x if x.startswith("bar") else f"bar {x}"


@functools.cache
def _studio() -> dict:
    fx = _alt(_params.fx_words())
    c = re.compile
    th = r"(?:the\s+|my\s+)?"
    tr = rf"(?:\s+(?:on|for|in|of|from)\s+{_T}(?P<t>.+))?"
    return {
        "rm_fx": c(rf"^(?:remove|delete|kill|take off|take out|get rid of)\s+{th}(?P<w>{fx})\s+(?:from|on|off|off of|in)\s+{_T}(?P<t>.+)$"),
        "rm_last": c(r"^(?:remove|delete|take off|get rid of)\s+(?:the\s+)?(?:last|that)\s+(?:plugin|effect|fx)$"),
        "rm_track": c(rf"^(?:delete|remove)\s+{th}(?:track\s+)?(?P<t>.+?)(?P<k>\s+tracks?)?(?P<c>\s+and\s+(?:its|their|the)\s+(?:tracks|children))?$"),
        "in_on": c(rf"^(?:put|set|route|change)\s+{th}(?P<t>.+?)\s+(?:on|to)\s+input\s+(?P<a>\d+)(?:\s+(?:and|to|through)\s+(?P<b>\d+))?$"),
        "in_for": c(rf"^(?:put|set|use)\s+inputs?\s+(?P<a>\d+)(?:\s+(?:and|to|through)\s+(?P<b>\d+))?\s+(?:on|for)\s+{_T}(?P<t>.+)$"),
        "mon": c(rf"^(?P<v>monitor|unmonitor)\s+{th}(?P<t>.+)$"),
        "mon2": c(rf"^(?:turn|switch)\s+(?:input\s+)?monitoring\s+(?P<o>on|off|auto)\s+(?:on|for)\s+{_T}(?P<t>.+)$|^(?:turn|switch)\s+(?P<o2>on|off)\s+(?:input\s+)?monitoring\s+(?:on|for)\s+{_T}(?P<t2>.+)$"),
        "rec_normal": c(r"^(?:set\s+)?(?:the\s+)?(?:normal record(?:ing)? mode|record(?:ing)? mode (?:back )?to normal|record(?:ing)? mode normal)$"),
        "rec_punch": c(r"^(?:turn on |enable |set )?(?:the\s+)?punch(?: in| record(?:ing)?)?(?: on the time selection)?$"),
        "rec_items": c(r"^(?:punch (?:the )?(?:selected )?items|punch on (?:the )?selected items)$"),
        "rec_loop": c(r"^(?:loop record(?:ing)?|record in loops|turn on loop record(?:ing)?)$"),
        "preroll": c(r"^(?:turn\s+)?(?:the\s+)?pre ?roll\s+(?P<o>on|off)$|^(?:turn|switch)\s+(?P<o2>on|off)\s+(?:the\s+)?pre ?roll$"),
        "countin": c(r"^(?:turn\s+)?(?:the\s+)?count ?in\s+(?P<o>on|off)$|^(?:turn|switch)\s+(?P<o2>on|off)\s+(?:the\s+)?count ?in$|^(?P<o3>enable|disable)\s+(?:the\s+)?count ?in$"),
        "take_step": c(rf"^(?P<d>next|previous|prev)\s+take{tr}$"),
        "take_del": c(rf"^delete\s+(?:this|the active|the current)\s+take{tr}$"),
        "take_crop": c(rf"^keep only\s+(?:this|the active|the current)\s+take{tr}$"),
        "rg_add1": c(rf"^(?:make|add|create|insert)\s+a\s+region\s+{_RNAME}\s+from\s+(?P<a>{_POS})\s+to\s+(?P<b>{_POS})$"),
        "rg_add3": c(rf"^(?:start|make|add|create|insert)\s+a\s+region\s+{_RNAME}\s+(?:at|from)\s+(?P<a>{_POS})\s+(?:and\s+)?(?:end(?:ing)?\s+it\s+at|to|until)\s+(?P<b>{_POS})$"),
        "rg_add2": c(rf"^(?:make|add|create|insert)\s+a\s+region\s+from\s+(?P<a>{_POS})\s+to\s+(?P<b>{_POS})(?:\s+{_RNAME})?$"),
        "rg_mk": c(rf"^(?:make|add|create|insert)\s+a\s+region(?:\s+{_RNAME})?\s+from\s+marker\s+(?P<a>.+?)\s+to\s+marker\s+(?P<b>.+?)(?:\s+{_RNAME2})?$"),
        "rg_sel": c(rf"^(?:make|add|create|insert)\s+a\s+region(?:\s+{_RNAME})?\s+from\s+(?:the\s+)?(?P<k>time selection|selected items|selection)(?:\s+{_RNAME2})?$"),
        "rg_ren": c(r"^rename\s+(?:the\s+)?region\s+(?P<o>.+?)\s+to\s+(?P<n>.+)$"),
        "rg_del": c(r"^(?:delete|remove)\s+(?:the\s+)?region\s+(?P<n>.+)$"),
        "rg_go": c(r"^(?:go to|jump to)\s+(?:the\s+)?region\s+(?P<n>.+)$"),
        "bpm": c(r"^(?:(?:set|change|make)\s+)?(?:the\s+)?(?:tempo|bpm)\s+(?:to\s+)?(?P<n>\d+(?:\.\d+)?)(?:\s*bpm)?(?:\s+(?:at|from)\s+(?P<at>(?:bar\s+)?\d+))?$"),
        "bpm_by": c(r"^(?P<d>speed up|slow down)\s+(?:the\s+tempo\s+)?by\s+(?P<n>\d+(?:\.\d+)?)(?:\s*bpm)?$"),
        "sig": c(r"^(?:(?:set|change|make)\s+(?:the\s+)?time signature\s+to|make it)\s+(?P<a>\d+)[\s/](?P<b>\d+)(?:\s+(?:at|from)\s+(?P<at>(?:bar\s+)?\d+))?$|^(?P<a2>\d+)\s+(?P<b2>\d+)\s+to\s+(?P<a3>\d+)\s+(?P<b3>\d+)(?:\s+(?:at|from)\s+(?P<at2>(?:bar\s+)?\d+))?$"),
        "auto1": c(rf"^(?:put|set)\s+{th}(?P<t>.+?)\s+(?:in|to|into)\s+(?P<m>read|touch|write|latch|trim)(?:\s+mode)?$"),
        "auto2": c(rf"^(?P<m>read|touch|write|latch|trim)\s+mode\s+(?:on|for)\s+{_T}(?P<t>.+)$|^automation\s+(?:to|in)\s+(?P<m2>read|touch|write|latch|trim)\s+(?:on|for)\s+{_T}(?P<t2>.+)$"),
        "auto3": c(rf"^latch\s+{th}(?P<t>.+)$"),
        "auto_by": c(r"^bypass\s+(?:all\s+)?automation$"),
        "auto_norm": c(r"^(?:automation\s+back to normal|turn automation back on|no automation override)$"),
    }


def _studio_intent(t: str) -> Intent | None:
    g = _studio()
    if m := g["rm_fx"].match(t):
        return Intent("remove", {"what": "plugin", "track": m.group("t").strip(), "fx": " ".join(m.group("w").split())})
    if g["rm_last"].match(t):
        return Intent("remove", {"what": "plugin"})
    for name in ("in_on", "in_for"):
        if m := g[name].match(t):
            a, b = int(m.group("a")), m.group("b")
            return Intent("set_input", {"track": m.group("t").strip(), "channel": a, "kind": "stereo" if b and int(b) == a + 1 else "mono"})
    if m := g["mon"].match(t):
        return Intent("set_input", {"track": m.group("t").strip(), "monitor": "on" if m.group("v") == "monitor" else "off"})
    if m := g["mon2"].match(t):
        return Intent("set_input", {"track": (m.group("t") or m.group("t2")).strip(), "monitor": m.group("o") or m.group("o2")})
    if g["rec_normal"].match(t):
        return Intent("record_mode", {"mode": "normal"})
    if g["rec_punch"].match(t):
        return Intent("record_mode", {"mode": "punch_time"})
    if g["rec_items"].match(t):
        return Intent("record_mode", {"mode": "punch_items"})
    if g["rec_loop"].match(t):
        return Intent("record_mode", {"mode": "loop"})
    if m := g["preroll"].match(t):
        return Intent("record_mode", {"pre_roll": (m.group("o") or m.group("o2")) == "on"})
    if m := g["countin"].match(t):
        o = m.group("o") or m.group("o2") or m.group("o3")
        return Intent("record_mode", {"count_in": o in ("on", "enable")})
    where = lambda m: {"track": m.group("t").strip()} if m.groupdict().get("t") else {}          # noqa: E731
    if m := g["take_step"].match(t):
        return Intent("take_action", {"action": "next" if m.group("d") == "next" else "previous", **where(m)})
    if m := g["take_del"].match(t):
        return Intent("take_action", {"action": "delete_active", **where(m)})
    if m := g["take_crop"].match(t):
        return Intent("take_action", {"action": "crop", **where(m)})
    for name in ("rg_add1", "rg_add2", "rg_add3"):
        if m := g[name].match(t):
            return Intent("manage_marker", {"action": "region_add", "position": _bar(m.group("a")), "end": _bar(m.group("b")), **({"name": m.group("n")} if m.group("n") else {})})
    if m := g["rg_mk"].match(t):
        n = m.group("n") or m.group("n2")
        return Intent("manage_marker", {"action": "region_from_markers", "position": m.group("a"), "end": m.group("b"), **({"name": n} if n else {})})
    if m := g["rg_sel"].match(t):
        return Intent("manage_marker", {"action": "region_from_items" if "items" in m.group("k") else "region_from_selection",
                                             **({"name": m.group("n") or m.group("n2")} if m.group("n") or m.group("n2") else {})})
    if m := g["rg_ren"].match(t):
        return Intent("manage_marker", {"action": "region_rename", "position": m.group("o"), "name": m.group("n")})
    if m := g["rg_del"].match(t):
        return Intent("manage_marker", {"action": "region_delete", "name": m.group("n")})
    if m := g["rg_go"].match(t):
        return Intent("manage_marker", {"action": "region_goto", "name": m.group("n")})
    if m := g["bpm"].match(t):
        return Intent("set_tempo", {"bpm": float(m.group("n")), **({"at": _bar(m.group("at"))} if m.group("at") else {})})
    if m := g["bpm_by"].match(t):
        return Intent("set_tempo", {"change_by": float(m.group("n")) * (1 if m.group("d") == "speed up" else -1)})
    if m := g["sig"].match(t):
        a, b, at = (m.group("a"), m.group("b"), m.group("at")) if m.group("a") else (m.group("a3"), m.group("b3"), m.group("at2"))
        return Intent("set_tempo", {"time_sig": f"{a}/{b}", **({"at": _bar(at)} if at else {})})
    if m := g["auto1"].match(t):
        return Intent("set_automation_mode", {"mode": m.group("m"), "track": m.group("t").strip()})
    if m := g["auto2"].match(t):
        return Intent("set_automation_mode", {"mode": m.group("m") or m.group("m2"), "track": (m.group("t") or m.group("t2")).strip()})
    if m := g["auto3"].match(t):
        return Intent("set_automation_mode", {"mode": "latch", "track": m.group("t").strip()})
    if g["auto_by"].match(t):
        return Intent("set_automation_mode", {"mode": "bypass"})
    if g["auto_norm"].match(t):
        return Intent("set_automation_mode", {"mode": "normal"})
    return None


def _delete_tracks_intent(t: str) -> Intent | None:
    if m := _studio()["rm_track"].match(t):
        who = m.group("t").strip()
        if _NOT_TRACK.search(who) or " on " in f" {who} " or not (m.group("k") or t.startswith("delete")):
            return None
        who = f"track {who}" if who.isdigit() else who
        return Intent("remove", {"what": "track", "track": who, **({"and_children": True} if m.group("c") else {})})
    return None


# ---------- batch 3 part C: items, master, cue mix, templates, freeze, level checks ----------
_UNIT_C = {"ms": "ms", "millisecond": "ms", "milliseconds": "ms", "s": "seconds", "sec": "seconds", "secs": "seconds", "second": "seconds",
           "seconds": "seconds", "sample": "samples", "samples": "samples", "beat": "beats", "beats": "beats", "bar": "bars", "bars": "bars"}
_UNIT_RX = r"(?:ms|milliseconds?|seconds?|secs?|samples?|beats?|bars?|s)"
_SELECTED = ("selected items", "the selected items", "selected", "these", "them", "these items", "the selection", "selection")


@functools.cache
def _project() -> dict:
    c = re.compile
    th = r"(?:the\s+|my\s+)?"
    n = r"(?P<n>\d+(?:\.\d+)?)"
    return {
        "nudge": c(rf"^(?:nudge|move|shift|push|pull)\s+{th}(?P<t>.+?)\s+(?:by\s+)?{n}\s*(?P<u>{_UNIT_RX})(?:\s+(?P<d>late|later|early|earlier|forward|forwards|back|backward|backwards|ahead))?$"),
        "fades": c(rf"^(?:add|set|put)\s+{n}\s*(?P<u>ms|milliseconds?|s|seconds?)\s+fades?(?:\s+(?:on|to|for)\s+{th}(?P<t>.+))?$"),
        "fade_dir": c(rf"^fade\s+(?P<d>in|out)\s+{th}(?P<t>.+?)\s+(?:over|by|for)\s+{n}\s*(?P<u>ms|milliseconds?|s|seconds?)$"),
        "xfade": c(rf"^crossfade\s+(?:{th}(?P<t>.+))$"),
        "m_move": c(rf"^(?:turn\s+)?{th}master\s+(?P<d>up|down)(?:\s+(?:by\s+)?{n}\s*db|\s+(?P<s>a bit|a little|slightly|a lot))?$"),
        "m_set": c(rf"^(?:set|put|make)\s+{th}master\s+(?:volume\s+)?to\s+(?P<n>-?\d+(?:\.\d+)?)\s*(?:db)?$"),
        "m_mute": c(rf"^(?P<v>mute|unmute)\s+{th}master$"),
        "m_read": c(rf"^(?:what(?:'s| is)\s+{th}master(?:\s+volume)?|how loud is {th}master fader|{th}master volume)$"),
        "cue": c(rf"^(?:make|create|build)\s+(?:a\s+)?(?:headphone|cue)\s+mix\s+(?:(?:called|named)\s+|for\s+{th})(?P<n>.+?)\s+from\s+{th}(?P<s>.+?)(?:\s+(?:out of|on|to)\s+(?:output\s+)?(?:pair|outputs?)\s+(?P<o>\d+))?$"),
        "tpl_list": c(r"^(?:what templates do i have|list (?:the |my )?templates)$"),
        "tpl_proj": c(rf"^(?:new project|open|start)\s+(?:a\s+)?(?:new\s+)?(?:project\s+)?(?:from|using|with)\s+{th}(?P<n>.+?)\s+(?:project\s+)?template$"),
        "tpl_track": c(rf"^(?:insert|add|load)\s+{th}(?P<n>.+?)\s+track\s+template$"),
        "tab": c(r"^(?P<d>next|previous|prev)\s+(?:project\s+)?tab$|^switch\s+to\s+(?:the\s+)?other\s+project$|^switch\s+to\s+(?:project\s+)?tab\s+(?P<i>\d+)$"),
        "freeze": c(rf"^(?P<v>freeze|unfreeze)\s+{th}(?P<t>.+)$"),
        "print": c(rf"^(?:print|bake)\s+{th}(?:effects|fx|plugins)\s+(?:on|of|for)\s+{th}(?P<t>.+)$"),
        "fz_status": c(r"^(?:is the freeze done|how is the freeze(?: going)?|is it frozen yet)$"),
        "clip": c(r"^(?:is anything clipping|any clipping|check for clipping|are any tracks clipping)$"),
        "peaks": c(r"^(?:check the levels?|which tracks are (?:the )?loudest|what(?:'s| is) the loudest track)$"),
        "silent": c(r"^(?:any silent tracks|are there (?:any )?silent tracks|which tracks are silent)$"),
        "loud": c(rf"^how loud is\s+{th}(?P<t>.+?)(?:\s+track)?$"),
        "m_peak": c(r"^(?:check the master peak|how loud is the mix|what(?:'s| is) the mix peak)$"),
    }


def _ms(m) -> float:
    return float(m.group("n")) * (1000 if m.group("u").startswith("s") and not m.group("u").startswith("ms") else 1)


def _project_intent(t: str) -> Intent | None:
    g = _project()
    if m := g["nudge"].match(t):
        who = m.group("t").strip()
        later = (m.group("d") or "later") in ("late", "later", "forward", "forwards", "ahead")
        return Intent("edit_items", {"action": "nudge", "amount": float(m.group("n")), "unit": _UNIT_C[m.group("u")],
                                     "direction": "later" if later else "earlier", **({} if who in _SELECTED else {"track": who})})
    if m := g["fades"].match(t):
        who = (m.group("t") or "").strip()
        return Intent("edit_items", {"action": "fade", "fade_in_ms": _ms(m), "fade_out_ms": _ms(m), **({} if not who or who in _SELECTED else {"track": who})})
    if m := g["fade_dir"].match(t):
        return Intent("edit_items", {"action": "fade", "fade_in_ms" if m.group("d") == "in" else "fade_out_ms": _ms(m), "track": m.group("t").strip()})
    if m := g["xfade"].match(t):
        who = m.group("t").strip()
        return Intent("edit_items", {"action": "crossfade", **({} if who in _SELECTED or who in ("overlapping items", "the overlapping items") else {"track": who})})
    if m := g["m_move"].match(t):
        d = float(m.group("n")) if m.group("n") else {"a lot": 3.0}.get(m.group("s") or "", 1.0)
        return Intent("master_control", {"action": "change", "db": d if m.group("d") == "up" else -d})
    if m := g["m_set"].match(t):
        return Intent("master_control", {"action": "volume", "db": float(m.group("n"))})
    if m := g["m_mute"].match(t):
        return Intent("master_control", {"action": m.group("v")})
    if g["m_read"].match(t):
        return Intent("master_control", {"action": "read"})
    if m := g["cue"].match(t):
        return Intent("create_cue_mix", {"name": m.group("n").strip(), "sources": m.group("s").strip(), **({"hardware_out": int(m.group("o"))} if m.group("o") else {})})
    if g["tpl_list"].match(t):
        return Intent("use_template", {"kind": "list"})
    if m := g["tpl_proj"].match(t):
        return Intent("use_template", {"kind": "project_template", "name": m.group("n").strip()})
    if m := g["tpl_track"].match(t):
        return Intent("use_template", {"kind": "track_template", "name": m.group("n").strip()})
    if m := g["tab"].match(t):
        if m.group("i"):
            return Intent("use_template", {"kind": "tab", "name": m.group("i")})
        return Intent("use_template", {"kind": "previous_tab" if (m.group("d") or "").startswith("prev") else "next_tab"})
    if g["fz_status"].match(t):
        return Intent("freeze_tracks", {"mode": "status"})
    if m := g["print"].match(t):
        return Intent("freeze_tracks", {"mode": "print_fx", "track": m.group("t").strip()})
    if m := g["freeze"].match(t):
        return Intent("freeze_tracks", {"mode": "stereo" if m.group("v") == "freeze" else "unfreeze", "track": m.group("t").strip()})
    if g["clip"].match(t):
        return Intent("check_levels", {"what": "clipping"})
    if g["peaks"].match(t):
        return Intent("check_levels", {"what": "peaks"})
    if g["silent"].match(t):
        return Intent("check_levels", {"what": "silence"})
    if g["m_peak"].match(t):
        return Intent("check_levels", {"what": "master"})
    if m := g["loud"].match(t):
        who = m.group("t").strip()
        return Intent("check_levels", {"what": "master"}) if who in ("the mix", "mix") else Intent("check_levels", {"what": "loudness", "track": who})
    return None


_studio()
_project()
_plug()                  # compile the grammar at import: a first spoken command must not pay for it


_FILTERISH = re.compile(r"\b(?:pass|cut|hpf|lpf)\b")


def route(text: str) -> Intent | None:
    t = _FILLER.sub("", text.strip().lower()).strip()
    if not t:
        return None
    if t in TRANSPORT:
        return Intent("transport_control", {"action": TRANSPORT[t]})
    if t in EDITS:
        return Intent("edit_action", {"action": EDITS[t]})
    if is_yes(t):
        return Intent("confirm_pending", {"answer": "yes"})
    if t in NO:
        return Intent("confirm_pending", {"answer": "no"})
    if m := _LOUDER.match(t):
        d = _SIZE.get(m.group(1) or "", 1.0) * (1 if m.group(2) in ("louder", "up") else -1)
        return Intent("adjust_volume_db", {"targets": "it", "delta_db": d})
    if m := _MORE.match(t):
        return Intent("repeat_last", {"direction": "less" if m.group(1) == "less" else "more"})
    if _DISARM_ALL.match(t):
        return Intent("record_arm", {"targets": "all", "armed": False})
    if m := _MARKER_ADD.match(t):
        return Intent("manage_marker", {"action": "add", **({"name": m.group(1)} if m.group(1) else {})})
    if m := _MARKER_GO.match(t):
        return Intent("manage_marker", {"action": "goto", "name": m.group(1)})
    if m := _MARKER_STEP.match(t):
        return Intent("manage_marker", {"action": "next" if m.group(1) == "next" else "prev"})
    if m := _METRO.match(t):
        return Intent("set_metronome", {"state": m.group(1) or m.group(2)})
    if _METRO_TOGGLE.match(t):
        return Intent("set_metronome", {"state": "toggle"})
    if _FILTERISH.search(t) and (filt := _filter_intent(t)):         # high/low pass phrases first: they are the common ones and the cheapest to rule in
        return filt
    if intent := _studio_intent(t) or _project_intent(t) or _plugin_intent(t):
        return intent
    if m := _AUTO_VOL.match(t):
        who = (m.group(1) or m.group(4) or "").strip()
        if who:
            return Intent("adjust_volume_db", {"targets": who, "delta_db": float(m.group(3)) * (1 if m.group(2) == "up" else -1), "move_automation": True})
    if m := _VOL.match(t):
        d = float(m.group(3)) * (1 if m.group(2) == "up" else -1)
        return Intent("adjust_volume_db", {"targets": m.group(1), "delta_db": d})
    if m := _CLEAR_ALL.match(t):
        return Intent("clear_states", {"kind": "solo" if "solo" in (m.group(1) or m.group(2)) else "mute"})
    if _TEMPO.match(t):
        return Intent("get_tempo", {})
    if _MARKERS.match(t):
        return Intent("list_markers", {})
    if _CLEAR_LOOP.match(t):
        return Intent("clear_loop", {})
    if (m := _LOOP.match(t)) and all(spoken_numbers(g).isdigit() for g in m.groups()):
        return Intent("set_loop", {"start": spoken_numbers(m.group(1)), "end": spoken_numbers(m.group(2))})
    if (m := _GOTO_BAR.match(t)) and spoken_numbers(m.group(1)).isdigit():
        return Intent("goto", {"position": spoken_numbers(m.group(1))})
    if (m := _GOTO_REL.match(t)) and spoken_numbers(m.group(2)).isdigit():
        return Intent("goto", {"relative_bars": float(spoken_numbers(m.group(2))) * (-1 if m.group(1) == "back" else 1)})
    if m := _RENAME.match(t):
        return Intent("rename_track", {"track": m.group(1).strip(), "new_name": m.group(2).strip()})
    if m := _NEW_TRACK.match(t):
        return Intent("create_track", {"name": m.group(1).strip()})
    if m := _PHASE.match(t):
        return Intent("set_track_phase_width", {"track": m.group(1).strip(), "invert_phase": True})
    if filt := _filter_intent(t):
        return filt
    if dele := _delete_tracks_intent(t):
        return dele
    if m := _BYPASS.match(t):
        return Intent("fx_enable", {"track": m.group(3).strip(), "fx": m.group(2).strip(), "enabled": m.group(1) != "bypass"})
    if m := _SIDECHAIN.match(t):
        return Intent("setup_sidechain", {"trigger": m.group(2).strip(), "target": m.group(1).strip(), **({"comp": m.group(3).strip()} if m.group(3) else {})})
    if m := _WHICH_INPUT.match(t):
        return Intent("where_is_input", {"track": m.group(1).strip()})
    if m := _MIC_MOVED.match(t):
        who = m.group(1).strip()
        return Intent("align_mics", {"action": "check", **({"mics": who} if who and who not in ("a", "any", "the") else {})})
    if m := _PRESET_STEP.match(t):
        return Intent("browse_presets", {"action": "next" if m.group(1) == "next" else "previous"})
    if (m := _PRESET_SET.match(t)) and spoken_numbers(m.group(1)).isdigit():
        return Intent("browse_presets", {"action": "set", "query": spoken_numbers(m.group(1))})
    if _PRESET_FAV.match(t):
        return Intent("browse_presets", {"action": "favorite"})
    if m := _STATE.match(t):
        target = m.group(2).strip()
        # keep "track 3" explicit so the matcher reads it as an index
        if re.fullmatch(r"\d+", target):
            target = f"track {target}"
        return Intent("set_track_state", {"track": target, "state": m.group(1)})
    return None
