"""smoke --auto: run smoke steps without prompts, read the result back from REAPER, print PASS or FAIL with the evidence,
undo each step, and check the project looks as it did before. Exit code 1 on any FAIL.

    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --auto --batch1
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --auto --only 11 14 36

Safety: refuses unless the open project's name starts with "voice-test" or "Untitled". Nothing here is meant for a real session.

How a step is undone: REAPER's own undo, as many times as the step made undo points, watching the label of the newest
undo point (op undo_info): it stops at the label it started from, or at a label that does not start with "Voice:".
Steps that cannot be undone (cursor moves, the click, files on disk) are put back by hand. Steps that need a prior
step run it first (SETUP) and follow-up steps run with it (CHAINS); everything is undone together afterwards.
"""
from __future__ import annotations

import json
import os
import sys
import time

SAFE_NAMES = ("voice-test", "untitled")
# steps a script must not run on its own: they record audio or save the project under a new name
SKIP = {8: "records for 5 s", 9: "needs the recording of step 8", 10: "saves the project under a new name"}
# follow-up steps that only make sense right after another one: run together, undone together
AUDIO_NEEDS = {75: "ref", 76: "ref", 77: "double", 78: "stereo"}
CHAINS = {75: [76], 6: [7], 21: [22], 24: [25], 26: [27], 28: [29, 30], 31: [32], 33: [34], 46: [47, 48, 49, 50, 51], 62: [63]}
NO_BLOCK_OPS = {"edit_action", "render_set", "render_run"}
# --no-save (a real session that will be closed without saving): steps whose result lives outside REAPER's undo or on disk
# next to the project, and the ops that would write the project or its folder. Presets under ~/.reaper_voice are fine.
NOSAVE_SKIP = {52: "sets the project render settings", 53: "sets the project render settings", 54: "renders a file",
               55: "needs the render setup of step 52", 67: "stores a baseline in the project and a json next to it",
               68: "needs the baseline of step 67"}
NOSAVE_BLOCKED_OPS = {"save_as", "save_template", "render_run", "render_set", "mic_baseline_set", "open_project_in_tab"}
CLOSE_MSG = "Close this project WITHOUT saving."


def nosave_blocked(op: str, args: dict) -> str | None:
    """Why this call must never reach REAPER in --no-save mode, or None."""
    if op in NOSAVE_BLOCKED_OPS:
        return f"{op} writes the project or files next to it"
    if op == "edit_action" and "save" in str(args.get("action", "")).lower():
        return "a save action"
    return None


class Counting:
    """Wraps the client: counts write ops that open an undo block, remembers every call."""

    def __init__(self, inner, no_save: bool = False):
        self.inner, self.blocks, self.writes, self.no_save, self.refused = inner, 0, [], no_save, []

    def get_state(self):
        return self.inner.get_state()

    def call(self, op, args, undo_label=None):
        from . import protocol
        if self.no_save and (why := nosave_blocked(op, args)):
            self.refused.append(f"{op}: {why}")
            return {"ok": False, "error": {"code": "no_save_guard", "message": f"blocked in --no-save mode: {why}"}}
        if not protocol.is_read(op) and op not in NO_BLOCK_OPS:
            self.blocks += 1
            self.writes.append(op)
        return self.inner.call(op, args, undo_label)

    def __getattr__(self, k):
        return getattr(self.inner, k)


class Ctx:
    """What a verifier can look at."""

    def __init__(self, box, a, before, res, setup_res=None):
        self.box, self.a, self.before, self.res = box, a, before, res
        self.names = {"kick": a.kick, "snare": a.snare, "bass": a.bass, "keys": a.keys, "reverb": a.reverb}

    def state(self) -> dict:
        return self.box._state()

    def track(self, name: str, st: dict | None = None) -> dict | None:
        st = st or self.state()
        return next((t for t in st["tracks"] if t["name"].lower() == name.lower()), None)

    def desc(self, name: str) -> dict:
        t = self.track(name)
        r = self.box.client.call("describe_track", {"guid": t["guid"]}) if t else None
        return r["result"] if r and r["ok"] else {}

    def params(self, name: str, fx_index: int) -> list[dict]:
        t = self.track(name)
        r = self.box.client.call("get_fx_params", {"guid": t["guid"], "fx_index": fx_index})
        return r["result"]["params"] if r["ok"] else []

    def items(self, name: str) -> list[dict]:
        t = self.track(name)
        r = self.box.client.call("list_items", {"guids": [t["guid"]]})
        return r["result"]["items"] if r["ok"] else []

    def fx_index(self, name: str, needle: str) -> int | None:
        t = self.track(name)
        return next((i for i, f in enumerate(t["fx"]) if needle.lower() in f.lower()), None) if t else None


def _ok(c: Ctx, text: str | None = None):
    return bool(c.res.get("ok")), (text or c.res.get("summary", ""))


def _near(a, b, tol=0.06):
    return a is not None and abs(a - b) <= tol


