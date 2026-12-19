"""Strands agents with typed tools. The model is Ollama (developers) or in-process MLX (the Mac app): config llm_backend."""
from __future__ import annotations

import functools
import json
import re
import urllib.request

from .prompts import SYSTEM, SYSTEM_AUDIO, SYSTEM_EDIT, SYSTEM_EXTRA, SYSTEM_SESSION, SYSTEM_STUDIO, SYSTEM_ITEMS, project_block
from .tools import Toolbox


# Confirms come from the user via the fast path ("yes"/"no"). The LLM must not answer its own confirm:
# with these tools qwen2.5:3b called confirm_pending then apply_fx_copy in an endless loop.
USER_ONLY = ("confirm_pending", "remove_filter", "apply_fx_copy", "apply_organization", "repeat_last")


# Tools the code and tests have but the 3B model does not see: get_info covers the three reads, set_loop(enable=False) clears.
# plugin_setting is the one tool for every plugin setting, so set_fx_param, fx_enable and set_fx_mix stay in the code for the fast path and tests only.
LLM_HIDDEN = USER_ONLY + ("set_fx_param", "fx_enable", "set_fx_mix", "show_view", "describe_track", "get_tempo", "list_markers", "clear_loop",
                          "probe_fader", "probe_trim", "probe_panlaw", "probe_actions", "probe_presets", "probe_audio_files")
LLM_TOOLS = tuple(n for n in Toolbox.TOOL_NAMES if n not in LLM_HIDDEN)
# Batch 1 tools live in their own agent with their own short prompt: with all of them in one list the 3B model
# picked them for ordinary commands (55% pass). EXTRA_RE decides which agent hears an utterance.
EXTRA_TOOLS = ("get_info", "where_is_input", "set_send", "set_loop", "goto", "create_track",
               "rename_track", "color_track", "clear_states", "set_track_phase_width", "setup_sidechain")
# Batch 2 part 1: a third agent with five tools. SESSION_RE is checked first ("make the overheads mono" is a session
# command, but "send the keys to the reverb bus" is not: a bus word counts only after make/create/add).
SESSION_TOOLS = ("make_fx_bus", "make_mono", "browse_presets", "render_audio", "render_setup", "create_cue_mix", "use_template", "freeze_tracks")
# Batch 2 part 2: a fourth agent for the chores that read the audio. AUDIO_RE is checked first.
AUDIO_TOOLS = ("level_items", "fix_breaths", "find_resonances", "align_doubles", "align_mics")
# Batch 2 part 3: a fifth agent for MIDI and drum timing. EDIT_RE is checked first of all.
EDIT_TOOLS = ("edit_midi_velocity", "edit_midi_timing", "quantize_audio")
# Batch 3 part B: a sixth agent for inputs, record modes, takes, tempo and automation. STUDIO_RE is checked right after EDIT_RE.
STUDIO_TOOLS = ("set_input", "record_mode", "take_action", "set_tempo", "set_automation_mode")
# Batch 3 part C: a seventh agent for items, the master and level checks. ITEMS_RE is checked right after EDIT_RE.
ITEMS_TOOLS = ("edit_items", "master_control", "check_levels")
CORE_TOOLS = tuple(n for n in LLM_TOOLS if n not in EXTRA_TOOLS + SESSION_TOOLS + AUDIO_TOOLS + EDIT_TOOLS + STUDIO_TOOLS + ITEMS_TOOLS)
ITEMS_RE = re.compile(
    r"\b(nudge\w*|fades?|fading|crossfad\w*|(?<!streaming )master|\d+ (?:ms|milliseconds?) (?:late|early|earlier|later)|clipping|clips?\b.*\b(?:check|any)|peaks?|how loud|loudest|silent tracks?|check the levels?|"
    r"(?:move|shift|push)\b.*\b(?:\d+|\w+) (?:ms|milliseconds?|samples?|beats?|bars?)\b.*\b(?:late|early|earlier|later))\b", re.I)
STUDIO_RE = re.compile(
    r"\b(?:(?:put|set|change|move|route|switch)\b.*\binputs?\b|monitor\w*|punch\w*|pre.?roll|count.?in|takes\b|(?:next|previous|prev|this|active|current|other) take\b|comp(?:ing)?\b|automation|"
    r"(?:latch|touch|write|read|trim) mode|(?:put|set|switch|change|make)\b.*\b(?:in|to) (?:latch|touch|write|read|trim)\b|"
    r"record mode|loop record\w*|record in loops|(?:set|change|make|speed|slow)\b.*\b(?:tempo|bpm)|time signature|(?:four|three|six|\d) (?:four|eight|\d)\b.*\bto\b)\b", re.I)
EDIT_RE = re.compile(
    r"\b(quanti[sz]\w*|velocit\w*|humani[sz]\w*|ghost ?notes?|swing\w*|groove|grooves|feel|dilla|neo ?soul|drunk\w*|"
    r"sloppy|tighten|tight(?:er)? drums|on the grid|to the grid|drum hits?|the hits)\b", re.I)
