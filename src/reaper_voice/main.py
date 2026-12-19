"""Text REPL (default) or push-to-talk voice loop (--voice) or a wav file (--wav)."""
from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import wave

from .agent.reaper_agent import build_agent, llm_status
from .agent.tools import Toolbox
from .config import load_settings
from .reaper_bridge.client import BridgeOffline, make_client
from .router import fast_path
from . import utterlog
from .stt.normalize import normalize
from .timing import StageTimer, setup_logging


def result_reply(run_log: list[dict], said: str) -> str:
    """What is spoken after a model turn: built from what the tools reported, never from the model's own summary.
    Tool calls that worked are listed in order; failures only when nothing worked or the last call needs an answer.
    No tool call at all: the model's words stand (a chat answer)."""
    if not run_log:
        return said
    last = run_log[-1]
    if last.get("needs") in ("confirm", "choose", "stop"):
        return last["summary"]
    done = [r["summary"] for r in run_log if r.get("ok") and r.get("summary")]
    if not done:
        return last["summary"] or said
    out = [x for i, x in enumerate(done) if x not in done[:i]]
    return " ".join(out) if last.get("ok") else " ".join(out + [last["summary"]])


NO_COMMAND = "I didn't catch a command in: {heard}. Try: remove the high pass on the kick, or mute the snare."


def handle(text: str, box: Toolbox, agent=None, timer: StageTimer | None = None) -> tuple[str, dict]:
    """Route one utterance. Returns (reply, timing record). A timer from the audio stages may be passed in."""
    box.timer = timer = timer or StageTimer()
    box.run_log, box.said = [], ""
    with timer.stage("route"):
        norm = box.said = normalize(text)
        box.focus.new_command()
        picked = box.answer_choice(norm) if box.has_choice() else None      # "both", "the out one", "number 2"...
        if picked is None and box.has_choice() and (intent := fast_path.route(norm)) and intent.args.get("answer") == "no":
            picked = box.cancel_choice()
        intent = None if picked is not None else fast_path.route(norm)
    if picked is not None:
        path, reply = "choice", picked["summary"] + (" (dry run)" if hasattr(box.client, "would") else "")
    elif intent:
        res = box.run(intent.tool, intent.args)
        path, reply = "fast", res["summary"] + (" (dry run)" if hasattr(box.client, "would") else "")
    elif agent is None:
        path, reply = "none", "That needs the language model, and it is not available."
    else:
        with timer.stage("llm"):
            reply = result_reply(box.run_log, str(agent(norm)).strip())
        path = "agent"
        if not box.run_log:         # the model (after its one retry) called nothing: its words may claim work that never happened
            reply = NO_COMMAND.format(heard=text.strip() or norm)
    if not reply.strip():           # never silent: whatever the path
        reply = NO_COMMAND.format(heard=text.strip() or norm)
    if reply.startswith("I didn't catch a command"):
        logging.getLogger("reaper_voice").warning("no command in %r (route %s)", text, path)
    if getattr(box.cfg, "utterance_log", True):
        utterlog.append(box.cfg.log_dir, utterlog.record(text, norm, path, box.run_log, reply))
    return reply, timer.log(path=path, text=norm)


