# Provider Adapter Contract

Every provider adapter lives at
`plugin/skills/model-delegate/scripts/providers/<name>.sh`, is executable, and is
invoked by the dispatcher `plugin/skills/model-delegate/scripts/run.sh`.
Files starting with `_` (such as `_template.sh`) are ignored by discovery.
Adapters must be macOS Bash 3.2 safe and use only Python 3.9+ stdlib helpers.

## 1. CLI

```text
<adapter> --mode <ask|review|edit> [options] [-p <text> | -f <file>] [-- <provider args>]
<adapter> --check [--json]
```

| Flag | Meaning |
| :--- | :--- |
| `--mode <ask\|review\|edit>` | Default `review`. `ask` = no repo tools; `review` = read-only; `edit` = may modify files in `--cwd`. |
| `--cwd <dir>` | Working directory (must exist, else exit `2`). Default `.`. |
| `--model <model>` | Provider model name. |
| `--effort <low\|medium\|high\|xhigh\|max>` | Reasoning effort, if supported (otherwise ignored). |
| `--keep-session` | Persist a session and report its `session_id`. |
| `--resume <session_id>` | Continue a session (implies `--keep-session`). |
| `--allow-bash <pattern>` | Repeatable allow-listed shell pattern. |
| `--timeout <seconds>` | Optional overall timeout. |
| `--json` | Emit the normalized envelope on stdout. |
| `-p, --prompt` / `-f, --prompt-file` / stdin | Prompt source, in that order of precedence. |
| `-- ...` | Everything after is provider-specific. |
| `--check` | Zero-token readiness probe (binary present, authenticated / endpoint reachable). |

Dispatcher-only commands: `run.sh --list-providers [--json]` and
`run.sh --check [--provider <name> | --all] [--json]`.
`run.sh --check --all --json` always exits `0` and prints:

```json
{
  "ok": true,
  "ready_providers": ["claude"],
  "providers": {
    "claude": {"ready": true, "code": null, "message": "Logged in via OAuth.", "details": {}},
    "local": {"ready": false, "code": "invalid_args", "message": "LOCAL_LLM_BASE_URL is not set", "details": {"base_url": null, "models": []}}
  }
}
```

## 2. Environment

| Variable | Used by | Purpose |
| :--- | :--- | :--- |
| `MODEL_DELEGATE_PROVIDERS_DIR` | dispatcher | Override the providers directory (tests, power users). |
| `MODEL_DELEGATE_DEFAULT_PROVIDER` | dispatcher | Default `--provider` (default `claude`). |
| `MODEL_DELEGATE_SESSION_DIR` | local | Session store (default `${XDG_CACHE_HOME:-$HOME/.cache}/hybrid-swarm/sessions/local`). |
| `CLAUDE_BIN` | claude | Path to the `claude` binary (default `claude`). |
| `HYBRID_SWARM_MODELS_CONFIG` | claude, quota-route | Optional path to `models.json` alias/role overrides (default `${XDG_CONFIG_HOME:-$HOME/.config}/hybrid-swarm/models.json` if present). |
| `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL` | claude | Standard Claude CLI alias overrides; take precedence over `models.json` and are surfaced in `--check`. |
| `LOCAL_LLM_CONFIG` | local | Path to named multi-endpoint profiles JSON (default `${XDG_CONFIG_HOME:-$HOME/.config}/hybrid-swarm/local.json` if present). |
| `LOCAL_LLM_BASE_URL` | local | OpenAI-compatible base URL, e.g. `http://127.0.0.1:8000/v1` (required unless configured in `local.json` or passed via `-- --base-url`). |
| `LOCAL_LLM_MODEL` | local | Model id (else `--model`, profile `model`, or first from `/models`). |
| `LOCAL_LLM_API_KEY` | local | Optional bearer token (profiles may also specify `api_key_env`). |
| `LOCAL_LLM_TIMEOUT` | local | Request timeout seconds (default `300`, or profile `timeout`). |
| `LOCAL_LLM_EDIT_CMD` | local | Optional edit bridge command (or profile `edit_cmd`; see section 6). |

## 3. Exit codes

| Exit | `error.code` | `failover` | `retryable` | When |
| :--- | :--- | :--- | :--- | :--- |
| `0` | `null` | - | - | Success |
| `2` | `invalid_args` | false | false | Bad flag, missing prompt, bad `--cwd`, unknown provider, missing config |
| `10` | `auth_error` | false | false | Not logged in, expired OAuth, HTTP 401/403 |
| `11` | `rate_limited` | true | false | Usage/quota cap, HTTP 429/529, overloaded |
| `12` | `backend_unavailable` | true | true | Connection refused, timeout, DNS, HTTP 5xx |
| `13` | `unsupported_capability` | true | false | Provider cannot run the requested mode |
| `127` | `dependency_missing` | true | false | Required executable missing |
| `1` | `execution_error` | false | false | Anything else |

