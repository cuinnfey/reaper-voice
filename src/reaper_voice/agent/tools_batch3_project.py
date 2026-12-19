"""Batch 3 part C: item nudge and fades, master, cue mix, templates and tabs, freeze and print, level checks.

Same rules as part B: tracks come from the one resolver, anything that overwrites or is slow asks one yes first, nothing
changes while recording, the reply is built from what REAPER reports back. Level checks only read."""
from __future__ import annotations

import re
from typing import Literal

import numpy as np

from ..analysis import audio_io, loudness as ld
from ..matching.tracks import spoken_names

ITEM_CAP = 200                  # more items than this in one command asks one yes
MASTER_STEP_DB = 6.0            # the master moves at most this much per command
MAX_FILES = 80                  # level checks read at most this many audio files per call
CLIP_DB = -0.05                 # a peak at or above this counts as clipping
SILENT_DB = -90.0
UNITS = ("ms", "seconds", "samples", "beats", "bars")


def _names(ns: list[str], limit: int = 4) -> str:
    return ", ".join(ns[:limit]) + (f" and {len(ns) - limit} more" if len(ns) > limit else "")


class Batch3C:
    # ---------- items: nudge, fades, crossfades ----------
    def edit_items(self, action: Literal["nudge", "fade", "crossfade"], track: str | None = None, amount: float | None = None,
                   unit: Literal["ms", "seconds", "samples", "beats", "bars"] = "ms", direction: Literal["later", "earlier"] = "later",
                   fade_in_ms: float | None = None, fade_out_ms: float | None = None) -> dict:
        """Move items later or earlier, set fades, or crossfade overlapping items. Works on the items of the named tracks, else the selected items. "Nudge the snare 10 ms late" = nudge, track snare, amount 10, unit ms, direction later. "Move the guitar 5 ms earlier" = direction earlier. "Add 20 ms fades" = fade, fade_in_ms 20, fade_out_ms 20. "Crossfade these" = crossfade.

        Args:
            action: nudge, fade or crossfade.
            track: Track words as said. Empty = the selected items.
            amount: How far to move (nudge). Positive; direction says which way.
            unit: ms, seconds, samples, beats or bars.
            direction: later (to the right) or earlier.
            fade_in_ms: Fade in length in milliseconds.
            fade_out_ms: Fade out length in milliseconds.
        """
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("edit_items", st):
            return b
        if action == "nudge" and not amount:
            return self._fail("How far? Say a number, for example 10 milliseconds.", needs="retry")
        if action == "nudge" and unit not in UNITS:
            return self._fail("Say the unit: milliseconds, seconds, samples, beats or bars.", needs="retry")
        if action == "fade" and fade_in_ms is None and fade_out_ms is None:
            return self._fail("How long should the fades be?", needs="retry")
        guids, ts = None, []
        if track:
            ts, err = self._targets(track, st)
            if err:
                return err
            guids = [t["guid"] for t in ts]
        info = self._w("take_info", {"guids": guids} if guids else {})
        if not info["ok"]:
            return self._err(info)
        n = info["result"]["items"]
        if n == 0:
            return self._fail("No items selected. Which track?" if not track else f"{self._say(ts, st)} has no items.", needs="choose" if not track else "retry")
        args = {"action": action, **({"guids": guids} if guids else {})}
        if action == "nudge":
            args.update(amount=-abs(amount) if direction == "earlier" else abs(amount), unit=unit)
        if action == "fade":
            args.update({k: v for k, v in (("fade_in", fade_in_ms), ("fade_out", fade_out_ms)) if v is not None})

        def run():
            r = self._w("items_edit", args, f"Voice: {action} items")
            if not r["ok"]:
                msg = r["error"].get("message", "")
                return self._fail(msg[:1].upper() + msg[1:] + ".", needs="retry") if r["error"].get("code") in ("refused", "bad_args") else self._err(r)
            d = r["result"]
            note = f" {d['locked']} locked item{'s were' if d['locked'] != 1 else ' was'} left alone." if d.get("locked") else ""
            k = d["changed"]
            if action == "nudge":
                what = f"{abs(amount):g} {unit} {direction}"
                return self._done(f"Moved {k} item{'s' if k != 1 else ''} {what}." + note, **d)
            if action == "fade":
                bits = [f"{x:g} ms {w}" for x, w in ((fade_in_ms, "in"), (fade_out_ms, "out")) if x is not None]
                return self._done(f"Fades set on {k} item{'s' if k != 1 else ''}: {', '.join(bits)}." + note, **d)
            return self._done(f"Crossfaded {k} overlap{'s' if k != 1 else ''}.", **d)
        if n > ITEM_CAP:
            return self._confirm(f"{action.capitalize()} {n} items? That is more than {ITEM_CAP}. Undo restores them.", run)
        return run()

    # ---------- master ----------
    def master_control(self, action: Literal["read", "volume", "change", "mute", "unmute"] = "read", db: float | None = None) -> dict:
        """Read or change the master track. "What is the master volume" = read. "Master down 1 db" = change, db -1. "Set the master to minus 3" = volume, db -3. "Mute the master" = mute (asks first). Moves at most 6 dB per command."""
        st = self._state()
        if action in ("mute", "unmute", "volume", "change") and st["transport"] == "recording" and action != "unmute":
            return self._fail("Recording is running. Stop first, then I can change the master.", needs="stop_recording")
        cur = self._w("master_info", {})
        if not cur["ok"]:
            return self._err(cur)
        c = cur["result"]
        if action == "read":
            peak = c.get("peak_db")
            return self._done(f"Master is at {c['volume_db']:.1f} dB, {'muted' if c['muted'] else 'not muted'}."
                              + (f" Peak since it was last cleared: {peak:+.1f} dB." if peak is not None else " No signal has passed yet."), **c)
        if action in ("mute", "unmute"):
            if action == "mute" and c["muted"] or action == "unmute" and not c["muted"]:
                return self._done(f"The master is already {'muted' if c['muted'] else 'not muted'}.", changed=False)

            def run_mute():
                r = self._w("master", {"action": "mute", "mute": action == "mute"}, f"Voice: master {action}")
                return self._done(f"Master {'muted' if action == 'mute' else 'unmuted'}.", **r["result"]) if r["ok"] else self._err(r)
            if action == "mute":
                return self._confirm("Mute the master? Everything you hear goes silent.", run_mute)
            return run_mute()
        if db is None:
            return self._fail("Say how many dB.", needs="retry")
        target = db if action == "volume" else c["volume_db"] + db
        if abs(target - c["volume_db"]) > MASTER_STEP_DB:
            return self._fail(f"I move the master at most {MASTER_STEP_DB:g} dB at a time. It is at {c['volume_db']:.1f} dB. Say a smaller change.", needs="retry")
        r = self._w("master", {"action": "volume", "db": round(target, 2)}, "Voice: master volume")
        if not r["ok"]:
            return self._err(r)
        return self._done(f"Master: {c['volume_db']:.1f} dB to {r['result']['volume_db']:.1f} dB.", **r["result"])

    # ---------- headphone / cue mix ----------
    def create_cue_mix(self, name: str, sources: list[str] | str, level_db: float = 0.0, hardware_out: int | None = None,
                       pre_fader: bool = True) -> dict:
        """Make a headphone mix: a new track that does not feed the master, with pre-fader sends from the sources, optionally out of a hardware output pair. Shows the plan and asks for a yes. "Make a headphone mix for the drummer from the drums and the bass" = name "drummer", sources ["drums", "bass"]. hardware_out is the output pair number (3 = outputs 5 and 6)."""
        st = self._state()
        self._speak_names(st)
        if b := self._recording_block("create_cue_mix", st):
            return b
        want = name.strip().lower()
        if any(t["name"].lower() == want or self._sp(t).lower() == want for t in st["tracks"]):
            return self._fail(f"A track called {name} already exists. Say another name for the mix.", needs="retry")
        words = [w.strip() for part in ([sources] if isinstance(sources, str) else sources) for w in re.split(r"\s+and\s+|,", part) if w.strip()]
        if not words:
            return self._fail("Which tracks go in the mix?", needs="choose")
        ts, err = self._targets(words, st)
        if err:
            return err
        out_text = ""
        if hardware_out:
            oi = self._w("output_info", {})
            if not oi["ok"]:
                return self._err(oi)
            names, n = oi["result"]["names"], oi["result"]["count"]
            if hardware_out < 1 or hardware_out * 2 > n:
                return self._fail(f"The device has {n} outputs, so pairs 1 to {n // 2}.", needs="retry")
            out_text = f" It goes out of {names[(hardware_out - 1) * 2]} and {names[(hardware_out - 1) * 2 + 1]}."
        who = [self._sp(t) for t in ts]

        def run():
            r = self._w("cue_mix", {"name": name, "sources": [t["guid"] for t in ts], "level_db": level_db, "pre_fader": pre_fader,
                                    **({"hw_out": hardware_out} if hardware_out else {})}, f"Voice: cue mix {name}")
            if not r["ok"]:
                msg = r["error"].get("message", "")
                return self._fail(msg, needs="retry") if r["error"].get("code") == "bad_args" else self._err(r)
            d = r["result"]
            return self._done(f"Made the {d['name']} mix from {d['sources']} track{'s' if d['sources'] != 1 else ''}, {'pre-fader' if d['pre_fader'] else 'post-fader'}"
                              + (f", out of {d['hw_out']}" if d.get("hw_out") else ", no hardware output yet") + ". Say undo to remove it.", **d)
        return self._confirm(f"Make a mix track called {name} with {'pre-fader' if pre_fader else 'post-fader'} sends at {level_db:g} dB from {_names(who)}."
                             f"{out_text} It does not feed the master.", run)

    # ---------- templates and project tabs ----------
    def use_template(self, kind: Literal["list", "project_template", "track_template", "next_tab", "previous_tab", "tab"],
                     name: str | None = None) -> dict:
        """Templates and project tabs. "What templates do I have" = list. "New project from the tracking template" = project_template, name "tracking" (opens in a NEW tab, never over the current project). "Insert the drum track template" = track_template, name "drum". "Next tab" = next_tab. "Switch to tab 2" = tab, name "2"."""
        if kind in ("next_tab", "previous_tab", "tab"):
            args = {"index": int(name)} if kind == "tab" and name and str(name).isdigit() else {"action": "prev" if kind == "previous_tab" else "next"}
            r = self._w("project_tab", args)
            if not r["ok"]:
                msg = r["error"].get("message", "")
                return self._fail(msg[:1].upper() + msg[1:] + ".", needs="retry") if r["error"].get("code") in ("refused", "bad_args") else self._err(r)
            d = r["result"]
            return self._done(f"Project {d['index']} of {d['count']}" + (f": {d['path'].rsplit('/', 1)[-1]}." if d.get("path") else "."), **d)
        lst = self._w("list_templates", {})
        if not lst["ok"]:
            return self._err(lst)
        have = lst["result"]
        if kind == "list":
            p, t = have.get("project", []), have.get("track", [])
            return self._done(f"Project templates: {_names(p, 8) or 'none'}. Track templates: {_names(t, 8) or 'none'}.", **have)
        pool = have.get("project" if kind == "project_template" else "track", [])
        if not name:
            return self._fail("Which template?", needs="choose", candidates=pool[:6])
        from rapidfuzz import fuzz, process
        hit = process.extractOne(name, pool, scorer=fuzz.WRatio, score_cutoff=80) if pool else None
        if not hit:
            close = [h[0] for h in process.extract(name, pool, scorer=fuzz.WRatio, limit=3)] if pool else []
            return self._fail(f"I have no template called {name}." + (f" Closest: {', '.join(close)}." if close else " There are none."), needs="retry", candidates=close)
        tpl = hit[0]

        def run():
            r = self._w("template_open", {"kind": "project" if kind == "project_template" else "track", "name": tpl},
                        f"Voice: template {tpl}")
            if not r["ok"]:
                return self._err(r)
            if kind == "project_template":
                return self._done(f"Opened {tpl} in a new tab. Your current project was not touched.", **r["result"])
            return self._done(f"Added the {tpl} track template: {r['result'].get('added', 0)} tracks. Say undo to remove them.", **r["result"])
        if kind == "track_template":
            st = self._state()
            if b := self._recording_block("use_template", st):
                return b
            return self._confirm(f"Add the {tpl} track template to this project?", run)
        return run()

    # ---------- freeze / print ----------
    def freeze_tracks(self, mode: Literal["stereo", "mono", "unfreeze", "print_fx", "status"] = "stereo", track: str | None = None) -> dict:
        """Freeze tracks to audio, unfreeze them, or print their effects into the items. Asks first. Slow: REAPER is busy while it runs, so this only starts it; "is the freeze done" = mode status. "Freeze the vocals" = stereo, track vocals. "Unfreeze the vocals" = unfreeze. "Print the effects on the vocal" = print_fx."""
        if mode == "status":
            r = self._w("freeze_status", {})
            if not r["ok"]:
                return self._err(r)
            d = r["result"]
            word = {"none": "Nothing was frozen in this session.", "queued": "The freeze has not started yet.", "running": "The freeze is still running.",
                    "done": f"The freeze is done: {d.get('tracks')} track{'s' if d.get('tracks') != 1 else ''}"
                            + (f" in {d['seconds']:g} s." if d.get("seconds") is not None else "."),
                    "failed": f"The freeze failed: {d.get('error', 'unknown')}."}.get(d["state"], d["state"])
            return self._done(word, **d)
        st = self._state()
        self._speak_names(st)
        if st["transport"] != "stopped":
            return self._fail("Stop the transport first. A freeze cannot run while REAPER plays or records.", needs="stop_recording" if st["transport"] == "recording" else "retry")
        if not self._saved(st):
            return self._fail("This project has no file yet. Save it first, then freeze. Say: save the project.", needs="save_project")
        if not track:
            return self._fail("Which tracks?", needs="choose")
        ts, err = self._targets(track, st)
        if err:
            return err
        if mode == "print_fx":
            bare = [self._sp(t) for t in ts if not t["fx"]]
            if len(bare) == len(ts):
                return self._fail(f"No effects to print on {_names(bare)}.", needs="retry")
            ts = [t for t in ts if t["fx"]]
        who = [self._sp(t) for t in ts]
        verb = {"stereo": "Freeze", "mono": "Freeze to mono", "unfreeze": "Unfreeze", "print_fx": "Print the effects on"}[mode]

        def run():
            r = self._w("freeze_start", {"guids": [t["guid"] for t in ts], "mode": mode}, f"Voice: {mode} {len(ts)} tracks")
            if not r["ok"]:
                msg = r["error"].get("message", "")
                return self._fail(msg[:1].upper() + msg[1:] + ".", needs="retry") if r["error"].get("code") == "refused" else self._err(r)
            return self._done(f"{verb} started on {_names(who)}. REAPER is busy until it finishes. Ask me: is the freeze done.", **r["result"])
        tail = "Undo restores it." if mode != "print_fx" else "This replaces the items with the processed audio. Undo restores it."
        return self._confirm(f"{verb} {len(ts)} track{'s' if len(ts) != 1 else ''}: {_names(who)}? It takes about as long as the project plays. {tail}", run)

    # ---------- level checks (read only) ----------
    def check_levels(self, what: Literal["clipping", "peaks", "silence", "loudness", "master"] = "clipping", track: str | None = None) -> dict:
        """Check the audio, read only. "Is anything clipping" = clipping. "Which tracks are loudest" = peaks. "Any silent tracks" = silence. "How loud is the vocal" = loudness, track vocal. "Check the master peak" or "how loud is the mix" = master."""
        st = self._state()
        self._speak_names(st)
        if what == "master":
            r = self._w("master_info", {})
            if not r["ok"]:
                return self._err(r)
            c = r["result"]
            peak = c.get("peak_db")
            return self._done((f"The master peak so far is {peak:+.1f} dB." if peak is not None else "The master has had no signal yet. Play the song through, then ask again.")
                              + f" The master fader is at {c['volume_db']:.1f} dB. I cannot measure the loudness of the whole mix without rendering it.", **c)
        if track:
            ts, err = self._targets(track, st)
            if err:
                return err
        else:
            ts = st["tracks"]
        items, err, _ = self._load_items(ts)
        if err:
            return err
        ok, skipped = audio_io.usable(items)
        if not ok:
            return self._fail(("There are no audio clips" + (f" on {self._say(ts, st)}" if track else "")) + "." + (f" Skipped: {_names(skipped, 2)}." if skipped else ""), needs="retry")
        cut = len(ok) > MAX_FILES
        rows: dict[str, dict] = {}
        bad = 0
        for it in ok[:MAX_FILES]:
            try:
                x, sr = self._read(it)
            except (OSError, RuntimeError, ValueError):
                bad += 1
                continue
            if x.size == 0:
                continue
            g = audio_io.db(audio_io.gain_of(it))
            row = rows.setdefault(it["track"], {"name": self._spk.get(it["track"], it.get("track_name", "?")), "peak": -240.0, "x": []})
            row["peak"] = max(row["peak"], ld.peak_db(x) + g)
            if what == "loudness":
                row["x"].append((x * (10 ** (g / 20)), sr))
        if not rows:
            return self._fail("I could not read any audio files.", needs="retry")
        note = (f" I read the first {MAX_FILES} clips only." if cut else "") + (f" {bad} file{'s' if bad != 1 else ''} could not be read." if bad else "")
        ranked = sorted(rows.values(), key=lambda r: -r["peak"])
        if what == "clipping":
            hot = [r for r in ranked if r["peak"] >= CLIP_DB]
            if not hot:
                return self._done(f"Nothing is clipping. The highest peak is {ranked[0]['name']} at {ranked[0]['peak']:+.1f} dB." + note, clipping=[])
            return self._done(f"{len(hot)} track{'s' if len(hot) != 1 else ''} clip{'s' if len(hot) == 1 else ''}: {_names([r['name'] for r in hot], 5)}. "
                              f"Highest {hot[0]['name']} at {hot[0]['peak']:+.1f} dB." + note, clipping=[r["name"] for r in hot])
        if what == "peaks":
            top = ranked[:3]
            return self._done("Loudest peaks: " + ", ".join(f"{r['name']} {r['peak']:+.1f} dB" for r in top) + "." + note, peaks=[(r["name"], round(r["peak"], 1)) for r in top])
        if what == "silence":
            quiet = [r["name"] for r in ranked if r["peak"] < SILENT_DB]
            return self._done((f"{len(quiet)} silent track{'s' if len(quiet) != 1 else ''}: {_names(quiet, 5)}." if quiet else "No silent tracks.") + note, silent=quiet)
        out = []
        for r in ranked:
            vals = [ld.measure(x, sr) for x, sr in r["x"]]
            vals = [v for v in vals if v is not None]
            if vals:
                out.append((r["name"], float(np.mean(vals)), r["peak"]))
        if not out:
            return self._done("Too quiet to measure loudness." + note, loudness=[])
        return self._done("; ".join(f"{n}: {l:.1f} LUFS, peak {p:+.1f} dB" for n, l, p in out[:4]) + "." + note, loudness=out)
