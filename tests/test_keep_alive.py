import re

from reaper_voice.config import load_settings

# Ollama parses keep_alive as a Go duration ("30m") or a bare 0; a unitless "-1" is rejected with HTTP 400.
OLLAMA_DURATION = re.compile(r"^(-?\d+(\.\d+)?(ns|us|µs|ms|s|m|h))+$")


def test_default_keep_alive_is_ollama_valid():
    assert OLLAMA_DURATION.match(load_settings(env={}).llm_keep_alive)


def test_keep_alive_env_override_stays_string():
    assert load_settings(env={"REAPER_VOICE_LLM_KEEP_ALIVE": "1h"}).llm_keep_alive == "1h"
