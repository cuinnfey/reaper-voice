"""Manual smoke test for the live bridge: 10 tool calls against REAPER, one at a time.

    .venv/bin/python -m reaper_voice.reaper_bridge.smoke
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --only 10 8      # just those steps, in that order
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --batch1         # the batch 1 tools (steps 11 to 36)
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --batch2a        # batch 2 part 1: probes P1-P5, bus, mono, presets, render (41 to 55)
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --batch2b        # batch 2 part 2: levels, breaths, resonances, doubles, mics (61 to 68)
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --batch3         # batch 2 part 3: MIDI, drum quantize, stretch, mono (71 to 78)
    .venv/bin/python -m reaper_voice.reaper_bridge.smoke --auto --batch1  # no prompts: PASS/FAIL from read-back, each step undone

Use a scratch project. It calls the same Toolbox tools the voice agent calls (no LLM needed), prints the reply,
and waits for you to look at REAPER. Type u + Enter to run REAPER's undo, s to skip a step, q to quit.
"""
from __future__ import annotations

import argparse
import sys
import time

from ..agent.tools import Toolbox
from ..config import load_settings
from .client import BridgeOffline, make_client


def steps(kick: str, snare: str, bass: str, keys: str) -> list[tuple[str, str, str, dict, str]]:
    """(title, what to look for, tool, args, after)  after: "" or "confirm" (answer yes), "plan" (a pending question counts as ok) or "stop"."""
    return [
        ("1 play, then stop", "Transport plays for 2 s, then stops.", "transport_control", {"action": "play"}, "stop2"),
        ("2 mute keys", f"{keys} is muted. Undo unmutes it in one step.", "set_track_state", {"track": keys, "state": "mute"}, ""),
        ("3 bass up 1 dB", f"{bass} fader is +1.0 dB higher than before.", "adjust_volume_db", {"targets": bass, "delta_db": 1.0}, ""),
        ("4 marker verse", "A marker named verse sits at the edit cursor.", "manage_marker", {"action": "add", "name": "verse"}, ""),
        ("5 metronome on", "Click is on. Running it twice changes nothing the second time.", "set_metronome", {"state": "on"}, ""),
        ("6 high pass on bass", f"{bass} has ReaEQ with one band set to high pass at 80 Hz. Open it to check.", "add_eq_band",
         {"track": bass, "band_type": "highpass"}, ""),
        ("7 high pass down a bit", "The 80 Hz band moves down about 10 percent.", "set_fx_param",
         {"track": bass, "fx": "ReaEQ", "param": "high pass freq", "value": -0.10, "mode": "relative", "unit": "percent"}, ""),
        ("8 arm, record 5 s", f"{kick} and {snare} are armed, recording runs 5 s, two items appear.", "record_arm",
         {"targets": [kick, snare]}, "record5"),
        ("9 delete last recording", "The two new items are gone. The audio files are still on disk.", "delete_last_recording",
         {"redo": False}, "confirm"),
        ("10 save with today's date", "<name>_<date>.RPP is saved next to the project and is now the open project.", "save_project_as",
         {}, ""),
    ]


