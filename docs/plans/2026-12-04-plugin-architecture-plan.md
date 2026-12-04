# Architecture & Implementation Plan: `antigravity-hybrid-swarm`

**Date:** 2026-12-04
**Status:** Implemented (`v0.1.0`; installable bundle lives under `plugin/`)
**Plugin ID (`plugin.json` `name`):** `hybrid-swarm`

---

## 1. Current State & Gaps Identified

Inspection of the existing prototype under `~/.gemini/config/skills/` (`model-delegate`, `hybrid-swarm`, `offload`, `cross-review`) and the local Antigravity environment surfaced several concrete issues to fix in the packaged plugin:

1. **Hardcoded paths & loose skill duplication:** All four skills hardcode `~/.gemini/config/skills/model-delegate/scripts/run.sh`. Installing a plugin with the same skill names alongside loose `~/.gemini/config/skills/` copies causes duplicate skill entries unless the loose copies are migrated cleanly.
2. **macOS Bash 3.2 `set -u` hazard:** macOS ships GNU Bash `3.2.57`. In `run.sh`, `exec "$adapter" "${pass_args[@]}"` fails with `unbound variable` when `pass_args` is empty. All shell scripts must remain Bash 3.2-safe.
3. **No unified JSON/error contract:** `claude.sh --json` emits raw Claude CLI JSON; there is no normalized schema or structured error classification separating **auth failures** (`auth_error`) from **rate-limit/quota failures** (`rate_limited`) vs **backend/network errors** (`backend_unavailable`).
4. **No zero-token readiness check:** Neither `run.sh` nor `claude.sh` supports `--check` to verify provider readiness (`claude auth status` or local `/v1/models`) without spending tokens. Note also that `claude auth status` emits CRLF / trailing control characters on this host and must be parsed defensively.
5. **No `local` adapter or deterministic quota router:** `hybrid-swarm` currently asks the LLM coordinator to parse `agy usage --json` manually instead of calling a deterministic helper script.
6. **Zero-dependency testability:** Neither `pytest` nor `bats` is installed globally; `python3` (3.9.6), `bash`, `jq`, and `agy plugin validate --strict` are available. Using `python3 -m unittest` + `bash -n` + `agy plugin validate --strict` keeps CI/local tests zero-install and zero-token-spend.

---

## 2. Repository & Plugin Layout

**Layout decision:** Isolate the installable bundle under `plugin/` because `agy plugin validate --strict` flags a repo-root `AGENTS.md` as an unloaded plugin rule. `agy plugin install ./plugin` (or GitHub subfolder URL `.../tree/main/plugin`) installs only the clean plugin bundle.

```text
antigravity-hybrid-swarm/
├── plugin/
│   ├── plugin.json                          # Official manifest (name: "hybrid-swarm", displayName, logo, 3 suggestedPrompts)
│   ├── assets/
│   │   └── logo.svg                         # High-contrast square SVG icon (~10% margin)
│   └── skills/
│   ├── model-delegate/
│   │   ├── SKILL.md                         # Relative script paths; documents contract & registered providers
│   │   └── scripts/
│   │       ├── run.sh                       # Provider-agnostic dispatcher (Bash 3.2-safe)
│   │       ├── lib/
│   │       │   ├── common.sh                # Shared flag validation, exit-code constants, JSON error emitter
│   │       │   ├── normalize_claude.py      # Normalizes Claude JSON + classifies auth/rate-limit/backend errors
│   │       │   └── local_openai.py          # OpenAI-compatible HTTP client (Python stdlib only)
│   │       └── providers/
│   │           ├── claude.sh                # Local `claude -p` OAuth adapter
│   │           ├── local.sh                 # OpenAI-compatible local LLM adapter
│   │           └── _template.sh             # Underscore-prefixed template (ignored by discovery)
│   ├── hybrid-swarm/
│   │   ├── SKILL.md                         # Coordinator workflow using quota-route + relative run.sh paths
│   │   └── scripts/
│   │       └── quota-route.py               # Parses `agy usage --json` + `run.sh --check --all --json`
│   ├── offload/
│   │   └── SKILL.md                         # Isolated `.worktrees/<task>/` offload workflow
│   └── cross-review/
│       └── SKILL.md                         # Read-only cross-model review workflow
├── scripts/
│   ├── test.sh                              # Runs bash -n, python3 -m unittest, and agy plugin validate --strict
│   ├── dev-link.sh                          # Symlinks plugin into ~/.gemini/config/plugins/hybrid-swarm for live dev
│   └── migrate-loose-skills.sh              # Dry-run-by-default helper to archive/remove loose ~/.gemini/config/skills/ copies
├── tests/
│   ├── fixtures/                            # Sample `agy usage --json`, mock `claude` CLI, mock JSON payloads
│   ├── test_dispatcher.py
│   ├── test_claude_adapter.py
│   ├── test_local_adapter.py
│   ├── test_quota_route.py
│   └── test_plugin_manifest.py
├── docs/
│   ├── ADAPTER_CONTRACT.md                  # Formal CLI, exit-code, JSON envelope & new-provider guide (incl. Codex example)
│   ├── MIGRATION.md                         # Replacing loose skills cleanly without duplicate triggers
│   └── plans/
│       └── 2026-12-04-plugin-architecture-plan.md
├── README.md
└── AGENTS.md
```

