# Migrating from loose skills to the plugin

If you previously copied `model-delegate`, `hybrid-swarm`, `offload`, and
`cross-review` into `~/.gemini/config/skills/`, installing the plugin without
removing those copies produces **duplicate skills and duplicate triggers**.
Migrate once, in this order.

## 1. Install the plugin

```bash
agy plugin install ./plugin          # normal install
# or, for development:
./scripts/dev-link.sh                # symlinks ./plugin into ~/.gemini/config/plugins/hybrid-swarm
```

Confirm with `agy plugin validate --strict ./plugin`.

## 2. Preview the migration (dry run)

```bash
./scripts/migrate-loose-skills.sh
```

It refuses to run unless the plugin is installed or linked, then lists which of
the four loose skill folders exist and what would happen. Nothing changes
without `--apply`.

## 3. Apply

```bash
./scripts/migrate-loose-skills.sh --apply            # move to ~/.gemini/config/skills-backup-<timestamp>/
./scripts/migrate-loose-skills.sh --apply --delete   # remove instead of backing up
```

Only the four skills above are touched. Unrelated skills and
`~/.gemini/config/config.json` are never modified.

## 4. Verify

- Start a new turn or chat (plugins load live with no restart needed).
- Each of `/hybrid-swarm`, `/offload`, `/cross-review` should appear once.
- Run `python3 plugin/skills/hybrid-swarm/scripts/quota-route.py` to confirm the
  router and provider checks work.

## Rollback

Move the folders from `~/.gemini/config/skills-backup-<timestamp>/` back into
`~/.gemini/config/skills/` and run `./scripts/dev-link.sh --unlink` (or
`agy plugin uninstall hybrid-swarm`) so only one copy is active.

## What changed

Scripts are now referenced relative to each skill's `SKILL.md`, the `local`
provider and `--check` exist, `--json` output is normalized, and
`quota-route.py` replaces manual `agy usage` parsing.
