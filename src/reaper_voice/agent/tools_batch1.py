"""Batch 1 tools (research/REAPER_CAPABILITIES.md section 13): reads, sends, FX on/off and wet, loop, goto,
track create/rename/color, clear states, phase/width, where is the input, sidechain. Mixed into Toolbox.

Each write is one bridge op, so one undo step. Track names are resolved here; the bridge only sees GUIDs."""
from __future__ import annotations

import re
from typing import Literal

from ..matching.fx import resolve_fx_entry, spoken_numbers

COLORS = {"red": (220, 50, 47), "orange": (240, 140, 30), "yellow": (240, 210, 40), "green": (60, 170, 70),
          "blue": (50, 110, 220), "purple": (140, 70, 200), "pink": (240, 120, 180), "brown": (130, 85, 50),
          "teal": (40, 170, 170), "cyan": (40, 200, 230), "grey": (130, 130, 130), "gray": (130, 130, 130),
          "white": (240, 240, 240), "black": (30, 30, 30)}
RESET_COLORS = {"none", "default", "reset", "nothing", "no color"}
MONITOR = {0: "off", 1: "on", 2: "auto"}
MAX_NEW_TRACKS = 16


def parse_position(text: str) -> dict | None:
    """Spoken position -> {"bar", "beat"?} | {"seconds"} | {"marker"}. Bare words are marker names."""
    t = spoken_numbers(" ".join(str(text).lower().replace(",", " ").split()))
    if not t:
        return None
    if t in ("start", "the start", "beginning", "the beginning", "zero"):
        return {"seconds": 0.0}
    m = re.fullmatch(r"(?:bar|bars|measure)?\s*(\d+)(?:\s*(?:beat|point|\.)\s*(\d+))?", t)
    if m:
        return {"bar": int(m.group(1)), **({"beat": int(m.group(2))} if m.group(2) else {})}
    m = re.fullmatch(r"(\d+):(\d{1,2}(?:\.\d+)?)", t)
    if m:
        return {"seconds": int(m.group(1)) * 60 + float(m.group(2))}
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)", t)
    if m:
        return {"seconds": float(m.group(1))}
    return {"marker": re.sub(r"^(?:the|marker|region)\s+", "", t)}


def _fmt_time(sec: float) -> str:
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


SC_VARIANT = {"c6": "c6 sidechain"}      # norm_key of a plain Waves plugin -> its sidechain version