def batch1_steps(kick: str, snare: str, bass: str, keys: str, reverb: str) -> list[tuple[str, str, str, dict, str]]:
    """Batch 1 tools, one step each. Needs a scratch project with tracks kick, snare, bass, keys and a reverb bus.
    Steps 11 to 29 so --only can mix them with the first ten."""
    return [
        ("11 add Pro-Q 3 to keys", f"{keys} gets Pro-Q 3 as VST3. Reply names the format. If it says offline, the plugin did not load.",
         "add_fx", {"track": keys, "fx_name": "pro q"}, ""),
        ("12 add H-EQ to snare", f"{snare} gets H-EQ Mono (a mono source). Reply names what was inserted.", "add_fx",
         {"track": snare, "fx_name": "h eq"}, ""),
        ("13 add a compressor to bass", f"{bass} gets the compressor from your fx_defaults.toml (else ReaComp).",
         "add_fx", {"track": bass, "fx_name": "compressor"}, ""),
        ("14 set a param on Pro-Q", "Pro-Q 3 Band 1 gain moves. The plugin must not click or flip bands while it looks up the name.",
         "set_fx_param", {"track": keys, "fx": "pro q", "param": "band 1 gain", "value": 2.0}, ""),
        ("15 tempo", "Reply is the tempo shown in REAPER's transport bar.", "get_tempo", {}, ""),
        ("16 describe keys", f"Reply lists {keys}'s volume, pan, effects and sends.", "describe_track", {"track": keys}, ""),
        ("17 markers", "Reply lists your markers and regions.", "list_markers", {}, ""),
        ("18 which input is the kick on", f"Reply names {kick}'s interface input. Compare with the routing button on the track.",
         "where_is_input", {"track": kick}, ""),
        ("19 inputs of all armed tracks", "Reply lists every armed track's input (arm one first, or it says none).", "where_is_input",
         {"scope": "armed"}, ""),
        ("20 send keys to reverb", f"{keys} has a send to {reverb} at -12 dB. Sending again changes the same send.", "set_send",
         {"source": keys, "dest": reverb, "db": -12}, ""),
        ("21 bypass the keys compressor or EQ", f"The first effect on {keys} turns off. Look for the bypass button.", "fx_enable",
         {"track": keys, "fx": "pro q", "enabled": False}, ""),
        ("22 turn it back on", "Same effect turns on.", "fx_enable", {"track": keys, "fx": "pro q", "enabled": True}, ""),
        ("23 wet 30 percent", f"On {reverb}: needs an effect with a wet slider. Say which in the reply. Skip if none.", "set_fx_mix",
         {"track": reverb, "fx": None, "wet_percent": 30}, ""),
        ("24 loop bars 2 to 3", "The loop range covers bars 2 and 3 (to the start of bar 4) and looping is on. Check the ruler.",
         "set_loop", {"start": "2", "end": "3"}, ""),
        ("25 clear loop", "The loop range is gone and looping is off.", "clear_loop", {}, ""),
        ("26 go to bar 3", "The edit cursor is at the start of bar 3.", "goto", {"position": "3"}, ""),
        ("27 back one bar", "The cursor is at the start of bar 2.", "goto", {"relative_bars": -1}, ""),
        ("28 new track, rename, color", "A track called Smoke Test appears at the end, colored orange.",
         "create_track", {"name": "Smoke Test", "color": "orange"}, ""),
        ("29 rename it", "The new track is now called Smoke Test 2.", "rename_track", {"track": "Smoke Test", "new_name": "Smoke Test 2"}, ""),
        ("30 color it blue", "Smoke Test 2 turns blue.", "color_track", {"targets": "Smoke Test 2", "color": "blue"}, ""),
        ("31 flip phase on snare", f"{snare}'s phase button (the circle with a slash) lights up.", "set_track_phase_width",
         {"track": snare, "invert_phase": True}, ""),
        ("32 un-flip it", "The phase button goes dark.", "set_track_phase_width", {"track": snare, "invert_phase": False}, ""),
        ("33 width 50 percent on keys", f"{keys}'s width shows 50 percent in the mixer.", "set_track_phase_width",
         {"track": keys, "width_percent": 50}, ""),
        ("34 width back to 100", f"{keys}'s width is back to 100 percent.", "set_track_phase_width",
         {"track": keys, "width_percent": 100}, ""),
        ("35 solo bass, then unsolo all", f"{bass} is soloed, then every solo clears.", "set_track_state",
         {"track": bass, "state": "solo"}, "clear_solo"),
        ("36 sidechain kick -> bass", f"One undo step: a send {kick} to {bass} on channels 3/4, {bass} has 4 channels, a ReaComp on {bass} "
         "with Detector input = Auxiliary, threshold/ratio/attack/release set. Press u once to undo all of it.",
         "setup_sidechain", {"trigger": kick, "target": bass}, "confirm"),
        ("37 sidechain with Waves C6", f"One undo step: {bass} gets C6-SideChain, key pins mapped to track channels 3/4, every 'Band n SC' set to External.",
         "setup_sidechain", {"trigger": kick, "target": bass, "comp": "C6"}, "confirm"),
        ("38 sidechain with FabFilter Pro-C 2", f"One undo step: {bass} gets Pro-C 2, pins 3/4 mapped, 'Side Chain Input' = External Input.",
         "setup_sidechain", {"trigger": kick, "target": bass, "comp": "Pro-C 2"}, "confirm"),
        ("39 sidechain with Waves SSLComp", f"One undo step: {bass} gets SSLComp, pins 3/4 mapped. SSLComp exposes no key switch: the reply must say so.",
         "setup_sidechain", {"trigger": kick, "target": bass, "comp": "SSLComp"}, "confirm"),
        ("40 sidechain with a plugin that has no key input", f"Refused with a clear message, no send, no plugin left on {bass} (C1 comp-sc Stereo has 2 in, 2 out).",
         "setup_sidechain", {"trigger": kick, "target": bass, "comp": "C1 comp-sc Stereo"}, "confirm"),
    ]


