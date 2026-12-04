# hybrid-swarm plugin

Multi-provider Antigravity swarms, isolated coding offload, cross-model review,
and provider-agnostic delegation with quota-aware routing.

## Skills

| Skill | Purpose |
| :--- | :--- |
| `hybrid-swarm` | `/hybrid-swarm` coordinator; `scripts/quota-route.py` picks the posture |
| `offload` | One coding task in an isolated git worktree, then review |
| `cross-review` | Read-only second opinion from another model |
| `model-delegate` | Dispatcher for the `claude` and `local` providers |

## Install

```bash
agy plugin install ./plugin
```

## Providers

- `claude`: local `claude` CLI, Pro/Max OAuth (`claude auth login`).
- `local`: OpenAI-compatible endpoint via `LOCAL_LLM_BASE_URL` (optional
  `LOCAL_LLM_MODEL`, `LOCAL_LLM_API_KEY`).

Check readiness: `skills/model-delegate/scripts/run.sh --check --all --json`.

## Quota router

```bash
python3 skills/hybrid-swarm/scripts/quota-route.py [--override <posture>] [--json]
```

See the repository `README.md` and `docs/` for development, testing, adapter
contract, and migration details.
