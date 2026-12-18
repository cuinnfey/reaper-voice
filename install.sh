#!/bin/bash
# reaper-voice installer. macOS on Apple Silicon only. Safe to run again: a re-run upgrades.
#
#   ./install.sh                 install or upgrade
#   ./install.sh --uninstall     remove what this script added to REAPER (shows the list first; --yes skips the question)
#
# Options: --no-pip  --no-ollama  --no-scan  --no-selftest
# Env: REAPER_RESOURCE_PATH (REAPER's resource folder, default ~/Library/Application Support/REAPER),
#      REAPER_VOICE_HOME (your data folder, default ~/.reaper_voice)
set -u

REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO" || exit 1
PY_VERSION="3.13"
RES="${REAPER_RESOURCE_PATH:-$HOME/Library/Application Support/REAPER}"
VENV_PY="$REPO/.venv/bin/python"
DO_PIP=1; DO_OLLAMA=1; DO_SCAN=1; DO_SELFTEST=1; UNINSTALL=0; YES=""
for a in "$@"; do
  case "$a" in
    --uninstall) UNINSTALL=1 ;;
    --yes) YES="--yes" ;;
    --no-pip) DO_PIP=0 ;;
    --no-ollama) DO_OLLAMA=0 ;;
    --no-scan) DO_SCAN=0 ;;
    --no-selftest) DO_SELFTEST=0 ;;
    -h|--help) sed -n 2,10p "$0"; exit 0 ;;
    *) echo "Unknown option: $a (see ./install.sh --help)"; exit 2 ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nSTOP: %s\n' "$*" >&2; exit 1; }

# ---- 0. this Mac -------------------------------------------------------------------------
[ "$(uname -s)" = "Darwin" ] || die "reaper-voice installs on macOS only (this is $(uname -s))."
[ "$(uname -m)" = "arm64" ] || die "reaper-voice needs an Apple Silicon Mac (this is $(uname -m)). The speech model runs on MLX, which is Apple Silicon only."

# ---- uninstall ---------------------------------------------------------------------------
if [ "$UNINSTALL" = 1 ]; then
  say "Uninstall"
  if [ -x "$VENV_PY" ]; then PYX="$VENV_PY"; else PYX="python3"; fi
  PYTHONPATH="$REPO/src" "$PYX" -m reaper_voice.setup.install_reaper uninstall --resource "$RES" $YES
  exit $?
fi

# ---- 1. Python 3.13 ----------------------------------------------------------------------
say "Python $PY_VERSION"
find_python() {
  for c in "python$PY_VERSION" /opt/homebrew/bin/python$PY_VERSION /usr/local/bin/python$PY_VERSION; do
    if command -v "$c" >/dev/null 2>&1; then command -v "$c"; return 0; fi
  done
  return 1
}
if [ -x "$VENV_PY" ]; then
  have="$("$VENV_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  [ "$have" = "$PY_VERSION" ] || die ".venv uses Python $have, not $PY_VERSION. Move it away (mv .venv .venv-old) and run ./install.sh again."
  echo ".venv exists (Python $have): kept."
else
  PY="$(find_python)" || PY=""
  if [ -z "$PY" ]; then
    if command -v brew >/dev/null 2>&1; then
      echo "Installing python@$PY_VERSION with Homebrew..."
      brew install "python@$PY_VERSION" || die "brew install python@$PY_VERSION failed."
      PY="$(find_python)" || die "Python $PY_VERSION still not found after brew install."
    else
      die "Python $PY_VERSION not found and Homebrew is not installed. Install Python $PY_VERSION from https://www.python.org/downloads/macos/ (Python 3.14 and newer lack some wheels), then run ./install.sh again."
    fi
  fi
  echo "Using $PY"
  "$PY" -m venv "$REPO/.venv" || die "Could not create the venv."
fi

# ---- 2. Python packages ------------------------------------------------------------------
if [ "$DO_PIP" = 1 ]; then
  say "Python packages (about 1.5 GB, a few minutes the first time)"
  "$VENV_PY" -m pip install --upgrade pip >/dev/null 2>&1
  "$VENV_PY" -m pip install -e ".[audio,dev]" || die "pip install failed. Fix the error above and run ./install.sh again."
else
  say "Python packages: skipped (--no-pip)"
fi

# ---- 3. Ollama ---------------------------------------------------------------------------
MODEL="$("$VENV_PY" -c 'from reaper_voice.config import load_settings; print(load_settings().llm_model)' 2>/dev/null || echo "qwen2.5:3b-instruct")"
if [ "$DO_OLLAMA" = 1 ]; then
  say "Ollama (model: $MODEL)"
  if command -v ollama >/dev/null 2>&1 || [ -d /Applications/Ollama.app ]; then
    OLLAMA="$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)"
    if ollama list >/dev/null 2>&1 || "$OLLAMA" list >/dev/null 2>&1; then
      "$OLLAMA" pull "$MODEL" || echo "Could not pull $MODEL. Run 'ollama pull $MODEL' yourself."
    else
      echo "Ollama is installed but not running. Open the Ollama app (or run 'ollama serve'), then run: ollama pull $MODEL"
    fi
  else
    echo "Ollama is not installed. Download it from https://ollama.com/download , open it once, then run: ollama pull $MODEL"
  fi
else
  say "Ollama: skipped (--no-ollama)"
fi

# ---- 4. REAPER scripts, actions, autostart -----------------------------------------------
say "REAPER ($RES)"
if [ ! -d "$RES" ]; then
  echo "REAPER resource folder not found. Start REAPER once (or set REAPER_RESOURCE_PATH), then run ./install.sh again."
else
  "$VENV_PY" -m reaper_voice.setup.install_reaper install --resource "$RES" || die "Could not install the REAPER scripts."
fi

# ---- 5. First-run plugin scan ------------------------------------------------------------
if [ "$DO_SCAN" = 1 ] && [ -d "$RES" ]; then
  say "Plugin scan (reads REAPER's plugin caches, writes only to your data folder)"
  "$VENV_PY" -m reaper_voice.setup.scan_plugins --resource "$RES" || echo "Plugin scan did not run. Open REAPER once so it scans your plugins, then run: .venv/bin/python -m reaper_voice.setup.scan_plugins"
fi

# ---- 6. Self-test ------------------------------------------------------------------------
TEST_RESULT="not run"
if [ "$DO_SELFTEST" = 1 ] && [ "$DO_PIP" = 1 ]; then
  say "Self-test"
  if "$VENV_PY" -m pytest -q -m "not llm and not stt"; then TEST_RESULT="passed"; else TEST_RESULT="FAILED (see above)"; fi
fi

# ---- 7. What is left ---------------------------------------------------------------------
say "Done. Self-test: $TEST_RESULT"
cat <<EOF
What is left to do by hand:
  1. In REAPER, add a toolbar button for the action "Custom: reaper_voice_toggle.lua"
     (right-click a toolbar > Customize toolbar > Add... > pick the action).
  2. Give "Custom: reaper_voice_talk.lua" a keyboard shortcut (Actions > Show action list > Add shortcut).
  3. First click on the button: macOS asks for microphone access for REAPER. Allow it.
  4. Voice control needs Ollama running with the model "$MODEL".
Start a voice session from the toolbar button. Typed test without REAPER: $REPO/.venv/bin/reaper-voice
Your data (aliases, plugin defaults, logs): ${REAPER_VOICE_HOME:-$HOME/.reaper_voice}
Remove everything this script added to REAPER: ./install.sh --uninstall
EOF
