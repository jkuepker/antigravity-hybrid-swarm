#!/usr/bin/env bash
# Run the full offline check suite: bash -n, unittest, agy plugin validate.
# macOS Bash 3.2 safe.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "==> bash -n on shell scripts"
count=0
while IFS= read -r f; do
  bash -n "$f"
  count=$((count + 1))
done < <(find plugin scripts -type f -name '*.sh' | sort)
echo "    checked $count file(s)"

echo "==> python3 -m unittest discover"
python3 -m unittest discover -s tests -v

if command -v agy >/dev/null 2>&1; then
  echo "==> agy plugin validate --strict ./plugin"
  agy plugin validate --strict ./plugin
else
  echo "==> agy not on PATH; skipping plugin validation"
fi

echo "All checks passed."
