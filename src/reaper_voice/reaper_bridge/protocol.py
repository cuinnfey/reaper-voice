"""Op names, request/response schema, error codes. Shared by mock, dry-run and the future SpoolClient."""
from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field

# op -> (required arg names, is_read)
OPS: dict[str, tuple[tuple[str, ...], bool]] = {
    # reads
    "get_state": ((), True),
    "file_exists": (("kind", "name"), True),
    "default_project_dir": ((), True),
    "list_installed_fx": ((), True),
    "get_fx_params": (("guid", "fx_index"), True),
    "list_open_projects": ((), True),
    "track_channels": (("guid",), True),
    "describe_track": (("guid",), True),
    "get_tempo": ((), True),
    "list_markers": ((), True),
    "input_info": ((), True),
    "audio_device": ((), True),
    "track_volume_mode": (("guids",), True),
    "preset_info": (("guid", "fx_index"), True),
    "preset_scan": (("guid", "fx_index"), True),
    "fx_snapshot": (("guid", "fx_index"), True),
    "render_get": ((), True),
    "list_actions": ((), True),
    "list_items": ((), True),
    "mic_baseline_get": ((), True),
    "undo_info": ((), True),
    "read_notes": (("items",), True),
    # writes
    "transport": (("action",), False),
    "set_track_state": (("guids", "state"), False),
    "set_track_volume": (("tracks",), False),      # [{guid, db}]
    "set_track_pan": (("tracks",), False),         # [{guid, pan}]
    "select_tracks": (("guids",), False),
    "marker": (("action",), False),
    "edit_action": (("action",), False),
    "add_fx": (("guid", "fx"), False),
    "add_eq_band": (("guid", "band_type"), False),
    "set_fx_param": (("guid", "fx_index", "param", "value"), False),
    "record_arm": (("guids", "armed"), False),
    "record_control": (("action",), False),
    "delete_last_recording": (("redo",), False),
    "set_metronome": (("on",), False),
    "save_template": (("name",), False),
    "save_as": (("path",), False),
    "copy_fx": (("target_project", "pairs"), False),   # pairs: [{src, dst}]
    "apply_organization": (("order",), False),        # [{guid|new_folder, depth, color?}]
    "open_project_in_tab": (("path",), False),
    "set_send": (("sources", "dest"), False),
    "fx_enable": (("guid", "fx_index"), False),
    "set_fx_mix": (("guid", "fx_index", "wet_percent"), False),
    "set_loop": ((), False),
    "clear_loop": ((), False),
    "goto_position": ((), False),
    "create_track": (("name",), False),
    "rename_track": (("guid", "name"), False),
    "color_track": (("guids",), False),
    "clear_states": (("kind",), False),
    "set_phase_width": (("guids",), False),
    "setup_sidechain": (("trigger", "target"), False),
    "fx_io_info": (("guid", "fx_index"), True),
    "trim_tracks": (("tracks",), False),          # [{guid, db}], method trim_env | fader
    "probe_prepare": (("guid",), False),
    "track_prop": (("guid", "props"), False),
    "trim_info": (("guids",), True),
    "track_peak": (("guid",), True),
    "shift_volume": (("tracks",), False),         # [{guid, db}], moves automation points on automated tracks
    "stereo_fix": (("tracks",), False),           # [{guid, chanmode?, width?, panmode?, pan?, panlaw?, gain_db?, name?}]
    "make_bus": (("sources", "name"), False),
    "preset_step": (("guid", "fx_index", "action"), False),
    "fx_restore": (("guid", "fx_index", "params"), False),
    "master_info": ((), True),                     # master volume, mute and meter peak
    "output_info": ((), True),                     # hardware outputs of the open device
    "list_templates": ((), True),                  # project and track template names
    "freeze_status": ((), True),
    "items_edit": (("action",), False),            # nudge | fade | crossfade on the named tracks' items, else the selected items
    "master": (("action",), False),                # read | volume | mute
    "cue_mix": (("sources",), False),
    "template_open": (("kind", "name"), False),
    "project_tab": ((), False),
    "freeze_start": (("guids", "mode"), False),
    "take_info": ((), True),                       # items (named tracks, else selected) and their most takes
    "remove_fx": (("items",), False),              # [{guid, fx_index}]
    "delete_tracks": (("guids",), False),
    "set_input": (("guids",), False),
    "record_mode": ((), False),
    "take_action": (("action",), False),
    "region": (("action",), False),
    "set_tempo": ((), False),
    "set_automation_mode": ((), False),
    "fx_show": (("guid", "fx_index"), False),      # open / close one plugin window (or its chain), only when asked
    "ui_view": (("what",), False),                 # mixer show|hide|toggle; close every floating FX window
    "render_set": ((), False),
    "render_run": ((), False),
    "probe_fader": ((), False),
    "apply_edits": (("edits",), False),            # declarative item/track edits, one undo block
    "review_markers": ((), False),                 # add or clear review regions
    "add_eq_bands": ((), False),                   # {tracks: [{guid, bands}], fx?, ensure_fx?} or {guid, bands}
    "mic_baseline_set": (("data",), False),
    "write_notes": (("edits",), False),
    "create_midi_item": (("guid", "pos", "len"), False),   # smoke --auto test clip              # [{item, hash, set: [[idx, start, end, vel, muted]], delete: [idx]}]
}

# The bridge core version this app was written for. A different version is reported, not guessed at.
EXPECTED_BRIDGE_VERSION = "0.10.0-batch3c"
# Oldest core that still answers every op except the newest ones (those answer unknown_op -> bridge_outdated, with the fix).
MIN_BRIDGE_VERSION = "0.4.0"


def version_tuple(v: str | None) -> tuple[int, ...]:
    import re
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)

ERROR_CODES = ("unknown_op", "bridge_outdated", "bad_args", "not_found", "exists", "bridge_offline", "no_free_band", "needs_save", "refused", "timeout")


class Request(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    op: str
    args: dict[str, Any] = Field(default_factory=dict)
    undo_label: str | None = None
    require_project: list[str] | None = None     # the bridge refuses unless the active project's name starts with one of these


def error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def validate(op: str, args: dict) -> dict | None:
    """Return an error response if the request is invalid, else None."""
    if op not in OPS:
        return error("unknown_op", f"unknown op {op!r}")
    missing = [a for a in OPS[op][0] if a not in args]
    if missing:
        return error("bad_args", f"{op}: missing {missing}")
    return None


def is_read(op: str) -> bool:
    return op in OPS and OPS[op][1]