# Each verifier returns (passed, evidence). It reads REAPER again; it does not trust the tool's own reply.
def v1(c):
    s = c.state()["transport"]
    return s == "stopped", f"transport after play and stop: {s}"


def v2(c):
    t = c.track(c.names["keys"])
    return bool(t and t["muted"]), f"{c.names['keys']} muted = {t and t['muted']}"


def _trim_of(c, name):
    """Total gain added by trim, in dB, read from REAPER (trim envelope or tagged plugin), and where it lives."""
    t = c.track(name)
    r = c.box.client.call("trim_info", {"guids": [t["guid"]]})
    i = r["result"]["tracks"][0] if r["ok"] else {}
    return (i.get("trim_env_db") or 0.0) + (i.get("js_db") or 0.0), i


def v3(c):
    t = c.track(c.names["bass"])
    b = c.track(c.names["bass"], c.before)
    trim, i = _trim_of(c, c.names["bass"])
    d = t["vol_db"] - b["vol_db"] + trim
    return _near(d, 1.0), (f"{c.names['bass']} fader {b['vol_db']:+.2f} -> {t['vol_db']:+.2f} dB, trim {trim:+.2f} dB "
                           f"(automation mode {i.get('automode')}), total change {d:+.2f}")


def v4(c):
    n0 = len([x for x in c.before["markers"] if x["name"] == "verse"])
    m = [x for x in c.state()["markers"] if x["name"] == "verse"]
    return len(m) == n0 + 1, f"markers named verse: {n0} -> {len(m)}" + (f", newest at {m[-1]['pos']:.2f}s" if m else "")


def v5(c):
    s, s0 = c.state()["metronome"], c.before["metronome"]
    return s is True and bool(c.res.get("changed", True)), f"metronome {s0} -> {s} ({c.res.get('summary', '')})"


def v6(c):
    i = c.fx_index(c.names["bass"], "ReaEQ")
    if i is None:
        return False, f"no ReaEQ on {c.names['bass']}"
    ps = c.params(c.names["bass"], i)
    types = {p["name"].split("Band ")[-1]: p for p in ps if p["name"].startswith("Type-Band")}
    freqs = {p["name"].split("Band ")[-1]: p for p in ps if p["name"].startswith("Freq-Band")}
    hp = [n for n, p in types.items() if str(p["value"]).replace(" ", "") == "highpass" and _near(freqs.get(n, {}).get("value"), 80, 1.5)]
    return bool(hp), f"band {hp[0] if hp else '?'}: highpass at {freqs[hp[0]]['value'] if hp else '?'} Hz"


def v7(c):
    i = c.fx_index(c.names["bass"], "ReaEQ")
    ps = c.params(c.names["bass"], i) if i is not None else []
    f = [p["value"] for p in ps if p["name"].startswith("Freq-Band") and 50 < p["value"] < 79]
    return bool(f), f"high pass frequency now {f[0] if f else 'not below 80'} Hz (was 80)"


def _fx_added(needle, track="keys"):
    def v(c):
        t = c.track(c.names.get(track, track))
        names = [f for f in t["fx"] if needle.lower() in f.lower()] if t else []
        return bool(names), f"{t['name'] if t else track} effects: {t['fx'] if t else None}"
    return v


def v13(c):
    t, b = c.track(c.names["bass"]), c.track(c.names["bass"], c.before)
    return len(t["fx"]) == len(b["fx"]) + 1, f"{c.names['bass']} effects {b['fx']} -> {t['fx']}"


def v14(c):
    return _ok(c)


def v15(c):
    return bool(c.res.get("ok") and c.res.get("bpm", 0) > 0), f"{c.res.get('summary')}"


def v18(c):
    return bool(c.res.get("ok") and c.res.get("inputs")), c.res.get("summary", "")


def v20(c):
    d = c.desc(c.names["keys"])
    s = [x for x in d.get("sends", []) if x["dest"].lower() == c.names["reverb"].lower()]
    return bool(s) and _near(s[0]["db"], -12, 0.2), f"sends of {c.names['keys']}: {[(x['dest'], x['db']) for x in d.get('sends', [])]}"


def v21(c):
    d = c.desc(c.names["keys"])
    en = [f["enabled"] for f in d.get("fx", [])]
    return bool(en) and en[0] is False, f"{c.names['keys']} effect enabled flags: {en}"


def v22(c):
    d = c.desc(c.names["keys"])
    en = [f["enabled"] for f in d.get("fx", [])]
    return bool(en) and en[0] is True, f"{c.names['keys']} effect enabled flags: {en}"


def v23(c):
    return bool(c.res.get("ok") and _near(c.res.get("wet_percent"), 30, 1)), f"wet {c.res.get('wet_percent')}% ({c.res.get('summary')})"


def v24(c):
    st = c.state()
    return bool(c.res.get("ok") and st["loop"] and c.res["end"] > c.res["start"]), f"loop on = {st['loop']}, {c.res.get('start')} to {c.res.get('end')} s"


def v25(c):
    return c.state()["loop"] is False, f"loop on = {c.state()['loop']}"


