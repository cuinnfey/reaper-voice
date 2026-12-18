"""Install the REAPER bridge files and say whether the running script picked them up.

    .venv/bin/python -m reaper_voice.reaper_bridge.install            # copy, then wait for the new version
    .venv/bin/python -m reaper_voice.reaper_bridge.install --check    # copy nothing, only report

Two files go into REAPER's Scripts folder: reaper_voice_bridge.lua (the loader, the one registered as the action) and
reaper_voice_bridge_core.lua (the bridge itself). A changed file is first copied to <name>.bak-<time>. A running loader
loads a new core within 2 seconds. The old single-file bridge (before loader version 1) cannot: the report says so.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

from . import protocol
from .spool import SpoolClient, default_spool_dir, outdated_help

FILES = ("reaper_voice_bridge.lua", "reaper_voice_bridge_core.lua", "reaper_voice_toggle.lua", "reaper_voice_hud.lua",
         "reaper_voice_talk.lua")
SRC = Path(__file__).resolve().parents[3] / "reaper_side"


def install(scripts: Path, src: Path = SRC, now=time.strftime) -> list[str]:
    """Copy changed files into `scripts`, keeping the old one as .bak-<time>. Returns what was done."""
    done = []
    scripts.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        new, old = src / name, scripts / name
        if old.exists() and old.read_bytes() == new.read_bytes():
            done.append(f"{name}: already up to date")
            continue
        if old.exists():
            bak = scripts / f"{name}.bak-{now('%Y%m%d-%H%M%S')}"
            shutil.copy2(old, bak)
            done.append(f"{name}: old file kept as {bak.name}")
        shutil.copy2(new, old)
        done.append(f"{name}: installed")
    return done


def status(client: SpoolClient) -> tuple[str, str]:
    """(code, message). code: ok | outdated_old | outdated_loader | offline."""
    if not client.alive():
        return "offline", ("The bridge is not running. In REAPER run the action 'Script: reaper_voice_bridge.lua' (also shown as "
                           "'Custom: reaper_voice_bridge.lua'). If REAPER is open and nothing happens, quit it completely (Cmd+Q), "
                           "start it again and run the action once.")
    b = client.bridge_info()
    if b.get("version") == protocol.EXPECTED_BRIDGE_VERSION:
        return "ok", f"The bridge is running {b['version']} (loader {b.get('loader', {}).get('loader', 'none')}). Nothing more to do."
    if b.get("loader") and protocol.version_tuple(b.get("version")) >= protocol.version_tuple(protocol.MIN_BRIDGE_VERSION):
        return "ok_older", (f"The bridge is running {b['version']} (loader {b['loader'].get('loader')}). It works with this app; "
                            f"{protocol.EXPECTED_BRIDGE_VERSION} adds the newest ops. Run install (without --check) to load it.")
    return ("outdated_loader" if b.get("loader") else "outdated_old"), outdated_help(b.get("version"), bool(b.get("loader")))


def main(argv=None, client: SpoolClient | None = None, wait_s: float = 8.0, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="copy nothing, only report")
    ap.add_argument("--scripts", default=None, help="REAPER Scripts folder (default: next to the spool folder)")
    a = ap.parse_args(argv)
    client = client or SpoolClient()
    scripts = Path(a.scripts) if a.scripts else (client.dir.parent if client.dir.name == "reaper_voice_spool" else default_spool_dir().parent)
    if not a.check:
        for line in install(scripts):
            print(line)
        print(f"Scripts folder: {scripts}")
    code, msg = status(client)
    waited = 0.0
    while not a.check and code in ("outdated_loader", "ok_older") and waited < wait_s:     # a running loader should swap within 2 s
        sleep(0.5)
        waited += 0.5
        code, msg = status(client)
    if not a.check and code in ("outdated_loader", "ok_older"):
        msg = ("The loader did not pick up the new core file in " f"{wait_s:g} s. Look at {client.dir / 'bridge.log'} (a core file that does not "
               "compile is kept out and logged). Last 5 lines: " + " | ".join(_tail(client.dir / "bridge.log", 5)))
    print(msg)
    return 0 if code in ("ok", "ok_older") and not (not a.check and code == "ok_older") else 1


def _tail(path: Path, n: int) -> list[str]:
    try:
        return path.read_text().splitlines()[-n:]
    except OSError:
        return []


if __name__ == "__main__":
    sys.exit(main())
