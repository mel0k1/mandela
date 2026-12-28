#!/usr/bin/env bash
set -euo pipefail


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
for f in src bootstrap spec tests bin scripts stdlib examples Makefile install.sh README.md README_EN.md ROADMAP.md COMPAT.md TRUST.md MIGRATION.md LICENSE .github; do
    [ -e "$ROOT/$f" ] || continue
    cp -r "$ROOT/$f" "$STAGE/$NAME/$f"
done
ARCH="$(uname -m)"
case "$ARCH" in
    x86_64|amd64)  TAG="x86-64" ;;
    aarch64|arm64) TAG="arm64" ;;
    *)             TAG="unknown" ;;
esac
cp "$ROOT/build/mandela-bin" "$STAGE/$NAME/prebuilt/mandela-$TAG"

## Lockfile-like record of the archive contents; install.sh verifies it.
( cd "$STAGE/$NAME" && find . -type f ! -name MANIFEST.sha256 | sort | xargs sha256sum > MANIFEST.sha256 )

mkdir -p "$OUT"
tar -czf "$OUT/$NAME.tar.gz" -C "$STAGE" "$NAME"
( cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256" )
echo "release: $OUT/$NAME.tar.gz (prebuilt compiler for $TAG)"
echo "checksum: $OUT/$NAME.tar.gz.sha256, manifest inside the archive"