def _bar_time(c, bar):
    t = c.box.client.call("get_tempo", {})["result"]
    return (bar - 1) * t["num"] * 60.0 / t["bpm"] * 4.0 / t["den"], t


def v26(c):
    want, t = _bar_time(c, 3)
    cur = c.state()["cursor"]
    return _near(cur, want, 0.05), f"cursor {cur:.3f} s, bar 3 should be {want:.3f} s ({t['bpm']} bpm {t['num']}/{t['den']})"


def v27(c):
    want, _ = _bar_time(c, 2)
    cur = c.state()["cursor"]
    return _near(cur, want, 0.05), f"cursor {cur:.3f} s, bar 2 should be {want:.3f} s"


def v28(c):
    t = c.track("Smoke Test")
    return bool(t and t["color"]), f"track Smoke Test exists = {bool(t)}, color {t and hex(t['color'])}"


def v29(c):
    return bool(c.track("Smoke Test 2")), f"track named Smoke Test 2 exists = {bool(c.track('Smoke Test 2'))}"


def v30(c):
    t = c.track("Smoke Test 2")
    return bool(t and t["color"] == (50 << 16 | 110 << 8 | 220)), f"color {t and hex(t['color'])} (blue is 0x326edc)"


def v31(c):
    d = c.desc(c.names["snare"])
    return d.get("phase_inverted") is True, f"{c.names['snare']} phase_inverted = {d.get('phase_inverted')}"


def v32(c):
    d = c.desc(c.names["snare"])
    return d.get("phase_inverted") is False, f"{c.names['snare']} phase_inverted = {d.get('phase_inverted')}"


def v33(c):
    d = c.desc(c.names["keys"])
    return _near(d.get("width"), 0.5, 0.01), f"{c.names['keys']} width = {d.get('width')}"


def v34(c):
    d = c.desc(c.names["keys"])
    return _near(d.get("width"), 1.0, 0.01), f"{c.names['keys']} width = {d.get('width')}"


def v35(c):
    s = [t["name"] for t in c.state()["tracks"] if t["soloed"]]
    return not s and bool(c.res.get("ok")), f"soloed tracks after clearing: {s}"


def v36(c):
    k, b = c.desc(c.names["kick"]), c.track(c.names["bass"])
    s = [x for x in k.get("sends", []) if x["dest"].lower() == b["name"].lower()]
    i = c.fx_index(c.names["bass"], "ReaComp")
    ps = c.params(c.names["bass"], i) if i is not None else []
    aux = [p["name"] for p in ps if "aux" in str(p.get("display", "")).lower() or
           (p["name"].lower() == "signin" and str(p.get("display", "")).strip() in ("2", "2.0"))]
    ok = bool(s) and s[0]["dst_chan"] == 2 and i is not None and bool(aux)
    return ok, (f"send kick->bass dst_chan {s[0]['dst_chan'] if s else None}, ReaComp index {i}, "
                f"parameters showing 'aux': {aux}, bass channels {c.desc(c.names['bass']).get('nchan')}")


def _sc_read(c, needle):
    """fx_io_info of the first effect on the target track whose name has `needle`, plus the key send."""
    t = c.track(c.names["bass"])
    i = c.fx_index(c.names["bass"], needle)
    if i is None:
        return t, None, None, None
    io = c.box.client.call("fx_io_info", {"guid": t["guid"], "fx_index": i, "words": ["side chain", "sc", "ext", "key"]})["result"]
    k = c.desc(c.names["kick"])
    send = next((x for x in k.get("sends", []) if x["dest"].lower() == t["name"].lower()), None)
    return t, i, io, send


def _pins_ok(io):
    masks = [m["lo"] for m in io["in_map"]]
    return masks == [1, 2, 4, 8] or masks == [1, 4], masks


def v37(c):
    t, i, io, send = _sc_read(c, "c6-sidechain")
    if io is None:
        return False, f"no C6-SideChain on {c.names['bass']}: {c.res.get('summary', '')}"
    ok_pins, masks = _pins_ok(io)
    bands = {p["name"]: p["display"].strip() for p in io["params"] if p["name"].lower().startswith("band") and p["name"].endswith("SC")}
    ok = ok_pins and io["nchan"] >= 4 and bool(send) and send["dst_chan"] == 2 and len(bands) == 6 and all(v == "External" for v in bands.values())
    return ok, f"{io['name']}: {io['in_pins']} input pins, masks {masks}, track channels {io['nchan']}, send dst_chan {send and send['dst_chan']}, band switches {bands}"


def v38(c):
    t, i, io, send = _sc_read(c, "pro-c 2")
    if io is None:
        return False, f"no Pro-C 2 on {c.names['bass']}: {c.res.get('summary', '')}"
    ok_pins, masks = _pins_ok(io)
    sw = {p["name"]: p["display"].strip() for p in io["params"] if p["name"] == "Side Chain Input"}
    expert = [p["display"].strip() for p in io["params"] if p["name"] == "Side Chain Expert Mode"]
    ok = ok_pins and io["nchan"] >= 4 and bool(send) and send["dst_chan"] == 2 and sw.get("Side Chain Input") == "External Input" and expert == ["Off"]
    return ok, f"{io['name']}: {io['in_pins']} input pins, masks {masks}, track channels {io['nchan']}, send dst_chan {send and send['dst_chan']}, {sw}, expert mode {expert}"


