# REAPER side: reaper_voice_bridge.lua

A persistent ReaScript. It polls a spool folder for JSON commands from the Python app, runs each one inside REAPER, and writes a JSON reply. It runs only named ops. It never runs strings it was sent.

Version 0.3.0-batch2a adds ops for volume under automation (`track_volume_mode`, `shift_volume`), `stereo_fix`, `make_bus`, preset browsing (`preset_info`, `preset_scan`, `preset_step`, `fx_snapshot`, `fx_restore`), render (`render_get`, `render_set`, `render_run`), `list_actions` and a probe (`probe_fader`). `render_set`, `render_run` and `probe_fader` run without an undo block; every other write is one undo step.

Needs REAPER 6 or newer (the script uses Lua 5.3 features: integer bit operations and `utf8`).

## Install (macOS)

1. In REAPER: **Options > Show REAPER resource path in Finder**. Open the `Scripts` folder.
2. Copy `reaper_voice_bridge.lua` into that `Scripts` folder.
3. **Actions > Show action list...** > **New action... > Load ReaScript...** > pick the copied file. It is now listed as `Script: reaper_voice_bridge.lua`.
4. Select it and press **Run**. Nothing pops up. Check that this file now exists and its number changes twice a second:
   `~/Library/Application Support/REAPER/Scripts/reaper_voice_spool/heartbeat`
5. Lock the spool folder to your user:
   `chmod 700 "$HOME/Library/Application Support/REAPER/Scripts/reaper_voice_spool"`
6. Run the Python app: `reaper-voice --no-llm` (text REPL, live REAPER). It exits with "REAPER bridge is not running" if step 4 did not work.

Running the same action again restarts the bridge (since 0.1.1; before, it switched the bridge off). To stop it, quit REAPER, or in the action list run **ReaScript: Close all running reascripts** (name from memory, not checked). It deletes `heartbeat` when it ends. Errors and the op that caused them go to `reaper_voice_spool/bridge.log`.

Start at launch: run the action by hand each session, or register it with the SWS extension (`SWS/S&M: Set global startup action`). A `Scripts/__startup.lua` file is another route some REAPER versions support. `install.sh` uses the action-lookup route in `__startup.lua`.

## Where the spool folder is

Default: `<REAPER resource path>/Scripts/reaper_voice_spool`.

To use another folder:
- Lua side: put the folder path on the first line of a file named `spool_dir.txt` next to the script.
- Python side: set `REAPER_VOICE_SPOOL_DIR` to the same path.

## Folder contents

| Path | Written by | Meaning |
|---|---|---|
| `in/<ts>-<id>.json` | Python | One request: `{id, op, args, undo_label, ts}`. Written as `.tmp` then renamed. |
| `out/<id>.json` | Lua | Reply: `{id, ok, result}` or `{id, ok:false, error:{code, message}}`. |
| `state.json` | Lua | `{ts, state}`. Same shape as `MockReaperClient.get_state()`. Rewritten after every write and about once a second. |
| `heartbeat` | Lua | Unix time, every 0.5 s. Python treats the bridge as offline if it is older than 3 s. |

Rules the script follows:
- A request is deleted before it runs, so it runs at most once.
- A request whose `ts` is older than 15 s is answered `timeout` and not run.
- Every write op is one undo step, named by `undo_label` (for example `Voice: mute Keys`). `undo` and `redo` are not wrapped.
- Recorded media files are never deleted. Only items.
- `save_as` and `save_template` never overwrite (`overwrite: true` is needed for templates).
- Action ids are looked up by name at run time. If a name is missing the op answers `refused`, and `state.json` lists it under `bridge.unresolved_actions`.

## Tests

The Lua file is run under Lua 5.4 with `lupa` against a fake REAPER API (`tests/fake_reaper.lua`):

    .venv/bin/pip install lupa      # inside the project venv, not system-wide
    .venv/bin/python -m pytest -q

Without `lupa` those tests are skipped. They cannot show how real REAPER behaves.

`API_CALLS.md` lists every ReaScript function the script calls, with the signature from the official docs and notes on what the docs do not say.
