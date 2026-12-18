"""Push-to-talk triggers: a keyboard key (pynput) and/or a MIDI note or CC (mido).
Both call on_press() / on_release(). Sources are OR-ed: the clip ends only when
every held source has been released."""
from __future__ import annotations

import os
import sys
import threading

# pynput has no Key.right_option. On macOS the right Option key is Key.alt_r (vk 0x3D).
ALIASES = {"right_option": "alt_r", "right_alt": "alt_r", "option_r": "alt_r",
           "left_option": "alt_l", "left_alt": "alt_l", "option": "alt", "right_command": "cmd_r",
           "right_cmd": "cmd_r", "left_command": "cmd_l", "right_control": "ctrl_r", "right_ctrl": "ctrl_r",
           "right_shift": "shift_r", "fn": "f13"}


def resolve_key(name: str):
    """Config name -> pynput Key or KeyCode. Raises ValueError for an unknown name."""
    from pynput import keyboard
    n = ALIASES.get(name.strip().lower(), name.strip().lower())
    if hasattr(keyboard.Key, n) and not n.startswith("_"):
        return getattr(keyboard.Key, n)
    if len(name) == 1:
        return keyboard.KeyCode.from_char(name)
    raise ValueError(f"unknown ptt_key {name!r}. Use a pynput Key name (alt_r, f13, caps_lock) or one character.")


def terminal_app_name() -> str:
    """The app that needs the macOS permission (the one running this shell)."""
    tp = os.environ.get("TERM_PROGRAM", "")
    return {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code",
            "WarpTerminal": "Warp", "ghostty": "Ghostty"}.get(tp, tp or "your terminal app")


def keys_trusted() -> tuple[bool, str]:
    """(ok, why-not). Checks Accessibility and Input Monitoring for this process. Non-macOS: always ok."""
    if sys.platform != "darwin":
        return True, ""
    import ctypes
    import ctypes.util
    missing = []
    try:
        ax = ctypes.cdll.LoadLibrary(ctypes.util.find_library("ApplicationServices"))
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        if not ax.AXIsProcessTrusted():
            missing.append("Accessibility")
        cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
        cg.CGPreflightListenEventAccess.restype = ctypes.c_bool
        if not cg.CGPreflightListenEventAccess():
            missing.append("Input Monitoring")
    except Exception:
        return True, ""  # cannot tell; let pynput try
    if not missing:
        return True, ""
    app = terminal_app_name()
    return False, (f"Keys are blocked. Add {app} to System Settings > Privacy & Security > "
                   f"{' and '.join(missing)}, switch it on, then quit {app} (Cmd-Q) and open it again.")


class PTT:
    def __init__(self, on_press, on_release):
        self._press, self._release = on_press, on_release
        self._held: set[str] = set()
        self._lock = threading.Lock()
        self._closers: list = []

    def down(self, src: str) -> None:
        with self._lock:
            first = not self._held
            self._held.add(src)
        if first:
            self._press()

    def up(self, src: str) -> None:
        with self._lock:
            if src not in self._held:
                return
            self._held.discard(src)
            last = not self._held
        if last:
            self._release()

    def add_key(self, key: str = "right_option") -> None:
        """key: pynput Key name (e.g. 'f13', 'right_option', 'caps_lock') or one character."""
        from pynput import keyboard
        target = resolve_key(key)
        lis = keyboard.Listener(on_press=lambda k: self.down("key") if k == target else None,
                                on_release=lambda k: self.up("key") if k == target else None)
        lis.start()
        self._closers.append(lis.stop)

    def add_enter(self, stdin=None) -> None:
        """Enter toggles: first Enter starts, second Enter stops. Needs no macOS permission."""
        stdin = stdin or sys.stdin
        t = threading.Thread(target=self._enter_loop, args=(stdin,), daemon=True)
        t.start()

    def _enter_loop(self, stdin) -> None:
        on = False
        for _ in stdin:
            on = not on
            (self.down if on else self.up)("enter")

    def add_spool(self, path, poll_s: float = 0.03, sleep=None, debounce_s: float = 0.3, clock=None) -> None:
        """Watch a file written by the REAPER action reaper_voice_talk.lua: "1" = talking, "0" = stop. No permission needed.
        A change within debounce_s of the previous one is held back (a shortcut that fires twice), then applied."""
        import time
        from pathlib import Path
        p, stop = Path(path), threading.Event()
        sleep = sleep or time.sleep
        clock = clock or time.monotonic

        def loop():
            on, last = False, -1e9
            try:
                p.write_text("0")                              # start from "not talking", whatever was left behind
            except OSError:
                pass
            while not stop.is_set():
                try:
                    now = p.read_text().strip().startswith("1")
                except OSError:
                    now = False
                if now != on and clock() - last >= debounce_s:
                    on, last = now, clock()
                    (self.down if on else self.up)("spool")
                sleep(poll_s)
        threading.Thread(target=loop, daemon=True).start()
        self._closers.append(stop.set)

    def add_midi(self, port: str | None = None, note: int | None = None, cc: int | None = None) -> None:
        import mido
        inp = mido.open_input(port or None, callback=lambda m: self.handle_midi(m, note, cc))
        self._closers.append(inp.close)

    def handle_midi(self, msg, note: int | None, cc: int | None) -> None:
        if note is not None and msg.type in ("note_on", "note_off") and msg.note == note:
            on = msg.type == "note_on" and msg.velocity > 0
        elif cc is not None and msg.type == "control_change" and msg.control == cc:
            on = msg.value >= 64
        else:
            return
        (self.down if on else self.up)("midi")

    def close(self) -> None:
        for c in self._closers:
            try:
                c()
            except Exception:
                pass
        self._closers.clear()
