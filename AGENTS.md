# AGENTS.md — `antigravity-hybrid-swarm`

Standing repository instructions for Antigravity, Claude Code, and delegated swarm workers.

## Purpose & Architecture

`antigravity-hybrid-swarm` is an installable Antigravity plugin (`name: "hybrid-swarm"`) whose installable bundle lives under `plugin/` so repo-development files (`AGENTS.md`, `tests/`, `docs/`) stay separate from the installed plugin and `agy plugin validate --strict ./plugin` stays completely clean.

- `plugin/plugin.json` — Official plugin manifest (`name: "hybrid-swarm"`, `logo: "assets/logo.svg"`, 3 `suggestedPrompts`).
- `plugin/skills/model-delegate/` — Provider-agnostic CLI dispatcher (`scripts/run.sh`), shared shell helpers (`scripts/lib/common.sh`), provider adapters (`scripts/providers/claude.sh`, `scripts/providers/local.sh`, `scripts/providers/_template.sh`), and Python 3 stdlib helpers (`scripts/lib/normalize_claude.py`, `scripts/lib/local_openai.py`).
- `plugin/skills/hybrid-swarm/` — Multi-provider `/swarm` coordinator skill and deterministic quota/readiness router (`scripts/quota-route.py`).
- `plugin/skills/offload/` — Single-task isolated worktree coding offload skill.
- `plugin/skills/cross-review/` — Read-only cross-model code review skill.
- `scripts/` — Repo helper scripts (`test.sh`, `dev-link.sh`, `migrate-loose-skills.sh`).
- `tests/` — Offline, zero-token-spend `unittest` suite using mock CLIs, fixture JSON, and ephemeral localhost HTTP servers.

## Compatibility & Coding Guardrails

1. **macOS Bash 3.2 compatibility (MANDATORY):** macOS ships GNU Bash `3.2.57`. Never use Bash 4+ features (`declare -A`, `mapfile`, `${var,,}`, `|&`). Under `set -u`, never expand a possibly-empty array directly (`"${arr[@]}"`); always guard with `if [[ ${#arr[@]} -gt 0 ]]` or `${arr[@]+"${arr[@]}"}`.
2. **Zero external runtime dependencies:** Python helpers must use only Python 3.9+ standard library (`json`, `urllib.request`, `pathlib`, `subprocess`, `argparse`, `uuid`, `os`, `sys`, `re`, `shutil`, `tempfile`). Do not require `pip`, `uv`, `pytest`, or third-party packages at runtime or test time.
3. **No hardcoded home paths:** Never hardcode `/Users/<name>` or `~/.gemini/config/skills/` inside `plugin/` or scripts. Resolve sibling scripts relative to `BASH_SOURCE[0]` / `__file__` (or `SKILL.md` relative paths).
4. **Claude adapter safety invariants:** Always run `claude` with `env -u ANTHROPIC_API_KEY`, `--permission-prompts none`, and `--safe-mode` by default (`--full-env` opt-in). Never pass `--bare`.
5. **Standardized exit codes & JSON envelope:** Every provider adapter must conform to `docs/ADAPTER_CONTRACT.md`:
   - `0` ok (`error: null`)
   - `2` `invalid_args` (`failover: false`, `retryable: false`)
   - `10` `auth_error` (`failover: false`, `retryable: false`)
   - `11` `rate_limited` (`failover: true`, `retryable: false`)
   - `12` `backend_unavailable` (`failover: true`, `retryable: true`)
   - `13` `unsupported_capability` (`failover: true`, `retryable: false`)
   - `127` `dependency_missing` (`failover: true`, `retryable: false`)
   - `1` `execution_error` (`failover: false`, `retryable: false`)
6. **Normalized `--json` envelope:** Every adapter with `--json` prints valid JSON to stdout:
   ```json
   {
     "ok": true,
     "provider": "claude",
     "mode": "review",
     "model": "opus",
     "session_id": null,
     "text": "...",
     "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
     "error": null,
     "raw": {}
   }
   ```
   On error with `--json`, `ok: false`, `text: ""`, `error: {"code": "...", "retryable": false, "failover": false, "message": "..."}`, stdout still gets the JSON envelope, stderr gets a concise human message, and the exit code matches the table above.
7. **Zero-token tests:** All tests in `tests/` must run completely offline using mock binaries, fixture JSON, or ephemeral localhost `http.server` instances. Never call live LLMs or live `agy usage` in tests.
8. **Plugin manifest validity:** Keep `plugin/plugin.json` limited to officially supported top-level keys and verify `agy plugin validate --strict ./plugin` passes with zero errors and zero warnings.

## Verification Commands

```bash
# Run full test suite (bash -n, python3 -m unittest, agy plugin validate --strict)
./scripts/test.sh

# Individual checks
python3 -m unittest discover -s tests -v
agy plugin validate --strict ./plugin
```

## Git & Worktree Coordination

- Never edit the same working tree concurrently from two agents; isolate parallel tasks in git worktrees (`.worktrees/<task>/` or swarm `workspace: "share"`).
- Keep commits small, logical, and green against `./scripts/test.sh`.
