#!/usr/bin/env bash
# Provider-agnostic model-delegate dispatcher. Bash 3.2 safe.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "${SCRIPT_DIR}/lib/common.sh"

PROVIDERS_DIR="${MODEL_DELEGATE_PROVIDERS_DIR:-${SCRIPT_DIR}/providers}"
DEFAULT_PROVIDER="${MODEL_DELEGATE_DEFAULT_PROVIDER:-claude}"

usage() {
  cat <<'EOF'
Usage:
  run.sh [--provider <name>] [options] [-- <provider-specific args>]
  run.sh --list-providers [--json]
  run.sh --check [--provider <name> | --all] [--json]

Provider-agnostic delegation dispatcher. Delegates to providers/<name>.sh.

Dispatcher options:
  --provider <name>   Target provider adapter (default: $MODEL_DELEGATE_DEFAULT_PROVIDER or claude)
  --list-providers    List discovered providers (names starting with _ are skipped)
  --check             Zero-token readiness check (single provider, or --all)
  --all               With --check: check every provider; always exits 0 with a JSON summary
  --json              Emit normalized JSON
  -h, --help          Show help (use `--provider <name> --help` for provider flags)

Exit codes: 0 ok, 1 execution_error, 2 invalid_args, 10 auth_error, 11 rate_limited,
            12 backend_unavailable, 13 unsupported_capability, 127 dependency_missing
EOF
}

# Print sorted names of executable, non-underscore providers, one per line.
discover_providers() {
  local f name
  for f in "${PROVIDERS_DIR}"/*.sh; do
    [[ -e "$f" && -x "$f" ]] || continue
    name="$(basename "$f" .sh)"
    case "$name" in _*) continue ;; esac
    printf '%s\n' "$name"
  done | LC_ALL=C sort
}

provider=""
mode=""
want_json=false
want_list=false
want_check=false
want_all=false
want_help=false
pass_args=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --provider)
      if [[ $# -lt 2 ]]; then
        md_fail "${provider:-$DEFAULT_PROVIDER}" "$mode" "$want_json" invalid_args "missing value for --provider"
      fi
      provider="$2"
      shift 2
      ;;
    --list-providers) want_list=true; shift ;;
    --check) want_check=true; pass_args+=("$1"); shift ;;
    --all) want_all=true; shift ;;
    --json) want_json=true; pass_args+=("$1"); shift ;;
    -h | --help) want_help=true; shift ;;
    --mode)
      [[ $# -ge 2 ]] && mode="$2"
      pass_args+=("$1")
      shift
      if [[ $# -gt 0 ]]; then pass_args+=("$1"); shift; fi
      ;;
    --cwd | --model | --effort | --resume | --allow-bash | --timeout | -p | --prompt | -f | --prompt-file)
      # Value-taking flags: consume the value so it is never mistaken for a dispatcher flag.
      pass_args+=("$1")
      shift
      if [[ $# -gt 0 ]]; then pass_args+=("$1"); shift; fi
      ;;
    --)
      pass_args+=("$@")
      break
      ;;
    *)
      pass_args+=("$1")
      shift
      ;;
  esac
done

if [[ "$want_list" == true ]]; then
  names=()
  while IFS= read -r line; do
    [[ -n "$line" ]] && names+=("$line")
  done < <(discover_providers)
  if [[ "$want_json" == true ]]; then
    out=""
    if [[ ${#names[@]} -gt 0 ]]; then
      for n in "${names[@]}"; do
        [[ -n "$out" ]] && out="${out}, "
        out="${out}\"$(md_json_escape "$n")\""
      done
    fi
    printf '{"providers": [%s]}\n' "$out"
  elif [[ ${#names[@]} -gt 0 ]]; then
    printf '%s\n' "${names[@]}"
  fi
  exit 0
fi

if [[ "$want_help" == true ]]; then
  if [[ -n "$provider" ]]; then
    pass_args=(--help)
  else
    usage
    provider="$DEFAULT_PROVIDER"
    if [[ -x "${PROVIDERS_DIR}/${provider}.sh" ]] && md_valid_provider_name "$provider"; then
      echo ""
      echo "Default provider (${provider}) options:"
      exec "${PROVIDERS_DIR}/${provider}.sh" --help
    fi
    exit 0
  fi
fi

if [[ "$want_check" == true && "$want_all" == true ]]; then
  if [[ -n "$provider" ]]; then
    md_fail "$provider" "" "$want_json" invalid_args "--all cannot be combined with --provider"
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    md_fail "" "" "$want_json" dependency_missing "python3 not found in PATH"
  fi
  names=()
  while IFS= read -r line; do
    [[ -n "$line" ]] && names+=("$line")
  done < <(discover_providers)
  python3 - "$PROVIDERS_DIR" "$want_json" ${names[@]+"${names[@]}"} <<'PY'
import json, os, subprocess, sys

providers_dir = sys.argv[1]
want_json = sys.argv[2] == "true"
names = sys.argv[3:]
providers, ready = {}, []
for name in names:
    entry = {"ready": False, "code": "execution_error",
             "message": "adapter produced no valid JSON from --check --json", "details": {}}
    adapter = os.path.join(providers_dir, name + ".sh")
    try:
        proc = subprocess.run(
            [adapter, "--check", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        raw = proc.stdout.decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else None
        if isinstance(data, dict):
            is_ready = bool(data.get("ready", data.get("ok", False)))
            details = data.get("details")
            entry = {
                "ready": is_ready,
                "code": None if is_ready else (data.get("code") or "execution_error"),
                "message": str(data.get("message") or ""),
                "details": details if isinstance(details, dict) else {},
            }
    except subprocess.TimeoutExpired:
        entry = {"ready": False, "code": "backend_unavailable",
                 "message": "provider --check timed out after 30s", "details": {}}
    except (OSError, ValueError):
        pass
    providers[name] = entry
    if entry["ready"]:
        ready.append(name)

if want_json:
    print(json.dumps({"ok": True, "ready_providers": ready, "providers": providers}))
else:
    if not names:
        print("No providers discovered.")
    for name in names:
        e = providers[name]
        if e["ready"]:
            print("%s: ready - %s" % (name, e["message"]))
        else:
            print("%s: not ready (%s) - %s" % (name, e["code"], e["message"]))
PY
  exit 0
fi

provider="${provider:-$DEFAULT_PROVIDER}"

if ! md_valid_provider_name "$provider"; then
  md_fail "$provider" "$mode" "$want_json" invalid_args "invalid provider name '${provider}'"
fi

adapter="${PROVIDERS_DIR}/${provider}.sh"
if [[ ! -x "$adapter" ]]; then
  available="$(discover_providers | tr '\n' ' ')"
  md_fail "$provider" "$mode" "$want_json" invalid_args \
    "unknown or non-executable provider '${provider}' (available: ${available:-none})"
fi

exec "$adapter" ${pass_args[@]+"${pass_args[@]}"}
