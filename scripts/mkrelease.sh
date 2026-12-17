#!/usr/bin/env bash
set -euo pipefail

# Build the v1.2 source release: full toolchain tree + prebuilt native
# compiler for the host architecture. usage: mkrelease.sh [VERSION]

VERSION="${1:-1.2.0}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/dist"
NAME="mandela-v$VERSION"

[ -x "$ROOT/build/mandela-bin" ] || {
    echo "error: build/mandela-bin is missing; run 'make bootstrap' first" >&2
    exit 1
}

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/$NAME/prebuilt"
for f in src bootstrap spec tests bin scripts stdlib examples Makefile install.sh README.md README_EN.md; do
    cp -r "$ROOT/$f" "$STAGE/$NAME/$f"
done
ARCH="$(uname -m)"
case "$ARCH" in
    x86_64|amd64)  TAG="x86-64" ;;
    aarch64|arm64) TAG="arm64" ;;
    *)             TAG="unknown" ;;
esac
cp "$ROOT/build/mandela-bin" "$STAGE/$NAME/prebuilt/mandela-$TAG"

mkdir -p "$OUT"
tar -czf "$OUT/$NAME.tar.gz" -C "$STAGE" "$NAME"
echo "release: $OUT/$NAME.tar.gz (prebuilt compiler for $TAG)"