def batch2a_steps(kick: str, snare: str, bass: str, keys: str, reverb: str) -> list[tuple[str, str, str, dict, str]]:
    """Batch 2 part 1. Steps 41 to 44 are the probes whose answers decide how the tools behave. Run them first.
    Needs the scratch project of the first ten steps. Step 45 needs a Volume envelope on the bass track."""
    return [
        ("41 probe P1/P2: fader under automation", "A scratch track appears and disappears. Reply says, for trim/off and read mode, whether "
         "the fader changes the sound over a volume envelope, and what to put in config.toml (automation_fader_modes).", "probe_fader", {}, ""),
        ("42 probe P5: pan law", f"Reply gives {keys}'s pan law and the project's. Compare with Project settings > Advanced.", "probe_panlaw",
         {"track": keys}, ""),
        ("43 probe P3: render actions", "Reply lists render actions and the id of the auto-close variant. If it says NOT FOUND, render is refused.",
         "probe_actions", {"query": "render"}, ""),
        ("44 probe P4: presets", f"Needs an effect on {reverb}. Reply gives its preset count and steps to the next one. Then press u: did the "
         "preset go back (stepping makes an undo point) or not?", "probe_presets", {"track": reverb}, ""),
        ("45 pull the bass down 1 dB (automation)", f"Put a visible Volume envelope with points on {bass}, mode Read. The envelope points drop "
         "1 dB and the fader stays. Without an envelope the fader moves 1 dB. Either way ONE undo step restores it.", "adjust_volume_db",
         {"targets": bass, "delta_db": -1.0}, ""),
        ("46 make an FX bus", f"A track 'Smoke Verb' appears after {snare} with ReaVerbate (fully wet, dry off) and sends from {keys} and "
         f"{snare} at -12 dB. ONE undo step removes the track and sends.", "make_fx_bus",
         {"sources": [keys, snare], "kind": "reverb", "name": "Smoke Verb"}, "confirm"),
        ("47 make keys mono", f"{keys} width goes to 0 (switches to stereo pan if needed), a level fix of about +3 dB, and its pan law is "
         "written down. Check the width and pan law in the mixer. ONE undo step.", "make_mono", {"tracks": keys}, "confirm"),
        ("48 list presets", "Preset count and the first names of the effect on the bus. The first call can take seconds (scan).", "browse_presets",
         {"track": "Smoke Verb", "action": "list"}, ""),
        ("49 next preset", "The effect on Smoke Verb moves to the next preset. Reply says its number and name.", "browse_presets",
         {"track": "Smoke Verb", "action": "next"}, ""),
        ("50 A/B", "Reply: Saved A. Run step 51 after changing something in the plugin.", "browse_presets", {"track": "Smoke Verb", "action": "ab"}, ""),
        ("51 A/B again", "Saved B, and the plugin goes back to A's settings. Run it again to flip.", "browse_presets",
         {"track": "Smoke Verb", "action": "ab"}, ""),
        ("52 save render setup", "Reply: saved the render setup as smoke test. Nothing changes in REAPER.", "render_setup",
         {"action": "save", "name": "smoke test"}, ""),
        ("53 render plan only", "Reply names the file(s) it would write and asks for a yes. Nothing is written (this step only asks).",
         "render_audio", {"what": "mix", "name": "smoke-render"}, "plan"),
        ("54 render for real", "Renders the mix to the project's Renders folder as smoke-render.wav (answers yes for you). REAPER may be "
         "busy for a moment. Check the file exists and the Render window did not open.", "render_audio",
         {"what": "mix", "name": "smoke-render"}, "confirm"),
        ("55 delete the smoke render setup", "Reply: deleted.", "render_setup", {"action": "delete", "name": "smoke test"}, ""),
        ("56 probe P8: trim gain in every automation mode", "A silent scratch track plays a tone in each of the 5 automation modes with a Volume "
         "envelope at -6 dB. Reply gives, per method (trim_env, js, fader) and mode, the real change in peak level after adding -6 dB. "
         "Nothing is left behind.", "probe_trim", {}, ""),
    ]