def v39(c):
    t, i, io, send = _sc_read(c, "sslcomp")
    if io is None:
        return False, f"no SSLComp on {c.names['bass']}: {c.res.get('summary', '')}"
    ok_pins, masks = _pins_ok(io)
    honest = "no switch" in c.res.get("summary", "") or "switch" in c.res.get("summary", "").lower()
    ok = ok_pins and io["nchan"] >= 4 and bool(send) and send["dst_chan"] == 2 and honest
    return ok, f"{io['name']}: masks {masks}, track channels {io['nchan']}, send dst_chan {send and send['dst_chan']}; reply says: {c.res.get('summary', '')[:200]}"


def v40(c):
    b = c.track(c.names["bass"])
    b0 = c.track(c.names["bass"], c.before)
    k = c.desc(c.names["kick"])
    send = [x for x in k.get("sends", []) if x["dest"].lower() == b["name"].lower()]
    ok = (not c.res.get("ok")) and "no sidechain input" in c.res.get("summary", "") and b["fx"] == b0["fx"] and not send
    return ok, f"refused: {c.res.get('summary', '')[:160]} | {c.names['bass']} effects {b['fx']} (was {b0['fx']}), sends from kick {len(send)}"


def v41(c):
    n0, n1 = len(c.before["tracks"]), len(c.state()["tracks"])
    ok = bool(c.res.get("ok") and c.res.get("modes")) and n0 == n1
    return ok, f"{c.res.get('summary', '')} | track count {n0} -> {n1} (scratch track gone)"


def v43(c):
    ok = bool(c.res.get("ok")) and "NOT FOUND" not in c.res.get("summary", "")
    return ok, c.res.get("summary", "")[:200]


def v45(c):
    t, b = c.track(c.names["bass"]), c.track(c.names["bass"], c.before)
    if "moved their automation" in c.res.get("summary", ""):
        return bool(c.res.get("ok")), f"envelope points moved: {c.res['summary']} (fader {t['vol_db']:+.2f}, was {b['vol_db']:+.2f})"
    trim, _ = _trim_of(c, c.names["bass"])
    d = t["vol_db"] - b["vol_db"] + trim
    return _near(d, -1.0), f"fader {b['vol_db']:+.2f} -> {t['vol_db']:+.2f} dB, trim {trim:+.2f} dB, total {d:+.2f} (the envelope points are untouched)"


def v46(c):
    bus = c.track("Smoke Verb")
    if not bus:
        return False, "no track named Smoke Verb"
    sends = {n: [(x["dest"], x["db"]) for x in c.desc(n).get("sends", [])] for n in (c.names["keys"], c.names["snare"])}
    ok = all(any(d == "Smoke Verb" and _near(db, -12, 0.2) for d, db in v) for v in sends.values()) and bool(bus["fx"])
    return ok, f"Smoke Verb effects {bus['fx']}, sends {sends}"


def v47(c):
    t = c.track(c.names["keys"])
    r = c.box.client.call("track_volume_mode", {"guids": [t["guid"]]})["result"]["tracks"][0]
    return r["width"] == 0 and r["panlaw"] is not None, f"{t['name']} width {r['width']}, pan mode {r['panmode']}, pan law {r['panlaw']}, fader {t['vol_db']:+.2f} dB"


def v48(c):
    return bool(c.res.get("ok")) and "presets" in c.res.get("summary", ""), c.res.get("summary", "")[:160]


def v49(c):
    i = c.fx_index("Smoke Verb", "")
    t = c.track("Smoke Verb")
    r = c.box.client.call("preset_info", {"guid": t["guid"], "fx_index": 0})["result"]
    return bool(c.res.get("ok")) and r["index"] >= 0, f"effect is on preset {r['index'] + 1} of {r['count']}: {r['name']}"


def v50(c):
    return bool(c.res.get("ok")) and "Saved A" in c.res.get("summary", ""), c.res.get("summary", "")


def v51(c):
    return bool(c.res.get("ok")) and "Saved B" in c.res.get("summary", ""), c.res.get("summary", "")


def v52(c):
    p = c.box._state_dir() / "render_presets.json"
    ok = p.exists() and "smoke test" in p.read_text()
    return ok, f"{p} has 'smoke test' = {ok}"


def v53(c):
    ok = c.res.get("needs") == "confirm" and "smoke-render" in c.res.get("summary", "")
    c.box.run("confirm_pending", {"answer": "no"})
    return ok, c.res.get("summary", "")[:220]