## 4. JSON envelope (`--json`)

Success (`model` is the concrete canonical model reported by the backend when available, falling back to the requested `--model`):

```json
{"ok": true, "provider": "claude", "mode": "review", "model": "opus",
 "session_id": null, "text": "...",
 "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
 "error": null, "raw": {}}
```

Failure: `ok: false`, `text: ""`,
`error: {"code": "rate_limited", "retryable": false, "failover": true, "message": "..."}`.
stdout still receives the envelope, stderr a concise human message, and the exit
code matches section 3. Without `--json`, stdout carries only the model text and
errors go to stderr.

Single-provider `--check --json` emits a readiness object:

```json
{"ok": true, "provider": "claude", "ready": true, "code": null,
 "message": "Logged in via OAuth.", "details": {}}
```

When not ready, `ok` and `ready` are `false`, `code` is one of the error codes
from section 3 (e.g. `auth_error`, `backend_unavailable`, `invalid_args`,
`dependency_missing`), and the process exits with the matching exit code.

## 5. Adding a provider (step by step)

1. `cp scripts/providers/_template.sh scripts/providers/<name>.sh && chmod +x` it.
2. Parse the flags in section 1 (reject unknown flags with exit `2`). Guard
   empty arrays under `set -u` (`${arr[@]+"${arr[@]}"}`).
3. Implement `--check` without spending tokens.
4. Map each mode to the backend's read-only / edit controls. If a mode cannot be
   honored, exit `13` rather than silently weakening safety.
5. Run the backend; capture stdout/stderr/exit status.
6. Classify failures into the codes in section 3 (look for auth phrases and
   401/403 -> `10`; "rate limit", "usage limit", 429/529 -> `11`; connection and
   5xx -> `12`; missing binary -> `127`).
7. Emit the envelope (with `--json`) and exit with the matching code.
8. Add offline tests under `tests/` using a mock binary or an ephemeral
   `http.server`; never call live services.
9. Add a row to the provider table in `plugin/skills/model-delegate/SKILL.md`.
   No change is needed in `hybrid-swarm`, `offload`, or `cross-review`.

### Example: `codex` CLI mapping

| Contract | `codex` mapping (verify flags against your installed version) |
| :--- | :--- |
| `--check` | `command -v codex` (else `127`); `codex login status` non-zero -> `10` |
| `ask` | `codex exec --sandbox read-only --skip-git-repo-check "<prompt>"` in an empty temp dir |
| `review` | `codex exec --sandbox read-only -C <cwd> "<prompt>"` |
| `edit` | `codex exec --sandbox workspace-write -C <cwd> "<prompt>"` |
| `--model` | `-m <model>` |
| `--effort` | `-c model_reasoning_effort="<effort>"` |
| `--resume` | `codex exec resume <session_id> "<prompt>"` |
| `--json` | `codex exec --json` yields JSONL events; take the final agent message as `text`, the thread id as `session_id`, token counts as `usage`, keep events in `raw` |
| errors | stderr/event text with "rate limit" / 429 -> `11`; "not logged in" / 401 -> `10`; network failures -> `12` |

Skeleton:

```bash
#!/usr/bin/env bash
set -euo pipefail
# ... parse flags into mode/cwd/model/effort/prompt ...
command -v codex >/dev/null 2>&1 || emit_error 127 dependency_missing "codex not on PATH"
out="$(codex exec --sandbox read-only -C "$cwd" "$prompt" 2>"$errfile")" || rc=$?
# classify "$errfile" -> exit code, then emit the envelope
```

## 6. `local` provider `edit` mode: design options

A plain OpenAI-compatible endpoint has no filesystem tools, so `edit` needs a
decision:

- **Option A (v0.1 default):** exit `13` `unsupported_capability` with a clear
  message, plus an opt-in `LOCAL_LLM_EDIT_CMD` bridge (Option C). Honest
  contract; no silent patch corruption.
- **Option B:** built-in bounded loop: ask for structured search/replace blocks,
  apply them strictly inside `--cwd`, optionally run `--allow-bash` checks for N
  turns. No extra dependencies, but reliability varies by model.
- **Option C:** delegate `edit` to an installed local-compatible coding CLI
  (`aider`, `opencode`, `codex` with a base-URL override) named by
  `LOCAL_LLM_EDIT_CMD`. Best reliability without reimplementing an agent loop.