def read_wav(path: str):
    """16-bit PCM wav (any rate must be 16 kHz mono) -> float32 array."""
    import numpy as np
    with wave.open(path, "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("wav must be 16 kHz, mono, 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def handle_audio(audio, box: Toolbox, cfg, agent=None, transcribe_fn=None, trim_fn=None) -> tuple[str, dict]:
    """audio -> vad trim -> stt (biased by track names) -> route. Timings: vad_ms, stt_ms, ..."""
    from .stt import transcribe
    from .stt.vocab import build_prompt
    trim_fn = trim_fn or _trim
    transcribe_fn = transcribe_fn or (lambda a, prompt: transcribe(a, cfg.whisper_model, prompt))
    timer = StageTimer()
    with timer.stage("vad"):
        clip = trim_fn(audio)
    if len(clip) == 0:
        box.timer = timer
        return "I heard no speech.", timer.log(path="silence", text="")
    prompt = build_prompt(box.client.get_state(), usage=box.usage)
    with timer.stage("stt"):
        text = transcribe_fn(clip, prompt)
    if not text:
        box.timer = timer
        return "I heard no speech.", timer.log(path="silence", text="")
    reply, rec = handle(text, box, agent, timer)
    rec["audio_s"] = round(len(audio) / cfg.sample_rate, 2)
    return reply, rec


def _trim(audio):
    from .audio_input.vad import trim
    return trim(audio)


def choose_ptt(mode: str, trusted: tuple[bool, str]) -> tuple[str, str]:
    """mode: 'key' or 'enter'. Untrusted keys fall back to enter. Returns (mode, message)."""
    if mode == "key" and not trusted[0]:
        return "enter", trusted[1] + "\nFalling back to Enter mode: press Enter to start, Enter to stop."
    return mode, ""


def ptt_test(cfg) -> int:
    """Print every key pynput sees."""
    import time
    from pynput import keyboard
    from .audio_input.ptt import keys_trusted, resolve_key
    ok, why = keys_trusted()
    print("keys trusted:", "yes" if ok else f"NO. {why}")
    target = resolve_key(cfg.ptt_key)
    print(f"watching keys. Your ptt_key {cfg.ptt_key!r} = {target}. Press keys; Ctrl-C to quit.")
    def show(kind):
        return lambda k: print(f"{kind:7} {k}" + ("   <== PTT KEY" if k == target else ""), flush=True)
    with keyboard.Listener(on_press=show("press"), on_release=show("release")):
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    return 0


def save_last_clip(audio, log_dir, sr: int = 16000) -> None:
    """logs/last_clip.wav: the clip the loop just heard (16-bit mono), overwritten each time. For debugging only."""
    import numpy as np
    from pathlib import Path
    try:
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        with wave.open(str(d / "last_clip.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    except OSError:
        pass


def _focus_text(box) -> str:
    """"kick in, kick out": the spoken names of what "it" and "them" mean right now ("" when forgotten)."""
    from .matching.tracks import spoken_names
    try:
        f = box.focus
        if not f.active:
            return ""
        allt = box._state()["tracks"]
        live = [t for t in allt if t["guid"] in f.guids()]
        return f.describe(spoken_names(live, allt))
    except Exception:
        return ""


def process_clip(audio, info: dict, box: Toolbox, cfg, hud, agent=None, handle_fn=None) -> None:
    """One recorded clip -> HUD. Logs device, rates, duration, peak and RMS; saves logs/last_clip.wav; skips tiny clips
    (no VAD); tells the user about a muted mic (digital silence) with the numbers."""
    import logging
    from .audio_input.capture import clip_summary
    from .hud import MIC_HELP, silence_help, silent
    handle_fn = handle_fn or handle_audio
    log = logging.getLogger("reaper_voice.audio")
    summary = clip_summary(info) if info else f"heard {len(audio) / cfg.sample_rate:.1f} s"
    log.info("clip %s", {**info, "samples": len(audio)})
    save_last_clip(audio, cfg.log_dir, cfg.sample_rate)
    if len(audio) < cfg.min_clip_s * cfg.sample_rate:
        hud.write("ready", f"Too short ({summary}). Press the talk key once to start, again to stop.")
        return
    if silent(audio):
        hud.write("error", f"{summary}. {silence_help(info)}")
        return
    hud.write("thinking", "Working...")
    reply, r = handle_fn(audio, box, cfg, agent)
    if r.get("path") == "silence":
        reply = f"{reply} ({summary})" + (" Peak is very low: check the input channel and its gain." if info.get("peak_db", 0) < -70 else "")
    hud.focus = _focus_text(box)
    hud.write("ready", reply, heard=r.get("text", ""))
    print("  ", {k: v for k, v in r.items() if k.endswith("_ms")}, flush=True)


def voice_loop(box: Toolbox, cfg, agent=None, ptt_mode: str = "key", hud=None, offline_exit_s: float = 30.0,
               install_signal: bool = True, recorder=None) -> None:
    """Push-to-talk loop. hud: a Hud (status for REAPER's HUD window); started from REAPER it is the only output anyone sees.
    Ends by itself when the REAPER bridge has been gone for offline_exit_s (REAPER quit), and on SIGTERM (the toggle)."""
    import signal
    import time
    from .audio_input.capture import MicError, Recorder
    from .audio_input.ptt import PTT, keys_trusted
    from .hud import KEYS_HELP, MIC_HELP, Hud
    from .stt import get_transcriber
    hud = hud or Hud(None, echo=print)
    stop_flag = {"stop": False}
    if install_signal:
        signal.signal(signal.SIGTERM, lambda *_: stop_flag.update(stop=True))
    hud.write("starting", f"Loading {cfg.whisper_model} ...")
    get_transcriber(cfg.whisper_model).warm()
    from .audio_input.talkback import TalkbackGate
    gate = TalkbackGate(lambda: ptt.down("talkback"), lambda: ptt.up("talkback"), cfg.talkback_attack_ms / 1000,
                        cfg.talkback_release_ms / 1000, cfg.talkback_open_db)
    spool = hud.dir or getattr(box.client, "dir", None)
    watcher = ctl = None
    if recorder:
        rec = recorder
    else:
        from .audio_input.follow import DeviceWatcher
        from .reaper_bridge.spool import SpoolClient
        # the REAPER device: asked from the bridge every second (own SpoolClient: its own thread), else reaper.ini
        watcher = DeviceWatcher(lambda: SpoolClient(spool) if spool else None, spool).start()
        rec = Recorder(cfg.sample_rate, cfg.max_record_s, None, channel=cfg.input_channel, channels=cfg.input_channels)
        cfg.talk_button = cfg.talk_button or ptt_mode == "talkback"
        from .audio_input.control import InputControl
        ctl = InputControl(cfg, rec, spool, watcher, gate, hud)
    clips: queue.Queue = queue.Queue()

    def press():
        try:
            rec.start()
            hud.write("listening", "Listening..." + (" Release to send." if ptt_mode == "key" else ""))
        except MicError as e:
            hud.write("error", f"{e}. {MIC_HELP}")

    ptt = PTT(press, lambda: clips.put((rec.stop(), dict(rec.info))))
    if ctl:
        ctl.start()                                        # follows REAPER's device, serves the HUD channel picker; opens the warm stream
    else:
        try:
            rec.open()
        except MicError as e:
            hud.write("error", f"{e}. {MIC_HELP}")
    if ptt_mode == "key":
        ok, why = keys_trusted()
        if not ok:
            ptt_mode = "spool" if hud.dir else "enter"
            hud.write("error", KEYS_HELP if hud.dir else why + " Falling back to Enter mode.")
    if ptt_mode == "enter":
        ptt.add_enter()
    elif ptt_mode == "talkback":
        pass                                               # the gate (above) calls ptt.down / ptt.up
    elif ptt_mode == "spool":
        ptt.add_spool((hud.dir or box.client.dir) / "talk")
    else:
        ptt.add_key(cfg.ptt_key)
    if cfg.ptt_midi_note >= 0 or cfg.ptt_midi_cc >= 0:
        ptt.add_midi(cfg.ptt_midi_port or None, cfg.ptt_midi_note if cfg.ptt_midi_note >= 0 else None,
                     cfg.ptt_midi_cc if cfg.ptt_midi_cc >= 0 else None)
    how = {"talkback": "Press TALK on the Apollo and speak. Release or pause to send.",
           "key": f"Hold {cfg.ptt_key} to talk.", "enter": "Press Enter to start talking, Enter again to stop.",
           "spool": "Press your REAPER talk shortcut (reaper_voice_talk.lua) to talk, press it again to send."}[ptt_mode]
    hud.write("ready", f"{how} Mic: {rec.device_name} at {rec.native_sr} Hz.")
    gone_since = None
    try:
        while not stop_flag["stop"]:
            try:
                audio, info = clips.get(timeout=0.5)
            except queue.Empty:
                alive = getattr(box.client, "alive", lambda: True)()
                gone_since = None if alive else (gone_since or time.monotonic())
                if gone_since and time.monotonic() - gone_since > offline_exit_s:
                    hud.write("off", "REAPER is gone, voice control stopped.")
                    break
                continue
            process_clip(audio, info, box, cfg, hud, agent)
    except KeyboardInterrupt:
        pass
    finally:
        ptt.close()
        gate.close()
        if ctl:
            ctl.close()
        if watcher:
            watcher.close()
        rec.close()
        if stop_flag["stop"]:
            hud.write("off", "Voice control is off.")
        hud.drop_pid()


WAIT_FIX = ("Run the action 'reaper_voice_bridge.lua' in REAPER (Actions > Show action list), "
            "then click Voice control again.")


def wait_for_bridge(cfg, hud, wait_s: float = 30.0, sleep=None, clock=None, mock: bool = False):
    """Make the client and read the state, retrying with backoff while the bridge starts or is busy (up to wait_s).
    A busy bridge (stale heartbeat, request pending) counts as waiting, not offline. Raises BridgeOffline at the end."""
    import time
    from .reaper_bridge.spool import SpoolClient
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    end, delay, shown = clock() + wait_s, 0.25, None
    while True:
        busy = False
        try:
            client = make_client(cfg, mock=mock)
            client.get_state()
            return client
        except BridgeOffline as e:
            if clock() >= end:
                raise BridgeOffline(f"the REAPER bridge did not answer in {wait_s:g} s. {WAIT_FIX}") from e
            try:
                busy = SpoolClient(getattr(cfg, "spool_dir", None)).busy()
            except Exception:  # noqa: BLE001
                busy = False
            msg = "REAPER is busy, waiting ..." if busy else "waiting for REAPER bridge"
            if msg != shown:
                hud.write("starting", msg)
                shown = msg
            sleep(delay)
            delay = min(delay * 2, 2.0)


def run_voice(a, cfg) -> int:
    """--voice: every fatal error ends as an HUD error line (reason + fix) and a removed voice.pid, never a silent exit."""
    from .hud import Hud
    from .logtrim import trim_logs
    from .reaper_bridge.spool import default_spool_dir
    trim_logs()                                            # logs over 5 MB are rotated (voice.log itself by voice_launch.sh)
    spool = (getattr(cfg, "spool_dir", None) or default_spool_dir()) if a.hud else None
    hud = Hud(spool, echo=print)
    from .hud import Liveness
    Liveness(hud).start()                                  # voice.pid + voice.alive every 1 s + voice.stop watcher
    try:
        hud.write("starting", "waiting for REAPER bridge")
        client = wait_for_bridge(cfg, hud, mock=a.mock)
        box = Toolbox(client, cfg)
        agent = None
        if not a.no_llm:
            auto = cfg.llm_backend == "auto"
            if auto:
                hud.write("starting", "Starting the language model ...")
            ok, why = llm_status(cfg)
            if auto:
                from . import ollama_runtime
                hud.write("starting", ollama_runtime.note)
                if ok and cfg.llm_backend == "ollama":
                    ollama_runtime.warm(cfg)               # load the model now, so the first command is not slow
            if ok:
                agent = build_agent(box, cfg)
                if cfg.llm_backend == "mlx":
                    hud.write("starting", f"{ollama_runtime.note if auto else ''} Loading {cfg.mlx_model} ...".strip())
                    agent.agent.model.warm()
            else:
                print(f"[no LLM: {why}] fast-path commands only.", file=sys.stderr)
        voice_loop(box, cfg, agent, a.ptt, Hud(getattr(client, "dir", None) if a.hud else None, echo=print))
        return 0
    except Exception as e:   # noqa: BLE001 - last line of defence for a loop with no terminal
        import logging
        logging.getLogger("reaper_voice").exception("voice loop failed")
        reason = " ".join(str(e).split())[:300] or type(e).__name__
        hint = "" if isinstance(e, BridgeOffline) else " Details: ~/.reaper_voice/logs/voice.log. Click Voice control again to retry."
        hud.write("error", f"Voice control stopped: {reason}.{hint}")
        hud.drop_pid()
        return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reaper-voice")
    ap.add_argument("--mock", action="store_true", help="use the in-memory mock (writes apply)")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--config", default=None)
    ap.add_argument("--voice", action="store_true", help="push-to-talk mic loop")
    ap.add_argument("--ptt", choices=["key", "enter", "spool", "talkback"], default="key",
                    help="key = hold ptt_key (needs macOS permissions); enter = Enter starts, Enter stops; "
                         "spool = the REAPER action reaper_voice_talk.lua (no permission needed); "
                         "talkback = the Apollo TALK button (sound on its TALKBACK input channel)")
    ap.add_argument("--list-inputs", action="store_true",
                    help="list input devices with channel count, rate and a live 5 s peak meter per channel, then quit")
    ap.add_argument("--include-phone", action="store_true", help="with --list-inputs: also open iPhone / iPad (Continuity) microphones")
    ap.add_argument("--hud", action="store_true", help="write status and replies to <spool>/hud.json for the REAPER HUD window")
    ap.add_argument("--ptt-test", action="store_true", help="print every key pynput sees, then quit with Ctrl-C")
    ap.add_argument("--wav", default=None, help="run one 16 kHz mono wav file through vad+stt+route")
    ap.add_argument("--selftest", action="store_true", help="check that this install can run (libraries, VAD, fast path, mic list)")
    ap.add_argument("--llm", action="store_true", help="with --selftest: also load the language model (one at a time)")
    ap.add_argument("--stt", action="store_true", help="with --selftest: also load Whisper")
    a = ap.parse_args(argv)
    if a.list_inputs:
        from .audio_input.inputs import list_inputs
        return list_inputs(include_phone=a.include_phone)
    if a.selftest:
        from .selftest import run
        return run(llm=a.llm, stt=a.stt)
    cfg = load_settings(a.config)
    if a.ptt_test:
        return ptt_test(cfg)
    setup_logging(cfg.log_dir, cfg.log_level)
    if a.voice and not a.wav:
        rc = run_voice(a, cfg)
        if a.hud:                                          # started by the toggle: leave now, do not wait for model unload
            import logging
            logging.shutdown()
            sys.stdout.flush()
            sys.stderr.flush()
            from . import ollama_runtime
            ollama_runtime.stop()                          # os._exit skips atexit: stop the app's own Ollama here
            os._exit(rc)
        return rc
    try:
        client = make_client(cfg, mock=a.mock)
    except BridgeOffline as e:
        print(e, file=sys.stderr)
        return 2
    box = Toolbox(client, cfg)
    agent = None
    if not a.no_llm:
        ok, why = llm_status(cfg)
        if ok:
            agent = build_agent(box, cfg)
        else:
            print(f"[no LLM: {why}] fast-path commands only.", file=sys.stderr)
    if a.wav:
        reply, rec = handle_audio(read_wav(a.wav), box, cfg, agent)
        print(f"heard: {rec.get('text', '')!r}\n{reply}\n  ", {k: v for k, v in rec.items() if k.endswith("_ms")})
        return 0
    if a.voice:
        from .hud import Hud
        hud = Hud(getattr(client, "dir", None) if a.hud else None, echo=print)
        voice_loop(box, cfg, agent, a.ptt, hud)
        return 0
    print("dry run: writes are only logged." if cfg.dry_run else "mock project, writes apply.", "Ctrl-D to quit.")
    for line in sys.stdin if not sys.stdin.isatty() else iter(lambda: input("> "), None):
        line = line.strip()
        if not line:
            continue
        try:
            reply, rec = handle(line, box, agent)
        except EOFError:
            break
        print(reply)
        print("  ", {k: v for k, v in rec.items() if k.endswith("_ms")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
