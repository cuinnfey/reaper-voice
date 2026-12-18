"""Batch 2 part 1 against the mock: automation-aware volume, FX bus, make mono, preset browsing, render."""
import math

import pytest

from reaper_voice.envelopes import mono_comp_db, pan_gains, shift_amp
from reaper_voice.render import presets as rp


def trk(mock, name):
    return next(t for t in mock.s["tracks"] if t["name"] == name)


def yes(box):
    return box.run("confirm_pending", {"answer": "yes"})


def undo(box):
    assert box.run("edit_action", {"action": "undo"})["ok"]


# ---------------------------------------------------------------- pure helpers
def test_shift_amp_caps_at_plus_12():
    assert shift_amp(0.5, -6.0206)[0] == pytest.approx(0.25, rel=1e-3)
    new, capped = shift_amp(3.0, 6)
    assert capped and new == pytest.approx(10 ** (12 / 20))
    assert shift_amp(0.0, 6) == (0.0, False)


def test_pan_law_known_values():
    for law, centre in ((0.707, 0.707), (1.0, 1.0), (0.5, 0.5)):
        gl, gr = pan_gains(0, law)
        assert (gl, gr) == pytest.approx((centre, centre))
        assert pan_gains(-1, law) == pytest.approx((1.0, 0.0), abs=1e-9)          # hard left: near side stays at unity
    assert pan_gains(1, 0.707)[1] == pytest.approx(1.0)
    gl, gr = pan_gains(0, 1.414)                                                  # compensated law: centre 1, sides +3 dB
    assert (gl, gr) == pytest.approx((1.0, 1.0)) and pan_gains(-1, 1.414)[0] == pytest.approx(1.414)


def test_mono_comp_for_dual_mono():
    assert mono_comp_db(0, 0.707) == pytest.approx(3.0, abs=0.1)
    assert mono_comp_db(0, 1.0) == pytest.approx(0.0, abs=1e-6)
    assert mono_comp_db(0, 0.5) == pytest.approx(6.0, abs=0.1)
    assert mono_comp_db(-1, 0.707) == pytest.approx(3.0, abs=0.1)                 # hard pan: one side at unity, one silent
    assert -6 <= mono_comp_db(0, 0.2) <= 6


# ---------------------------------------------------------------- chore 4
def auto(mock, name, points, mode=1, items=()):
    t = trk(mock, name)
    t["vol_env"] = {"active": True, "points": list(points), "items": [list(i) for i in items]}
    t["automode"] = mode
    return t


def test_plain_tracks_use_the_old_fader_path(box, mock):
    r = box.run("adjust_volume_db", {"targets": "Lead Vox", "delta_db": -1})
    assert r["ok"] and trk(mock, "Lead Vox")["vol_db"] == -1.0
    assert [w[0] for w in mock.writes] == ["set_track_volume"]


def test_automated_track_moves_points_not_fader(box, mock):
    t = auto(mock, "Lead Vox", [-6.0, 0.0, 3.0], items=[[-2.0, -1.0]])
    r = box.run("adjust_volume_db", {"targets": ["Lead Vox", "BV 1"], "delta_db": -1})
    assert r["ok"] and r["points"] == 5
    assert t["vol_env"]["points"] == [-7.0, -1.0, 2.0] and t["vol_env"]["items"] == [[-3.0, -2.0]]
    assert t["vol_db"] == 0.0                                    # fader untouched
    assert trk(mock, "BV 1")["vol_db"] == -1.0                   # plain track in the same move still lands
    assert "1 of them had volume automation" in r["summary"] and "(5 points)" in r["summary"]
    assert [w[0] for w in mock.writes] == ["shift_volume"]       # one op, so one undo step
    undo(box)
    assert trk(mock, "Lead Vox")["vol_env"]["points"] == [-6.0, 0.0, 3.0] and trk(mock, "BV 1")["vol_db"] == 0.0