### Path Resolution Strategy (Zero Hardcoded Home Paths)
- Each bundled `SKILL.md` references scripts relative to the plugin directory (`../model-delegate/scripts/run.sh`, `./scripts/quota-route.py`), because Antigravity supplies each skill's exact installed `SKILL.md` path at load time.
- Scripts locate sibling files via `SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"`.
- `MODEL_DELEGATE_PROVIDERS_DIR` allows tests (and power users) to inject custom or mock provider directories cleanly.

---

## 3. Hardened Dispatcher & Adapter Contract

### Standard CLI (`skills/model-delegate/scripts/run.sh`)

```bash
run.sh [--provider <name>] [options] [-- <provider-specific args>]
run.sh --list-providers [--json]
run.sh --check [--provider <name> | --all] [--json]
```

**Execution flags:**
- `--provider <name>` (default: `${MODEL_DELEGATE_DEFAULT_PROVIDER:-claude}`)
- `--mode <ask|review|edit>` (default: `review`)
- `--cwd <dir>` (default: `.`)
- `--model <model>`
- `--effort <low|medium|high|xhigh|max>`
- `--keep-session`
- `--resume <session_id>` (implies `--keep-session`)
- `--allow-bash <pattern>` (repeatable)
- `--timeout <seconds>` (optional)
- `--json` (emit normalized JSON envelope)
- `-p, --prompt <text>` | `-f, --prompt-file <path>` | stdin

### Deterministic Exit Codes & Structured Error Taxonomy

| Exit Code | `error.code` | `failover` | Meaning |
| :--- | :--- | :--- | :--- |
| `0` | `null` | `false` | Success |
| `2` | `invalid_args` | `false` | Bad flag, missing prompt, nonexistent `--cwd`, unknown provider |
| `10` | `auth_error` | `false` | Not logged in, expired OAuth, HTTP 401/403 (needs human re-auth) |
| `11` | `rate_limited` | `true` | Provider quota/usage cap hit, HTTP 429/529, overloaded -> **failover** |
| `12` | `backend_unavailable` | `true` | Connection refused, timeout, DNS failure, HTTP 5xx -> **retry once / failover** |
| `13` | `unsupported_capability` | `true` | Provider cannot run requested mode (e.g. `local` in `edit` without edit backend) |
| `127` | `dependency_missing` | `true` | Required executable (`claude`, `python3`, etc.) missing from `PATH` |
| `1` | `execution_error` | `false` | Other unexpected provider failure |

### Normalized JSON Envelope (`--json`)

All adapters emit the same top-level structure on stdout when `--json` is passed (and clean text on stdout without `--json`, errors to stderr):

