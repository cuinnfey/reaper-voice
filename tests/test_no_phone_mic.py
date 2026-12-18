"""Never open an iPhone / iPad (Continuity) microphone: opening it turns on the phone's "microphone on" indicator."""
import sys
import types

PHONE = {"name": "Cuinn's iPhone Microphone", "max_input_channels": 1, "default_samplerate": 48000.0}
MAC = {"name": "MacBook Pro Microphone", "max_input_channels": 1, "default_samplerate": 48000.0}


def test_list_inputs_skips_phones_unless_asked():
    from reaper_voice.audio_input.inputs import list_inputs
    opened, lines = [], []

    def meter(i, n, rate, s):
        opened.append(i)
        return [-60.0] * n
    list_inputs(0.1, [PHONE, MAC], lambda n, k: [], meter, lines.append)
    assert opened == [1] and any("Skipped" in x and "iPhone" in x for x in lines)
    opened.clear()
    list_inputs(0.1, [PHONE, MAC], lambda n, k: [], meter, lines.append, include_phone=True)
    assert opened == [0, 1]


def test_follow_and_default_never_pick_a_phone():
    from reaper_voice.audio_input.capture import default_input
    from reaper_voice.audio_input.follow import match_device
    assert match_device("iPhone", [PHONE, MAC]) is not None                     # REAPER names the phone itself: allowed
    assert match_device("Microphone", [PHONE, MAC]) == (1, "MacBook Pro Microphone")   # a loose match skips the phone
    assert default_input([PHONE, MAC], 0) == 1                                  # macOS default is the phone: next input
    assert default_input([PHONE, MAC], 1) == 1
    assert default_input([PHONE], 0) is None


def test_silence_probe_does_not_open_a_phone(monkeypatch):
    opened = []

    class Stream:
        def __init__(self, device, **kw):
            opened.append(device)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    fake = types.SimpleNamespace(query_devices=lambda: [PHONE, MAC], InputStream=Stream)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    from reaper_voice.hud import probe_inputs
    probe_inputs(seconds=0)
    assert opened == [1]