def test_write_mode_is_refused_without_a_change(box, mock):
    t = auto(mock, "Lead Vox", [0.0], mode=3)
    r = box.run("adjust_volume_db", {"targets": "vocals", "delta_db": -1})
    assert not r["ok"] and r["needs"] == "stop" and "Lead Vox" in r["summary"] and "write" in r["summary"]
    assert t["vol_env"]["points"] == [0.0] and trk(mock, "BV 1")["vol_db"] == 0.0 and not mock.writes


def test_fader_modes_setting_uses_the_fader_even_with_an_envelope(mock, tmp_path):
    from reaper_voice.agent.tools import Toolbox
    from reaper_voice.config import Settings
    box = Toolbox(mock, Settings(state_dir=str(tmp_path), automation_fader_modes=[0, 3], gain_method="automation"))
    t = auto(mock, "Lead Vox", [0.0, 1.0], mode=0)
    r = box.run("adjust_volume_db", {"targets": "Lead Vox", "delta_db": -2})
    assert r["ok"] and t["vol_db"] == -2.0 and t["vol_env"]["points"] == [0.0, 1.0]
    t["automode"] = 1                                            # read mode is not listed: points move
    box.run("adjust_volume_db", {"targets": "Lead Vox", "delta_db": -2})
    assert t["vol_env"]["points"] == [-2.0, -1.0]


def test_envelope_clamps_at_plus_12(box, mock):
    t = auto(mock, "Lead Vox", [11.0, 0.0])
    r = box.run("adjust_volume_db", {"targets": "Lead Vox", "delta_db": 3})
    assert t["vol_env"]["points"] == [12.0, 3.0] and "1 point stopped at +12 dB" in r["summary"]


def test_big_automated_move_asks_first(box, mock):
    t = auto(mock, "Lead Vox", [0.0])
    r = box.run("adjust_volume_db", {"targets": "Lead Vox", "delta_db": -9})
    assert r["needs"] == "confirm" and t["vol_env"]["points"] == [0.0]
    yes(box)
    assert t["vol_env"]["points"] == [-9.0]


# ---------------------------------------------------------------- chore 5
def test_fx_bus_plan_confirm_apply_undo(box, mock):
    r = box.run("make_fx_bus", {"sources": ["Lead Vox", "BV 1"]})
    assert r["needs"] == "confirm" and "ReaVerbate" in r["summary"] and "-12.0 dB post-fader" in r["summary"]
    assert not mock.writes
    d = yes(box)
    assert d["ok"] and d["created"]
    bus = trk(mock, "Lead Vox Verb")
    assert [f["name"] for f in bus["fx"]] == ["ReaVerbate"] and bus["fx"][0]["wet"] == 100.0
    assert bus["fx"][0]["params"]["Dry"]["value"] == 0.0
    names = [t["name"] for t in mock.s["tracks"]]
    assert names.index("Lead Vox Verb") == names.index("BV 1") + 1                # right after the last source
    for n in ("Lead Vox", "BV 1"):
        assert trk(mock, n)["sends"][0]["db"] == -12.0 and trk(mock, n)["sends"][0]["mode"] == "post"
    assert [w[0] for w in mock.writes] == ["make_bus"]
    undo(box)
    assert "Lead Vox Verb" not in [t["name"] for t in mock.s["tracks"]] and not trk(mock, "Lead Vox")["sends"]


def test_fx_bus_reuses_a_bus_and_adds_only_new_sends(box, mock):
    box.run("make_fx_bus", {"sources": "Lead Vox", "name": "Vox Verb"})
    yes(box)
    box.run("make_fx_bus", {"sources": ["Lead Vox", "BV 1"], "name": "vox verb", "send_db": -9})
    d = yes(box)
    assert not d["created"] and len([t for t in mock.s["tracks"] if t["name"] == "Vox Verb"]) == 1
    assert len(trk(mock, "Vox Verb")["fx"]) == 1 and len(trk(mock, "Lead Vox")["sends"]) == 1
    assert trk(mock, "Lead Vox")["sends"][0]["db"] == -9 and trk(mock, "BV 1")["sends"][0]["db"] == -9


