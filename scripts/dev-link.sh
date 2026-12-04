#!/usr/bin/env bash
# Symlink ./plugin into the Antigravity plugins dir for live development.
# Usage: scripts/dev-link.sh [--dry-run] [--unlink] [--force]
# macOS Bash 3.2 safe.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/plugin"
PLUGINS_DIR="${HOME}/.gemini/config/plugins"
DEST="$PLUGINS_DIR/hybrid-swarm"

dry=0; unlink=0; force=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=1 ;;
    --unlink) unlink=1 ;;
    --force) force=1 ;;
    -h|--help) sed -n '2,3p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

run() {
  if [ "$dry" -eq 1 ]; then echo "[dry-run] $*"; else "$@"; fi
}

if [ "$unlink" -eq 1 ]; then
  if [ -L "$DEST" ]; then
    run rm "$DEST"
    echo "Removed symlink $DEST"
  elif [ -e "$DEST" ]; then
    echo "$DEST exists and is not a symlink; refusing to remove." >&2
    exit 1
  else
    echo "Nothing to unlink at $DEST"
  fi
  exit 0
fi

[ -f "$SRC/plugin.json" ] || { echo "missing $SRC/plugin.json" >&2; exit 1; }

if [ -L "$DEST" ]; then
  run rm "$DEST"
elif [ -e "$DEST" ]; then
  if [ "$force" -eq 1 ]; then
    echo "--force: replacing non-symlink $DEST"
    run rm -rf "$DEST"
  else
    echo "$DEST exists and is not a symlink; use --force to replace it." >&2
    exit 1
  fi
fi

run mkdir -p "$PLUGINS_DIR"
run ln -s "$SRC" "$DEST"
if [ "$dry" -eq 1 ]; then
  echo "[dry-run] Would link $DEST -> $SRC"
else
  echo "Linked $DEST -> $SRC"
fi

if command -v agy >/dev/null 2>&1; then
  if [ "$dry" -eq 1 ]; then
    echo "[dry-run] agy plugin validate --strict $SRC"
  else
    agy plugin validate --strict "$SRC"
  fi
else
  echo "agy not on PATH; skipped validation."
fi
