#!/bin/bash
# Tidy the repo's build leftovers. Prints what it would remove and asks first, unless --yes.
#
#   ./clean.sh           list, then ask
#   ./clean.sh --yes     list and remove without asking
#   ./clean.sh --list    only list
#
# Removes:  build/scratch/* older than 1 day (files and folders), except the *_DONE.md notes
#           dist/*       older than 1 day (old app builds and dmgs)
#           release/     every .dmg except the newest, and release/*.app older than 1 day (NOTES.md and SHA256SUMS stay)
# Never touches: ~/.reaper_voice (your data), src, tests, data, anything outside this folder, or a path that is a symlink.
# Env: CLEAN_ROOT (a folder to clean instead of this repo; used by the tests)
set -eu

ROOT="${CLEAN_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
MODE=ask
for a in "$@"; do case "$a" in --yes) MODE=yes ;; --list) MODE=list ;; -h|--help) sed -n 2,13p "$0"; exit 0 ;; *) echo "unknown option $a"; exit 2 ;; esac; done
[ -d "$ROOT" ] || { echo "no such folder: $ROOT"; exit 1; }
cd "$ROOT"

LIST="$(mktemp -t reaper-voice-clean.XXXXXX)"
trap 'rm -f "$LIST"' EXIT

# one path per line (NUL separated); only direct children of the three folders, old enough, not symlinks
if [ -d build/scratch ]; then
  find build/scratch -mindepth 1 -maxdepth 1 ! -type l -mtime +1 ! -name '*_DONE.md' -print0 >> "$LIST"
fi
if [ -d dist ]; then
  find dist -mindepth 1 -maxdepth 1 ! -type l -mtime +1 -print0 >> "$LIST"
fi
if [ -d release ]; then
  newest="$(ls -t release/*.dmg 2>/dev/null | head -1 || true)"
  find release -mindepth 1 -maxdepth 1 ! -type l -name '*.dmg' ! -path "${newest:-/nonexistent}" -print0 >> "$LIST"
  find release -mindepth 1 -maxdepth 1 ! -type l -name '*.app' -mtime +1 -print0 >> "$LIST"
fi

count="$(tr -cd '\0' < "$LIST" | wc -c | tr -d ' ')"
if [ "$count" = 0 ]; then echo "Nothing to remove."; exit 0; fi

echo "Would remove $count item(s) under $ROOT:"
total=0
while IFS= read -r -d '' p; do
  kb="$(du -sk "$p" 2>/dev/null | cut -f1)"; total=$((total + ${kb:-0}))
  printf '  %8s KB  %s\n' "${kb:-0}" "$p"
done < "$LIST"
printf 'About %s MB.\n' "$((total / 1024))"
[ "$MODE" = list ] && exit 0
if [ "$MODE" = ask ]; then
  printf 'Remove them? [y/N] '
  read -r ans || ans=n
  case "$ans" in y|Y|yes|YES) ;; *) echo "Nothing removed."; exit 0 ;; esac
fi
while IFS= read -r -d '' p; do
  case "$p" in build/scratch/*|dist/*|release/*) rm -R -- "$p" && echo "removed $p" ;; *) echo "skipped $p" ;; esac
done < "$LIST"
echo "Done."