def test_fx_bus_kinds_and_pre_fader(box, mock):
    r = box.run("make_fx_bus", {"sources": "Gtr L", "kind": "delay", "pre_fader": True})
    assert "-15.0 dB pre-fader" in r["summary"] and "ReaDelay" in r["summary"]
    yes(box)
    assert trk(mock, "Gtr L")["sends"][0]["mode"] == "post_fx"
    box.run("make_fx_bus", {"sources": "Kick In", "kind": "parallel_comp", "name": "Drum Crush"})
    yes(box)
    bus = trk(mock, "Drum Crush")
    assert bus["fx"][0]["name"] == "ReaComp" and bus["fx"][0]["params"]["Ratio"]["value"] == 4.0
    assert trk(mock, "Kick In")["sends"][0]["db"] == 0.0 and "wet" not in bus["fx"][0]


def test_fx_bus_missing_plugin_falls_back_and_says_so(box, mock):
    r = box.run("make_fx_bus", {"sources": "Keys", "plugin": "nonexistent plugin"})
    assert r["needs"] == "confirm" and "ReaVerbate" in r["summary"] and "could not find" in r["summary"]


def test_fx_bus_does_not_feed_from_busses(box, mock):
    r = box.run("make_fx_bus", {"sources": ["Reverb Bus"]})
    assert not r["ok"] and "already effect busses" in r["summary"]
    r = box.run("make_fx_bus", {"sources": ["Keys", "Reverb Bus"], "name": "Keys Verb"})
    assert "Send Keys at" in r["summary"] and "Reverb Bus" not in r["summary"].split("Send")[1]


# ---------------------------------------------------------------- chore 7
def test_make_mono_width_plan_comp_and_undo(box, mock):
    r = box.run("make_mono", {"tracks": "Gtr L"})
    assert r["needs"] == "confirm" and "width 0" in r["summary"] and "+3.0 dB" in r["summary"] and "stereo pan" in r["summary"]
    assert not mock.writes
    d = yes(box)
    t = trk(mock, "Gtr L")
    assert d["ok"] and t["width"] == 0.0 and t["panmode"] == 5 and t["vol_db"] == 3.0
    assert t["panlaw"] == 0.707                                      # project law written down explicitly
    assert [w[0] for w in mock.writes] == ["stereo_fix"]
    undo(box)
    t = trk(mock, "Gtr L")
    assert t["width"] == 1.0 and t["vol_db"] == 0.0 and t["panmode"] == 0 and t["panlaw"] == -1.0


def test_make_mono_items_pan_and_no_compensation(box, mock):
    mock.s["items"] = [{"track": trk(mock, "Keys")["guid"]}]
    r = box.run("make_mono", {"tracks": "Keys", "method": "items", "pan": -0.5, "compensate": False})
    assert "mono clips" in r["summary"] and "dB" not in r["summary"].replace("Level fix", "")
    yes(box)
    t = trk(mock, "Keys")
    assert t["chanmode"] == 2 and t["pan"] == -0.5 and t["vol_db"] == 0.0 and t["width"] == 1.0
    r = box.run("make_mono", {"tracks": "Gtr R", "method": "items"})
    assert "has no clips" in r["summary"]


def test_make_mono_hard_pan_comp_and_percent_pan(box, mock):
    box.run("make_mono", {"tracks": "Gtr L", "pan": -100})
    yes(box)
    t = trk(mock, "Gtr L")
    assert t["pan"] == -1.0 and t["vol_db"] == pytest.approx(mono_comp_db(-1, 0.707), abs=0.1)


def test_make_mono_skips_already_mono_and_unknown_law(box, mock):
    trk(mock, "Gtr R")["width"] = 0.0
    r = box.run("make_mono", {"tracks": ["Gtr R"]})
    assert r["ok"] and "already mono" in r["summary"] and r.get("needs") is None
    mock.s["project_panlaw"] = None
    r = box.run("make_mono", {"tracks": "Gtr L"})
    assert "could not read the project pan law" in r["summary"]
    yes(box)
    assert trk(mock, "Gtr L")["panlaw"] == 0.707


