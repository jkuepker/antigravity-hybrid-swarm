#!/usr/bin/env bash
# Adapter skeleton for model-delegate. Bash 3.2 safe.
#
# Files whose names start with "_" are ignored by `run.sh --list-providers` and
# `run.sh --check --all`. To add a provider: copy this file to providers/<name>.sh
# (no leading underscore), chmod +x, and fill in the TODOs.
#
# Contract (see AGENTS.md / docs/ADAPTER_CONTRACT.md):
#   Exit codes: 0 ok | 1 execution_error | 2 invalid_args | 10 auth_error | 11 rate_limited
#               12 backend_unavailable | 13 unsupported_capability | 127 dependency_missing
#   --json prints one normalized envelope on stdout (also on error); stderr gets a short
#   human message; the exit code matches the table above.
#   --check [--json] spends zero tokens and prints:
#     {"ok": bool, "provider": "<name>", "ready": bool, "code": str|null, "message": str, "details": {}}
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$(cd "${SCRIPT_DIR}/../lib" && pwd)"
# shellcheck source=../lib/common.sh
. "${LIB_DIR}/common.sh"

PROVIDER="template" # TODO: provider name (must match the filename stem)

usage() {
  cat <<'EOF'
Usage: <provider>.sh [options] [-- <extra provider args>]
       <provider>.sh --check [--json]

Options:
  --check                    Zero-token readiness check
  --mode <ask|review|edit>   Execution mode (default: review)
  --cwd <dir>                Working directory (default: .)
  --model <model>            Model alias or ID
  --effort <level>           low, medium, high, xhigh, max
  --resume <session_id>      Resume a session (implies --keep-session)
  --keep-session             Persist the session for later --resume
  --allow-bash <pattern>     Allow a Bash tool pattern (repeatable)
  --timeout <seconds>        Abort after N seconds (-> backend_unavailable, exit 12)
  --json                     Emit the normalized JSON envelope
  -p, --prompt <text>        Prompt text
  -f, --prompt-file <path>   Read prompt from file (otherwise stdin)
  -h, --help                 Show this help
EOF
}

mode="review"; cwd="."; model=""; effort=""; resume_id=""; timeout_s=""
keep_session=false; output_json=false; do_check=false
prompt=""; prompt_file=""
allow_bash=()
extra_args=()

for a in "$@"; do
  [[ "$a" == "--" ]] && break
  [[ "$a" == "--json" ]] && output_json=true
done

need_value() { # need_value <flag> <argc>
  [[ "$2" -ge 2 ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "missing value for $1"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) do_check=true; shift ;;
    --mode) need_value "$1" $#; mode="$2"; shift 2 ;;
    --cwd) need_value "$1" $#; cwd="$2"; shift 2 ;;
    --model) need_value "$1" $#; model="$2"; shift 2 ;;
    --effort) need_value "$1" $#; effort="$2"; shift 2 ;;
    --resume) need_value "$1" $#; resume_id="$2"; keep_session=true; shift 2 ;;
    --keep-session) keep_session=true; shift ;;
    --allow-bash) need_value "$1" $#; allow_bash+=("$2"); shift 2 ;;
    --timeout) need_value "$1" $#; timeout_s="$2"; shift 2 ;;
    --json) output_json=true; shift ;;
    -p | --prompt) need_value "$1" $#; prompt="$2"; shift 2 ;;
    -f | --prompt-file) need_value "$1" $#; prompt_file="$2"; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    --) shift; if [[ $# -gt 0 ]]; then extra_args+=("$@"); fi; break ;;
    *) md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "unknown option: $1" ;;
  esac
done

# ---- --check: verify dependencies/auth WITHOUT spending tokens -------------
if [[ "$do_check" == true ]]; then
  # TODO: replace with real checks. Examples:
  #   command -v mycli >/dev/null 2>&1 || { md_emit_check "$PROVIDER" false dependency_missing "mycli not found" "$output_json"; exit 127; }
  #   not logged in      -> md_emit_check ... false auth_error "..." ; exit 10
  #   endpoint unreachable -> md_emit_check ... false backend_unavailable "..." ; exit 12
  #   ready              -> md_emit_check "$PROVIDER" true "" "ready" "$output_json" '{"key": "value"}' ; exit 0
  md_emit_check "$PROVIDER" false unsupported_capability "template adapter is not implemented" "$output_json"
  exit 13
fi

# ---- Validate arguments (exit 2 / invalid_args) ----------------------------
case "$mode" in
  ask | review | edit) ;;
  *) md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "invalid --mode '${mode}'" ;;
esac
if [[ -n "$prompt_file" ]]; then
  [[ -f "$prompt_file" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "prompt file not found: $prompt_file"
  prompt="$(cat "$prompt_file")"
elif [[ -z "$prompt" && ! -t 0 ]]; then
  prompt="$(cat)"
fi
[[ -n "$prompt" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "empty prompt"
[[ -d "$cwd" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "working directory does not exist: $cwd"

# ---- Run the backend --------------------------------------------------------
# TODO: invoke the backend (honor $mode, $model, $effort, $resume_id, $timeout_s, allow_bash,
# extra_args), then map failures onto the exit codes above. On success with --json emit:
#   {"ok": true, "provider": "<name>", "mode": "<mode>", "model": "<model>|null",
#    "session_id": "<id>|null", "text": "...",
#    "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
#    "error": null, "raw": {}}
# Without --json print only the response text on stdout.
md_fail "$PROVIDER" "$mode" "$output_json" unsupported_capability "template adapter is not implemented"
