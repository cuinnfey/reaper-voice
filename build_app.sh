#!/bin/bash
# Builds "REAPER Voice.app" (Apple Silicon, ad-hoc signed, NOT notarized) and a drag-to-Applications .dmg.
#
#   ./build_app.sh               build both        -> dist/REAPER Voice.app and dist/REAPER-Voice-<version>-arm64.dmg
#   ./build_app.sh --no-dmg      only the .app
#
# Needs: an Apple Silicon Mac, Xcode command line tools (clang, codesign, hdiutil) and uv (brew install uv).
# Never run the built app's Python from dist/ (it would write files into the signed bundle): test a copy (ditto).
# Works from a clean checkout. Needs the network (Python 3.13 and the wheels are downloaded). Takes a few minutes.
# Env: BUILD_DIR (scratch folder, default ./build, deleted at the end unless KEEP_BUILD=1)
#      DIST_DIR (output folder, default ./dist)
#      OLLAMA_TGZ (a local copy of the pinned ollama-darwin.tgz; it is still checked against the checksum below)
set -eu

REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO"
DMG=1
for a in "$@"; do case "$a" in --no-dmg) DMG=0 ;; -h|--help) sed -n 2,9p "$0"; exit 0 ;; *) echo "unknown option $a"; exit 2 ;; esac; done

# The Ollama runtime inside the app (MIT). Pinned: the build stops if the download does not match the checksum.
# Source: https://github.com/ollama/ollama/releases/tag/v0.40.24  (checksum also listed in that release's sha256sum.txt)
OLLAMA_VERSION="0.40.24"
OLLAMA_URL="https://github.com/ollama/ollama/releases/download/v$OLLAMA_VERSION/ollama-darwin.tgz"
OLLAMA_SHA256="c80e7b0e96d5ba001f5c3a46c4d9eab36274c8a108c1523d093f68d0550a8eb1"
OLLAMA_LICENSE_URL="https://raw.githubusercontent.com/ollama/ollama/v$OLLAMA_VERSION/LICENSE"
OLLAMA_LICENSE_SHA256="5934ed2ce0d15154bcdb9c85203210abac0da4314af34081e36df4599f90b226"

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nSTOP: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ] || die "build on an Apple Silicon Mac."
for t in clang codesign hdiutil sips iconutil uv; do command -v "$t" >/dev/null || die "$t not found (uv: brew install uv; the others: xcode-select --install)."; done

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
BUILD="${BUILD_DIR:-$REPO/build}"
DIST="${DIST_DIR:-$REPO/dist}"
APP="$DIST/REAPER Voice.app"
RES="$APP/Contents/Resources"
DMGFILE="$DIST/REAPER-Voice-$VERSION-arm64.dmg"
rm -rf "$APP" "$BUILD"; mkdir -p "$BUILD" "$APP/Contents/MacOS" "$RES/repo"
export UV_CACHE_DIR="$BUILD/uv-cache"

say "1/7 Python 3.13 (python-build-standalone, with tkinter)"
UV_PYTHON_INSTALL_DIR="$BUILD/py" uv python install 3.13
PYSRC="$(ls -d "$BUILD"/py/cpython-3.13.*-macos-aarch64-none | head -1)"
cp -R "$PYSRC" "$RES/python"
PY="$RES/python/bin/python3.13"
"$PY" -c "import tkinter, sys; print(sys.version)"

say "2/7 Dependencies (no torch)"
uv pip install --python "$PY" --break-system-packages -r packaging/requirements-app.txt
uv pip install --python "$PY" --break-system-packages --no-deps mlx-whisper
uv pip install --python "$PY" --break-system-packages more-itertools tiktoken
# numba + llvmlite are 135 MB and only speed up word timestamps (unused): ship a stand-in (packaging/numba_stub)
cp -R packaging/numba_stub/numba "$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/numba"
SITE="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"

say "3/7 The project (same layout as the repo, so config paths and REAPER scripts work unchanged)"
mkdir -p "$RES/repo/.venv/bin"
cp -R src data reaper_side config.toml pyproject.toml "$RES/repo/"
# the app's default: a running Ollama, else the Ollama inside the app, else in-process MLX (see ollama_runtime.py)
sed -i '' 's/^llm_backend = .*/llm_backend = "auto"/' "$RES/repo/config.toml"
grep -q '^llm_backend = "auto"' "$RES/repo/config.toml" || die "could not set llm_backend in the bundled config.toml"
ln -s ../../../python/bin/python3.13 "$RES/repo/.venv/bin/python"          # reaper_side/voice_launch.sh runs .venv/bin/python
echo "../../../../repo/src" > "$SITE/reaper_voice.pth"                      # relative to site-packages: the app can be moved
"$PY" -c "import reaper_voice.config as c; print('project at', c.ROOT)"

say "4/7 Ollama $OLLAMA_VERSION (official arm64 release, checksum checked)"
TGZ="${OLLAMA_TGZ:-$BUILD/ollama-darwin.tgz}"
[ -f "$TGZ" ] || curl -fL --retry 3 -o "$TGZ" "$OLLAMA_URL"
[ "$(shasum -a 256 "$TGZ" | cut -d' ' -f1)" = "$OLLAMA_SHA256" ] || die "ollama-darwin.tgz does not match the pinned checksum."
OL="$RES/ollama"; mkdir -p "$OL" "$BUILD/ollama-x"
tar xzf "$TGZ" -C "$BUILD/ollama-x"
# Keep only what an Apple Silicon Mac runs: the arm64 `ollama` and `llama-server` (Metal is built in). The release also holds
# Intel (x86_64) libraries and CPU variants, a model quantizer, and two MLX runner folders (414 MB) that the llama
# models used here never load. Verified: qwen2.5:3b-instruct loads and answers without them.
for f in ollama llama-server; do lipo -archs "$BUILD/ollama-x/$f" | grep -q arm64 || die "$f has no arm64 slice"
  lipo -thin arm64 "$BUILD/ollama-x/$f" -output "$OL/$f" 2>/dev/null || cp "$BUILD/ollama-x/$f" "$OL/$f"; chmod 755 "$OL/$f"; done