def test_make_mono_explicit_law_is_kept(box, mock):
    trk(mock, "Gtr L")["panlaw"] = 1.0
    box.run("make_mono", {"tracks": "Gtr L"})
    yes(box)
    t = trk(mock, "Gtr L")
    assert t["panlaw"] == 1.0 and t["vol_db"] == 0.0                # 0 dB law: nothing to compensate


def test_make_mono_on_an_automated_track_moves_points(box, mock):
    t = auto(mock, "Gtr L", [0.0, -2.0])
    box.run("make_mono", {"tracks": "Gtr L"})
    yes(box)
    assert t["vol_env"]["points"] == [3.0, 1.0] and t["vol_db"] == 0.0
    t2 = auto(mock, "Gtr R", [0.0], mode=3)
    r = box.run("make_mono", {"tracks": "Gtr R"})
    assert r["needs"] == "stop" and t2["width"] == 1.0


def test_make_mono_rename_only_for_one_track(box, mock):
    assert box.run("make_mono", {"tracks": "guitars", "rename": "Gtr M"})["needs"] == "retry"
    box.run("make_mono", {"tracks": "Gtr L", "rename": "Gtr M"})
    yes(box)
    assert trk(mock, "Gtr M")["width"] == 0.0


# ---------------------------------------------------------------- chore 9
@pytest.fixture
def verb(box, mock):
    box.run("add_fx", {"track": "Reverb Bus", "fx_name": "reaverbate"})
    return trk(mock, "Reverb Bus")["fx"][0]


def test_preset_list_find_wrap_and_matches(box, mock, verb):
    r = box.run("browse_presets", {"action": "list"})
    assert "6 presets" in r["summary"] and "Large Plate" in r["summary"]
    assert not any(w[0] == "preset_step" for w in mock.writes)
    r = box.run("browse_presets", {"action": "find", "query": "plate"})
    assert r["matches"][:2] == ["Large Plate", "Plate Bright"] or set(r["matches"]) >= {"Large Plate", "Plate Bright"}
    got = [box.run("browse_presets", {"action": "next"})["name"] for _ in range(3)]
    assert got == ["Large Plate", "Plate Bright", "Large Plate"]            # steps inside the matches, wraps
    assert box.run("browse_presets", {"action": "previous"})["name"] == "Plate Bright"
    assert "I can't hear it" in box.run("browse_presets", {"action": "next"})["summary"]


def test_preset_next_wraps_over_all_presets(box, mock, verb):
    seen = [box.run("browse_presets", {"action": "next"})["index"] for _ in range(7)]
    assert seen == [0, 1, 2, 3, 4, 5, 0]
    assert box.run("browse_presets", {"action": "previous"})["index"] == 5


def test_preset_set_by_number_and_name(box, mock, verb):
    assert box.run("browse_presets", {"action": "set", "query": 3})["name"] == "Bright Vocal"      # a number from the model
    assert box.run("browse_presets", {"action": "set", "query": "dark hall"})["name"] == "Dark Hall"
    assert not box.run("browse_presets", {"action": "set", "query": "99"})["ok"]
    assert box.run("browse_presets", {"action": "set", "query": "plate"})["needs"] == "choose"
    assert box.run("browse_presets", {"action": "set", "query": "zzz"})["needs"] == "retry"


def test_preset_scan_is_cached_until_the_count_changes(box, mock, verb):
    box.run("browse_presets", {"action": "list"})
    box.run("browse_presets", {"action": "find", "query": "room"})
    scans = []
    orig = mock.call

    def spy(op, args, label=None):
        scans.append(op)
        return orig(op, args, label)
    mock.call = spy
    box.run("browse_presets", {"action": "find", "query": "bright"})
    assert "preset_scan" not in scans
    verb["presets"].append("New One")
    box.run("browse_presets", {"action": "find", "query": "new"})
    assert "preset_scan" in scans


