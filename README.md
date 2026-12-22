# antigravity-hybrid-swarm

An Antigravity plugin (`hybrid-swarm`) for multi-provider swarms, isolated
coding offload, cross-model review, and quota-aware routing across native
Antigravity models, Claude Code OAuth CLI, and one or more OpenAI-compatible
local LLM servers.

## Features

- **`/hybrid-swarm`**: coordinator for multi-provider `/swarm` runs with
  posture selection (`balanced`, `offload-heavy`, `native-heavy`), cross-model
  review, and failover on normalized error codes.
- **`/offload`**: delegate one coding task to an external/local provider inside
  an isolated `.worktrees/<task>/` git worktree, then review the diff.
- **`/cross-review`**: read-only second opinion from another model family.
- **`model-delegate`**: provider-agnostic dispatcher (`claude`, `local`) with a
  normalized `--json` envelope, structured exit codes, named multi-endpoint
  local profiles, and zero-token `--check` readiness probes.
- **Quota & model router**: `quota-route.py` combines `agy usage --json`, live
  `agy models` discovery, and provider readiness to recommend a posture and the
  latest native models per role, using zero LLM tokens.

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

## Quick Start

### In Antigravity Chat (Slash Commands)

| Command | When to use | Example prompt |
| :--- | :--- | :--- |
| **`/hybrid-swarm`** | Multi-file feature or parallelizable work with cross-model review | `/hybrid-swarm implement OAuth refresh and unit tests, then cross-review` |
| **`/offload`** | One self-contained coding task delegated in an isolated `.worktrees/<task>/` branch, then reviewed by Antigravity | `/offload refactor parser.py to stream JSONL and add tests` |
| **`/cross-review`** | Read-only second opinion on a diff, PR, or architecture question (defaults to Claude Opus) | `/cross-review check my current git diff for race conditions and edge cases` |

### Controlling Quota Posture & Providers

- **Automatic (default):** `/hybrid-swarm` runs `quota-route.py` (0 LLM tokens):
  - Gemini effective quota `< 20%` -> **`offload-heavy`** (delegated workers author via thin native wrapper models; native Gemini reviews)
  - Gemini effective quota `>= 20%` -> **`balanced`** (mixes best-fit native + delegated providers)
  - No external/local providers ready -> **`native-heavy`** (native Antigravity workers)
  - Live model discovery (`agy models`) automatically selects the latest native
    `wrapper`, `fast`, `frontier`, and native 3P models without hardcoded names.
- **Manual override:** State it in your prompt:
  - `/hybrid-swarm (offload-heavy) ...` — conserve Gemini quota
  - `/hybrid-swarm (native-heavy) ...` — conserve external provider quota
  - `/hybrid-swarm (balanced) ...` — split across both
  - `/cross-review using local provider (deep) ...` — target a specific local profile

## Provider Setup

### Claude CLI (`--provider claude`, default)
Install the local `claude` CLI and sign in with your Claude Pro/Max OAuth
subscription (`claude auth login`). The adapter always runs with
`env -u ANTHROPIC_API_KEY`, `--permission-prompts none`, and `--safe-mode` by
default, and never passes `--bare`.

**Staying on the latest Claude models automatically:**
- Skills always pass unversioned aliases (`--model opus`, `--model sonnet`),
  which `claude` CLI maps to the latest model in each tier. Keep `claude` up to
  date with `claude update` so aliases advance automatically on new releases.
- Every `--json` response reports the concrete canonical model that actually ran
  (e.g. `claude-opus-5-6`), and `--check` surfaces the installed `claude` CLI
  version and any active overrides.
- For day-0 model launches before a `claude` CLI update lands (or custom role
  pins), set `ANTHROPIC_DEFAULT_OPUS_MODEL` / `ANTHROPIC_DEFAULT_SONNET_MODEL`,
  or create `~/.config/hybrid-swarm/models.json` (`HYBRID_SWARM_MODELS_CONFIG`):

```json
{
  "claude": {
    "opus": "claude-opus-5-6",
    "sonnet": "claude-sonnet-5-6"
  },
  "native": {
    "wrapper": "gemini-helium-low"
  }
}
```
Precedence: explicit `--model <id>` > `ANTHROPIC_DEFAULT_*_MODEL` env var >
`models.json` > live `claude` CLI alias / `agy models` auto-discovery.

### Local OpenAI-Compatible Servers (`--provider local`)
Works with oMLX, vLLM, llama.cpp, SGLang, LM Studio, Ollama `/v1`, or a LiteLLM
gateway.

**Single server (env vars):**
```bash
export LOCAL_LLM_BASE_URL=http://127.0.0.1:8000/v1
export LOCAL_LLM_MODEL=my-model        # optional; auto-discovers first model from /models
export LOCAL_LLM_API_KEY=...           # optional
```

**Multiple local servers / models (named profiles):**
Create `~/.config/hybrid-swarm/local.json` (or point `LOCAL_LLM_CONFIG` at a
JSON file):

```json
{
  "default": "fast",
  "profiles": {
    "fast": {
      "base_url": "http://127.0.0.1:8000/v1",
      "model": "qwen3-32b",
      "description": "Fast local model for boilerplate and quick reviews"
    },
    "deep": {
      "base_url": "http://127.0.0.1:8001/v1",
      "model": "deepseek-r1-70b",
      "api_key_env": "DEEP_LOCAL_API_KEY",
      "timeout": 600,
      "description": "Large reasoning model for hard reviews"
    }
  }
}
```

Select a profile by name with `--model <profile>` (or `-- --profile <name>` if
you also want to override `--model <raw-id>` on that server), or override the
endpoint ad-hoc with `-- --base-url <url>`:

```bash
# Check all configured providers and local profiles (0 tokens)
plugin/skills/model-delegate/scripts/run.sh --check --all

# Route directly to a named profile
plugin/skills/model-delegate/scripts/run.sh \
  --provider local --model deep --mode review --cwd . \
  -p "Check the diff for bugs" -- --git-diff
```

- Adding new providers: [docs/ADAPTER_CONTRACT.md](docs/ADAPTER_CONTRACT.md).

## Quota Router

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

## Development Workflow & Testing

```bash
./scripts/dev-link.sh            # symlink ./plugin into ~/.gemini/config/plugins/hybrid-swarm
./scripts/dev-link.sh --dry-run  # preview
./scripts/dev-link.sh --unlink   # remove the symlink

./scripts/test.sh                # bash -n + offline unittest + agy plugin validate --strict ./plugin
```

See [AGENTS.md](AGENTS.md) for repo guardrails.