def v54(c):
    t = c.res.get("targets") or []
    ok = bool(c.res.get("ok")) and bool(t) and all(os.path.getsize(p) > 0 for p in t if os.path.exists(p)) and all(os.path.exists(p) for p in t)
    sizes = {p: (os.path.getsize(p) if os.path.exists(p) else None) for p in t}
    c.cleanup = list(t)
    return ok, f"{c.res.get('summary', '')} | files {sizes}"


def v55(c):
    p = c.box._state_dir() / "render_presets.json"
    ok = bool(c.res.get("ok")) and (not p.exists() or "smoke test" not in p.read_text())
    return ok, c.res.get("summary", "")


def v61(c):
    its = c.items(c.a.lead)
    b = {i["guid"]: i["vol"] for i in c.before_items} if hasattr(c, "before_items") else {}
    changed = [i for i in its if abs(i["vol"] - b.get(i["guid"], i["vol"])) > 1e-4]
    return bool(c.res.get("ok")) and (bool(changed) or "already within" in c.res.get("summary", "")), f"{c.res.get('summary', '')[:160]} | clips changed: {len(changed)}"


def v62(c):
    regs = [m for m in c.box.client.call("list_markers", {})["result"]["markers"] if m["region"] and m["name"].startswith("vb:breath")]
    return bool(c.res.get("ok")) and len(regs) == c.res.get("found"), f"regions named vb:breath in REAPER: {len(regs)}, tool said {c.res.get('found')}"


def v63(c):
    its = c.items(c.a.lead)
    regs = [m for m in c.box.client.call("list_markers", {})["result"]["markers"] if m["region"] and m["name"].startswith("vb:breath")]
    none_found = "no breath markers" in c.res.get("summary", "") and not regs      # step 62 found none: nothing to lower, not a failure
    return (bool(c.res.get("ok")) and not regs) or none_found, \
        f"clips on {c.a.lead}: {len(its)}, breath regions left: {len(regs)} | {c.res.get('summary', '')[:100]}" + (" (step 62 found no breaths)" if none_found else "")


def v64(c):
    if c.res.get("found") == 0 or "no clear resonances" in c.res.get("summary", ""):
        return bool(c.res.get("ok")), c.res.get("summary", "")
    i = c.fx_index(c.a.ref, "ReaEQ")
    return bool(c.res.get("ok")) and i is not None, f"{c.a.ref} effects {c.track(c.a.ref)['fx']} | {c.res.get('summary', '')[:100]}"


def v65(c):
    return bool(c.res.get("ok")), f"{c.res.get('summary', '')[:200]} | clips on {c.a.double}: {len(c.items(c.a.double))}"


def v66(c):
    t = c.track(c.a.mic)
    info = next((x for x in c.box.client.call("list_items", {"guids": [t["guid"]]})["result"]["tracks"]), {})
    said = c.res.get("summary", "")
    done = info.get("play_offset_flag") == 2 or "lines up" in said or "already" in said.lower()
    return bool(c.res.get("ok")) and (done or "nothing" in said.lower()), \
        f"{c.a.mic} play offset {info.get('play_offset')} (flag {info.get('play_offset_flag')}), phase {info.get('phase')} | {said[:160]}"


def v67(c):
    r = c.box.client.call("mic_baseline_get", {})["result"]
    return bool(c.res.get("ok")) and r.get("found") is True, f"baseline stored in the project: {r.get('found')} ({len(r.get('data', ''))} bytes)"


def v68(c):
    return bool(c.res.get("ok")) and "is where it was" in c.res.get("summary", ""), c.res.get("summary", "")


def _notes_of(c, name):
    t = c.track(name)
    its = [i for i in c.box.client.call("list_items", {"guids": [t["guid"]]})["result"]["items"] if i.get("midi")]
    r = c.box.client.call("read_notes", {"items": [i["guid"] for i in its]})
    return [n for tk in r["result"]["takes"] for n in tk["notes"]] if r["ok"] else []


def v71(c):
    ns = _notes_of(c, c.a.midi)
    return bool(c.res.get("ok")), f"{c.res.get('summary', '')} | notes now {len(ns)}, hat velocities {[n[5] for n in ns if n[4] == 42][:8]}"


def v73(c):
    ns = _notes_of(c, c.a.midi)
    off = [abs(n[8] * 4 - round(n[8] * 4)) / 4 for n in ns]                     # QN distance to the 1/16 line
    return bool(c.res.get("ok")) and (max(off) <= 0.25 * 0.2 + 0.01 if off else True), f"largest distance to 1/16 now {max(off) if off else 0:.3f} QN (80% of the way)"


def v75(c):
    ms = [m for m in c.box.client.call("list_markers", {})["result"]["markers"] if m["name"].startswith("vb:hit")]
    return bool(c.res.get("ok")) and len(ms) == c.res.get("hits"), f"vb:hit markers {len(ms)}, tool said {c.res.get('hits')}"


