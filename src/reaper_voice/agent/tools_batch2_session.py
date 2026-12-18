"""Batch 2, part 1 (research/BATCH2_DESIGN.md sections 5, 6, 8, 10, 13): automation-aware volume moves, FX bus,
make mono, preset browsing, render. Mixed into Toolbox.

Every chore is one LLM-visible tool. Writes follow plan -> confirm -> one bridge op (one undo step). Audio analysis
(fake-stereo detection, measured energy match) is part 2: here the mono level fix is the analytic pan-law number."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Literal

from ..config import user_dir
from ..envelopes import mono_comp_db
from ..matching.fx import resolve_fx_entry
from ..presets.browse import PresetCache, find_presets
from ..render.presets import RenderPresets, describe_normalize, old_name, what_overlay, with_pattern_suffix

BUS_NAME = re.compile(r"\b(bus|verb|reverb|delay|echo|fx)\b", re.I)
BUS_DEFAULT_DB = {"reverb": -12.0, "delay": -15.0, "parallel_comp": 0.0}
BUS_SUFFIX = {"reverb": "Verb", "delay": "Delay", "parallel_comp": "Parallel"}
BUS_QUERY = {"reverb": "reverb", "delay": "delay", "parallel_comp": "ReaComp"}
STOCK_BUS = {"reverb": "ReaVerbate", "delay": "ReaDelay", "parallel_comp": "ReaComp"}
PRESET_LIMIT = "I can't hear it, I only step through names."
MAX_RENDER_RENAMES = 20


def _names(ts: list[dict], n: int = 3) -> str:
    return ", ".join(t["name"] for t in ts[:n]) + (f" and {len(ts) - n} more" if len(ts) > n else "")


def _db(x: float) -> str:
    return f"{x:+.1f}".replace("+0.0", "0").replace("-0.0", "0")


class Batch2Session:
    _exists = staticmethod(os.path.exists)

    @staticmethod
    def _file_size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    @staticmethod
    def _move_file(src: str, dst: str) -> None:
        os.replace(src, dst)

    def _init_batch2(self) -> None:
        self._last_matches: dict = {}
        self._ab: dict = {}

    def _state_dir(self) -> Path:
        return Path(self.cfg.state_dir).expanduser() if self.cfg.state_dir else user_dir()

    def _c2(self, summary: str, run, plan_id: str | None = None) -> dict:
        return self._confirm(summary, run, plan_id, timeout_s=self.cfg.batch2_confirm_timeout_s)

    # ===================================================================================================
    # chore 4: automation versus fader
    # ===================================================================================================
    def _trim_gain(self, ts: list[dict], db: float, method: str) -> dict:
        """Relative gain by ONE method on every track, whatever its automation mode: a static trim (Trim Volume envelope
        or a tagged JS plugin). The fader and the user's automation curves are not touched."""
        c = self.cfg
        edits = [{"guid": t["guid"], "db": db} for t in ts]
        label = f"Voice: {', '.join(t['name'] for t in ts[:3])} {db:+g} dB"

        def run():
            r = self._w("trim_tracks", {"tracks": edits, "method": method}, label)
            if not r["ok"]:
                return self._err(r)
            word = "Raised" if db > 0 else "Lowered"
            where = {"trim_env": "with the Trim Volume envelope",}.get(method, "")
            return self._done(f"{word} {len(ts)} track{'s' if len(ts) != 1 else ''} by {abs(db):g} dB {where}. "
                              "The faders and your automation were not touched.".replace("  ", " "), tracks=r["result"]["tracks"])
        if abs(db) > c.big_move_db or len(ts) > c.bulk_track_limit:
            why = "big move" if abs(db) > c.big_move_db else f"{len(ts)} tracks"
            return self._confirm(f"{why}: change volume by {db:+g} dB on {len(ts)} track(s) ({_names(ts)}).", run)
        return run()

    def _automation_volume(self, ts: list[dict], db: float) -> dict | None:
        """Relative volume move that lands even on automated tracks. None = no track has volume automation, so the
        normal fader path runs. Otherwise the whole move is one shift_volume op."""
        r = self._w("track_volume_mode", {"guids": [t["guid"] for t in ts]})
        if not r["ok"]:
            return None
        info = r["result"]["tracks"]
        auto = [i for i in info if i["env_active"]]
        if not auto:
            return None
        fm = list(self.cfg.automation_fader_modes)
        bad = [i for i in auto if i["automode"] >= 2 and i["automode"] not in fm]
        if bad:
            names = ", ".join(i["name"] for i in bad[:3])
            return self._fail(f"{names} {'is' if len(bad) == 1 else 'are'} in write mode. Switch to read first.", needs="stop")
        c = self.cfg
        edits = [{"guid": t["guid"], "db": db} for t in ts]
        label = f"Voice: {', '.join(t['name'] for t in ts[:3])} {db:+g} dB"

        def run():
            r2 = self._w("shift_volume", {"tracks": edits, "fader_modes": fm}, label)
            if not r2["ok"]:
                return self._err(r2)
            d = r2["result"]
            moved = [x for x in d["tracks"] if x["via"] == "envelope"]
            word = "Raised" if db > 0 else "Lowered"
            txt = f"{word} {len(ts)} track{'s' if len(ts) != 1 else ''} by {abs(db):g} dB."
            if moved:
                txt += (f" {len(moved)} of them had volume automation, so I moved their automation points ({d['points']} points).")
            clamped = sum(x.get("clamped", 0) for x in moved)
            if clamped:
                txt += f" {clamped} point{'s' if clamped != 1 else ''} stopped at +12 dB."
            return self._done(txt, tracks=d["tracks"], points=d["points"])
        if abs(db) > c.big_move_db or len(ts) > c.bulk_track_limit:
            why = "big move" if abs(db) > c.big_move_db else f"{len(ts)} tracks"
            return self._confirm(f"{why}: change volume by {db:+g} dB on {len(ts)} track(s) ({_names(ts)}). "
                                 f"{len(auto)} have volume automation, their points will move.", run)
        return run()

    # ===================================================================================================
    # chore 5: FX bus
    # ===================================================================================================
    def make_fx_bus(self, sources: list[str] | str, kind: Literal["reverb", "delay", "parallel_comp"] = "reverb",
                    name: str | None = None, pre_fader: bool = False, send_db: float | None = None,
                    plugin: str | None = None) -> dict:
        """Make an effects bus (reverb, delay or parallel compression) and send the chosen tracks to it. "Make a vocal reverb bus with the lead and the backing vocals" = sources ["lead", "backing vocals"], kind reverb. Asks for a yes first.

        Args:
            sources: Track names or group words that feed the bus.
            kind: reverb, delay or parallel_comp.
            name: Name of the bus track. Leave empty for a default.
            pre_fader: True = send before the fader.
            send_db: Send level in dB. Leave empty for the default of the kind.
            plugin: Effect to use. Leave empty for the default.
        """
        st = self._state()
        if b := self._recording_block("make_fx_bus", st):
            return b
        ts, err = self._targets(sources, st)
        if err:
            return err
        feeders = [t for t in ts if not BUS_NAME.search(t["name"])]
        if not feeders:
            return self._fail("Those are already effect busses. Which tracks should feed the new one?", needs="retry")
        src_word = sources if isinstance(sources, str) else (sources[0] if len(sources) == 1 else feeders[0]["name"])
        bus_name = " ".join((name or f"{src_word.strip().title()} {BUS_SUFFIX[kind]}").split())[:100]
        existing = next((t for t in st["tracks"] if t["name"].lower() == bus_name.lower()), None)
        if existing and existing["guid"] in {t["guid"] for t in feeders}:
            feeders = [t for t in feeders if t["guid"] != existing["guid"]]
            if not feeders:
                return self._fail("A bus cannot feed itself.")
        level = max(self.cfg.volume_min_db, min(self.cfg.volume_max_db, float(BUS_DEFAULT_DB[kind] if send_db is None else send_db)))
        entry, note = None, ""
        if not existing:
            cat = self._fx_list()
            res = resolve_fx_entry(plugin or BUS_QUERY[kind], cat, bus_name, None, self.cfg.fx_default_style)
            if res.candidates:
                return self._fail(f"Which effect: {', '.join(res.candidates)}?", needs="choose", candidates=res.candidates)
            if not res.entry:
                res = resolve_fx_entry(STOCK_BUS[kind], cat, bus_name, None, "stock")
                note = f" I could not find {plugin or kind}, so I used {STOCK_BUS[kind]}." if res.entry else ""
            entry = res.entry
            if not entry:
                return self._fail(f"I could not find an effect for the {kind} bus.", needs="retry")
        last = max(feeders, key=lambda t: t.get("index", 0))
        mode = "pre-fader" if pre_fader else "post-fader"
        what = (f"Reuse bus '{bus_name}'" if existing else
                f"Make bus '{bus_name}' with {entry.name}{' at 100% wet' if kind != 'parallel_comp' else ''}")
        summary = f"{what}. Send {_names(feeders, 4)} at {_db(level)} dB {mode}.{note}"

        def run():
            args = {"sources": [t["guid"] for t in feeders], "name": bus_name, "kind": kind, "send_db": level,
                    "pre_fader": pre_fader, "after": last["guid"],
                    "fx_window": self.cfg.fx_window_batch if len(feeders) > 1 else self.cfg.fx_window_single}
            args.update({"bus": existing["guid"]} if existing else {"plugin": entry.raw})
            r = self._w("make_bus", args, f"Voice: make FX bus {bus_name}")
            if not r["ok"]:
                return self._err(r)
            d = r["result"]
            made = [s["track"] for s in d["sends"] if s["created"]]
            txt = (f"{'Made' if d['created'] else 'Reused'} bus {d['name']}"
                   + (f" with {entry.name}" if d["created"] and entry else "")
                   + f". Sends from {', '.join(s['track'] for s in d['sends'][:4])} at {_db(level)} dB.")
            if d["created"] is False and not made:
                txt = f"Bus {d['name']} already had those sends. Levels set to {_db(level)} dB."
            if d.get("notes"):
                txt += " Note: " + ", ".join(d["notes"]) + "."
            return self._done(txt + note, **d)
        return self._c2(summary, run)

    # ===================================================================================================
    # chore 7: make mono
    # ===================================================================================================
    def make_mono(self, tracks: list[str] | str, pan: float | None = None, compensate: bool = True,
                  method: Literal["auto", "items", "width"] = "auto", rename: str | None = None) -> dict:
        """Make stereo tracks mono and keep the level the same. Optionally pan them. "Make the guitar room mono" = tracks "guitar room". "Set all widths to zero and pan with level compensation" = tracks "all", pan the value. Asks for a yes first.

        Args:
            tracks: Track names or group words.
            pan: -1 (left) to 1 (right). Leave empty to leave the pan alone.
            compensate: Add the gain that keeps the level the same.
            method: auto, items (mono the audio itself) or width (stereo width to zero).
            rename: New name, only when asked and for one track.
        """
        st = self._state()
        if b := self._recording_block("make_mono", st):
            return b
        ts, err = self._targets(tracks, st)
        if err:
            return err
        if rename and len(ts) != 1:
            return self._fail("I can only rename one track at a time.", needs="retry")
        if pan is not None:
            pan = max(-1.0, min(1.0, pan / 100 if abs(pan) > 1 else pan))
        r = self._w("track_volume_mode", {"guids": [t["guid"] for t in ts]})
        if not r["ok"]:
            return self._err(r)
        info, proj_law = r["result"]["tracks"], r["result"].get("project_panlaw")
        fm = list(self.cfg.automation_fader_modes)
        edits, done, skipped, notes = [], [], [], []
        for t, i in zip(ts, info):
            meas = self._stereo_measure(t) if method in ("auto", "items") or compensate else None
            how, chanmode = method, 2
            if method == "auto":
                kinds = meas["kinds"] if meas else []
                if meas and kinds and all(k in ("dual_mono", "near_mono") for k in kinds):
                    how = "items"
                elif meas and kinds and all(k == "one_sided" for k in kinds) and len(set(meas["live"])) == 1:
                    how, chanmode = "items", 3 if meas["live"][0] == "left" else 4
                elif meas and meas["mono_sources"] and not kinds and pan is None and not rename:
                    skipped.append(f"{t['name']} already plays mono clips")
                    continue
                else:
                    how = "width"
            if meas and meas["kinds"]:
                k = ", ".join(sorted(set(meas["kinds"])))
                notes.append(f"{t['name']} measured {k.replace('_', ' ')}")
            if how == "items" and i["items"] == 0:
                skipped.append(f"{t['name']} has no clips")
                continue
            if how == "width" and i["width"] == 0 and (pan is None or abs(i["pan"] - pan) < 1e-3) and not rename:
                skipped.append(f"{t['name']} is already mono")
                continue
            e: dict = {"guid": t["guid"]}
            if how == "items":
                e["chanmode"] = chanmode
            else:
                e["width"] = 0.0
                if i["panmode"] in (0, 3):
                    e["panmode"] = 5
                    notes.append(f"switching {t['name']} to stereo pan")
            if pan is not None:
                e["pan"] = pan
            law = i["panlaw"]
            if law < 0:
                law = proj_law if proj_law else 0.707
                e["panlaw"] = law
                if not proj_law:
                    notes.append("I could not read the project pan law, so I set -3 dB")
            if compensate:
                p0 = pan if pan is not None else 0.0
                if meas and meas["audio"] is not None:                 # measured: the clips' own energy before and after
                    from ..analysis.stereo import match_gain_db
                    mode = {3: "left", 4: "right"}.get(e.get("chanmode"), "sum")
                    comp = round(match_gain_db(meas["audio"], mode, p0, law), 1)
                else:
                    comp = round(mono_comp_db(p0, law), 1)
                if abs(comp) >= 0.1:
                    if i["env_active"] and i["automode"] >= 2 and i["automode"] not in fm:
                        return self._fail(f"{t['name']} is in write mode. Switch to read first.", needs="stop")
                    e["gain_db"] = comp
            if rename:
                e["name"] = " ".join(rename.split())[:100]
            edits.append(e)
            done.append((t, how, e.get("gain_db")))
        if not edits:
            return self._done("; ".join(skipped).capitalize() + "." if skipped else "Nothing to change.", changed=False)
        bits = []
        for how in ("width", "items"):
            g = [t for t, h, _ in done if h == how]
            if g:
                bits.append(f"{_names(g)} ({'width 0' if how == 'width' else 'mono clips'})")
        gains = [f"{t['name']} {_db(g)} dB" for t, _, g in done if g]
        summary = f"Make {len(done)} track{'s' if len(done) != 1 else ''} mono: " + "; ".join(bits) + "."
        if pan is not None:
            summary += f" Pan {pan:+.2f}."
        if gains:
            summary += " Level fix: " + ", ".join(gains[:4]) + (" and more" if len(gains) > 4 else "") + "."
        if notes:
            note = "; ".join(dict.fromkeys(notes))
            summary += f" {note[0].upper()}{note[1:]}."
        if skipped:
            summary += " Skipping: " + "; ".join(skipped[:3]) + "."

        def run():
            r2 = self._w("stereo_fix", {"tracks": edits, "fader_modes": fm}, f"Voice: make mono {_names([d[0] for d in done])}")
            if not r2["ok"]:
                return self._err(r2)
            return self._done(f"Made {len(done)} track{'s' if len(done) != 1 else ''} mono.", tracks=r2["result"]["tracks"])
        return self._c2(summary, run)

    def _stereo_measure(self, t: dict, max_s: float = 60.0) -> dict | None:
        """Read up to `max_s` of the track's stereo clips. None when nothing can be read (the analytic numbers are used)."""
        import numpy as np
        from ..analysis import audio_io
        from ..analysis.stereo import classify
        r = self._w("list_items", {"guids": [t["guid"]]})
        if not r["ok"]:
            return None
        ok, _ = audio_io.usable(r["result"]["items"])
        kinds, live, parts, mono_src, used = [], [], [], 0, 0.0
        for it in ok:
            if int(it.get("channels") or 0) < 2:
                mono_src += 1
                continue
            if used >= max_s:
                break
            try:
                x, _ = audio_io.Item(it, getattr(self, "_sf_open", None)).read(it["pos"], it["pos"] + min(it["len"], max_s - used), mono=False)
            except (OSError, RuntimeError):
                continue
            if x.ndim != 2 or x.shape[1] < 2:
                continue
            c = classify(x)
            if c["kind"] == "silent":
                continue
            kinds.append(c["kind"])
            live.append(c["live"])
            parts.append(x[:, :2] * audio_io.gain_of(it))
            used += len(x) / float(it.get("samplerate") or 48000)
        if not kinds and not mono_src:
            return None
        return {"kinds": kinds, "live": live, "mono_sources": mono_src, "audio": np.concatenate(parts) if parts else None}

    # ===================================================================================================
    # chore 9: preset browsing
    # ===================================================================================================
    def _preset_target(self, track: str | None, fx: str | None, st: dict):
        if track in (None, "") and fx in (None, ""):
            lt = st.get("last_touched") or {}
            t = next((x for x in st["tracks"] if x["guid"] == lt.get("guid")), None)
            if not t or lt.get("fx_index") is None or lt["fx_index"] >= len(t["fx"]):
                return None, None, self._fail("Which effect? Say the track and the effect, or touch one first.", needs="choose")
            return t, lt["fx_index"], None
        if track in (None, ""):
            lt = st.get("last_touched") or {}
            track = next((x["name"] for x in st["tracks"] if x["guid"] == lt.get("guid")), None)
            if not track:
                return None, None, self._fail("Which track is that effect on?", needs="choose")
        return self._fx_target(track, fx, st)

    def _preset_names(self, t: dict, idx: int, fx_name: str, count: int) -> list[str] | None:
        cache = PresetCache(self._state_dir())
        if names := cache.names(fx_name, count):
            return names
        r = self._w("preset_scan", {"guid": t["guid"], "fx_index": idx})
        if not r["ok"]:
            return None
        cache.store(fx_name, r["result"]["names"])
        return r["result"]["names"]

    def _step(self, t: dict, idx: int, action: str, value=None) -> dict:
        a = {"guid": t["guid"], "fx_index": idx, "action": action}
        if value is not None:
            a["value"] = value
        return self._w("preset_step", a, "Voice: preset")

    def browse_presets(self, track: str | None = None, fx: str | None = None,
                       action: Literal["list", "find", "next", "previous", "set", "favorite", "ab"] = "next",
                       query: str | int | None = None) -> dict:
        """Step through the presets of an effect, search them by words, mark favourites, or flip between two settings (A/B). "Next preset" = action next. "Find a plate preset" = action find, query "plate". Empty track and fx mean the effect touched last.

        Args:
            track: Track name. Leave empty for the last touched effect.
            fx: Effect name. Leave empty when the track has one effect.
            action: list, find, next, previous, set (by number or name in query), favorite, or ab.
            query: Words to search for, or the preset number or name to set. "favorites" with next/previous steps through favourites.
        """
        st = self._state()
        if b := self._recording_block("browse_presets", st):
            return b
        t, idx, err = self._preset_target(track, fx, st)
        if err:
            return err
        query = None if query is None else str(query)       # the 3B model sends 3 as a number
        fx_name = t["fx"][idx]
        key = (t["guid"], idx)
        if action == "ab":
            return self._preset_ab(t, idx, fx_name, key)
        info = self._w("preset_info", {"guid": t["guid"], "fx_index": idx})
        if not info["ok"]:
            return self._err(info)
        n, cur = info["result"]["count"], info["result"]["index"]
        if n == 0:
            return self._fail(f"{fx_name} has no presets.")
        if action in ("list", "find", "favorite") or (action == "set" and query and not query.strip().isdigit()) or \
                (action in ("next", "previous") and query):
            names = self._preset_names(t, idx, fx_name, n)
            if names is None:
                return self._fail(f"I could not read the presets of {fx_name}.")
        else:
            names = []
        if action == "list":
            first = ", ".join(names[:8])
            return self._done(f"{fx_name} has {n} presets. First: {first}. Say find plus a word to narrow.", names=names)
        if action == "find":
            if not query:
                return self._fail("Find which kind of preset? Say a word, like plate.", needs="retry")
            hits = find_presets(names, query)
            self._last_matches[key] = hits
            if not hits:
                return self._done(f"No preset of {fx_name} matches {query}.", matches=[])
            lst = "; ".join(f"{i + 1} {names[i]}" for i in hits)
            return self._done(f"{len(hits)} match: {lst}. Say next to step through them.", matches=[names[i] for i in hits],
                              indexes=hits)
        if action == "favorite":
            nm = info["result"]["name"]
            if not nm:
                return self._fail("There is no current preset to mark. Pick one first.")
            new = PresetCache(self._state_dir()).add_favorite(fx_name, nm)
            return self._done(f"{'Marked' if new else 'Already marked'} {nm} as a favorite.", favorite=nm)
        if action == "set":
            return self._preset_set(t, idx, fx_name, n, query, names)
        # next / previous
        sign = 1 if action == "next" else -1
        pool = None
        if query and query.lower().startswith("fav"):
            favs = PresetCache(self._state_dir()).favorites(fx_name)
            pool = [i for i, nm in enumerate(names) if nm in favs]
            if not pool:
                return self._fail(f"No favorites marked for {fx_name} yet.")
        elif self._last_matches.get(key):
            pool = sorted(self._last_matches[key])
        if pool:
            after = [i for i in pool if i > cur] if sign > 0 else [i for i in pool if i < cur]
            target = (after[0] if sign > 0 else after[-1]) if after else (pool[0] if sign > 0 else pool[-1])
            r = self._step(t, idx, "index", target)
        else:
            r = self._step(t, idx, action)
        return self._preset_reply(r, fx_name)

    def _preset_reply(self, r: dict, fx_name: str) -> dict:
        if not r["ok"]:
            return self._err(r)
        d = r["result"]
        return self._done(f"Preset {d['index'] + 1} of {d['count']}: {d['name'] or 'unnamed'}. {PRESET_LIMIT}", **d)

    def _preset_set(self, t, idx, fx_name, n, query, names) -> dict:
        if not query:
            return self._fail("Which preset? Say a number or a name.", needs="retry")
        q = query.strip()
        if q.isdigit():
            num = int(q)
            if not 1 <= num <= n:
                return self._fail(f"{fx_name} has presets 1 to {n}.", needs="retry")
            return self._preset_reply(self._step(t, idx, "index", num - 1), fx_name)
        hits = find_presets(names, q, limit=3)
        exact = [i for i in hits if names[i].lower() == q.lower()]
        if exact:
            hits = exact
        if not hits:
            return self._fail(f"No preset of {fx_name} matches {q}.", needs="retry")
        if len(hits) > 1 and not exact:
            c = [names[i] for i in hits]
            return self._fail(f"Which one: {', '.join(c)}?", needs="choose", candidates=c)
        return self._preset_reply(self._step(t, idx, "index", hits[0]), fx_name)

    def _preset_ab(self, t, idx, fx_name, key) -> dict:
        def snap():
            r = self._w("fx_snapshot", {"guid": t["guid"], "fx_index": idx})
            return r["result"] if r["ok"] else None

        def put(s):
            return self._w("fx_restore", {"guid": t["guid"], "fx_index": idx, "params": s["params"], "preset_index": s["index"]},
                           f"Voice: A/B {fx_name}")
        ab = self._ab.get(key)
        s = snap()
        if s is None:
            return self._fail(f"I could not read {fx_name}.")
        if ab is None:
            self._ab[key] = {"A": s, "B": None, "cur": "A"}
            return self._done("Saved A. Change something, then say A B again.", slot="A")
        if ab["B"] is None:
            ab["B"], ab["cur"] = s, "B"
            r = put(ab["A"])
            ab["cur"] = "A"
            return self._done("Saved B. Playing A. Say A B to flip.", slot="A") if r["ok"] else self._err(r)
        ab[ab["cur"]] = s                                  # keep tweaks made since the last flip
        other = "B" if ab["cur"] == "A" else "A"
        r = put(ab[other])
        if not r["ok"]:
            return self._err(r)
        ab["cur"] = other
        return self._done(f"{other}.", slot=other)

    # ===================================================================================================
    # chore 12: render
    # ===================================================================================================
    def render_setup(self, action: Literal["save", "list", "show", "delete"], name: str | None = None) -> dict:
        """Only for the RENDER window settings (format, loudness, folder). Save the current render settings under a name, list them, show one or delete one. "Save this render setup as streaming master" = action save, name "streaming master". Never for effect presets."""
        store = RenderPresets(self._state_dir() / "render_presets.json")
        if action == "list":
            names = store.names()
            return self._done(f"{len(names)} render presets: {', '.join(names)}." if names else "No render presets yet.", names=names)
        if not name:
            return self._fail("Which preset name?", needs="retry")
        if action == "save":
            r = self._w("render_get", {})
            if not r["ok"]:
                return self._err(r)
            store.save(name.strip(), r["result"]["settings"], r["result"]["strings"])
            return self._done(f"Saved the render setup as {name.strip()}.", name=name.strip())
        hit = store.find(name)
        if not hit:
            return self._fail(f"I have no render preset called {name}. I have: {', '.join(store.names()) or 'none'}.", needs="retry")
        if action == "delete":
            if hit[0].lower() in {k.lower() for k in store._load()}:
                store.delete(hit[0])
                return self._done(f"Deleted render preset {hit[0]}.")
            return self._fail(f"{hit[0]} is built in and cannot be deleted.")
        s = hit[1]["settings"]
        fmt = hit[1]["strings"].get("RENDER_FORMAT")
        bits = [describe_normalize(s)]
        if s.get("RENDER_SRATE"):
            bits.append(f"{int(s['RENDER_SRATE'])} Hz")
        if fmt:
            bits.append(f"format code {fmt}")
        return self._done(f"{hit[0]}: " + ", ".join(bits) + ".", preset=hit[1], name=hit[0])

    def render_audio(self, preset: str | None = None,
                     what: Literal["mix", "stems", "selected_tracks", "regions", "selection"] | None = None,
                     name: str | None = None, overwrite: bool = False) -> dict:
        """Render the project to audio. Shows the file names first and asks for a yes. "Render the mix" = what mix. "Render stems" = what stems. "Render with my streaming preset" = preset "streaming".

        Args:
            preset: Name of a saved render setup, or a built-in one (loudness -14 LUFS-I, loudness -16 LUFS-I, peak -1 dBTP).
            what: mix, stems, selected_tracks, regions, or selection (the time selection). Empty keeps the project's setting.
            name: File name to use. Leave empty for the project's own pattern.
            overwrite: True moves an existing file aside and writes over its name.
        """
        st = self._state()
        if b := self._recording_block("render_audio", st):
            return b
        cur = self._w("render_get", {})
        if not cur["ok"]:
            return self._err(cur)
        c = cur["result"]
        if what == "selection" and not c.get("time_selection"):
            return self._fail("There is no time selection. Select a range first.", needs="retry")
        if what == "regions" and not c.get("regions"):
            return self._fail("The project has no regions.", needs="retry")
        store = RenderPresets(self._state_dir() / "render_presets.json")
        settings, strings = dict(c["settings"]), dict(c["strings"])
        if preset:
            hit = store.find(preset)
            if not hit:
                return self._fail(f"I have no render preset called {preset}. I have: {', '.join(store.names())}.", needs="choose",
                                  candidates=store.names())
            settings.update(hit[1]["settings"])
            strings.update(hit[1]["strings"])
            if "RENDER_FILE" not in hit[1]["strings"]:
                strings["RENDER_FILE"] = c["strings"]["RENDER_FILE"]
        if what:
            settings.update(what_overlay(what))
            if what in ("stems", "selected_tracks") and "$track" not in strings.get("RENDER_PATTERN", ""):
                strings["RENDER_PATTERN"] = "$project - $track"
        if name:
            strings["RENDER_PATTERN"] = self._render_name(name, strings.get("RENDER_PATTERN", ""))
        if not strings.get("RENDER_FILE"):
            strings["RENDER_FILE"] = "Renders"
        before = {"settings": c["settings"], "strings": {k: v for k, v in c["strings"].items()}}

        def apply(s, t):
            return self._w("render_set", {"settings": s, "strings": t})

        def restore():
            apply(before["settings"], before["strings"])

        apply(settings, strings)
        targets = self._render_targets_now()
        if targets is None:
            restore()
            return self._fail("REAPER did not tell me which files it would write. Run smoke step 43 to check.", error="unsupported")
        base_pat, moved = strings["RENDER_PATTERN"], []
        if any(self._exists(p) for p in targets):
            if overwrite:
                moved = [p for p in targets if self._exists(p)]
            else:
                for n in range(2, MAX_RENDER_RENAMES + 1):
                    strings["RENDER_PATTERN"] = with_pattern_suffix(base_pat, n)
                    apply({}, {"RENDER_PATTERN": strings["RENDER_PATTERN"]})
                    targets = self._render_targets_now() or []
                    if targets and not any(self._exists(p) for p in targets):
                        break
                else:
                    restore()
                    return self._fail("Too many files with that name already. Say a new name.", needs="retry")
        restore()                                              # the preview must leave the project settings as they were
        if not targets:
            return self._fail("There is nothing to render with these settings.")
        fmt = strings.get("RENDER_FORMAT", "")
        shown = ", ".join(targets[:2]) + (f" and {len(targets) - 2} more" if len(targets) > 2 else "")
        summary = (f"Render to {shown}. {len(targets)} file{'s' if len(targets) != 1 else ''}"
                   f"{f', format code {fmt}' if fmt else ''}, {describe_normalize(settings)}.")
        if moved:
            summary += f" {len(moved)} existing file{'s' if len(moved) != 1 else ''} will be moved aside first, not deleted."
        elif base_pat != strings["RENDER_PATTERN"]:
            summary += " The name was taken, so I added a number."
        summary += " This can take a while."

        def run():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            for p in moved:
                self._move_file(p, old_name(p, stamp))
            apply(settings, strings)
            try:
                r = self._w("render_run", {})
            finally:
                restore()
            if not r["ok"]:
                return self._err(r)
            bad = [p for p in targets if self._file_size(p) <= 0]
            stats = (r["result"].get("summary") or "").strip()
            if bad:
                return self._fail(f"REAPER finished, but {len(bad)} file{'s are' if len(bad) != 1 else ' is'} missing or empty: "
                                  f"{bad[0]}.", error="refused", targets=targets)
            return self._done(f"Rendered {len(targets)} file{'s' if len(targets) != 1 else ''}." + (f" {stats}" if stats else ""),
                              targets=targets, stats=stats)
        return self._c2(summary, run)

    def _render_targets_now(self) -> list[str] | None:
        r = self._w("render_get", {})
        return r["result"]["targets"] if r["ok"] else None

    @staticmethod
    def _render_name(name: str, current: str) -> str:
        from .tools import safe_name
        base = safe_name(name)
        return f"{base} - $track" if "$track" in current else base

    # ===================================================================================================
    # probes (design section 14): smoke steps 41 to 44. Not visible to the LLM.
    # ===================================================================================================
    def probe_fader(self) -> dict:
        """P1/P2: what D_VOL does under an active volume envelope in trim/off (0) and read (1) mode. Uses a scratch track."""
        r = self._w("probe_fader", {}, "Voice: probe fader")
        if not r["ok"]:
            return self._err(r)
        d = r["result"]
        if not d.get("modes"):
            return self._fail("The probe could not run: " + "; ".join(d.get("notes") or ["no reason given"]), **d)
        offset = [m["automode"] for m in d["modes"] if m.get("fader_is_offset")]
        lines = [f"mode {m['automode']} ({'trim/off' if m['automode'] == 0 else 'read'}): fader "
                 f"{'acts as a trim over the envelope' if m.get('fader_is_offset') else 'does NOT change the sound (envelope wins)'}"
                 for m in d["modes"]]
        cfg = f"automation_fader_modes = {offset}" if offset else "automation_fader_modes = []   (the default: move envelope points)"
        txt = (f"Envelope scaling mode {d.get('scaling_mode')}, round trip 0.5 -> {d.get('scaling_roundtrip')}. " + "; ".join(lines) +
               f". Put this in config.toml: {cfg}")
        return self._done(txt, **d)

    def probe_trim(self, modes: list | None = None, play_s: float = 0.6, sleep=None) -> dict:
        """P8: which way of adding gain really works in every automation mode. Makes a silent scratch track with a tone
        and a Volume envelope at -6 dB, then for each automation mode and each method (trim envelope, fader)
        plays it, adds -6 dB, plays again and compares the peak. Everything is undone at the end."""
        import time as _t
        sleep = sleep or _t.sleep
        modes = list(range(5)) if modes is None else modes
        top0 = (self._w("undo_info", {}).get("result") or {}).get("top")
        table, notes = {}, []

        def once(g):
            self._w("transport", {"action": "goto_start"}, "Voice: probe trim")
            self._w("transport", {"action": "play"}, "Voice: probe trim")
            sleep(0.25)
            self._w("track_peak", {"guid": g, "clear": True})
            sleep(play_s)
            pk = self._w("track_peak", {"guid": g}).get("result", {}).get("peak_db")
            self._w("transport", {"action": "stop"}, "Voice: probe trim")
            return pk

        def measure(g):
            """Two readings in a row that agree to 0.3 dB (a play that started late reads low). Up to 4 tries."""
            last = None
            for _ in range(4):
                pk = once(g)
                if pk is not None and last is not None and abs(pk - last) <= 0.3:
                    return pk
                last = pk
            notes.append("unstable peak reading")
            return last
        try:
            # One fresh track per method and mode: a write-mode play rewrites the Volume envelope, which would spoil the next reading.
            for method in ("trim_env", "fader"):
                table[method] = {}
                for mode in modes:
                    r = self._w("create_track", {"name": f"Trim Probe {method} {mode}"}, "Voice: probe trim")
                    if not r["ok"]:
                        return self._err(r)
                    g = r["result"]["tracks"][0]["guid"]
                    prep = self._w("probe_prepare", {"guid": g, "vol_env": True}, "Voice: probe trim")
                    if not prep["ok"]:
                        return self._err(prep)
                    self._w("track_prop", {"guid": g, "props": {"I_AUTOMODE": mode, "D_VOL": 1.0}}, "Voice: probe trim")
                    measure(g)                                   # warm up: the first play settles the plugin and any envelope rewrite
                    base = measure(g)
                    a = self._w("trim_tracks", {"tracks": [{"guid": g, "db": -6.0}], "method": method}, "Voice: probe trim")
                    if not a["ok"]:
                        table[method][mode] = {"error": a["error"]["message"]}
                        continue
                    cand = measure(g)
                    delta = None if base is None or cand is None else round(cand - base, 2)
                    table[method][mode] = {"base_db": base, "after_db": cand, "delta_db": delta, "works": delta is not None and abs(delta + 6.0) <= 0.7}
        finally:
            for _ in range(400):                                 # undo everything this probe did, to the label it started at
                top = (self._w("undo_info", {}).get("result") or {}).get("top")
                if top == top0 or not str(top).startswith("Voice:"):
                    break
                if not self._w("edit_action", {"action": "undo"})["ok"]:
                    break
        good = [m for m, row in table.items() if row and all(v.get("works") for v in row.values()) and len(row) == len(modes)]
        lines = [f"{m}: " + ", ".join(f"mode {k} {v.get('delta_db') if 'delta_db' in v else v.get('error')}" for k, v in row.items()) for m, row in table.items()]
        txt = "; ".join(lines) + (f". Works in every mode: {', '.join(good)}." if good else ". No method worked in every mode.")
        return self._done(txt, table=table, works_in_all=good, notes=notes) if good else self._fail(txt, table=table, works_in_all=good)

    def probe_panlaw(self, track: str) -> dict:
        """P5: the pan law REAPER reports for a track and for the project."""
        t, err = self._one(track, self._state())
        if err:
            return err
        r = self._w("track_volume_mode", {"guids": [t["guid"]]})
        if not r["ok"]:
            return self._err(r)
        i, proj = r["result"]["tracks"][0], r["result"].get("project_panlaw")
        law = "the project default" if i["panlaw"] < 0 else f"{i['panlaw']:g}"
        return self._done(f"{t['name']}: pan law {law}, pan mode {i['panmode']}, width {i['width']:g}. "
                          f"Project pan law read as {proj if proj is not None else 'NOT READABLE (the tool will assume 0.707)'}. "
                          "Compare with Project settings > Advanced > pan law.", **i, project_panlaw=proj)

    def probe_actions(self, query: str = "render") -> dict:
        """P3: names and ids of main-section actions that contain a word."""
        r = self._w("list_actions", {"query": query, "limit": 40})
        if not r["ok"]:
            return self._err(r)
        acts = r["result"]["actions"]
        auto = [a for a in acts if "auto-close" in a["name"]]
        return self._done(f"{len(acts)} actions with '{query}'. Auto-close render action: "
                          f"{auto[0]['id'] if auto else 'NOT FOUND (render_audio will refuse)'}. " +
                          " | ".join(f"{a['id']} {a['name']}" for a in acts[:12]), actions=acts)

    def probe_presets(self, track: str, fx: str | None = None) -> dict:
        """P4: preset count and names of one effect, and whether stepping makes an undo point (check with u in the smoke script)."""
        t, idx, err = self._fx_target(track, fx, self._state())
        if err:
            return err
        info = self._w("preset_info", {"guid": t["guid"], "fx_index": idx})
        if not info["ok"]:
            return self._err(info)
        d = info["result"]
        names = self._preset_names(t, idx, t["fx"][idx], d["count"]) if d["count"] else []
        step = self._step(t, idx, "next")["result"]["name"] if d["count"] else ""
        return self._done(f"{t['fx'][idx]}: {d['count']} presets, current {d['name'] or 'none'}. First: {', '.join((names or [])[:5])}. "
                          f"Stepped to: {step or 'n/a'}. Now press u: if the preset goes back, stepping makes an undo point.", **d)
