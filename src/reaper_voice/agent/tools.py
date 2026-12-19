"""Typed tools (PLAN section 4). Every tool returns {ok, summary, ...} and never raises."""
from __future__ import annotations

import re
import time
from datetime import date
from pathlib import PurePosixPath
from typing import Callable, Literal

from ..config import Settings
from ..matching import projects as pm
from ..matching import filters
from ..matching.fx import Catalog, fx_defaults, parse_entry, resolve_fx, resolve_fx_entry
from ..focus import PRONOUNS, REPEAT_TOOLS, Focus
from ..matching.targeting import split_candidates
from ..matching.tracks import Resolution, answer_choice, answer_is_final, resolve, spoken_names
from ..matching.words import cfg as _words_cfg
from ..safety.confirm import ConfirmState
from ..safety.plan import Plan, PlanStore, organization_plan
from ..timing import StageTimer
from .tools_batch1 import Batch1
from .tools_batch2_audio import Batch2Audio
from .tools_batch2_edit import Batch2Edit
from .tools_batch2_session import Batch2Session
from .tools_batch3_plugin import Batch3A
from .tools_batch3_studio import Batch3B
from .tools_batch3_project import Batch3C

RECORDING_OK = {"transport_control", "manage_marker", "set_metronome", "get_project_summary", "list_tracks",
                "record_control", "confirm_pending", "edit_action"}
CHOICE_SECONDS = 30.0
UNSAFE_NAME = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
DATE_TAIL = re.compile(r"[_\- ]?\d{4}-\d{2}-\d{2}$")


def build_save_path(project_path: str, today: date, fmt: str = "%Y-%m-%d", name: str | None = None,
                    where: str = "same_folder") -> str:
    """<stem>_<date>.RPP. A stem that already ends in a date gets that date replaced."""
    p = PurePosixPath(project_path)
    stem = name or DATE_TAIL.sub("", p.stem)
    stem = stem if name else f"{stem}_{today.strftime(fmt)}"
    folder = p.parent / stem if where == "new_folder" else p.parent
    return str(folder / f"{stem}.RPP")


def safe_name(name: str, default: str = "Untitled") -> str:
    """File-name stem: no path characters, no leading dots, no .RPP tail."""
    s = UNSAFE_NAME.sub("_", name or "").strip(" .")
    s = re.sub(r"\.rpp$", "", s, flags=re.I).strip(" .")
    return s or default


def _with_suffix(path: str, n: int) -> str:
    p = PurePosixPath(path)
    return str(p.with_name(f"{p.stem}_{n}{p.suffix}"))


