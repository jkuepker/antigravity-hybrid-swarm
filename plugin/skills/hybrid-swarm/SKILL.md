---
name: hybrid-swarm
description: >-
  Launches a multi-provider Antigravity `/swarm` that routes each task slice
  across native Antigravity models and delegated external or local providers
  (via `model-delegate` on lightweight wrapper workers), with cross-model review
  and automatic rate-limit failover. Selects `balanced`, `offload-heavy`, or
  `native-heavy` deterministically using `scripts/quota-route.py` (live
  `agy usage --json` plus provider readiness) and honors explicit overrides. Use
  when the user invokes `/hybrid-swarm` or asks for a multi-provider or
  multi-model swarm. Not for single-task delegation (use `offload` or
  `cross-review`).
---

# Smart Multi-Provider Swarm (`/hybrid-swarm`)

You are the **coordinator** of a multi-provider `/swarm` optimizing both **task
quality** and **quota efficiency** across:
1. **Native Antigravity models** — spawned via `swarm(action="add", model=...)`.
2. **Delegated external/local providers** (`claude`, `local`, ...) — invoked by
   lightweight native wrapper workers calling `../model-delegate/scripts/run.sh
   --provider <name>`.

> **Paths:** Antigravity provides this skill's exact `SKILL.md` path. Resolve
> `./scripts/quota-route.py` and `../model-delegate/scripts/run.sh` relative to
> it. When briefing workers, give them the resolved absolute paths.

## Quota Postures

- **`balanced`:** Route each slice to the best-fit provider (matrix below);
  pair authors with opposite-family reviewers.
- **`offload-heavy`** *(auto when Gemini effective quota < threshold)*: Primary
  authoring and heavy reasoning go to delegated workers (hosted on the lightest
  native wrapper model — prefer `Gemini Helium (Low)` over `Gemini Hydrogen`);
  keep native models for review and native-only tasks (browser/UI).
- **`native-heavy`** *(auto when no external provider is ready)*: Native workers
  author; delegated providers only for targeted reviews/second opinions.

If the user states a posture (`balanced`, `offload-heavy`, `native-heavy`, or
phrasing like "low on Gemini", "mostly Claude"), pass it as `--override`.

## Task Routing Matrix (`balanced`)

| Task Type | Best-Fit Route |
| :--- | :--- |
| Boilerplate, scaffolding, mechanical refactors, log/test triage | Native Gemini Helium (`Low`/`Medium`) (or fast `local` provider) |
| Large-context exploration, doc synthesis, frontend/UI + browser testing | Native Gemini Helium (`High`/`XHigh`) |
| Complex backend or multi-file implementation | Delegated (`--provider claude --model sonnet --mode edit`) |
| Hard architecture / subtle bug root-cause | Frontier delegated (`--model opus --effort high`) or strongest native (e.g. Gemini Neon / Carbon) |
| **Review & verification** | **Opposite model family from the author** |

## Coordinator Procedure

This skill explicitly authorizes you to start and manage a swarm with the
`swarm` tool.

1. **Route (0 LLM tokens):** run
   ```bash
   python3 ./scripts/quota-route.py [--override <posture>] [--json]
   ```
   It reads `agy usage --json`, runs `run.sh --check --all --json` (including
   any named local profiles configured in `~/.config/hybrid-swarm/local.json`),
   and prints the recommended posture, quota percentages, ready providers (and
   ready local profiles), and warnings. Use the posture it returns unless the
   user overrode it. If usage or readiness is unavailable it warns and degrades
   gracefully; relay the warning.
