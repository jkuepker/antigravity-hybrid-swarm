# antigravity-hybrid-swarm

An Antigravity plugin (`hybrid-swarm`) for multi-provider swarms, isolated
coding offload, cross-model review, and quota-aware routing.

## Features

- **`/hybrid-swarm`**: coordinator for multi-provider `/swarm` runs with
  posture selection (`balanced`, `offload-heavy`, `native-heavy`), cross-model
  review, and failover on normalized error codes.
- **`/offload`**: delegate one coding task to an external/local provider inside
  an isolated `.worktrees/<task>/` git worktree, then review the diff.
- **`/cross-review`**: read-only second opinion from another model family.
- **`model-delegate`**: provider-agnostic dispatcher (`claude`, `local`) with a
  normalized `--json` envelope, structured exit codes, and zero-token
  `--check` readiness probes.
- **Quota router**: `quota-route.py` combines `agy usage --json` with provider
  readiness to recommend a posture, using zero LLM tokens.

## Install

```bash
# From GitHub
agy plugin install https://github.com/jkuepker/antigravity-hybrid-swarm/tree/main/plugin

# Or from a local clone
agy plugin install ./plugin
agy plugin validate --strict ./plugin
```

Already have loose skills in `~/.gemini/config/skills/`? See
[docs/MIGRATION.md](docs/MIGRATION.md).

## Development workflow

```bash
./scripts/dev-link.sh            # symlink ./plugin into the Antigravity plugins dir
./scripts/dev-link.sh --dry-run  # preview
./scripts/dev-link.sh --unlink   # remove the symlink
```

## Provider setup

- **claude:** install the `claude` CLI and log in with your Pro/Max OAuth
  account (`claude auth login`). The adapter unsets `ANTHROPIC_API_KEY` and never
  uses `--bare`.
- **local (OpenAI-compatible):**
  ```bash
  export LOCAL_LLM_BASE_URL=http://127.0.0.1:8000/v1
  export LOCAL_LLM_MODEL=my-model        # optional
  export LOCAL_LLM_API_KEY=...           # optional
  ```
  Works with oMLX, vLLM, llama.cpp, SGLang, LM Studio, and Ollama `/v1`.
- Check readiness without spending tokens:
  `plugin/skills/model-delegate/scripts/run.sh --check --all --json`.
- Adding providers: [docs/ADAPTER_CONTRACT.md](docs/ADAPTER_CONTRACT.md).

## Quota router

```bash
python3 plugin/skills/hybrid-swarm/scripts/quota-route.py              # Markdown summary
python3 plugin/skills/hybrid-swarm/scripts/quota-route.py --json
python3 plugin/skills/hybrid-swarm/scripts/quota-route.py --override native-heavy
python3 plugin/skills/hybrid-swarm/scripts/quota-route.py --threshold 0.3 --usage-file usage.json
```

Rules: `--override` wins; otherwise no ready providers -> `native-heavy`;
otherwise Gemini effective quota below the threshold (default `0.20`) ->
`offload-heavy`; otherwise `balanced`. Missing or malformed `agy` output
degrades with a warning instead of failing.

## Testing

```bash
./scripts/test.sh
```

Runs `bash -n` on all shell scripts, the offline `unittest` suite (no live LLMs
or live `agy usage`), and `agy plugin validate --strict ./plugin`. See
[AGENTS.md](AGENTS.md) for repo guardrails.