```json
{
  "ok": true,
  "provider": "claude",
  "mode": "review",
  "model": "opus",
  "session_id": "sess_123",
  "text": "...",
  "usage": {
    "input_tokens": 1200,
    "output_tokens": 350,
    "total_tokens": 1550
  },
  "error": null,
  "raw": {}
}
```

On failure with `--json`: `ok: false`, `error: { "code": "...", "retryable": bool, "failover": bool, "message": "..." }`, and the matching non-zero exit code.

---

## 4. Provider Adapters

### 4.1 `claude` (`providers/claude.sh`)
- Uses `${CLAUDE_BIN:-claude}` (enables mock CLI injection in tests).
- **Guardrails preserved:** `env -u ANTHROPIC_API_KEY` on every invocation (including `--check`), `--safe-mode` by default (`--full-env` opt-in), `--permission-prompts none`, and **never** `--bare`.
- **`--check`:** Verifies binary exists and parses `env -u ANTHROPIC_API_KEY claude auth status` robustly (stripping CR/control noise) to confirm `loggedIn == true` and OAuth auth (`exit 0` or `exit 10`).
- **Modes:** `ask` (`--tools ""`), `review` (`--permission-mode plan` + `Read,Glob,Grep` + optional `--allow-bash`), `edit` (`--permission-mode acceptEdits` + optional `--allow-bash`).
- **Normalization & classification (`lib/normalize_claude.py`):** Maps Claude's `--output-format json` into the normalized envelope and classifies auth vs rate-limit (`rate limit`, `usage limit`, `hit your limit`, `overloaded`, `429`, `529`) vs transient backend errors.

### 4.2 `local` (`providers/local.sh` + `lib/local_openai.py`)
- Pure Python 3 stdlib HTTP client (`urllib.request`) for any OpenAI-compatible server (oMLX, vLLM, llama.cpp, SGLang, LM Studio, Ollama `/v1`).
- **Config:** `LOCAL_LLM_BASE_URL` (required), `LOCAL_LLM_MODEL` (optional; falls back to `--model` or first ID from `GET /v1/models`), `LOCAL_LLM_API_KEY` (optional), `LOCAL_LLM_TIMEOUT` (default `300`s).
- **`--check`:** `GET <base_url>/models` (5s timeout) returning available model list; exits `2` if `LOCAL_LLM_BASE_URL` unset, `10` on 401/403, `12` on unreachable/5xx.
- **`ask` mode:** Single-shot `/v1/chat/completions`.
- **`review` mode:** Supports optional safe read-only context attachments via `--` passthrough flags (`--context-file <relpath>` verified inside `--cwd`, `--git-diff [<rev>]`, with byte cap) so local models can review code without requiring server-side tool-calling support.
- **Sessions:** `--keep-session` / `--resume <id>` persists JSON message history under `${MODEL_DELEGATE_SESSION_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/hybrid-swarm/sessions/local}` (`chmod 700`).
- **`edit` mode — Design Options (Decision Needed):**
  - **Option A (Recommended for v0.1):** Return exit `13` (`unsupported_capability`) by default with a clear message, while supporting an opt-in `LOCAL_LLM_EDIT_CMD` bridge hook (see Option C). Avoids silent patch corruption in worktrees while keeping the contract honest.
  - **Option B (Built-in bounded patch loop):** Prompt the local model for structured search/replace blocks, apply strictly inside `--cwd`, and optionally run `--allow-bash` checks up to N turns. Zero external deps, but reliability varies widely by local model.
  - **Option C (External local-compatible coding CLI bridge):** Delegate `edit` mode directly to an installed CLI (`aider`, `opencode`, `codex` with OpenAI base URL override) configured via env var. Best edit reliability without re-implementing an agent loop.

### 4.3 `_template.sh` & Future Providers
- Executable, well-commented template skipped by `--list-providers` / `--check --all`.
- `docs/ADAPTER_CONTRACT.md` documents adding new providers (including a concrete `codex` CLI mapping example).

---