NOTICES="$RES/ThirdPartyNotices"; mkdir -p "$NOTICES"
for f in "$BUILD"/ollama-x/*LICENSE; do case "$(basename "$f")" in MLX*|DLPACK*|XGRAMMAR*) ;; *) cp "$f" "$NOTICES/" ;; esac; done
curl -fL --retry 3 -o "$NOTICES/OLLAMA_LICENSE" "$OLLAMA_LICENSE_URL"
[ "$(shasum -a 256 "$NOTICES/OLLAMA_LICENSE" | cut -d' ' -f1)" = "$OLLAMA_LICENSE_SHA256" ] || die "Ollama LICENSE does not match the pinned checksum."
cp THIRD_PARTY_NOTICES.md "$NOTICES/"
"$OL/ollama" --version || true

say "5/7 Slim down"
find "$RES" -name "__pycache__" -type d -prune -exec rm -rf {} +
rm -rf "$RES/python/lib/python3.13/test" "$RES/python/lib/python3.13/idlelib" "$RES/python/lib/python3.13/turtledemo" \
       "$RES/python/share" "$RES/python/include" "$SITE/pip" "$SITE/_pytest" 2>/dev/null || true
find "$SITE" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + 2>/dev/null || true
rm -rf "$RES/repo/tests" "$RES/repo/research"
# Precompile everything now, BEFORE signing. Python must never write a .pyc into the signed app later: any new file
# breaks the seal and macOS then says "REAPER Voice is damaged". "unchecked-hash" pycs are never compared with the
# source file's date, so copying the app (dmg, drag to Applications) cannot make them look stale.
"$PY" -m compileall -q -j 4 --invalidation-mode unchecked-hash "$RES/python/lib" "$RES/repo/src" >/dev/null || true

say "6/7 Launcher, Info.plist, ad-hoc signature"
# App icon: drawn by packaging/make_art.py (Pillow), turned into AppIcon.icns with sips and iconutil. Added before signing.
mkdir -p "$BUILD/art"
uv venv --quiet "$BUILD/artenv"
uv pip install --quiet --python "$BUILD/artenv/bin/python" -r packaging/requirements-dmg.txt
"$BUILD/artenv/bin/python" packaging/make_art.py "$BUILD/art" >/dev/null
ICONSET="$BUILD/art/AppIcon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$BUILD/art/icon_1024.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$BUILD/art/icon_1024.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$BUILD/art/AppIcon.icns"
cp "$BUILD/art/AppIcon.icns" "$RES/AppIcon.icns"
clang -arch arm64 -O2 -mmacosx-version-min=13.0 -o "$APP/Contents/MacOS/REAPER Voice" packaging/launcher.c
sed "s/@VERSION@/$VERSION/g" packaging/Info.plist > "$APP/Contents/Info.plist"
# Every Mach-O file must carry a signature on Apple Silicon. Ad-hoc ("-") needs no Apple account.
find "$APP" -type f \( -name "*.so" -o -name "*.dylib" -o -perm -u+x \) ! -path "*/MacOS/*" -print0 \
  | xargs -0 -n 50 sh -c 'for f in "$@"; do if file "$f" | grep -q "Mach-O"; then codesign --force --sign - "$f" 2>/dev/null; fi; done' _
codesign --force --sign - "$APP/Contents/MacOS/REAPER Voice"
codesign --force --sign - --identifier io.github.cuinnfey.reaper-voice "$APP"
# Build gate: a sealed app that does not verify shows "damaged" on every other Mac.
codesign --verify --deep --strict --verbose=1 "$APP" || die "the ad-hoc signature does not verify (deep, strict)"

if [ "$DMG" = 1 ]; then
  say "7/7 .dmg (drag the app onto Applications: dmgbuild writes the window layout, no Finder or AppleScript)"
  STAGE="$BUILD/dmg"; mkdir -p "$STAGE"
  ditto "$APP" "$STAGE/REAPER Voice.app"
  codesign --verify --deep --strict "$STAGE/REAPER Voice.app" || die "the staged copy does not verify"
  rm -f "$DMGFILE"
  "$BUILD/artenv/bin/dmgbuild" -s packaging/dmg_settings.py -D app="$STAGE/REAPER Voice.app" -D art="$BUILD/art" \
    -D icns="$BUILD/art/AppIcon.icns" "REAPER Voice" "$DMGFILE" >/dev/null
  # Gate: the app inside the finished dmg must verify too.
  MNT="$BUILD/mnt"; mkdir -p "$MNT"
  hdiutil attach "$DMGFILE" -mountpoint "$MNT" -nobrowse -readonly -quiet
  codesign --verify --deep --strict "$MNT/REAPER Voice.app" && echo "dmg app verifies" || { hdiutil detach "$MNT" -quiet; die "the app inside the dmg does not verify"; }
  hdiutil detach "$MNT" -quiet
fi

[ "${KEEP_BUILD:-0}" = 1 ] || rm -rf "$BUILD"
say "Done"
du -sh "$APP"
[ "$DMG" = 1 ] && ls -lh "$DMGFILE"
echo "Not notarized: on another Mac, macOS blocks the first open. See README > Install for non-developers."
