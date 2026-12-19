"""Replay real spoken commands against the mock built from the real 52-track session. No LLM, no REAPER.

    python -m reaper_voice.replay                      # tests/fixtures/replay.yaml, needs >= 95 % to exit 0
    python -m reaper_voice.replay --file my.yaml --min 0.9 -v
    python -m reaper_voice.replay --from-log           # list what ~/.reaper_voice/logs/utterances.jsonl heard, to write new cases from

A case is what the user said plus what the MODEL did with it (`call`: tool and args, as the log showed or as it should have
been), so a failure here is our code (targets, plans, replies), never the model. Model misses are listed under
`model_misses` in the file and counted, not replayed. Fields per turn:

    agent:   true when the model is asked and calls nothing (status no_tool)
    say:     what was heard (goes through main.handle: fast path, pending "which one", then the scripted model)
    call:    {tool, args}  the call the model makes (leave out for a fast-path command)
    expect:  status ok|asked|failed, tracks [spoken names, as a set], fx_on {track: plugin text}, reply_has, reply_not, fx_not_on [tracks],
             fx_list {track: [exact plugin names]}, params {track: {plugin: {param: value}}}
    model_says: what the model claims in words (the reply must still come from the tool results)
Case-level `setup`: {track: [plugins already on it]}. `mock`: state the mock starts with ({items: [{track, takes?, selected?}], transport, tempo, time_selection...}).
Case-level: id, src (heard | reported), was (ok | code | model | stt: what went wrong when it happened), note, turns or one turn inline.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

import yaml

from . import utterlog
from .agent.tools import Toolbox
from .config import ROOT, Settings, user_dir
from .main import handle
from .matching.tracks import spoken_names
from .reaper_bridge.mock import MockReaperClient, _track

FIXTURES = ROOT / "tests" / "fixtures"


def real_session() -> dict:
    tracks = [_track(n, d) for n, d in json.loads((FIXTURES / "real_session_tracks.json").read_text())]
    return {"project": {"guid": "{P-real}", "path": "/x/demo-session.RPP", "name": "demo-session"}, "tracks": tracks}


class Scripted:
    """Stands in for the model: makes the call the case says the model made."""

    def __init__(self, box: Toolbox):
        self.box, self.call, self.says = box, None, None

    def __call__(self, text: str):
        if not self.call:
            return "(the model made no call)"
        r = self.box.run(self.call["tool"], dict(self.call.get("args", {})))["summary"]
        return self.says or r              # `model_says`: what the model claims in words, whatever the tool did


def _turn_targets(box: Toolbox) -> set[str]:
    st = box.client.get_state()["tracks"]
    names: set[str] = set()
    last = box.run_log[-1] if box.run_log else {}
    for r in last.get("targets", []):
        if "split" not in r:
            names |= set(r["tracks"])
    return names


def check(turn: dict, box: Toolbox, reply: str) -> list[str]:
    exp, bad = turn.get("expect", {}), []
    calls = box.run_log
    got = utterlog.status_of(calls, "agent" if turn.get("call") or turn.get("agent") else "fast")
    if "status" in exp and got != exp["status"]:
        bad.append(f"status {got} != {exp['status']} ({reply})")
    if "tracks" in exp and _turn_targets(box) != set(exp["tracks"]):
        bad.append(f"tracks {sorted(_turn_targets(box))} != {sorted(exp['tracks'])}")
    if "reply_has" in exp and exp["reply_has"].lower() not in reply.lower():
        bad.append(f"reply lacks '{exp['reply_has']}': {reply}")
    if "reply_not" in exp and exp["reply_not"].lower() in reply.lower():
        bad.append(f"reply has '{exp['reply_not']}': {reply}")
    for who, fxs in (exp.get("fx_list") or {}).items():             # exact plugin chain of a track
        st0 = box.client.get_state()["tracks"]
        got = [f for t, n in zip(st0, spoken_names(st0, st0)) if n == who for f in t["fx"]]
        if got != fxs:
            bad.append(f"{who} chain {got} != {fxs}")
    for who, params in (exp.get("params") or {}).items():           # {track: {fx name: {param: value}}}
        for fx, kv in params.items():
            f = next((x for t, n in zip(box.client.s["tracks"], spoken_names(box.client.s["tracks"], box.client.s["tracks"]))
                      if n == who for x in t["fx"] if x["name"] == fx), None)
            for k, v in kv.items():
                if not f or f["params"].get(k, {}).get("value") != v:
                    bad.append(f"{who} {fx} {k} = {f['params'].get(k, {}).get('value') if f else 'no fx'} != {v}")
    st = box.client.get_state()["tracks"]
    spoken = dict(zip(spoken_names(st, st), st))
    for who, fx in (exp.get("fx_on") or {}).items():
        if not any(fx.lower() in f.lower() for f in spoken[who]["fx"]):
            bad.append(f"{who} has no {fx}: {spoken[who]['fx']}")
    for who in exp.get("fx_not_on", []):
        if spoken[who]["fx"]:
            bad.append(f"{who} should have no effect: {spoken[who]['fx']}")
    return bad


def run_case(case: dict) -> tuple[bool, list[str], list[dict]]:
    with tempfile.TemporaryDirectory() as tmp:
        m = MockReaperClient(real_session())
        box = Toolbox(m, Settings(state_dir=tmp, log_dir=tmp, gain_method="fader"), today=lambda: date(2026, 12, 18))
        agent = Scripted(box)
        problems, recs = [], []
        names = dict(zip(spoken_names(m.s["tracks"], m.s["tracks"]), m.s["tracks"]))
        for k, v in (case.get("mock") or {}).items():              # project state the mock starts with: items (track by spoken name), transport, tempo...
            if k == "items":
                for n, i in enumerate(v):
                    spec = dict(i)
                    wav_db = spec.pop("wav_db", None)           # a real WAV whose peak is this many dB (for the level checks)
                    f = ""
                    if wav_db is not None:
                        import numpy as np
                        import soundfile as sf
                        f = str(Path(tmp) / f"item{n}.wav")
                        t = np.arange(96000) / 48000
                        sf.write(f, (10 ** (wav_db / 20) * np.sin(2 * np.pi * 220 * t)).astype("float32"), 48000, subtype="FLOAT")
                    for _ in range(spec.pop("n", 1)):                 # n: that many copies (for the 200-item cap)
                        m.add_item(names[spec["track"]]["name"], f, pos=spec.get("pos", 0.0), length=spec.get("len", 2.0),
                                   **{k: x for k, x in spec.items() if k not in ("track", "pos", "len")})
                continue
            if k == "others":                                     # other open project tabs
                from .reaper_bridge.mock import other_project
                m.others = [other_project(f"Other {j + 1}") for j in range(v)]
                continue
            m.s[k] = v
        for who, fxs in (case.get("setup") or {}).items():          # plugins already on tracks before the first command
            for fx in fxs:
                m.call("add_fx", {"guid": names[who]["guid"], "fx": fx})
        for i, turn in enumerate(case.get("turns") or [case]):
            agent.call, agent.says = turn.get("call"), turn.get("model_says")
            reply, _ = handle(turn["say"], box, agent)
            recs.append(utterlog.record(turn["say"], turn["say"], "-", box.run_log, reply))
            if bad := check(turn, box, reply):
                problems += [f"turn {i + 1} '{turn['say']}': {b}" for b in bad]
        return not problems, problems, recs


def load_cases(path: Path) -> tuple[list[dict], list[dict]]:
    d = yaml.safe_load(path.read_text())
    return d["cases"], d.get("model_misses", [])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m reaper_voice.replay", description=__doc__.split("\n\n")[0])
    ap.add_argument("--file", default=str(FIXTURES / "replay.yaml"))
    ap.add_argument("--min", type=float, default=0.95, help="pass rate needed for exit code 0")
    ap.add_argument("--from-log", action="store_true", help="print the utterances the voice loop logged, then stop")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    if a.from_log:
        p = user_dir() / "logs" / "utterances.jsonl"
        for line in p.read_text().splitlines() if p.is_file() else []:
            r = json.loads(line)
            print(f"{r['status']:8} {r['route']:6} {r['heard']!r} -> {[(c['tool'], c['args']) for c in r['calls']]}")
        return 0
    cases, misses = load_cases(Path(a.file))
    fails, was = [], {}
    for c in cases:
        ok, why, _ = run_case(c)
        was[c.get("was", "ok")] = was.get(c.get("was", "ok"), 0) + 1
        if a.verbose or not ok:
            print(("PASS " if ok else "FAIL ") + f"{c['id']} {c.get('say') or c['turns'][0]['say']!r}")
        for w in why:
            print("   ", w)
        if not ok:
            fails.append(c["id"])
    rate = 1 - len(fails) / len(cases)
    print(f"replay: {len(cases) - len(fails)}/{len(cases)} passed ({rate:.0%}), need {a.min:.0%}. "
          f"How the cases went when they were first heard: {dict(sorted(was.items()))}; model misses not replayed: {len(misses)}")
    return 0 if rate >= a.min else 1


if __name__ == "__main__":
    sys.exit(main())