class Batch1:
    # ---------- reads ----------
    def describe_track(self, track: str) -> dict:
        """Read one track: volume, pan, FX (on or bypassed), sends, input, monitoring. Changes nothing."""
        t, err = self._one(track, self._state())
        if err:
            return err
        r = self._w("describe_track", {"guid": t["guid"]})
        if not r["ok"]:
            return self._err(r)
        d = r["result"]
        fx = ", ".join(f["name"] + ("" if f["enabled"] else " (bypassed)") for f in d["fx"]) or "no effects"
        sends = ", ".join(f"{s['dest']} {s['db']:+g} dB" for s in d["sends"]) or "no sends"
        text = (f"{d['name']}: {d['vol_db']:+g} dB, pan {d['pan']:+g}, {fx}; sends: {sends}; "
                f"{self._input_phrase(d['input'], d.get('device'), brief=True)}.")
        return self._done(text, **d)

    def get_tempo(self) -> dict:
        """Read the tempo and time signature at the cursor. Changes nothing."""
        r = self._w("get_tempo", {})
        if not r["ok"]:
            return self._err(r)
        d = r["result"]
        return self._done(f"{d['bpm']:g} BPM, {d['num']}/{d['den']}.", **d)

    def list_markers(self) -> dict:
        """List markers and regions with their times. Changes nothing."""
        r = self._w("list_markers", {})
        if not r["ok"]:
            return self._err(r)
        ms = r["result"]["markers"]
        if not ms:
            return self._done("No markers.", markers=[])
        bits = [f"{m['name'] or 'unnamed'} at {_fmt_time(m['pos'])}" + (" (region)" if m["region"] else "") for m in ms[:8]]
        return self._done(f"{len(ms)}: " + "; ".join(bits) + (f"; and {len(ms) - 8} more" if len(ms) > 8 else "") + ".", markers=ms)

    def get_info(self, what: Literal["track", "tempo", "markers"], track: str | None = None) -> dict:
        """Read-only questions. what="track" (needs track): volume, pan, effects, sends. "tempo": BPM and time signature. "markers": markers and regions."""
        if what == "tempo":
            return self.get_tempo()
        if what == "markers":
            return self.list_markers()
        if not track:
            return self._fail("Which track?", needs="choose")
        return self.describe_track(track)

    @staticmethod
    def _input_phrase(i: dict, device: str | None, brief: bool = False) -> str:
        mon = f"monitoring {MONITOR.get(i.get('monitor', 0), 'off')}"
        on = f" on {device}" if device and not brief else ""
        k = i["kind"]
        if k == "none":
            return "no input set"
        if k == "midi":
            dev = {63: "all MIDI devices", 62: "the virtual keyboard"}.get(i["midi_device"], f"MIDI device {i['midi_device']}")
            ch = "all channels" if i["midi_channel"] == 0 else f"channel {i['midi_channel']}"
            return f"MIDI input from {dev}, {ch}, {mon}"
        names = i.get("names") or []
        if k == "stereo":
            return (f"inputs {i['channel']}/{i['channel'] + 1} ({' / '.join(names)}){on}, stereo, {mon}")
        if k == "multi":
            return f"inputs from {i['channel']} ({names[0] if names else ''}){on}, {i['count']} channels, {mon}"
        return f"input {i['channel']} ({names[0] if names else ''}){on}, mono, {mon}"

    def where_is_input(self, track: str | None = None, scope: Literal["track", "armed", "all"] = "track") -> dict:
        """Which audio interface and input a track records from. scope "armed" or "all" lists many tracks. Changes nothing.

        Args:
            track: Track name as the user said it. Needed when scope is "track".
            scope: "track" for one track, "armed" for armed tracks, "all" for every track.
        """
        st = self._state()
        args: dict = {"scope": scope}
        if scope == "track" or track:
            t, err = self._one(track or "", st) if track else (None, self._fail("Which track?", needs="choose"))
            if err:
                return err
            args = {"guids": [t["guid"]]}
        r = self._w("input_info", args)
        if not r["ok"]:
            return self._err(r)
        dev, ts = r["result"].get("device"), r["result"]["tracks"]
        if not ts:
            return self._done("No armed tracks." if scope == "armed" else "No tracks.", inputs=[], device=dev)
        lines = [f"{x['name']}: {self._input_phrase(x, dev if len(ts) == 1 else None)}" for x in ts]
        text = "; ".join(lines[:8]) + (f"; and {len(lines) - 8} more" if len(lines) > 8 else "")
        if len(ts) > 1 and dev:
            text += f". Device: {dev}"
        return self._done(text + ".", inputs=ts, device=dev)

    # ---------- sends ----------
    def set_send(self, source: list[str] | str, dest: str, db: float | None = None,
                 mode: Literal["post", "pre_fx", "post_fx"] = "post", create: bool = True) -> dict:
        """Send one or more tracks to a bus or reverb track, or change an existing send level. "Send the drums to the reverb at minus 12" = source "drums", dest "reverb", db -12.

        Args:
            source: Track name or group word to send from, as the user said it.
            dest: The one track that receives, e.g. "reverb".
            db: Send level in dB. Leave empty to keep 0 dB on a new send.
            mode: post (after the fader, default), pre_fx, or post_fx.
            create: False = only change a send that exists.
        """
        st = self._state()
        if b := self._recording_block("set_send", st):
            return b
        d, err = self._one(dest, st)
        if err:
            return err
        ts, err = self._targets(source, st)
        if err:
            return err
        ts = [t for t in ts if t["guid"] != d["guid"]]
        if not ts:
            return self._fail("A track cannot send to itself.")
        level = None if db is None else max(self.cfg.volume_min_db, min(self.cfg.volume_max_db, float(db)))

        def run():
            r = self._w("set_send", {"sources": [t["guid"] for t in ts], "dest": d["guid"], "db": level, "mode": mode,
                                     "create": create}, f"Voice: send to {d['name']}")
            if not r["ok"]:
                return self._err(r)
            sends = r["result"]["sends"]
            made, kept = [s for s in sends if s["created"]], [s for s in sends if not s["created"]]
            bits = []
            if made:
                bits.append(f"Sent {', '.join(s['track'] for s in made[:4])}{'...' if len(made) > 4 else ''} to {d['name']}")
            if kept:
                bits.append(f"Changed the existing send from {', '.join(s['track'] for s in kept[:4])} to {d['name']}")
            lvl = f" at {sends[0]['db']:+g} dB" if level is not None or made else ""
            return self._done("; ".join(bits) + lvl + ".", sends=sends)
        if len(ts) > self.cfg.bulk_track_limit:
            return self._confirm(f"Send {len(ts)} tracks to {d['name']}.", run)
        return run()

    # ---------- FX on/off and wet ----------
    def _fx_target(self, track: str, fx: str | None, st: dict):
        track, fx = self._split_target(track, fx, st)
        t, err = self._one(track, st)
        if err:
            return None, None, err
        if not fx:
            if len(t["fx"]) != 1:
                return None, None, self._fail(f"Which effect on {t['name']}: {', '.join(t['fx']) or 'none'}?", needs="choose", candidates=t["fx"])
            return t, 0, None
        idx = self._fx_index(t, fx)
        if idx is None:
            return None, None, self._fail(f"{t['name']} has no {fx}.", needs="retry", candidates=t["fx"])
        return t, idx, None

    def fx_enable(self, track: str, fx: str | None = None, enabled: bool | None = None) -> dict:
        """Turn an effect on or bypass it. "Bypass the compressor on vocals" = enabled false. "Turn the reverb back on" = enabled true. Empty enabled toggles."""
        st = self._state()
        if b := self._recording_block("fx_enable", st):
            return b
        track, fx = self._split_target(track, fx, st)
        ts, err = self._targets(track, st)
        if err:
            return err

        def one(t):
            idx = 0 if not fx and len(t["fx"]) == 1 else (self._fx_index(t, fx) if fx else None)
            if idx is None:
                names = ", ".join(t["fx"]) or "none"
                return (self._fail(f"{t['name']} has no {fx}.", needs="retry", candidates=t["fx"]) if fx
                        else self._fail(f"Which effect on {t['name']}: {names}?", needs="choose", candidates=t["fx"]))
            r = self._w("fx_enable", {"guid": t["guid"], "fx_index": idx, "enabled": enabled}, f"Voice: fx {t['fx'][idx]}")
            if not r["ok"]:
                return self._err(r)
            on = r["result"]["enabled"]
            return self._done(f"{t['fx'][idx]} on {t['name']} is {'on' if on else 'bypassed'}.", enabled=on, track=t["name"], fx=t["fx"][idx])
        return self._fan(ts, st, f"Switch {fx or 'the effect'} on {len(ts)} tracks", one)

    def set_fx_mix(self, track: str, fx: str | None, wet_percent: float) -> dict:
        """Set an effect's wet/dry mix in percent (0 dry, 100 fully wet). "Make the reverb 30 percent wet" = wet_percent 30."""
        st = self._state()
        if b := self._recording_block("set_fx_mix", st):
            return b
        track, fx = self._split_target(track, fx, st)
        ts, err = self._targets(track, st)
        if err:
            return err
        w = max(0.0, min(100.0, float(wet_percent)))

        def one(t):
            idx = 0 if not fx and len(t["fx"]) == 1 else (self._fx_index(t, fx) if fx else None)
            if idx is None:
                return (self._fail(f"{t['name']} has no {fx}.", needs="retry", candidates=t["fx"]) if fx
                        else self._fail(f"Which effect on {t['name']}: {', '.join(t['fx']) or 'none'}?", needs="choose", candidates=t["fx"]))
            r = self._w("set_fx_mix", {"guid": t["guid"], "fx_index": idx, "wet_percent": w}, f"Voice: wet {w:g}%")
            if not r["ok"]:
                return self._err(r)
            return self._done(f"{t['fx'][idx]} on {t['name']} is {r['result']['wet_percent']:g} percent wet.", track=t["name"], **r["result"])
        return self._fan(ts, st, f"Set wet to {w:g} percent on {len(ts)} tracks", one)

    # ---------- loop and position ----------
    def set_loop(self, start: str | None = None, end: str | None = None, region_or_marker: str | None = None,
                 enable: bool = True) -> dict:
        """Set the loop range and turn looping on. "Loop bars 5 to 9" = start "5", end "9" (the end bar is included). "Loop the chorus" = region_or_marker "chorus". enable=False turns the loop off and clears it."""
        st = self._state()
        if not enable:
            return self.clear_loop()
        if region_or_marker:
            args = {"region_or_marker": region_or_marker, "enable": True}
            label = f"Voice: loop {region_or_marker}"
        else:
            if not start or not end:
                return self._fail("Say where the loop starts and ends, or name a marker.", needs="retry")
            a, b = parse_position(start), parse_position(end)
            if not a or not b:
                return self._fail("I did not understand that loop range.", needs="retry")
            if "bar" in b and "beat" not in b and "bar" in a:
                b = {"bar": b["bar"] + 1}               # "bars 5 to 9" includes bar 9: the loop ends where bar 10 starts
            args = {"start": a, "end": b, "enable": True}
            label = f"Voice: loop {start} to {end}"
        r = self._w("set_loop", args, label)
        if not r["ok"]:
            return self._err(r)
        d = r["result"]
        return self._done(f"Looping {_fmt_time(d['start'])} to {_fmt_time(d['end'])}.", **d)

    def clear_loop(self) -> dict:
        """Clear the loop range and turn looping off."""
        r = self._w("clear_loop", {}, "Voice: clear loop")
        return self._done("Loop cleared.") if r["ok"] else self._err(r)

    def goto(self, position: str | None = None, marker: str | None = None, relative_bars: float | None = None,
             play: bool = False) -> dict:
        """Move the cursor. "Go to bar 17" = position "17". "Go to the chorus" = marker "chorus". "Back four bars" = relative_bars -4. play=True also plays from there."""
        st = self._state()
        if b := self._recording_block("goto", st):
            return b
        args: dict = {"play": play}
        if relative_bars is not None:
            args["relative_bars"] = float(relative_bars)
        elif marker:
            args["marker"] = marker
        elif position:
            p = parse_position(position)
            if not p:
                return self._fail("I did not understand that position.", needs="retry")
            args["position"] = p
        else:
            return self._fail("Where to? Say a bar, a time or a marker.", needs="retry")
        r = self._w("goto_position", args, "Voice: go to")
        return self._done(f"At {_fmt_time(r['result']['time'])}.", **r["result"]) if r["ok"] else self._err(r)

    # ---------- tracks ----------
    def create_track(self, name: str, count: int = 1, after: str | None = None, color: str | None = None) -> dict:
        """Add one or more new tracks with a name. "Add a track called Vocals" = name "Vocals". after = put it below that track. Up to 16."""
        st = self._state()
        if b := self._recording_block("create_track", st):
            return b
        if count < 1 or count > MAX_NEW_TRACKS:
            return self._fail(f"I can add 1 to {MAX_NEW_TRACKS} tracks at a time.", needs="retry")
        rgb = None
        if color:
            rgb = COLORS.get(color.lower().strip())
            if not rgb:
                return self._fail(f"I do not know the color {color}. Try: {', '.join(sorted(set(COLORS) - {'gray'}))}.", needs="retry")
        a = None
        if after:
            a, err = self._one(after, st)
            if err:
                return err
        r = self._w("create_track", {"name": name, "count": count, "after": a["guid"] if a else None,
                                     "color": {"r": rgb[0], "g": rgb[1], "b": rgb[2]} if rgb else None}, f"Voice: add track {name}")
        if not r["ok"]:
            return self._err(r)
        names = [t["name"] for t in r["result"]["tracks"]]
        return self._done(f"Added {', '.join(names)}.", tracks=names)

    def rename_track(self, track: str, new_name: str) -> dict:
        """Rename a track."""
        st = self._state()
        if b := self._recording_block("rename_track", st):
            return b
        t, err = self._one(track, st)
        if err:
            return err
        new_name = " ".join(str(new_name).split())[:100]
        if not new_name:
            return self._fail("What should it be called?", needs="retry")
        r = self._w("rename_track", {"guid": t["guid"], "name": new_name}, f"Voice: rename {t['name']}")
        return self._done(f"Renamed {t['name']} to {new_name}.", old=t["name"], name=new_name) if r["ok"] else self._err(r)

    def color_track(self, targets: list[str] | str, color: str) -> dict:
        """Color tracks by name or group: red, orange, yellow, green, blue, purple, pink, brown, teal, cyan, grey, white, black. "none" resets the color."""
        st = self._state()
        if b := self._recording_block("color_track", st):
            return b
        c = color.lower().strip()
        rgb = None if c in RESET_COLORS else COLORS.get(c)
        if rgb is None and c not in RESET_COLORS:
            return self._fail(f"I do not know the color {color}. Try: {', '.join(sorted(set(COLORS) - {'gray'}))}.", needs="retry")
        ts, err = self._targets(targets, st)
        if err:
            return err
        r = self._w("color_track", {"guids": [t["guid"] for t in ts], "rgb": {"r": rgb[0], "g": rgb[1], "b": rgb[2]} if rgb else None},
                    f"Voice: color {c}")
        return self._done(f"Colored {len(ts)} track(s) {c}.", tracks=[t["name"] for t in ts]) if r["ok"] else self._err(r)

    def clear_states(self, kind: Literal["solo", "mute", "arm"], group: list[str] | str | None = None) -> dict:
        """Clear every solo, every mute or every record arm. "Unsolo everything" = kind solo. "Unmute all" = kind mute. "Disarm everything" = kind arm. group limits it to some tracks."""
        st = self._state()
        if b := self._recording_block("clear_states", st):
            return b
        guids = None
        if group:
            ts, err = self._targets(group, st)
            if err:
                return err
            guids = [t["guid"] for t in ts]
        r = self._w("clear_states", {"kind": kind, "guids": guids}, f"Voice: clear {kind}")
        word = {"solo": "solos", "mute": "mutes", "arm": "record arms"}[kind]
        return self._done(f"Cleared {'all ' if guids is None else ''}{word}.") if r["ok"] else self._err(r)

    def set_track_phase_width(self, track: str, invert_phase: bool | None = None, width_percent: float | None = None) -> dict:
        """Flip a track's phase or set its stereo width. "Flip the phase on snare bottom" = invert_phase true. "Put the phase back" = false. "Make the overheads mono" = width_percent 0 (100 is full width)."""
        st = self._state()
        if b := self._recording_block("set_track_phase_width", st):
            return b
        ts, err = self._targets(track, st)
        if err:
            return err
        if invert_phase is None and width_percent is None:
            invert_phase = True
        w = None if width_percent is None else max(-100.0, min(100.0, float(width_percent))) / 100
        r = self._w("set_phase_width", {"guids": [t["guid"] for t in ts], "invert": invert_phase, "width": w},
                    f"Voice: phase/width {track}")
        if not r["ok"]:
            return self._err(r)
        bits = ([("phase flipped" if invert_phase else "phase normal")] if invert_phase is not None else []) + \
               ([f"width {width_percent:g} percent"] if w is not None else [])
        return self._done(f"{', '.join(t['name'] for t in ts[:3])}: {', '.join(bits)}.", tracks=r["result"]["tracks"])

    # ---------- sidechain ----------
    def setup_sidechain(self, trigger: str, target: str, comp: str | None = None,
                        amount: Literal["light", "medium", "heavy"] = "medium") -> dict:
        """Make one track duck another: "duck the bass with the kick" = trigger "kick", target "bass". Sends the trigger to the target's channels 3/4 and sets a compressor on the target to listen to them. Asks for a yes first.

        Args:
            trigger: The track that causes the ducking (kick).
            target: The track that gets turned down (bass).
            comp: Compressor to use on the target. Leave empty for ReaComp.
            amount: light, medium or heavy ducking.
        """
        st = self._state()
        if b := self._recording_block("setup_sidechain", st):
            return b
        tr, err = self._one(trigger, st)
        if err:
            return err
        tg, err = self._one(target, st)
        if err:
            return err
        if tr["guid"] == tg["guid"]:
            return self._fail("The trigger and the target are the same track.")
        cat = self._fx_list()
        res = resolve_fx_entry(comp or "ReaComp", cat, tg["name"], None, "stock")
        if res.candidates:
            return self._fail(f"Which compressor: {', '.join(res.candidates)}?", needs="choose", candidates=res.candidates)
        if not res.entry:
            return self._fail(f"I could not find a compressor called {comp or 'ReaComp'}.", needs="retry")
        e = res.entry
        # Waves C6 and C1 comp have no key input; their own sidechain versions do (PLUGINS.md, plugins.json)
        sc_key = SC_VARIANT.get(e.key)
        if sc_key and sc_key in cat.groups:
            e = cat.pick(sc_key, e.variant, e.format) or e
        have = self._fx_index(tg, e.name)
        summary = (f"Duck {tg['name']} with {tr['name']}: send {tr['name']} to {tg['name']} channels 3/4, "
                   f"{'use the' if have is not None else 'add a'} {e.name} on {tg['name']}, {amount} ducking.")

        def run():
            args = {"trigger": tr["guid"], "target": tg["guid"], "amount": amount, "fx_window": self.cfg.fx_window_batch}
            args.update({"fx_index": have} if have is not None else {"fx": e.raw})
            r = self._w("setup_sidechain", args, f"Voice: sidechain {tr['name']} to {tg['name']}")
            if not r["ok"]:
                return self._err(r)
            d = r["result"]
            sw = (d.get("set") or {}).get("switch")
            extra = (f" Sidechain switch: {sw}." if sw else "") + (f" Could not set: {', '.join(d['missing'])}." if d.get("missing") else "") + (f" {d['note']}" if d.get("note") else "")
            head = (f"{tg['name']} is wired to hear {tr['name']}, but its key switch is still off ({amount} settings)." if d.get("note") and "no switch" in d["note"]
                    else f"{tg['name']} now ducks when {tr['name']} plays ({amount}).")
            return self._done(head + extra, **d)
        return self._confirm(summary, run)
