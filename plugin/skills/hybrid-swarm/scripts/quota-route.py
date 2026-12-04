#!/usr/bin/env python3
"""Deterministic quota/readiness router for /hybrid-swarm (zero LLM tokens).

Combines Antigravity quota (`agy usage --json` or --usage-file) with provider
readiness (`model-delegate/scripts/run.sh --check --all --json`) and prints a
recommended swarm posture: balanced | offload-heavy | native-heavy.

Python 3.9+ standard library only.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

POSTURES = ("balanced", "offload-heavy", "native-heavy")
GEMINI_IDS = ("gemini-weekly", "gemini-5h")
THIRD_PARTY_IDS = ("3p-weekly", "3p-5h")
KNOWN_IDS = GEMINI_IDS + THIRD_PARTY_IDS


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
            else:
                labels.append(name)
        lines.append("- **Ready providers:** %s" % (", ".join(labels) if labels else "none"))
    else:
        lines.append("- **Ready providers:** unknown (checks skipped or failed)")
    lines.append("- **Recommended posture:** `%s`%s" % (
        result["posture"], " (override)" if result["override_applied"] else ""))
    lines.append("- **Reason:** %s" % result["reason"])
    for w in result["warnings"]:
        lines.append("- **Warning:** %s" % w)
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description="Quota-aware posture router for /hybrid-swarm.")
    p.add_argument("--override", choices=POSTURES)
    p.add_argument("--threshold", type=float, default=0.20)
    p.add_argument("--usage-file")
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