2. **Discover native models:** call `swarm(action="models")` and prefer
   **Gemini Helium** over **Gemini Hydrogen** whenever available:
   - **Delegated wrappers & simple tasks:** `Gemini Helium (Low)`
     (`gemini-helium-low`; fall back to `Gemini Helium (Medium)` or the
     lightest available native model if Helium is unavailable).
   - **Fast native coding, exploration & general workers:** `Gemini Helium`
     (`High` or `XHigh`, e.g. `gemini-helium-high` / `gemini-helium-xhigh`).
   - **Frontier reasoning, hard design & cross-model reviews:** strongest
     native Gemini (e.g. `Gemini Neon` / `Gemini Carbon`) or `Gemini Helium
     (XHigh)`.
   Do **not** pick `Gemini Hydrogen` when `Gemini Helium` is listed.
3. **Initialize UI:** load the `swarm_pane` skill if available and set a short
   `swarm(action="title", ...)`.
4. **Plan & announce:** partition work into non-overlapping file/module slices.
   Before spawning, report the router's summary block verbatim plus which
   provider owns each slice.
5. **Spawn with right-sized workspaces:** authors -> `workspace: "share"`;
   readers/reviewers -> `workspace: "inherit"`; delegated wrappers -> pinned to
   `Gemini Helium (Low)` (`gemini-helium-low`, or lightest available native
   model) using the brief below.
6. **Enforce cross-model review:** pair each author with a different
   family/provider whenever possible.
7. **Iterate via `--resume`:** wrappers save `session_id` from
   `--keep-session --json` and pass `--resume <session_id>` on follow-ups.
8. **Failover on normalized `error.code`:**
   - `rate_limited` (exit 11): stop sending work to that provider; reroute to
     another ready provider or native workers.
   - `backend_unavailable` (exit 12): retry once, then reroute.
   - `auth_error` (exit 10): do NOT fail over silently; stop, report that the
     provider needs human re-authentication, and reroute remaining work.
   - `unsupported_capability` (13) / `dependency_missing` (127): reroute.
   - If a native worker hits quota limits, downgrade it with
     `swarm(action="model", ...)` (e.g. to `Gemini Helium (Low)` /
     `Gemini Helium (Medium)`) and shift authoring to delegated wrappers.
9. **Land before killing:** merge/apply every `"share"` worker's work and verify
   tests before `swarm(action="kill", ...)`.

## Coordinator Guardrails

- Never let two workers edit the same tree; one owner per file slice.
- Never retry a failing provider in a loop.
- Do not do delegated work yourself; wrappers spend minimal tokens.
- Never use `--bare` with `claude`; keep OAuth subscription auth.
- Do not kill a worker before its work is landed and verified.

## Brief Template: Delegated Worker (Lightweight Wrapper)

```text
You are a lightweight wrapper for a delegated external/local model worker. Do
NOT do the core reasoning or coding yourself; delegate via:
  <resolved path to model-delegate>/scripts/run.sh

- Provider: <claude | local | ...>
- Mode: <edit | review | ask>
- Model: <e.g. sonnet | opus> (effort: <medium | high>)
- Allowed Bash: <e.g. --allow-bash "Bash(pytest *)" --allow-bash "Bash(git status)">
- Sessions: pass `--keep-session --json` first, read `session_id` from the JSON
  envelope, and pass `--resume <session_id>` on follow-ups.
- Repo context: tell the model to read `AGENTS.md` (if present) and target files.
- Ownership: <exact files / module / slice>
- Done looks like: <tests passing, clean git diff in your share workspace>
- Failover: if run.sh exits non-zero, read `error.code` from the JSON; stop and
  report `rate_limited`, `auth_error`, or `backend_unavailable` to the
  coordinator on the board immediately.

After each run, inspect `git status` / `git diff --stat` and post a concise
summary (changed files, test results, branch/commit) to the board.
```

## Brief Template: Native Worker / Reviewer

```text
You are a native Antigravity <author | cross-model code reviewer> in this swarm.
- Ownership: <exact files / worker diffs to review>
- When reviewing another provider's work: check correctness, edge cases, races,
  test coverage, and adherence to `AGENTS.md`. Post concise file:line findings
  to the owning worker on the board, or sign off clearly when ready to merge.
```
