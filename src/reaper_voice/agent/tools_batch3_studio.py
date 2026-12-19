"""Batch 3 part B: remove plugin / delete tracks, inputs and monitoring, record modes, takes, regions, tempo, automation modes.

Rules shared by all of them: tracks come from the one resolver (_split_target, _targets); anything that deletes or overwrites
asks one yes first and says that undo restores it; nothing changes while recording; the reply is built from what REAPER
reports back, never from the words that were asked."""
from __future__ import annotations

import re
from typing import Literal

from ..matching.fx import spoken_numbers
from ..matching.tracks import folder_children, spoken_names

MONITOR = {"off": 0, "on": 1, "auto": 2}
MONITOR_WORD = {0: "off", 1: "on", 2: "auto"}
AUTO_MODES = {"trim": 0, "read": 1, "touch": 2, "write": 3, "latch": 4}
ASK_FIRST = ("write", "latch")
BIG_TEMPO = 5.0                                  # a tempo change over this with audio in the project asks one yes
EQ_WORDS = ("eq", "equalizer", "equaliser")


def _names(ns: list[str], limit: int = 5) -> str:
    return ", ".join(ns[:limit]) + (f" and {len(ns) - limit} more" if len(ns) > limit else "")


class Batch3B:
    # ---------- remove a plugin, delete tracks ----------
    def remove(self, what: Literal["plugin", "track"], track: str | None = None, fx: str | None = None,
               and_children: bool = False) -> dict:
        """Remove a plugin from tracks, or delete tracks. Always asks one yes first. "Remove the h-eq from the kick tracks" = what plugin, track "kick tracks", fx "h-eq". "Delete the junk track" = what track, track "junk". "Remove the last plugin" = what plugin with no track and no fx.

        Args:
            what: plugin or track.
            track: Track words as said. Empty for "the last plugin" (the one touched last).
            fx: Plugin words as said ("h-eq", "the compressor"). Only for what plugin.
            and_children: True only when the user says to delete a folder "and its tracks".
        """
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("remove", st):
            return b
        return self._remove_plugin(track, fx, st) if what == "plugin" else self._remove_tracks(track, st, and_children)

    def _remove_plugin(self, track, fx, st: dict) -> dict:
        ts, fx, err = self._ps_tracks(track, fx, st)
        if err:
            return err
        lt = self.focus.fx
        found, skipped = [], []
        for t in ts:
            if not t["fx"]:
                skipped.append(f"{self._sp(t)} has no {self._fx_label(fx) if fx else 'plugins'}.")
                continue
            if fx:
                idx = [i for i, n in enumerate(t["fx"]) if self._is_eq(n)] if fx.strip().lower() in EQ_WORDS else \
                    ([self._fx_index(t, fx)] if self._fx_index(t, fx) is not None else [])
                if not idx:
                    skipped.append(f"{self._sp(t)} has no {self._fx_label(fx)}.")
                    continue
                if len(idx) > 1:
                    cand = [t["fx"][i] for i in idx]
                    return self._fail(f"Which one on {self._sp(t)}: {', '.join(cand)}?", needs="choose", candidates=cand)
            elif track in (None, "") and lt and lt["guid"] == t["guid"] and self.focus.active:
                idx = [lt["fx_index"]]
            elif len(t["fx"]) == 1:
                idx = [0]
            else:
                return self._fail(f"Which plugin on {self._sp(t)}: {', '.join(t['fx'])}?", needs="choose", candidates=t["fx"])
            found.append((t, idx[0]))
        if not found:
            return self._fail(" ".join(skipped) or "Nothing to remove.", needs="retry")
        who = _names([self._sp(t) for t, _ in found])
        plug = found[0][0]["fx"][found[0][1]]
        items = [{"guid": t["guid"], "fx_index": i} for t, i in found]
        note = (" " + " ".join(skipped[:3])) if skipped else ""

        def run():
            r = self._w("remove_fx", {"items": items}, f"Voice: remove {plug}")
            if not r["ok"]:
                return self._err(r)
            n = r["result"]["removed"]
            return self._done(f"Removed {plug} from {who}." + note + " Say undo to bring it back.", removed=n)
        self._touched = [t for t, _ in found]
        return self._confirm(f"Remove {plug} from {who}? Its settings are lost, undo restores it.{note}", run)

    def _remove_tracks(self, track, st: dict, and_children: bool) -> dict:
        if not track:
            return self._fail("Which track?", needs="choose")
        ts, err = self._targets(track, st)
        if err:
            return err
        allt = st["tracks"]
        chosen = {t["guid"] for t in ts}
        for t in ts:
            if t.get("depth", 0) > 0:
                kids = folder_children(allt, allt.index(t))
                missing = [k for k in kids if k["guid"] not in chosen]
                if missing and not and_children:
                    return self._fail(f"{self._sp(t)} is a folder with {len(kids)} tracks inside. Say: delete {self._sp(t)} and its tracks.",
                                      needs="retry")
                if missing:
                    ts = ts + [k for k in missing]
                    chosen |= {k["guid"] for k in missing}
        names = [self._sp(t) for t in ts]

        def run():
            r = self._w("delete_tracks", {"guids": [t["guid"] for t in ts]}, f"Voice: delete {len(ts)} tracks")
            if not r["ok"]:
                return self._err(r)
            return self._done(f"Deleted {_names(names)}. Say undo to bring {'it' if len(ts) == 1 else 'them'} back.", deleted=r["result"]["deleted"])
        n = len(ts)
        return self._confirm(f"Delete {n} track{'s' if n != 1 else ''}: {_names(names)}? The items on {'it' if n == 1 else 'them'} leave the project (not the files on disk). Undo restores {'it' if n == 1 else 'them'}.", run)

    # ---------- inputs and monitoring ----------
    def set_input(self, track: str, channel: int | None = None, kind: Literal["mono", "stereo", "midi", "none"] | None = None,
                  monitor: Literal["off", "on", "auto"] | None = None) -> dict:
        """Set the recording input of tracks and/or input monitoring. "Put kick in on input 3" = channel 3. "Inputs 5 and 6 for the overheads" = kind stereo, channel 5. "Monitor the guitar" = monitor on. "Monitor everything that is armed" = track "armed". monitor auto = only when stopped or recording.

        Args:
            track: Track words as said, or "armed" for every armed track.
            channel: First input number (1 based) on the audio device.
            kind: mono (one input), stereo (a pair starting at channel), midi, none.
            monitor: off, on or auto.
        """
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("set_input", st):
            return b
        if channel is not None and kind is None:
            kind = "mono"
        if kind is None and monitor is None:
            return self._fail("Say which input, or monitoring on or off.", needs="retry")
        if isinstance(track, str) and track.strip().lower() in ("armed", "all armed", "all armed tracks", "the armed tracks", "everything armed", "everything that is armed"):
            ts = [t for t in st["tracks"] if t["armed"]]
            if not ts:
                return self._fail("No tracks are armed.", needs="retry")
            self._touched = ts
        else:
            ts, err = self._targets(track, st)
            if err:
                return err
        args = {"guids": [t["guid"] for t in ts], **({"kind": kind} if kind else {}), **({"channel": channel} if channel else {}),
                **({"monitor": MONITOR[monitor]} if monitor else {})}

        def run():
            r = self._w("set_input", args, f"Voice: input {track}")
            if not r["ok"]:
                msg = r["error"].get("message", "")
                return self._fail(msg, needs="retry") if r["error"].get("code") == "bad_args" else self._err(r)
            res = r["result"]
            dev = res.get("device")
            lines = [f"{self._spk.get(x['guid'], x['name'])}: {self._input_phrase(x, dev if len(res['tracks']) == 1 else None)}" for x in res["tracks"]]
            text = "; ".join(lines[:6]) + (f"; and {len(lines) - 6} more" if len(lines) > 6 else "") + "."
            return self._done(text, inputs=res["tracks"])
        armed = [t for t in ts if t["armed"]]
        if kind and armed:
            return self._confirm(f"{_names([self._sp(t) for t in armed])} {'is' if len(armed) == 1 else 'are'} armed. Change the input?", run)
        return run()

    # ---------- record modes ----------
    def record_mode(self, mode: Literal["normal", "punch_time", "punch_items", "loop"] | None = None, pre_roll: bool | None = None,
                    count_in: bool | None = None, new_takes: Literal["lanes", "layers", "overwrite"] | None = None) -> dict:
        """Set how the next recording works. normal, punch_time (auto-punch the time selection), punch_items (punch the selected items), loop (loop record). pre_roll and count_in are on or off. new_takes: what a new take does (lanes, layers, overwrite)."""
        st = self._state()
        if st["transport"] == "recording":
            return self._fail("Stop recording first. The record mode changes what the next take does.", needs="stop_recording")
        args = {k: v for k, v in (("mode", mode), ("pre_roll", pre_roll), ("count_in", count_in), ("new_takes", new_takes)) if v is not None}
        r = self._w("record_mode", args, "Voice: record mode")
        if not r["ok"]:
            msg = r["error"].get("message", "")
            if "time selection" in msg:
                return self._fail("Punch needs a time selection. Say loop 5 to 9 first, or give two bars.", needs="retry")
            return self._fail(msg, needs="retry") if r["error"].get("code") in ("refused", "bad_args") else self._err(r)
        d = r["result"]
        word = {"normal": "normal", "punch_time": "punch in on the time selection", "punch_items": "punch in on the selected items", None: "unknown"}[d.get("mode")]
        bits = [f"Record mode: {word}" + (", loop on" if d.get("loop") else "")]
        if d.get("pre_roll") is not None:
            bits.append(f"pre-roll {'on' if d['pre_roll'] else 'off'}")
        if count_in is not None:
            bits.append(f"count-in {'on' if count_in else 'off'}")
        return self._done(", ".join(bits) + ".", **d)

    # ---------- takes ----------
    def take_action(self, action: Literal["next", "previous", "delete_active", "crop"], track: str | None = None) -> dict:
        """Switch takes, delete the active take, or keep only the active take (crop). Works on the items of the named tracks, else the selected items. "Next take" = next. "Delete this take" = delete_active. "Keep only this take" = crop."""
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("take_action", st):
            return b
        guids, ts = None, []
        if track:
            ts, err = self._targets(track, st)
            if err:
                return err
            guids = [t["guid"] for t in ts]
        info = self._w("take_info", {"guids": guids} if guids else {})
        if not info["ok"]:
            return self._err(info)
        n, takes = info["result"]["items"], info["result"]["max_takes"]
        if n == 0:
            return self._fail("No items selected. Which track?", needs="choose")
        if takes <= 1:
            return self._fail("There is only one take." if n == 1 else f"The {n} items have only one take each.", needs="retry")

        def run():
            r = self._w("take_action", {"action": action, **({"guids": guids} if guids else {})}, f"Voice: take {action}")
            if not r["ok"]:
                return self._err(r)
            k = r["result"]["items"]
            word = {"next": "Switched to the next take", "previous": "Switched to the previous take",
                    "delete_active": "Deleted the active take", "crop": "Kept only the active take"}[action]
            return self._done(f"{word} on {k} item{'s' if k != 1 else ''}." + (" Undo restores it." if action in ("delete_active", "crop") else ""), items=k)
        if action in ("delete_active", "crop"):
            what = "Delete the active take" if action == "delete_active" else "Keep only the active take and delete the others"
            return self._confirm(f"{what} on {n} item{'s' if n != 1 else ''}? Undo restores it.", run)
        return run()

    # ---------- regions (manage_marker actions) ----------
    def _region(self, action: str, name, position, end) -> dict:
        regs = [m for m in self._w("list_markers", {})["result"]["markers"] if m["region"]]
        args: dict = {}
        if action in ("region_add", "region_from_markers"):
            a, b = self._pos(position), self._pos(end)
            if not a or not b:
                return self._fail("Say where the region starts and ends, for example bar 9 to bar 17.", needs="retry")
            args = {"start": a, "end": b if "bar" not in b or "beat" in b or "bar" not in a else {"bar": b["bar"] + 1}}
            if action == "region_from_markers":
                args = {"start": {"marker": str(position)}, "end": {"marker": str(end)}}
        if action in ("region_add", "region_from_markers", "region_from_selection", "region_from_items") and name:
            if any(r["name"].lower() == name.lower() for r in regs):
                return self._fail(f"A region called {name} already exists. Say another name, or delete it first.", needs="retry")
        if action == "region_rename":
            args = {"old_name": position, "name": name}
        elif action in ("region_delete", "region_goto"):
            args = {"name": name or position}
        else:
            args["name"] = name
        op_action = {"region_add": "add", "region_from_markers": "from_markers", "region_from_selection": "from_time_selection",
                     "region_from_items": "from_items", "region_rename": "rename", "region_delete": "delete", "region_goto": "goto"}[action]
        r = self._w("region", {"action": op_action, **{k: v for k, v in args.items() if v is not None}}, f"Voice: {action.replace('_', ' ')} {name or ''}".strip())
        if not r["ok"]:
            msg = r["error"].get("message", "")
            if r["error"].get("code") in ("refused", "not_found", "bad_args"):
                return self._fail("I could not find that region." if "not found" in msg else (msg[:1].upper() + msg[1:] + ".") if msg else "Could not do that.", needs="retry")
            return self._err(r)
        d = r["result"]
        if op_action in ("add", "from_markers", "from_time_selection", "from_items"):
            return self._done(f"Region {name or ''} from {_fmt(d['start'])} to {_fmt(d['end'])}.".replace("Region  ", "Region "), **d)
        if op_action == "rename":
            return self._done(f"Region renamed to {d['name']}.", **d)
        if op_action == "goto":
            return self._done(f"At region {d['name']}, {_fmt(d['time'])}.", **d)
        return self._done(f"Deleted region {d['name']}. Undo restores it.", **d)

    @staticmethod
    def _pos(text):
        from .tools_batch1 import parse_position
        return parse_position(text) if text not in (None, "") else None

    # ---------- tempo ----------
    def set_tempo(self, bpm: float | None = None, time_sig: str | None = None, at: str | None = None, change_by: float | None = None) -> dict:
        """Set the tempo and/or time signature. "Set the tempo to 92" = bpm 92. "Speed up by 5" = change_by 5 ("slow down by 5" = -5). "Four four to six eight" = time_sig "6/8". at = a bar ("bar 17") to change from there; empty = from the start."""
        st = self._state()
        if b := self._recording_block("set_tempo", st):
            return b
        cur = self._w("get_tempo", {})
        if not cur["ok"]:
            return self._err(cur)
        c = cur["result"]
        if change_by is not None:
            bpm = round(c["project_bpm"] + change_by, 3)
        num = den = None
        if time_sig:
            m = re.fullmatch(r"\s*(\d+)\s*(?:/|over| )\s*(\d+)\s*", spoken_numbers(time_sig.lower().replace(" over ", "/")))
            if not m or int(m.group(2)) not in (1, 2, 4, 8, 16, 32):
                return self._fail(f"I did not understand the time signature {time_sig}. Say it like 6 8.", needs="retry")
            num, den = int(m.group(1)), int(m.group(2))
        if bpm is None and num is None:
            return self._fail("Say a tempo or a time signature.", needs="retry")
        if bpm is not None and not 20 <= bpm <= 400:
            return self._fail("A tempo has to be between 20 and 400 BPM.", needs="retry")
        pos = self._pos(at) if at else None
        if at and not pos:
            return self._fail(f"I did not understand the position {at}.", needs="retry")
        args = {**({"bpm": bpm} if bpm is not None else {}), **({"num": num, "den": den} if num else {}), **({"at": pos} if pos else {})}

        def run():
            r = self._w("set_tempo", args, "Voice: tempo")
            if not r["ok"]:
                return self._err(r)
            d = r["result"]
            return self._done(f"Tempo {d['bpm']:g} BPM, {d['num']}/{d['den']}" + (f" from {at}" if at else "") + ".", **d)
        if bpm is not None and abs(bpm - c["project_bpm"]) > BIG_TEMPO:
            items = self._w("list_items", {"guids": [t["guid"] for t in st["tracks"]]})
            n = len(items["result"]["items"]) if items["ok"] else 0
            if n:
                return self._confirm(f"Change the tempo from {c['project_bpm']:g} to {bpm:g} BPM? The audio on {n} items stays where it is, so it will no longer match the grid.", run)
        return run()

    # ---------- automation modes ----------
    def set_automation_mode(self, mode: Literal["trim", "read", "touch", "write", "latch", "bypass", "normal"], track: str | None = None) -> dict:
        """Set the automation mode of tracks. "Put the vocals in read" = mode read, track vocals. "Write mode on the bass" = write. "Bypass all automation" = mode bypass with no track. "Automation back to normal" = normal with no track. Write and latch overwrite automation, so they ask first."""
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("set_automation_mode", st):
            return b
        if mode in ("bypass", "normal"):
            r = self._w("set_automation_mode", {"global": 6 if mode == "bypass" else -1}, "Voice: automation override")
            if not r["ok"]:
                return self._err(r)
            return self._done("All automation is bypassed." if mode == "bypass" else "Automation is back to each track's own mode.")
        if mode in ASK_FIRST and st["transport"] in ("playing", "paused"):
            return self._fail(f"Stop playback first. {mode.capitalize()} would overwrite automation as soon as it plays.", needs="retry")
        ts = st["tracks"] if track in ("all", "all tracks", "every track", "everything") else None
        if ts is None:
            if not track:
                return self._fail("Which track?", needs="choose")
            ts, err = self._targets(track, st)
            if err:
                return err
        names = [self._sp(t) for t in ts]

        def run():
            r = self._w("set_automation_mode", {"guids": [t["guid"] for t in ts], "mode": AUTO_MODES[mode]}, f"Voice: automation {mode}")
            if not r["ok"]:
                return self._err(r)
            return self._done(f"{_names(names)}: automation {mode}.", changed=r["result"]["changed"])
        if mode in ASK_FIRST:
            return self._confirm(f"{mode.capitalize()} overwrites existing automation when you play. Put {_names(names)} in {mode}?", run)
        if len(ts) > self.cfg.bulk_track_limit:
            return self._bulk(ts, st, f"Put {len(ts)} tracks in {mode}", run)
        return run()


def _fmt(sec: float) -> str:
    return f"{int(sec // 60)}:{sec % 60:04.1f}"
