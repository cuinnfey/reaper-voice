"""Batch 2, part 2 (research/BATCH2_DESIGN.md sections 2, 3, 4, 7, 9): chores that need the audio. Mixed into Toolbox.

Same flow as part 1: read (list_items), analyse in Python (numpy on the source files), plan, confirm, ONE bridge op (one
undo block). A plan remembers what it measured; if the clips change before the yes, it is refused.
Not in this part: stretch markers for doubles, the measured fake-stereo test for make_mono (both are part 3 / later)."""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from pathlib import Path
from typing import Literal

import numpy as np

from ..analysis import audio_io, breaths as br, loudness as ld, spectrum as sp, xcorr as xc
from ..matching.tracks import role_of

BREATH = "vb:breath"
MAX_CHANGE_DB = 12.0
PEAK_CEILING_DB = -1.0
MIN_STEP_DB = 0.3
FLOOR_DB = -50.0
ENV_SR = 16000


def _fmt_names(names: list[str], n: int = 3) -> str:
    return ", ".join(names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


def _db(x: float) -> str:
    return f"{x:+.1f}"


def items_hash(items: list[dict]) -> str:
    """Fingerprint of what a plan measured: any move, trim, volume change, split or delete changes it."""
    key = [(i["guid"], round(i["pos"], 4), round(i["len"], 4), round(i["vol"], 5), round(i.get("startoffs", 0), 4),
            bool(i.get("mute"))) for i in sorted(items, key=lambda x: x["guid"])]
    return hashlib.sha1(json.dumps(key).encode()).hexdigest()


class Batch2Audio:
    _sf_open = None                         # tests may inject a file opener; None = soundfile.SoundFile

    # ---------------------------------------------------------------- shared
    def _load_items(self, ts: list[dict]) -> tuple[list[dict] | None, dict | None, dict]:
        """(items of those tracks, error, track info by guid)."""
        r = self._w("list_items", {"guids": [t["guid"] for t in ts]})
        if not r["ok"]:
            return None, self._err(r), {}
        items = r["result"]["items"]
        for it in items:                      # REAPER 7.58 reports samplerate 0 for some WAVs (seen on a real session): ask the file
            if not it.get("samplerate") and it.get("file") and not audio_io.reject_reason(it):
                try:
                    import soundfile as sf
                    with (self._sf_open or sf.SoundFile)(it["file"]) as f:
                        it["samplerate"] = int(f.samplerate)
                except (OSError, RuntimeError, AttributeError, ValueError, TypeError):
                    pass
        return items, None, {t["guid"]: t for t in r["result"]["tracks"]}

    def _read(self, it: dict, t0: float | None = None, t1: float | None = None):
        return audio_io.Item(it, self._sf_open).read(t0, t1)

    def _stale(self, ts: list[dict], before: str) -> dict | None:
        """The clips changed since the plan was made: say so instead of editing something else."""
        items, err, _ = self._load_items(ts)
        if err:
            return err
        if items_hash(items) != before:
            return self._fail("The clips changed since I made that plan. Ask me again.", needs="replan")
        return None

    def _save_plan(self, name: str, data: dict) -> None:
        try:
            d = self._state_dir() / "plans"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{name}.json").write_text(json.dumps(data, indent=1, default=str))
        except OSError:
            pass                              # a plan file is a convenience, never a reason to fail

    @staticmethod
    def _overlapped(items: list[dict]) -> set[str]:
        """Guids of items that overlap a neighbour on the same track by more than 10 ms (comp lanes: which one plays is unknown)."""
        bad: set[str] = set()
        by: dict[str, list[dict]] = {}
        for i in items:
            by.setdefault(i["track"], []).append(i)
        for lst in by.values():
            lst.sort(key=lambda x: x["pos"])
            for a, b in zip(lst, lst[1:]):
                if a["pos"] + a["len"] - b["pos"] > 0.01:
                    bad |= {a["guid"], b["guid"]}
        return bad

    def _audible(self, ts: list[dict]) -> tuple[list[dict] | None, list[str], dict | None]:
        """(usable, non-overlapped items; skipped reasons; error)."""
        items, err, _ = self._load_items(ts)
        if err:
            return None, [], err
        ok, skipped = audio_io.usable(items)
        over = self._overlapped(ok)
        skipped += [f"{i['track_name']} clip at {i['pos']:.1f}s: overlaps another clip" for i in ok if i["guid"] in over]
        return [i for i in ok if i["guid"] not in over], skipped, None

    # ---------------------------------------------------------------- chore 1: level clips
    def level_items(self, track: str = "vocals", target_db: float | None = None, measure: Literal["lufs", "rms"] = "lufs",
                    strength_percent: float = 100, split_phrases: bool = False) -> dict:
        """Even out the clip volume on a track before compression ("clip gain riding"). Shows what it would change and asks for a yes. "Even out the lead vocal" = track "lead vocal". "To minus 20" = target_db -20.

        Args:
            track: Track name or group word, e.g. "vocals".
            target_db: Level to aim for. Leave empty to use the median clip of each track.
            measure: lufs (default) or rms.
            strength_percent: 100 = all the way to the target, 50 = half way.
            split_phrases: True also cuts each clip at its pauses and levels every phrase.
        """
        st = self._state()
        if b := self._recording_block("level_items", st):
            return b
        ts, err = self._targets(track, st)
        if err:
            return err
        items, skipped, err = self._audible(ts)
        if err:
            return err
        before = items_hash(self._load_items(ts)[0])
        strength = max(0.0, min(100.0, float(strength_percent))) / 100
        edits: list[dict] = []
        rows: list[dict] = []
        per_track: dict[str, list[dict]] = {}
        for it in items:
            try:
                x, sr = self._read(it)
            except (OSError, RuntimeError) as e:
                skipped.append(f"{it['track_name']} clip at {it['pos']:.1f}s: cannot read {Path(it['file']).name} ({type(e).__name__})")
                continue
            pieces = self._phrase_pieces(it, x, sr) if split_phrases else [(0.0, it["len"], x)]
            for k, (a, b2, seg) in enumerate(pieces):
                lvl = self._level(seg, sr, measure)
                if lvl is None:
                    skipped.append(f"{it['track_name']} clip at {it['pos'] + a:.1f}s: below {FLOOR_DB:g} dB, not a vocal")
                    if len(pieces) == 1:
                        continue
                cur = None if lvl is None else lvl + audio_io.db(audio_io.gain_of(it))
                row = {"item": it, "piece": k, "a": a, "b": b2, "level": cur, "peak": ld.peak_db(seg) + audio_io.db(audio_io.gain_of(it)),
                       "n_pieces": len(pieces), "gain": 0.0}
                rows.append(row)
                if cur is not None:
                    per_track.setdefault(it["track"], []).append(row)
        if not per_track:
            return self._fail("I found no clips to level" + (f" ({_fmt_names(skipped)})." if skipped else "."), skipped=skipped)
        targets = {}
        for g, lst in per_track.items():
            targets[g] = float(target_db) if target_db is not None else float(statistics.median(r["level"] for r in lst))
        up, down, flagged, same = [], [], 0, 0
        rows = [r for r in rows if r["level"] is not None or r["n_pieces"] > 1]
        for r in rows:
            if r["level"] is None:
                continue
            gain = strength * (targets[r["item"]["track"]] - r["level"])
            gain = max(-MAX_CHANGE_DB, min(MAX_CHANGE_DB, gain))
            if r["peak"] + gain > PEAK_CEILING_DB and gain > 0:
                gain = max(0.0, PEAK_CEILING_DB - r["peak"])
                flagged += 1
            r["gain"] = gain
            if abs(gain) < MIN_STEP_DB:
                same += 1
                r["gain"] = 0.0
            (up if gain >= MIN_STEP_DB else down if gain <= -MIN_STEP_DB else []).append(gain)
        if not up and not down:
            return self._done(f"The clips on {_fmt_names([t['name'] for t in ts])} are already within {MIN_STEP_DB:g} dB of each other.",
                              changed=False, skipped=skipped)
        edits = self._level_edits(rows)
        tgt = next(iter(targets.values())) if len(set(round(v, 1) for v in targets.values())) == 1 else None
        summary = (f"Even out {len(rows)} {'phrase' if split_phrases else 'clip'}{'s' if len(rows) != 1 else ''} on {_fmt_names([t['name'] for t in ts])}"
                   + (f" to {tgt:.1f} dB" if tgt is not None else "") + ". "
                   + (f"Raise {len(up)} (average {_db(sum(up) / len(up))} dB)" if up else "")
                   + (", " if up and down else "") + (f"lower {len(down)} (average {_db(sum(down) / len(down))} dB)" if down else "")
                   + (f", {same} already close" if same else "") + (f", {len(skipped)} skipped" if skipped else "") + "."
                   + (f" {flagged} held back to stay under {PEAK_CEILING_DB:g} dB peak." if flagged else ""))
        plan_id = f"level-{len(self.calls)}"
        self._save_plan(plan_id, {"summary": summary, "skipped": skipped, "rows": [
            {"clip": r["item"]["guid"], "track": r["item"]["track_name"], "at": round(r["item"]["pos"] + r["a"], 2),
             "level": round(r["level"], 1), "gain": round(r["gain"], 1)} for r in rows]})

        def run():
            if bad := self._stale(ts, before):
                return bad
            res = self._w("apply_edits", {"edits": edits}, f"Voice: level clips on {_fmt_names([t['name'] for t in ts], 2)}")
            if not res["ok"]:
                return self._err(res)
            return self._done(f"Leveled {len(up) + len(down)} clip{'s' if len(up) + len(down) != 1 else ''}.", **res["result"],
                              plan=plan_id)
        return self._c2(summary, run)

    @staticmethod
    def _level(x: np.ndarray, sr: int, measure: str) -> float | None:
        if measure == "rms":
            v = ld.rms_db(x, FLOOR_DB, frame=int(0.4 * sr))
            return v if v is not None and v > FLOOR_DB else None
        return ld.measure(x, sr, FLOOR_DB)

    @staticmethod
    def _level_edits(rows: list[dict]) -> list[dict]:
        edits: list[dict] = []
        by_item: dict[str, list[dict]] = {}
        for r in rows:
            by_item.setdefault(r["item"]["guid"], []).append(r)
        for guid, lst in by_item.items():
            lst.sort(key=lambda r: r["piece"])
            n = lst[0]["n_pieces"]
            if n > 1:
                it = lst[0]["item"]
                cuts = [round(it["pos"] + r["b"], 6) for r in lst[:-1]]
                edits.append({"kind": "item_split", "id": guid, "item": guid, "at": cuts})
                for r in lst:
                    if abs(r["gain"]) < 1e-9 and 0 < r["piece"] < n - 1:
                        continue
                    e = {"kind": "item_set", "item": {"ref": guid, "piece": r["piece"] + 1}, "vol_mul": 10 ** (r["gain"] / 20)}
                    if r["piece"] > 0:
                        e["fade_in"] = 0.005
                    if r["piece"] < n - 1:
                        e["fade_out"] = 0.005
                    edits.append(e)
            else:
                r = lst[0]
                if abs(r["gain"]) >= 1e-9:
                    edits.append({"kind": "item_set", "item": guid, "vol_mul": 10 ** (r["gain"] / 20)})
        return edits

    @staticmethod
    def _phrase_pieces(it: dict, x: np.ndarray, sr: int) -> list[tuple[float, float, np.ndarray]]:
        """Cut a clip at its pauses: (start, end, samples) in seconds from the clip start. Falls back to one piece."""
        hop = int(0.01 * sr)
        n = len(x) // hop
        if n < 20:
            return [(0.0, it["len"], x)]
        rms = 20 * np.log10(np.maximum(np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(axis=1)), 1e-9))
        loud = float(np.percentile(rms, 90))
        quiet = rms < max(loud - 30, FLOOR_DB)
        cuts, i = [], 0
        while i < n:
            if quiet[i]:
                j = i
                while j < n and quiet[j]:
                    j += 1
                if (j - i) * 0.01 >= 0.35 and i > 0 and j < n:
                    mid = (i + j) // 2 * hop
                    w = x[max(0, mid - int(0.005 * sr)): mid + int(0.005 * sr)]
                    zc = np.where(np.diff(np.signbit(w)))[0]
                    if zc.size:
                        mid = max(0, mid - int(0.005 * sr)) + int(zc[np.argmin(np.abs(zc - len(w) // 2))])
                    cuts.append(mid)
                i = j
            else:
                i += 1
        # pieces under 400 ms are merged into the louder neighbour (the cut next to the louder neighbour goes)
        def piece_rms(a, b):
            seg = x[a:b]
            return float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0
        while True:
            edges = [0] + cuts + [len(x)]
            short = next((k for k in range(len(edges) - 1) if (edges[k + 1] - edges[k]) / sr < 0.4), None)
            if short is None or not cuts:
                break
            left = piece_rms(edges[short - 1], edges[short]) if short > 0 else -1
            right = piece_rms(edges[short + 1], edges[short + 2]) if short + 2 < len(edges) else -1
            cuts.pop(short - 1 if (left >= right and short > 0) or short == len(edges) - 2 else short)
        edges = [0] + cuts + [len(x)]
        return [(edges[k] / sr, edges[k + 1] / sr, x[edges[k]:edges[k + 1]]) for k in range(len(edges) - 1)]

    # ---------------------------------------------------------------- chore 2: breaths
    def fix_breaths(self, track: str = "vocals", action: Literal["find", "lower", "cut", "fade"] = "find", amount_db: float = -12,
                    sensitivity: Literal["low", "normal", "high"] = "normal") -> dict:
        """Find breaths on a vocal track and mark them as regions. Then lower, cut or fade the ones still marked. "Find the breaths on the lead vocal" = action find. "Lower the breaths by ten" = action lower, amount_db -10. Lower, cut and fade ask for a yes.

        Args:
            track: Track name or group word.
            action: find (adds regions named vb:breath), lower, cut, or fade.
            amount_db: How much to lower, negative. Used by lower.
            sensitivity: low, normal or high (find only).
        """
        st = self._state()
        if b := self._recording_block("fix_breaths", st):
            return b
        ts, err = self._targets(track, st)
        if err:
            return err
        items, skipped, err = self._audible(ts)
        if err:
            return err
        if action == "find":
            return self._find_breaths(ts, items, skipped, sensitivity)
        r = self._w("list_markers", {})
        if not r["ok"]:
            return self._err(r)
        regions = sorted((m for m in r["result"]["markers"] if m["region"] and m["name"].startswith(BREATH)), key=lambda m: m["pos"])
        if not regions:
            return self._fail("There are no breath markers. Say: find the breaths first.", needs="retry")
        amount = -abs(float(amount_db)) if action == "lower" else 0.0
        by_item: dict[str, list[tuple[float, float]]] = {}
        orphans = 0
        for m in regions:
            host = next((i for i in items if i["pos"] <= m["pos"] and m["end"] <= i["pos"] + i["len"]), None)
            if host is None:
                orphans += 1
                continue
            by_item.setdefault(host["guid"], []).append((m["pos"], m["end"]))
        n_use = sum(len(v) for v in by_item.values())
        if not n_use:
            return self._fail(f"None of the {len(regions)} breath markers sits inside one clip on {_fmt_names([t['name'] for t in ts])}.")
        before = items_hash(self._load_items(ts)[0])
        edits = self._breath_edits(items, by_item, action, amount)
        what = {"lower": f"Lower {n_use} breath{'s'} by {abs(amount):g} dB",
                "cut": f"Cut out {n_use} breath{'s'} (the clips get gaps, timing does not move)",
                "fade": f"Fade {n_use} breath{'s'} down and up"}[action]
        summary = f"{what} on {_fmt_names([t['name'] for t in ts])}." + (f" {orphans} markers are outside any clip and are skipped." if orphans else "")
        if action == "cut":
            summary += " Cutting leaves silence where the room tone was; lower by 30 dB is gentler."

        def run():
            if bad := self._stale(ts, before):
                return bad
            res = self._w("apply_edits", {"edits": edits}, f"Voice: {action} breaths")
            return self._done(f"{action.capitalize()}ed {n_use} breaths." if action != "cut" else f"Cut {n_use} breaths.",
                              **res["result"]) if res["ok"] else self._err(res)
        return self._c2(summary, run)

    def _find_breaths(self, ts, items, skipped, sensitivity) -> dict:
        regions, per = [], {}
        for it in items:
            try:
                x, sr = self._read(it)
            except (OSError, RuntimeError) as e:
                skipped.append(f"{it['track_name']} clip at {it['pos']:.1f}s: cannot read the file ({type(e).__name__})")
                continue
            for b in br.find_breaths(x * audio_io.gain_of(it), sr, sensitivity):
                regions.append((it["pos"] + float(b.start), it["pos"] + float(b.end), float(b.score), it["track_name"]))
                per[it["track_name"]] = per.get(it["track_name"], 0) + 1
        regions.sort()
        payload = [{"start": round(a, 4), "end": round(b, 4), "name": f"{BREATH} {k + 1} ({s:.2f})",
                    "color": {"r": 240, "g": 140, "b": 30}} for k, (a, b, s, _) in enumerate(regions)]
        r = self._w("review_markers", {"clear_prefix": BREATH, "regions": payload}, "Voice: mark breaths")
        if not r["ok"]:
            return self._err(r)
        where = ", ".join(f"{n} on {t}" for t, n in per.items())
        txt = (f"Found {len(regions)} possible breath{'s' if len(regions) != 1 else ''}" + (f" ({where})" if where else "")
               + ". Check the orange regions, say next marker to step through them, and delete the wrong ones. "
               "Then say lower the breaths." if regions else
               "I found no breaths. Try higher sensitivity.")
        if skipped:
            txt += f" Skipped {len(skipped)} clip{'s' if len(skipped) != 1 else ''}."
        return self._done(txt, found=len(regions), regions=payload, skipped=skipped)

    @staticmethod
    def _breath_edits(items, by_item, action, amount) -> list[dict]:
        edits: list[dict] = []
        hosts = {i["guid"]: i for i in items}
        for guid, regs in by_item.items():
            it = hosts[guid]
            merged: list[list[float]] = []
            for a, b in sorted(regs):
                a, b = max(a, it["pos"] + 0.002), min(b, it["pos"] + it["len"] - 0.002)
                if b - a < 0.02:
                    continue
                if merged and a <= merged[-1][1] + 0.001:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            if not merged:
                continue
            at = [round(t, 6) for ab in merged for t in ab]
            edits.append({"kind": "item_split", "id": f"br-{guid}", "item": guid, "at": at})
            for k, (a, b) in enumerate(merged):
                mid, before_p, after_p = {"ref": f"br-{guid}", "piece": 2 * k + 2}, {"ref": f"br-{guid}", "piece": 2 * k + 1}, \
                    {"ref": f"br-{guid}", "piece": 2 * k + 3}
                if action == "lower":
                    edits.append({"kind": "item_set", "item": mid, "vol_mul": 10 ** (amount / 20), "fade_in": min(0.015, (b - a) / 2),
                                  "fade_out": min(0.015, (b - a) / 2)})
                elif action == "fade":
                    edits.append({"kind": "item_set", "item": mid, "fade_in": (b - a) / 2, "fade_out": (b - a) / 2})
                else:
                    edits.append({"kind": "item_delete", "item": mid})
                    edits.append({"kind": "item_set", "item": before_p, "fade_out": 0.01})
                    edits.append({"kind": "item_set", "item": after_p, "fade_in": 0.01})
        edits.append({"kind": "region_delete", "prefix": BREATH})
        return edits

    # ---------------------------------------------------------------- chore 6: resonances
    def find_resonances(self, tracks: list[str] | str, max_bands: int = 4, min_prominence_db: float = 6) -> dict:
        """Look for narrow ringing frequencies on tracks and propose EQ cuts, then ask for a yes before adding them. "Find resonances on the snare" = tracks "snare".

        Args:
            tracks: Track names or group words.
            max_bands: Most cuts per track.
            min_prominence_db: How far a peak must stick out, in dB.
        """
        st = self._state()
        if b := self._recording_block("find_resonances", st):
            return b
        ts, err = self._targets(tracks, st)
        if err:
            return err
        max_bands = max(1, min(8, int(max_bands)))
        found: dict[str, list[sp.Resonance]] = {}
        notes: list[str] = []
        for t in ts:
            items, skipped, err = self._audible([t])
            if err:
                return err
            notes += skipped
            parts, sr0 = [], None
            for it in items:
                try:
                    x, sr = self._read(it)
                except (OSError, RuntimeError):
                    notes.append(f"{t['name']}: cannot read {Path(it['file']).name}")
                    continue
                if sr0 is None:
                    sr0 = sr
                parts.append(xc.to_rate(x * audio_io.gain_of(it), sr, sr0))
            if not parts:
                notes.append(f"{t['name']}: no audio clips")
                continue
            res, why = sp.find_resonances(np.concatenate(parts), sr0, max_bands, float(min_prominence_db))
            if why:
                notes.append(f"{t['name']}: {why}")
            elif res:
                found[t["guid"]] = res
        if not found:
            return self._done("I found no clear resonances" + (f" ({'; '.join(notes[:3])})" if notes else "") + ".", found=0)
        names = {t["guid"]: t for t in ts}
        parts_txt = []
        for g, res in found.items():
            have = " (it already has effects, so some of this may be done)" if names[g]["fx"] else ""
            parts_txt.append(f"{len(res)} on {names[g]['name']}: " + ", ".join(
                f"{r.freq_hz / 1000:.1f} kHz" if r.freq_hz >= 1000 else f"{r.freq_hz:.0f} Hz" for r in res) + have)
        summary = ("Found " + "; ".join(parts_txt) + ". Cuts: " + "; ".join(
            f"{names[g]['name']} " + ", ".join(f"{r.gain_db:+.1f} dB" for r in res) for g, res in found.items())
            + ". Add them with ReaEQ? Pads and held notes can look like resonances.")
        groups = [{"guid": g, "bands": [{"band_type": r.band_type, "freq_hz": r.freq_hz, "gain_db": r.gain_db, "q": r.q} for r in res]}
                  for g, res in found.items()]
        self._save_plan(f"resonance-{len(self.calls)}", {"summary": summary, "found": {names[g]["name"]: [r.__dict__ for r in res]
                                                                                 for g, res in found.items()}})

        def run():
            res = self._w("add_eq_bands", {"tracks": groups, "fx": "ReaEQ", "ensure_fx": True}, "Voice: cut resonances")
            if not res["ok"]:
                return self._err(res)
            n = sum(len(g["bands"]) for g in groups)
            return self._done(f"Added {n} EQ cut{'s' if n != 1 else ''}.", **res["result"])
        return self._c2(summary, run)

    # ---------------------------------------------------------------- chore 3: doubles
    def align_doubles(self, lead: str, doubles: list[str] | str, max_shift_ms: float = 60, stretch: bool = False) -> dict:
        """Line up double-tracked vocals with the lead, phrase by phrase, by moving clips. Shows the lag first and asks for a yes. "Line up the doubles with the lead" = lead "lead", doubles "doubles".

        Args:
            lead: The lead track.
            doubles: The double tracks.
            max_shift_ms: Largest move to look for, in milliseconds.
            stretch: True = also line up inside phrases with stretch markers (adds stretch sound). Only when the user says stretch.
        """
        st = self._state()
        if b := self._recording_block("align_doubles", st):
            return b
        lt, err = self._one(lead, st)
        if err:
            return err
        ds, err = self._targets(doubles, st)
        if err:
            return err
        ds = [d for d in ds if d["guid"] != lt["guid"]]
        if not ds:
            return self._fail("Which tracks are the doubles?", needs="choose")
        max_ms = max(5.0, min(200.0, float(max_shift_ms)))
        everything = [lt] + ds
        items, skipped, err = self._audible(everything)
        if err:
            return err
        before = items_hash(self._load_items(everything)[0])
        lead_items = [i for i in items if i["track"] == lt["guid"]]
        if not lead_items:
            return self._fail(f"{lt['name']} has no clips I can read" + (f" ({_fmt_names(skipped)})." if skipped else "."))
        t0 = min(i["pos"] for i in items)
        t1 = max(i["pos"] + i["len"] for i in items)
        try:
            lead_tl = audio_io.timeline(lead_items, t0, t1, ENV_SR, self._sf_open)
            dbl_tl = {d["guid"]: audio_io.timeline([i for i in items if i["track"] == d["guid"]], t0, t1, ENV_SR, self._sf_open) for d in ds}
        except (OSError, RuntimeError) as e:
            return self._fail(f"I cannot read an audio file ({type(e).__name__}: {e}).")
        edits: list[dict] = []
        lines, unclear_total = [], 0
        for d in ds:
            lags = xc.phrase_lags(lead_tl, dbl_tl[d["guid"]], ENV_SR, max_ms)
            good = [p for p in lags if p.lag_ms is not None]
            unclear_total += len(lags) - len(good)
            if not good:
                lines.append(f"{d['name']}: no phrase matched the lead clearly enough")
                continue
            vals = [p.lag_ms for p in good]
            avg = sum(vals) / len(vals)
            lines.append(f"{d['name']} is on average {abs(avg):.0f} ms {'late' if avg > 0 else 'early'} over {len(good)} phrases "
                         f"(range {min(abs(v) for v in vals):.0f} to {max(abs(v) for v in vals):.0f})")
            if stretch:
                edits += self._double_stretch([i for i in items if i["track"] == d["guid"]],
                                              xc.window_lags(lead_tl, dbl_tl[d["guid"]], ENV_SR, max_ms), t0)
            else:
                edits += self._double_edits([i for i in items if i["track"] == d["guid"]], lags, dbl_tl[d["guid"]], t0)
        if not edits:
            return self._done("; ".join(lines).capitalize() + ". Nothing to move." if lines else "Nothing to move.", changed=False)
        summary = ("; ".join(lines) + (". Stretch the double inside each phrase to match the lead (stretch markers; this changes the sound "
                                       "a little)?" if stretch else ". Move each phrase to match the lead?") + (f" {unclear_total} phrases were too unclear and stay as they are."
                                                                                   if unclear_total else ""))
        moved = sum(1 for e in edits if e["kind"] == "item_move") + sum(len(e["markers"]) for e in edits if e["kind"] == "stretch_markers")

        def run():
            if bad := self._stale(everything, before):
                return bad
            res = self._w("apply_edits", {"edits": edits}, "Voice: align doubles")
            return self._done(f"Moved {moved} phrase{'s' if moved != 1 else ''} to match {lt['name']}.", **res["result"]) if res["ok"] \
                else self._err(res)
        return self._c2(summary, run)

    @staticmethod
    def _double_stretch(items: list[dict], wl: list[tuple[float, float]], t0: float, lo_slope: float = 0.85, hi_slope: float = 1.15) -> list[dict]:
        """Stretch markers per double clip: an anchor at each window centre moved by minus its lag, pinned at both clip ends.
        An anchor that would make the stretch between neighbours steeper than 0.85..1.15 is dropped."""
        edits = []
        for it in items:
            lo, hi = it["pos"], it["pos"] + it["len"]
            so, rate = it.get("startoffs", 0.0), it.get("playrate", 1.0)
            pts = [(0.0, 0.0)]
            for c, lag in wl:
                t = t0 + c
                if lo + 0.05 < t < hi - 0.05 and abs(lag) >= 1.0:
                    pts.append((t - lo, -lag / 1000))
            pts.append((it["len"], 0.0))
            kept = [pts[0]]
            for rel, sh in pts[1:]:
                prel, psh = kept[-1]
                src_d = rel - prel
                slope = (rel + sh - (prel + psh)) / src_d if src_d > 0 else 0
                if lo_slope <= slope <= hi_slope:
                    kept.append((rel, sh))
                elif rel == it["len"]:                       # the end pin must stay: drop anchors before it until it fits
                    while len(kept) > 1:
                        prel, psh = kept[-1]
                        if lo_slope <= (rel - (prel + psh)) / (rel - prel) <= hi_slope:
                            break
                        kept.pop()
                    kept.append((rel, sh))
            inner = kept[1:-1]
            if not inner:
                continue
            mk = [[round(r + sh, 6), round(so + r * rate, 6)] for r, sh in kept]
            edits.append({"kind": "stretch_markers", "item": it["guid"], "markers": mk})
        return edits

    @staticmethod
    def _double_edits(items: list[dict], lags: list[xc.PhraseLag], tl: np.ndarray, t0: float) -> list[dict]:
        """Split each double clip in the pauses between lead phrases, shift each piece by its phrase's lag."""
        edits: list[dict] = []
        sr = ENV_SR
        for it in items:
            lo, hi = it["pos"], it["pos"] + it["len"]
            inside = [p for p in lags if p.end + t0 > lo and p.start + t0 < hi]
            if not inside:
                continue
            cuts = []
            for p, q in zip(inside, inside[1:]):
                # the pause as the DOUBLE has it: each lead phrase edge shifted by that phrase's lag (late = positive)
                g0, g1 = p.end + t0 + (p.lag_ms or 0.0) / 1000, q.start + t0 + (q.lag_ms or 0.0) / 1000
                if g1 - g0 < 0.1:
                    continue
                a, b = int((g0 - t0) * sr), int((g1 - t0) * sr)
                seg = np.abs(tl[a:b])
                if len(seg) == 0:
                    continue
                # quietest 10 ms inside the pause, keeping 30 ms away from both phrase edges ("valid": no zero padding at the ends)
                w, edge = int(0.01 * sr), int(0.03 * sr)
                inner = seg[edge: len(seg) - edge] if len(seg) > 2 * edge + w else seg
                sm = np.convolve(inner, np.ones(w) / w, mode="valid") if len(inner) > w else inner
                k = int(np.argmin(sm)) + (edge if inner is not seg else 0) + w // 2
                c = g0 + k / sr
                if lo + 0.02 < c < hi - 0.02:
                    cuts.append(round(c, 6))
            bounds = [lo] + cuts + [hi]
            piece_lag = []
            for k in range(len(bounds) - 1):
                ps = [p for p in inside if p.lag_ms is not None and p.end + t0 > bounds[k] and p.start + t0 < bounds[k + 1]]
                piece_lag.append(statistics.median(p.lag_ms for p in ps) if ps else None)
            if all(l is None or abs(l) < 1.0 for l in piece_lag):
                continue
            ref = (lambda k: {"ref": f"dbl-{it['guid']}", "piece": k + 1}) if cuts else (lambda k: it["guid"])
            if cuts:
                edits.append({"kind": "item_split", "id": f"dbl-{it['guid']}", "item": it["guid"], "at": cuts})
            new_pos = []
            for k, lag in enumerate(piece_lag):
                delta = 0.0 if lag is None or abs(lag) < 1.0 else -lag / 1000
                if delta:
                    edits.append({"kind": "item_move", "item": ref(k), "delta_s": delta})
                new_pos.append((bounds[k] + delta, bounds[k + 1] + delta))
            for k in range(1, len(new_pos)):                      # trim the start of a piece that now overlaps the one before
                over = new_pos[k - 1][1] - new_pos[k][0]
                if over > 0.01 and piece_lag[k] is not None:
                    edits.append({"kind": "item_trim", "item": ref(k), "left_s": over})
        return edits

    # ---------------------------------------------------------------- chore 8: drum mics
    def align_mics(self, reference: str | None = None, mics: list[str] | str | None = None,
                   action: Literal["align", "check", "save_baseline"] = "align", max_ms: float = 8) -> dict:
        """Measure the time offset and polarity of drum mics against a reference mic, and fix them (align), check whether a mic has moved since the baseline (check), or remember the current setup (save_baseline). "Align the snare bottom to the snare top" = reference "snare top", mics "snare bottom". "Has a mic moved" = action check.

        Args:
            reference: The mic the others are lined up to. For check it can stay empty (the saved baseline knows it).
            mics: The other mics. Leave empty for the other tracks in the reference's folder.
            action: align, check or save_baseline.
            max_ms: Largest offset to look for, in milliseconds.
        """
        st = self._state()
        if b := self._recording_block("align_mics", st):
            return b
        if not reference:
            r = self._w("mic_baseline_get", {})
            try:
                saved = list(json.loads(r["result"]["data"])) if r["ok"] and r["result"].get("found") else []
            except ValueError:
                saved = []
            if action == "check" and len(saved) == 1:
                reference = saved[0]
            else:
                return self._fail("Which mic is the reference?" + (f" Saved baselines: {', '.join(saved)}." if saved else ""),
                                  needs="choose", candidates=saved)
        ref, err = self._one(reference, st)
        if err:
            return err
        if mics:
            ms, err = self._targets(mics, st)
            if err:
                return err
            ms = [m for m in ms if m["guid"] != ref["guid"]]
        else:
            ms = self._folder_mates(st["tracks"], ref)
        if not ms:
            return self._fail(f"Which mics should I line up to {ref['name']}? Say their names.", needs="choose")
        max_ms = max(1.0, min(30.0, float(max_ms)))
        items, skipped, err = self._audible([ref] + ms)
        if err:
            return err
        _, _, tinfo = self._load_items([ref] + ms)
        ref_items = [i for i in items if i["track"] == ref["guid"]]
        if not ref_items:
            return self._fail(f"{ref['name']} has no clips I can read" + (f" ({_fmt_names(skipped)})." if skipped else "."))
        sr = int(ref_items[0]["samplerate"])
        t0 = min(i["pos"] for i in ref_items)
        t1 = min(max(i["pos"] + i["len"] for i in ref_items), t0 + 240.0)
        try:
            ref_x = audio_io.timeline(ref_items, t0, t1, sr, self._sf_open)
            hits = xc.find_hits(ref_x, sr, xc.band_for(ref["name"] + " " + str(role_of(ref["name"]))))
            results: dict[str, xc.MicResult | None] = {}
            for m in ms:
                mi = [i for i in items if i["track"] == m["guid"]]
                results[m["guid"]] = xc.mic_vs_reference(ref_x, audio_io.timeline(mi, t0, t1, sr, self._sf_open), sr, hits, max_ms) if mi else None
        except (OSError, RuntimeError) as e:
            return self._fail(f"I cannot read an audio file ({type(e).__name__}: {e}).")
        if len(hits) < 3:
            return self._fail(f"I found only {len(hits)} clear hit{'s' if len(hits) != 1 else ''} on {ref['name']}. "
                              "I need a track with drum hits to line mics up.")
        names = {m["guid"]: m for m in ms}
        if action == "save_baseline":
            return self._mic_save(ref, names, results, sr, st)
        if action == "check":
            return self._mic_check(ref, names, results)
        lines, edits, bad = [], [], []
        for g, r in results.items():
            m = names[g]
            if r is None:
                bad.append(f"{m['name']} has no clips")
            elif not r.reliable:
                bad.append(f"{m['name']}: {r.why}")
            elif abs(r.lag_ms) < 0.03 and not r.polarity_flipped and abs(tinfo[g]["play_offset"]) < 1e-9 and not tinfo[g]["phase"]:
                lines.append(f"{m['name']} already lines up with {ref['name']}")
            else:
                samples = int(round(r.lag_ms * sr / 1000))
                cm = abs(r.lag_ms) * 34.3
                lines.append(f"{m['name']} is {abs(r.lag_ms):.2f} ms ({abs(samples)} samples, about {cm:.0f} cm) "
                             f"{'late' if r.lag_ms > 0 else 'early'} against {ref['name']}" + (", polarity flipped" if r.polarity_flipped else "")
                             + (" (a large offset, check it makes sense)" if abs(r.lag_ms) > 5 else ""))
                edits.append({"kind": "track_set", "guid": g, "set": {"D_PLAY_OFFSET": float(-samples), "I_PLAY_OFFSET_FLAG": 2,
                                                                      "B_PHASE": 1 if r.polarity_flipped else 0}})
        if not edits:
            return self._done(("; ".join(lines + bad) + ".") if lines or bad else "Nothing to change.", changed=False, unreliable=bad)
        summary = "; ".join(lines) + ". Set the play offset and polarity on " + _fmt_names([names[e["guid"]]["name"] for e in edits]) + "?"
        if bad:
            summary += " Left alone: " + "; ".join(bad[:3]) + "."
        summary += f" Based on {len(hits)} hits."

        def run():
            res = self._w("apply_edits", {"edits": edits}, "Voice: align mics")
            return self._done(f"Aligned {len(edits)} mic{'s' if len(edits) != 1 else ''} to {ref['name']}.", **res["result"]) if res["ok"] \
                else self._err(res)
        return self._c2(summary, run)

    @staticmethod
    def _folder_mates(tracks: list[dict], ref: dict) -> list[dict]:
        """Other (non-folder) tracks inside the folder that holds `ref`."""
        idx = next((i for i, t in enumerate(tracks) if t["guid"] == ref["guid"]), None)
        if idx is None:
            return []
        for p in range(idx - 1, -1, -1):
            if tracks[p].get("depth", 0) > 0:
                kids, d = [], tracks[p]["depth"]
                for t in tracks[p + 1:]:
                    kids.append(t)
                    d += t.get("depth", 0)
                    if d <= 0:
                        break
                if any(k["guid"] == ref["guid"] for k in kids):
                    return [k for k in kids if k["guid"] != ref["guid"] and k.get("depth", 0) <= 0]
        return []

    def _mic_save(self, ref, names, results, sr, st) -> dict:
        data = {"reference": ref["name"], "mics": {names[g]["name"]: {"lag_ms": r.lag_ms, "flipped": r.polarity_flipped, "rho": r.rho,
                                                                       "hits": r.hits_used}
                                                   for g, r in results.items() if r is not None and r.reliable}}
        if not data["mics"]:
            return self._fail("No mic was reliable enough to save a baseline.")
        r = self._w("mic_baseline_get", {})
        old = {}
        try:
            old = json.loads(r["result"]["data"]) if r["ok"] and r["result"].get("found") else {}
        except ValueError:
            pass
        old[ref["name"]] = data
        blob = json.dumps(old)
        w = self._w("mic_baseline_set", {"data": blob}, "Voice: save mic baseline")
        if not w["ok"]:
            return self._err(w)
        path = st["project"].get("path") or ""
        if st["project"].get("saved", True) and path.startswith("/"):
            try:
                (Path(path).parent / "reaper_voice_baseline.json").write_text(blob)
            except OSError:
                pass
        return self._done(f"Saved the mic baseline for {len(data['mics'])} mic{'s' if len(data['mics']) != 1 else ''} against {ref['name']}.",
                          baseline=data)

    def _mic_check(self, ref, names, results) -> dict:
        r = self._w("mic_baseline_get", {})
        try:
            base = json.loads(r["result"]["data"]).get(ref["name"]) if r["ok"] and r["result"].get("found") else None
        except ValueError:
            base = None
        if not base:
            return self._fail(f"There is no saved baseline for {ref['name']}. Say: save the mic baseline.", needs="retry")
        out, moved = [], 0
        for g, res in results.items():
            m = names[g]
            b = base["mics"].get(m["name"])
            if b is None:
                out.append(f"{m['name']} has no baseline")
            elif res is None or not res.reliable:
                out.append(f"{m['name']}: could not measure ({res.why if res else 'no clips'})")
            elif res.polarity_flipped != b["flipped"]:
                out.append(f"{m['name']}: polarity changed"); moved += 1
            elif abs(b["rho"]) - abs(res.rho) > 0.25:
                out.append(f"{m['name']}: looks like a different mic or source"); moved += 1
            elif abs(res.lag_ms - b["lag_ms"]) > 0.15:
                out.append(f"{m['name']} lag changed from {b['lag_ms']:.2f} to {res.lag_ms:.2f} ms (about {abs(res.lag_ms - b['lag_ms']) * 34.3:.0f} cm). "
                           "Probably moved"); moved += 1
            else:
                out.append(f"{m['name']} is where it was")
        return self._done("; ".join(out) + ".", moved=moved)

    # ---------------------------------------------------------------- probe P7 (smoke step 60, hidden from the LLM)
    def probe_audio_files(self, tracks: list[str] | str = "all") -> dict:
        """P7: can Python read the audio files of these tracks? One line per file type, plus every file that fails."""
        st = self._state()
        ts, err = self._targets(tracks, st)
        if err:
            return err
        items, err, _ = self._load_items(ts)
        if err:
            return err
        kinds: dict[str, list[int]] = {}
        bad, rejected = [], []
        import soundfile as sf
        for it in items:
            why = audio_io.reject_reason(it)
            if why:
                rejected.append(f"{it['track_name']}: {why}")
                continue
            ext = Path(it["file"]).suffix.lower() or "?"
            k = kinds.setdefault(ext, [0, 0])
            try:
                info = sf.info(it["file"])
                self._read(it, it["pos"], min(it["pos"] + 1.0, it["pos"] + it["len"]))
                k[0] += 1
                kinds[f"{ext} {info.subtype}"] = kinds.get(f"{ext} {info.subtype}", [0, 0])
                kinds[f"{ext} {info.subtype}"][0] += 1
            except Exception as e:
                k[1] += 1
                bad.append(f"{Path(it['file']).name}: {type(e).__name__}: {e}")
        summary = "; ".join(f"{k}: {v[0]} readable" + (f", {v[1]} NOT" if v[1] else "") for k, v in kinds.items() if " " in k or v[1])
        txt = (f"{len(items)} clips. " + (summary or "no audio files") + "."
               + (f" Cannot read: {'; '.join(bad[:4])}." if bad else "") + (f" Not analysed: {_fmt_names(rejected)}." if rejected else ""))
        return self._done(txt, readable=sum(v[0] for k, v in kinds.items() if " " not in k), unreadable=bad, rejected=rejected)
