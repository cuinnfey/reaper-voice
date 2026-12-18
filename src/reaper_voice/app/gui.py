"""The small window of the Mac app (tkinter: it ships inside the bundled Python, no extra dependency).

First launch (no <user dir>/app_setup_done): runs setup at once and shows progress.
Later launches: shows the status, with buttons to run setup again, open the logs, uninstall from REAPER.
All work runs in one worker thread; the window only reads a queue, so it never freezes.
"""
from __future__ import annotations

import queue
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from ..config import user_dir
from . import steps

NEXT_STEPS = """Done. Three things left, in REAPER:

1. Right-click a toolbar > Customize toolbar... > Add...
   and pick the action  "Custom: reaper_voice_toggle.lua".
2. Actions > Show action list: give  "Custom: reaper_voice_talk.lua"  a key (this is your talk key).
3. Click the new toolbar button. The first time, macOS asks for the microphone: Allow.

If REAPER was open during setup, restart REAPER once so it sees the new actions."""


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("REAPER Voice")
        self.geometry("560x470")
        self.resizable(False, False)
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        ttk.Label(self, text="REAPER Voice", font=("Helvetica", 18, "bold")).pack(pady=(14, 2))
        self.status = ttk.Label(self, text="", wraplength=520, justify="center")
        self.status.pack(pady=4)
        self.bar = ttk.Progressbar(self, length=500, maximum=1.0)
        self.bar.pack(pady=4)
        self.text = tk.Text(self, height=14, width=70, wrap="word", state="disabled", font=("Menlo", 11))
        self.text.pack(padx=12, pady=6)
        row = ttk.Frame(self)
        row.pack(pady=6)
        self.btn_setup = ttk.Button(row, text="Run setup again", command=self.start_setup)
        self.btn_logs = ttk.Button(row, text="Open logs", command=self.open_logs)
        self.btn_mic = ttk.Button(row, text="Microphone settings", command=steps.open_mic_settings)
        self.btn_un = ttk.Button(row, text="Uninstall from REAPER", command=self.uninstall)
        for b in (self.btn_setup, self.btn_logs, self.btn_mic, self.btn_un):
            b.pack(side="left", padx=4)
        self.fallback = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="Also download the fallback model (about 2 GB, only used if Ollama cannot run)",
                        variable=self.fallback).pack()
        self.after(150, self.poll)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        if (user_dir() / "app_setup_done").exists():
            self.show_status()
        else:
            self.after(300, self.start_setup)

    # ---- output -------------------------------------------------------------------------------------------------
    def log(self, line: str) -> None:
        self.text.configure(state="normal")
        self.text.insert("end", line + "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def poll(self) -> None:
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "say":
                    self.status.configure(text=f"{val[0]}: {val[1]}")
                    self.log(f"{val[0]}: {val[1]}")
                elif kind == "bar":
                    self.bar["value"] = val
                elif kind == "done":
                    self.finish(val)
        except queue.Empty:
            pass
        self.after(150, self.poll)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        for b in (self.btn_setup, self.btn_un):
            b.state(["disabled"] if busy else ["!disabled"])

    # ---- actions ------------------------------------------------------------------------------------------------
    def show_status(self) -> None:
        s = steps.running_state()
        yes = lambda v: "yes" if v else "NO"   # noqa: E731
        self.status.configure(text="Ready." if s["scripts"] and s["speech_model"] and s["language_model"] else "Setup is not complete: click Run setup again.")
        self.bar["value"] = 1.0 if s["scripts"] else 0.0
        self.log(f"REAPER scripts installed: {yes(s['scripts'])}")
        self.log(f"Speech model downloaded:  {yes(s['speech_model'])}")
        self.log(f"Language model downloaded: {yes(s['language_model'])}")
        self.log(f"Voice loop running now:   {yes(s['loop_running'])}")
        self.log(f"REAPER starts the loop from: {s['repo_path']}")
        self.log("")
        self.log(NEXT_STEPS)

    def start_setup(self) -> None:
        if self.busy:
            return
        self.set_busy(True)
        self.log("--- setup ---")

        fallback = self.fallback.get()

        def work():
            res = steps.run_setup(lambda s, t: self.q.put(("say", (s, t))), lambda f: self.q.put(("bar", f)),
                                   fallback_model=fallback)
            self.q.put(("done", res))
        threading.Thread(target=work, daemon=True).start()

    def finish(self, res: dict) -> None:
        self.set_busy(False)
        bad = {k: v for k, v in res.items() if v != "ok"}
        self.bar["value"] = 1.0
        if bad:
            self.status.configure(text="Setup finished with problems. Read the log below, fix, and run setup again.")
            for k, v in bad.items():
                self.log(f"! {k}: {v}")
        else:
            (user_dir() / "app_setup_done").write_text("ok\n")
            self.status.configure(text="Setup is done.")
            self.log("")
            self.log(NEXT_STEPS)

    def open_logs(self) -> None:
        d = user_dir() / "logs"
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["open", str(d)], check=False)

    def uninstall(self) -> None:
        if not messagebox.askyesno("Uninstall", "Remove the REAPER Voice scripts and actions from REAPER?\nYour data and downloaded models stay."):
            return
        steps.uninstall(lambda s, t: self.log(f"{s}: {t}"))
        p = user_dir() / "app_setup_done"
        if p.exists():
            p.unlink()


def main() -> int:
    App().mainloop()
    return 0
