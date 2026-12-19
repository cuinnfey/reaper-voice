"""Settings from config.toml, overridden by env REAPER_VOICE_<KEY> and REAPER_DRY_RUN."""
from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """The repo's generic defaults (aliases.toml, fx_defaults.toml)."""
    return Path(os.environ.get("REAPER_VOICE_DATA", ROOT / "data"))


def user_dir() -> Path:
    """Everything that belongs to one person: own aliases and plugin defaults, config.toml overrides, logs, presets,
    plans, research. Never in git. Default ~/.reaper_voice, override with env REAPER_VOICE_HOME."""
    return Path(os.environ.get("REAPER_VOICE_HOME") or "~/.reaper_voice").expanduser()


def merge(base: dict, over: dict) -> dict:
    """Tables merge key by key, everything else (lists, numbers, strings) in `over` replaces the one in `base`."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_layered(name: str) -> dict:
    """repo data/<name>  <  <user dir>/<name>."""
    out = tomllib.loads((data_dir() / name).read_text())
    mine = user_dir() / name
    if mine.is_file():
        out = merge(out, tomllib.loads(mine.read_text()))
    return out


_LAYERED: dict = {}


def load_layered_cached(name: str) -> dict:
    """load_layered, re-read only when the repo file or the user's copy changed (the fast path reads these on every command)."""
    mine = user_dir() / name
    key = (name, str(mine), (data_dir() / name).stat().st_mtime_ns, mine.stat().st_mtime_ns if mine.is_file() else 0)
    hit = _LAYERED.get(name)
    if hit and hit[0] == key:
        return hit[1]
    out = load_layered(name)
    _LAYERED[name] = (key, out)
    return out


@dataclass
class Settings:
    dry_run: bool = False
    log_dir: str = ""                    # "" = <user dir>/logs
    log_level: str = "INFO"
    llm_backend: str = "auto"            # "auto" (running Ollama, else start the installed one, else MLX), "ollama" or "mlx"
    llm_model: str = "qwen2.5:3b-instruct"
    mlx_model: str = "mlx-community/Qwen2.5-3B-Instruct-4bit"   # Hub repo id or a folder; used when llm_backend = "mlx"
    ollama_host: str = "http://localhost:11434"
    llm_keep_alive: str = "30m"
    llm_backup_model: str = ""           # "" = off. e.g. "qwen2.5:7b-instruct": asked once, only when the main model called no tool or its call failed validation
    llm_backup_keep_alive: str = "1m"    # how long the backup model stays loaded after it answered (it shares RAM with REAPER)
    whisper_model: str = "mlx-community/whisper-small.en-mlx"
    whisper_language: str = "en"
    sample_rate: int = 16000
    max_record_s: float = 15
    input_device: str = ""               # "" or "reaper" = follow REAPER's audio device; "default" = macOS default input; or part of a device name
    talk_button: bool = False            # the Apollo TALK button is push-to-talk (talkback channel); set from the HUD window
    input_channel: int = 0               # 1-based first channel on a multi-channel interface (Apollo); 0 = channel 1
    input_channels: int = 1              # 2 = a stereo pair starting at input_channel, mixed to mono
    talkback_channel: int = 0            # --ptt talkback: 1-based channel with the talkback mic; 0 = find 'TALKBACK' by name
    talkback_attack_ms: int = 150        # sound must last this long to count as TALK pressed
    talkback_release_ms: int = 600       # silence must last this long to count as TALK released
    talkback_open_db: float = -50.0      # lowest level (dBFS) that counts as sound
    min_clip_s: float = 0.3              # shorter clips are a double fire or a tap: not sent to VAD
    vad_pad_ms: int = 150
    ptt_key: str = "right_option"
    ptt_midi_port: str = ""
    ptt_midi_note: int = -1
    ptt_midi_cc: int = -1
    confirm_timeout_s: float = 15
    safe_discard_seconds: float = 10
    big_move_db: float = 6
    bulk_track_limit: int = 8
    volume_min_db: float = -150
    volume_max_db: float = 12
    hpf_default_hz: float = 80
    hpf_slope_db_oct: float = 12
    date_format: str = "%Y-%m-%d"
    default_project_dir: str = ""        # folder for a project with no file yet; "" = REAPER's own default save path
    unsaved_project_name: str = "Untitled"
    fx_window_single: str = "reaper"     # plugin windows after adding an FX to ONE track: "reaper" (REAPER's own setting) | "never" | "always"
    fx_window_batch: str = "never"       # same, when one request adds FX to several tracks (never opens windows, never touches REAPER's preference)
    fx_default_style: str = "taste"      # "taste" = your go-to plugins from fx_defaults.toml (yours in the user dir wins) when installed; "stock" = Rea* only
    state_dir: str = ""                  # preset cache, favourites, saved render presets. "" = the user dir (~/.reaper_voice)
    batch2_confirm_timeout_s: float = 30  # batch 2 plans are longer than a fader move
    render_timeout_s: float = 900
    midi_drum_map: dict = field(default_factory=dict)    # {kick = [36], snare = [38, 40], hats = [42, 44, 46]}; empty = General MIDI
    # How "turn X down N dB" lands on every track, in every automation mode, without touching the user's automation:
    # trim_env (Trim Volume envelope, one static point), fader, automation (move the
    # Volume envelope points; the old behaviour, also what "move the automation down" asks for).
    gain_method: str = "trim_env"
    automation_fader_modes: list = field(default_factory=list)   # I_AUTOMODE values where D_VOL trims an envelope (smoke probe 41 tells you)
    vague: dict = field(default_factory=lambda: {
        "freq_pct": {"slightly": 5, "bit": 10, "lot": 25},
        "gain_db": {"slightly": 0.5, "bit": 1.0, "lot": 3.0}})


    def __post_init__(self):
        if not self.log_dir:
            self.log_dir = str(user_dir() / "logs")


def save_user_values(values: dict, path: str | Path | None = None) -> None:
    """Set top-level keys in <user dir>/config.toml (created if missing): replace the line of an existing key, else append.
    Only str, int, float and bool. Comments and other lines stay as they are."""
    import re
    path = Path(path) if path else user_dir() / "config.toml"
    lines = path.read_text().splitlines() if path.exists() else []
    for key, val in values.items():
        text = ("true" if val else "false") if isinstance(val, bool) else json.dumps(val) if isinstance(val, str) else repr(val)
        new = f"{key} = {text}"
        top = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))   # keys before the first table
        for i, line in enumerate(lines[:top]):
            if re.match(rf"\s*{re.escape(key)}\s*=", line):
                lines[i] = new
                break
        else:
            lines.insert(top, new)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, path)


def _coerce(raw: str, current):
    if isinstance(current, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    return raw


def load_settings(path: str | Path | None = None, env: dict | None = None) -> Settings:
    env = os.environ if env is None else env
    s = Settings()
    layers = [Path(path)] if path else [ROOT / "config.toml", user_dir() / "config.toml"]    # repo defaults < your own file
    for path in layers:
        if not path.exists():
            continue
        data = tomllib.loads(path.read_text())
        for f in fields(s):
            if f.name in data:
                setattr(s, f.name, data[f.name])
    for f in fields(s):
        raw = env.get(f"REAPER_VOICE_{f.name.upper()}")
        if raw is not None and not isinstance(getattr(s, f.name), (dict, list)):
            setattr(s, f.name, _coerce(raw, getattr(s, f.name)))
    if not s.log_dir:
        s.log_dir = str(user_dir() / "logs")
    if "REAPER_DRY_RUN" in env:
        s.dry_run = _coerce(env["REAPER_DRY_RUN"], True)
    return s