def test_preset_favorites(box, mock, verb):
    assert not box.run("browse_presets", {"action": "favorite"})["ok"]               # nothing current yet
    box.run("browse_presets", {"action": "set", "query": "2"})
    assert box.run("browse_presets", {"action": "favorite"})["ok"]
    assert "Already" in box.run("browse_presets", {"action": "favorite"})["summary"]
    box.run("browse_presets", {"action": "set", "query": "5"})
    box.run("browse_presets", {"action": "favorite"})
    assert box.run("browse_presets", {"action": "next", "query": "favorites"})["name"] == "Small Room"
    assert box.run("browse_presets", {"action": "next", "query": "favorites"})["name"] == "Plate Bright"
    assert box.run("browse_presets", {"action": "next", "query": "favorites"})["name"] == "Small Room"


def test_preset_ab_restores_parameters_exactly(box, mock, verb):
    box.run("browse_presets", {"action": "set", "query": "1"})
    assert box.run("browse_presets", {"action": "ab"})["slot"] == "A"
    a_params = {k: v["value"] for k, v in verb["params"].items()}
    box.run("browse_presets", {"action": "set", "query": "4"})
    verb["params"]["Wet"]["value"] = 0.9
    b_params = {k: v["value"] for k, v in verb["params"].items()}
    assert a_params != b_params
    assert box.run("browse_presets", {"action": "ab"})["slot"] == "A"               # stores B, plays A
    assert {k: v["value"] for k, v in verb["params"].items()} == a_params and verb["preset_index"] == 0
    assert box.run("browse_presets", {"action": "ab"})["slot"] == "B"
    assert {k: v["value"] for k, v in verb["params"].items()} == b_params and verb["preset_index"] == 3
    box.run("browse_presets", {"action": "ab"})
    assert {k: v["value"] for k, v in verb["params"].items()} == a_params


def test_preset_defaults_to_the_last_touched_effect(box, mock):
    r = box.run("browse_presets", {"action": "next"})
    assert r["needs"] == "choose"
    box.run("add_fx", {"track": "Reverb Bus", "fx_name": "reaverbate"})
    assert box.run("browse_presets", {"action": "next"})["ok"]
    box.run("add_fx", {"track": "Keys", "fx_name": "reaeq"})
    assert box.run("browse_presets", {"action": "next"})["fx"] == "ReaEQ"
    assert box.run("browse_presets", {"track": "Keys", "fx": "nothing here"})["needs"] == "retry"
    box.run("add_fx", {"track": "Bass DI", "fx_name": "reacomp"})
    assert "no presets" in box.run("browse_presets", {"track": "Bass DI", "action": "next"})["summary"]


# ---------------------------------------------------------------- chore 12
def test_render_flag_math():
    assert rp.normalize_flags("lufs_i") == 1
    assert rp.normalize_flags("true_peak") == 7
    assert rp.normalize_flags("lufs_i", limit=True) == 1 | 64 | 128
    assert rp.normalize_flags("peak", limit=True, limit_true_peak=False) == 1 | 4 | 64
    s = rp.loudness_overlay(-14)
    assert s["RENDER_NORMALIZE"] == 1 | 64 | 128 and s["RENDER_NORMALIZE_TARGET"] == pytest.approx(10 ** (-14 / 20))
    assert s["RENDER_BRICKWALL"] == pytest.approx(10 ** (-1 / 20))
    assert rp.db_to_lin(-6.0206) == pytest.approx(0.5, rel=1e-3)
    assert "-14.0 LUFS" in rp.describe_normalize(s) and "true peak limit -1.0" in rp.describe_normalize(s)
    assert rp.describe_normalize({}) == "no normalizing"
    assert rp.what_overlay("stems") == {"RENDER_SETTINGS": 2, "RENDER_BOUNDSFLAG": 1}
    assert rp.what_overlay("regions")["RENDER_BOUNDSFLAG"] == 3 and rp.what_overlay("selection")["RENDER_BOUNDSFLAG"] == 2
    assert rp.old_name("/a/b/Song.wav", "20261217") == "/a/b/Song.old-20261217.wav"


