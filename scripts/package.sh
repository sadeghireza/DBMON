#!/usr/bin/env bash
# Build the web bundle and the self-contained source archive.
#
# Usage:
#   scripts/package.sh              # build, write to release/
#   scripts/package.sh --no-build   # reuse the current web/dist
#   scripts/package.sh /tmp/out     # build, write to /tmp/out
#
# The output is deterministic: the same source gives the same sha256.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BUILD=1
if [[ "${1:-}" == "--no-build" ]]; then
  BUILD=0
  shift
fi
OUT="${1:-release}"
mkdir -p "$OUT"

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -n 1)"
if [[ -z "$VERSION" ]]; then
  echo "Cannot read the version from pyproject.toml." >&2
  exit 1
fi

if [[ "$BUILD" == "1" ]]; then
  if [[ ! -x web/node_modules/.bin/vite ]]; then
    (cd web && npm ci)
  fi
  (cd web && npm run build)
fi

if [[ ! -f web/dist/index.html || ! -f web/dist/m/index.html ]]; then
  echo "web/dist is not complete. Run npm run build first." >&2
  exit 1
fi

# Fixed timestamp and sorted names make the archives reproducible.
export SOURCE_DATE_EPOCH=315532800
TAR_OPTS=(
  --sort=name
  --mtime="@${SOURCE_DATE_EPOCH}"
  --owner=0
  --group=0
  --numeric-owner
  --mode='u+rwX,go+rX,go-w'
  --exclude='__pycache__'
  --exclude='*.pyc'
  --exclude='.git'
  --exclude='node_modules'
  --exclude='.venv'
)

SRC="$OUT/dbmon-${VERSION}-src.tar.gz"
WEB="$OUT/dbmon-${VERSION}-web.tar.gz"

tar "${TAR_OPTS[@]}" -cf - \
  app alembic alembic.ini pyproject.toml README.md CHANGELOG.md LICENSE deploy docs scripts web \
  | gzip -n -9 > "$SRC"

tar "${TAR_OPTS[@]}" -C web -cf - dist \
  | gzip -n -9 > "$WEB"

echo "Built:"
for file in "$SRC" "$WEB"; do
  printf '  %s  %s bytes\n' "$(sha256sum "$file" | cut -d' ' -f1)" "$(wc -c < "$file")"
  printf '    %s\n' "$file"
done
