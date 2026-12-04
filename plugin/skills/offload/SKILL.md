---
name: offload
description: >-
  Offloads a self-contained coding task to a delegated external or local model
  provider via `model-delegate` (defaults to Claude Sonnet on the user's Claude
  subscription; the OpenAI-compatible `local` provider is also supported) inside
  an isolated `.worktrees/<task>/` git worktree, then cross-model reviews the
  diff before merging. Use when the user invokes `/offload` or asks to delegate
  a single coding task outside a swarm. Not for multi-worker swarms (use
  `hybrid-swarm`) or read-only reviews (use `cross-review`).
---

# Isolated Coding Task Offload (`/offload`)

Offloads one implementation task to an external or local provider via
`../model-delegate/scripts/run.sh` inside an isolated git worktree, then uses
Antigravity (you) for cross-model review before merging.

> **Paths:** Antigravity provides this skill's exact `SKILL.md` path; resolve
> `../model-delegate/scripts/run.sh` relative to it and use the absolute result
> in commands.

## Steps

1. **Pick provider & model** from the user's prompt (default:
   `--provider claude --model sonnet`). `--provider local` works for
   OpenAI-compatible endpoints but its `edit` mode may exit `13`
   (`unsupported_capability`); use `claude` for edits unless an edit bridge is
   configured. See `../model-delegate/SKILL.md`.
   Optionally check readiness first: `../model-delegate/scripts/run.sh --check --provider <name>`.
2. **Isolate the checkout:** verify `.worktrees/` is git-ignored
   (`git check-ignore -q .worktrees/x`), then:
   ```bash
   git worktree add .worktrees/<task> -b <task>
   ```
3. **Delegate implementation:**
   ```bash
   ../model-delegate/scripts/run.sh \
     --provider claude --mode edit --cwd "<repo>/.worktrees/<task>" \
     --model sonnet --keep-session --json \
     --allow-bash "Bash(<test-cmd> *)" --allow-bash "Bash(git status)" \
     -p "<clear task spec, files to inspect incl. AGENTS.md if present, and verification command>"
   ```
   Save `session_id` from the structured `--json` envelope. On non-zero exit,
   read `error.code`: `rate_limited` / `backend_unavailable` -> try another
   provider or stop; `auth_error` -> tell the user to re-authenticate.
4. **Cross-model review:** inspect `git -C .worktrees/<task> diff` and the test
   output yourself. For fixes, send a follow-up with `--resume <session_id>`.
5. **Land & clean up:** summarize the diff and test results (or merge if asked),
   then `git worktree remove .worktrees/<task>` once merged/done.
