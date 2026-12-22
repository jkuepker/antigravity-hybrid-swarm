#!/usr/bin/env bash
# Claude Code provider adapter for model-delegate. Bash 3.2 safe.
#
# Safety invariants: always `env -u ANTHROPIC_API_KEY` (OAuth subscription only),
# always `--permission-prompts none`, `--safe-mode` unless --full-env, never `--bare`.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$(cd "${SCRIPT_DIR}/../lib" && pwd)"
# shellcheck source=../lib/common.sh
. "${LIB_DIR}/common.sh"

PROVIDER="claude"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"

usage() {
  cat <<'EOF'
Usage: claude.sh [options] [-- <extra claude args>]
       claude.sh --check [--json]

Claude Code provider adapter for `model-delegate`. Runs the local official
`claude -p` CLI using the user's Claude subscription OAuth session (unsets
ANTHROPIC_API_KEY and never passes --bare).

Options:
  --check                    Zero-token readiness check (`claude auth status`)
  --mode <ask|review|edit>   Execution mode (default: review)
  --cwd <dir>                Working directory for claude (default: .)
  --model <model>            Claude model alias or ID (e.g. sonnet, opus)
  --effort <level>           Effort level: low, medium, high, xhigh, max
  --resume <session_id>      Resume a previous delegated session (implies --keep-session)
  --keep-session             Persist session so it can be resumed later
  --allow-bash <pattern>     Allow a Bash tool pattern (repeatable), e.g. "Bash(pytest *)"
  --timeout <seconds>        Kill claude and fail with backend_unavailable after N seconds
  --full-env                 Load Claude Code plugins/MCP/hooks/CLAUDE.md (omits --safe-mode;
                             much higher token overhead per cold start)
  --json                     Emit the normalized JSON envelope
  -p, --prompt <text>        Prompt text (if omitted with no -f, reads stdin)
  -f, --prompt-file <path>   Read prompt from file
  -h, --help                 Show this help

Exit codes: 0 ok, 1 execution_error, 2 invalid_args, 10 auth_error, 11 rate_limited,
            12 backend_unavailable, 13 unsupported_capability, 127 dependency_missing
EOF
}

mode="review"
cwd="."
model=""
effort=""
resume_id=""
keep_session=false
full_env=false
output_json=false
do_check=false
timeout_s=""
prompt=""
has_prompt=false
prompt_file=""
allow_bash=()
extra_args=()

# Pre-scan for --json so even argument errors can emit an envelope.
skip_next=false
for a in "$@"; do
  if [[ "$skip_next" == true ]]; then skip_next=false; continue; fi
  case "$a" in
    --) break ;;
    -p|--prompt) skip_next=true ;;
    --json) output_json=true ;;
  esac
done

need_value() { # need_value <flag> <argc>
  if [[ "$2" -lt 2 ]]; then
    md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "missing value for $1"
  fi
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
    --full-env) full_env=true; shift ;;
    --json) output_json=true; shift ;;
    -p | --prompt) need_value "$1" $#; prompt="$2"; has_prompt=true; shift 2 ;;
    -f | --prompt-file) need_value "$1" $#; prompt_file="$2"; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    --)
      shift
      if [[ $# -gt 0 ]]; then extra_args+=("$@"); fi
      break
      ;;
    *)
      md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "unknown option: $1"
      ;;
  esac
done

# Resolve the binary to an absolute path (we may chdir via --cwd).
resolve_bin() {
  local p
  p="$(command -v "$CLAUDE_BIN" 2>/dev/null)" || return 1
  case "$p" in
    /*) printf '%s' "$p" ;;
    */*) printf '%s/%s' "$(cd "$(dirname "$p")" && pwd)" "$(basename "$p")" ;;
    *) printf '%s' "$p" ;;
  esac
}

# ---------------------------------------------------------------- --check
if [[ "$do_check" == true ]]; then
  if ! command -v python3 >/dev/null 2>&1; then
    md_emit_check "$PROVIDER" false dependency_missing "python3 not found in PATH" "$output_json"
    exit 127
  fi
  if ! bin_path="$(resolve_bin)"; then
    md_emit_check "$PROVIDER" false dependency_missing "'${CLAUDE_BIN}' CLI not found in PATH" "$output_json"
    exit 127
  fi
  check_flags=(--claude-bin "$bin_path")
  [[ "$output_json" == true ]] && check_flags+=(--json)
  rc=0
  python3 "${LIB_DIR}/normalize_claude.py" check ${check_flags[@]+"${check_flags[@]}"} \
    -- env -u ANTHROPIC_API_KEY "$bin_path" auth status || rc=$?
  exit "$rc"
