"""Batch 3 part A: one verb set for every plugin setting (plugin_setting) and the views (show_view).

plugin_setting plans first (reads only: the plugin's own parameter names, then the one parameter it needs), then applies. The
plan is where "which effect?", "no such setting" and the confirm for a big gain change are decided. The reply is built from
what the plugin shows after the change, so it tells the truth when the plugin clamps a value."""
from __future__ import annotations

from typing import Literal

from ..focus import PRONOUNS
from ..matching import filters
from ..matching import params as P
from ..matching.tracks import resolve, spoken_names

VERBS = ("on", "off", "up", "down", "set", "reset", "compare", "show", "hide")
BIG_DB = 6.0                                    # a gain-like move above this asks one yes
GAIN_WORDS = ("output", "input", "gain", "makeup", "ceiling")


class Batch3A:
    def _sp(self, t: dict) -> str:
        """How a track is spoken: "kick in", not "Song1 20 kick in"."""
        return self._spk.get(t["guid"], t["name"])

    def _init_batch3a(self) -> None:
        self._spk: dict[str, str] = {}          # guid -> spoken name, refreshed at the start of every plugin_setting / show_view
        self._first: dict[tuple, float] = {}    # (track guid, fx index, param) -> value before the first change: "reset" goes back to it
        self._snap: dict[tuple, list] = {}      # (track guid, fx index) -> all params before the first change: "reset the compressor"

    def _speak_names(self, st: dict) -> None:
        self._spk = {t["guid"]: n for t, n in zip(st["tracks"], spoken_names(st["tracks"], st["tracks"]))}

    # ---------- which tracks, which plugin ----------
    def _ps_tracks(self, track, fx, st: dict):
        """(tracks, fx words, error). No track words = what was touched last; a plugin word instead of a track = every track with it."""
        if track in (None, "", "last_touched") or (isinstance(track, str) and track.strip().lower() in PRONOUNS):
            lt = st.get("last_touched") or self.focus.last_touched()
            fol = [t for t in st["tracks"] if t["guid"] in self.focus.guids()]
            if not fol and lt.get("guid"):
                fol = [t for t in st["tracks"] if t["guid"] == lt["guid"]]
            if fol:
                self._touched = fol
                return fol, fx, None
            if fx:
                have = [t for t in st["tracks"] if self._fx_index(t, fx) is not None]
                if have:
                    return have, fx, None
                return None, fx, self._fail(f"No track has {fx}.", needs="retry")
            return None, fx, self._fail("Nothing was touched yet. Which track?", needs="choose")
        track, fx = self._split_target(track, fx, st)
        if isinstance(track, str) and resolve(track, st["tracks"], self.focus.guids()).status == "none" and self._is_fx(track):
            return self._ps_tracks(None, fx or track, st)          # "on the compressor": the words are a plugin
        if isinstance(track, str) and resolve(track, st["tracks"], self.focus.guids()).status == "none":
            ws = track.split()                                  # "the keys compressor": track words, then a plugin word
            for k in (1, 2, 3):
                head, tail = " ".join(ws[:-k]), " ".join(ws[-k:])
                if head and self._is_fx(tail) and resolve(head, st["tracks"], self.focus.guids()).status != "none":
                    self.trace.append({"split": track, "tracks": head, "fx": tail})
                    track, fx = head, fx or tail
                    break
        ts, err = self._targets(track, st)
        return ts, fx, err

    def _ps_names(self, t: dict, i: int) -> tuple[list[str] | None, str, dict | None]:
        pr = self._w("get_fx_params", {"guid": t["guid"], "fx_index": i, "names_only": True})      # names only: no writes
        if not pr["ok"]:
            return None, "", self._err(pr)
        return [p["name"] for p in pr["result"]["params"]], pr["result"]["name"], None

    def _ps_fx(self, t: dict, fx: str | None, param: str | None):
        """(fx index, None) or (None, why). why = {"skip": text} or a failure to return."""
        if not t["fx"]:
            return None, {"skip": f"{self._sp(t)} has no {self._fx_label(fx) if fx else 'effects'}."}
        if fx:
            i = self._fx_index(t, fx)
            if i is None and fx.strip().lower() in ("eq", "equalizer", "equaliser", "the eq"):      # "the eq" = whatever EQ is on the track
                i = next((k for k, n in enumerate(t["fx"]) if self._is_eq(n)), None)
            return (i, None) if i is not None else (None, {"skip": f"{self._sp(t)} has no {self._fx_label(fx)}."})
        f = self.focus.fx
        if f and f["guid"] == t["guid"] and self.focus.active and f["fx_index"] < len(t["fx"]):
            if not param or self._ps_has(t, f["fx_index"], param):
                return f["fx_index"], None
        if len(t["fx"]) == 1:
            return 0, None
        if param:
            have = [i for i in range(len(t["fx"])) if self._ps_has(t, i, param)]
            if len(have) == 1:
                return have[0], None
            if not have:
                return None, {"skip": f"{self._sp(t)} has no {param} setting I can use."}
            cand = [t["fx"][i] for i in have]
        else:
            cand = t["fx"]
        return None, {"fail": self._fail(f"Which effect on {self._sp(t)}: {', '.join(cand)}?", needs="choose", candidates=cand)}

    def _ps_has(self, t: dict, i: int, param: str) -> bool:
        names, name, _ = self._ps_names(t, i)
        return bool(names) and bool((h := P.resolve(name, param, names)) and h.names)

    # ---------- the value ----------
    def _ps_new(self, p: dict, hit: P.Hit, verb: str, amount, unit, size, key: tuple):
        """(new value, None) or (None, why). p = the parameter as described by the bridge, in the plugin's own display units."""
        cur, lo, hi, disp = p["value"], p.get("min", 0.0), p.get("max", 1.0), p.get("display", "")
        numeric = p.get("numeric", True) and isinstance(cur, (int, float))
        if not numeric:
            cur = p.get("norm", cur) if isinstance(p.get("norm", cur), (int, float)) else 0.0
            lo, hi = 0.0, 1.0
        shown = P.display_unit(disp)
        kind = hit.kind or (shown if shown in ("db", "hz", "ms", "percent") else None) or P.kind_for(p.get("name", "")) or "norm"
        if kind == "s":
            kind = "time_s"
        scale = 0.01 if kind == "percent" and hi <= 1.0 else 1.0            # a percent knob that runs 0..1
        sign = 1 if verb == "up" else -1
        if hit.extra.get("invert") and verb in ("up", "down"):
            sign = -sign
        if verb in ("on", "off"):
            return (hi if verb == "on" else lo), None
        if verb == "reset":
            d = hit.default if hit.default is not None else self._first.get(key)
            if d is None:
                return None, f"I do not know the default for {hit.label}. Say a number."
            return d, None
        if verb == "set":
            if amount is None:
                return None, f"Say a number for the {hit.label}."
            if not numeric:
                if unit in ("percent", None) and kind in ("norm", "percent"):
                    return max(0.0, min(1.0, amount / 100.0)), None
                return None, f"{hit.label} does not show numbers I can set. Try up or down."
            v = P.to_display_unit(amount, unit, "hz" if kind == "hz" else shown)
            return v * scale if unit in ("percent", None) and scale != 1.0 else v, None
        # up / down
        if amount is not None:
            if not numeric and unit not in ("percent", None):
                return None, f"{hit.label} does not show numbers I can step. Say a bit or a lot."
            d = P.to_display_unit(amount, unit, shown) * (scale if unit in ("percent", None) else 1.0)
            if not numeric:
                d = amount / 100.0
            return cur + sign * d, None
        s = P.step(kind, size)
        if kind in P.MULTIPLY and numeric and cur > 0:
            return (cur * s if sign > 0 else cur / s), None
        return cur + sign * s * scale, None

    # ---------- high pass / low pass: the filter code that already knows ReaEQ bands and every EQ's own filter ----------
    def _ps_filter(self, track, fx, param, verb, amount, unit, size) -> dict:
        if verb in ("on", "off"):
            return self.set_fx_param(track, fx, f"{param} on", 1 if verb == "on" else 0)
        if verb == "set":
            if amount is None:
                return self._fail(f"Say a frequency for the {param}.", needs="retry")
            return self.set_fx_param(track, fx, param, amount * (1000 if unit == "khz" else 1), unit="hz")
        step = 0.3 if size == "lot" else 0.1
        if amount is not None:
            return self._fail(f"Say a bit or a lot for the {param}, or set it to a frequency.", needs="retry")
        return self.set_fx_param(track, fx, param, step if verb == "up" else -step, mode="relative", unit="percent")

    # ---------- the tool ----------
    def plugin_setting(self, track: str | None = None, fx: str | None = None, param: str | None = None,
                       verb: Literal["on", "off", "up", "down", "set", "reset", "compare", "show", "hide"] = "set",
                       amount: float | None = None,
                       unit: Literal["db", "hz", "khz", "ms", "s", "percent", "ratio", "x"] | None = None,
                       size: Literal["bit", "normal", "lot"] | None = None,
                       display: str | None = None) -> dict:
        """Change any plugin setting. One verb per call. Track and fx are the words said ("the snare", "the compressor"); empty = what was touched last.

        Args:
            track: Track words as said, e.g. "the snare", "the kick tracks". Empty = the last touched track.
            fx: Plugin words as said, e.g. "compressor", "h eq", "1176". Empty = the plugin that has the setting.
            param: The setting in the user's words: "threshold", "ratio", "attack", "wet", "low mid gain", "output". Empty for a whole plugin (on, off, reset, show, hide, compare).
            verb: up or down (more or less, raise or lower), set (to a number or a shown word), on or off (a switch, or the whole plugin: bypass), reset (back to default), show or hide (the plugin window), compare (A/B the plugin).
            amount: The number the user said, if any. "down 3 dB" = verb down, amount 3, unit db. "set to minus 18" = verb set, amount -18. Leave empty for "a bit".
            unit: db, hz, khz, ms, s, percent, ratio or x, as said.
            size: a bit = bit, a lot = lot, otherwise leave empty. Only when no amount is given.
            display: The shown word for a list setting: "set the shape to bell" = verb set, display "bell".
        """
        if verb not in VERBS:
            return self._fail(f"I do not know the action {verb}.")
        if param and (wk := filters.words_kind(param)) and wk[1] == "freq" and verb in ("up", "down", "set", "on", "off"):
            return self._ps_filter(track, fx, param, verb, amount, unit, size)
        st = self._state()
        self._speak_names(st)
        if verb not in ("show", "hide"):
            if b := self._recording_block("plugin_setting", st):
                return b
        ts, fx, err = self._ps_tracks(track, fx, st)
        if err:
            return err
        if verb == "compare":
            return self._ps_compare(ts, fx)
        if verb in ("show", "hide"):
            return self._ps_show(ts, fx, verb, st)
        if param is None and verb in ("on", "off"):
            return self._ps_bypass(ts, fx, verb == "on", st)
        if param is None and verb == "reset":
            return self._ps_reset_plugin(ts, fx, st)
        if param is None:
            return self._fail("Which setting? Say what to change, for example the threshold.", needs="retry")
        if verb in ("up", "down") and amount is not None and amount < 0:
            verb, amount = ("down" if verb == "up" else "up"), -amount
        plan, skipped, err = [], [], None
        for t in ts:
            i, why = self._ps_fx(t, fx, param)
            if why:
                if "fail" in why:
                    return why["fail"]
                skipped.append(why["skip"])
                continue
            names, fxname, e = self._ps_names(t, i)
            if e:
                return e
            hit = P.resolve(fxname, param, names)
            if hit is None:
                skipped.append(f"{fxname} on {self._sp(t)} has no {param} setting I can use.")
                continue
            if hit.how == "which_band":
                return self._fail(f"Which band of {fxname}: {', '.join(hit.extra['bands'])}?", needs="retry")
            one = self._w("get_fx_params", {"guid": t["guid"], "fx_index": i, "params": hit.names})
            if not one["ok"]:
                return self._err(one)
            have = {p["name"]: p for p in one["result"]["params"]}
            for n in hit.names:
                p = have.get(n)
                if p is None:
                    skipped.append(f"Could not read {n} on {self._sp(t)}.")
                    break
                key = (t["guid"], i, n)
                self._first.setdefault(key, p["value"])
                if (t["guid"], i) not in self._snap:
                    snap = self._w("fx_snapshot", {"guid": t["guid"], "fx_index": i})
                    if snap["ok"]:
                        self._snap[(t["guid"], i)] = snap["result"].get("params", [])
                if display is not None:
                    new = None
                else:
                    new, why2 = self._ps_new(p, hit, verb, amount, unit, size, key)
                    if why2:
                        return self._fail(why2, needs="retry")
                    if p.get("numeric", True) and isinstance(p["value"], (int, float)):
                        new = round(max(p.get("min", 0.0), min(p.get("max", 1.0), new)), 4)
                plan.append({"t": t, "i": i, "fx": fxname, "name": n, "p": p, "new": new, "hit": hit, "label": hit.label})
        if not plan:
            return self._fail(" ".join(skipped) or "Nothing to change.", needs="retry")
        if (verb in ("up", "down", "set") and any(x["hit"].kind == "db" and any(w in x["label"] for w in GAIN_WORDS) and x["new"] is not None
                                                   and abs(x["new"] - x["p"]["value"]) > BIG_DB for x in plan)):
            return self._confirm(f"That moves {plan[0]['label']} by more than {BIG_DB:g} dB on {self._say(list({x['t']['guid']: x['t'] for x in plan}.values()), st)}.",
                                 lambda: self._ps_apply(plan, skipped, verb, amount, unit, size, display, track, fx, param, st))
        return self._bulk([x["t"] for x in plan], st, f"Change {param} on {len(plan)} tracks",
                          lambda: self._ps_apply(plan, skipped, verb, amount, unit, size, display, track, fx, param, st)) \
            if len({x["t"]["guid"] for x in plan}) > 1 else self._ps_apply(plan, skipped, verb, amount, unit, size, display, track, fx, param, st)

    def _ps_apply(self, plan, skipped, verb, amount, unit, size, display, track, fx, param, st) -> dict:
        done: list[dict] = []
        for x in plan:
            t, p = x["t"], x["p"]
            args = {"guid": t["guid"], "fx_index": x["i"], "param": x["name"], "value": 0 if x["new"] is None else x["new"]}
            if display is not None:
                args["display"] = display
            r = self._w("set_fx_param", args, f"Voice: {x['name']} on {self._sp(t)}")
            if not r["ok"]:
                if done:
                    break
                return self._err(r)
            self.focus.touch_fx(t, x["i"], x["fx"], x["name"])
            done.append({**x, "old": p.get("display") or f"{p['value']:g}", "shown": r["result"].get("display", "")})
        if verb in ("up", "down"):
            self.focus.remember_change("plugin_setting", {"track": None, "fx": fx, "param": param, "verb": verb, "amount": amount,
                                                          "unit": unit, "size": size})
        self._touched = [x["t"] for x in done]
        return self._ps_reply(done, skipped, verb)

    def _ps_reply(self, done: list[dict], skipped: list[str], verb: str) -> dict:
        label = done[0]["name"] if len({x["name"] for x in done}) == 1 and len(done) == len({x["t"]["guid"] for x in done}) else done[0]["label"].capitalize()
        by_track: dict[str, dict] = {}
        for x in done:
            by_track.setdefault(self._sp(x["t"]), x)          # a pair like Output Left / Right reads once
        if len(by_track) == 1:
            x = next(iter(by_track.values()))
            text = (f"{label} on {self._sp(x['t'])}: {x['old']} to {x['shown']}." if x["old"] != x["shown"]
                    else f"{label} on {self._sp(x['t'])} stays at {x['shown']}.")
        else:
            shown = {x["shown"] for x in by_track.values()}
            if len(shown) == 1:
                text = f"{label} on {len(by_track)} tracks: {shown.pop()}."
            else:
                items = [f"{n} {x['shown']}" for n, x in list(by_track.items())[:3]]
                text = f"{label} changed on {len(by_track)} tracks, " + ", ".join(items) + ("..." if len(by_track) > 3 else ".")
        if skipped:
            text += " " + " ".join(skipped[:3])
        return {"ok": True, "summary": text, "tracks": [n for n in by_track], "param": done[0]["name"], "new": done[0]["shown"]}

    # ---------- whole-plugin verbs ----------
    def _ps_each(self, ts, fx, st, one):
        """Run `one(track, fx index)` on each track's plugin; tracks without it are named, not failed."""
        ok, skipped = [], []
        for t in ts:
            i, why = self._ps_fx(t, fx, None)
            if why:
                if "fail" in why:
                    return why["fail"], None
                skipped.append(why["skip"])
                continue
            r = one(t, i)
            if not r["ok"]:
                return r, None
            ok.append(r)
        if not ok:
            return self._fail(" ".join(skipped), needs="retry"), None
        return None, (ok, skipped)

    def _ps_bypass(self, ts, fx, on: bool, st) -> dict:
        def one(t, i):
            r = self._w("fx_enable", {"guid": t["guid"], "fx_index": i, "enabled": on}, f"Voice: fx {t['fx'][i]}")
            if not r["ok"]:
                return self._err(r)
            self.focus.touch_fx(t, i, t["fx"][i])
            return {"ok": True, "t": self._sp(t), "fx": t["fx"][i], "on": r["result"]["enabled"]}
        bad, res = self._ps_each(ts, fx, st, one)
        if bad:
            return bad
        ok, skipped = res
        word = lambda x: "on" if x["on"] else "bypassed"          # noqa: E731
        text = (f"{ok[0]['fx']} on {ok[0]['t']} is {word(ok[0])}." if len(ok) == 1
                else f"{ok[0]['fx']} is {word(ok[0])} on {len(ok)} tracks: {', '.join(x['t'] for x in ok[:3])}{'...' if len(ok) > 3 else ''}.")
        return self._done(" ".join([text] + skipped[:3]), tracks=[x["t"] for x in ok])

    def _ps_reset_plugin(self, ts, fx, st) -> dict:
        def one(t, i):
            snap = self._snap.get((t["guid"], i))
            if not snap:
                return self._fail(f"I have no earlier settings for {t['fx'][i]} on {self._sp(t)}. Say which setting to reset.", needs="retry")
            r = self._w("fx_restore", {"guid": t["guid"], "fx_index": i, "params": snap}, f"Voice: reset {t['fx'][i]} on {self._sp(t)}")
            if not r["ok"]:
                return self._err(r)
            self.focus.touch_fx(t, i, t["fx"][i])
            return {"ok": True, "t": self._sp(t), "fx": t["fx"][i]}
        bad, res = self._ps_each(ts, fx, st, one)
        if bad:
            return bad
        ok, skipped = res
        text = f"{ok[0]['fx']} on {ok[0]['t']} is back to how it was." if len(ok) == 1 else f"{ok[0]['fx']} is back to how it was on {len(ok)} tracks."
        return self._done(" ".join([text] + skipped[:3]), tracks=[x["t"] for x in ok])

    def _ps_compare(self, ts, fx) -> dict:
        if len(ts) != 1:
            return self._fail("Say which track to A B.", needs="retry")
        return self.browse_presets(track="guid:" + ts[0]["guid"], fx=fx, action="ab")

    def _ps_show(self, ts, fx, verb: str, st) -> dict:
        def one(t, i):
            r = self._w("fx_show", {"guid": t["guid"], "fx_index": i, "state": verb})
            if not r["ok"]:
                return self._err(r)
            return {"ok": True, "t": self._sp(t), "fx": t["fx"][i], "changed": r["result"].get("changed", True)}
        bad, res = self._ps_each(ts, fx, st, one)
        if bad:
            return bad
        ok, skipped = res
        w = "open" if verb == "show" else "closed"
        if len(ok) == 1:
            x = ok[0]
            text = f"{x['fx']} window on {x['t']} is {w}." if x["changed"] else f"{x['fx']} window on {x['t']} was already {w}."
        else:
            text = f"{ok[0]['fx']} windows {w} on {len(ok)} tracks: {', '.join(x['t'] for x in ok[:3])}{'...' if len(ok) > 3 else ''}."
        return self._done(" ".join([text] + skipped[:3]), tracks=[x["t"] for x in ok])

    # ---------- views (fast path only: the 3B model never sees this tool) ----------
    def show_view(self, what: Literal["mixer", "fx_windows", "fx_chain"], state: Literal["show", "hide", "toggle"] = "toggle",
                  track: str | None = None) -> dict:
        """Show or hide the mixer, close plugin windows (all, or on named tracks), or show the FX chain of a track."""
        st = self._state()
        self._speak_names(st)
        if what == "mixer":
            r = self._w("ui_view", {"what": "mixer", "state": state})
            if not r["ok"]:
                return self._err(r)
            v = r["result"]
            word = "open" if v["visible"] else "closed"
            return self._done(f"The mixer is {word}." if v["changed"] else f"The mixer is already {word}.", visible=v["visible"], changed=v["changed"])
        guids = None
        if track:
            ts, err = self._targets(track, st)
            if err:
                return err
            guids = [t["guid"] for t in ts]
        if what == "fx_windows":
            if state == "show":
                return self._fail("Say which plugin to open, for example: show the eq on the kick.", needs="retry")
            r = self._w("ui_view", {"what": "fx_windows", **({"guids": guids} if guids else {})})
            if not r["ok"]:
                return self._err(r)
            n = r["result"]["closed"]
            where = f" on {self._say(ts, st)}" if guids else ""
            return self._done(f"Closed {n} plugin window{'s' if n != 1 else ''}{where}." if n else f"No plugin windows are open{where}.", closed=n)
        if not guids:
            return self._fail("Which track's FX chain?", needs="choose")
        shown = []
        for t in ts:
            if not t["fx"]:
                continue
            r = self._w("fx_show", {"guid": t["guid"], "fx_index": 0, "chain": True, "state": "hide" if state == "hide" else "show"})
            if not r["ok"]:
                return self._err(r)
            shown.append(self._sp(t))
        if not shown:
            return self._fail(f"{self._say(ts, st)} has no effects.", needs="retry")
        return self._done(f"FX chain {'closed' if state == 'hide' else 'open'} on {', '.join(shown[:4])}.", tracks=shown)
