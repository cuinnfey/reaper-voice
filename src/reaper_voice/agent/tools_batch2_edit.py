"""Batch 2, part 3 (research/BATCH2_DESIGN.md sections 11 and 12): MIDI velocity, MIDI timing and feel, audio drum
quantize. Mixed into Toolbox. Same flow: read once, plan in Python, confirm, ONE bridge op (one undo block)."""
from __future__ import annotations

import random
from typing import Literal

import numpy as np

from ..analysis import audio_io, onsets
from ..midi import gm
from ..midi import grid as gr
from ..midi import velocity as vel

HIT = "vb:hit"


def _n(k: int, word: str) -> str:
    return f"{k} {word}{'' if k == 1 else 's'}"


class Batch2Edit:
    # ---------------------------------------------------------------- shared MIDI reading
    def _midi_takes(self, track: str, scope: str, st: dict):
        """(tracks, takes from read_notes, note filter scope text, error). scope: selected_items | all_items | time_selection."""
        ts, err = self._targets(track, st)
        if err:
            return None, None, "", err
        r = self._w("list_items", {"guids": [t["guid"] for t in ts]})
        if not r["ok"]:
            return None, None, "", self._err(r)
        midi = [i for i in r["result"]["items"] if i.get("midi") and not i.get("mute")]
        if not midi:
            return None, None, "", self._fail(f"{', '.join(t['name'] for t in ts[:3])} has no MIDI clips.", needs="retry")
        where = "all clips"
        if scope == "selected_items":
            sel = [i for i in midi if i.get("selected")]
            if sel:
                midi, where = sel, "the selected clips"
        rn = self._w("read_notes", {"items": [i["guid"] for i in midi]})
        if not rn["ok"]:
            return None, None, "", self._err(rn)
        takes = rn["result"]["takes"]
        if scope == "time_selection":
            sel = self._w("render_get", {})
            tsel = sel["result"].get("time_selection") if sel["ok"] else None
            if not tsel:
                return None, None, "", self._fail("There is no time selection.", needs="retry")
            for tk in takes:
                tk["notes"] = [n for n in tk["notes"] if tsel["start"] <= n[9] < tsel["end"]]
            where = "the time selection"
        return ts, takes, where, None

    def _dmap(self):
        return gm.drum_map(getattr(self.cfg, "midi_drum_map", None) or None)

    @staticmethod
    def _pitch_counts(notes, dmap) -> str:
        c: dict[str, int] = {}
        for n in notes:
            r = gm.role_of(n[4], dmap)
            c[r] = c.get(r, 0) + 1
        return ", ".join(f"{v} {k}" for k, v in sorted(c.items(), key=lambda x: -x[1]))

    def _filter_pitches(self, takes, pitches):
        dmap = self._dmap()
        want, bad = gm.pitches_for(pitches, dmap)
        if bad:
            return None, self._fail(f"I do not know the drum or note {', '.join(bad)}. Say kick, snare, hats, toms, cymbals or a note number.",
                                    needs="retry")
        if want is not None:
            for tk in takes:
                tk["notes"] = [n for n in tk["notes"] if n[4] in want]
        return dmap, None

    # ---------------------------------------------------------------- chore 10 A: velocity
    def edit_midi_velocity(self, track: str, action: Literal["humanize", "randomize", "remove_ghosts", "curve"],
                           amount: float = 8, low: int | None = None, high: int | None = None,
                           curve: Literal["compress", "expand", "softer", "harder"] | None = None,
                           pitches: list[str] | str | None = None,
                           scope: Literal["selected_items", "all_items", "time_selection"] = "selected_items",
                           mute_instead: bool = False, seed: int | None = None) -> dict:
        """Change MIDI note velocities on a track and ask for a yes first. "Humanize the hi-hats" = action humanize, pitches "hats". "Randomize the velocity 70 to 100" = randomize, low 70, high 100. "Delete the ghost notes under 25" = remove_ghosts, low 25. "Make the drums harder" = curve, curve harder.

        Args:
            track: Track name.
            action: humanize, randomize, remove_ghosts or curve.
            amount: Humanize size in velocity steps.
            low: Lowest velocity (randomize) or the ghost-note limit (remove_ghosts, default 30).
            high: Highest velocity (randomize).
            curve: compress, expand, softer or harder.
            pitches: Drums or notes to change, e.g. "hats" or ["kick", "snare"]. Empty = all notes.
        """
        st = self._state()
        if b := self._recording_block("edit_midi_velocity", st):
            return b
        ts, takes, where, err = self._midi_takes(track, scope, st)
        if err:
            return err
        dmap, err = self._filter_pitches(takes, pitches)
        if err:
            return err
        notes_all = [n for tk in takes for n in tk["notes"]]
        if not notes_all:
            return self._fail("There are no notes to change there.")
        seed = int(seed) if seed is not None else random.randrange(1, 10 ** 6)
        edits, changed, deleted, preview = [], 0, 0, []
        for k, tk in enumerate(takes):
            ns = tk["notes"]
            if not ns:
                continue
            v = np.array([n[5] for n in ns])
            e = {"item": tk["item"], "hash": tk["hash"], "set": [], "delete": []}
            if action == "remove_ghosts":
                lim = int(low) if low is not None else 30
                ghosts = [n for n in ns if n[5] < lim and not n[6]]
                if mute_instead:
                    e["set"] = [[n[0], None, None, None, True] for n in ghosts]
                else:
                    e["delete"] = [n[0] for n in ghosts]
                deleted += len(ghosts)
            else:
                if action == "humanize":
                    new = vel.humanize(v, float(amount), seed + k)
                elif action == "randomize":
                    if low is None or high is None:
                        return self._fail("Say the range, for example 70 to 100.", needs="retry")
                    new = vel.randomize(len(v), low, high, seed + k)
                else:
                    if not curve:
                        return self._fail("Which curve: compress, expand, softer or harder?", needs="choose",
                                          candidates=["compress", "expand", "softer", "harder"])
                    new = vel.curve(v, curve)
                for n, nv in zip(ns, new):
                    if int(nv) != n[5]:
                        e["set"].append([n[0], None, None, int(nv), None])
                        changed += 1
                        if len(preview) < 5:
                            preview.append((n[4], n[5], int(nv)))
            if e["set"] or e["delete"]:
                edits.append(e)
        counts = self._pitch_counts(notes_all, dmap)
        names = ", ".join(t["name"] for t in ts[:2])
        if not edits:
            return self._done("Nothing would change." + (f" No notes under {low or 30}." if action == "remove_ghosts" else ""), changed=False)
        if action == "remove_ghosts":
            lim = int(low) if low is not None else 30
            summary = (f"{'Mute' if mute_instead else 'Delete'} {_n(deleted, 'note')} under velocity {lim} on {names} ({where}). "
                       + ("" if mute_instead else "Say mute them instead to keep them silent rather than deleted."))
        else:
            what = {"humanize": f"Humanize by up to {amount:g}", "randomize": f"Randomize to {low} to {high}",
                    "curve": f"Apply a {curve} curve"}[action]
            summary = f"{what} on {_n(changed, 'note')} on {names} ({where}; {counts})."
        pools = sum(1 for tk in takes if tk.get("pooled"))
        if pools:
            summary += f" {pools} clips are pooled: their copies change too."

        def run():
            r = self._w("write_notes", {"edits": edits}, f"Voice: MIDI velocity {action}")
            if not r["ok"]:
                return self._err(r)
            d = r["result"]
            return self._done(f"Deleted {d['deleted']} notes." if d["deleted"] else f"Changed {d['set']} notes.", **d, seed=seed)
        out = self._c2(summary, run)
        out.update(seed=seed, preview=preview)
        return out

    # ---------------------------------------------------------------- chore 10 B: timing and feel
    def edit_midi_timing(self, track: str, action: Literal["quantize", "feel"] = "quantize", grid: str = "1/16",
                         strength_percent: float = 100, swing_percent: float = 50,
                         feel: Literal["dilla", "neo_soul", "drunk", "tight"] | None = None,
                         pitches: list[str] | str | None = None,
                         scope: Literal["selected_items", "all_items", "time_selection"] = "selected_items",
                         seed: int | None = None) -> dict:
        """Quantize MIDI notes to a grid, or give drums a human feel (Dilla, neo-soul, drunk). Asks for a yes first. "Quantize the drums to sixteenths at 80" = grid "1/16", strength_percent 80. "Swing the hats 60" = swing_percent 60. "Give the drums a Dilla feel" = action feel, feel dilla.

        Args:
            track: Track name.
            action: quantize or feel.
            grid: 1/4, 1/8, 1/16, 1/32, with t for triplet, q for quintuplet, s for septuplet (1/16q).
            strength_percent: 100 = all the way to the grid.
            swing_percent: 50 = straight, 66 = triplet swing.
            feel: dilla, neo_soul, drunk or tight (action feel).
            pitches: Drums or notes to move, e.g. "hats". Empty = all.
        """
        st = self._state()
        if b := self._recording_block("edit_midi_timing", st):
            return b
        if action == "feel" and not feel:
            return self._fail("Which feel: dilla, neo soul, drunk or tight?", needs="choose", candidates=list(vel.FEEL))
        f = vel.FEEL.get(feel or "tight")
        g_text = f["grid"] if action == "feel" else grid
        try:
            g = gr.parse_grid(g_text)
        except ValueError as e:
            return self._fail(str(e), needs="retry")
        strength = f["strength"] if action == "feel" else max(0.0, min(100.0, float(strength_percent)))
        swing = f["swing"] if action == "feel" else max(0.0, min(100.0, float(swing_percent)))
        ts, takes, where, err = self._midi_takes(track, scope, st)
        if err:
            return err
        dmap, err = self._filter_pitches(takes, pitches)
        if err:
            return err
        notes_all = [n for tk in takes for n in tk["notes"]]
        if not notes_all:
            return self._fail("There are no notes to move there.")
        seed = int(seed) if seed is not None else random.randrange(1, 10 ** 6)
        edits, moves, preview = [], [], []
        for k, tk in enumerate(takes):
            ns, ppq = tk["notes"], tk["ppq_per_qn"]
            if not ns:
                continue
            roles = [gm.role_of(n[4], dmap) for n in ns]
            offs = vel.feel_offsets_ms(roles, feel, seed + k) if action == "feel" else np.zeros(len(ns))
            e = {"item": tk["item"], "hash": tk["hash"], "set": []}
            for n, off in zip(ns, offs):
                idx, s0, e0, qn, spq, bar = n[0], n[1], n[2], n[8], n[10], n[11]
                new_qn = gr.quantize(qn, bar, g, strength, swing) + gr.ms_to_qn(float(off), spq)
                d_ppq = (new_qn - qn) * ppq
                if abs(d_ppq) < 0.5:
                    continue
                ns_ = max(0.0, s0 + d_ppq)
                e["set"].append([idx, round(ns_, 3), round(e0 + (ns_ - s0), 3), None, None])
                moves.append(abs(new_qn - qn) * spq * 1000)
                if len(preview) < 5:
                    preview.append((n[4], round(qn, 3), round(new_qn, 3)))
            if e["set"]:
                edits.append(e)
        if not edits:
            return self._done("The notes are already on that grid.", changed=False)
        names = ", ".join(t["name"] for t in ts[:2])
        big = sum(1 for m in moves if m > 20)
        if action == "feel":
            summary = (f"Give {_n(len(moves), 'note')} on {names} a {feel.replace('_', ' ')} feel: {gr.grid_label(g_text)} at {strength:g}%, "
                       f"swing {swing:g}%, kick {f['kick']:+g} ms, snare {f['snare']:+g} ms, hats {f['hats']:+g} ms, random {f['jitter']:g} ms.")
        else:
            summary = (f"Quantize {_n(len(moves), 'note')} on {names} ({where}) to {gr.grid_label(g_text)} at {strength:g}%"
                       + (f", swing {swing:g}%" if swing != 50 else "") + ".")
        summary += f" Average move {np.mean(moves):.0f} ms" + (f", {big} move more than 20 ms" if big else "") + ". CC data is not moved."

        def run():
            r = self._w("write_notes", {"edits": edits}, f"Voice: MIDI {action}")
            return self._done(f"Moved {r['result']['set']} notes.", **r["result"], seed=seed) if r["ok"] else self._err(r)
        out = self._c2(summary, run)
        out.update(seed=seed, preview=preview)
        return out

    # ---------------------------------------------------------------- chore 11: audio drum quantize
    def quantize_audio(self, track: str, action: Literal["detect", "apply"] = "detect", grid: str = "1/16",
                       strength_percent: float = 80, method: Literal["split", "stretch"] = "split",
                       with_tracks: list[str] | str | None = None) -> dict:
        """Quantize recorded drums. detect: find the hits and mark them (vb:hit markers) so you can check them. apply: move the hits still marked toward the grid, after a yes. "Quantize the drum audio" = track "drums". "Find the hits on the snare" = action detect.

        Args:
            track: The track the hits are found on (a close mic, or a group word like drums).
            action: detect or apply.
            grid: 1/8, 1/16, 1/16t and so on.
            strength_percent: 100 = all the way to the grid.
            method: split (cut and move, default) or stretch (stretch markers).
            with_tracks: Other drum tracks that move with it.
        """
        st = self._state()
        if b := self._recording_block("quantize_audio", st):
            return b
        ts, err = self._targets(track, st)
        if err:
            return err
        others = []
        if with_tracks:
            others, err = self._targets(with_tracks, st)
            if err:
                return err
        group = ts + [o for o in others if o["guid"] not in {t["guid"] for t in ts}]
        try:
            g = gr.parse_grid(grid)
        except ValueError as e:
            return self._fail(str(e), needs="retry")
        strength = max(0.0, min(100.0, float(strength_percent))) / 100
        tempo = self._w("get_tempo", {})
        bpm = tempo["result"]["bpm"] if tempo["ok"] else 120.0
        spq = 60.0 / bpm
        step = g * spq

        def nearest(t):                                    # shortcut: constant tempo from the cursor; tempo maps are not followed
            return round(t / step) * step, step
        items, skipped, err = self._audible(group)
        if err:
            return err
        locked = [i for i in items if i.get("locked")]
        items = [i for i in items if not i.get("locked")]
        skipped += [f"{i['track_name']} clip at {i['pos']:.1f}s: locked" for i in locked]
        if action == "detect":
            ref = [i for i in items if i["track"] == ts[0]["guid"]] if len(ts) == 1 else [i for i in items if i["track"] in {t["guid"] for t in ts}]
            if not ref:
                return self._fail(f"{ts[0]['name']} has no clips I can read" + (f" ({'; '.join(skipped[:3])})." if skipped else "."))
            t0, t1 = min(i["pos"] for i in ref), max(i["pos"] + i["len"] for i in ref)
            sr = int(ref[0].get("samplerate") or 48000)
            try:
                x = audio_io.timeline(ref, t0, t1, sr, getattr(self, "_sf_open", None))
            except (OSError, RuntimeError) as e:
                return self._fail(f"I cannot read an audio file ({type(e).__name__}).")
            hits = [t0 + h for h in onsets.detect(x, sr, onsets.band_for(ts[0]["name"]))]
            plan = onsets.plan_shifts(hits, nearest, strength)
            regions = [{"start": round(p["t"], 5), "marker": True, "name": f"{HIT} {p['shift'] * 1000:+.0f}" + (" ?" if p["doubtful"] else ""),
                        "color": {"r": 40, "g": 170, "b": 230}} for p in plan]
            r = self._w("review_markers", {"clear_prefix": HIT, "regions": regions}, "Voice: mark drum hits")
            if not r["ok"]:
                return self._err(r)
            moved = [p for p in plan if p["moved"]]
            doubt = sum(p["doubtful"] for p in plan)
            txt = (f"Found {_n(len(plan), 'hit')} on {ts[0]['name']}. {len(moved)} would move to the {gr.grid_label(grid)} grid"
                   + (f" (average {np.mean([abs(p['shift']) for p in moved]) * 1000:.0f} ms)" if moved else "")
                   + (f", {doubt} are far from the grid (marked ?) and stay" if doubt else "") + ". Check the blue markers, delete wrong ones, "
                   "then say apply the drum quantize.")
            return self._done(txt, hits=len(plan), moved=len(moved), doubtful=doubt)
        # apply: the markers left in the project are the hits
        mk = self._w("list_markers", {})
        if not mk["ok"]:
            return self._err(mk)
        hits = sorted(m["pos"] for m in mk["result"]["markers"] if not m["region"] and m["name"].startswith(HIT) and "?" not in m["name"])
        if not hits:
            return self._fail("There are no hit markers. Say: find the hits first.", needs="retry")
        plan = [p for p in onsets.plan_shifts(hits, nearest, strength) if p["moved"]]
        if not plan:
            return self._done("Every marked hit is already on the grid.", changed=False)
        edits = (self._stretch_edits if method == "stretch" else self._split_edits)(items, plan, hits)
        if not edits:
            return self._fail("None of the marked hits sits inside a clip I can edit.")
        edits.append({"kind": "region_delete", "prefix": HIT})
        moves = [abs(p["shift"]) * 1000 for p in plan]
        summary = (f"Move {_n(len(plan), 'hit')} on {', '.join(t['name'] for t in group[:4])} to the {gr.grid_label(grid)} grid at "
                   f"{strength * 100:g}%. Average move {np.mean(moves):.0f} ms, largest {max(moves):.0f} ms. "
                   + ("Stretch markers: long tails (toms, rooms) can sound smeared. " if method == "stretch" else
                      "Clips are cut 8 ms before each hit and moved; all tracks get the same cuts. ")
                   + "Works for drums played to a click.")
        if skipped:
            summary += f" Skipped {len(skipped)}: {'; '.join(skipped[:2])}."

        def run():
            r = self._w("apply_edits", {"edits": edits}, "Voice: quantize drums")
            return self._done(f"Moved {_n(len(plan), 'hit')}.", **r["result"]) if r["ok"] else self._err(r)
        return self._c2(summary, run)

    @staticmethod
    def _split_edits(items, plan, hits) -> list[dict]:
        """Cut every clip of every track at the same times (8 ms before each moving hit) and move each slice by its hit's shift.
        A gap after a slice moves later is filled by letting the earlier slice ring on; an overlap is taken off the earlier
        slice's tail, so no attack is cut. 8 ms fades at every join."""
        edits: list[dict] = []
        pre, fade = 0.008, 0.008
        for it in items:
            lo, hi = it["pos"], it["pos"] + it["len"]
            cuts = [(round(p["t"] - pre, 6), p["shift"]) for p in plan if lo + 0.01 < p["t"] - pre < hi - 0.01]
            if not cuts:
                continue
            sid = f"q-{it['guid']}"
            edits.append({"kind": "item_split", "id": sid, "item": it["guid"], "at": [c for c, _ in cuts]})
            shifts = [0.0] + [s for _, s in cuts]                     # piece 1 (before the first cut) stays
            for k, sh in enumerate(shifts):
                piece = {"ref": sid, "piece": k + 1}
                if sh:
                    edits.append({"kind": "item_move", "item": piece, "delta_s": round(sh, 6)})
                if k + 1 < len(shifts):
                    nxt = shifts[k + 1]
                    if nxt > sh:                                      # next slice moved later: ring on into the gap
                        edits.append({"kind": "item_trim", "item": piece, "right_s": -round(nxt - sh, 6)})
                    elif nxt < sh:                                    # next slice moved earlier: shorten this tail
                        edits.append({"kind": "item_trim", "item": piece, "right_s": round(sh - nxt, 6)})
                    edits.append({"kind": "item_set", "item": piece, "fade_out": fade})
                if k > 0:
                    edits.append({"kind": "item_set", "item": piece, "fade_in": fade})
        return edits

    @staticmethod
    def _stretch_edits(items, plan, hits) -> list[dict]:
        """Per clip: an anchor at each hit moved by its shift, guards half way to the neighbour hits that stay put, so only
        the space between hits stretches."""
        edits = []
        all_t = sorted(hits)
        for it in items:
            lo, hi = it["pos"], it["pos"] + it["len"]
            inside = [p for p in plan if lo + 0.02 < p["t"] < hi - 0.02]
            if not inside:
                continue
            mk = []
            for p in inside:
                i = all_t.index(p["t"]) if p["t"] in all_t else None
                prev = all_t[i - 1] if i else lo
                nxt = all_t[i + 1] if i is not None and i + 1 < len(all_t) else hi
                g1, g2 = (prev + p["t"]) / 2, (p["t"] + nxt) / 2
                if abs(p["shift"]) >= min(p["t"] - g1, g2 - p["t"]) * 0.9:
                    continue                                          # would cross a guard: leave this hit alone
                for t, sh in ((g1, 0.0), (p["t"], p["shift"]), (g2, 0.0)):
                    rel = t - lo
                    mk.append([round(rel + sh, 6), round(it.get("startoffs", 0.0) + rel * it.get("playrate", 1.0), 6)])
            if mk:
                edits.append({"kind": "stretch_markers", "item": it["guid"], "markers": mk})
        return edits
