#!/usr/bin/env bash
set -euo pipefail


PREFIX="${1:-$HOME/.local}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$PREFIX/share/mandela"
BIN="$PREFIX/bin"

echo "Mandela installer -> $DEST"

## The release archive carries MANIFEST.sha256; tampered or truncated
## copies are refused before anything is built or copied.
if [ -f "$ROOT/MANIFEST.sha256" ]; then
    ( cd "$ROOT" && sha256sum --check --quiet MANIFEST.sha256 ) \
        || { echo "error: MANIFEST.sha256 verification failed for '$ROOT'" >&2; exit 1; }
    echo "checksum: MANIFEST.sha256 verified"
fi

command -v cc >/dev/null 2>&1 || {
    echo "error: a C compiler (cc/gcc/clang) is required to build mandela-bin" >&2
    exit 1
}
command -v python3 >/dev/null 2>&1 || {
    echo "error: python3 is required for the first build stage (python-hosted compiler)" >&2
    exit 1
}

mkdir -p "$DEST/build" "$BIN"

ARCH="$(uname -m)"
SRC_BIN=""
case "$ARCH" in
    x86_64|amd64)   [ -x "$ROOT/prebuilt/mandela-x86-64" ] && SRC_BIN="$ROOT/prebuilt/mandela-x86-64" ;;
    aarch64|arm64)  [ -x "$ROOT/prebuilt/mandela-arm64" ] && SRC_BIN="$ROOT/prebuilt/mandela-arm64" ;;
esac

if [ -n "$SRC_BIN" ]; then
    cp "$SRC_BIN" "$DEST/build/mandela-bin"
    echo "compiler: prebuilt binary for $ARCH"
else
    echo "compiler: no prebuilt binary for $ARCH, self-building from source (python-hosted first stage, then cc)"
    "$ROOT/bin/mandela" build "$ROOT/src/main.mnd" -o "$DEST/build/mandela-bin"
fi
"$DEST/build/mandela-bin" check "$ROOT/src/main.mnd"
echo "self-check of the compiler source: ok"

for d in src bootstrap spec tests bin stdlib; do
    rm -rf "$DEST/$d"
    cp -r "$ROOT/$d" "$DEST/$d"
done

ln -sfn "$DEST/bin/mandela" "$BIN/mandela"

"$DEST/bin/mandela" version

case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "note: add to PATH:  export PATH=\"$BIN:\$PATH\"" ;;
esac
echo "install complete: mandela, mandela check/run/build, spec and tests live in $DEST"
