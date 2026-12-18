"""Regex grammar for the commands that need no LLM. Input is normalized text (stt.normalize). Target < 5 ms."""
from __future__ import annotations

import re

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
_FILT_SET = re.compile(rf"^(?:set|move|put|bring|change|turn)\s+(?:the\s+|my\s+)?{_FW}\s+to\s+(?P<h>\d+(?:\.\d+)?)\s*(?:hz)?(?:\s+{_FON}\s+{_T}(?P<t>.+))?$")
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
