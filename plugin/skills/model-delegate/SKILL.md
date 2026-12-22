---
name: model-delegate
description: >-
  Provider-agnostic delegation layer that offloads reasoning, code reviews, or
  isolated coding tasks to external or local model backends: the local `claude`
  CLI (Claude Pro/Max OAuth) and any OpenAI-compatible local LLM server via the
  `local` provider, extensible through `scripts/providers/<name>.sh`. Use when
  offloading work outside Antigravity's native quota, checking provider
  readiness, or when invoked by `hybrid-swarm`, `cross-review`, or `offload`.
---

# Provider-Agnostic Model Delegation (`model-delegate`)

Unified CLI wrapper for delegating tasks from Antigravity chats or `/swarm`
workers to external subscriptions or local LLM backends, keeping Antigravity
quota free for coordination, native tools, and cross-model review.

> **Paths:** Antigravity provides this skill's exact `SKILL.md` path when it
> loads the skill. Resolve every script below relative to that file's directory
> (e.g. `./scripts/run.sh`); sibling skills use `../<skill>/...`.

## Registered Providers

Dispatcher: `./scripts/run.sh` (list with `./scripts/run.sh --list-providers [--json]`).

| Provider (`--provider`) | Backend & Quota | Models | Notes |
| :--- | :--- | :--- | :--- |
| `claude` *(default)* | Local `claude` CLI, Claude Pro/Max OAuth subscription | Unversioned aliases: `sonnet` (coding), `opus` (review/hard design), `haiku` — auto-resolved to the latest release by `claude` CLI (keep updated via `claude update`; optional day-0 override via `ANTHROPIC_DEFAULT_*_MODEL` or `~/.config/hybrid-swarm/models.json`) | Runs with `env -u ANTHROPIC_API_KEY`, `--permission-prompts none`, `--safe-mode` by default (`--full-env` opts in to MCP/plugins/`CLAUDE.md`); never uses `--bare`. Supports `ask`, `review`, `edit`. `--json` reports the concrete canonical model that actually ran. |
| `local` | Any OpenAI-compatible server (oMLX, vLLM, llama.cpp, SGLang, LM Studio, Ollama `/v1`) | Profile name from `~/.config/hybrid-swarm/local.json`, `LOCAL_LLM_MODEL`, `--model`, or first model from `/v1/models` | Supports single server (`LOCAL_LLM_BASE_URL`) or multiple named endpoints via `~/.config/hybrid-swarm/local.json` (`LOCAL_LLM_CONFIG`), selectable with `--model <profile>` or `-- --profile <name>` (ad-hoc `-- --base-url <url>`). `edit` returns exit `13` unless `LOCAL_LLM_EDIT_CMD` / profile `edit_cmd` is configured. `review` attaches context via `-- --context-file <relpath>` / `-- --git-diff [<rev>]`. |

## Standard Interface (`run.sh`)

```bash
./scripts/run.sh \
  [--provider <name>] \
  --mode <ask|review|edit> \
  [--cwd <dir>] [--model <model>] \
  [--effort <low|medium|high|xhigh|max>] \
  [--keep-session] [--resume <session_id>] \
  [--allow-bash "<pattern>"] [--timeout <seconds>] \
  [--json] \
  [-p "<prompt>" | -f <prompt-file>] \
  [-- <provider-specific args>]

./scripts/run.sh --list-providers [--json]
./scripts/run.sh --check [--provider <name> | --all] [--json]
```

If neither `-p` nor `-f` is given, the prompt is read from stdin.

### Modes

| Mode | Purpose | Guarantees |
| :--- | :--- | :--- |
| `ask` | Pure reasoning / design / Q&A | No repo/filesystem tools |
| `review` *(default)* | Read-only codebase/diff review | Read-only tools, never hangs on prompts |
| `edit` | Implement changes in an isolated checkout | Auto-accepts edits inside `--cwd`, denies unapproved Bash cleanly |

### Readiness check (`--check`)

`--check` verifies a provider without spending tokens (`claude auth status`, or
`GET <base>/models` for `local`). `--check --all --json` returns
`{"ok": true, "ready_providers": [...], "providers": {...}}`; `hybrid-swarm`'s
`quota-route.py` consumes it.

### Normalized `--json` envelope

```json
{"ok": true, "provider": "claude", "mode": "review", "model": "opus",
 "session_id": null, "text": "...",
 "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
 "error": null, "raw": {}}
```

On failure: `ok: false`, `text: ""`, and
`error: {"code", "retryable", "failover", "message"}`; stdout still carries the
envelope, stderr a short human message.

### Exit codes

| Exit | `error.code` | `failover` | `retryable` | Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `0` | `null` | - | - | Success |
| `2` | `invalid_args` | no | no | Bad flag, missing prompt, bad `--cwd`, unknown provider |
| `10` | `auth_error` | no | no | Not logged in / expired OAuth / HTTP 401-403; needs human |
| `11` | `rate_limited` | yes | no | Quota or rate cap (429/529, "usage limit") |
| `12` | `backend_unavailable` | yes | yes | Connection refused, timeout, 5xx |
| `13` | `unsupported_capability` | yes | no | Provider cannot run the requested mode |
| `127` | `dependency_missing` | yes | no | Required executable missing from `PATH` |
| `1` | `execution_error` | no | no | Other unexpected failure |

## Adding a Provider

1. Copy `./scripts/providers/_template.sh` (underscore-prefixed files are
   ignored by discovery) to `./scripts/providers/<name>.sh` and `chmod +x`.
2. Implement the standard flags, `--check`, the JSON envelope, and the exit
   codes above (full spec: the repo's `docs/ADAPTER_CONTRACT.md`).
3. Add a row to the table above. `hybrid-swarm`, `cross-review`, and `offload`
   then accept `--provider <name>` with no further edits.

## Core Guardrails

- **Checkout isolation:** Never let two agents edit the same working tree
  concurrently. Use `<project>/.worktrees/<task>/` in regular chats, or
  `workspace: "share"` inside `/swarm`.
- **Session continuity:** Pass `--keep-session --json` on the first turn, save
  `session_id`, and pass `--resume <session_id>` on follow-ups.
- **No silent API fallback (`claude`):** OAuth subscription only; never pass
  `--bare`, never leave `ANTHROPIC_API_KEY` set.
- **Errors:** Report `rate_limited` / `auth_error` / `backend_unavailable`
  cleanly from `error.code` instead of retrying in a loop.
