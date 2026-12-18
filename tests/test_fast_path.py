import pytest

from reaper_voice.router.fast_path import route
from reaper_voice.stt.normalize import normalize


@pytest.mark.parametrize("raw,want", [
    ("Turn the bass up point three d b", "turn the bass up 0.3 db"),
    ("mute track three.", "mute track 3"),
    ("set it to minus six dB", "set it to -6 db"),
    ("set the high pass to eighty hertz", "set the high pass to 80 hz"),
    ("bring it down twenty five d b", "bring it down 25 db"),
    ("add a marker called verse two", "add a marker called verse two"),
    ("put a re eq on snare top", "put a reaeq on snare top"),
    ("zero point five", "0.5"),
])
def test_normalize(raw, want):
    assert normalize(raw) == want


@pytest.mark.parametrize("text,tool,args", [
    ("please play", "transport_control", {"action": "play"}),
    ("go to the start", "transport_control", {"action": "goto_start"}),
    ("redo", "edit_action", {"action": "redo"}),
    ("go ahead", "confirm_pending", {"answer": "yes"}),
    ("cancel", "confirm_pending", {"answer": "no"}),
    ("add marker", "manage_marker", {"action": "add"}),
    ("next marker", "manage_marker", {"action": "next"}),
    ("metronome off", "set_metronome", {"state": "off"}),
    ("toggle the click", "set_metronome", {"state": "toggle"}),
    ("unmute the bass di", "set_track_state", {"track": "bass di", "state": "unmute"}),
    ("arm 4", "set_track_state", {"track": "track 4", "state": "arm"}),
    ("turn the drums down 3 db", "adjust_volume_db", {"targets": "drums", "delta_db": -3.0}),
])
def test_routes(text, tool, args):
    i = route(normalize(text))
    assert i and i.tool == tool and i.args == args


@pytest.mark.parametrize("text", ["", "bring the vocals down a bit", "add reaeq to the snare", "copy all plugins",
                                  "organize the tracks for me", "record enable the drums"])
def test_not_fast(text):
    assert route(normalize(text)) is None
