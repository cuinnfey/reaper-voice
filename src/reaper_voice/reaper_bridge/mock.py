"""In-memory REAPER project. Mirrors the op schema in protocol.py. No REAPER, no files."""
from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path

from . import protocol
from .protocol import error
from ..matching.fx import clean_name

DRUMS = ["Kick In", "Kick Out", "Snare Top", "Snare Bottom", "Tom 1", "Tom 2", "OH L", "OH R", "Room"]
REST = ["Bass DI", "Bass Amp", "Gtr L", "Gtr R", "Keys", "Lead Vox", "BV 1", "Reverb Bus"]
_guid = itertools.count(1)


def _track(name, depth=0):
    return {"guid": f"{{T{next(_guid):04d}}}", "name": name, "depth": depth, "color": 0, "armed": False,
            "muted": False, "soloed": False, "vol_db": 0.0, "pan": 0.0, "selected": False, "fx": [],
            "sends": [], "phase": False, "width": 1.0, "nchan": 2, "channels": None,
            "panmode": 0, "panlaw": -1.0, "automode": 0, "trim_db": 0.0, "vol_env": None, "chanmode": 0,
            "input": {"kind": "mono", "channel": 1, "monitor": 0}}


def default_project(name="Song", path="/Projects/Song/Song.RPP", drum_folder=True) -> dict:
    tracks = []
    if drum_folder:
        tracks.append(_track("Drums", 1))
    tracks += [_track(n) for n in DRUMS]
    if drum_folder:
        tracks[len(DRUMS)]["depth"] = -1  # last drum child closes the folder
    tracks += [_track(n) for n in REST]
    return {"project": {"guid": f"{{P-{name}}}", "path": path, "name": name}, "tracks": tracks}


def other_project(name="Mix B", names=("Kick", "Snare", "Tom", "Overhead", "Bass", "Gtr", "Vox")) -> dict:
    return {"project": {"guid": f"{{P-{name}}}", "path": f"/Projects/{name}/{name}.RPP", "name": name},
            "tracks": [_track(n) for n in names]}


