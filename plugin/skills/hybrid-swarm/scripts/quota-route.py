#!/usr/bin/env python3
"""Deterministic quota/readiness + live native model router for /hybrid-swarm (zero LLM tokens).

Combines Antigravity quota (`agy usage --json` or --usage-file), live native
models (`agy models` or --models-file), and provider readiness
(`model-delegate/scripts/run.sh --check --all --json`) and prints a recommended
swarm posture (`balanced` | `offload-heavy` | `native-heavy`) plus the latest
resolved native models per role.

Python 3.9+ standard library only.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

POSTURES = ("balanced", "offload-heavy", "native-heavy")
GEMINI_IDS = ("gemini-weekly", "gemini-5h")
THIRD_PARTY_IDS = ("3p-weekly", "3p-5h")
KNOWN_IDS = GEMINI_IDS + THIRD_PARTY_IDS
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FAST_TIER_TOKENS = frozenset(("flash", "lite", "mini", "fast", "nano", "helium", "hydrogen", "haiku"))
FRONTIER_TIER_TOKENS = frozenset(("pro", "ultra", "neon", "carbon"))
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MODEL_LINE_RE = re.compile(r"^([a-z0-9][a-z0-9._-]*)(?:\t+|\s{2,})(.+?)\s*$")
LABEL_EFFORT_RE = re.compile(r"\((low|medium|high|xhigh|max)\)\s*$", re.I)
NATIVE_ROLES = ("wrapper", "fast", "frontier", "claude_opus", "claude_sonnet")


def default_run_script():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(
        os.path.join(here, "..", "..", "model-delegate", "scripts", "run.sh")
    )


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_usage(data):
    """Return (buckets dict id->fraction for active known buckets, warnings)."""
    warnings = []
    if not isinstance(data, dict):
        raise ValueError("usage JSON is not an object")
    cmd = data.get("command")
    payload = cmd.get("data") if isinstance(cmd, dict) else data.get("data", data)
    groups = payload.get("groups") if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        raise ValueError("usage JSON has no command.data.groups list")
    buckets = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            bid = bucket.get("id")
            if bid not in KNOWN_IDS or bucket.get("disabled") is True:
                continue
            frac = _num(bucket.get("remaining_fraction"))
            if frac is None:
                warnings.append("Bucket %s has no numeric remaining_fraction." % bid)
                continue
            buckets[bid] = frac
    return buckets, warnings


def load_usage(args):
    """Return (usage_available, buckets, warnings)."""
    try:
        if args.usage_file:
            with open(args.usage_file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        else:
            agy = shutil.which("agy")
            if not agy:
                return False, {}, ["`agy` not found on PATH; Antigravity usage unavailable."]
            proc = subprocess.run(
                [agy, "usage", "--json"],
                capture_output=True, text=True, timeout=30,
            )
            if proc.returncode != 0:
                return False, {}, [
                    "`agy usage --json` failed (exit %d); Antigravity usage unavailable."
                    % proc.returncode
                ]
            raw = proc.stdout
        buckets, warns = parse_usage(json.loads(raw))
    except (OSError, subprocess.SubprocessError) as exc:
        return False, {}, ["Could not read Antigravity usage: %s" % exc]
    except ValueError as exc:  # includes json.JSONDecodeError
        return False, {}, ["Malformed Antigravity usage data: %s" % exc]
    if not any(b in buckets for b in GEMINI_IDS):
        warns.append("No active Gemini quota buckets found; usage treated as unavailable.")
        return False, buckets, warns
    return True, buckets, warns


def default_models_config_path():
    explicit = os.environ.get("HYBRID_SWARM_MODELS_CONFIG")
    if explicit:
        return explicit, True
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(xdg, "hybrid-swarm", "models.json"), False


def load_native_overrides(config_path=None):
    """Return (native_overrides dict, warnings) from optional models.json."""
    warnings = []
    if config_path is not None:
        path, explicit = config_path, True
    else:
        path, explicit = default_models_config_path()
    if not path or not os.path.isfile(path):
        if explicit and config_path is not None:
            warnings.append("Models config file not found: %s" % path)
        return {}, warnings
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        warnings.append("Could not parse models config %s: %s" % (path, exc))
        return {}, warnings
    native_map = data.get("native") if isinstance(data, dict) else None
    if not isinstance(native_map, dict):
        return {}, warnings
    overrides = {}
    for role in NATIVE_ROLES:
        val = native_map.get(role)
        if isinstance(val, str) and val.strip():
            overrides[role] = val.strip()
    return overrides, warnings


def parse_models_output(raw):
    """Parse `agy models` text (or JSON fixture) into ordered [{id, label}]."""
    text = ANSI_RE.sub("", raw or "")
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "[{":
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("models"), list):
            parsed = parsed["models"]
        if isinstance(parsed, list):
            items, seen = [], set()
            for row in parsed:
                if isinstance(row, str) and row.strip():
                    mid, label = row.strip(), row.strip()
                elif isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip():
                    mid = row["id"].strip()
                    label = str(row.get("label") or row.get("name") or mid).strip()
                else:
                    continue
                if mid not in seen:
                    seen.add(mid)
                    items.append({"id": mid, "label": label})
            return items

    items, seen = [], set()
    for raw_line in text.splitlines():
        # Spinner frames use carriage returns; keep the final overwritten segment.
        line = raw_line.rsplit("\r", 1)[-1].strip()
        if not line:
            continue
        m = MODEL_LINE_RE.match(line)
        if not m:
            continue
        mid, label = m.group(1), m.group(2).strip()
        if mid in seen:
            continue
        seen.add(mid)
        items.append({"id": mid, "label": label})
    return items


def _normalize_version(parts):
    nums = list(parts)
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def _model_meta(entry):
    """Extract (provider, base_family, version_tuple, effort, is_orchestrator)."""
    mid = entry["id"]
    label = entry["label"]
    low_id = mid.lower()
    low_label = label.lower()
    is_orchestrator = ("orchestrator" in low_id) or ("orchestrator" in low_label)

    tokens = [t for t in re.split(r"[-_.]+", low_id) if t]
    effort = None
    if tokens and tokens[-1] in EFFORTS:
        effort = tokens.pop()
    else:
        lm = LABEL_EFFORT_RE.search(label)
        if lm:
            effort = lm.group(1).lower()

    name_tokens = []
    ver_parts = []
    for tok in tokens:
        if tok.isdigit():
            ver_parts.append(int(tok))
        else:
            name_tokens.append(tok)

    provider = name_tokens[0] if name_tokens else "unknown"
    if provider in ("o1", "o3", "o4", "codex", "gpt"):
        provider = "openai"
    base_family = "-".join(name_tokens) if name_tokens else low_id
    return provider, base_family, _normalize_version(ver_parts), effort, is_orchestrator


def _pick_effort(efforts_map, preference):
    for key in preference:
        if key in efforts_map:
            return efforts_map[key]
    return next(iter(efforts_map.values())) if efforts_map else None


def resolve_native_models(entries, overrides=None):
    """Deterministically pick latest native models per role from ordered catalog entries."""
    overrides = overrides or {}
    by_id = {e["id"]: e for e in entries}

    non_orch = []
    orch = []
    for idx, entry in enumerate(entries):
        prov, base, ver, effort, is_orch = _model_meta(entry)
        rec = (idx, prov, base, ver, effort, entry)
        (orch if is_orch else non_orch).append(rec)

    pool = non_orch or orch
    grouped = {}
    for idx, prov, base, ver, effort, entry in pool:
        key = (prov, base, ver)
        grp = grouped.get(key)
        if grp is None:
            grp = {"provider": prov, "base": base, "version": ver,
                   "first_index": idx, "efforts": {}}
            grouped[key] = grp
        if effort not in grp["efforts"]:
            grp["efforts"][effort] = entry

    # Within the exact same base family (e.g. claude-opus 5.6 vs 5.5, or gemini-flash 5 vs 4),
    # always choose the highest numeric version while preserving the family's earliest catalog slot.
    latest_by_base = {}
    for grp in grouped.values():
        bkey = (grp["provider"], grp["base"])
        prev = latest_by_base.get(bkey)
        if prev is None:
            latest_by_base[bkey] = dict(grp)
        else:
            earliest = min(prev["first_index"], grp["first_index"])
            if grp["version"] > prev["version"] or (
                grp["version"] == prev["version"] and grp["first_index"] < prev["first_index"]
            ):
                winner = dict(grp)
                winner["first_index"] = earliest
                latest_by_base[bkey] = winner
            else:
                prev["first_index"] = earliest

    families = sorted(latest_by_base.values(), key=lambda g: g["first_index"])
    gemini_fams = [f for f in families if f["provider"] == "gemini"]

    def is_fast_gemini(fam):
        toks = set(fam["base"].split("-"))
        return bool(toks & FAST_TIER_TOKENS) and not bool(toks & FRONTIER_TIER_TOKENS)

    fast_fams = [f for f in gemini_fams if is_fast_gemini(f)]
    frontier_fams = [f for f in gemini_fams if not is_fast_gemini(f)]

    frontier_fam = frontier_fams[0] if frontier_fams else (gemini_fams[0] if gemini_fams else None)
    fast_fam = fast_fams[0] if fast_fams else (gemini_fams[-1] if gemini_fams else None)

    resolved = {}
    role_picks = [
        ("wrapper", fast_fam, ("low", "medium", None, "high", "xhigh", "max")),
        ("fast", fast_fam, ("high", "xhigh", "medium", None, "low", "max")),
        ("frontier", frontier_fam, ("high", "xhigh", "medium", None, "low", "max")),
    ]
    for role, fam, pref in role_picks:
        if fam:
            chosen = _pick_effort(fam["efforts"], pref)
            if chosen:
                resolved[role] = {"id": chosen["id"], "label": chosen["label"], "source": "discovered"}

    for role, base_name in (("claude_opus", "claude-opus"), ("claude_sonnet", "claude-sonnet")):
        fam = latest_by_base.get(("claude", base_name))
        if fam:
            chosen = _pick_effort(fam["efforts"], ("high", "xhigh", "medium", None, "low", "max"))
            if chosen:
                resolved[role] = {"id": chosen["id"], "label": chosen["label"], "source": "discovered"}

    for role, model_id in overrides.items():
        if role in NATIVE_ROLES and model_id:
            known = by_id.get(model_id)
            resolved[role] = {
                "id": model_id,
                "label": known["label"] if known else model_id,
                "source": "override",
            }
    return resolved


def load_native_models(args):
    """Return (models_available, entries, resolved_roles, warnings)."""
    overrides, warnings = load_native_overrides(args.models_config)
    if args.skip_model_discovery:
        resolved = resolve_native_models([], overrides)
        return False, [], resolved, warnings
    try:
        if args.models_file:
            with open(args.models_file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        else:
            agy = shutil.which("agy")
            if not agy:
                warnings.append("`agy` not found on PATH; native model discovery unavailable.")
                return False, [], resolve_native_models([], overrides), warnings
            proc = subprocess.run(
                [agy, "models"],
                capture_output=True, text=True, timeout=30,
            )
            if proc.returncode != 0:
                warnings.append(
                    "`agy models` failed (exit %d); native model discovery unavailable."
                    % proc.returncode
                )
                return False, [], resolve_native_models([], overrides), warnings
            raw = proc.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        warnings.append("Could not discover native models: %s" % exc)
        return False, [], resolve_native_models([], overrides), warnings

    entries = parse_models_output(raw)
    if not entries:
        warnings.append("No native models parsed from `agy models`; falling back to swarm(action=\"models\").")
        return False, [], resolve_native_models([], overrides), warnings
    return True, entries, resolve_native_models(entries, overrides), warnings


def check_providers(args):
    """Return (checks_ran, providers, ready_providers, warnings)."""
    run_script = args.run_script or default_run_script()
    if not os.path.isfile(run_script):
        return False, {}, [], ["run.sh not found at %s; provider readiness unknown." % run_script]
    cmd = [run_script] if os.access(run_script, os.X_OK) else ["bash", run_script]
    cmd += ["--check", "--all", "--json"]
    env = dict(os.environ)
    if args.providers_dir:
        env["MODEL_DELEGATE_PROVIDERS_DIR"] = args.providers_dir
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, {}, [], ["Provider check could not run: %s" % exc]
    try:
        data = json.loads(proc.stdout)
        ready = data["ready_providers"]
        providers = data.get("providers", {})
        if not isinstance(ready, list):
            raise ValueError("ready_providers is not a list")
    except (ValueError, KeyError, TypeError):
        return False, {}, [], [
            "Provider check failed or returned unparseable output (exit %d); readiness unknown."
            % proc.returncode
        ]
    return True, providers, [str(r) for r in ready], []


def decide(args, gemini_effective, checks_ran, ready):
    warnings = []
    if args.override:
        if args.override == "offload-heavy" and checks_ran and not ready:
            warnings.append(
                "offload-heavy forced but no external providers are ready; delegated work will fail."
            )
        return args.override, "Explicit --override %s." % args.override, True, warnings
    if checks_ran and not ready:
        warnings.append("No external providers are ready; falling back to native-heavy.")
        return "native-heavy", "No ready external providers.", False, warnings
    if gemini_effective is not None and gemini_effective < args.threshold:
        return (
            "offload-heavy",
            "Gemini effective quota %.1f%% is below threshold %.1f%%."
            % (gemini_effective * 100, args.threshold * 100),
            False,
            warnings,
        )
    if gemini_effective is None:
        return "balanced", "Antigravity usage unavailable; defaulting to balanced.", False, warnings
    return (
        "balanced",
        "Gemini effective quota %.1f%% is at or above threshold %.1f%%."
        % (gemini_effective * 100, args.threshold * 100),
        False,
        warnings,
    )


def pct(value):
    return "n/a" if value is None else "%.1f%%" % (value * 100)


def build_summary(result):
    usage = result["antigravity_usage"]
    buckets = usage["buckets"]
    lines = ["### Hybrid Swarm Quota Router", ""]
    if result["usage_available"]:
        lines.append("- **Antigravity Gemini (effective):** %s" % pct(usage["gemini_effective"]))
        for bid in KNOWN_IDS:
            if bid in buckets:
                lines.append("  - `%s`: %s" % (bid, pct(buckets[bid])))
    else:
        lines.append("- **Antigravity usage:** unavailable")
    if result["providers_checked"]:
        ready = result["ready_providers"]
        providers = result.get("providers") or {}
        labels = []
        for name in ready:
            p_info = providers.get(name) if isinstance(providers, dict) else None
            details = p_info.get("details") if isinstance(p_info, dict) else None
            sub = details.get("ready_profiles") if isinstance(details, dict) else None
            if isinstance(sub, list) and sub:
                labels.append("%s (%s)" % (name, ", ".join(str(x) for x in sub)))
            elif isinstance(details, dict) and (details.get("cli_version") or details.get("model_overrides")):
                meta = []
                if details.get("cli_version"):
                    meta.append("CLI %s" % details["cli_version"])
                if isinstance(details.get("model_overrides"), dict) and details["model_overrides"]:
                    ov = ", ".join("%s->%s" % (k, v) for k, v in sorted(details["model_overrides"].items()))
                    meta.append(ov)
                labels.append("%s (%s)" % (name, "; ".join(meta)))
            else:
                labels.append(name)
        lines.append("- **Ready providers:** %s" % (", ".join(labels) if labels else "none"))
    else:
        lines.append("- **Ready providers:** unknown (checks skipped or failed)")
    lines.append("- **Recommended posture:** `%s`%s" % (
        result["posture"], " (override)" if result["override_applied"] else ""))
    lines.append("- **Reason:** %s" % result["reason"])
    native_models = result.get("native_models") or {}
    if native_models:
        src = "live from `agy models`" if result.get("native_models_available") else "from config overrides"
        lines.append("- **Resolved native models** (%s):" % src)
        role_labels = (
            ("wrapper", "Wrapper / lightweight"),
            ("fast", "Fast native worker"),
            ("frontier", "Frontier native / reviewer"),
            ("claude_opus", "Native Claude Opus"),
            ("claude_sonnet", "Native Claude Sonnet"),
        )
        for role, title in role_labels:
            item = native_models.get(role)
            if isinstance(item, dict) and item.get("id"):
                tag = " *(override)*" if item.get("source") == "override" else ""
                if item.get("label") and item["label"] != item["id"]:
                    lines.append("  - **%s:** `%s` (%s)%s" % (title, item["id"], item["label"], tag))
                else:
                    lines.append("  - **%s:** `%s`%s" % (title, item["id"], tag))
    for w in result["warnings"]:
        lines.append("- **Warning:** %s" % w)
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description="Quota-aware posture and model router for /hybrid-swarm.")
    p.add_argument("--override", choices=POSTURES)
    p.add_argument("--threshold", type=float, default=0.20)
    p.add_argument("--usage-file")
    p.add_argument("--models-file")
    p.add_argument("--models-config")
    p.add_argument("--skip-model-discovery", action="store_true")
    p.add_argument("--run-script")
    p.add_argument("--providers-dir")
    p.add_argument("--skip-provider-checks", action="store_true")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    warnings = []
    usage_available, buckets, w = load_usage(args)
    warnings += w
    gem = [buckets[b] for b in GEMINI_IDS if b in buckets]
    gemini_effective = min(gem) if gem and usage_available else None

    models_available, discovered_models, native_models, w = load_native_models(args)
    warnings += w

    if args.skip_provider_checks:
        checks_ran, providers, ready = False, {}, []
    else:
        checks_ran, providers, ready, w = check_providers(args)
        warnings += w

    posture, reason, overridden, w = decide(args, gemini_effective, checks_ran, ready)
    warnings += w

    result = {
        "posture": posture,
        "reason": reason,
        "override_applied": overridden,
        "threshold": args.threshold,
        "usage_available": usage_available,
        "antigravity_usage": {"gemini_effective": gemini_effective, "buckets": buckets},
        "native_models_available": models_available,
        "native_models": native_models,
        "discovered_models_count": len(discovered_models),
        "providers": providers,
        "ready_providers": ready,
        "providers_checked": checks_ran,
        "warnings": warnings,
    }
    result["summary"] = build_summary(result)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