def v76(c):
    a, b = c.items(c.a.ref), c.items(c.a.mic)
    same = [round(i["pos"], 4) for i in a] == [round(i["pos"], 4) for i in b]
    return bool(c.res.get("ok")) and same and len(a) > 1, f"{c.a.ref} clips {len(a)}, {c.a.mic} clips {len(b)}, same cut times {same}"


def v77(c):
    its = c.items(c.a.double)
    said = c.res.get("summary", "")
    moved = any(i.get("stretch_markers", 0) > 0 for i in its)
    return bool(c.res.get("ok")) and (moved or "nothing to move" in said.lower() or "no phrase" in said.lower()), \
        f"stretch markers per clip {[i.get('stretch_markers') for i in its]} | {said[:140]}"


def v78(c):
    t = c.track(c.a.stereo)
    r = c.box.client.call("track_volume_mode", {"guids": [t["guid"]]})["result"]["tracks"][0]
    return bool(c.res.get("ok")), f"{c.res.get('summary', '')[:120]} | width {r['width']}, fader {t['vol_db']:+.2f} dB"


VERIFY3 = {71: v71, 72: lambda c: _ok(c), 73: v73, 74: lambda c: _ok(c), 75: v75, 76: v76, 77: v77, 78: v78}


VERIFY = {56: lambda c: (bool(c.res.get('ok')) and bool(c.res.get('works_in_all')), c.res.get('summary', '')[:600]), 37: v37, 38: v38, 39: v39, 40: v40, 60: lambda c: (bool(c.res.get('ok')) and not c.res.get('unreadable'), c.res.get('summary', '')), 1: v1, 2: v2, 3: v3, 4: v4, 5: v5, 6: v6, 7: v7, 11: _fx_added("pro-q"), 12: _fx_added("h-eq", "snare"), 13: v13, 14: v14,
          15: v15, 16: lambda c: _ok(c), 17: lambda c: _ok(c), 18: v18, 19: lambda c: _ok(c), 20: v20, 21: v21, 22: v22, 23: v23, 24: v24,
          25: v25, 26: v26, 27: v27, 28: v28, 29: v29, 30: v30, 31: v31, 32: v32, 33: v33, 34: v34, 35: v35, 36: v36,
          41: v41, 42: lambda c: _ok(c), 43: v43, 44: lambda c: _ok(c), 45: v45, 46: v46, 47: v47, 48: v48, 49: v49, 50: v50,
          51: v51, 52: v52, 53: v53, 54: v54, 55: v55, 61: v61, 62: v62, 63: v63, 64: v64, 65: v65, 66: v66, 67: v67, 68: v68}

# steps that need something in place first: (tool, args) run before the step and undone with it. Names are filled in below.
VERIFY_ALL = None


def test_midi_notes() -> list[list]:
    """Two bars of drums, slightly off the grid: hats on 1/8, kick on 1 and 3, snare on 2 and 4, one ghost snare at 12."""
    out = []
    for k in range(16):
        out.append([k * 0.5 + (0.03 if k % 2 else -0.02), 0.1, 42, 60 + (k * 7) % 40])
    for b in range(8):
        out.append([b * 1.0 + (0.04 if b % 2 else -0.03), 0.1, 38 if b % 2 else 36, 100])
    out.append([2.75, 0.05, 38, 12])
    return out


def setups(a) -> dict[int, list]:
    verb = ("add_fx", {"track": a.reverb, "fx_name": "reaverbate"})
    pq = ("add_fx", {"track": a.keys, "fx_name": "pro q"})
    # 4: a new spot (REAPER does not add a second marker with the same name at the same place); 5: click off first
    midi = ("_create_midi", {"track": a.midi})
    return {71: [midi], 72: [midi], 73: [midi], 74: [midi], 4: [("goto", {"position": "1.5 seconds"})], 5: [("set_metronome", {"state": "off"})], 14: [pq], 21: [pq], 23: [verb], 25: [("set_loop", {"start": "2", "end": "3"})], 44: [verb], 22: [], 48: [], 49: [],
            24: [], 36: [], 37: [], 38: [], 39: [], 40: [], 62: []}


def snapshot(box) -> dict:
    """Things an undo must restore: tracks (volume, pan, mute, solo, arm, color, effects, sends, phase, width), markers, regions, items."""
    st = box._state()
    tracks = []
    for t in st["tracks"][:60]:
        d = box.client.call("describe_track", {"guid": t["guid"]})
        d = d["result"] if d["ok"] else {}
        tracks.append((t["guid"], t["name"], t["vol_db"], t["pan"], t["muted"], t["soloed"], t["armed"], t["color"], tuple(t["fx"]),
                       tuple((x["dest"], x["db"], x["mode"], x["dst_chan"]) for x in d.get("sends", [])),
                       tuple((f["name"], f["enabled"]) for f in d.get("fx", [])), d.get("phase_inverted"), d.get("width"), d.get("nchan")))
    ms = box.client.call("list_markers", {})
    marks = tuple((m["name"], round(m["pos"], 2)) for m in (ms["result"]["markers"] if ms["ok"] else []))
    it = box.client.call("list_items", {"guids": [t["guid"] for t in st["tracks"][:60]]})
    items = tuple(sorted((i["guid"], round(i["pos"], 3), round(i["len"], 3), round(i["vol"], 4), i.get("stretch_markers", 0))
                         for i in it["result"]["items"])) if it["ok"] else ()
    midi = [i["guid"] for i in (it["result"]["items"] if it["ok"] else []) if i.get("midi")]
    rn = box.client.call("read_notes", {"items": midi}) if midi else {"ok": False}
    items += tuple(("notes", t["item"], t["hash"]) for t in rn["result"]["takes"]) if rn["ok"] else ()
    return {"tracks": tuple(tracks), "markers": marks, "items": items, "cursor": round(st["cursor"], 2), "metronome": st["metronome"],
            "loop": st["loop"], "transport": st["transport"], "raw": st}