class MockReaperClient:
    def __init__(self, project: dict | None = None, others: list[dict] | None = None, metronome=False):
        p = copy.deepcopy(project or default_project())
        self.s = {**p, "transport": "stopped", "metronome": metronome, "markers": [], "cursor": 0.0,
                  "recording": {"active": False, "elapsed": 0.0}, "last_take": None, "items": [],
                  "files": [], "templates": [], "last_touched": None, "loop_range": None, "loop": False,
                  "tempo": {"bpm": 120.0, "num": 4, "den": 4}, "device": "Mock Interface",
                  "project_panlaw": 0.707, "regions": 0, "time_selection": None,
                  "render": {"settings": {"RENDER_SETTINGS": 0, "RENDER_BOUNDSFLAG": 1, "RENDER_CHANNELS": 2, "RENDER_SRATE": 0,
                                          "RENDER_DITHER": 0, "RENDER_TAILFLAG": 0, "RENDER_TAILMS": 0, "RENDER_ADDTOPROJ": 0,
                                          "RENDER_NORMALIZE": 0, "RENDER_NORMALIZE_TARGET": 1.0, "RENDER_BRICKWALL": 1.0,
                                          "RENDER_STARTPOS": 0, "RENDER_ENDPOS": 0},
                             "strings": {"RENDER_FILE": "Renders", "RENDER_PATTERN": "$project", "RENDER_FORMAT": "evaw"}}}
        self.others = copy.deepcopy(others if others is not None else [other_project()])
        self.undo_labels: list[str] = []
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self.writes: list[tuple[str, dict, str | None]] = []
        self.param_reads: list[tuple] = []
        self.fx_presets = {"ReaVerbate": ["Large Plate", "Small Room", "Bright Vocal", "Dark Hall", "Plate Bright", "Tight Drum Room"],
                           "ReaEQ": ["Vocal Air", "Kick Tight"]}
        self.render_fail: str | None = None
        self.write_render_files = False                 # tests: really create the rendered files
        self.rendered: list[list[str]] = []
        self.probe_result = {"scaling_mode": 0, "scaling_roundtrip": 0.5, "notes": [], "modes": [
            {"automode": 0, "ui_before": 1.0, "ui_after": 0.5, "fader_is_offset": True},
            {"automode": 1, "ui_before": 0.5, "ui_after": 0.5, "fader_is_offset": False}]}
        self.installed = ["ReaEQ", "ReaComp", "ReaGate", "ReaXcomp", "ReaVerbate", "ReaDelay", "ReaLimit",
                          "ReaPitch", "ReaSynth", "VST3: Pro-Q 3 (FabFilter)", "VST3: H-EQ (m) (Waves)"]

    @classmethod
    def from_json(cls, path):
        return cls(json.loads(Path(path).read_text()))

    # ---- protocol ----
    def get_state(self) -> dict:
        st = copy.deepcopy({k: v for k, v in self.s.items() if k != "items"})
        st["project"]["saved"] = st["project"]["path"].startswith("/")
        st["project"].setdefault("dirty", False)
        for i, t in enumerate(st["tracks"], 1):
            t["index"] = i
            t["fx"] = [f["name"] for f in t["fx"]]
        st["open_projects"] = [
            {"guid": o["project"]["guid"], "name": o["project"]["name"], "path": o["project"]["path"],
             "tracks": [{"guid": t["guid"], "name": t["name"], "depth": t["depth"], "index": i,
                         "fx": [f["name"] for f in t["fx"]]} for i, t in enumerate(o["tracks"], 1)]}
            for o in self.others]
        return st

    def call(self, op, args, undo_label=None):
        bad = protocol.validate(op, args)
        if bad:
            return bad
        if protocol.is_read(op):
            return self._read(op, args)
        is_undo = op == "edit_action" and args.get("action") in ("undo", "redo")
        if not is_undo:  # one undo point per write request
            self.undo_stack.append(copy.deepcopy(self._snapshot()))
            self.undo_labels.append(undo_label or f"Voice: {op}")
            self.redo_stack.clear()
        self.writes.append((op, args, undo_label))
        res = getattr(self, f"_op_{op}")(args)
        if not res.get("ok") and not is_undo and self.undo_stack:
            self._restore(self.undo_stack.pop())
            self.undo_labels.pop()
        return res

    # ---- helpers ----
    def _snapshot(self):
        return {"s": self.s, "others": self.others}

    def _restore(self, snap):
        self.s, self.others = snap["s"], snap["others"]

    def _t(self, guid):
        return next((t for t in self.s["tracks"] if t["guid"] == guid), None)

    @staticmethod
    def _ok(**r):
        return {"ok": True, "result": r}

    # ---- reads ----
    def _read(self, op, a):
        if op == "get_state":
            return self._ok(state=self.get_state())
        if op == "default_project_dir":
            return self._ok(dir="/mock/Documents/REAPER Media", source="mock")
        if op == "list_installed_fx":
            return self._ok(fx=[clean_name(n) for n in dict.fromkeys(self.installed)], entries=list(self.installed))
        if op == "track_channels":
            t = self._t(a["guid"])
            return self._ok(channels=(t or {}).get("channels")) if t else error("not_found", a["guid"])
        if op == "describe_track":
            t = self._t(a["guid"])
            if not t:
                return error("not_found", a["guid"])
            names = {x["guid"]: x["name"] for x in self.s["tracks"]}
            return self._ok(**{k: v for k, v in t.items() if k not in ("fx", "sends", "input", "channels", "nchan", "panmode", "panlaw", "automode", "vol_env", "chanmode")}, index=self.s["tracks"].index(t) + 1,
                            fx=[{"index": i, "name": f["name"], "enabled": f.get("enabled", True)} for i, f in enumerate(t["fx"])],
                            sends=[{"index": i, "dest": names[x["dest"]], "dest_guid": x["dest"], "db": x["db"], "mode": x["mode"],
                                    "dst_chan": x["dst_chan"]} for i, x in enumerate(t["sends"])],
                            receives=sum(1 for o in self.s["tracks"] for x in o["sends"] if x["dest"] == t["guid"]),
                            input=self._input(t), device=self.s["device"], automation=0, phase_inverted=t["phase"],
                            nchan=t["nchan"])
        if op == "get_tempo":
            return self._ok(bpm=self.s["tempo"]["bpm"], project_bpm=self.s["tempo"]["bpm"], num=self.s["tempo"]["num"],
                            den=self.s["tempo"]["den"])
        if op == "list_markers":
            return self._ok(markers=[{"name": m["name"], "pos": m["pos"], "end": m.get("end"), "region": bool(m.get("region")),
                                      "number": m.get("number", i + 1)} for i, m in enumerate(self.s["markers"])])
        if op == "master_info":
            return self._op_master({"action": "read"})
        if op == "output_info":
            n = self.s.get("n_outputs", 8)
            return self._ok(count=n, names=[f"Out {i + 1}" for i in range(n)])
        if op == "list_templates":
            return self._ok(project=list(self.s["templates"]), track=list(self.s.get("track_templates", [])))
        if op == "freeze_status":
            j = self.s.get("freeze")
            return self._ok(**({"state": j["state"], "mode": j["mode"], "tracks": j["tracks"], "seconds": 1.0} if j else {"state": "none"}))
        if op == "take_info":
            gs = a.get("guids")
            its = [i for i in self.s["items"] if (i["track"] in gs if gs else i.get("selected"))]
            return self._ok(items=len(its), max_takes=max([i.get("takes", 1) for i in its], default=0))
        if op == "audio_device":
            return self._ok(input=self.s["device"], output=self.s["device"], srate=48000, bsize=512, open=True)
        if op == "input_info":
            if a.get("guids"):
                ts = [self._t(g) for g in a["guids"]]
                if None in ts:
                    return error("not_found", "track not found")
            else:
                ts = [t for t in self.s["tracks"] if a.get("scope") != "armed" or t["armed"]]
            return self._ok(device=self.s["device"], tracks=[{**self._input(t), "guid": t["guid"], "name": t["name"]} for t in ts])
        if op in ("trim_info", "track_peak", "fx_io_info"):
            return getattr(self, f"_op_{op}")(a)
        if op == "track_volume_mode":
            ts = [self._t(g) for g in a["guids"]]
            if None in ts:
                return error("not_found", "track not found")
            return self._ok(project_panlaw=self.s.get("project_panlaw"), tracks=[self._mode_info(t) for t in ts])
        if op in ("preset_info", "preset_scan", "fx_snapshot"):
            t = self._t(a["guid"])
            if not t or a["fx_index"] >= len(t["fx"]):
                return error("not_found", "fx not found")
            f = t["fx"][a["fx_index"]]
            info = {"index": f["preset_index"], "count": len(f["presets"]), "name": self._preset_name(f), "fx": f["name"]}
            if op == "preset_scan":
                return self._ok(names=list(f["presets"]), count=info["count"], fx=f["name"], index=info["index"])
            if op == "fx_snapshot":
                info["params"] = [p["value"] for p in f["params"].values()]
            return self._ok(**info)
        if op == "render_get":
            r = self.s["render"]
            return self._ok(settings=dict(r["settings"]), strings=dict(r["strings"]), targets=self._render_targets(),
                            regions=self.s["regions"], time_selection=self.s["time_selection"])
        if op == "list_actions":
            acts = [{"id": 42230, "name": "file: render project, using the most recent render settings, auto-close render dialog"},
                    {"id": 41824, "name": "file: render project, using the most recent render settings"}]
            q = (a.get("query") or "").lower()
            return self._ok(actions=[x for x in acts if q in x["name"]])
        if op == "undo_info":
            return self._ok(top=self.undo_labels[-1] if self.undo_labels else "")
        if op == "list_items":
            return self._list_items(a)
        if op == "read_notes":
            return self._read_notes(a)
        if op == "mic_baseline_get":
            d = self.s.get("mic_baseline", "")
            return self._ok(found=bool(d), data=d)
        if op == "list_open_projects":
            return self._ok(projects=self.get_state()["open_projects"])
        if op == "file_exists":
            pool = self.s["templates"] if a["kind"] == "template" else self.s["files"]
            return self._ok(exists=a["name"] in pool)
        if op == "get_fx_params":
            t = self._t(a["guid"])
            if not t or a["fx_index"] >= len(t["fx"]):
                return error("not_found", "fx not found")
            fx = t["fx"][a["fx_index"]]
            self.param_reads.append((fx["name"], a.get("names_only"), a.get("params")))
            if a.get("params"):
                return self._ok(name=fx["name"], params=[{"name": k, "min": 0.0, "max": 1.0, **v, "display": self._disp(v, v["value"]),
                                                          "numeric": not v.get("enum")} for k, v in fx["params"].items() if k in a["params"]])
            if a.get("names_only") and fx["name"] != "ReaEQ":      # like the bridge: ReaEQ has its own full view
                return self._ok(name=fx["name"], params=[{"name": k, "norm": 0.5} for k in fx["params"]])
            return self._ok(name=fx["name"], params=[{"name": k, **v} for k, v in fx["params"].items()])
        return error("unknown_op", op)

    # ---- writes ----
    def _op_transport(self, a):
        act, s = a["action"], self.s
        if act == "play":
            s["transport"] = "playing"
        elif act == "stop":
            s["transport"] = "stopped"
            s["recording"]["active"] = False
        elif act == "pause":
            s["transport"] = "paused"
        elif act == "record":
            return self._op_record_control({"action": "start"})
        elif act in ("rewind", "goto_start"):
            s["cursor"] = 0.0
        elif act == "goto_end":
            s["cursor"] = 600.0
        elif act == "toggle_loop":
            s["loop"] = not s.get("loop", False)
        else:
            return error("bad_args", act)
        return self._ok(transport=s["transport"])

    def _op_set_track_state(self, a):
        key, val = {"mute": ("muted", True), "unmute": ("muted", False), "solo": ("soloed", True),
                    "unsolo": ("soloed", False), "arm": ("armed", True), "disarm": ("armed", False)}[a["state"]]
        for g in a["guids"]:
            t = self._t(g)
            if not t:
                return error("not_found", g)
            t[key] = val
        return self._ok(changed=len(a["guids"]))

    def _op_set_track_volume(self, a):
        for e in a["tracks"]:
            self._t(e["guid"])["vol_db"] = e["db"]
        return self._ok(changed=len(a["tracks"]))

    def _op_set_track_pan(self, a):
        for e in a["tracks"]:
            self._t(e["guid"])["pan"] = e["pan"]
        return self._ok(changed=len(a["tracks"]))

    def _op_select_tracks(self, a):
        for t in self.s["tracks"]:
            t["selected"] = t["guid"] in a["guids"]
        return self._ok(changed=len(a["guids"]))

    def _op_marker(self, a):
        m, act = self.s["markers"], a["action"]
        if act == "add":
            pos = a.get("position")
            pos = float(pos) if pos not in (None, "") and str(pos).replace(".", "", 1).isdigit() else self.s["cursor"]
            m.append({"name": a.get("name") or f"Marker {len(m) + 1}", "pos": pos})
        elif act in ("next", "prev"):
            cur = self.s["cursor"]
            c = [x["pos"] for x in m if (x["pos"] > cur if act == "next" else x["pos"] < cur)]
            if not c:
                return error("not_found", "no marker")
            self.s["cursor"] = min(c) if act == "next" else max(c)
        else:
            key = a.get("name") if act in ("delete", "goto") else a.get("position")
            sel = next((x for x in m if x["name"] == key), None)
            if not sel:
                return error("not_found", "marker not found")
            if act == "delete":
                m.remove(sel)
            elif act == "goto":
                self.s["cursor"] = sel["pos"]
            else:
                sel["name"] = a["name"]
        return self._ok(markers=len(m))

    def _op_edit_action(self, a):
        act = a["action"]
        if act == "undo":
            if not self.undo_stack:
                return error("refused", "nothing to undo")
            self.redo_stack.append(copy.deepcopy(self._snapshot()))
            self._restore(self.undo_stack.pop())
            self.undo_labels.pop()
        elif act == "redo":
            if not self.redo_stack:
                return error("refused", "nothing to redo")
            self.undo_stack.append(copy.deepcopy(self._snapshot()))
            self.undo_labels.append("Voice: redo")
            self._restore(self.redo_stack.pop())
        elif act in ("select_all", "unselect_all"):
            for t in self.s["tracks"]:
                t["selected"] = act == "select_all"
        elif act == "save":
            if self.s["project"]["path"] not in self.s["files"]:
                self.s["files"].append(self.s["project"]["path"])
        else:  # split, delete_selection
            self.s.setdefault("edits", []).append(act)
        return self._ok()

    def _op_add_fx(self, a):
        t = self._t(a["guid"])
        if not t:
            return error("not_found", a["guid"])
        params = {}
        raw, a = a["fx"], {**a, "fx": clean_name(a["fx"])}
        if a["fx"] == "ReaEQ":
            for n in range(1, 5):
                params.update({
                    f"Enabled-Band {n}": {"value": 0, "onoff": True}, f"Type-Band {n}": {"value": "band"},
                    f"Freq-Band {n}": {"value": 1000.0, "min": 20, "max": 20000},
                    f"Gain-Band {n}": {"value": 0.0, "min": -24, "max": 24},
                    f"Q-Band {n}": {"value": 1.0, "min": 0.1, "max": 10}})
        elif a["fx"] in ("ReaVerbate", "ReaDelay"):
            params = {"Wet": {"value": 0.5, "min": 0, "max": 1}, "Dry": {"value": 0.5, "min": 0, "max": 1},
                      "Room size": {"value": 0.5, "min": 0, "max": 1}}
        elif a["fx"].startswith("H-EQ"):         # the names, ranges and defaults read live from H-EQ Stereo on 2026-12-18
            for k in ("HP", "LP"):
                params.update({f"{k} On/Off": {"value": 0, "min": 0, "max": 1, "onoff": True},
                               f"{k} Type": {"value": "usvint", "min": 0, "max": 1},
                               f"{k} Freq": {"value": 30.0 if k == "HP" else 16056.0, "min": 16, "max": 21096, "hz": True},
                               f"{k} Q": {"value": 50.0, "min": 1, "max": 100}})
            for k, hz in (("LF", 87.0), ("LMF", 494.0), ("MF", 988.0), ("HMF", 3520.0), ("HF", 8372.0)):    # band layout read live
                params.update({f"{k} On/Off": {"value": 1, "min": 0, "max": 1, "onoff": True},
                               f"{k} Freq": {"value": hz, "min": 22, "max": 21096, "hz": True},
                               f"{k} Q": {"value": 1.0, "min": 0.1, "max": 10},
                               f"{k} Gain": {"value": 0.0, "min": -18, "max": 18, "db": True}})
            params["HF Shape"] = {"value": 0.0, "min": 0, "max": 1, "enum": ["Shelf", "Bell"]}
            params["LF Shape"] = {"value": 0.0, "min": 0, "max": 1, "enum": ["Shelf", "Bell"]}
            for k in ("Output Left", "Output Right", "Input Left/M", "Input Right/S"):
                params[k] = {"value": 0.0, "min": -30, "max": 12, "db": True}
            params["Wet"] = {"value": 100.0, "min": 0, "max": 100, "pct": True}
            params["Analyzer On/Off"] = {"value": 1, "min": 0, "max": 1, "onoff": True}
            params["Bypass"] = {"value": 0, "min": 0, "max": 1}
        elif a["fx"].startswith("Pro-Q"):
            params = {"Band 1 Gain": {"value": 0.0, "min": -30, "max": 30}, "Band 1 Frequency": {"value": 1000.0, "min": 10, "max": 30000}}
        elif a["fx"] == "ReaComp":
            params = {"Thresh": {"value": -20.0, "min": -60, "max": 0, "db": True}, "Ratio": {"value": 4.0, "min": 1, "max": 100},
                  "Attack": {"value": 10.0, "min": 0, "max": 500, "ms": True}, "Release": {"value": 100.0, "min": 1, "max": 5000, "ms": True},
                  "Wet": {"value": 0.0, "min": -60, "max": 0, "db": True}}
        fx = {"name": a["fx"], "raw": raw, "params": params, "preset": a.get("preset"), "enabled": True,
              "presets": list(self.fx_presets.get(a["fx"], [])), "preset_index": -1}
        if a.get("position") == "start":
            t["fx"].insert(0, fx)
            idx = 0
        else:
            t["fx"].append(fx)
            idx = len(t["fx"]) - 1
        self.s["last_touched"] = {"guid": t["guid"], "fx_index": idx, "param": None}
        return self._ok(fx_index=idx, real_name=raw, offline=False)

    def _op_add_eq_band(self, a):
        t = self._t(a["guid"])
        idx = next((i for i, f in enumerate(t["fx"]) if f["name"] == a.get("fx", "ReaEQ")), None) if t else None
        if idx is None:
            return error("not_found", "ReaEQ not on track")
        p = t["fx"][idx]["params"]
        n = next((n for n in range(1, 5) if not p[f"Enabled-Band {n}"]["value"]), None)
        if n is None:
            return error("no_free_band", "all ReaEQ bands in use")
        p[f"Enabled-Band {n}"] = {"value": 1, "onoff": True}
        p[f"Type-Band {n}"] = {"value": a["band_type"]}
        for k, v in (("Freq", a.get("freq_hz")), ("Gain", a.get("gain_db")), ("Q", a.get("q"))):
            if v is not None:
                p[f"{k}-Band {n}"]["value"] = v
        if a.get("slope_db_oct"):
            p[f"Slope-Band {n}"] = {"value": a["slope_db_oct"]}
        self.s["last_touched"] = {"guid": t["guid"], "fx_index": idx, "param": f"Freq-Band {n}"}
        return self._ok(band=n, fx_index=idx)

    def _op_set_fx_param(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]) or a["param"] not in t["fx"][a["fx_index"]]["params"]:
            return error("not_found", "param not found")
        p = t["fx"][a["fx_index"]]["params"][a["param"]]
        self.s["last_touched"] = {"guid": t["guid"], "fx_index": a["fx_index"], "param": a["param"]}
        if isinstance(a.get("display"), str):               # an enum by its shown text
            names = p.get("enum") or []
            hit = next((i for i, n in enumerate(names) if n.lower() == a["display"].lower()), None)
            if hit is None:
                return error("not_found", f"no setting of {a['param']} reads {a['display']}")
            p["value"] = float(hit)
            return self._ok(display=names[hit])
        p["value"] = a["value"]
        return self._ok(display=self._disp(p, a["value"]))

    @staticmethod
    def _disp(p, v):
        if p.get("enum"):
            return p["enum"][int(v)] if isinstance(v, (int, float)) and int(v) < len(p["enum"]) else str(v)
        return (("On" if v >= 0.5 else "Off") if p.get("onoff") else f"{v:g} Hz" if p.get("hz") else f"{v:.2f} dB" if p.get("db")
                else f"{v:g} ms" if p.get("ms") else f"{v:g} %" if p.get("pct") else f"{v:g}")

    def _op_record_arm(self, a):
        if a.get("exclusive"):
            for t in self.s["tracks"]:
                t["armed"] = False
        for g in a["guids"]:
            self._t(g)["armed"] = a["armed"]
            if a.get("input_monitor") is not None:
                self._t(g)["monitor"] = a["input_monitor"]
        return self._ok(changed=len(a["guids"]))

    def _op_record_control(self, a):
        s, r = self.s, self.s["recording"]
        act = a["action"]
        if act == "start":
            r.update(active=True, elapsed=0.0)
            s["transport"] = "recording"
        elif act == "pause":
            s["transport"] = "paused"
        else:  # stop_save / stop_discard
            if r["active"] and act == "stop_save":
                armed = [t["guid"] for t in s["tracks"] if t["armed"]]
                s["last_take"] = {"tracks": armed}
                s["items"] += [{"track": g} for g in armed]
            r["active"] = False
            s["transport"] = "stopped"
        return self._ok(transport=s["transport"])

    def _op_delete_last_recording(self, a):
        s, r = self.s, self.s["recording"]
        if r["active"]:
            r["active"], s["transport"] = False, "stopped"
        elif s["last_take"]:
            gone = set(s["last_take"]["tracks"])
            s["items"] = [i for i in s["items"] if i["track"] not in gone]
            s["last_take"] = None
        else:
            return error("not_found", "no take")
        if a["redo"]:
            r.update(active=True, elapsed=0.0)
            s["transport"] = "recording"
        return self._ok()

    def _op_set_metronome(self, a):
        self.s["metronome"] = bool(a["on"])
        return self._ok(on=self.s["metronome"])

    def _op_save_template(self, a):
        if a["name"] in self.s["templates"] and not a.get("overwrite"):
            return error("exists", a["name"])
        if a["name"] not in self.s["templates"]:
            self.s["templates"].append(a["name"])
        return self._ok(name=a["name"])

    def _op_save_as(self, a):
        if a["path"] in self.s["files"]:
            return error("exists", a["path"])
        self.s["files"].append(a["path"])
        if not a.get("copy_only"):
            self.s["project"]["path"] = a["path"]
            self.s["project"]["name"] = Path(a["path"]).stem
        return self._ok(path=a["path"])


    # ---- batch 1 ----
    @staticmethod
    def _input(t):
        i = t["input"]
        k = i["kind"]
        out = {"kind": k, "monitor": i.get("monitor", 0), "value": 0}
        if k in ("mono", "stereo", "multi"):
            n = i["channel"]
            out.update(channel=n, count={"mono": 1, "stereo": 2}.get(k, t["nchan"]),
                       names=[f"Input {n}"] + ([f"Input {n + 1}"] if k == "stereo" else []))
        elif k == "midi":
            out.update(midi_channel=i.get("midi_channel", 0), midi_device=i.get("midi_device", 63))
        return out

    def _bar_time(self, p):
        bar, beat = p.get("bar"), p.get("beat", 1)
        if bar is not None:
            return ((bar - 1) * 4 + (beat - 1)) * 0.5            # 120 bpm, 4/4
        if "seconds" in p:
            return max(0.0, p["seconds"])
        m = next((m for m in self.s["markers"] if p["marker"].lower() in m["name"].lower()), None)
        return m["pos"] if m else None

    def _op_set_send(self, a):
        d = self._t(a["dest"])
        srcs = [self._t(g) for g in a["sources"]]
        if not d or None in srcs:
            return error("not_found", "track not found")
        if d in srcs:
            return error("bad_args", "a track cannot send to itself")
        out = []
        for t in srcs:
            x = next((x for x in t["sends"] if x["dest"] == d["guid"]), None)
            made = x is None
            if made:
                if a.get("create") is False:
                    return error("not_found", "no send")
                x = {"dest": d["guid"], "db": 0.0, "mode": "post", "dst_chan": 0}
                t["sends"].append(x)
            if a.get("db") is not None:
                x["db"] = a["db"]
            if a.get("mode"):
                x["mode"] = a["mode"]
            out.append({"track": t["name"], "send_index": t["sends"].index(x), "created": made, "db": x["db"]})
        return self._ok(sends=out, dest=d["name"])

    def _op_fx_enable(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]):
            return error("not_found", "fx not found")
        f = t["fx"][a["fx_index"]]
        was = f.get("enabled", True)
        f["enabled"] = (not was) if a.get("enabled") is None else a["enabled"]
        return self._ok(enabled=f["enabled"], was=was)

    def _op_fx_show(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]):
            return error("not_found", "fx not found")
        f, want = t["fx"][a["fx_index"]], a.get("state") != "hide"
        key = "chain" if a.get("chain") else "window"
        was = f.get(key, False)
        f[key] = want
        self.s.setdefault("view_calls", []).append((t["name"], a["fx_index"], key, a.get("state")))
        return self._ok(open=want, was=was, changed=was != want)

    def _op_ui_view(self, a):
        s = self.s
        if a["what"] == "mixer":
            was = s.get("mixer", False)
            want = {"show": True, "hide": False}.get(a.get("state"), not was)
            s["mixer"] = want
            s.setdefault("view_calls", []).append(("mixer", a.get("state")))
            return self._ok(visible=want, was=was, changed=was != want)
        if a["what"] == "fx_windows":
            ts = [self._t(g) for g in a["guids"]] if a.get("guids") else s["tracks"]
            n = 0
            for t in ts:
                for f in t["fx"]:
                    n += bool(f.get("window"))
                    f["window"] = False
            s.setdefault("view_calls", []).append(("close_windows", [t["name"] for t in ts] if a.get("guids") else "all"))
            return self._ok(closed=n, tracks=len(ts))
        return error("bad_args", a["what"])

    # ---- batch 3 part B ----
    def _op_remove_fx(self, a):
        for it in a["items"]:
            t = self._t(it["guid"])
            if not t or it["fx_index"] >= len(t["fx"]):
                return error("not_found", "fx not found")
        for it in sorted(a["items"], key=lambda x: (x["guid"], -x["fx_index"])):
            del self._t(it["guid"])["fx"][it["fx_index"]]
        return self._ok(removed=len(a["items"]))

    def _op_delete_tracks(self, a):
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        tr = self.s["tracks"]
        for t in sorted(ts, key=tr.index, reverse=True):
            i = tr.index(t)
            if t["depth"] < 0 and i > 0:
                tr[i - 1]["depth"] += t["depth"]
            tr.remove(t)
        gone = {t["guid"] for t in ts}
        self.s["items"] = [i for i in self.s["items"] if i["track"] not in gone]
        return self._ok(deleted=len(ts))

    def _op_set_input(self, a):
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        k, n = a.get("kind"), self.s.get("n_inputs", 8)
        if k in ("mono", "stereo") and (a.get("channel", 0) < 1 or a["channel"] + (k == "stereo") > n):
            return error("bad_args", f"The device has {n} inputs")
        for t in ts:
            if k in ("mono", "stereo"):
                t["input"] = {**t["input"], "kind": k, "channel": a["channel"]}
            elif k == "midi":
                t["input"] = {**t["input"], "kind": "midi", "midi_channel": a.get("midi_channel", 0), "midi_device": a.get("midi_device", 63)}
            elif k == "none":
                t["input"] = {**t["input"], "kind": "none"}
            if a.get("monitor") is not None:
                t["input"]["monitor"] = a["monitor"]
        return self._ok(device=self.s["device"], tracks=[{**self._input(t), "guid": t["guid"], "name": t["name"]} for t in ts])

    def _op_record_mode(self, a):
        s = self.s
        if s["transport"] == "recording":
            return error("refused", "recording is running")
        r = s.setdefault("rec", {"mode": "normal", "pre_roll": False, "count_in": False})
        if a.get("mode") in ("normal", "punch_time", "punch_items"):
            if a["mode"] == "punch_time" and not s.get("time_selection") and not s.get("loop_range"):
                return error("refused", "no time selection to punch in")
            r["mode"] = a["mode"]
        elif a.get("mode") == "loop":
            s["loop"] = True
        elif a.get("mode") is not None:
            return error("bad_args", a["mode"])
        for k in ("pre_roll", "count_in"):
            if a.get(k) is not None:
                r[k] = a[k]
        return self._ok(mode=r["mode"], loop=bool(s.get("loop")), pre_roll=r["pre_roll"], count_in=a.get("count_in"))

    def _op_take_action(self, a):
        gs = a.get("guids")
        its = [i for i in self.s["items"] if (i["track"] in gs if gs else i.get("selected"))]
        if not its:
            return error("refused", "no items selected")
        for i in its:
            n, cur = i.setdefault("takes", 1), i.setdefault("active", 0)
            if a["action"] == "next":
                i["active"] = (cur + 1) % n
            elif a["action"] == "previous":
                i["active"] = (cur - 1) % n
            elif a["action"] == "delete_active":
                i["takes"], i["active"] = max(1, n - 1), 0
            elif a["action"] == "crop":
                i["takes"], i["active"] = 1, 0
            else:
                return error("bad_args", a["action"])
        return self._ok(items=len(its))

    def _op_region(self, a):
        s, m, act = self.s, self.s["markers"], a["action"]
        rg = lambda n: next((x for x in m if x.get("region") and n and n.lower() in x["name"].lower()), None)   # noqa: E731
        if act in ("add", "from_markers", "from_time_selection", "from_items"):
            if act in ("add", "from_markers"):
                st, en = self._bar_time(a["start"]), self._bar_time(a["end"])
            elif act == "from_time_selection":
                ts = s.get("time_selection") or s.get("loop_range")
                if not ts:
                    return error("refused", "no time selection")
                st, en = (ts["start"], ts["end"]) if isinstance(ts, dict) else tuple(ts)
            else:
                its = [i for i in s["items"] if i.get("selected")]
                if not its:
                    return error("refused", "no items selected")
                st, en = min(i.get("pos", 0.0) for i in its), max(i.get("pos", 0.0) + i.get("len", 1.0) for i in its)
            if st is None or en is None:
                return error("not_found", "no marker or region")
            if en <= st:
                return error("bad_args", "the region end must be after its start")
            m.append({"name": a.get("name") or f"Region {sum(1 for x in m if x.get('region')) + 1}", "pos": st, "end": en, "region": True})
            s["regions"] = sum(1 for x in m if x.get("region"))
            return self._ok(start=st, regions=s["regions"], **{"end": en})
        r = rg(a.get("old_name") if act == "rename" else a.get("name"))
        if not r:
            return error("not_found", "region not found")
        if act == "delete":
            m.remove(r)
            s["regions"] = sum(1 for x in m if x.get("region"))
        elif act == "goto":
            s["cursor"] = r["pos"]
        elif act == "rename":
            r["name"] = a["name"]
        return self._ok(regions=s["regions"], name=r["name"], time=r["pos"])

    def _op_set_tempo(self, a):
        tp = self.s["tempo"]
        if a.get("bpm") is not None and not 20 <= a["bpm"] <= 400:
            return error("bad_args", "the tempo must be 20 to 400 BPM")
        if a.get("bpm") is None and a.get("num") is None and a.get("den") is None:
            return error("bad_args", "set_tempo needs a tempo or a time signature")
        for k in ("bpm", "num", "den"):
            if a.get(k) is not None:
                tp[k] = a[k]
        return self._ok(bpm=tp["bpm"], num=tp["num"], den=tp["den"], at=0.0)

    def _op_set_automation_mode(self, a):
        if a.get("global") is not None:
            self.s["auto_override"] = a["global"]
            return self._ok(**{"global": a["global"]})
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        for t in ts:
            t["automode"] = a["mode"]
        return self._ok(changed=len(ts), mode=a["mode"])

    # ---- batch 3 part C ----
    def _target_items(self, a):
        gs = a.get("guids")
        return [i for i in self.s["items"] if (i["track"] in gs if gs else i.get("selected"))]

    def _op_items_edit(self, a):
        its = self._target_items(a)
        if not its:
            return error("refused", "no items selected")
        changed = locked = 0
        if a["action"] == "nudge":
            unit = a.get("unit", "ms")
            if unit not in ("ms", "seconds", "samples", "beats", "bars"):
                return error("bad_args", unit)
            sec = {"ms": 0.001, "seconds": 1.0, "samples": 1 / 48000, "beats": 0.5, "bars": 2.0}[unit] * a["amount"]
            for i in its:
                if i.get("locked"):
                    locked += 1
                else:
                    i["pos"] = max(0.0, i.get("pos", 0.0) + sec)
                    changed += 1
        elif a["action"] == "fade":
            for i in its:
                for k, key in (("fade_in", "fadein"), ("fade_out", "fadeout")):
                    if a.get(k) is not None:
                        i[key] = a[k] / 1000
                changed += 1
        elif a["action"] == "crossfade":
            by: dict = {}
            for i in its:
                by.setdefault(i["track"], []).append(i)
            for lst in by.values():
                lst.sort(key=lambda x: x.get("pos", 0.0))
                for x, y in zip(lst, lst[1:]):
                    over = x.get("pos", 0.0) + x.get("len", 1.0) - y.get("pos", 0.0)
                    if over > 0.0005:
                        x["fadeout"] = y["fadein"] = over
                        changed += 1
            if not changed:
                return error("refused", "no overlapping items")
        else:
            return error("bad_args", a["action"])
        return self._ok(items=len(its), changed=changed, locked=locked)

    def _op_master(self, a):
        m = self.s.setdefault("master", {"volume_db": 0.0, "muted": False, "peak_db": None})
        if a["action"] == "volume":
            m["volume_db"] = a["db"]
        elif a["action"] == "mute":
            m["muted"] = bool(a.get("mute"))
        elif a["action"] != "read":
            return error("bad_args", a["action"])
        return self._ok(**{k: v for k, v in m.items() if v is not None})

    def _op_cue_mix(self, a):
        srcs = [self._t(g) for g in a["sources"]]
        if None in srcs:
            return error("not_found", "track not found")
        n = self.s.get("n_outputs", 8)
        if a.get("hw_out") and (a["hw_out"] < 1 or a["hw_out"] * 2 > n):
            return error("bad_args", f"The device has {n} outputs")
        bus = _track(a.get("name") or "Cue")
        bus["main_send"] = False
        self.s["tracks"].append(bus)
        for t in srcs:
            t["sends"].append({"dest": bus["guid"], "db": a.get("level_db", 0.0), "mode": "pre_fader" if a.get("pre_fader", True) else "post"})
        hw = f"Out {(a['hw_out'] - 1) * 2 + 1} / Out {(a['hw_out'] - 1) * 2 + 2}" if a.get("hw_out") else None
        return self._ok(guid=bus["guid"], name=bus["name"], sources=len(srcs), pre_fader=a.get("pre_fader", True), **({"hw_out": hw} if hw else {}))

    def _op_template_open(self, a):
        pool = self.s["templates"] if a["kind"] == "project" else self.s.get("track_templates", [])
        if a["name"] not in pool:
            return error("not_found", f"no template called {a['name']}")
        if a["kind"] == "project":
            self.s["tabs_opened"] = self.s.get("tabs_opened", 0) + 1
            return self._ok(tab=True, path=a["name"])
        for n in range(a.get("_n", 2)):
            self.s["tracks"].append(_track(f"{a['name']} {n + 1}"))
        return self._ok(added=2, path=a["name"])

    def _op_project_tab(self, a):
        ops = [self.s["project"]] + [o["project"] for o in self.others]
        if len(ops) < 2:
            return error("refused", "there is only one project open")
        cur = self.s.get("tab", 1)
        to = a.get("index") or (cur - 1 if a.get("action") == "prev" else cur + 1)
        to = (to - 1) % len(ops) + 1 if not a.get("index") else to
        if to < 1 or to > len(ops):
            return error("bad_args", f"there are {len(ops)} projects open")
        self.s["tab"] = to
        return self._ok(index=to, count=len(ops), path=ops[to - 1]["path"])

    def _op_freeze_start(self, a):
        if self.s["transport"] != "stopped":
            return error("refused", "stop the transport first")
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        self.s["freeze"] = {"state": "done", "mode": a["mode"], "tracks": len(ts)}
        self.s.setdefault("freezes", []).append((a["mode"], [t["name"] for t in ts]))
        return self._ok(started=True, tracks=len(ts), mode=a["mode"])

    def _op_set_fx_mix(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]):
            return error("not_found", "fx not found")
        f = t["fx"][a["fx_index"]]
        if not f.get("has_wet", True):
            return error("not_found", "this plugin has no wet control")
        f["wet"] = a["wet_percent"]
        return self._ok(wet_percent=a["wet_percent"], display=f"{a['wet_percent']:g}%")

    def _op_set_loop(self, a):
        if a.get("region_or_marker"):
            m = next((m for m in self.s["markers"] if a["region_or_marker"].lower() in m["name"].lower()), None)
            if not m:
                return error("not_found", "no marker or region")
            s_, e_ = m["pos"], m.get("end") or 100.0
        else:
            s_, e_ = self._bar_time(a["start"]), self._bar_time(a["end"])
            if s_ is None or e_ is None:
                return error("not_found", "no marker or region")
        if e_ <= s_:
            return error("bad_args", "the loop end must be after its start")
        self.s["loop_range"], self.s["loop"] = [s_, e_], a.get("enable") is not False
        return self._ok(start=s_, repeat_on=self.s["loop"], **{"end": e_})

    def _op_clear_loop(self, a):
        self.s["loop_range"], self.s["loop"] = None, False
        return self._ok(cleared=True)

    def _op_goto_position(self, a):
        if self.s["transport"] == "recording":
            return error("refused", "recording is running")
        if a.get("relative_bars") is not None:
            t = self.s["cursor"] + a["relative_bars"] * 2.0
        elif a.get("marker"):
            t = self._bar_time({"marker": a["marker"]})
        else:
            t = self._bar_time(a["position"])
        if t is None:
            return error("not_found", "no marker or region")
        self.s["cursor"] = max(0.0, t)
        if a.get("play"):
            self.s["transport"] = "playing"
        return self._ok(time=self.s["cursor"])

    def _op_create_track(self, a):
        n = a.get("count") or 1
        if not 1 <= n <= 16:
            return error("bad_args", "count must be 1 to 16")
        at = len(self.s["tracks"])
        if a.get("after"):
            a_t = self._t(a["after"])
            if not a_t:
                return error("not_found", a["after"])
            at = self.s["tracks"].index(a_t) + 1
        out = []
        for k in range(n):
            t = _track(a["name"] if n == 1 else f"{a['name']} {k + 1}")
            if a.get("color"):
                c = a["color"]
                t["color"] = (c["r"] << 16) | (c["g"] << 8) | c["b"]
            self.s["tracks"].insert(at + k, t)
            out.append({"guid": t["guid"], "name": t["name"]})
        return self._ok(tracks=out)

    def _op_rename_track(self, a):
        t = self._t(a["guid"])
        if not t:
            return error("not_found", a["guid"])
        old, t["name"] = t["name"], a["name"]
        return self._ok(old=old, name=a["name"])

    def _op_color_track(self, a):
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        c = a.get("rgb")
        for t in ts:
            t["color"] = ((c["r"] << 16) | (c["g"] << 8) | c["b"]) if c else 0
        return self._ok(tracks=len(ts))

    def _op_clear_states(self, a):
        key = {"solo": "soloed", "mute": "muted", "arm": "armed"}.get(a["kind"])
        if not key:
            return error("bad_args", "kind must be solo, mute or arm")
        ts = self.s["tracks"] if a.get("guids") is None else [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        for t in ts:
            t[key] = False
        return self._ok(scope="all" if a.get("guids") is None else "tracks")

    def _op_set_phase_width(self, a):
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        for t in ts:
            if a.get("invert") is not None:
                t["phase"] = bool(a["invert"])
            if a.get("width") is not None:
                t["width"] = max(-1.0, min(1.0, a["width"]))
        return self._ok(tracks=[{"track": t["name"], "phase_inverted": t["phase"], "width": t["width"]} for t in ts])

    AMOUNTS = {"light": (-18, 2, 10, 200), "medium": (-24, 4, 3, 120), "heavy": (-30, 8, 1, 80)}

    def _op_setup_sidechain(self, a):
        trig, tgt = self._t(a["trigger"]), self._t(a["target"])
        if not trig or not tgt:
            return error("not_found", "track not found")
        if a.get("fx_index") is None:
            res = self._op_add_fx({"guid": tgt["guid"], "fx": a["fx"]})
            if not res["ok"]:
                return res
            a = {**a, "fx_index": res["result"]["fx_index"]}
        f = tgt["fx"][a["fx_index"]]
        tgt["nchan"] = max(4, tgt["nchan"])
        x = next((x for x in trig["sends"] if x["dest"] == tgt["guid"]), None)
        if x is None:
            x = {"dest": tgt["guid"], "db": 0.0, "mode": "post", "dst_chan": 0}
            trig["sends"].append(x)
        x["dst_chan"] = 2
        if f["name"] != "ReaComp" and f.get("inpins", 2) < 4:
            return error("refused", f"{f['name']} has no sidechain input")
        thr, ratio, att, rel = self.AMOUNTS[a.get("amount", "medium")]
        f["params"]["Detector input"] = {"value": 1.0, "min": 0.0, "max": 1.0, "display": "Auxiliary Input L+R"}
        f["sidechain"] = {"thresh": thr, "ratio": ratio, "attack": att, "release": rel}
        return self._ok(send_index=trig["sends"].index(x), fx_index=a["fx_index"], fx=f["name"], missing=[], nchan=tgt["nchan"],
                        set={"detector_input": "Auxiliary Input L+R", "thresh": f"{thr}dB"})

    # ---- batch 2 part 1 ----
    def _mode_info(self, t):
        env = t["vol_env"]
        pts = (len(env["points"]) + sum(len(i) for i in env.get("items", []))) if env and env["active"] else 0
        return {"guid": t["guid"], "name": t["name"], "vol_db": t["vol_db"], "env_active": bool(env and env["active"]),
                "points": pts, "autoitems": len(env.get("items", [])) if env and env["active"] else 0,
                "automode": t["automode"], "panmode": t["panmode"], "panlaw": t["panlaw"], "pan": t["pan"],
                "width": t["width"], "items": sum(1 for i in self.s["items"] if i["track"] == t["guid"])}

    @staticmethod
    def _preset_name(f):
        return f["presets"][f["preset_index"]] if 0 <= f["preset_index"] < len(f["presets"]) else ""

    def _shift(self, t, db, fader_modes):
        env = t["vol_env"]
        if env and env["active"] and t["automode"] not in fader_modes:
            clamped = 0
            for lst in [env["points"]] + list(env.get("items", [])):
                for i, v in enumerate(lst):
                    if v + db > 12:
                        clamped += 1
                    lst[i] = min(12.0, v + db)
            return {"track": t["name"], "via": "envelope",
                    "points": len(env["points"]) + sum(len(i) for i in env.get("items", [])), "clamped": clamped}
        t["vol_db"] = round(max(-150.0, min(12.0, t["vol_db"] + db)), 3)
        return {"track": t["name"], "via": "fader", "vol_db": t["vol_db"]}

    def _check_vol(self, t, fader_modes):
        if t["vol_env"] and t["vol_env"]["active"] and t["automode"] >= 2 and t["automode"] not in fader_modes:
            return error("refused", f"{t['name']} is in write, touch or latch automation. Switch it to read first.")
        return None

    def _op_shift_volume(self, a):
        ts = [self._t(e["guid"]) for e in a["tracks"]]
        if None in ts:
            return error("not_found", "track not found")
        fm = a.get("fader_modes") or []
        for t in ts:
            if bad := self._check_vol(t, fm):
                return bad
        out = [self._shift(t, e["db"], fm) for t, e in zip(ts, a["tracks"])]
        return self._ok(tracks=out, points=sum(o.get("points", 0) for o in out))

    def _op_trim_tracks(self, a):
        """Static trim in dB per track, whatever the automation mode; never touches the Volume envelope."""
        ts = [self._t(e["guid"]) for e in a["tracks"]]
        if None in ts:
            return error("not_found", "track not found")
        method = a.get("method", "trim_env")
        if method not in ("trim_env", "fader"):
            return error("bad_args", f"unknown method {method}")
        out = []
        for t, e in zip(ts, a["tracks"]):
            t.setdefault("trim_db", 0.0)
            if method == "fader":
                t["vol_db"] = round(t["vol_db"] + e["db"], 3)
                out.append({"track": t["name"], "via": "fader", "now_db": t["vol_db"]})
            else:
                t["trim_db"] = round(max(-150.0, min(12.0, t["trim_db"] + e["db"])), 3)
                out.append({"track": t["name"], "via": method, "now_db": t["trim_db"]})
        return self._ok(tracks=out, method=method)

    def _op_probe_prepare(self, a):
        return self._ok(fx_index=0, params=[], env_points=3) if self._t(a["guid"]) else error("not_found", "track not found")

    def _op_track_prop(self, a):
        t = self._t(a["guid"])
        if not t:
            return error("not_found", "track not found")
        t["automode"] = a["props"].get("I_AUTOMODE", t.get("automode", 0))
        return self._ok(automode=t["automode"], vol=1.0)

    def _op_trim_info(self, a):
        ts = [self._t(g) for g in a["guids"]]
        if None in ts:
            return error("not_found", "track not found")
        return self._ok(tracks=[{"guid": t["guid"], "name": t["name"], "automode": t.get("automode", 0), "fader_db": t["vol_db"],
                                 "trim_env_db": t.get("trim_db") or None, "trim_env_points": 1 if t.get("trim_db") else 0,
                                 "vol_env": bool(t.get("vol_env"))} for t in ts])

    def _op_track_peak(self, a):
        t = self._t(a["guid"])
        return self._ok(peak_db=None, play_state=0) if t else error("not_found", "track not found")

    def _op_fx_io_info(self, a):
        t = self._t(a["guid"])
        if not t or not 0 <= a["fx_index"] < len(t["fx"]):
            return error("not_found", "no such effect")
        f = t["fx"][a["fx_index"]]
        n = f.get("inpins", 2)
        return self._ok(name=f["name"], in_pins=n, out_pins=2, nchan=t["nchan"], params=[],
                        in_map=[{"pin": i, "lo": 1 << i, "hi": 0} for i in range(n)], out_map=[])

    def _op_stereo_fix(self, a):
        ts = [self._t(e["guid"]) for e in a["tracks"]]
        if None in ts:
            return error("not_found", "track not found")
        fm = a.get("fader_modes") or []
        for t, e in zip(ts, a["tracks"]):
            if e.get("gain_db") is not None and (bad := self._check_vol(t, fm)):
                return bad
        out = []
        for t, e in zip(ts, a["tracks"]):
            r = {"track": t["name"]}
            if e.get("chanmode") is not None:
                t["chanmode"] = e["chanmode"]
                r["items"] = sum(1 for i in self.s["items"] if i["track"] == t["guid"])
            for k in ("panmode", "panlaw", "pan"):
                if e.get(k) is not None:
                    t[k] = e[k]
            if e.get("width") is not None:
                t["width"] = max(-1.0, min(1.0, e["width"]))
            if e.get("gain_db") is not None:
                g = self._shift(t, e["gain_db"], fm)
                r.update(via=g["via"], points=g.get("points"), vol_db=g.get("vol_db"))
            if e.get("name"):
                t["name"] = e["name"]
            r.update(width=t["width"], pan=t["pan"])
            out.append(r)
        return self._ok(tracks=out)

    def _op_make_bus(self, a):
        srcs = [self._t(g) for g in a["sources"]]
        if None in srcs:
            return error("not_found", "track not found")
        created, fx = False, None
        if a.get("bus"):
            bus = self._t(a["bus"])
            if not bus:
                return error("not_found", a["bus"])
        else:
            at = len(self.s["tracks"])
            if a.get("after"):
                at = self.s["tracks"].index(self._t(a["after"])) + 1
            bus = _track(a["name"])
            self.s["tracks"].insert(at, bus)
            created = True
        if created and a.get("plugin"):
            r = self._op_add_fx({"guid": bus["guid"], "fx": a["plugin"]})
            if not r["ok"]:
                return r
            fx = r["result"]
            f = bus["fx"][fx["fx_index"]]
            if a.get("kind") != "parallel_comp":
                f["wet"] = 100.0
            if a.get("kind") in ("reverb", "delay") and "Dry" in f["params"]:
                f["params"]["Dry"]["value"] = 0.0
            if a.get("kind") == "parallel_comp" and "Ratio" in f["params"]:
                f["params"]["Ratio"]["value"] = 4.0
        sends = []
        for t in srcs:
            if t is bus:
                continue
            x = next((x for x in t["sends"] if x["dest"] == bus["guid"]), None)
            made = x is None
            if made:
                x = {"dest": bus["guid"], "db": 0.0, "mode": "post", "dst_chan": 0}
                t["sends"].append(x)
            if a.get("send_db") is not None:
                x["db"] = a["send_db"]
            x["mode"] = "post_fx" if a.get("pre_fader") else "post"
            sends.append({"track": t["name"], "created": made, "db": x["db"]})
        return self._ok(bus=bus["guid"], name=bus["name"], created=created, fx=fx, sends=sends, notes=[])

    def _op_preset_step(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]):
            return error("not_found", "fx not found")
        f = t["fx"][a["fx_index"]]
        n = len(f["presets"])
        if n == 0:
            return error("not_found", "this plugin has no presets")
        act, cur = a["action"], f["preset_index"]
        if act in ("next", "previous"):
            f["preset_index"] = (cur + (1 if act == "next" else -1)) % n
        elif act == "index":
            if not 0 <= a["value"] < n:
                return error("bad_args", "preset number out of range")
            f["preset_index"] = int(a["value"])
        elif act == "name":
            if a["value"] not in f["presets"]:
                return error("not_found", f"no preset called {a['value']}")
            f["preset_index"] = f["presets"].index(a["value"])
        else:
            return error("bad_args", act)
        if "Room size" in f["params"]:       # a preset changes the sound: lets tests see that A/B restores it
            f["params"]["Room size"]["value"] = round(f["preset_index"] / 10, 3)
        self.s["last_touched"] = {"guid": t["guid"], "fx_index": a["fx_index"], "param": None}
        return self._ok(index=f["preset_index"], count=n, name=self._preset_name(f), fx=f["name"])

    def _op_fx_restore(self, a):
        t = self._t(a["guid"])
        if not t or a["fx_index"] >= len(t["fx"]):
            return error("not_found", "fx not found")
        f = t["fx"][a["fx_index"]]
        if a.get("preset_index") is not None and a["preset_index"] >= 0:
            f["preset_index"] = a["preset_index"]
        for p, v in zip(f["params"].values(), a["params"]):
            p["value"] = v
        return self._ok(restored=len(a["params"]))

    EXT = {"evaw": "wav", "l3pm": "mp3", "calf": "flac"}

    def _render_targets(self):
        r = self.s["render"]
        pat, folder = r["strings"]["RENDER_PATTERN"], r["strings"]["RENDER_FILE"]
        if not folder.startswith("/"):
            folder = f"{str(Path(self.s['project']['path']).parent)}/{folder}"
        ext = self.EXT.get(r["strings"]["RENDER_FORMAT"], "wav")
        proj = self.s["project"]["name"]
        mode = r["settings"]["RENDER_SETTINGS"]
        if "$track" in pat and (mode & 3 in (1, 2) or mode & 128):
            ts = [t for t in self.s["tracks"] if t["selected"]] if mode & 128 else self.s["tracks"]
            return [f"{folder}/{pat.replace('$project', proj).replace('$track', t['name'])}.{ext}" for t in ts]
        return [f"{folder}/{pat.replace('$project', proj).replace('$track', 'Master')}.{ext}"]

    def _op_render_set(self, a):
        r = self.s["render"]
        r["settings"].update(a.get("settings") or {})
        r["strings"].update({k: str(v) for k, v in (a.get("strings") or {}).items()})
        return self._ok(set=len(a.get("settings") or {}) + len(a.get("strings") or {}))

    def _op_render_run(self, a):
        if self.render_fail:
            return error("refused", self.render_fail)
        targets = self._render_targets()
        self.rendered.append(targets)
        self.s["files"] += targets
        if self.write_render_files:
            for t in targets:
                Path(t).parent.mkdir(parents=True, exist_ok=True)
                Path(t).write_bytes(b"RIFF....")
        return self._ok(action=42230, summary="mock render, -14.0 LUFS", stats="")

    def _op_probe_fader(self, a):
        return self._ok(**copy.deepcopy(self.probe_result))

    # ---- batch 2 part 2 ----
    def add_item(self, track: str, file: str, pos: float = 0.0, length: float = 1.0, startoffs: float = 0.0, vol: float = 1.0,
                 channels: int = 1, samplerate: int = 48000, **extra) -> dict:
        """Test helper: an audio item on a track. `file` is a real WAV the analysis can read."""
        t = next(t for t in self.s["tracks"] if t["name"] == track)
        it = {"guid": f"{{I{next(_guid):04d}}}", "track": t["guid"], "pos": pos, "len": length, "startoffs": startoffs, "vol": vol,
              "take_vol": 1.0, "playrate": 1.0, "mute": False, "fadein": 0.0, "fadeout": 0.0, "locked": False, "file": file,
              "source_type": "WAVE", "channels": channels, "samplerate": samplerate, "stretch_markers": 0, "take_fx": 0,
              "section": False, "reversed": False, "empty": False, "selected": False, "midi": False}
        it.update(extra)
        self.s["items"].append(it)
        return it

    def add_midi_item(self, track: str, notes: list[tuple], pos: float = 0.0, length: float = 8.0, ppq: int = 960, **extra) -> dict:
        """Test helper: a MIDI item. notes: (start_ppq, end_ppq, pitch, vel[, muted]) with ppq 0 at the item start. 120 bpm 4/4."""
        it = self.add_item(track, "", pos=pos, length=length, source_type="MIDI", midi=True, **extra)
        it["ppq"] = ppq
        it["notes"] = [{"s": float(n[0]), "e": float(n[1]), "p": int(n[2]), "v": int(n[3]), "mu": bool(n[4]) if len(n) > 4 else False,
                        "ch": 0, "sel": False} for n in notes]
        return it

    @staticmethod
    def _notes_hash(it):
        return f"{len(it['notes'])}:" + str(hash(tuple((n["s"], n["e"], n["p"], n["v"], n["mu"]) for n in it["notes"])) % 2147483647)

    def _read_notes(self, a):
        out = []
        for g in a["items"]:
            it = self._item(g)
            if not it:
                return error("not_found", f"item not found: {g}")
            if not it.get("midi"):
                return error("refused", "that item has no MIDI take")
            ppq, spq = it["ppq"], 60.0 / self.s["tempo"]["bpm"]
            notes = []
            for i, n in enumerate(it["notes"]):
                qn = it["pos"] / spq + n["s"] / ppq
                t = it["pos"] + n["s"] / ppq * spq
                notes.append([i, n["s"], n["e"], n["ch"], n["p"], n["v"], n["mu"], n["sel"], qn, t, spq, (qn // 4) * 4])
            out.append({"item": g, "ppq_per_qn": ppq, "hash": self._notes_hash(it), "notes": notes, "pos": it["pos"], "len": it["len"],
                        "start_ppq": 0.0})
        return self._ok(takes=out)

    def _op_create_midi_item(self, a):
        t = self._t(a["guid"])
        if not t:
            return error("not_found", a["guid"])
        bpm = self.s["tempo"]["bpm"]
        it = self.add_midi_item(t["name"], [(n[0] * 960, (n[0] + n[1]) * 960, n[2], n[3]) for n in a.get("notes", [])],
                                pos=a["pos"], length=a["len"])
        return self._ok(item=it["guid"], notes=len(it["notes"]), bpm=bpm)

    def _op_write_notes(self, a):
        for e in a["edits"]:
            it = self._item(e["item"])
            if not it or not it.get("midi"):
                return error("not_found", "item not found")
            if self._notes_hash(it) != e["hash"]:
                return error("refused", "the notes changed since the plan was made")
            n = len(it["notes"])
            if any(not 0 <= s[0] < n for s in e.get("set", [])) or any(not 0 <= d < n for d in e.get("delete", [])):
                return error("bad_args", "no such note")
        set_n = dele = 0
        for e in a["edits"]:
            it = self._item(e["item"])
            for s_ in e.get("set", []):
                n = it["notes"][s_[0]]
                st, en, vel, mu = (list(s_) + [None] * 5)[1:5]
                if st is not None:
                    n["s"] = max(0.0, st)
                if en is not None:
                    n["e"] = en
                if vel is not None:
                    n["v"] = max(1, min(127, int(vel)))
                if mu is not None:
                    n["mu"] = bool(mu)
                set_n += 1
            for d in sorted(e.get("delete", []), reverse=True):
                it["notes"].pop(d)
                dele += 1
            it["notes"].sort(key=lambda n: n["s"])
        return self._ok(set=set_n, deleted=dele)

    def _real_items(self):
        return [i for i in self.s["items"] if "guid" in i]

    def _item(self, guid):
        return next((i for i in self._real_items() if i["guid"] == guid), None)

    def _list_items(self, a):
        gs = a.get("guids")
        ts = [self._t(g) for g in gs] if gs is not None else [t for t in self.s["tracks"] if t["selected"]]
        if None in ts:
            return error("not_found", "track not found")
        out = []
        for t in ts:
            for i in sorted((x for x in self._real_items() if x["track"] == t["guid"]), key=lambda x: x["pos"]):
                out.append({**copy.deepcopy(i), "track_name": t["name"]})
        return self._ok(items=out, tracks=[{"guid": t["guid"], "name": t["name"], "play_offset": t.get("play_offset", 0.0),
                                            "play_offset_flag": t.get("play_offset_flag", 0), "phase": t["phase"]} for t in ts])

    def _op_apply_edits(self, a):
        edits, pieces = a["edits"], {}
        if not edits:
            return error("bad_args", "edits must be a list")

        def check(spec):
            if isinstance(spec, str):
                return self._item(spec) is not None or f"item not found: {spec}"
            if isinstance(spec, dict) and spec.get("ref") in pieces and 1 <= spec.get("piece", 0) <= pieces[spec["ref"]]:
                return True
            return f"bad item reference {spec}"
        for n, e in enumerate(edits, 1):
            k = e.get("kind")
            if k == "item_split":
                r = check(e["item"])
                if r is not True:
                    return error("bad_args", f"edit {n}: {r}")
                if isinstance(e["item"], str):
                    it = self._item(e["item"])
                    prev = it["pos"]
                    for t in e["at"]:
                        if t <= prev or t >= it["pos"] + it["len"]:
                            return error("bad_args", f"edit {n}: split times must rise and lie inside the item")
                        prev = t
                pieces[e["id"]] = len(e["at"]) + 1
            elif k in ("item_set", "item_move", "item_trim", "item_delete"):
                r = check(e["item"])
                if r is not True:
                    return error("bad_args", f"edit {n}: {r}")
            elif k == "track_set":
                if not self._t(e["guid"]) or set(e.get("set", {})) - {"D_PLAY_OFFSET", "I_PLAY_OFFSET_FLAG", "B_PHASE"}:
                    return error("bad_args", f"edit {n}: bad track_set")
            elif k == "region_delete":
                pass
            elif k == "stretch_markers":
                r = check(e["item"])
                if r is not True or not e.get("markers"):
                    return error("bad_args", f"edit {n}: bad stretch_markers")
            else:
                return error("bad_args", f"edit {n}: unknown kind {k}")
        ctx, made = {}, {"split": 0, "set": 0, "moved": 0, "trimmed": 0, "deleted": 0, "tracks": 0, "regions": 0}

        def get(spec):
            return self._item(spec if isinstance(spec, str) else ctx[spec["ref"]][spec["piece"] - 1])
        for e in edits:
            k = e["kind"]
            if k == "item_split":
                it = get(e["item"])
                guids = [it["guid"]]
                for t in sorted(e["at"], reverse=True):
                    right = {**it, "guid": f"{{I{next(_guid):04d}}}", "pos": t, "len": it["pos"] + it["len"] - t,
                             "startoffs": it["startoffs"] + (t - it["pos"]) * it["playrate"], "fadein": 0.0}
                    it["len"], it["fadeout"] = t - it["pos"], 0.0
                    self.s["items"].append(right)
                    guids.insert(1, right["guid"])
                    made["split"] += 1
                ctx[e["id"]] = guids
            elif k == "item_set":
                it = get(e["item"])
                if e.get("vol_mul") is not None:
                    it["vol"] *= e["vol_mul"]
                if e.get("fade_in") is not None:
                    it["fadein"] = e["fade_in"]
                if e.get("fade_out") is not None:
                    it["fadeout"] = e["fade_out"]
                made["set"] += 1
            elif k == "item_move":
                it = get(e["item"])
                it["pos"] = max(0.0, it["pos"] + e["delta_s"])
                made["moved"] += 1
            elif k == "item_trim":
                it = get(e["item"])
                lft, rgt = e.get("left_s", 0), e.get("right_s", 0)
                if lft + rgt < it["len"]:
                    it["pos"] += lft
                    it["len"] -= lft + rgt
                    it["startoffs"] += lft * it["playrate"]
                    made["trimmed"] += 1
            elif k == "item_delete":
                it = get(e["item"])
                self.s["items"].remove(it)
                made["deleted"] += 1
            elif k == "track_set":
                t = self._t(e["guid"])
                for key, v in e["set"].items():
                    if key == "B_PHASE":
                        t["phase"] = bool(v)
                    else:
                        t[{"D_PLAY_OFFSET": "play_offset", "I_PLAY_OFFSET_FLAG": "play_offset_flag"}[key]] = v
                made["tracks"] += 1
            elif k == "stretch_markers":
                it = get(e["item"])
                it.setdefault("stretch_list", []).extend([list(m) for m in e["markers"]])
                it["stretch_markers"] = len(it["stretch_list"])
                made["stretch"] = made.get("stretch", 0) + len(e["markers"])
            elif k == "region_delete":
                keep = [m for m in self.s["markers"] if not m["name"].startswith(e["prefix"])]
                made["regions"] += len(self.s["markers"]) - len(keep)
                self.s["markers"] = keep
        return self._ok(**made)

    def _op_review_markers(self, a):
        cleared = added = 0
        if a.get("clear_prefix"):
            keep = [m for m in self.s["markers"] if not m["name"].startswith(a["clear_prefix"])]
            cleared = len(self.s["markers"]) - len(keep)
            self.s["markers"] = keep
        for r in a.get("regions", []):
            if not r.get("marker") and r["end"] <= r["start"]:
                return error("bad_args", "bad region")
            self.s["markers"].append({"name": r["name"], "pos": r["start"], "end": None if r.get("marker") else r["end"],
                                      "region": not r.get("marker"),
                                      "number": len(self.s["markers"]) + 1 + added})
            added += 1
        return self._ok(cleared=cleared, added=added)

    def _op_add_eq_bands(self, a):
        groups = a.get("tracks") or [{"guid": a.get("guid"), "bands": a.get("bands")}]
        fx = a.get("fx", "ReaEQ")
        for g in groups:
            t = self._t(g["guid"])
            if not t:
                return error("not_found", str(g["guid"]))
            if not g.get("bands"):
                return error("bad_args", "bands must be a list")
            if not any(f["name"] == fx for f in t["fx"]) and not a.get("ensure_fx"):
                return error("not_found", f"{fx} not on track")
        out = []
        for g in groups:
            t = self._t(g["guid"])
            if not any(f["name"] == fx for f in t["fx"]):
                r = self._op_add_fx({"guid": g["guid"], "fx": fx})
                if not r["ok"]:
                    return r
            done = []
            for b in g["bands"]:
                r = self._op_add_eq_band({"guid": g["guid"], "fx": fx, **b})
                if not r["ok"]:
                    return r
                done.append({"band": r["result"]["band"]})
            out.append({"track": t["name"], "bands": done})
        return self._ok(tracks=out)

    def _op_mic_baseline_set(self, a):
        self.s["mic_baseline"] = a["data"]
        return self._ok(saved=len(a["data"]))

    def _op_open_project_in_tab(self, a):
        return error("refused", "mock cannot open projects")

    def _op_copy_fx(self, a):
        tgt = next((o for o in self.others if o["project"]["guid"] == a["target_project"]), None)
        if not tgt:
            return error("not_found", "target project not open")
        n = 0
        for pr in a["pairs"]:
            src = self._t(pr["src"])
            dst = next((t for t in tgt["tracks"] if t["guid"] == pr["dst"]), None)
            if not src or not dst:
                return error("not_found", "pair track missing")
            if a.get("replace_existing"):
                dst["fx"] = []
            dst["fx"] += copy.deepcopy(src["fx"])
            n += len(src["fx"])
        return self._ok(fx_copied=n)

    def _op_apply_organization(self, a):
        by = {t["guid"]: t for t in self.s["tracks"]}
        new = []
        for e in a["order"]:
            t = by[e["guid"]] if "guid" in e else _track(e["new_folder"])
            t["depth"] = e.get("depth", 0)
            if "color" in e:
                t["color"] = e["color"]
            new.append(t)
        self.s["tracks"] = new
        return self._ok(tracks=len(new))
