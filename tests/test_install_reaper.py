"""The REAPER half of install.sh on a fake resource folder. Never touches the real REAPER or ~/.reaper_voice."""
from reaper_voice.setup import install_reaper as ir

KB = 'SCR 4 0 RSabc "Custom: other.lua" other.lua\nKEY 1 2 _RSabc 0\n'


def rig(tmp_path, monkeypatch):
    res = tmp_path / "REAPER"
    (res / "Scripts").mkdir(parents=True)
    (res / "reaper-kb.ini").write_text(KB)
    monkeypatch.setenv("REAPER_VOICE_HOME", str(tmp_path / "home"))
    return res


def test_install_when_reaper_is_closed_registers_actions_and_one_startup_line(tmp_path, monkeypatch):
    res = rig(tmp_path, monkeypatch)
    (res / "Scripts" / "__startup.lua").write_text("-- mine\nprint('hi')")           # no trailing newline, must survive
    ir.install(res, tmp_path / "repo", running=False)
    kb = (res / "reaper-kb.ini").read_text()
    assert kb.startswith(KB) and kb.count("SCR 4 0 RS") == 1 + len(ir.ACTIONS)
    assert (res / "Scripts" / "reaper_voice_toggle.lua").exists()
    su = (res / "Scripts" / "__startup.lua").read_text()
    assert su.startswith("-- mine\nprint('hi')\n") and su.count(ir.MARK) == 1
    assert (tmp_path / "home" / "repo_path").read_text().strip() == str(tmp_path / "repo")
    before = (kb, su)
    ir.install(res, tmp_path / "repo", running=False)                                # again: nothing doubles
    assert ((res / "reaper-kb.ini").read_text(), (res / "Scripts" / "__startup.lua").read_text()) == before


def test_install_while_reaper_runs_leaves_the_action_list_alone_and_says_how(tmp_path, monkeypatch):
    res = rig(tmp_path, monkeypatch)
    said = "\n".join(ir.install(res, tmp_path / "repo", running=True))
    assert (res / "reaper-kb.ini").read_text() == KB and not (res / "Scripts" / "__startup.lua").exists()
    assert "reaper_voice_bridge_core.lua," not in said and "Load ReaScript" in said and (res / "Scripts" / "reaper_voice_bridge_core.lua").exists()


def test_uninstall_removes_only_what_install_added(tmp_path, monkeypatch):
    res = rig(tmp_path, monkeypatch)
    (res / "Scripts" / "__startup.lua").write_text("-- mine\n")
    ir.install(res, tmp_path / "repo", running=False)
    assert "delete" in "\n".join(ir.plan_uninstall(res))
    ir.uninstall(res, running=False)
    assert (res / "reaper-kb.ini").read_text() == KB
    assert (res / "Scripts" / "__startup.lua").read_text() == "-- mine\n"
    assert not (res / "Scripts" / "reaper_voice_bridge.lua").exists() and not (tmp_path / "home" / "repo_path").exists()


def test_uninstall_deletes_a_startup_file_that_install_created(tmp_path, monkeypatch):
    res = rig(tmp_path, monkeypatch)
    ir.install(res, tmp_path / "repo", running=False)
    ir.uninstall(res, running=False)
    assert not (res / "Scripts" / "__startup.lua").exists()


def test_startup_line_uses_the_id_the_user_already_has(tmp_path, monkeypatch):
    res = rig(tmp_path, monkeypatch)
    (res / "reaper-kb.ini").write_text(KB + 'SCR 4 0 RSmine "Custom: reaper_voice_bridge.lua" reaper_voice_bridge.lua\n')
    ir.install(res, tmp_path / "repo", running=True)
    assert '"_RSmine"' in (res / "Scripts" / "__startup.lua").read_text()
