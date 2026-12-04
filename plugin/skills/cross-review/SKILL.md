---
name: cross-review
description: >-
  Runs a read-only cross-model code review or architectural second opinion using
  a delegated external or local provider via `model-delegate` (defaults to
  Claude Opus on the user's Claude subscription; the OpenAI-compatible `local`
  provider is also supported). Use when the user invokes `/cross-review` or asks
  for a cross-model review or second opinion. Not for editing files (use
  `offload`) or multi-worker swarms (use `hybrid-swarm`).
---

# Cross-Model Read-Only Review (`/cross-review`)

Delegates a read-only review or second opinion to an external/local model via
`../model-delegate/scripts/run.sh`.

> **Paths:** Antigravity provides this skill's exact `SKILL.md` path; resolve
> `../model-delegate/scripts/run.sh` relative to it and use the absolute result.

## Steps

1. Pick provider & model from the user's prompt (default:
   `--provider claude --model opus --effort high`). `--provider local` reviews
   via an OpenAI-compatible endpoint; since it has no repo tools, attach context
   with `-- --git-diff [<rev>]` or `-- --context-file <relpath>`. See
   `../model-delegate/SKILL.md`.
2. Determine the target (default: current `git diff`, staged changes, branch
   diff vs `main`, or the files/question named).
3. Run in `review` mode (or `--mode ask` for pure design questions):
   ```bash
   ../model-delegate/scripts/run.sh \
     --provider claude --mode review --cwd "<repo-or-dir>" \
     --model opus --effort high --json \
     --allow-bash "Bash(git diff *)" --allow-bash "Bash(git log *)" \
     --allow-bash "Bash(git status)" \
     -p "<concise review brief naming target files/diff and what to check>"
   ```
   Add `--keep-session` to continue the discussion later with
   `--resume <session_id>` (read `session_id` from the `--json` envelope). On
   failure, use `error.code` (`rate_limited`, `auth_error`,
   `backend_unavailable`) to report or switch provider.
4. Present the findings from `text` concisely, noting where you agree,
   disagree, or spot additional edge cases.