def batch2b_steps(lead: str, double: str, ref: str, mic: str) -> list[tuple[str, str, str, dict, str]]:
    """Batch 2 part 2 (the audio chores). Needs clips with real audio files on these tracks: a lead vocal with breaths,
    a double of it, two mics on one drum (the second late or flipped), all as normal audio items in the scratch project."""
    return [
        ("60 probe P7: can Python read your files", "Reply: per file type (wav, aif, flac, mp3...) how many clips Python can read, and any "
         "that fail. Run it in a real copy of a session to test your own recordings.", "probe_audio_files", {"tracks": "all"}, ""),
        ("61 level the lead's clips", f"The clip volumes on {lead} move toward one level (look at the item volume). ONE undo step.",
         "level_items", {"track": lead}, "confirm"),
        ("62 find breaths", f"Orange regions named vb:breath appear on {lead}. Delete any that are not breaths.", "fix_breaths",
         {"track": lead, "action": "find"}, ""),
        ("63 lower the breaths", f"Run step 62 first. The clips on {lead} are split around each region and the breath pieces are 12 dB "
         "lower. The regions are gone. ONE undo step.", "fix_breaths", {"track": lead, "action": "lower"}, "confirm"),
        ("64 find resonances", f"Reply lists 0 to 4 frequencies on {ref}, then a ReaEQ with cuts appears. ONE undo step.",
         "find_resonances", {"tracks": ref}, "confirm"),
        ("65 align the double", f"{double}'s clips are cut in the pauses and each phrase moves onto {lead}'s timing. ONE undo step.",
         "align_doubles", {"lead": lead, "doubles": double}, "confirm"),
        ("66 align the mic", f"{mic} gets a play offset (samples) and phase flip against {ref}. The reply names the lag and the distance. "
         "ONE undo step.", "align_mics", {"reference": ref, "mics": mic}, "confirm"),
        ("67 save the mic baseline", "Reply: saved. The baseline is stored in the project (save the project to keep it).", "align_mics",
         {"reference": ref, "mics": mic, "action": "save_baseline"}, ""),
        ("68 check the mic baseline", "Reply: the mic is where it was (nothing moved since step 67).", "align_mics",
         {"reference": ref, "mics": mic, "action": "check"}, ""),
    ]