fi

# ---------------------------------------------------------------- run
case "$mode" in
  ask | review | edit) ;;
  *) md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "invalid --mode '${mode}' (expected ask, review, or edit)" ;;
esac
case "$effort" in
  "" | low | medium | high | xhigh | max) ;;
  *) md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "invalid --effort '${effort}' (expected low, medium, high, xhigh, max)" ;;
esac
if [[ -n "$timeout_s" ]]; then
  case "$timeout_s" in
    *[!0-9]* | 0*) md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "--timeout must be a positive integer (seconds)" ;;
  esac
fi

if [[ "$has_prompt" == true && -n "$prompt_file" ]]; then
  md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "use only one of --prompt / --prompt-file"
fi
if [[ -n "$prompt_file" ]]; then
  [[ -f "$prompt_file" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "prompt file not found: $prompt_file"
  prompt="$(cat "$prompt_file")"
elif [[ "$has_prompt" == false ]]; then
  if [[ -t 0 ]]; then
    md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "provide --prompt, --prompt-file, or pipe the prompt via stdin"
  fi
  prompt="$(cat)"
fi
[[ -n "$prompt" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "empty prompt"

[[ -d "$cwd" ]] || md_fail "$PROVIDER" "$mode" "$output_json" invalid_args "working directory does not exist: $cwd"

command -v python3 >/dev/null 2>&1 || md_fail "$PROVIDER" "$mode" "$output_json" dependency_missing "python3 not found in PATH"
bin_path="$(resolve_bin)" || md_fail "$PROVIDER" "$mode" "$output_json" dependency_missing "'${CLAUDE_BIN}' CLI not found in PATH"

# Always request JSON from claude so errors can be classified; the normalizer
# renders plain text itself when --json was not requested.
cmd=(env -u ANTHROPIC_API_KEY "$bin_path" -p --permission-prompts none)
[[ "$full_env" == true ]] || cmd+=(--safe-mode)
cmd+=(--output-format json)
[[ "$keep_session" == true ]] || cmd+=(--no-session-persistence)
[[ -z "$model" ]] || cmd+=(--model "$model")
[[ -z "$effort" ]] || cmd+=(--effort "$effort")
[[ -z "$resume_id" ]] || cmd+=(--resume "$resume_id")

case "$mode" in
  ask)
    cmd+=(--tools "")
    ;;
  review)
    cmd+=(--permission-mode plan)
    if [[ ${#allow_bash[@]} -gt 0 ]]; then
      allowed="Read,Glob,Grep"
      for pat in "${allow_bash[@]}"; do allowed="${allowed},${pat}"; done
      cmd+=(--tools "Read,Glob,Grep,Bash" --allowedTools "$allowed")
    else
      cmd+=(--tools "Read,Glob,Grep")
    fi
    ;;
  edit)
    cmd+=(--permission-mode acceptEdits)
    if [[ ${#allow_bash[@]} -gt 0 ]]; then
      allowed="Read,Glob,Grep,Edit,Write"
      for pat in "${allow_bash[@]}"; do allowed="${allowed},${pat}"; done
      cmd+=(--allowedTools "$allowed")
    fi
    ;;
esac

if [[ ${#extra_args[@]} -gt 0 ]]; then
  cmd+=("${extra_args[@]}")
fi

norm_flags=(--mode "$mode" --cwd "$cwd")
[[ -z "$model" ]] || norm_flags+=(--model "$model")
[[ -z "$timeout_s" ]] || norm_flags+=(--timeout "$timeout_s")
[[ "$output_json" != true ]] || norm_flags+=(--json)

rc=0
printf '%s' "$prompt" | python3 "${LIB_DIR}/normalize_claude.py" run "${norm_flags[@]}" -- "${cmd[@]}" || rc=$?
exit "$rc"
