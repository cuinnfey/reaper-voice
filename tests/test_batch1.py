"""Batch 1 tools against the mock: reads, sends, fx_enable, loop, goto, tracks, clear states, phase/width, sidechain."""
import pytest

from reaper_voice.agent.tools_batch1 import parse_position


def trk(mock, name):
    return next(t for t in mock.s["tracks"] if t["name"] == name)


def test_parse_position():
    assert parse_position("bar 17") == {"bar": 17} and parse_position("seventeen") == {"bar": 17}
    assert parse_position("5.3") == {"bar": 5, "beat": 3} and parse_position("1:30") == {"seconds": 90.0}
    assert parse_position("30 seconds") == {"seconds": 30.0} and parse_position("the chorus") == {"marker": "chorus"}
    assert parse_position("start") == {"seconds": 0.0}


def test_reads(box, mock):
    trk(mock, "Lead Vox")["vol_db"] = -3
    box.run("add_fx", {"track": "Lead Vox", "fx_name": "reacomp"})
    box.run("fx_enable", {"track": "Lead Vox", "fx": "reacomp", "enabled": False})
    box.run("set_send", {"source": "Lead Vox", "dest": "Reverb Bus", "db": -12})
    r = box.run("describe_track", {"track": "Lead Vox"})
    assert r["ok"] and "ReaComp (bypassed)" in r["summary"] and "Reverb Bus -12 dB" in r["summary"] and "-3 dB" in r["summary"]
    assert box.run("get_tempo", {})["summary"] == "120 BPM, 4/4."
    box.run("manage_marker", {"action": "add", "name": "Verse"})
    mock.s["markers"][0].update(pos=30.0)
    assert "Verse at 0:30.0" in box.run("list_markers", {})["summary"]
    assert box.run("get_info", {"what": "tempo"})["bpm"] == 120
    assert box.run("get_info", {"what": "track", "track": "Keys"})["ok"]
    assert box.run("get_info", {"what": "track"})["needs"] == "choose"


def test_where_is_input(box, mock):
    t = trk(mock, "Kick In")
    t["input"] = {"kind": "mono", "channel": 3, "monitor": 0}
    r = box.run("where_is_input", {"track": "Kick In"})
    assert r["summary"] == "Kick In: input 3 (Input 3) on Mock Interface, mono, monitoring off."
    t["input"] = {"kind": "stereo", "channel": 5, "monitor": 1}
    assert "inputs 5/6 (Input 5 / Input 6) on Mock Interface, stereo, monitoring on" in box.run("where_is_input", {"track": "kick in"})["summary"]
    t["input"] = {"kind": "midi", "midi_channel": 0, "midi_device": 63}
    assert "MIDI input from all MIDI devices, all channels" in box.run("where_is_input", {"track": "kick in"})["summary"]
    t["input"] = {"kind": "none", "monitor": 2}
    assert "no input set" in box.run("where_is_input", {"track": "kick in"})["summary"]
    trk(mock, "Keys")["armed"] = True
    r = box.run("where_is_input", {"scope": "armed"})
    assert r["summary"].startswith("Keys: input 1") and r["summary"].endswith("Device: Mock Interface.") or "Keys" in r["summary"]
    assert len(box.run("where_is_input", {"scope": "all"})["inputs"]) == len(mock.s["tracks"])
    assert box.run("where_is_input", {})["needs"] == "choose"


def test_set_send_creates_updates_and_never_duplicates(box, mock):
    r = box.run("set_send", {"source": "Keys", "dest": "Reverb Bus", "db": -12})
    assert r["ok"] and trk(mock, "Keys")["sends"][0]["db"] == -12 and "Sent Keys to Reverb Bus at -12 dB" in r["summary"]
    r = box.run("set_send", {"source": "Keys", "dest": "reverb", "db": -6, "mode": "pre_fx"})
    assert len(trk(mock, "Keys")["sends"]) == 1 and trk(mock, "Keys")["sends"][0]["mode"] == "pre_fx"
    assert "existing send" in r["summary"]
    assert box.run("set_send", {"source": "Keys", "dest": "Reverb Bus", "db": 99})["ok"] and trk(mock, "Keys")["sends"][0]["db"] == 12
    assert not box.run("set_send", {"source": "Bass DI", "dest": "Reverb Bus", "create": False})["ok"]
    assert box.run("set_send", {"source": "Reverb Bus", "dest": "Reverb Bus"})["summary"] == "A track cannot send to itself."


def test_set_send_group_and_bulk_confirm(box, mock):
    r = box.run("set_send", {"source": "drums", "dest": "Reverb Bus", "db": -10})
    assert r["needs"] == "confirm"                          # 10 tracks > bulk limit
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    assert all(len(trk(mock, n)["sends"]) == 1 for n in ("Kick In", "Room"))


