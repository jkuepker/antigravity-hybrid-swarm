# hybrid-swarm (Antigravity Plugin)

Bundles four skills for multi-provider swarms and model delegation:

- **`/hybrid-swarm`** — Quota-aware multi-provider `/swarm` coordinator with cross-model review and automatic rate-limit failover.
- **`/offload`** — Single-task coding delegation inside an isolated `.worktrees/<task>/` git worktree.
- **`/cross-review`** — Read-only cross-model code review or architectural second opinion.
- **`model-delegate`** — Provider-agnostic CLI dispatcher (`claude` OAuth CLI and `local` OpenAI-compatible servers, including multi-endpoint named profiles via `~/.config/hybrid-swarm/local.json`).

## Quick Setup

- **Claude CLI:** Sign in via `claude auth login` (OAuth subscription; `ANTHROPIC_API_KEY` is always unset).
- **Local LLM(s):** Set `LOCAL_LLM_BASE_URL` for a single server, or define multiple named endpoints in `~/.config/hybrid-swarm/local.json`.
- **Check readiness (0 tokens):**
  ```bash
  ./skills/model-delegate/scripts/run.sh --check --all
  python3 ./skills/hybrid-swarm/scripts/quota-route.py
  ```