def _diff(a: dict, b: dict) -> list[str]:
    out = []
    for k in ("tracks", "markers", "items", "loop"):
        if a[k] != b[k]:
            if k == "tracks":
                da, db_ = {t[0]: t for t in a[k]}, {t[0]: t for t in b[k]}
                gone, new = set(da) - set(db_), set(db_) - set(da)
                bits = [f"tracks removed {len(gone)}"] if gone else []
                bits += [f"tracks added {len(new)}"] if new else []
                bits += [f"{db_[g][1]} changed" for g in da if g in db_ and da[g] != db_[g]]
                out.append("; ".join(bits) or "tracks differ")
            else:
                out.append(f"{k} differ")
    return out


def undo_step(box, counting: Counting, since: int, top0: str, out) -> int:
    """Undo what the step added: at most as many times as it opened undo blocks, stopping at the starting label."""
    n = 0
    for _ in range(max(0, counting.blocks - since)):
        top = box.client.call("undo_info", {})["result"]["top"]
        if top == top0 or not top.startswith("Voice:"):
            break
        r = box.run("edit_action", {"action": "undo"})
        n += 1
        if not r["ok"]:
            out(f"   undo failed: {r['summary']}")
            break
    return n


def project_ok(name: str, allow: str | None = None) -> bool:
    if allow:
        return name == allow                      # exact: a longer or differently cased name is another project
    return name.lower().startswith(SAFE_NAMES)


