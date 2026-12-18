"""The HUD window runs the talk action itself when the talk shortcut is pressed, so the user never has to click the arrange view."""
import json
import pytest

from test_voice_toggle import Rig

KB = ('SCR 4 0 RSea4c "Custom: reaper_voice_talk.lua" reaper_voice_talk.lua\n'
      'SCR 4 0 RSbbb "Custom: reaper_voice_hud.lua" "Some Folder/reaper_voice_hud.lua"\n'
      'KEY 8 47 _RSea4c 0\t\t # Main : Cmd+/ : Script: reaper_voice_talk.lua\n'
      'KEY 8 47 _RSother 0\n')


def hud(tmp_path, kb=KB, keys=()):
    r = Rig(tmp_path, "reaper_voice_hud.lua", kb=False)
    (r.res / "reaper-kb.ini").write_text(kb)
    r.lua.execute(f"""
      local R = reaper
      local q = {{ {','.join(f'{{{c},{cap}}}' for c, cap in keys)} }}
      local cap = 0
      gfx = {{ mouse_cap = 0, w = 460, h = 140 }}
      function gfx.getchar() local k = table.remove(q, 1); if not k then return 0 end; gfx.mouse_cap = k[2]; return k[1] end
      function R.NamedCommandLookup(n) return n == "_RSea4c" and 60999 or 0 end
      function R.time_precise() return __now or 0 end
      function R.GetResourcePath() return __resource_path end
    """)
    r.T.load_talk()
    return r


def test_shortcut_is_read_from_reaper_kb_ini(tmp_path):
    t = hud(tmp_path).T.talk
    assert (t.code, t.cap, t.cmd) == (47, 4, "_RSea4c")                  # Cmd -> gfx mouse_cap bit 4


def test_cmd_slash_runs_talk_action_once_even_when_held(tmp_path):
    r = hud(tmp_path, keys=[(47, 4), (47, 4), (47, 4)])
    assert r.T.poll_keys() is True
    assert r.runs() == [60999]                                           # key repeat inside 0.4 s fires once


def test_wrong_modifier_or_key_does_nothing(tmp_path):
    r = hud(tmp_path, keys=[(47, 0), (47, 8), (46, 4), (99, 4)])
    assert r.T.poll_keys() is False and r.runs() == []
    assert "key code 46" in r.T.last_key or "key code 99" in r.T.last_key


def test_cmd_letter_arrives_as_1_to_26(tmp_path):
    kb = KB.replace("KEY 8 47", "KEY 8 84")                              # Cmd+T
    r = hud(tmp_path, kb=kb, keys=[(20, 4)])
    assert r.T.poll_keys() is True and r.runs() == [60999]


def test_closed_window_ends_the_loop(tmp_path):
    r = hud(tmp_path)
    r.lua.execute("function gfx.getchar() return -1 end")
    assert r.T.poll_keys() is None


def test_no_focus_grab_without_js_extension(tmp_path):
    r = hud(tmp_path)
    r.lua.execute("reaper.APIExists = function() return false end")
    assert r.T.release_focus() is False
    r.lua.execute("""reaper.APIExists = function(n) return n == "JS_Window_SetFocus" end
                     reaper.GetMainHwnd = function() return 7 end
                     reaper.JS_Window_SetFocus = function(h) __focus = h end""")
    assert r.T.release_focus() is True and r.lua.globals()["__focus"] == 7


# ---- mic bar: device, channel list, clicks ------------------------------------------------------------------
LEVELS = ("ts={ts}\ndevice=Universal Audio Thunderbolt\nsrate=48000\nwhy=follows REAPER\nnote=\nchannel=1\npair=0\ntalk=0\n"
          "talkch=27\nmeter=1\nch\t1\tMIC/LINE 1\t-60.5\nch\t2\tMIC/LINE 2\t-100.0\nch\t27\tTALKBACK 1\t-12.0\n")