def render_state(mock):
    r = mock.s["render"]
    return dict(r["settings"]), dict(r["strings"])


def test_render_plan_does_not_leave_changed_settings(box, mock):
    before = render_state(mock)
    r = box.run("render_audio", {"what": "stems", "preset": "loudness -14 lufs-i"})
    assert r["needs"] == "confirm" and "$track" not in r["summary"]
    assert "Song - Kick In.wav" in r["summary"] and "29 files" not in r["summary"] and "14.0 LUFS" in r["summary"]
    assert render_state(mock) == before and not mock.rendered


def test_render_runs_after_yes_and_restores_settings(box, mock):
    box._exists = lambda p: p in mock.s["files"]
    box._file_size = lambda p: 1000 if p in mock.s["files"] else 0
    before = render_state(mock)
    r = box.run("render_audio", {"what": "mix", "name": "My Mix"})
    assert "Renders/My Mix.wav" in r["summary"] and "This can take a while" in r["summary"]
    d = yes(box)
    assert d["ok"] and d["targets"] == ["/Projects/Song/Renders/My Mix.wav"] and "-14.0 LUFS" in d["summary"]
    assert mock.rendered == [d["targets"]] and render_state(mock) == before


def test_render_never_uses_an_existing_name(box, mock):
    mock.s["files"] += ["/Projects/Song/Renders/Song.wav", "/Projects/Song/Renders/Song_2.wav"]
    box._exists = lambda p: p in mock.s["files"]
    r = box.run("render_audio", {"what": "mix"})
    assert "Song_3.wav" in r["summary"] and "added a number" in r["summary"]


def test_render_overwrite_moves_the_old_file_aside(box, mock):
    box._exists = lambda p: p in mock.s["files"]
    box._file_size = lambda p: 1
    moves = []
    box._move_file = lambda a, b: (moves.append((a, b)), mock.s["files"].append(b))
    mock.s["files"].append("/Projects/Song/Renders/Song.wav")
    r = box.run("render_audio", {"what": "mix", "overwrite": True})
    assert "moved aside first, not deleted" in r["summary"]
    yes(box)
    assert len(moves) == 1 and moves[0][0].endswith("Song.wav") and ".old-" in moves[0][1]


def test_render_errors(box, mock):
    assert box.run("render_audio", {"what": "selection"})["needs"] == "retry"
    assert box.run("render_audio", {"what": "regions"})["needs"] == "retry"
    assert box.run("render_audio", {"preset": "no such"})["needs"] == "choose"
    mock.s["regions"], mock.s["time_selection"] = 2, {"start": 1.0, "end": 3.0}
    assert box.run("render_audio", {"what": "regions"})["needs"] == "confirm"
    assert box.run("render_audio", {"what": "selection"})["needs"] == "confirm"
    mock.s["transport"] = "recording"
    assert box.run("render_audio", {"what": "mix"})["needs"] == "stop_recording"


def test_render_failure_still_restores_settings(box, mock):
    before = render_state(mock)
    mock.render_fail = "REAPER action not found"
    box.run("render_audio", {"what": "stems"})
    r = yes(box)
    assert not r["ok"] and "not found" in r["summary"] and render_state(mock) == before


def test_render_missing_file_is_reported(box, mock):
    box._file_size = lambda p: 0
    box.run("render_audio", {"what": "mix"})
    r = yes(box)
    assert not r["ok"] and "missing or empty" in r["summary"]


def test_render_selected_tracks_stems(box, mock):
    box.run("select_tracks", {"targets": ["Kick In", "Snare Top"]})
    r = box.run("render_audio", {"what": "selected_tracks"})
    assert "Song - Kick In.wav" in r["summary"] and "2 files" in r["summary"]