def batch3_steps(midi: str, ref: str, mic: str, lead: str, double: str, stereo: str) -> list[tuple[str, str, str, dict, str]]:
    """Batch 2 part 3. Needs a MIDI drum clip on `midi` (GM notes: kick 36, snare 38, hats 42), recorded drum audio on
    `ref` and `mic`, a lead and a double with audio, and a stereo clip on `stereo` (for example a guitar room mic)."""
    return [
        ("71 humanize the hats", f"The hat velocities on {midi} change by up to 8. ONE undo step.", "edit_midi_velocity",
         {"track": midi, "action": "humanize", "pitches": "hats", "scope": "all_items"}, "confirm"),
        ("72 ghost notes", f"Notes under velocity 25 on {midi} are deleted (reply says how many, 0 is fine).", "edit_midi_velocity",
         {"track": midi, "action": "remove_ghosts", "low": 25, "scope": "all_items"}, "confirm"),
        ("73 quantize MIDI 1/16 at 80%", f"Notes on {midi} move 80% of the way to the 1/16 grid. Lengths stay.", "edit_midi_timing",
         {"track": midi, "grid": "1/16", "strength_percent": 80, "scope": "all_items"}, "confirm"),
        ("74 Dilla feel", f"Kick about 8 ms early, snare about 16 ms late on {midi}.", "edit_midi_timing",
         {"track": midi, "action": "feel", "feel": "dilla", "scope": "all_items", "seed": 1}, "confirm"),
        ("75 find drum hits", f"Blue vb:hit markers on each hit of {ref}.", "quantize_audio", {"track": ref, "action": "detect"}, ""),
        ("76 quantize drum audio", f"Run 75 first. {ref} and {mic} are cut at the same times and each hit moves toward the grid. "
         "ONE undo step.", "quantize_audio", {"track": ref, "action": "apply", "with_tracks": mic}, "confirm"),
        ("77 stretch the double", f"{double} gets stretch markers so each part of a phrase matches {lead}. ONE undo step.",
         "align_doubles", {"lead": lead, "doubles": double, "stretch": True}, "confirm"),
        ("78 make mono by measuring", f"{stereo} is measured: dual mono or one-sided clips become mono clips, true stereo gets width 0. "
         "The level fix comes from the audio. ONE undo step.", "make_mono", {"tracks": stereo}, "confirm"),
    ]


def execute(box: Toolbox, tool: str, args: dict, after: str, out=print, sleep=time.sleep) -> dict:
    """Run one step the way the interactive runner does, including its follow-up (answer yes, stop, clear solo)."""
    res = box.run(tool, args)
    if after == "confirm" and res.get("needs") == "confirm":
        out(f"   Asked: {res['summary']}  (answering yes)")
        res = box.run("confirm_pending", {"answer": "yes"})
    if after == "clear_solo" and res["ok"]:
        res = box.run("clear_states", {"kind": "solo"})
    if after == "stop2" and res["ok"]:
        sleep(2)
        res = box.run("transport_control", {"action": "stop"})
    if after == "record5" and res["ok"]:
        res = box.run("transport_control", {"action": "record"})
        if res["ok"]:
            sleep(5)
            res = box.run("transport_control", {"action": "stop"})
    return res


def run(box: Toolbox, items, ask=input, out=print, sleep=time.sleep) -> list[tuple[str, bool]]:
    results = []
    for title, expect, tool, args, after in items:
        out(f"\n== {title}\n   Expect: {expect}")
        if (a := ask("   Enter = run, s = skip, q = quit: ").strip().lower()) == "q":
            break
        if a == "s":
            continue
        res = execute(box, tool, args, after, out, sleep)
        out(f"   Reply: ok={res['ok']}  {res['summary']}")
        results.append((title, bool(res["ok"]) or (after == "plan" and res.get("needs") == "confirm")))
        while (b := ask("   Look at REAPER. Enter = next, u = undo, q = quit: ").strip().lower()) == "u":
            r = box.run("edit_action", {"action": "undo"})
            out(f"   undo: ok={r['ok']}")
        if b == "q":
            break
    return results