## 5. Quota-Aware Routing Helper (`skills/hybrid-swarm/scripts/quota-route.py`)

Zero-LLM-token Python 3 CLI that combines live Antigravity quota with provider readiness:

```bash
quota-route.py [--override balanced|offload-heavy|native-heavy] \
               [--threshold 0.20] [--usage-file <path>] \
               [--providers-dir <dir>] [--skip-provider-checks] [--json]
```

**Deterministic decision rules:**
1. Parse `agy usage --json` (or `--usage-file` fixture). Compute `gemini_effective = min(remaining_fraction)` over active (`disabled != true`) Gemini buckets (`gemini-weekly`, `gemini-5h`), and extract `3p-weekly`/`3p-5h` for reporting.
2. Call `run.sh --check --all --json` to build the `ready_providers` list.
3. Select posture:
   - Explicit `--override` always wins (emits a warning if `offload-heavy` is forced with 0 ready external providers).
   - Else if `ready_providers` is empty -> **`native-heavy`** (with warning).
   - Else if `gemini_effective is not None and gemini_effective < threshold` (`0.20`) -> **`offload-heavy`**.
   - Else -> **`balanced`**.
4. Output either structured JSON or a concise Markdown summary block that the `/hybrid-swarm` coordinator reports verbatim before spawning workers.

---

## 6. Implementation Phases & Parallelizable Slices

Once approved, work partitions cleanly into non-overlapping slices suitable for dogfooding `/hybrid-swarm`:

| Phase / Slice | Owned Files | Key Deliverable & Verification |
| :--- | :--- | :--- |
| **1. Repo & Plugin Skeleton** | `git init`, `plugin.json`, `assets/logo.svg`, `.gitignore`, `AGENTS.md`, `STATE.md` | Passes `agy plugin validate --strict .` (or switches to `plugin/` subdir if validator warns on dev files) |
| **2. Dispatcher & `claude` Adapter** | `skills/model-delegate/scripts/{run.sh,lib/common.sh,lib/normalize_claude.py,providers/claude.sh,providers/_template.sh}` + `tests/test_dispatcher.py`, `tests/test_claude_adapter.py` | Bash 3.2-safe, mock-CLI unit tests covering OAuth/safe-mode guardrails, JSON envelope, exit codes `0/2/10/11/12/127` |
| **3. `local` OpenAI Adapter** | `skills/model-delegate/scripts/{lib/local_openai.py,providers/local.sh}` + `tests/test_local_adapter.py` | Local ephemeral `http.server` unit tests covering `--check`, `ask`, `review` context/diff, `--resume`, HTTP 401/429/503 |
| **4. Quota Router Helper** | `skills/hybrid-swarm/scripts/quota-route.py` + `tests/test_quota_route.py`, `tests/fixtures/` | Fixture-based tests covering all postures, disabled buckets, zero-ready fallback, malformed usage |
| **5. Skills, Scripts & Docs** | `skills/{model-delegate,hybrid-swarm,offload,cross-review}/SKILL.md`, `scripts/{test.sh,dev-link.sh,migrate-loose-skills.sh}`, `README.md`, `docs/{ADAPTER_CONTRACT.md,MIGRATION.md}`, `tests/test_plugin_manifest.py` | Zero hardcoded home paths, `./scripts/test.sh` all green, `agy plugin validate --strict` clean |
| **6. Cross-Model Review & Install Verification** | Full diff review + local install dry-run | Opposite-family review of all slices, test suite passing, clean git history, `STATE.md` updated |

---

## 7. Design Decisions Settled for `v0.1.0`

1. **`local` adapter `edit` mode:** Implemented **Option A** (`exit 13` `unsupported_capability` by default + opt-in `LOCAL_LLM_EDIT_CMD` bridge hook for external local coding CLIs).
2. **Plugin root layout:** Placed the installable bundle under `plugin/` so `agy plugin validate --strict ./plugin` passes with zero warnings alongside repo-development `AGENTS.md`, `docs/`, and `tests/`.
