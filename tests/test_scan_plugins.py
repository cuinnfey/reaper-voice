"""The first-run plugin scan on a fake REAPER resource folder. Reads only; writes only into the folder it is given."""
import tomllib

from reaper_voice.matching.fx import Catalog, category_default, parse_entry
from reaper_voice.setup import scan_plugins as sp

VST = """[vstcache]
FabFilter_Pro_Q_3.vst3=00AA,111{AB},Pro-Q 3 (FabFilter)
FabFilter_Pro_Q_3.vst=00AA,222,FabFilter Pro-Q 3 (FabFilter)
Gatelab.vst3=00AA,333{CD},Gatelab (Wavesfactory)
Some_Synth.vst3=00AA,444{EF},Some Synth (X)!!!VSTi
WaveShell1_VST3_13.0.vst3<555=00AA,555{56535458},H-EQ Stereo (Waves)
"""
AU = "[auplugins]\nFabFilter: Pro-L 2=<!inst>\nApple: AUSynth=<inst>\n"
RECENT = """[Recent]
Nb=3
Type0=3
Name0=/Applications/REAPER.app/Contents/Plugins/FX/reacomp.vst.dylib<1919247213
Type1=3
Name1=/Library/Audio/Plug-Ins/VST3/Gatelab.vst3<333{CD}
Type2=3
Name2=/Library/Audio/Plug-Ins/VST3/WaveShell1-VST3 13.0.vst3<555{56535458}
"""


def rig(tmp_path):
    res = tmp_path / "res"
    res.mkdir(exist_ok=True)
    (res / "reaper-vstplugins_arm64.ini").write_text(VST)
    (res / "reaper-auplugins_arm64.ini").write_text(AU)
    (res / "reaper-recentfx.ini").write_text(RECENT)
    return res


def test_scan_prefers_recent_then_known_good_and_skips_instruments(tmp_path):
    entries, by_id = sp.read_caches(rig(tmp_path))
    assert not any("Synth" in e.base for e in entries)
    chosen = sp.choose(entries, sp.recent_entries(rig(tmp_path), by_id, entries))
    assert chosen["gate"] == ["Gatelab"]                       # recent, found by its id
    assert chosen["eq"] == ["H-EQ", "Pro-Q 3"]                 # recent shell plugin first, then known-good
    assert chosen["limiter"] == ["Pro-L 2"] and chosen["compressor"] == []     # ReaComp is stock: left to category_stock


def test_scan_writes_files_that_resolve_and_keeps_hand_edited_ones(tmp_path):
    res, out = rig(tmp_path), tmp_path / "out"
    assert sp.main(["--resource", str(res), "--out", str(out)]) == 0
    d = tomllib.loads((out / "fx_defaults.toml").read_text())
    assert d["category_default"]["eq"] == ["H-EQ", "Pro-Q 3"]
    assert "Pro-Q 3" in tomllib.loads((out / "aliases.toml").read_text())["fx"]
    cat = Catalog([parse_entry("VST3: Pro-Q 3 (FabFilter)")])
    assert category_default("eq", cat) == "Pro-Q 3"               # the first name of the list that is installed
    (out / "fx_defaults.toml").write_text("[category_default]\neq = [\"Mine\"]\n")      # hand edited: no marker
    assert sp.main(["--resource", str(res), "--out", str(out)]) == 0
    assert "Mine" in (out / "fx_defaults.toml").read_text() and (out / "fx_defaults.toml.scanned").exists()
    assert not list(res.glob("*.scanned")) and (res / "reaper-recentfx.ini").read_text() == RECENT


def test_scan_without_cache_says_so(tmp_path, capsys):
    assert sp.main(["--resource", str(tmp_path)]) == 1 and "No plugin cache" in capsys.readouterr().out
