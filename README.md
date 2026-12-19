# reaper-voice

Talk to REAPER. Hold a key, say "mute the snare" or "add a compressor to the bass", let go. It runs on your Mac. Nothing goes to the internet.

**All rights reserved.** There is no license file. You may not copy, change or share this code unless the owner says so in writing.

## How it works

```
mic -> Whisper (speech to text) -> fast rules, or a small local LLM (Ollama) -> tools -> ReaScript bridge in REAPER
```

- Common words ("play", "stop", "undo", "mute kick") skip the LLM and run at once.
- Anything else goes to a small model through Ollama. It picks one of the tools below.
- The tools talk to REAPER through a Lua script (the bridge) that runs inside REAPER. It only runs named operations. It never runs text it was sent.
- Every change is one undo step, named `Voice: ...`.

## What you need

- A Mac with Apple Silicon (M1 or newer). Intel Macs are not supported: the speech model uses MLX.
- REAPER 7.
- About 3 GB free disk for the models (speech model plus the Ollama model) and about 1.5 GB for the Python packages.
- [Ollama](https://ollama.com/download), installed. You do not have to start it: with `llm_backend = "auto"` (the default) voice control uses a running Ollama on 11434 if it has the model, else starts your installed Ollama itself on port 11435 with your own `~/.ollama/models` (no second copy of the model) and stops it when voice control ends. If neither works it uses the slower built-in MLX model.
- Python 3.13. `install.sh` installs it with Homebrew if you have Homebrew. Otherwise get it at [python.org](https://www.python.org/downloads/macos/). Python 3.14 and newer do not work yet (no `onnxruntime` wheels).

## Install

```
git clone <this repo> reaper-voice
cd reaper-voice
./install.sh
```

`install.sh` is safe to run again. A second run upgrades. It does these steps:

1. Checks the Mac, finds or installs Python 3.13, makes `.venv` in the repo.
2. `pip install -e ".[audio,dev]"`.
3. Checks Ollama and pulls the model named in `config.toml` (`llm_model`).
4. Copies the Lua scripts into REAPER's `Scripts` folder. A changed old copy is kept as `<name>.bak-<time>`.
5. Adds the scripts to REAPER's action list. It edits `reaper-kb.ini` only if REAPER is closed. If REAPER is open, it prints the 3 clicks instead (Actions > Show action list > New action > Load ReaScript).
6. Adds one line to `Scripts/__startup.lua` so the bridge starts with REAPER. An existing `__startup.lua` is never overwritten. The line is marked `-- reaper-voice-bridge`.
7. Scans your plugins (see below) and writes your own names and defaults to `~/.reaper_voice`.
8. Runs the tests (`pytest -q -m "not llm and not stt"`).

Options: `--no-pip --no-ollama --no-scan --no-selftest`. Env: `REAPER_RESOURCE_PATH` (if REAPER's resource folder is not the default), `REAPER_VOICE_HOME` (your data folder, default `~/.reaper_voice`).

To use the ReaPack route for the Lua scripts only, see the ReaPack section. The Python side always needs `install.sh`.

## Install for non-developers (Mac app)

For Apple Silicon Macs (M1 or newer), macOS 13 or newer. No Python, no Terminal, and you do not need to install Ollama:
the app carries its own copy and starts it only while voice control is on. If you already run Ollama and it has
`qwen2.5:3b-instruct`, the app uses yours instead and downloads nothing. If `~/.ollama/models` already holds the model (from `ollama pull`), the app's own Ollama reads that folder, so setup downloads nothing and no second copy is made.

1. Download `REAPER-Voice-<version>-arm64.dmg` from the [releases page](https://github.com/cuinnfey/reaper-voice/releases).
2. Open the .dmg and drag **REAPER Voice** onto **Applications**. Do not open it from the .dmg or from Downloads:
   macOS then runs it from a temporary copy, and setup stops and asks you to move it first.
3. Open **REAPER Voice** from Applications. macOS shows **"REAPER Voice" Not Opened. Apple could not verify "REAPER Voice"
   is free of malware...** with **Move to Trash** and **Done**, because the app is not signed by Apple. Do this once:
   1. Click **Done** (not "Move to Trash").
   2. Open **System Settings > Privacy & Security**.
   3. Scroll down to the message about "REAPER Voice" and click **Open Anyway**.
   4. Type your Mac password, then click **Open** again.
4. Quit REAPER first (so it can pick up the new actions). The setup window then copies the REAPER scripts, downloads the speech model (about 0.5 GB) and the language model (about 1.9 GB, through the app's own Ollama; it resumes if you quit), scans your plugins, and asks for microphone access. Click **Allow**.
5. When it says **Done**, do these 3 things in REAPER:
   1. Right-click a toolbar > **Customize toolbar...** > **Add...** and pick the action **Custom: reaper_voice_toggle.lua**.
   2. Actions > Show action list: give **Custom: reaper_voice_talk.lua** a key. That is your talk key.
   3. Click the new toolbar button. The first time, macOS asks for the microphone. Click **Allow**.

Later, open the app again to see the status, re-run setup, open the logs, or uninstall.
A box in the window, **Also download the fallback model**, adds a 2 GB in-process model. It is only used if the
app's Ollama cannot start; it is about 4 times slower.

If macOS ever says **"REAPER Voice" is damaged and can't be opened**, the download is broken: delete the app and
drag a fresh copy from the .dmg. (Builds before this fix could break their own signature by writing files into the app.)

Where the app keeps things: models in `~/.reaper_voice/models` (Ollama's in `~/.reaper_voice/models/ollama`),
logs in `~/.reaper_voice/logs` (the app's Ollama writes `ollama.log`). It never writes inside the app. Its Ollama
listens only on `127.0.0.1:11435`, so it does not clash with an Ollama you run yourself on 11434. Third-party
licenses: `REAPER Voice.app/Contents/Resources/ThirdPartyNotices` and `THIRD_PARTY_NOTICES.md`.

The app is built by `./build_app.sh` (needs `uv` and the Xcode command line tools). It downloads the pinned official
Ollama release and checks its checksum. It is ad-hoc signed only, not notarized. The build stops unless
`codesign --verify --deep --strict` passes on the app and on the app inside the .dmg. The dmg window (icon, background with an arrow, fixed layout) is written by `dmgbuild` from `packaging/dmg_settings.py`;
the app icon is drawn by `packaging/make_art.py`. No Finder or AppleScript is used. `./clean.sh` lists and removes old build leftovers
(asks first; `--yes` skips the question). The logs in `~/.reaper_voice/logs` rotate at about 5 MB (one old copy is kept). Test a copy of the built app
(`ditto`), never `dist/` itself. A Developer ID signature and notarization can be added later and would remove the "Open Anyway" step.

## First use

Three things are left for you to do by hand:

1. **Toolbar button.** In REAPER: right-click a toolbar > Customize toolbar > Add... > pick `Custom: reaper_voice_toggle.lua`. Click it to start voice control. It lights up while voice runs. A small window (the HUD) shows what it heard and what it did.
2. **Talk shortcut.** Actions > Show action list > pick `Custom: reaper_voice_talk.lua` > Add shortcut. Press it once to start listening and again to send. REAPER handles the key, so macOS needs no extra permission for it.
3. **Microphone.** The first time you talk, macOS may ask if REAPER (or your terminal, if you start it from there) may use the microphone. Allow it. If it does not ask, check System Settings > Privacy & Security > Microphone.

If you prefer to run it from Terminal: `.venv/bin/python -m reaper_voice.main --voice` (hold right Option to talk; this needs the Input Monitoring permission for your terminal), or `--ptt enter` (Enter to start, Enter to stop).

## Using a UA Apollo

**The microphone follows REAPER.** Voice control opens the same audio device as REAPER (Preferences > Audio > Device). It asks the bridge (`reaper.GetAudioDeviceInfo`), and if REAPER has the device closed or the bridge is down it reads `coreaudioindevnew` from `reaper.ini` (read only). It matches REAPER's name to the Core Audio input, and when you change the device in REAPER it opens the new one within about 2 seconds. Nothing to set. `input_device` in `config.toml` is only an override: `""` or `"reaper"` follows REAPER (the default), `"default"` is the macOS default input, anything else is a part of a device name (for example `"MacBook"`) that is used whatever REAPER does.

**The channel picker.** Open the HUD window (action `reaper_voice_hud.lua`). The bar at the bottom shows the device, its rate and the channel. Click **Channels** to open the list: every input channel with its Console name (`1 MIC/LINE/HIZ 1`, `27 TALKBACK 1`) and a live level. Click a row to use that channel. The choice is saved in `~/.reaper_voice/config.toml` (`input_channel`). **Mono / Pair** switches between one channel and the channel plus the next one (mixed to mono, `input_channels`). **TALK button** turns on the Apollo TALK button as push-to-talk (see below) for a loop that REAPER's toolbar started; it is saved as `talk_button`. While the list is open the loop opens all channels of the device to meter them (a few % CPU); closing the list goes back to the one channel. `Cmd+/` still works with the window in front.

You can still set things by hand. Find the channel with `.venv/bin/python -m reaper_voice.main --list-inputs` (every input device, then a 5 s peak meter per channel) and edit `~/.reaper_voice/config.toml`:

```toml
input_channel = 1                  # 1-based. Use input_channels = 2 for a pair (mixed to mono)
talk_button = false                # true = the Apollo TALK button is push-to-talk
# input_device = "Universal Audio" # only to override REAPER's device
```

It opens the device at the rate the Apollo already runs (44.1, 48, 88.2, 96 or 192 kHz) and never changes it. It reads the audio and resamples to 16 kHz. Core Audio lets several apps read an input at once, so REAPER can have the Apollo open at the same time. Errors name the device and the channel.

**Apollo TALK button as push-to-talk.** UA documents no way to read the TALK button from the computer. What it does document: the talkback mic is a Core Audio input (`TALKBACK 1` and `TALKBACK 2`, the same mono signal), and it carries sound only while TALK is on ([Talkback](https://help.uaudio.com/hc/en-us/articles/26489966354836-Talkback)). So sound on that channel means TALK is on. Start with:

```
.venv/bin/python -m reaper_voice.main --voice --ptt talkback
```

1. Connect the Apollo and open UAD Console. Nothing else to route: the driver already offers `TALKBACK 1/2` as inputs. (Thunderbolt models can change those channels in Console Settings > I/O Matrix.)
2. Apollo x4 (desktop): press the hardware MONITOR button so it is in monitor mode, then press TALK. On a rack x8p: set the FCN button to TALKBACK in Console Settings > Hardware, then press FCN. With both units, the desktop unit is the talkback unit.
3. Press TALK and speak. A quick press latches it on, holding it for more than 0.5 s makes it momentary. The clip ends 0.6 s after you stop (or let go).

Optional lines (`config.toml` defaults shown): `talkback_channel = 0` (0 finds the channel named TALKBACK), `talkback_attack_ms = 150`, `talkback_release_ms = 600`, `talkback_open_db = -50.0`. Console's DIM turns on by itself while TALK is on. This mode uses the talkback mic as the voice input, so it replaces the normal mic channel. From the toolbar, switch it on with the **TALK button** switch in the HUD window; the REAPER talk shortcut keeps working as well. A footswitch or MIDI pad still works with `ptt_midi_*`.

Checked on a real Apollo: the device and its 64 channel names are read, `--list-inputs` meters them, and one channel opens alone while REAPER is running. Not checked: pressing TALK (not done on the owner's hardware), 44.1/88.2/96/192 kHz on the device (the unit was at 48 kHz; those rates are tested as resampling only), and a full talkback run into REAPER.

## Things you can say

- "play", "stop", "record", "undo", "redo", "save"
- "mute the snare", "solo the bass", "arm the kick"
- "turn the vocal down 2 dB", "bass plus 1.5", "pan the guitar left"
- "add a compressor to the bass", "add pro q to the vocal", "high pass the guitar at 100"
- "add a reverb send on the snare", "make a reverb bus from the snares"
- "save as a template", "save with today's date"
- "loop the chorus", "go to marker verse two", "add a marker called bridge"
- "tighten the doubles", "level the vocal", "take the breaths down"
- Plugin settings (any plugin, one verb set): "turn the low mid gain up 3 dB on the kick tracks", "a bit more attack", "set the ratio to 4 on the snare", "reset the threshold", "show the eq on the kick", "close all plugin windows", "show the mixer". Parameter names come from `data/fx_params.toml`; only H-EQ is checked against a real plugin, the others are looked up by name at run time.
- Remove and delete (always asks): "remove the h-eq from the kick tracks", "delete the junk track"
- Inputs and recording: "put kick in on input 3", "monitor the guitar", "punch in", "loop record", "turn pre-roll on", "next take", "make a region called verse from bar 9 to bar 17", "set the tempo to 92", "put the vocals in read"
- Items and mix: "nudge the snare 10 ms late", "add 20 ms fades", "master down 1 dB", "make a headphone mix for the drummer from the drums", "new project from the tracking template", "freeze the vocals", "is anything clipping"

Track names are matched by sound and by role: "snare" finds `Snare Top`, "the guitars" finds the guitar group.

## Tools

The LLM can call these. Each is a named operation, not free text.

| Group | Tools |
|---|---|
| Core | `transport_control` `set_track_state` `set_track_volume_db` `adjust_volume_db` `set_track_pan` `manage_marker` `edit_action` `get_project_summary` `add_fx` `add_eq_band` `set_fx_param` `record_arm` `record_control` `delete_last_recording` `set_metronome` `save_project_template` `save_project_as` `plan_fx_copy` `organize_tracks` `select_tracks` `list_tracks` |
| Session | `get_info` `where_is_input` `set_send` `fx_enable` `set_fx_mix` `set_loop` `goto` `create_track` `rename_track` `color_track` `clear_states` `set_track_phase_width` `setup_sidechain` |
| Buses, presets, render | `make_fx_bus` `make_mono` `browse_presets` `render_audio` `render_setup` |
| Audio analysis | `level_items` `fix_breaths` `find_resonances` `align_doubles` `align_mics` |
| MIDI and timing | `edit_midi_velocity` `edit_midi_timing` `quantize_audio` |
| Plugin settings, remove | `plugin_setting` (replaces `set_fx_param`, `fx_enable`, `set_fx_mix` for the model) `remove` |
| Studio | `set_input` `record_mode` `take_action` `set_tempo` `set_automation_mode` |
| Items, master, level checks | `edit_items` `master_control` `check_levels` |
| More session tools | `create_cue_mix` `use_template` `freeze_tracks` |

## Undo and confirm

- Every change is one REAPER undo step. Say "undo" or press Cmd+Z.
- Big changes ask first. A move of more than 6 dB, a change to more than 8 tracks, and bulk jobs (organise, copy FX between projects, render) are described, then wait for "yes" or "no". The question expires after 15 s (30 s for the long ones). Silence means no.
- Throwing away a take longer than 10 s (`stop_discard`) needs a yes.
- Recorded audio files are never deleted. Only items are removed, and undo brings them back.
- `save_as` and `save_template` never overwrite an existing file.
- Limits are in `config.toml` (`big_move_db`, `bulk_track_limit`, `confirm_timeout_s`).

## Your plugins

On install, and any time later:

```
.venv/bin/python -m reaper_voice.setup.scan_plugins
```

It reads REAPER's plugin caches and the list of recently used plugins. It never writes into REAPER's folder. It builds spoken names ("pro q", "one one seven six") and a go-to plugin for each of EQ, compressor, limiter, de-esser, gate, saturation, reverb, delay and pitch. Order of preference: plugins you used recently, then a known-good list (FabFilter, Waves, free third-party), then the stock Rea* plugin. Results go to `~/.reaper_voice/aliases.toml` and `~/.reaper_voice/fx_defaults.toml`.

If you edit those files, remove the first line (`# generated by ...`). The scan then writes `<name>.scanned` next to yours and leaves your file alone.

Load order: repo defaults (`data/`, `config.toml`) first, then your files in `~/.reaper_voice`, which win. Tables merge key by key. Lists in your file replace the repo's list. Set `fx_default_style = "stock"` in `~/.reaper_voice/config.toml` to always get the stock plugin.

## Where things are

| What | Where |
|---|---|
| Your data (aliases, defaults, config overrides, logs, presets, plans) | `~/.reaper_voice` (change with `REAPER_VOICE_HOME`) |
| Log of the voice loop | `~/.reaper_voice/logs/voice.log` |
| Lua scripts | REAPER's resource folder, `Scripts/` |
| Bridge spool folder | `Scripts/reaper_voice_spool/` |
| What `install.sh` added | `~/.reaper_voice/install_manifest.json` |

## Limits

- It cannot hear. It reads project state, not audio, except the tools that analyse files on disk (level, breaths, resonances, alignment). It does not know if something sounds good.
- The small local model gets confused by long or vague requests. Short commands work best.
- It does not edit FX parameters it cannot read by name. Parameters of plugins that do not expose them are not reachable.
- The scripts are unsigned and not in ReaPack's default repos.
- Apple Silicon and macOS only. Tested with REAPER 7.5x.
- Intel-only plugins (some Waves VST2 shells, iZotope Ozone 9) are avoided by default and need a spoken yes.
- Speech to text can mishear plugin names. Add your own spoken forms to `~/.reaper_voice/aliases.toml`.

## Uninstall

```
./install.sh --uninstall
```

It shows the list first and asks. It removes only what `install.sh` added: the Lua scripts, the `__startup.lua` line and the action-list lines. If REAPER is open it cannot edit the action list: quit REAPER and run it again. Your data in `~/.reaper_voice`, the `.venv` and the `.bak-*` copies stay. Delete them yourself if you want them gone.

## ReaPack

`index.xml` in this repo is a ReaPack index for the five Lua scripts. Add the raw URL of `index.xml` in REAPER under Extensions > ReaPack > Import repositories. This installs only the Lua side. The Python side (speech, LLM, tools) still needs `./install.sh`. The repo is public but has no license, so ReaPack users get the scripts on the terms in the first paragraph above.

## Privacy

Everything runs on your Mac. Audio is processed by Whisper on your machine. The LLM runs in your local Ollama. The only downloads are the models (from Hugging Face and Ollama) and Python packages. The last clip you spoke is kept as `~/.reaper_voice/logs/last_clip.wav` for debugging and is overwritten each time. Logs hold what it heard and what it did. Delete the folder `~/.reaper_voice/logs` any time.

## Tests

```
.venv/bin/python -m pytest -q -m "not llm and not stt"
```

Tests use a fake REAPER and a temporary data folder. They never touch your REAPER or `~/.reaper_voice`. Tests marked `llm` need Ollama running. Tests marked `stt` need the speech model downloaded.
