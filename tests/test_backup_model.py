"""llm_backup_model: asked once, only when the main model ran no tool. Fake agents, no LLM."""
from types import SimpleNamespace

from reaper_voice.agent.reaper_agent import TurnGuard, VoiceAgent


class Fake:
    def __init__(self, box, run=False):
        self.box, self.run, self.messages, self.n = box, run, [], 0

    def __call__(self, text):
        self.n += 1
        if self.run:
            self.box.run_log.append({"tool": "x"})
        return "done" if self.run else ""


def make(main_runs):
    box = SimpleNamespace(run_log=[])
    main, big = Fake(box, main_runs), Fake(box, True)
    built = []
    va = VoiceAgent(main, TurnGuard(), box=box, backup=lambda: built.append(1) or VoiceAgent(big, TurnGuard(), box=box))
    return va, main, big, built


def test_backup_runs_when_main_called_nothing():
    va, main, big, built = make(False)
    va("mute the kick")
    assert big.n == 1 and built == [1]
    assert main.n == 2          # first try + the existing nudge retry; then the backup


def test_backup_not_built_when_main_worked():
    va, main, big, built = make(True)
    va("mute the kick")
    assert big.n == 0 and built == []