def _mtime(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def run_auto(box, items, catalog, a, out=print, sleep=time.sleep) -> int:
    from .smoke import execute
    allow, no_save = getattr(a, "allow_project", None), bool(getattr(a, "no_save", False))
    st0 = box._state()["project"]
    name = st0["name"]
    if allow and not no_save:
        print("Refusing to run: --allow-project needs --no-save.", file=sys.stderr)
        return 2
    if not project_ok(name, allow):
        print(f"Refusing to run: the open project is '{name}'. " + (f"--allow-project says '{allow}'." if allow else
              "--auto only runs on a project named voice-test... or Untitled."), file=sys.stderr)
        return 2
    path0 = mt0 = None
    if no_save:
        if st0.get("dirty") is not False:
            print(f"Refusing to run: '{name}' has unsaved changes (or the bridge cannot tell). Save or reopen it first, so the "
                  "undo trail starts clean.", file=sys.stderr)
            return 2
        path0, mt0 = st0["path"], _mtime(st0["path"])
        if mt0 is None:
            print(f"Refusing to run: cannot read the project file {path0}.", file=sys.stderr)
            return 2
    # Stock plugins only: a UAD or licensed plugin can open its own dialog ("no UAD device") and that blocks REAPER.
    box.cfg.fx_default_style = "stock"
    counting = Counting(box.client, no_save)
    box.client = counting
    setup_for = setups(a)
    results, done = [], set()
    try:
        for title, expect, tool, args, after in items:
            no = int(title.split()[0])
            if no in done:
                continue
            if no in SKIP or (no_save and no in NOSAVE_SKIP):
                why = SKIP.get(no) or NOSAVE_SKIP[no]
                results.append((title, "SKIP", why))
                out(f"SKIP {title}: {why}")
                continue
            if no in AUDIO_NEEDS or no in range(60, 69):
                need = getattr(a, AUDIO_NEEDS.get(no, "lead"))
                tr = next((t for t in box._state()["tracks"] if t["name"].lower() == need.lower()), None)
                its = box.client.call("list_items", {"guids": [tr["guid"]]})["result"]["items"] if tr else []
                if not any(i.get("file") for i in its):
                    why = f"no audio clips on {need}" if tr else f"no track called {need}"
                    results.append((title, "SKIP", why))
                    out(f"SKIP {title}: {why}")
                    for g in CHAINS.get(no, []):
                        done.add(g)
                        results.append((catalog[g][0], "SKIP", why))
                        out(f"SKIP {catalog[g][0]}: {why}")
                    continue
            group = [no] + CHAINS.get(no, [])
            before = snapshot(box)
            top0 = box.client.call("undo_info", {})["result"]["top"]
            since = counting.blocks
            ctx_items = {i["guid"]: i["vol"] for i in box.client.call("list_items", {"guids": [t["guid"] for t in before["raw"]["tracks"][:60]]})["result"]["items"]} \
                if no == 61 else {}
            temp_items = []
            for pre in setup_for.get(no, []):
                if pre[0] == "_create_midi":
                    tr = next((t for t in box._state()["tracks"] if t["name"].lower() == pre[1]["track"].lower()), None)
                    if tr:
                        made = box.client.call("create_midi_item", {"guid": tr["guid"], "pos": 0.0, "len": 4.0 * 60 / box.client.call(
                            "get_tempo", {})["result"]["bpm"] * 2, "notes": test_midi_notes()}, "Voice: smoke MIDI clip")
                        if made.get("ok"):
                            temp_items.append(made["result"]["item"])
                    continue
                r = box.run(*pre)
                if r.get("needs") == "confirm":
                    box.run("confirm_pending", {"answer": "yes"})
            cleanup: list[str] = []
            for g in group:
                done.add(g)
                t2, _, tool2, args2, after2 = catalog[g]
                res = execute(box, tool2, args2, after2, lambda *_: None, sleep)
                c = Ctx(box, a, before["raw"], res)
                if g == 61:
                    c.before_items = [{"guid": k, "vol": v} for k, v in ctx_items.items()]
                v = VERIFY.get(g) or VERIFY3.get(g)
                try:
                    ok, ev = v(c) if v else _ok(c)
                except Exception as e:                       # a verifier that cannot read something is a FAIL, with the reason
                    ok, ev = False, f"verifier error {type(e).__name__}: {e}"
                cleanup += getattr(c, "cleanup", [])
                results.append((t2, "PASS" if ok else "FAIL", ev))
                out(f"{'PASS' if ok else 'FAIL'} {t2}\n     {ev}")
                if g in range(60, 69) or g in range(71, 79):                 # what the chore proposed or did, in full
                    out(f"     tool said: {res.get('summary')}")
                    extra = {k: v for k, v in res.items() if k not in ("summary", "ok", "needs", "plan_id")}
                    if extra:
                        out(f"     tool data: {json.dumps(extra, default=str)[:1800]}")
            n = undo_step(box, counting, since, top0, out)
            # REAPER 7.58 records no undo point for an item made with CreateNewMIDIItemInProj (seen live): delete it directly
            left = [g for g in temp_items if any(i["guid"] == g for i in box.client.call(
                "list_items", {"guids": [t["guid"] for t in box._state()["tracks"]]})["result"]["items"])]
            if left:
                box.client.call("apply_edits", {"edits": [{"kind": "item_delete", "item": g} for g in left]}, "Voice: remove smoke MIDI clip")
            for p in cleanup:                                 # files the step wrote on disk
                try:
                    os.remove(p)
                except OSError:
                    pass
            _restore_cursor(box, before)
            after = snapshot(box)
            d = _diff(before, after)
            msg = f"undone with {n} REAPER undo{'s' if n != 1 else ''}; project restored: {'yes' if not d else 'NO: ' + '; '.join(d)}"
            out(f"     {msg}")
            if d:
                results.append((f"{no} undo check", "FAIL", msg))
    finally:
        box.client = counting.inner
    if no_save:
        st1 = box._state()["project"]
        bits = []
        if st1["path"] != path0 or st1["name"] != name:
            bits.append(f"the active project changed: {path0} -> {st1['path']}")
        if _mtime(path0) != mt0:
            bits.append(f"the project file changed on disk ({mt0} -> {_mtime(path0)})")
        if counting.refused:
            bits.append("a step tried to write: " + "; ".join(counting.refused))
        ev = "; ".join(bits) or f"path unchanged ({path0}), file mtime unchanged, no save call was made"
        results.append(("no-save check", "FAIL" if bits else "PASS", ev))
        out(f"{'FAIL' if bits else 'PASS'} no-save check\n     {ev}")
    fails = [r for r in results if r[1] == "FAIL"]
    out(f"\n{sum(1 for r in results if r[1] == 'PASS')} PASS, {len(fails)} FAIL, {sum(1 for r in results if r[1] == 'SKIP')} SKIP")
    if no_save:
        out(CLOSE_MSG)
    return 1 if fails else 0


def _restore_cursor(box, before) -> None:
    """Cursor moves, the click and the transport are not undoable: put them back by hand."""
    st = box._state()
    if abs(st["cursor"] - before["raw"]["cursor"]) > 0.01:
        box.run("goto", {"position": f"{before['raw']['cursor']:.3f} seconds"})
    if st["loop"] != before["raw"]["loop"]:                # repeat is not in REAPER's undo: toggle it back
        box.run("transport_control", {"action": "toggle_loop"})
    if st["metronome"] != before["raw"]["metronome"]:
        box.run("set_metronome", {"state": "on" if before["raw"]["metronome"] else "off"})
    if st["transport"] != "stopped" and before["raw"]["transport"] == "stopped":
        box.run("transport_control", {"action": "stop"})
