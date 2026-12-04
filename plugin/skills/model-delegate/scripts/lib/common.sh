# shellcheck shell=bash
# Shared helpers for the model-delegate dispatcher and provider adapters.
# Source this file; do not execute it. Bash 3.2 safe (no declare -A / mapfile).

MD_EXIT_OK=0
MD_EXIT_EXECUTION_ERROR=1
MD_EXIT_INVALID_ARGS=2
MD_EXIT_AUTH_ERROR=10
MD_EXIT_RATE_LIMITED=11
MD_EXIT_BACKEND_UNAVAILABLE=12
MD_EXIT_UNSUPPORTED_CAPABILITY=13
MD_EXIT_DEPENDENCY_MISSING=127

# md_code_to_exit <error.code> -> numeric exit code
md_code_to_exit() {
  case "$1" in
    invalid_args) echo 2 ;;
    auth_error) echo 10 ;;
    rate_limited) echo 11 ;;
    backend_unavailable) echo 12 ;;
    unsupported_capability) echo 13 ;;
    dependency_missing) echo 127 ;;
    *) echo 1 ;;
  esac
}

# md_code_retryable <error.code> -> "true"/"false"
md_code_retryable() {
  case "$1" in
    backend_unavailable) echo true ;;
    *) echo false ;;
  esac
}

# md_code_failover <error.code> -> "true"/"false"
md_code_failover() {
  case "$1" in
    rate_limited | backend_unavailable | unsupported_capability | dependency_missing) echo true ;;
    *) echo false ;;
  esac
}

# md_json_escape <string> -> JSON string body (no surrounding quotes), single line.
md_json_escape() {
  printf '%s' "$1" \
    | LC_ALL=C tr -d '\000-\010\013-\037' \
    | tr '\n\t' '  ' \
    | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

# md_json_str_or_null <string> -> "escaped" or null
md_json_str_or_null() {
  if [[ -z "$1" ]]; then
    printf 'null'
  else
    printf '"%s"' "$(md_json_escape "$1")"
  fi
}

# md_valid_provider_name <name> -> 0 if safe to use as a provider filename stem.
md_valid_provider_name() {
  case "$1" in
    "" | _* | .* | */* | *[!A-Za-z0-9_.-]*) return 1 ;;
  esac
  return 0
}

# md_error_envelope <provider> <mode> <code> <message> -> normalized error JSON on stdout
md_error_envelope() {
  local provider="$1" mode="$2" code="$3" message="$4"
  printf '{"ok": false, "provider": %s, "mode": %s, "model": null, "session_id": null, "text": "", ' \
    "$(md_json_str_or_null "$provider")" "$(md_json_str_or_null "$mode")"
  printf '"usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}, '
  printf '"error": {"code": "%s", "retryable": %s, "failover": %s, "message": "%s"}, "raw": {}}\n' \
    "$code" "$(md_code_retryable "$code")" "$(md_code_failover "$code")" "$(md_json_escape "$message")"
}

# md_fail <provider> <mode> <json:true|false> <code> <message>
# Prints a concise message to stderr, the JSON envelope to stdout (if json), and exits.
md_fail() {
  local provider="$1" mode="$2" json="$3" code="$4" message="$5"
  echo "Error [${code}]: ${message}" >&2
  if [[ "$json" == true ]]; then
    md_error_envelope "$provider" "$mode" "$code" "$message"
  fi
  exit "$(md_code_to_exit "$code")"
}

# md_emit_check <provider> <ready:true|false> <code|""> <message> <json:true|false> [details_json]
# Prints a --check result. Returns (does not exit); caller exits with the right code.
md_emit_check() {
  local provider="$1" ready="$2" code="$3" message="$4" json="$5" details="${6:-}"
  [[ -n "$details" ]] || details="{}"
  if [[ "$json" == true ]]; then
    printf '{"ok": %s, "provider": "%s", "ready": %s, "code": %s, "message": "%s", "details": %s}\n' \
      "$ready" "$(md_json_escape "$provider")" "$ready" "$(md_json_str_or_null "$code")" \
      "$(md_json_escape "$message")" "$details"
  elif [[ "$ready" == true ]]; then
    echo "${provider}: ready - ${message}"
  else
    echo "${provider}: not ready (${code}) - ${message}" >&2
  fi
}