def test_fx_enable_and_mix(box, mock):
    box.run("add_fx", {"track": "Keys", "fx_name": "reacomp"})
    assert "bypassed" in box.run("fx_enable", {"track": "Keys", "fx": "compressor", "enabled": False})["summary"]
    assert trk(mock, "Keys")["fx"][0]["enabled"] is False
    assert box.run("fx_enable", {"track": "Keys"})["enabled"] is True                       # one fx, toggled
    assert box.run("fx_enable", {"track": "Keys", "fx": "reaeq"})["needs"] == "retry"
    assert box.run("set_fx_mix", {"track": "Keys", "fx": "reacomp", "wet_percent": 140})["wet_percent"] == 100
    trk(mock, "Keys")["fx"][0]["has_wet"] = False
    r = box.run("set_fx_mix", {"track": "Keys", "fx": "reacomp", "wet_percent": 30})
    assert not r["ok"] and "no wet control" in r["summary"]


def test_loop_and_clear(box, mock):
    r = box.run("set_loop", {"start": "5", "end": "9"})
    assert r["ok"] and mock.s["loop_range"] == [8.0, 18.0] and mock.s["loop"]       # bars 5..9 inclusive: bar 5 start to bar 10 start
    mock.s["markers"].append({"name": "Chorus", "pos": 40.0})
    assert box.run("set_loop", {"region_or_marker": "chorus"})["ok"] and mock.s["loop_range"][0] == 40.0
    assert not box.run("set_loop", {"start": "9", "end": "5"})["ok"]
    assert not box.run("set_loop", {"start": "5"})["ok"]
    assert box.run("set_loop", {"enable": False})["summary"] == "Loop cleared." and mock.s["loop_range"] is None


def test_goto(box, mock):
    assert box.run("goto", {"position": "17"})["time"] == 32.0
    assert box.run("goto", {"relative_bars": -4})["time"] == 24.0
    assert box.run("goto", {"relative_bars": -400})["time"] == 0.0
    mock.s["markers"].append({"name": "Chorus", "pos": 50.0})
    assert box.run("goto", {"marker": "chorus"})["time"] == 50.0
    assert box.run("goto", {"position": "chorus"})["time"] == 50.0
    assert box.run("goto", {})["needs"] == "retry"
    assert not box.run("goto", {"marker": "nope"})["ok"]
    box.run("transport_control", {"action": "record"})
    assert box.run("goto", {"position": "2"})["needs"] == "stop_recording"


def test_create_rename_color(box, mock):
    r = box.run("create_track", {"name": "Strings", "after": "Keys", "color": "red"})
    names = [t["name"] for t in mock.s["tracks"]]
    assert r["ok"] and names[names.index("Keys") + 1] == "Strings" and trk(mock, "Strings")["color"] == (220 << 16 | 50 << 8 | 47)
    assert box.run("create_track", {"name": "Pad", "count": 3})["tracks"] == ["Pad 1", "Pad 2", "Pad 3"]
    assert box.run("create_track", {"name": "X", "count": 17})["needs"] == "retry"
    assert box.run("create_track", {"name": "X", "color": "plaid"})["needs"] == "retry"
    assert box.run("rename_track", {"track": "Strings", "new_name": "  Violins "})["name"] == "Violins"
    assert "Violins" in [t["name"] for t in mock.s["tracks"]]
    assert box.run("color_track", {"targets": "Violins", "color": "blue"})["ok"] and trk(mock, "Violins")["color"] != 0
    assert box.run("color_track", {"targets": "Violins", "color": "none"})["ok"] and trk(mock, "Violins")["color"] == 0
    assert box.run("color_track", {"targets": "Keys", "color": "plaid"})["needs"] == "retry"


def test_clear_states(box, mock):
    for n in ("Keys", "Bass DI"):
        trk(mock, n).update(soloed=True, muted=True, armed=True)
    assert box.run("clear_states", {"kind": "solo"})["ok"] and not any(t["soloed"] for t in mock.s["tracks"])
    assert box.run("clear_states", {"kind": "mute", "group": "Keys"})["ok"]
    assert not trk(mock, "Keys")["muted"] and trk(mock, "Bass DI")["muted"]
    assert box.run("clear_states", {"kind": "arm"})["ok"] and not any(t["armed"] for t in mock.s["tracks"])


def test_phase_and_width(box, mock):
    assert box.run("set_track_phase_width", {"track": "Snare Bottom"})["ok"] and trk(mock, "Snare Bottom")["phase"] is True
    box.run("set_track_phase_width", {"track": "Snare Bottom", "invert_phase": False})
    assert trk(mock, "Snare Bottom")["phase"] is False
    r = box.run("set_track_phase_width", {"track": "overheads", "width_percent": 0})
    assert r["ok"] and trk(mock, "OH L")["width"] == 0 and trk(mock, "OH R")["width"] == 0