def test_render_setup_save_list_show_delete(box, mock):
    mock.s["render"]["settings"].update(rp.loudness_overlay(-16))
    mock.s["render"]["settings"]["RENDER_SRATE"] = 48000
    mock.s["render"]["strings"]["RENDER_FORMAT"] = "evaw"
    assert box.run("render_setup", {"action": "save", "name": "Streaming Master"})["ok"]
    assert "Streaming Master" in box.run("render_setup", {"action": "list"})["summary"]
    s = box.run("render_setup", {"action": "show", "name": "streaming"})["summary"]
    assert "-16.0 LUFS" in s and "48000 Hz" in s and "evaw" in s
    mock.s["render"]["settings"].update(RENDER_NORMALIZE=0, RENDER_SRATE=0)
    r = box.run("render_audio", {"preset": "streaming master", "what": "mix"})
    assert "-16.0 LUFS" in r["summary"]
    assert not box.run("render_setup", {"action": "delete", "name": "loudness -14 lufs-i"})["ok"]
    assert box.run("render_setup", {"action": "delete", "name": "streaming master"})["ok"]
    assert "Streaming Master" not in box.run("render_setup", {"action": "list"})["summary"]
    assert box.run("render_setup", {"action": "show", "name": "gone"})["needs"] == "retry"
    assert box.run("render_setup", {"action": "save"})["needs"] == "retry"


def test_confirm_timeout_is_longer_for_batch2(box, mock, clock):
    box.run("make_mono", {"tracks": "Gtr L"})
    clock.t = 25
    assert box.confirm.active                                         # 30 s, not the normal 15 s
    clock.t = 31
    assert not box.confirm.active


def test_smoke_batch2a_steps_run_on_the_mock(box, mock):
    from reaper_voice.reaper_bridge import smoke
    box._exists = lambda p: p in mock.s["files"]
    box._file_size = lambda p: 5
    box.run("add_fx", {"track": "Reverb Bus", "fx_name": "reaverbate"})
    items = [i for i in smoke.batch2a_steps("Kick In", "Snare Top", "Bass DI", "Keys", "Reverb Bus") if not i[0].startswith("56")]
    res = smoke.run(box, items, ask=lambda prompt: "", out=lambda *_: None, sleep=lambda s: None)
    assert [t.split()[0] for t, _ in res] == [str(n) for n in range(41, 56)]
    assert all(ok for _, ok in res), res


def test_fast_path_preset_phrases():
    from reaper_voice.router.fast_path import route
    for text, args in (("next preset", {"action": "next"}), ("previous preset", {"action": "previous"}),
                       ("set the preset to 12", {"action": "set", "query": "12"}), ("preset 3", {"action": "set", "query": "3"}),
                       ("mark this preset as a favorite", {"action": "favorite"})):
        i = route(text)
        assert i and i.tool == "browse_presets" and i.args == args, text
    assert route("find a plate preset") is None and route("render the mix") is None


def test_probe_trim_finds_the_methods_that_work_in_every_mode_and_cleans_up(box, mock):
    """The mock stands in for REAPER: the fader only trims in mode 0 (the live finding), a trim envelope or plugin always does."""
    def peak(a):
        t = mock._t(a["guid"])
        return mock._ok(peak_db=round(-12 + t.get("trim_db", 0) + (t["vol_db"] if t.get("automode", 0) == 0 else 0), 2), play_state=1)
    mock._op_track_peak = peak
    n_tracks = len(mock.get_state()["tracks"])
    r = box.run("probe_trim", {"play_s": 0, "sleep": lambda s: None})
    assert r["ok"] and r["works_in_all"] == ["trim_env"], r
    assert r["table"]["fader"][0]["works"] and not r["table"]["fader"][1]["works"]
    assert len(mock.get_state()["tracks"]) == n_tracks                      # scratch track undone