class Toolbox(Batch1, Batch2Session, Batch2Audio, Batch2Edit, Batch3A, Batch3B, Batch3C):
    def __init__(self, client, settings: Settings | None = None, clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], date] = date.today):
        self.client, self.cfg = client, settings or Settings()
        self.confirm = ConfirmState(self.cfg.confirm_timeout_s, clock)
        self.plans = PlanStore()
        self.today = today
        self.timer = StageTimer()
        self.calls: list[tuple[str, dict]] = []
        self._installed_fx: Catalog | None = None
        self.focus = Focus(clock)
        self.usage: dict[str, int] = {}              # guid -> times a command named this track (orders the Whisper vocabulary)
        self.trace: list[dict] = []                 # how the current tool call's words became tracks (utterance log)
        self.run_log: list[dict] = []               # every tool call of the current spoken command, with its trace
        self.choice: dict | None = None             # a pending "which one?": {tool, args, query, guids, expires}
        self._clock = clock
        self._tool = ""
        self._notes: list[str] = []
        self._touched: list[dict] = []
        self.said = ""                              # the normalised words of the current command (set by main.handle)
        self._init_batch2()
        self._init_batch3a()

    # ---------- plumbing ----------
    def _state(self) -> dict:
        return self.client.get_state()

    def _w(self, op: str, args: dict, label: str | None = None) -> dict:
        with self.timer.stage("reaper"):
            return self.client.call(op, args, label)

    @staticmethod
    def _fail(summary: str, **kw) -> dict:
        return {"ok": False, "summary": summary, **kw}

    @staticmethod
    def _done(summary: str, **kw) -> dict:
        return {"ok": True, "summary": summary, **kw}

    def _err(self, resp: dict) -> dict:
        e = resp.get("error", {})
        return self._fail(f"REAPER said no: {e.get('message', 'unknown error')}", error=e.get("code"))

    def _confirm(self, summary: str, run: Callable[[], dict], plan_id: str | None = None, timeout_s: float | None = None) -> dict:
        self.confirm.set(summary, run, plan_id, timeout_s)
        return {"ok": False, "needs": "confirm", "summary": summary + " Yes?", "plan_id": plan_id}

    def _recording_block(self, tool: str, st: dict) -> dict | None:
        if st["transport"] == "recording" and tool not in RECORDING_OK:
            return self._fail("Recording is running. Stop first, then I can edit.", needs="stop_recording")
        return None

    # ---------- targets: the one door every tool uses ----------
    def _note_resolution(self, query: str, r: Resolution, st: dict, scope: str | None = None) -> None:
        """What the words became, for the utterance log."""
        hit = r.tracks or r.candidates
        self.trace.append({"query": query, "status": r.status, "why": r.why, "scope": scope or r.scope, "folder": r.folder,
                           "tracks": spoken_names(hit, st["tracks"]), "scores": r.scores})

    def _is_fx(self, text: str) -> bool:
        r = resolve_fx_entry(text, self._fx_list(), "", None, self.cfg.fx_default_style)
        return bool(r.entry or r.candidates)

    def _split_target(self, track, fx, st, default: str | None = None):
        """"the heq on the kick tracks" -> ("the kick tracks", "heq"). Words that are not "effect, preposition, tracks"
        pass through. An effect given as its own argument beats one found in the words (default counts as not given)."""
        if not isinstance(track, str):
            return track, fx
        for f, trk in split_candidates(track):
            if resolve(trk, st["tracks"], self.focus.guids()).status != "none" and self._is_fx(f):
                self.trace.append({"split": track, "tracks": trk, "fx": f})
                return trk, (fx if fx and fx != default else f)
        return self._tracks_with_fx(track, fx, st, default)

    _QUANT = re.compile(r"^(?:(?:all|every|each|both)\s+)?(?:of\s+)?(?:(?:the|my)\s+)?", re.I)

    def _tracks_with_fx(self, track: str, fx, st: dict, default: str | None):
        """"all heqs", "every pro q": words that are a plugin and no track = every track that has that plugin."""
        if resolve(track, st["tracks"], self.focus.guids()).status != "none":
            return track, fx
        said = self._QUANT.sub("", track.strip())
        for f in (said, said[:-1] if said.endswith("s") else said):
            if f and self._is_fx(f):
                have = [t for t in st["tracks"] if self._fx_index(t, f) is not None]
                if have:
                    self.trace.append({"split": track, "tracks": f"every track with {f}", "fx": f})
                    return ["guid:" + t["guid"] for t in have], (fx if fx and fx != default else f)
        return track, fx

    def _targets(self, targets, st) -> tuple[list[dict] | None, dict | None]:
        """Tracks for one or more spoken phrases. Plural, "all", "every", a folder name = the whole group. "Which one"
        only for a singular phrase that really ties, and it lists only the tied tracks."""
        names = [targets] if isinstance(targets, str) else list(targets)
        out: list[dict] = []
        for n in names:
            r = resolve(n, st["tracks"], self.focus.guids())
            if r.status == "ambiguous" and r.folder and self._tool not in _words_cfg()["tools"]["folder_asks"]:   # all children of the folder named
                said = ", ".join(spoken_names(r.candidates, st["tracks"]))
                self._notes.append(f"{r.folder} is a folder, so I used all {len(r.candidates)}: {said}.")
                r = Resolution("ok", r.candidates, group=True, score=r.score, scope="group", why="folder", folder=r.folder, scores=r.scores)
            self._note_resolution(n, r, st)
            if r.status == "ambiguous":
                c = spoken_names(r.candidates, st["tracks"])
                tail = " Say both, or which one." if r.folder or len(c) == 2 else ""
                return None, self._fail(f"Which one: {', '.join(c)}?{tail}", needs="choose", candidates=c, query=n,
                                        choice=[t["guid"] for t in r.candidates])
            if r.status == "none":
                if n.strip().lower() in PRONOUNS:
                    return None, self._fail(f"I do not know which track you mean by {n}. Say its name.", needs="retry")
                c = spoken_names(r.candidates, st["tracks"])
                return None, self._fail(f"I could not find a track called {n}." + (f" Closest: {', '.join(c)}." if c else ""),
                                        needs="retry", candidates=c)
            out += [t for t in r.tracks if t not in out]
        self._touched = out
        return out, None

    def _one(self, track: str, st) -> tuple[dict | None, dict | None]:
        """For arguments that must be exactly one track (a send's destination, a sidechain trigger, a pan)."""
        ts, err = self._targets(track, st)
        if err:
            return None, err
        if len(ts) != 1:
            c = spoken_names(ts, st["tracks"])
            return None, self._fail(f"That matches {len(ts)} tracks. Which one: {', '.join(c)}?", needs="choose", candidates=c,
                                    query=track, choice=[t["guid"] for t in ts])
        return ts[0], None

    def _fan(self, ts: list[dict], st: dict, what: str, one: Callable[[dict], dict]) -> dict:
        """Run `one` on every track. One track: just run. More than bulk_track_limit: one plan, one yes."""
        if len(ts) == 1:
            return one(ts[0])
        return self._bulk(ts, st, what, lambda: self._summed([one(t) for t in ts]))

    def _say(self, ts: list[dict], st: dict, limit: int = 4) -> str:
        c = spoken_names(ts[:limit], st["tracks"])
        return ", ".join(c) + ("..." if len(ts) > limit else "")

    def _guarded(self, tool: str):
        return self._recording_block(tool, self._state())

    # ---------- 4.1 spec tools ----------
    @staticmethod
    def _saved(st: dict) -> bool:
        """Project has a real file: the bridge's `saved` flag, else an absolute path (a bare name means unsaved)."""
        pr = st["project"]
        if "saved" in pr:
            return bool(pr["saved"])
        return bool(pr["path"]) and (PurePosixPath(pr["path"]).is_absolute() or bool(re.match(r"^[A-Za-z]:[/\\]", pr["path"])))

    def transport_control(self, action: Literal["play", "stop", "pause", "record", "rewind", "goto_start", "goto_end", "toggle_loop"]) -> dict:
        """Control the transport: play, stop, pause, record, rewind, go to start or end, toggle loop."""
        st = self._state()
        if action == "record" and st["transport"] == "recording":
            return self._done("Already recording.", changed=False)
        if action == "record" and not self._saved(st):
            return self._unsaved_record()
        r = self._w("transport", {"action": action}, f"Voice: {action}")
        return self._done(f"{action} done.") if r["ok"] else self._err(r)

    @staticmethod
    def _unsaved_record() -> dict:
        return {"ok": False, "summary": "This project has no file yet. Save it first, then record. Say: save the project.",
                "needs": "save_project", "error": "needs_save"}

    def set_track_state(self, track: str, state: Literal["mute", "unmute", "solo", "unsolo", "arm", "disarm"]) -> dict:
        """Mute, unmute, solo, unsolo, arm or disarm a track or group (name, group like drums, 'all', 'selected', or 'track 3')."""
        st = self._state()
        if b := self._recording_block("set_track_state", st):
            return b
        ts, err = self._targets(track, st)
        if err:
            return err
        r = self._w("set_track_state", {"guids": [t["guid"] for t in ts], "state": state}, f"Voice: {state} {track}")
        names = self._say(ts, st)
        return self._done(f"{state} {names}.", tracks=[t["name"] for t in ts]) if r["ok"] else self._err(r)

    def set_track_volume_db(self, track: str, db: float, mode: Literal["absolute", "relative"] = "absolute") -> dict:
        """Set a track's volume in dB, absolute or relative to the current value."""
        return self._volume([track], db, mode)

    def adjust_volume_db(self, targets: list[str] | str, delta_db: float, move_automation: bool = False) -> dict:
        """Turn tracks up or down by delta_db (relative). Use for "bring X down a bit", "turn the drums up".

        Args:
            targets: Track name or group word as the user said it, e.g. "vocals".
            delta_db: Change in dB. Down is negative: a bit = -1, slightly = -0.5, a lot = -3.
            move_automation: True only when the user says "move the automation": the volume envelope points move instead.
        """
        return self._volume(targets, delta_db, "relative", move_automation)

    def _volume(self, targets, db: float, mode: str, move_automation: bool = False) -> dict:
        st = self._state()
        if b := self._recording_block("set_track_volume_db", st):
            return b
        ts, err = self._targets(targets, st)
        if err:
            return err
        if mode == "relative":
            method = "automation" if move_automation else self.cfg.gain_method
            if method == "automation":
                if (auto := self._automation_volume(ts, db)) is not None:
                    return auto
            elif method != "fader":
                return self._trim_gain(ts, db, method)
        c = self.cfg
        edits, big = [], False
        for t in ts:
            new = t["vol_db"] + db if mode == "relative" else db
            new = max(c.volume_min_db, min(c.volume_max_db, new))
            big |= abs(new - t["vol_db"]) > c.big_move_db or (mode == "absolute" and new > c.big_move_db)
            edits.append({"guid": t["guid"], "db": round(new, 3)})
        label = f"Voice: {', '.join(t['name'] for t in ts[:3])} {db:+g} dB"
        said = self._say(ts, st, 3)

        def run():
            r = self._w("set_track_volume", {"tracks": edits}, label)
            return self._done(f"Volume set on {len(edits)} track(s): {said}.", edits=edits) if r["ok"] else self._err(r)
        if big or len(ts) > c.bulk_track_limit:
            why = "big move" if big else f"{len(ts)} tracks"
            return self._confirm(f"{why}: change volume by {db:+g} dB on {len(ts)} track(s) ({said}...).", run)
        return run()

    def set_track_pan(self, track: str, pan: float, mode: Literal["absolute", "relative"] = "absolute") -> dict:
        """Pan one track, -1.0 (hard left) to 1.0 (hard right). "Pan the overheads hard left and right" = OH L -1.0, OH R 1.0."""
        st = self._state()
        if b := self._recording_block("set_track_pan", st):
            return b
        t, err = self._one(track, st)
        if err:
            return err
        new = max(-1.0, min(1.0, t["pan"] + pan if mode == "relative" else pan))
        r = self._w("set_track_pan", {"tracks": [{"guid": t["guid"], "pan": new}]}, f"Voice: pan {t['name']} {new:+g}")
        return self._done(f"{t['name']} pan {new:+g}.", pan=new) if r["ok"] else self._err(r)

    def manage_marker(self, action: Literal["add", "delete", "goto", "rename", "next", "prev", "region_add", "region_from_selection",
                                            "region_from_items", "region_from_markers", "region_rename", "region_delete", "region_goto"],
                      name: str | None = None, position: str | None = None, end: str | None = None) -> dict:
        """Add, delete, jump to, rename or step between markers, and make, rename, delete or jump to regions. For rename, position is the old name. Regions: "make a region called verse from bar 9 to bar 17" = region_add, name verse, position "bar 9", end "bar 17". "Make a region from the time selection called chorus" = region_from_selection. "Make a region from the selected items" = region_from_items. "Region from marker a to marker b" = region_from_markers, position a, end b. "Rename the region verse to intro" = region_rename, position verse, name intro. "Delete the region verse" = region_delete, name verse. "Go to the region chorus" = region_goto."""
        if action.startswith("region_"):
            if action != "region_goto" and (b := self._recording_block("manage_marker", self._state())):
                return b
            return self._region(action, name, position, end)
        r = self._w("marker", {"action": action, "name": name, "position": position}, f"Voice: marker {action} {name or ''}".strip())
        return self._done(f"marker {action}" + (f" {name}" if name else "") + ".") if r["ok"] else self._err(r)

    def edit_action(self, action: Literal["undo", "redo", "split", "delete_selection", "save", "select_all", "unselect_all"]) -> dict:
        """Undo, redo, split, delete selection, save, select all, unselect all."""
        st = self._state()
        if action in ("split", "delete_selection", "select_all", "unselect_all", "save") and (b := self._recording_block("edit_action", st)):
            return b
        if action == "delete_selection":
            return self._confirm("Delete the selected items.", lambda: self._edit("delete_selection"))
        return self._edit(action)

    def _edit(self, action: str) -> dict:
        r = self._w("edit_action", {"action": action}, None if action in ("undo", "redo") else f"Voice: {action}")
        return self._done(f"{action} done.") if r["ok"] else self._err(r)

    def get_project_summary(self, detail: Literal["brief", "tracks", "fx"] = "brief") -> dict:
        """Summarize the project: brief, per-track, or with FX names."""
        st = self._state()
        ts = st["tracks"]
        out = {"project": st["project"]["name"], "tracks": len(ts), "transport": st["transport"],
               "metronome": st["metronome"], "armed": [t["name"] for t in ts if t["armed"]],
               "muted": [t["name"] for t in ts if t["muted"]], "soloed": [t["name"] for t in ts if t["soloed"]]}
        if detail in ("tracks", "fx"):
            out["track_list"] = [{"name": t["name"], "vol_db": t["vol_db"], "pan": t["pan"], **({"fx": t["fx"]} if detail == "fx" else {})} for t in ts]
        return self._done(f"{out['project']}: {len(ts)} tracks, {st['transport']}, {len(out['armed'])} armed.", **out)

    # ---------- 4.3 FX ----------
    def _fx_list(self) -> Catalog:
        """Every installed plugin, every format and variant. Failure is not cached: the next call asks again."""
        if self._installed_fx is None:
            r = self._w("list_installed_fx", {})
            if not r["ok"]:
                return Catalog([])
            self._installed_fx = Catalog.from_reply(r["result"])
        return self._installed_fx

    def _track_channels(self, t: dict) -> int | None:
        """Channel count of the track's first item (else its record input). None when unknown."""
        r = self._w("track_channels", {"guid": t["guid"]})
        return r["result"].get("channels") if r["ok"] else None

    def _resolve_fx_for(self, query: str, t: dict):
        """Resolution for a spoken FX name on a track: variant from the words, else the track's channels, else its name."""
        cat = self._fx_list()
        res = resolve_fx_entry(query, cat, t["name"], None, self.cfg.fx_default_style)
        spoken = re.search(r"\b(mono|stereo)\b", query, re.I)
        if res.entry and not spoken and len({e.variant for e in cat.groups.get(res.entry.key, [])}) > 1:
            ch = self._track_channels(t)
            if ch:
                res = resolve_fx_entry(query, cat, t["name"], ch, self.cfg.fx_default_style)
        return res

    def add_fx(self, track: str, fx_name: str, position: Literal["end", "start", "before_eq"] = "end",
               preset: str | None = None, open_ui: bool = False) -> dict:
        """Add an FX to a track or a group by spoken name (e.g. 'reaeq', 'h eq', 'pro q', 'compressor'). "The drum tracks", "all the vocals" = every one of them: pass the words as said. Mono or stereo is picked from each track."""
        st = self._state()
        if b := self._recording_block("add_fx", st):
            return b
        track, fx_name = self._split_target(track, fx_name, st)
        ts, err = self._targets(track, st)
        if err:
            return err
        plan = []
        for t in ts:
            res = self._resolve_fx_for(fx_name, t)
            if res.candidates:
                return self._fail(f"Which one: {', '.join(res.candidates)}?", needs="choose", candidates=res.candidates)
            if not res.entry:
                return self._fail(f"I could not find an effect called {fx_name}.", needs="retry")
            plan.append((t, res.entry))

        def run():
            done, bad = [], None
            for t, e in plan:
                r = self._add_fx_to(t, e, position, preset, open_ui, len(plan) > 1)
                if not r["ok"]:
                    if len(plan) == 1:
                        return r
                    bad = bad or r
                else:
                    done.append(t["name"])
            if len(plan) == 1:
                return r
            if bad:
                return self._fail(f"Added {plan[0][1].name} to {len(done)} of {len(plan)} tracks. {bad['summary']}", tracks=done)
            return self._done(f"Added {plan[0][1].name} to {len(done)} tracks.", fx=plan[0][1].name, tracks=done)
        risky = any(re.search(p, e.base, re.I) for _, e in plan[:1] for p in fx_defaults().get("ask_first", {}).get("patterns", []))
        if len(plan) > 1 and (risky or len(plan) > self.cfg.bulk_track_limit):
            said = spoken_names(ts, st["tracks"])
            return self._confirm(f"Add {plan[0][1].name} to {len(ts)} tracks: {', '.join(said)}.", run)
        if risky:
            return self._confirm(f"{plan[0][1].name} is an Intel-only or licence-heavy plugin. Add it to {plan[0][0]['name']}.", run)
        return run()

    def _add_fx_to(self, t: dict, e, position: str, preset: str | None, open_ui: bool, batch: bool = False) -> dict:
        win = self.cfg.fx_window_batch if batch else self.cfg.fx_window_single
        r = self._w("add_fx", {"guid": t["guid"], "fx": e.raw, "position": position, "preset": preset, "open_ui": open_ui,
                               "fx_window": win},
                    f"Voice: add {e.name} to {t['name']}")
        if not r["ok"]:
            return self._err(r)
        out = r["result"]
        if out.get("offline"):
            return self._fail(f"{e.name} was added to {t['name']} but it is offline. It did not load.", fx=e.name, **out)
        fmt = f" ({e.format})" if e.format else ""
        return self._done(f"Added {e.name}{fmt} to {t['name']}.", fx=e.name, track=t["name"], format=e.format, **out)

    def add_eq_band(self, track: str, fx: str = "ReaEQ",
                    band_type: Literal["highpass", "lowpass", "lowshelf", "highshelf", "band", "notch"] = "highpass",
                    freq_hz: float | None = None, gain_db: float | None = None, q: float | None = None) -> dict:
        """Add an EQ band (e.g. a high pass filter) to a ReaEQ on a track. Adds ReaEQ if missing."""
        st = self._state()
        if b := self._recording_block("add_eq_band", st):
            return b
        track, fx = self._split_target(track, fx, st, default="ReaEQ")
        ts, err = self._targets(track, st)
        if err:
            return err
        if band_type in ("highpass", "lowpass"):
            return self._filter_bands(ts, st, band_type, self._named_eq(fx), freq_hz, gain_db, q)
        fx_name = resolve_fx(fx, self._fx_list()) or fx
        banded = [k for k, v in fx_defaults().items() if isinstance(v, dict) and v.get("bands")]
        if fx_name not in banded:
            return self._fail(f"I can only add filter bands to {', '.join(banded)}. For {fx}, set its own parameters instead.", needs="stop")
        return self._fan(ts, st, f"Add a {band_type} band on {len(ts)} tracks",
                         lambda t: self._reaeq_band(t, fx_name, band_type, freq_hz, gain_db, q))

    def _reaeq_band(self, t: dict, fx_name: str, band_type: str, freq_hz, gain_db, q) -> dict:
        if fx_name not in t["fx"]:
            a = self.add_fx("guid:" + t["guid"], fx_name)
            if not a["ok"]:
                return a
        d = fx_defaults().get(fx_name, {}).get("bands", {}).get(band_type, {})
        args = {"guid": t["guid"], "fx": fx_name, "band_type": band_type,
                "freq_hz": freq_hz if freq_hz is not None else (self.cfg.hpf_default_hz if band_type == "highpass" else d.get("freq_hz")),
                "gain_db": gain_db if gain_db is not None else d.get("gain_db"), "q": q if q is not None else d.get("q")}
        if band_type == "highpass":
            args["slope_db_oct"] = self.cfg.hpf_slope_db_oct
        r = self._w("add_eq_band", args, f"Voice: {band_type} on {t['name']}")
        if not r["ok"]:
            return self._err(r)
        return self._done(f"Added {band_type} at {args['freq_hz']:g} Hz on {t['name']} ({fx_name}).", track=t["name"],
                          **r["result"], **{k: v for k, v in args.items() if k != "guid"})

    # ---------- filters on the EQ the user named (or already has) ----------
    def _named_eq(self, fx) -> str | None:
        """The plugin the user named for a filter, or None = "the EQ" (whatever EQ the track has, else ReaEQ).
        The model's default fx is ReaEQ: it only counts as named when the words say ReaEQ."""
        f = (fx or "").strip()
        if not f or f.lower() in fx_defaults()["category_words"]["eq"]:
            return None
        if f.lower().replace(" ", "") == "reaeq" and not re.search(r"\brea\s?-?\s?e\s?-?\s?q\b", self.said):
            return None
        return f

    def _fx_label(self, said: str) -> str:
        e = resolve_fx_entry(said, self._fx_list(), "", None, self.cfg.fx_default_style).entry
        return e.base if e else said

    def _is_eq(self, fx_name: str) -> bool:
        base = parse_entry(fx_name).base
        return bool(filters.table(fx_name) or base == "ReaEQ" or re.search(filters.eq_names(), base.lower()))

    def _filter_target(self, t: dict, named: str | None, kind: str) -> tuple[str, int | None]:
        """How to put this filter on track t: plugin (its own parameters), reaeq (ReaEQ band), nofilter (an EQ with no
        usable filter parameters), missing (the named plugin is not on the track)."""
        if named:
            i = self._fx_index(t, named)
            if i is None:                       # ReaEQ said by name is added when missing; any other plugin is never added
                return ("reaeq", None) if named.lower().replace(" ", "") == "reaeq" else ("missing", None)
        else:
            i = next((n for n, f in enumerate(t["fx"]) if self._is_eq(f)), None)
            if i is None:
                return "reaeq", None
        if parse_entry(t["fx"][i]).base == "ReaEQ":
            return "reaeq", i
        pr = self._w("get_fx_params", {"guid": t["guid"], "fx_index": i, "names_only": True})      # names only: no writes
        names = [p["name"] for p in pr["result"]["params"]] if pr["ok"] else []
        return ("plugin" if kind in filters.filter_map(t["fx"][i], names) else "nofilter"), i

    def _plugin_filter(self, t: dict, i: int, kind: str, freq: float) -> dict:
        """Set the filter with the plugin's own parameters. The reply is built from what REAPER reports back."""
        fx = t["fx"][i]
        pr = self._w("get_fx_params", {"guid": t["guid"], "fx_index": i, "names_only": True})
        if not pr["ok"]:
            return self._err(pr)
        m = filters.filter_map(fx, [p["name"] for p in pr["result"]["params"]])[kind]
        label = filters.LABEL[kind]
        shown = []
        for key, val in (("freq", freq), ("on", 1)):
            if key not in m:
                continue
            r = self._w("set_fx_param", {"guid": t["guid"], "fx_index": i, "param": m[key], "value": val}, f"Voice: {label.lower()} on {t['name']}")
            if not r["ok"]:
                return self._err(r)
            shown.append((key, str(r["result"].get("display", "")).strip()))
        d = dict(shown)
        if "on" in d and not d["on"].lower().startswith("on"):
            return self._fail(f"I set {fx} on {t['name']} but its {m['on']} switch reads {d['on'] or 'empty'}, not On.", needs="retry")
        self.focus.touch_fx(t, i, fx, m["freq"])
        at = f" at {d['freq']}" if d.get("freq") else ""
        return self._done(f"{label} on {t['name']}: {fx}{at}.", track=t["name"], fx=fx, fx_index=i, param=m["freq"], display=d.get("freq"))

    def _filter_bands(self, ts: list[dict], st: dict, band_type: str, named: str | None, freq_hz, gain_db, q) -> dict:
        kind = "hp" if band_type == "highpass" else "lp"
        freq = freq_hz if freq_hz is not None else (self.cfg.hpf_default_hz if kind == "hp" else fx_defaults()["ReaEQ"]["bands"]["lowpass"]["freq_hz"])
        label = filters.LABEL[kind]

        def run():
            plan = [(t, *self._filter_target(t, named, kind)) for t in ts]
            ok, bad, nof = [], [], []
            for t, how, i in plan:
                if how == "missing":
                    bad.append(self._fail(f"{t['name']} has no {self._fx_label(named)}.", needs="retry"))
                elif how == "nofilter":
                    nof.append((t, i))
                else:
                    r = self._plugin_filter(t, i, kind, freq) if how == "plugin" else self._reaeq_band(t, "ReaEQ", band_type, freq_hz, gain_db, q)
                    (ok if r["ok"] else bad).append(r)
            if not nof and len(ok) + len(bad) == 1:
                return (ok or bad)[0]
            said = [r["summary"] for r in ok] if len(ok) <= 3 else [f"{label} on {len(ok)} tracks: {', '.join(r['track'] for r in ok)}."]
            parts = said + [r["summary"] for r in bad]
            if nof:
                names = ", ".join(spoken_names([t for t, _ in nof], st["tracks"]))
                plug = ", ".join(sorted({t["fx"][i] for t, i in nof}))

                def add_reaeq():
                    rs = [self._reaeq_band(t, "ReaEQ", band_type, freq_hz, gain_db, q) for t, _ in nof]
                    return self._summed(rs) if len(rs) > 1 else rs[0]
                c = self._confirm(" ".join(parts + [f"{plug} on {names} has no {label.lower()} setting I can use. Add a ReaEQ after it for the {label.lower()}?"]), add_reaeq)
                c["tracks"] = [r.get("track") for r in ok]
                return c
            if bad:
                return self._fail(" ".join(parts), needs=bad[0].get("needs"), tracks=[r.get("track") for r in ok])
            return self._done(" ".join(parts), tracks=[r.get("track") for r in ok])
        return self._bulk(ts, st, f"Add a {band_type} on {len(ts)} tracks", run) if len(ts) > 1 else run()

    # ---------- filter off (the plugin stays) ----------
    def remove_filter(self, track: str, kind: Literal["hp", "lp"] = "hp", fx: str | None = None) -> dict:
        """Turn the high pass (kind hp) or low pass (lp) off on the EQ that has it: the plugin's own On switch (H-EQ), or the
        ReaEQ band disabled. The plugin is NOT removed. Words: "remove / turn off / disable the high pass on X"."""
        st = self._state()
        if b := self._recording_block("remove_filter", st):
            return b
        track, fx = self._split_target(track, fx, st)
        ts, err = self._targets(track, st)
        if err:
            return err
        label = filters.LABEL[kind]

        def run():
            ok, none, bad = [], [], []
            for t in ts:
                r = self._filter_off(t, fx, kind)
                (ok if r["ok"] else none if r.get("needs") == "none" else bad).append(r)
            names = [r["track"] for r in ok]
            said = [f"{label} off on {', '.join(names)}." if len(names) <= 3 else f"{label} off on {len(names)} tracks: {', '.join(names)}."] if ok else []
            if none:
                said.append(f"{', '.join(r['track'] for r in none)} has no {label.lower()}." if len(none) <= 3 else f"{len(none)} tracks have no {label.lower()}.")
            said += [r["summary"] for r in bad]
            if ok and not bad:
                return self._done(" ".join(said), tracks=names)
            return self._fail(" ".join(said), needs="retry", tracks=names)
        return self._bulk(ts, st, f"Turn the {label.lower()} off on {len(ts)} tracks", run) if len(ts) > 1 else run()

    def _filter_off(self, t: dict, named: str | None, kind: str) -> dict:
        label = filters.LABEL[kind]
        if named and self._fx_index(t, named) is None:
            return self._fail(f"{t['name']} has no {self._fx_label(named)}.", needs="none", track=t["name"])
        idx = [self._fx_index(t, named)] if named else [i for i, f in enumerate(t["fx"]) if self._is_eq(f)]
        for i in idx:
            fx = t["fx"][i]
            pr = self._w("get_fx_params", {"guid": t["guid"], "fx_index": i, "names_only": True})      # names only: no writes
            if not pr["ok"]:
                return self._err(pr)
            params = {p["name"]: p for p in pr["result"]["params"]}
            if parse_entry(fx).base == "ReaEQ":
                want = "highpass" if kind == "hp" else "lowpass"
                n = next((n for n in range(1, 9) if params.get(f"Type-Band {n}", {}).get("value") == want and params.get(f"Enabled-Band {n}", {}).get("value")), None)
                if n is None:
                    continue
                param = f"Enabled-Band {n}"
            else:
                m = filters.filter_map(fx, list(params)).get(kind)
                if not m:
                    continue
                if "on" not in m:
                    return self._fail(f"{fx} on {t['name']} has no switch for its {label.lower()}.", needs="retry", track=t["name"])
                param = m["on"]
            r = self._w("set_fx_param", {"guid": t["guid"], "fx_index": i, "param": param, "value": 0}, f"Voice: {label.lower()} off on {t['name']}")
            if not r["ok"]:
                return self._err(r)
            if not str(r["result"].get("display", "")).strip().lower().startswith("off"):
                return self._fail(f"I switched {fx} on {t['name']} but its {label.lower()} does not read Off.", needs="retry", track=t["name"])
            self.focus.touch_fx(t, i, fx, param)
            return self._done(f"{label} off on {t['name']}.", track=t["name"], fx=fx, fx_index=i, param=param)
        return self._fail(f"{t['name']} has no {label.lower()}.", needs="none", track=t["name"])

    def set_fx_param(self, track: str | None, fx: str | None, param: str, value: float | str,
                     mode: Literal["absolute", "relative", "percent_of_range"] = "absolute",
                     unit: Literal["hz", "db", "ms", "ratio", "normalized", "percent"] | None = None) -> dict:
        """Set or nudge an FX parameter. track/fx None = the last touched. Relative frequency moves use unit='percent' (-0.10 = down 10%)."""
        st = self._state()
        if b := self._recording_block("set_fx_param", st):
            return b
        lt = st.get("last_touched") or self.focus.last_touched()
        if track in (None, "", "last_touched"):
            t = next((x for x in st["tracks"] if x["guid"] == lt.get("guid")), None)
            if not t:
                return self._fail("Nothing was touched yet. Which track?", needs="choose")
        else:
            track, fx = self._split_target(track, fx, st)
            ts, err = self._targets(track, st)
            if err:
                return err
            return self._fan(ts, st, f"Change {param} on {len(ts)} tracks", lambda x: self._set_fx_param_on(x, lt, fx, param, value, mode, unit))
        return self._set_fx_param_on(t, lt, fx, param, value, mode, unit)

    def _bulk(self, ts: list[dict], st: dict, what: str, run) -> dict:
        """One yes for a long list (more than bulk_track_limit); a short one just runs."""
        if len(ts) > self.cfg.bulk_track_limit:
            return self._confirm(f"{what}: {', '.join(spoken_names(ts, st['tracks']))}.", run)
        return run()

    @staticmethod
    def _summed(rs: list[dict]) -> dict:
        bad = [r for r in rs if not r["ok"]]
        if bad:
            return {"ok": False, "summary": f"Done on {len(rs) - len(bad)} of {len(rs)} tracks. {bad[0]['summary']}", "needs": bad[0].get("needs")}
        return {"ok": True, "summary": f"Done on {len(rs)} tracks.", "tracks": [r.get("track") for r in rs]}

    def _set_fx_param_on(self, t: dict, lt: dict, fx, param, value, mode, unit) -> dict:
        if fx in (None, "") and filters.words_kind(param) and not (lt.get("guid") == t["guid"] and lt.get("fx_index") is not None):
            idx = next((i for i, f in enumerate(t["fx"]) if self._is_eq(f)), None)      # "the high pass on X": X's EQ
            if idx is None:
                return self._fail(f"{t['name']} has no EQ.", needs="retry")
        elif fx in (None, ""):
            idx = lt["fx_index"] if lt.get("guid") == t["guid"] else (0 if len(t["fx"]) == 1 else None)
            if idx is None:
                return self._fail(f"Which effect on {t['name']}: {', '.join(t['fx'])}?", needs="choose", candidates=t["fx"])
        else:
            idx = self._fx_index(t, fx)
            if idx is None:
                return self._fail(f"{t['name']} has no {fx}.", needs="retry")
        pr = self._w("get_fx_params", {"guid": t["guid"], "fx_index": idx, "names_only": True})   # names only: no probing writes
        if not pr["ok"]:
            return self._err(pr)
        params = {p["name"]: p for p in pr["result"]["params"]}
        name = self._match_param(pr["result"]["name"], param, params)
        if not name:
            if filters.words_kind(param):
                return self._fail(f"{pr['result']['name']} on {t['name']} has no {param} setting I can use.", needs="retry")
            return self._fail(f"I could not find a parameter called {param}.", needs="retry", candidates=list(params)[:6])
        if "min" not in params[name]:         # describe only the matched param (probing every param writes to the plugin)
            one = self._w("get_fx_params", {"guid": t["guid"], "fx_index": idx, "params": [name]})
            if not one["ok"] or not one["result"]["params"]:
                return self._err(one) if not one["ok"] else self._fail(f"Could not read {name}.")
            params[name] = one["result"]["params"][0]
        p = params[name]
        lo, hi, cur = p.get("min", 0.0), p.get("max", 1.0), p["value"]
        try:
            v = float(re.sub(r"[^0-9.\-]", "", str(value)))
        except ValueError:
            return self._fail(f"I did not understand the value {value}.")
        if mode == "absolute":
            new = v * (hi - lo) + lo if unit == "normalized" else v
        elif mode == "relative":
            new = cur * (1 + v) if unit == "percent" else cur + v
        else:
            new = cur + v / 100 * (hi - lo)
        new = max(lo, min(hi, new))
        r = self._w("set_fx_param", {"guid": t["guid"], "fx_index": idx, "param": name, "value": round(new, 4)},
                    f"Voice: {name} on {t['name']}")
        if r["ok"]:
            self.focus.touch_fx(t, idx, t["fx"][idx] if idx < len(t["fx"]) else str(fx or ""), name)
        return self._done(f"{name} {cur:g} -> {new:g}.", param=name, old=cur, new=round(new, 4), track=t["name"]) if r["ok"] else self._err(r)

    def _fx_index(self, t: dict, query: str) -> int | None:
        """Index of the track FX the user means. Same base plugin counts (H-EQ Mono matches 'h eq')."""
        res = resolve_fx_entry(query, self._fx_list(), t["name"], None, self.cfg.fx_default_style)
        want = res.entry
        if not want:
            return next((i for i, n in enumerate(t["fx"]) if n.lower() == query.lower()), None)
        return next((i for i, n in enumerate(t["fx"]) if n == want.name or parse_entry(n).key == want.key), None)

    @staticmethod
    def _match_param(fx_name: str, query: str, params: dict) -> str | None:
        q = " ".join(query.lower().split())
        if query in params:
            return query
        al = fx_defaults().get(fx_name, {}).get("aliases", {})
        if q in al:
            band_type, kind = al[q]
            for n in range(1, 9):
                if params.get(f"Type-Band {n}", {}).get("value") == band_type and params.get(f"Enabled-Band {n}", {}).get("value", 1):
                    return f"{kind}-Band {n}"
            return None
        if filters.words_kind(q):                # "the low pass" on an EQ with its own filter parameters (H-EQ...)
            return filters.filter_param(fx_name, list(params), q)
        from rapidfuzz import fuzz, process
        hit = process.extractOne(q, list(params), scorer=fuzz.WRatio, processor=str.lower, score_cutoff=75)
        return hit[0] if hit else None

    # ---------- 4.5 recording ----------
    def record_arm(self, targets: list[str] | str, armed: bool = True, exclusive: bool = False,
                   input_monitor: bool | None = None) -> dict:
        """Arm or disarm tracks for recording by name or group. 'all' means every track."""
        st = self._state()
        if b := self._recording_block("record_arm", st):
            return b
        ts, err = self._targets(targets, st)
        if err:
            return err
        r = self._w("record_arm", {"guids": [t["guid"] for t in ts], "armed": armed, "exclusive": exclusive,
                                   "input_monitor": input_monitor}, f"Voice: {'arm' if armed else 'disarm'} {targets}")
        return self._done(f"{'Armed' if armed else 'Disarmed'} {len(ts)} track(s): {self._say(ts, st)}.", tracks=[t["name"] for t in ts]) if r["ok"] else self._err(r)

    def record_control(self, action: Literal["start", "stop_save", "stop_discard", "pause"]) -> dict:
        """Start recording, stop and keep, stop and discard, or pause."""
        st = self._state()
        if action == "start" and st["transport"] == "recording":
            return self._done("Already recording.", changed=False)
        if action == "stop_discard" and st["transport"] == "recording" and st["recording"]["elapsed"] >= self.cfg.safe_discard_seconds:
            return self._confirm("Stop and discard this recording.", lambda: self._rc(action))
        return self._rc(action)

    def _rc(self, action: str) -> dict:
        r = self._w("record_control", {"action": action}, f"Voice: record {action}")
        return self._done(f"record {action} done.") if r["ok"] else self._err(r)

    def delete_last_recording(self, redo: bool = False,
                              scope: Literal["last_take", "last_take_all_tracks"] = "last_take_all_tracks") -> dict:
        """Delete the last recorded take (items only, never files). redo=True restarts recording. Always confirms unless a short take is still recording."""
        st = self._state()
        rec = st["transport"] == "recording"
        take = st.get("last_take")
        if not rec and not take:
            return self._fail("There is no recording to delete.")
        n = len(take["tracks"]) if take else sum(t["armed"] for t in st["tracks"])

        def run():
            r = self._w("delete_last_recording", {"redo": redo, "scope": scope}, "Voice: delete last recording")
            return self._done("Deleted the last recording" + (" and started recording again." if redo else "."), redo=redo) if r["ok"] else self._err(r)
        if rec and st["recording"]["elapsed"] < self.cfg.safe_discard_seconds:
            return run()
        what = "the current recording" if rec else f"the last take on {n} track(s)"
        return self._confirm(f"Delete {what}" + (" and record again." if redo else "."), run)

    # ---------- 4.6 - 4.8 ----------
    def set_metronome(self, state: Literal["on", "off", "toggle"], count_in: bool | None = None) -> dict:
        """Turn the metronome (click) on, off or toggle. Idempotent."""
        cur = self._state()["metronome"]
        want = (not cur) if state == "toggle" else state == "on"
        if want == cur:
            return self._done(f"Metronome already {'on' if cur else 'off'}.", changed=False)
        r = self._w("set_metronome", {"on": want, "count_in": count_in}, f"Voice: metronome {'on' if want else 'off'}")
        return self._done(f"Metronome {'on' if want else 'off'}.", changed=True) if r["ok"] else self._err(r)

    def save_project_template(self, name: str | None = None, include_media: bool = False, overwrite: bool = False) -> dict:
        """Save the project as a REAPER project template. Asks for a new name if the name exists."""
        st = self._state()
        if b := self._recording_block("save_project_template", st):
            return b
        name = name or f"{st['project']['name']} template"
        ex = self._w("file_exists", {"kind": "template", "name": name})["result"]["exists"]

        def run():
            r = self._w("save_template", {"name": name, "include_media": include_media, "overwrite": overwrite}, f"Voice: template {name}")
            return self._done(f"Saved template {name}.", name=name) if r["ok"] else self._err(r)
        if ex and not overwrite:
            return self._fail(f"A template called {name} exists. Say a new name, or say overwrite.", needs="name", exists=True)
        if ex and overwrite:
            return self._confirm(f"Overwrite template {name}.", run)
        return run()

    def save_project_as(self, name: str | None = None, date_format: str | None = None,
                        where: Literal["same_folder", "new_folder"] = "same_folder", copy_only: bool = False) -> dict:
        """Save the project under a new name. Default name is <stem>_<today>.RPP. Never overwrites: adds _2."""
        st = self._state()
        if b := self._recording_block("save_project_as", st):
            return b
        fmt = date_format or self.cfg.date_format
        if name:
            name = safe_name(name)
        if self._saved(st):
            path = build_save_path(st["project"]["path"], self.today(), fmt, name, where)
        else:       # no file yet: <folder>/<name>_<date>.RPP in the configured or REAPER default folder
            folder = self.cfg.default_project_dir
            if not folder:
                d = self._w("default_project_dir", {})
                if not d["ok"]:
                    return self._err(d)
                folder = d["result"]["dir"]
            if not PurePosixPath(folder).is_absolute() and not re.match(r"^[A-Za-z]:[/\\]", folder):
                return self._fail(f"Cannot save: the project folder '{folder}' is not an absolute path. "
                                  "Set default_project_dir in config.toml.", error="bad_args")
            stem = name or safe_name(self.cfg.unsaved_project_name)
            path = build_save_path(f"{folder.rstrip('/')}/{stem}.RPP", self.today(), fmt, name, where)
        n, cand = 1, path
        while self._w("file_exists", {"kind": "project", "name": cand})["result"]["exists"]:
            n += 1
            cand = _with_suffix(path, n)
        r = self._w("save_as", {"path": cand, "copy_only": copy_only}, "Voice: save as")
        return self._done(f"Saved as {cand}.", path=cand) if r["ok"] else self._err(r)

    # ---------- 4.9 copy FX ----------
    def plan_fx_copy(self, source: str = "current", target: str = "other", match: Literal["auto", "name", "order"] = "auto",
                     only_tracks: list[str] | None = None) -> dict:
        """Preview copying FX chains from this project to another open project. Changes nothing.

        Args:
            source: Always "current" (this project).
            target: "other" for the other open project, or that project's name.
            match: How to pair tracks. Use "auto".
            only_tracks: Track names or group words to copy from, e.g. ["drums"]. None = all tracks.
        """
        st = self._state()
        if b := self._recording_block("plan_fx_copy", st):
            return b
        others = st["open_projects"]
        if not others:
            return self._fail("No other project is open.", needs="open_project")
        tl = target.lower().replace("_", " ").strip()
        if tl in ("other", "the other", "other project", "the other project", "another", "target", "target project"):
            hit = others
        else:
            from rapidfuzz import fuzz
            sc = sorted(((fuzz.WRatio(tl, o["name"].lower()), o) for o in others), key=lambda x: -x[0])
            hit = [sc[0][1]] if sc[0][0] >= 80 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 10) else []
        if len(hit) != 1:
            names = [o["name"] for o in (hit or others)]
            return self._fail(f"Which project: {', '.join(names)}?", needs="choose", candidates=names)
        tgt = hit[0]
        src_tracks = st["tracks"]
        if only_tracks:
            sel, err = self._targets(only_tracks, st)
            if err:
                return err
            guids = {t["guid"] for t in sel}
            src_tracks = [t for t in src_tracks if t["guid"] in guids]
        acc, maybe, skipped, unmatched = pm.match_tracks(src_tracks, tgt["tracks"])
        if not acc and not skipped:
            return self._fail("No tracks with effects matched the other project.", maybe=[(m.src["name"], m.dst["name"]) for m in maybe])
        pairs = [(m.src["name"], m.dst["name"], len(m.src["fx"])) for m in acc]
        summary = (f"Copy effects to {tgt['name']}: " + "; ".join(f"{a} to {b} ({n} fx)" for a, b, n in pairs[:6]) +
                   (f"; and {len(pairs) - 6} more" if len(pairs) > 6 else "") +
                   (f". Skipping {len(skipped)} that already have effects" if skipped else "") +
                   (f". {len(maybe)} uncertain match(es) left out" if maybe else "") + ".")
        plan = self.plans.add(Plan("fx_copy", summary, {
            "target": tgt["guid"], "target_name": tgt["name"],
            "pairs": [{"src": m.src["guid"], "dst": m.dst["guid"]} for m in acc],
            "skipped": [{"src": m.src["guid"], "dst": m.dst["guid"]} for m in skipped]}, st["project"]["guid"]))
        out = self._confirm(summary, lambda: self._run_plan(plan.id), plan.id)
        out.update(plan_id=plan.id, pairs=pairs, maybe=[(m.src["name"], m.dst["name"], round(m.score, 2)) for m in maybe],
                   skipped=[(m.src["name"], m.dst["name"]) for m in skipped])
        return out

    def apply_fx_copy(self, plan_id: str, replace_existing: bool = False) -> dict:
        """Apply a previewed FX copy plan. Needs the user to have confirmed the plan."""
        return self._apply(plan_id, "fx_copy", replace_existing)

    # ---------- 4.10 organize ----------
    def organize_tracks(self, strategy: Literal["by_name_heuristic"] = "by_name_heuristic",
                        do: list[Literal["folders", "colors", "order", "rename_clean"]] | None = None,
                        dry_preview: bool = True) -> dict:
        """Preview organizing tracks into role folders, colors and order. Never applies without confirm."""
        st = self._state()
        if b := self._recording_block("organize_tracks", st):
            return b
        do = do or ["folders", "colors", "order"]
        p = organization_plan(st["tracks"], do)
        summary = f"Reorder {len(st['tracks'])} tracks" + (f" and add folders {', '.join(p['new_folders'])}" if p["new_folders"] else "") + "."
        plan = self.plans.add(Plan("organize", summary, p, st["project"]["guid"]))
        out = self._confirm(summary, lambda: self._run_plan(plan.id), plan.id)
        out.update(plan_id=plan.id, before=p["before"], after=p["after"])
        return out

    def apply_organization(self, plan_id: str) -> dict:
        """Apply a previewed organization plan. Needs the user to have confirmed the plan."""
        return self._apply(plan_id, "organize", False)

    # ---------- shared plan apply ----------
    def _apply(self, plan_id: str, kind: str, replace: bool) -> dict:
        plan = self.plans.get(plan_id)
        if not plan or plan.kind != kind:
            return self._fail("I do not have that plan. Ask me to make it again.", needs="replan")
        if not plan.confirmed:
            return self._confirm(plan.summary, lambda: self._run_plan(plan.id, replace), plan.id)
        return self._exec_plan(plan, replace)

    def _run_plan(self, plan_id: str, replace: bool = False) -> dict:
        plan = self.plans.get(plan_id)
        if not plan:
            return self._fail("That plan is gone.", needs="replan")
        plan.confirmed = True
        return self._exec_plan(plan, replace)

    def _exec_plan(self, plan: Plan, replace: bool) -> dict:
        st = self._state()
        if st["project"]["guid"] != plan.project_guid:
            self.plans.drop(plan.id)
            return self._fail("The project changed since I made that plan. I dropped it.", needs="replan")
        if plan.kind == "organize":
            r = self._w("apply_organization", {"order": plan.payload["order"]}, "Voice: organize tracks")
            ok = self._done(f"Organized {len(plan.payload['order'])} tracks.")
        else:
            pairs = plan.payload["pairs"] + (plan.payload["skipped"] if replace else [])
            r = self._w("copy_fx", {"target_project": plan.payload["target"], "pairs": pairs, "replace_existing": replace,
                                   "fx_window": self.cfg.fx_window_batch if len(pairs) > 1 else self.cfg.fx_window_single},
                        "Voice: copy effects")
            ok = self._done(f"Copied effects to {plan.payload['target_name']}.", **r.get("result", {}))
        self.plans.drop(plan.id)
        return ok if r["ok"] else self._err(r)

    # ---------- 4.11 utility ----------
    def select_tracks(self, targets: list[str] | str) -> dict:
        """Select tracks by name or group."""
        st = self._state()
        ts, err = self._targets(targets, st)
        if err:
            return err
        r = self._w("select_tracks", {"guids": [t["guid"] for t in ts]}, "Voice: select")
        return self._done(f"Selected {len(ts)} track(s).", tracks=[t["name"] for t in ts]) if r["ok"] else self._err(r)

    def list_tracks(self, filter: str | None = None) -> dict:
        """List tracks. filter: armed, muted, soloed, selected, or part of a name. Read only."""
        ts = self._state()["tracks"]
        f = (filter or "").lower().strip()
        key = {"armed": "armed", "muted": "muted", "soloed": "soloed", "solo": "soloed", "selected": "selected"}.get(f)
        if key:
            ts = [t for t in ts if t[key]]
        elif f:
            ts = [t for t in ts if f in t["name"].lower()]
        names = [t["name"] for t in ts]
        return self._done((", ".join(names) if names else "none") + ".", tracks=names)

    def confirm_pending(self, answer: Literal["yes", "no"]) -> dict:
        """Answer the pending question: yes runs the previewed action, no cancels it."""
        p = self.confirm.take()
        if not p:
            return self._fail("There is nothing to confirm.")
        if answer == "no":
            return self._done("Cancelled.", cancelled=True)
        return p.run()

    TOOL_NAMES = ("transport_control", "set_track_state", "set_track_volume_db", "set_track_pan", "manage_marker",
                  "edit_action", "get_project_summary", "adjust_volume_db", "add_fx", "add_eq_band", "remove_filter", "set_fx_param",
                  "record_arm", "record_control", "delete_last_recording", "set_metronome", "save_project_template",
                  "save_project_as", "plan_fx_copy", "apply_fx_copy", "organize_tracks", "apply_organization",
                  "select_tracks", "list_tracks", "confirm_pending", "repeat_last",
                  "describe_track", "get_tempo", "list_markers", "get_info", "where_is_input", "set_send", "fx_enable",
                  "set_fx_mix", "set_loop", "clear_loop", "goto", "create_track", "rename_track", "color_track",
                  "clear_states", "set_track_phase_width", "setup_sidechain",
                  "make_fx_bus", "make_mono", "browse_presets", "render_audio", "render_setup",
                  "probe_fader", "probe_trim", "probe_panlaw", "probe_actions", "probe_presets",
                  "level_items", "fix_breaths", "find_resonances", "align_doubles", "align_mics", "probe_audio_files",
                  "edit_midi_velocity", "edit_midi_timing", "quantize_audio",
                  "plugin_setting", "show_view", "remove", "set_input", "record_mode", "take_action", "set_tempo", "set_automation_mode",
                  "edit_items", "master_control", "create_cue_mix", "use_template", "freeze_tracks", "check_levels")

    def run(self, tool: str, args: dict) -> dict:
        """Entry used by the router and tests. Logs the call, never raises."""
        self.calls.append((tool, dict(args)))
        if tool not in self.TOOL_NAMES:
            return self._fail(f"Unknown tool {tool}.")
        self.choice, self._tool, self._notes, self._touched, self.trace = None, tool, [], [], []
        try:
            res = getattr(self, tool)(**args)
            self._after_run(tool, args, res)
            self.run_log.append({"tool": tool, "args": args, "targets": self.trace, "ok": bool(res.get("ok")), "needs": res.get("needs"),
                                 "summary": res.get("summary")})
            return res
        except Exception as e:  # tools never raise to the agent
            import logging
            logging.getLogger("reaper_voice.tools").exception("tool %s failed", tool)      # the traceback goes to the log, not to the user
            return self._fail(f"Something went wrong: {type(e).__name__}: {e}", error="exception")


    def _after_run(self, tool: str, args: dict, res: dict) -> None:
        """Pending choice, focus memory, and the folder note."""
        if res.get("needs") == "choose" and res.get("choice") and res.get("query"):
            self.choice = {"tool": tool, "args": dict(args), "query": res["query"], "guids": res["choice"],
                           "expires": self._clock() + CHOICE_SECONDS}
        if res.get("ok"):
            if self._touched:
                self.focus.touch_tracks(self._touched)
                for t in self._touched:
                    self.usage[t["guid"]] = self.usage.get(t["guid"], 0) + 1
            if tool == "adjust_volume_db" and not args.get("move_automation") or (tool == "set_fx_param" and args.get("mode") == "relative"):
                self.focus.remember_change(tool, args)
            if self._notes:
                res["summary"] = f"{res['summary']} {' '.join(self._notes)}"

    # ---------- "which one?" answers and "a bit more" ----------
    def has_choice(self) -> bool:
        return bool(self.choice and self._clock() <= self.choice["expires"])

    def answer_choice(self, text: str) -> dict | None:
        """Short spoken answer to a pending "which one?" (both, all, in, the out one, first, number 2, not the tr8s, twenty).
        None when the words are not an answer: the caller treats them as a new command."""
        if not self.has_choice():
            self.choice = None
            return None
        c, st = self.choice, self._state()
        cand = [t for t in st["tracks"] if t["guid"] in c["guids"]]
        picked = answer_choice(text, cand, st["tracks"])
        if not picked:
            return None
        if len(picked) > 1 and len(picked) < len(cand) and not answer_is_final(text):           # still more than one left: ask again with fewer
            self.choice = {**c, "guids": [t["guid"] for t in picked], "expires": self._clock() + CHOICE_SECONDS}
            names = spoken_names(picked, st["tracks"])
            out = self._fail(f"Which one: {', '.join(names)}?", needs="choose", candidates=names, query=c["query"], choice=self.choice["guids"])
            self.run_log.append({"tool": c["tool"], "args": c["args"], "ok": False, "needs": "choose", "summary": out["summary"],
                                 "targets": [{"query": text, "status": "ambiguous", "why": "narrowed", "scope": "single", "folder": None,
                                              "tracks": names, "scores": []}]})
            return out

        def sub(v):
            if isinstance(v, str):
                return "guid:" + ",".join(t["guid"] for t in picked) if v == c["query"] else v
            return [sub(x) for x in v] if isinstance(v, list) else v
        args = {k: sub(v) for k, v in c["args"].items()}
        self.choice = None
        return self.run(c["tool"], args)

    def cancel_choice(self) -> dict | None:
        if not self.has_choice():
            return None
        self.choice = None
        return self._done("Cancelled.", cancelled=True)

    def repeat_last(self, direction: Literal["more", "less"] = "more") -> dict:
        """"A bit more" repeats the last volume or plugin-parameter change; "a bit less" takes half of it back."""
        f = self.focus
        if not f.last or not f.active:
            return self._fail("I have nothing to repeat. Say what to change.")
        tool, args = f.last[0], dict(f.last[1])
        k = 1.0 if direction == "more" else -0.5
        if tool == "plugin_setting":                  # same setting, same words; "less" goes the other way
            args["track"] = "guid:" + ",".join(f.guids())
            args["fx"] = f.fx["fx"] if f.fx else args.get("fx")
            if direction == "less":
                args["verb"] = "down" if args["verb"] == "up" else "up"
            return self.run(tool, args)
        if tool == "adjust_volume_db":
            args["delta_db"] = round(args["delta_db"] * k, 3)
            args["targets"] = "guid:" + ",".join(f.guids())
        else:
            args["value"] = float(re.sub(r"[^0-9.\-]", "", str(args["value"]))) * k
        return self.run(tool, args)
