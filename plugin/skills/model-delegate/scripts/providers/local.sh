#!/usr/bin/env bash
# local provider adapter: thin shim around ../lib/local_openai.py.
# Bash 3.2 safe (macOS). All logic lives in the Python helper.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HELPER="$SCRIPT_DIR/../lib/local_openai.py"

if ! command -v python3 >/dev/null 2>&1; then
  want_json=0
  for a in ${@+"$@"}; do
    if [[ "$a" == "--" ]]; then break; fi
    if [[ "$a" == "--json" ]]; then want_json=1; fi
  done
  echo "local: python3 not found in PATH" >&2
  if [[ $want_json -eq 1 ]]; then
    printf '%s\n' '{"ok": false, "provider": "local", "mode": null, "model": null, "session_id": null, "text": "", "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}, "error": {"code": "dependency_missing", "retryable": false, "failover": true, "message": "python3 not found in PATH"}, "raw": {}}'
  fi
  exit 127
fi

if [[ ! -f "$HELPER" ]]; then
  echo "local: helper not found: $HELPER" >&2
  exit 1
fi

exec python3 "$HELPER" ${@+"$@"}
