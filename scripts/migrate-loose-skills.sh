#!/usr/bin/env bash
# Migrate loose ~/.gemini/config/skills/{model-delegate,hybrid-swarm,offload,cross-review}
# copies out of the way once the hybrid-swarm plugin is installed.
# Dry-run by default. Usage: scripts/migrate-loose-skills.sh [--apply] [--delete]
# Never touches unrelated skills or ~/.gemini/config/config.json. Bash 3.2 safe.
set -euo pipefail

CONFIG_DIR="${HOME}/.gemini/config"
SKILLS_DIR="$CONFIG_DIR/skills"
PLUGIN_DIR="$CONFIG_DIR/plugins/hybrid-swarm"
NAMES="model-delegate hybrid-swarm offload cross-review"

apply=0; delete=0
for arg in "$@"; do
  case "$arg" in
    --apply) apply=1 ;;
    --delete) delete=1 ;;
    -h|--help) sed -n '2,5p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -e "$PLUGIN_DIR/plugin.json" ]; then
  echo "hybrid-swarm plugin not installed or linked at $PLUGIN_DIR." >&2
  echo "Run 'agy plugin install ./plugin' or scripts/dev-link.sh first." >&2
  exit 1
fi

if [ "$apply" -eq 0 ]; then
  echo "DRY RUN (pass --apply to make changes)"
fi

stamp="$(date +%Y%m%d-%H%M%S)"
backup="$CONFIG_DIR/skills-backup-$stamp"
found=0

for name in $NAMES; do
  src="$SKILLS_DIR/$name"
  if [ ! -e "$src" ] && [ ! -L "$src" ]; then
    echo "- $name: not present, skipping"
    continue
  fi
  found=$((found + 1))
  if [ "$delete" -eq 1 ]; then
    echo "- $name: would DELETE $src"
    if [ "$apply" -eq 1 ]; then rm -rf "$src"; echo "  deleted"; fi
  else
    echo "- $name: would move $src -> $backup/$name"
    if [ "$apply" -eq 1 ]; then
      mkdir -p "$backup"
      mv "$src" "$backup/$name"
      echo "  moved"
    fi
  fi
done

if [ "$found" -eq 0 ]; then
  echo "No loose copies found; nothing to do."
elif [ "$apply" -eq 0 ]; then
  echo "Re-run with --apply to perform the above."
else
  echo "Done. Antigravity loads plugin skills automatically on the next turn."
fi