def test_sidechain_confirms_then_does_everything_in_one_op(box, mock):
    r = box.run("setup_sidechain", {"trigger": "Kick In", "target": "Bass DI"})
    assert r["needs"] == "confirm" and "Kick In" in r["summary"] and "channels 3/4" in r["summary"]
    assert not trk(mock, "Bass DI")["fx"]                                            # nothing before the yes
    n = len(mock.writes)
    r = box.run("confirm_pending", {"answer": "yes"})
    assert r["ok"] and len(mock.writes) == n + 1 and mock.writes[-1][0] == "setup_sidechain"          # one op = one undo block
    bass = trk(mock, "Bass DI")
    assert bass["nchan"] >= 4 and bass["fx"][0]["name"] == "ReaComp" and bass["fx"][0]["sidechain"]["ratio"] == 4
    send = trk(mock, "Kick In")["sends"][0]
    assert send["dst_chan"] == 2 and send["dest"] == bass["guid"]


def test_sidechain_amount_and_existing_comp_and_errors(box, mock):
    box.run("add_fx", {"track": "Bass DI", "fx_name": "reacomp"})
    box.run("setup_sidechain", {"trigger": "Kick In", "target": "Bass DI", "amount": "heavy"})
    box.run("confirm_pending", {"answer": "yes"})
    bass = trk(mock, "Bass DI")
    assert len(bass["fx"]) == 1 and bass["fx"][0]["sidechain"]["ratio"] == 8
    assert not box.run("setup_sidechain", {"trigger": "Bass DI", "target": "Bass DI"})["ok"]
    assert box.run("setup_sidechain", {"trigger": "kick", "target": "bass"})["needs"] == "choose"
    mock.installed = ["VST: ReaComp (Cockos)", "VST3: Plain Comp (Vendor)"]
    box._installed_fx = None
    box.run("setup_sidechain", {"trigger": "Kick In", "target": "Keys", "comp": "plain comp"})
    r = box.run("confirm_pending", {"answer": "yes"})
    assert not r["ok"] and "no sidechain input" in r["summary"]
    assert trk(mock, "Keys")["fx"] == [] and trk(mock, "Keys")["nchan"] == 2         # mock rolls back a failed op, like one undo block


def test_smoke_batch1_steps_run_on_the_mock(box, mock):
    """Every --batch1 step names a real tool and ends with a reply (the mock has no real plugins, so not every reply is ok)."""
    from reaper_voice.reaper_bridge import smoke
    mock.installed = ["VST3: Pro-Q 3 (FabFilter)", "VST3: H-EQ Mono (Waves)", "VST3: H-EQ Stereo (Waves)", "VST: ReaComp (Cockos)"]
    items = [i for i in smoke.batch1_steps("Kick In", "Snare Top", "Bass DI", "Keys", "Reverb Bus") if int(i[0].split()[0]) < 37]   # 37-40 need real plugins
    res = smoke.run(box, items, ask=lambda prompt: "", out=lambda *_: None, sleep=lambda s: None)
    assert [t.split()[0] for t, _ in res] == [str(n) for n in range(11, 37)]
    bad = [t for t, ok in res if not ok]
    assert bad == ["23 wet 30 percent"]                                 # Reverb Bus has no effect


def test_sidechain_picks_the_waves_sidechain_version_for_c6(box, mock):
    mock.installed = ["VST3: C6 Mono (Waves)", "VST3: C6 Stereo (Waves)", "VST3: C6-SideChain Mono (Waves)", "VST3: C6-SideChain Stereo (Waves)",
                      "VST3: SSLComp Mono (Waves)", "VST3: SSLComp Stereo (Waves)", "VST3: Pro-C 2 (FabFilter)", "VST: FabFilter Pro-C 2 (Mono) (FabFilter)"]
    box._installed_fx = None
    picked = {}
    for comp in ("C6", "SSLComp", "Pro-C 2"):
        r = box.run("setup_sidechain", {"trigger": "Kick In", "target": "Bass DI", "comp": comp})
        assert r["needs"] == "confirm", r
        picked[comp] = box._pending_summary if hasattr(box, "_pending_summary") else r["summary"]
        box.run("confirm_pending", {"answer": "no"})
    assert "C6-SideChain Mono" in picked["C6"]            # the plain C6 has no key input; Bass DI is a mono source
    assert "SSLComp Mono" in picked["SSLComp"]            # a Waves Mono dynamics plugin has its key on input pin 2 (live finding)
