#!/usr/bin/env bash
set -euo pipefail

# Mandela v1.2 installer. Default installation path: self-build the
# compiler from source; a prebuilt binary shipped in the release package
# is used only when it matches this machine's architecture.
# usage: install.sh [PREFIX]   (default: ~/.local)

PREFIX="${1:-$HOME/.local}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$PREFIX/share/mandela"
BIN="$PREFIX/bin"

echo "Mandela v1.2 installer -> $DEST"

command -v python3 >/dev/null 2>&1 || {
    echo "error: python3 is required to build and run the toolchain" >&2
    exit 1
}
command -v cc >/dev/null 2>&1 || {
    echo "error: a C compiler (cc/gcc/clang) is required to build mandela-bin" >&2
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
    echo "compiler: no prebuilt binary for $ARCH, self-building from source"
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