AUDIO_RE = re.compile(
    r"\b(even(?:s|ing)? out|level(?:s|ing)? (?:out |off )?(?:the |my )?(?:\w+ )?(?:vocals?|vox|clips?|takes?|regions?)|clip ?gain|"
    r"breaths?|breathing|resonan\w*|ringing|rings?|doubles?|double.?tracks?|line(?:s|d)? up|align\w*|mic (?:has |have )?moved|"
    r"mics? (?:are|is) (?:in|out of) (?:phase|time)|baseline)\b", re.I)
SESSION_RE = re.compile(
    r"^(?!.*\b(?:wet|dry|percent)\b).*?\b(?:(?:make|create|build|set up|add|new)\b.*\b(?:bus|buses|busses|buss)\b|presets?|render\w*|bounce\w*|stems?|mix ?down|"
    r"(?:headphone|cue) mix\w*|(?<!as a )templates?|(?:project )?tabs?|freez\w*|unfreez\w*|print\w* (?:the )?(?:effects|fx)|bake\w*|"
    r"mono|all widths?|widths? (?:to )?(?:zero|0)|a[ /]b (?:the|it|that|this|compare))\b", re.I)
EXTRA_RE = re.compile(
    r"\b(sends?|sidechain\w*|side chain\w*|duck\w*|inputs?|interface|loop\w*|colou?rs?|paint|phase|polarity|"
    r"mono|stereo|width|tempo|bpm|markers?|go to|jump to|bars?|new track|add a track|rename|calls? the|effects are on|"
    r"what(?:'s| is) on|unsolo|unmute|plugged)\b", re.I)

# Arguments with good defaults that the 3B model is not shown (fewer choices, smaller schema). Code and tests still use them.
LLM_DROP = {"adjust_volume_db": ("move_automation",), "edit_midi_velocity": ("scope", "mute_instead", "seed"), "edit_midi_timing": ("scope", "seed"),
            "quantize_audio": ("method",), "align_mics": ("max_ms",), "align_doubles": ("max_shift_ms",)}

MAX_TOOL_CALLS = 6  # per utterance; no fixture needs more than 2


class TurnGuard:
    """Ends an agent turn when a tool asks the user something, or after MAX_TOOL_CALLS. Skips exact repeat calls.
    Without it qwen2.5:3b re-called plan_fx_copy forever after a needs="confirm" result."""

    def __init__(self):
        self.last: dict = {}
        self.n = 0
        self.seen: set = set()

    def register_hooks(self, registry, **_):
        from strands.hooks import AfterToolCallEvent, BeforeInvocationEvent, BeforeToolCallEvent
        registry.add_callback(BeforeInvocationEvent, self._reset)
        registry.add_callback(BeforeToolCallEvent, self._before)
        registry.add_callback(AfterToolCallEvent, self._after)

    def _reset(self, _e):
        self.last, self.n, self.seen = {}, 0, set()

    def _before(self, e):
        self.n += 1
        if self.n > MAX_TOOL_CALLS:
            e.cancel_tool = "Too many steps. Stop now."
            e.agent.cancel(message="Sorry, I got stuck. Please say it again.")

    def _after(self, e):
        if self.last.get("needs") in ("confirm", "choose", "stop"):
            e.agent.cancel(after_current_tools=True, message=self.last.get("summary"))


def strands_tools(box: Toolbox, guard: TurnGuard | None = None, names: tuple = LLM_TOOLS) -> list:
    """Wrap each Toolbox method (minus LLM_HIDDEN) as a Strands @tool. Calls go through box.run (logged, never raises)."""
    from strands import tool
    out = []
    for name in names:
        method = getattr(box, name)

        @functools.wraps(method)
        def fn(*, _n=name, **kw):
            if guard is not None:
                key = (_n, json.dumps(kw, sort_keys=True, default=str))
                if key in guard.seen:  # qwen2.5:3b sometimes adds the same EQ band twice: skip it and end the turn
                    guard.last = {"ok": True, "needs": "stop", "summary": guard.last.get("summary") or "Done."}
                    return {"ok": True, "summary": "Already done."}
                guard.seen.add(key)
            r = box.run(_n, kw)
            if guard is not None:
                guard.last = r
            return r
        fn.__name__ = name
        # keep the real signature visible to the schema builder, minus the arguments the 3B model should not see
        import inspect
        sig = inspect.signature(method)
        drop = LLM_DROP.get(name, ())
        fn.__signature__ = sig.replace(parameters=[p for p in sig.parameters.values() if p.name not in drop])
        out.append(tool(fn))
    return out


def ollama_status(host: str, model: str, timeout: float = 1.5) -> tuple[bool, str]:
    """(usable, reason). Never raises. Used to skip LLM tests when Ollama is absent."""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=timeout) as r:
            tags = [m["name"] for m in json.load(r).get("models", [])]
    except Exception as e:
        return False, f"Ollama not reachable at {host} ({type(e).__name__})"
    if not any(t == model or t.split(":")[0] == model for t in tags):
        return False, f"model {model} not pulled (have: {', '.join(tags) or 'none'})"
    return True, "ok"