def mic(tmp_path, ts=None):
    import time
    r = hud(tmp_path)
    r.lua.execute("gfx.mouse_x, gfx.mouse_y, gfx.mouse_wheel = 0, 0, 0")
    (r.spool / "voice_levels.txt").write_text(LEVELS.format(ts=ts if ts is not None else int(time.time())))
    r.T.read_levels()
    return r


def click(r, name, expanded=None):
    L = r.T.layout(460, 220, r.T.expanded)
    b = L[name]
    return r.T.click(b[1] + 3, b[2] + 3, L)


def test_levels_file_is_parsed_with_channel_names(tmp_path):
    m = mic(tmp_path).T.mic
    assert m.device == "Universal Audio Thunderbolt" and m.srate == 48000 and m.live
    assert [(c.n, c.name, c.db) for c in m.chans.values()] == [(1, "MIC/LINE 1", -60.5), (2, "MIC/LINE 2", -100.0), (27, "TALKBACK 1", -12.0)]


def test_a_stale_levels_file_means_voice_control_is_not_running(tmp_path):
    assert not mic(tmp_path, ts=1000).T.mic.live


def test_channels_button_opens_the_list_and_asks_for_levels(tmp_path):
    r = mic(tmp_path)
    assert click(r, "btn_ch") == "list" and r.T.expanded
    assert json.loads((r.spool / "voice_input.json").read_text()) == {"channel": 1, "pair": 0, "talk": 0, "meter": 1}
    click(r, "btn_ch")
    assert json.loads((r.spool / "voice_input.json").read_text())["meter"] == 0


def test_clicking_a_row_sets_the_channel(tmp_path):
    r = mic(tmp_path)
    click(r, "btn_ch")
    L = r.T.layout(460, 220, True)
    assert r.T.click(20, L.list[2] + 16 * 2 + 2, L) == "channel"                     # third row = channel 27
    d = json.loads((r.spool / "voice_input.json").read_text())
    assert d["channel"] == 27 and d["meter"] == 1 and r.T.mic.channel == 27


def test_pair_and_talk_buttons_write_the_choice(tmp_path):
    r = mic(tmp_path)
    assert click(r, "btn_pair") == "pair" and click(r, "btn_talk") == "talk"
    assert json.loads((r.spool / "voice_input.json").read_text()) == {"channel": 1, "pair": 1, "talk": 1, "meter": 0}
    click(r, "btn_talk")
    assert json.loads((r.spool / "voice_input.json").read_text())["talk"] == 0


def test_a_click_is_not_flipped_back_by_the_next_read(tmp_path):
    r = mic(tmp_path)
    r.lua.execute("function reaper.time_precise() return 100 end")
    click(r, "btn_pair")
    (r.spool / "voice_levels.txt").write_text(LEVELS.format(ts=int(__import__("time").time())) + "# changed\n")
    r.T.read_levels()
    assert r.T.mic.pair == 1                                                            # the loop has not echoed it yet


def test_click_on_nothing_does_nothing(tmp_path):
    r = mic(tmp_path)
    assert r.T.click(5, 5, r.T.layout(460, 220, False)) is None
    assert not (r.spool / "voice_input.json").exists()


def test_mouse_edge_fires_one_click_per_press(tmp_path):
    r = mic(tmp_path)
    L = r.T.layout(460, 220, False)
    b = L.btn_pair
    r.lua.execute(f"gfx.w, gfx.h, gfx.mouse_x, gfx.mouse_y, gfx.mouse_cap = 460, 220, {b[1] + 3}, {b[2] + 3}, 1")
    r.T.poll_mouse()
    r.T.poll_mouse()                                                                    # still held: no second click
    assert r.T.mic.pair == 1
    r.lua.execute("gfx.mouse_cap = 0")
    r.T.poll_mouse()
    assert r.T.mic.pair == 1


def test_the_mic_bar_uses_no_blocking_call(tmp_path):
    r = mic(tmp_path)
    r.lua.execute("io.popen = function() error('blocks') end; os.execute = function() error('blocks') end")
    click(r, "btn_ch")
    r.T.poll_mouse()
