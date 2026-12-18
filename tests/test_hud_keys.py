"""The HUD window runs the talk action itself when the talk shortcut is pressed, so the user never has to click the arrange view."""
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
