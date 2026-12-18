"""The REAPER half of install.sh: copy the Lua scripts, register the actions, add the startup line, and undo exactly that.

    python -m reaper_voice.setup.install_reaper install   [--resource DIR]
    python -m reaper_voice.setup.install_reaper uninstall [--resource DIR] [--yes]

Resource folder: --resource, else env REAPER_RESOURCE_PATH, else ~/Library/Application Support/REAPER.
Everything it adds is listed in <user dir>/install_manifest.json; uninstall removes only what is listed there.

Rules:
- reaper-kb.ini is edited only when REAPER is not running (REAPER rewrites it on exit). If it is running, the 3 clicks are printed.
- Scripts/__startup.lua is never overwritten: one marked line is appended, and only that line is removed again.
- A script that differs from the repo's copy is first saved as <name>.bak-<time>.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..config import user_dir
from ..reaper_bridge.install import FILES, SRC

MARK = "-- reaper-voice-bridge"
SPOOL_NAME = "reaper_voice_spool"
ACTIONS = tuple(n for n in FILES if n != "reaper_voice_bridge_core.lua")      # the core is loaded by the loader, never run as an action


def resource_path(arg: str | None = None) -> Path:
    return Path(arg or os.environ.get("REAPER_RESOURCE_PATH") or "~/Library/Application Support/REAPER").expanduser()


def reaper_running() -> bool:
    forced = os.environ.get("REAPER_VOICE_REAPER_RUNNING")        # tests and odd setups: 0 or 1
    if forced is not None:
        return forced == "1"
    return subprocess.run(["pgrep", "-ix", "REAPER"], capture_output=True).returncode == 0


def action_id(name: str) -> str:
    """A stable command id for a script: 'RS' + 40 hex, the shape REAPER writes itself."""
    return "RS" + hashlib.sha1(f"reaper-voice:{name}".encode()).hexdigest()


def scr_line(name: str) -> str:
    return f'SCR 4 0 {action_id(name)} "Custom: {name}" {name}'


def startup_line(kb: Path | None = None) -> str:
    cmd = f'reaper.NamedCommandLookup("_{_registered_id(kb, "reaper_voice_bridge.lua")}")'
    return f"do local id = {cmd} if id ~= 0 then reaper.Main_OnCommand(id, 0) end end {MARK}"


def manifest_path() -> Path:
    return user_dir() / "install_manifest.json"


def load_manifest() -> dict:
    try:
        return json.loads(manifest_path().read_text())
    except (OSError, ValueError):
        return {}


def _backup(path: Path) -> Path:
    bak = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, bak)
    return bak


def _registered(kb: Path, name: str) -> bool:
    if not kb.exists():
        return False
    for line in kb.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.rstrip()
        if line.startswith("SCR ") and (line.endswith(" " + name) or line.endswith("/" + name)):
            return True
    return False


def _registered_id(kb: Path | None, name: str) -> str:
    """The command id REAPER already has for this script (the user may have registered it by hand), else ours."""
    if kb and kb.exists():
        for line in kb.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.rstrip().split(" ", 4)
            if len(parts) == 5 and parts[0] == "SCR" and (parts[4].endswith(" " + name) or parts[4].endswith("/" + name)):
                return parts[3]
    return action_id(name)


def install(res: Path, repo: Path, running: bool) -> list[str]:
    said: list[str] = []
    scripts = res / "Scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    mf = load_manifest()
    mf.update(resource=str(res), repo=str(repo))
    mf.setdefault("scripts", [])
    for name in FILES:                                             # 1. scripts
        new, old = SRC / name, scripts / name
        if old.exists() and old.read_bytes() == new.read_bytes():
            said.append(f"{name}: already up to date")
        else:
            if old.exists():
                said.append(f"{name}: old file kept as {_backup(old).name}")
            shutil.copy2(new, old)
            said.append(f"{name}: installed")
        if name not in mf["scripts"]:
            mf["scripts"].append(name)
    (scripts / SPOOL_NAME).mkdir(exist_ok=True)
    os.chmod(scripts / SPOOL_NAME, 0o700)
    user_dir().mkdir(parents=True, exist_ok=True)
    (user_dir() / "repo_path").write_text(str(repo) + "\n")         # the toggle script starts the voice loop from here
    said.append(f"{user_dir() / 'repo_path'}: {repo}")

    kb = res / "reaper-kb.ini"                                      # 2. actions
    missing = [n for n in ACTIONS if not _registered(kb, n)]
    if not missing:
        said.append("actions: already registered")
    elif running:
        said.append("REAPER is running, so its action list was not touched. Register the actions by hand (3 clicks):")
        said.append(f"  Actions > Show action list... > New action... > Load ReaScript... > pick each file in {scripts}: "
                    + ", ".join(missing))
        said.append("  Then run reaper_voice_bridge.lua once. Or quit REAPER and run ./install.sh again: it registers them itself.")
    else:
        text = kb.read_text(encoding="utf-8", errors="replace") if kb.exists() else ""
        if kb.exists():
            said.append(f"reaper-kb.ini: backup {_backup(kb).name}")
        with open(kb, "a", encoding="utf-8") as f:
            if text and not text.endswith("\n"):
                f.write("\n")
            for n in missing:
                f.write(scr_line(n) + "\n")
        mf["kb_lines"] = sorted(set(mf.get("kb_lines", [])) | {scr_line(n) for n in missing})
        said.append("actions registered: " + ", ".join(missing))

    su = scripts / "__startup.lua"                                  # 3. autostart, only once the action exists
    if su.exists() and MARK in su.read_text():
        said.append("__startup.lua: bridge line already there")
    elif _registered(kb, "reaper_voice_bridge.lua"):
        created = not su.exists()
        text = su.read_text() if su.exists() else ""
        with open(su, "a", encoding="utf-8") as f:
            f.write(("\n" if text and not text.endswith("\n") else "") + startup_line(kb) + "\n")
        mf["startup"] = {"file": str(su), "created": created}
        said.append("__startup.lua: one line appended" + (" (new file)" if created else " (existing file kept)"))
    else:
        said.append("__startup.lua: not touched yet (the bridge action is not registered). Run ./install.sh again after step 2.")
    manifest_path().write_text(json.dumps(mf, indent=1))
    return said


def plan_uninstall(res: Path) -> list[str]:
    mf = load_manifest()
    out = []
    for n in mf.get("scripts", []):
        if (res / "Scripts" / n).exists():
            out.append(f"delete {res / 'Scripts' / n}")
    for line in mf.get("kb_lines", []):
        out.append(f"remove from reaper-kb.ini: {line}")
    if mf.get("startup"):
        note = " (file was created by install: deleted if nothing else is in it)" if mf["startup"]["created"] else ""
        out.append(f"remove the marked line from {mf['startup']['file']}{note}")
    for p in (user_dir() / "repo_path", manifest_path()):
        if p.exists():
            out.append(f"delete {p}")
    return out


def uninstall(res: Path, running: bool) -> list[str]:
    mf = load_manifest()
    said = []
    for n in mf.get("scripts", []):
        p = res / "Scripts" / n
        if p.exists():
            p.unlink()
            said.append(f"deleted {p}")
    kb = res / "reaper-kb.ini"
    if mf.get("kb_lines"):
        if running:
            said.append("REAPER is running: its action list was not touched. Quit REAPER and run uninstall again, "
                        "or delete the 'reaper_voice_*' actions in the action list.")
        elif kb.exists():
            _backup(kb)
            keep = [x for x in kb.read_text(encoding="utf-8", errors="replace").splitlines() if x not in mf["kb_lines"]]
            kb.write_text("\n".join(keep) + "\n", encoding="utf-8")
            said.append(f"removed {len(mf['kb_lines'])} line(s) from reaper-kb.ini")
    st = mf.get("startup")
    if st and Path(st["file"]).exists():
        p = Path(st["file"])
        keep = [x for x in p.read_text().splitlines() if MARK not in x]
        if st["created"] and not "".join(keep).strip():
            p.unlink()
            said.append(f"deleted {p}")
        else:
            p.write_text("\n".join(keep) + ("\n" if keep else ""))
            said.append(f"removed the bridge line from {p}")
    for p in (user_dir() / "repo_path", manifest_path()):
        p.unlink(missing_ok=True)
    return said


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["install", "uninstall"])
    ap.add_argument("--resource", default=None)
    ap.add_argument("--yes", action="store_true", help="uninstall without asking")
    a = ap.parse_args(argv)
    res = resource_path(a.resource)
    if a.action == "install":
        if not res.is_dir():
            print(f"REAPER resource folder not found: {res}. Start REAPER once, or set REAPER_RESOURCE_PATH.")
            return 1
        print("\n".join(install(res, SRC.parent, reaper_running())))
        return 0
    todo = plan_uninstall(res)
    if not todo:
        print("Nothing installed by install.sh was found.")
        return 0
    print("This will:\n  " + "\n  ".join(todo))
    if not a.yes and input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return 1
    print("\n".join(uninstall(res, reaper_running())))
    print("Left alone: your data in", user_dir(), "and the .bak-* copies the installer made.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
