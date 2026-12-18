#!/bin/bash
# Builds "REAPER Voice.app" (Apple Silicon, ad-hoc signed, NOT notarized) and a drag-to-Applications .dmg.
#
#   ./build_app.sh               build both        -> dist/REAPER Voice.app and dist/REAPER-Voice-<version>-arm64.dmg
#   ./build_app.sh --no-dmg      only the .app
#
# Needs: an Apple Silicon Mac, Xcode command line tools (clang, codesign, hdiutil) and uv (brew install uv).
# Works from a clean checkout. Needs the network (Python 3.13 and the wheels are downloaded). Takes a few minutes.
# Env: BUILD_DIR (scratch folder, default ./build, deleted at the end unless KEEP_BUILD=1)
set -eu

REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO"
DMG=1
for a in "$@"; do case "$a" in --no-dmg) DMG=0 ;; -h|--help) sed -n 2,9p "$0"; exit 0 ;; *) echo "unknown option $a"; exit 2 ;; esac; done

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nSTOP: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ] || die "build on an Apple Silicon Mac."
for t in clang codesign hdiutil uv; do command -v "$t" >/dev/null || die "$t not found (uv: brew install uv; the others: xcode-select --install)."; done

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
BUILD="${BUILD_DIR:-$REPO/build}"
DIST="$REPO/dist"
APP="$DIST/REAPER Voice.app"
RES="$APP/Contents/Resources"
DMGFILE="$DIST/REAPER-Voice-$VERSION-arm64.dmg"
rm -rf "$APP" "$BUILD"; mkdir -p "$BUILD" "$APP/Contents/MacOS" "$RES/repo"
export UV_CACHE_DIR="$BUILD/uv-cache"

say "1/6 Python 3.13 (python-build-standalone, with tkinter)"
UV_PYTHON_INSTALL_DIR="$BUILD/py" uv python install 3.13
PYSRC="$(ls -d "$BUILD"/py/cpython-3.13.*-macos-aarch64-none | head -1)"
cp -R "$PYSRC" "$RES/python"
PY="$RES/python/bin/python3.13"
"$PY" -c "import tkinter, sys; print(sys.version)"

say "2/6 Dependencies (no torch)"
uv pip install --python "$PY" --break-system-packages -r packaging/requirements-app.txt
uv pip install --python "$PY" --break-system-packages --no-deps mlx-whisper
uv pip install --python "$PY" --break-system-packages more-itertools tiktoken
# numba + llvmlite are 135 MB and only speed up word timestamps (unused): ship a stand-in (packaging/numba_stub)
cp -R packaging/numba_stub/numba "$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/numba"
SITE="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"

say "3/6 The project (same layout as the repo, so config paths and REAPER scripts work unchanged)"
mkdir -p "$RES/repo/.venv/bin"
cp -R src data reaper_side config.toml pyproject.toml "$RES/repo/"
# the app's default language model is the in-process MLX one
sed -i '' 's/^llm_backend = .*/llm_backend = "mlx"/' "$RES/repo/config.toml"
grep -q '^llm_backend = "mlx"' "$RES/repo/config.toml" || die "could not set llm_backend in the bundled config.toml"
ln -s ../../../python/bin/python3.13 "$RES/repo/.venv/bin/python"          # reaper_side/voice_launch.sh runs .venv/bin/python
echo "../../../../repo/src" > "$SITE/reaper_voice.pth"                      # relative to site-packages: the app can be moved
"$PY" -c "import reaper_voice.config as c; print('project at', c.ROOT)"

say "4/6 Slim down"
find "$RES" -name "__pycache__" -type d -prune -exec rm -rf {} +
rm -rf "$RES/python/lib/python3.13/test" "$RES/python/lib/python3.13/idlelib" "$RES/python/lib/python3.13/turtledemo" \
       "$RES/python/share" "$RES/python/include" "$SITE/pip" "$SITE/_pytest" 2>/dev/null || true
find "$SITE" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + 2>/dev/null || true
rm -rf "$RES/repo/tests" "$RES/repo/research"

say "5/6 Launcher, Info.plist, ad-hoc signature"
clang -arch arm64 -O2 -mmacosx-version-min=13.0 -o "$APP/Contents/MacOS/REAPER Voice" packaging/launcher.c
sed "s/@VERSION@/$VERSION/g" packaging/Info.plist > "$APP/Contents/Info.plist"
# Every Mach-O file must carry a signature on Apple Silicon. Ad-hoc ("-") needs no Apple account.
find "$APP" -type f \( -name "*.so" -o -name "*.dylib" -o -perm -u+x \) ! -path "*/MacOS/*" -print0 \
  | xargs -0 -n 50 sh -c 'for f in "$@"; do if file "$f" | grep -q "Mach-O"; then codesign --force --sign - "$f" 2>/dev/null; fi; done' _
codesign --force --sign - "$APP/Contents/MacOS/REAPER Voice"
codesign --force --sign - --identifier io.github.cuinnfey.reaper-voice "$APP"
codesign --verify --verbose=1 "$APP" || die "the ad-hoc signature does not verify"

if [ "$DMG" = 1 ]; then
  say "6/6 .dmg (drag the app onto Applications)"
  STAGE="$BUILD/dmg"; mkdir -p "$STAGE"
  cp -R "$APP" "$STAGE/"
  ln -s /Applications "$STAGE/Applications"
  rm -f "$DMGFILE"
  hdiutil create -volname "REAPER Voice" -srcfolder "$STAGE" -ov -format UDZO -fs HFS+ "$DMGFILE" >/dev/null
fi

[ "${KEEP_BUILD:-0}" = 1 ] || rm -rf "$BUILD"
say "Done"
du -sh "$APP"
[ "$DMG" = 1 ] && ls -lh "$DMGFILE"
echo "Not notarized: on another Mac, macOS blocks the first open. See README > Install for non-developers."