def llm_status(cfg) -> tuple[bool, str]:
    """(usable, reason) for the configured backend: "ollama" (server + pulled model), "mlx" (in process, model on disk)
    or "auto" (the app: system Ollama, else the bundled one, else MLX; this turns cfg.llm_backend into one of the first two)."""
    if cfg.llm_backend == "auto":
        from .. import ollama_runtime
        ollama_runtime.resolve(cfg)
    if cfg.llm_backend == "mlx":
        try:
            import mlx_lm  # noqa: F401
        except ImportError:
            return False, "mlx-lm is not installed (pip install 'reaper-voice[mlx]')"
        from .. import models
        if not models.available(cfg.mlx_model):
            return False, f"model {cfg.mlx_model} is not downloaded yet (open the REAPER Voice app and run setup)"
        return True, "ok"
    return ollama_status(cfg.ollama_host, cfg.llm_model)


class VoiceAgent:
    """Routes an utterance to the core or the batch-1 agent, plus one retry when the model writes a tool call as text
    instead of making it (qwen2.5:3b does this for some commands, e.g. 'adjust_volume_db with targets "vocals" ...')."""

    NUDGE = "Nothing happened yet. Make the real tool call now."

    def __init__(self, agent, guard: TurnGuard, extra=None, session=None, audio=None, edit=None, studio=None, items=None, box=None, backup=None):
        self.box, self.backup = box, backup     # backup: callable returning a VoiceAgent on the bigger model (built on first use), or None
        self.agent, self.guard, self.extra, self.session, self.audio, self.edit = agent, guard, extra, session, audio, edit
        self.studio, self.items = studio, items

    def pick(self, text: str):
        if self.edit is not None and EDIT_RE.search(text):
            return self.edit
        if self.audio is not None and AUDIO_RE.search(text):
            return self.audio
        if self.items is not None and ITEMS_RE.search(text):
            return self.items
        if self.studio is not None and STUDIO_RE.search(text):
            return self.studio
        if self.session is not None and SESSION_RE.search(text):
            return self.session
        return self.extra if self.extra is not None and EXTRA_RE.search(text) else self.agent

    def __call__(self, text: str):
        for a in (self.agent, self.extra, self.session, self.audio, self.edit, self.studio, self.items):
            if a is not None and hasattr(a, "messages"):
                a.messages.clear()          # one utterance, one conversation: what was said before lives in the focus and the pending choice, not in the model's history (the 3B model echoed old "Which one" replies)
        ag = self.pick(text)
        r = ag(text)
        names = ITEMS_TOOLS if ag is self.items else STUDIO_TOOLS if ag is self.studio else EDIT_TOOLS if ag is self.edit else AUDIO_TOOLS if ag is self.audio else SESSION_TOOLS if ag is self.session else EXTRA_TOOLS if ag is self.extra else CORE_TOOLS
        if self.guard.n == 0 and (not str(r).strip() or any(n in str(r) for n in names)):   # empty reply: the 3B model sometimes says nothing
            r = ag(self.NUDGE)
        if self.backup is not None and self.box is not None and not self.box.run_log:   # nothing ran (no tool call, or a call that failed validation): ask the bigger model once
            self.backup = self.backup() if callable(self.backup) and not isinstance(self.backup, VoiceAgent) else self.backup
            r = self.backup(text)
        return r


def _build(box, settings, model, backup=None):
    from strands import Agent
    names = [t["name"] for t in box._state()["tracks"]]
    guard = TurnGuard()
    block = "\n" + project_block({"names": names})

    def mk(tools, prompt):
        return Agent(model=model, tools=strands_tools(box, guard, tools), callback_handler=None, hooks=[guard], system_prompt=prompt + block)
    return VoiceAgent(mk(CORE_TOOLS, SYSTEM), guard, mk(EXTRA_TOOLS, SYSTEM_EXTRA), mk(SESSION_TOOLS, SYSTEM_SESSION), mk(AUDIO_TOOLS, SYSTEM_AUDIO),
                      mk(EDIT_TOOLS, SYSTEM_EDIT), mk(STUDIO_TOOLS, SYSTEM_STUDIO), mk(ITEMS_TOOLS, SYSTEM_ITEMS), box=box, backup=backup)


def _ollama_model(settings, model_id, keep_alive):
    from strands.models.ollama import OllamaModel
    return OllamaModel(host=settings.ollama_host, model_id=model_id, keep_alive=keep_alive, temperature=0.0)


def build_agent(box, settings):
    if settings.llm_backend == "mlx":
        from .. import models
        from .mlx_model import MlxModel
        return _build(box, settings, MlxModel(models.resolve(settings.mlx_model), temperature=0.0))
    backup = None
    if settings.llm_backup_model and settings.llm_backup_model != settings.llm_model:    # off by default; Ollama only (the 7B loads on demand and leaves after llm_backup_keep_alive)
        backup = lambda: _build(box, settings, _ollama_model(settings, settings.llm_backup_model, settings.llm_backup_keep_alive))  # noqa: E731
    return _build(box, settings, _ollama_model(settings, settings.llm_model, settings.llm_keep_alive), backup)