def all_steps(a) -> dict[int, tuple]:
    """Every step of every set, by number."""
    sets = (steps(a.kick, a.snare, a.bass, a.keys), batch1_steps(a.kick, a.snare, a.bass, a.keys, a.reverb),
            batch2a_steps(a.kick, a.snare, a.bass, a.keys, a.reverb), batch2b_steps(a.lead, a.double, a.ref, a.mic),
            batch3_steps(a.midi, a.ref, a.mic, a.lead, a.double, a.stereo))
    return {int(t[0].split()[0]): t for st in sets for t in st}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for n in ("kick", "snare", "bass", "keys"):
        ap.add_argument(f"--{n}", default=n.title(), help=f"name of the {n} track in your scratch project")
    ap.add_argument("--reverb", default="Reverb", help="name of a reverb or bus track (batch 1)")
    ap.add_argument("--base", action="store_true", help="also run the first ten steps when a --batch flag is given")
    ap.add_argument("--batch1", action="store_true", help="run the batch 1 steps (11 and up) instead of the first ten")
    ap.add_argument("--lead", default="Lead Vox", help="lead vocal track (batch 2b)")
    ap.add_argument("--double", default="BV 1", help="double of the lead (batch 2b)")
    ap.add_argument("--ref", default="Snare Top", help="reference drum mic (batch 2b)")
    ap.add_argument("--mic", default="Snare Bottom", help="second drum mic (batch 2b)")
    ap.add_argument("--midi", default="Drums MIDI", help="track with a MIDI drum clip (batch 3)")
    ap.add_argument("--stereo", default="Gtr Room", help="track with a stereo clip (batch 3)")
    ap.add_argument("--batch3", action="store_true", help="run the batch 2 part 3 steps (71 and up)")
    ap.add_argument("--batch2b", action="store_true", help="run the batch 2 part 2 steps (61 and up)")
    ap.add_argument("--auto", action="store_true", help="no prompts: run, read back the result, print PASS/FAIL, undo each step. "
                    "Refuses unless the open project is named voice-test... or Untitled")
    ap.add_argument("--allow-project", metavar="NAME", help="with --auto --no-save: the exact name of the one real project this run may touch")
    ap.add_argument("--no-save", action="store_true", help="a session you will close WITHOUT saving: no save ops, no render, no files next "
                    "to the project, project file checked unchanged, refuses a project with unsaved changes")
    ap.add_argument("--batch2a", action="store_true", help="run the batch 2 part 1 steps (41 and up)")
    ap.add_argument("--only", nargs="+", type=int, metavar="N", help="run only these step numbers, in the order given")
    a = ap.parse_args(argv)
    cfg = load_settings()
    try:
        if a.no_save and not (a.auto and a.allow_project):
            print("--no-save needs --auto and --allow-project \"<exact project name>\".", file=sys.stderr)
            return 2
        client = make_client(cfg, require_project=[a.allow_project] if a.allow_project else
                             ("voice-test", "untitled") if a.auto else None)
    except BridgeOffline as e:
        print(e, file=sys.stderr)
        return 2
    box = Toolbox(client, cfg)
    picked = [steps_ for flag, steps_ in ((a.base and any((a.batch1, a.batch2a, a.batch2b, a.batch3)), lambda: steps(a.kick, a.snare, a.bass, a.keys)),
                                          (a.batch1, lambda: batch1_steps(a.kick, a.snare, a.bass, a.keys, a.reverb)),
                                          (a.batch2a, lambda: batch2a_steps(a.kick, a.snare, a.bass, a.keys, a.reverb)),
                                          (a.batch2b, lambda: batch2b_steps(a.lead, a.double, a.ref, a.mic)),
                                          (a.batch3, lambda: batch3_steps(a.midi, a.ref, a.mic, a.lead, a.double, a.stereo))) if flag]
    # several --batch flags run together, in this order (one run = one clean undo trail, which --no-save needs)
    items = [i for f in picked for i in f()] if picked else steps(a.kick, a.snare, a.bass, a.keys)
    if a.only:
        by_no = all_steps(a)                                   # --only may name a step of any set
        if bad := [n for n in a.only if n not in by_no]:
            print(f"No such step: {bad}. Steps are {', '.join(map(str, sorted(by_no)))}.", file=sys.stderr)
            return 2
        items = [by_no[n] for n in a.only]
    if a.auto:
        from .smoke_auto import run_auto
        return run_auto(box, items, all_steps(a), a)
    results = run(box, items)
    failed = [t for t, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} steps replied ok." + (f" Failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
