"""Filters on the EQ the user names: parameter names read live from the owner's H-EQ Stereo, the name search fallback, honest replies."""
from reaper_voice.main import result_reply
from reaper_voice.matching import filters

HEQ = ["Bypass", "HP On/Off", "HP Type", "HP Freq", "HP Q", "LF On/Off", "LF Freq", "LP On/Off", "LP Type", "LP Freq", "LP Q", "Wet"]


def test_heq_map_from_live_names():
    m = filters.filter_map("H-EQ Stereo", HEQ)
    assert m["hp"] == {"on": "HP On/Off", "freq": "HP Freq"} and m["lp"] == {"on": "LP On/Off", "freq": "LP Freq"}
    assert filters.filter_map("H-EQ Mono", HEQ) == m


def test_listed_name_missing_on_the_track_falls_back_to_search():
    assert filters.filter_map("H-EQ Stereo", ["Low Cut Freq", "Low Cut Enable", "High Cut Freq"]) == {
        "hp": {"freq": "Low Cut Freq", "on": "Low Cut Enable"}, "lp": {"freq": "High Cut Freq"}}


def test_no_filter_names_means_no_filter():
    assert filters.filter_map("Pro-Q 3", ["Band 1 Frequency", "Band 1 Gain", "Band 1 Shape"]) == {}


def test_spoken_filter_words():
    assert filters.filter_param("H-EQ Stereo", HEQ, "low pass") == "LP Freq"
    assert filters.filter_param("H-EQ Stereo", HEQ, "high pass on") == "HP On/Off"
    assert filters.filter_param("H-EQ Stereo", HEQ, "high pass slope") is None
    assert filters.filter_param("H-EQ Stereo", HEQ, "threshold") is None


def test_reply_comes_from_the_results_not_the_model():
    log = [{"ok": False, "needs": "retry", "summary": "I could not find a track called all the heqs."},
           {"ok": True, "summary": "Low pass on oh l: H-EQ Stereo at 12000 Hz."}]
    assert result_reply(log, "Low pass filters have been added to all heqs on tracks: amp other") == "Low pass on oh l: H-EQ Stereo at 12000 Hz."
    assert result_reply([], "Hello.") == "Hello."
    assert result_reply([{"ok": False, "needs": "retry", "summary": "No such track."}], "Done!") == "No such track."
    assert result_reply([{"ok": True, "summary": "A."}, {"ok": False, "needs": None, "summary": "B failed."}], "x") == "A. B failed."
