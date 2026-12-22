#!/usr/bin/env python3
"""Run / normalize the Claude Code CLI for the model-delegate claude adapter.

Subcommands (command to run follows a literal ``--``):

  run    [--mode M] [--model X] [--json] [--timeout S] [--cwd D] -- <cmd...>
         Reads the prompt from stdin, feeds it to <cmd>, normalizes the result.
  check  [--timeout S] [--claude-bin PATH] -- <cmd...>
         Runs `<claude> auth status` and reports readiness (zero tokens).

Python 3.9+ standard library only.
"""
import argparse
import json
import os
import re
import subprocess
import sys

# code -> (exit status, retryable, failover)
ERROR_META = {
    "invalid_args": (2, False, False),
    "auth_error": (10, False, False),
    "rate_limited": (11, False, True),
    "backend_unavailable": (12, True, True),
    "unsupported_capability": (13, False, True),
    "dependency_missing": (127, False, True),
    "execution_error": (1, False, False),
}

RATE_RE = re.compile(
    r"rate.?limit|usage limit|hit your limit|limit reached|overloaded|too many requests|"
    r"\bquota\b|\b429\b|\b529\b"
)
AUTH_RE = re.compile(
    r"not logged in|please run /login|invalid api key|invalid x-api-key|authentication|"
    r"unauthori[sz]ed|forbidden|oauth.{0,20}(error|fail|expired|invalid|token|login)|"
    r"token (has )?expired|expired token|invalid credential|missing credential|"
    r"\b401\b|\b403\b"
)
BACKEND_RE = re.compile(
    r"timed out|timeout|connection (refused|reset|error)|econn|enotfound|getaddrinfo|\bdns\b|"
    r"network|socket hang|service unavailable|temporarily unavailable|bad gateway|"
    r"gateway timeout|internal server error|\b50[0-4]\b"
)
CONTROL_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")
VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)\b")
ENV_ALIAS_VARS = {
    "opus": "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "sonnet": "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "haiku": "ANTHROPIC_DEFAULT_HAIKU_MODEL",
}


def default_models_config_path():
    explicit = os.environ.get("HYBRID_SWARM_MODELS_CONFIG")
    if explicit:
        return explicit, True
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(xdg, "hybrid-swarm", "models.json"), False


def load_claude_overrides(config_path=None):
    """Return dict of alias -> model_id from models.json and ANTHROPIC_DEFAULT_*_MODEL env vars.

    Env vars take precedence over models.json; missing default config returns {}.
    """
    overrides = {}
    if config_path is None:
        path, explicit = default_models_config_path()
    else:
        path, explicit = config_path, True
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            claude_map = data.get("claude") if isinstance(data, dict) else None
            if isinstance(claude_map, dict):
                for k, v in claude_map.items():
                    if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                        overrides[k.strip().lower()] = v.strip()
        except (OSError, ValueError):
            if explicit:
                sys.stderr.write("Warning: could not parse models config at %s\n" % path)
    for alias, env_var in ENV_ALIAS_VARS.items():
        val = (os.environ.get(env_var) or "").strip()
        if val:
            overrides[alias] = val
    return overrides


def apply_model_override(cmd, requested_model, config_path=None):
    """Rewrite `--model <alias>` in cmd when models.json defines an override (and env does not)."""
    if not requested_model:
        return cmd, requested_model
    key = requested_model.strip().lower()
    env_var = ENV_ALIAS_VARS.get(key)
    if env_var and (os.environ.get(env_var) or "").strip():
        # Let claude CLI honor the user's ANTHROPIC_DEFAULT_*_MODEL natively.
        return cmd, requested_model
    overrides = load_claude_overrides(config_path)
    target = overrides.get(key)
    if not target or target == requested_model:
        return cmd, requested_model
    new_cmd = list(cmd)
    for i in range(len(new_cmd) - 1):
        if new_cmd[i] == "--model" and new_cmd[i + 1] == requested_model:
            new_cmd[i + 1] = target
            break
    return new_cmd, target


def resolve_reported_model(obj, requested_model=None):
    """Extract the concrete canonical model that actually ran from Claude JSON output."""
    if isinstance(obj, dict):
        top = obj.get("model")
        if isinstance(top, str) and top.strip():
            return top.strip()
        usage_map = obj.get("modelUsage")
        if isinstance(usage_map, dict) and usage_map:
            candidates = []
            for idx, (key, entry) in enumerate(usage_map.items()):
                canonical = None
                tokens = 0
                cost = 0.0
                if isinstance(entry, dict):
                    cm = entry.get("canonicalModel")
                    if isinstance(cm, str) and cm.strip():
                        canonical = cm.strip()
                    tokens = (
                        _int(entry.get("inputTokens"))
                        + _int(entry.get("outputTokens"))
                        + _int(entry.get("cacheReadInputTokens"))
                        + _int(entry.get("cacheCreationInputTokens"))
                    )
                    raw_cost = entry.get("costUSD")
                    if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
                        cost = float(raw_cost)
                resolved_id = canonical or str(key)
                candidates.append((resolved_id, cost, tokens, idx))
            if requested_model:
                req_base = requested_model.strip().lower().split("[", 1)[0]
                matched = [c for c in candidates if req_base and req_base in c[0].lower()]
                if matched:
                    candidates = matched
            best = max(candidates, key=lambda c: (c[1], c[2], -c[3]))
            return best[0]
    return requested_model


def clean(text):
    """Strip ANSI escapes, CRs and other control noise (keeps \\n and \\t)."""
    return CONTROL_RE.sub("", text or "")


def classify(text, status=None):
    """Map error text (and optional HTTP status) to an error.code."""
    if isinstance(status, int):
        if status in (429, 529):
            return "rate_limited"
        if status in (401, 403):
            return "auth_error"
        if status >= 500:
            return "backend_unavailable"
    low = (text or "").lower()
    if RATE_RE.search(low):
        return "rate_limited"
    if AUTH_RE.search(low):
        return "auth_error"
    if BACKEND_RE.search(low):
        return "backend_unavailable"
    return "execution_error"


def error_dict(code, message):
    _, retryable, failover = ERROR_META[code]
    return {"code": code, "retryable": retryable, "failover": failover, "message": message}


def parse_json_output(stdout):
    """Return the Claude result object (dict) from stdout, or None."""
    s = clean(stdout).strip()
    if not s:
        return None
    candidates = [s] + list(reversed(s.splitlines()))
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, list):
            dicts = [o for o in obj if isinstance(o, dict)]
            results = [o for o in dicts if o.get("type") == "result"]
            obj = (results or dicts or [None])[-1]
        if isinstance(obj, dict):
            return obj
    return None


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def normalize(exit_code, stdout, stderr, mode=None, model=None, timed_out=False, timeout=None):
    """Build (envelope, exit_status) from a finished Claude invocation."""
    obj = parse_json_output(stdout)
    stderr_clean = clean(stderr).strip()
    is_error = bool(obj and obj.get("is_error"))
    envelope = {
        "ok": False, "provider": "claude", "mode": mode, "model": model, "session_id": None,
        "text": "", "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "error": None, "raw": {},
    }

    if timed_out or exit_code != 0 or is_error:
        result_text = obj.get("result") if obj and isinstance(obj.get("result"), str) else ""
        if timed_out:
            code = "backend_unavailable"
            message = "claude timed out after %ss" % timeout
        else:
            status = obj.get("api_error_status") if obj else None
            subtype = str(obj.get("subtype", "")) if obj else ""
            code = classify(" ".join([stderr_clean, result_text, subtype]), status)
            message = (
                result_text.strip() or stderr_clean
                or clean(stdout).strip() or "claude exited with code %s" % exit_code
            )
        envelope["error"] = error_dict(code, message[:2000])
        if obj and isinstance(obj.get("session_id"), str):
            envelope["session_id"] = obj["session_id"]
        envelope["raw"] = obj if obj is not None else {}
        if timed_out or obj is None:
            envelope["raw"] = dict(envelope["raw"], exit_code=exit_code, stderr=stderr_clean[:2000])
        return envelope, ERROR_META[code][0]

    envelope["ok"] = True
    if obj is None:
        envelope["text"] = clean(stdout).strip()
        envelope["raw"] = {"stdout": envelope["text"]}
        return envelope, 0
    result = obj.get("result")
    envelope["text"] = result if isinstance(result, str) else ""
    if isinstance(obj.get("session_id"), str):
        envelope["session_id"] = obj["session_id"]
    usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
    inp, out = _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
    envelope["usage"] = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}
    envelope["model"] = resolve_reported_model(obj, model)
    envelope["raw"] = obj
    return envelope, 0


def emit(envelope, status, as_json):
    err = envelope.get("error")
    if as_json:
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    elif envelope["ok"]:
        text = envelope["text"]
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    if err:
        sys.stderr.write("Error [%s]: %s\n" % (err["code"], err["message"]))
    sys.stdout.flush()
    return status


def run_command(cmd, stdin_bytes, timeout=None, cwd=None):
    """Return (exit_code, stdout, stderr, timed_out); exit 127 if the binary is missing."""
    stdin_kw = {"input": stdin_bytes} if stdin_bytes is not None else {"stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, cwd=cwd, **stdin_kw
        )
    except subprocess.TimeoutExpired as exc:
        return 124, (exc.stdout or b"").decode("utf-8", "replace"), \
            (exc.stderr or b"").decode("utf-8", "replace"), True
    except (FileNotFoundError, PermissionError) as exc:
        return 127, "", "command not runnable: %s" % exc, False
    return proc.returncode, proc.stdout.decode("utf-8", "replace"), \
        proc.stderr.decode("utf-8", "replace"), False


def check_status(exit_code, stdout, stderr, timed_out=False):
    """Interpret `claude auth status` -> (result dict, exit status)."""
    def result(ready, code, message, details=None):
        return {"ok": ready, "provider": "claude", "ready": ready, "code": code,
                "message": message, "details": details or {}}, (0 if ready else ERROR_META[code][0])

    if timed_out:
        return result(False, "backend_unavailable", "`claude auth status` timed out")
    if exit_code == 127:
        return result(False, "dependency_missing", clean(stderr).strip() or "claude CLI not runnable")

    text = clean(stdout).strip()
    data = None
    for cand in (text, text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""):
        if not cand:
            continue
        try:
            parsed = json.loads(cand)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            data = parsed
            break

    if data is not None and "loggedIn" in data:
        method = data.get("authMethod")
        details = {"logged_in": bool(data["loggedIn"]),
                   "auth_method": method if isinstance(method, str) else None,
                   "subscription_type": data.get("subscriptionType")}
        if not data["loggedIn"]:
            return result(False, "auth_error", "Not logged in. Run `claude auth login`.", details)
        if isinstance(method, str) and re.search(r"api[_ -]?key", method, re.I):
            return result(False, "auth_error",
                          "Logged in with an API key, not the OAuth subscription login.", details)
        return result(True, None, "Logged in via OAuth.", details)

    combined = (text + " " + clean(stderr)).lower()
    if re.search(r"not logged in|loggedin\W+false", combined):
        return result(False, "auth_error", "Not logged in. Run `claude auth login`.",
                      {"logged_in": False})
    if exit_code == 0 and re.search(r"logged in", combined):
        return result(True, None, "Logged in.", {"logged_in": True})
    code = classify(combined)
    msg = (clean(stderr).strip() or text or "unrecognized `claude auth status` output")[:500]
    return result(False, code, msg, {"exit_code": exit_code})


def split_command(argv):
    if "--" not in argv:
        return argv, []
    i = argv.index("--")
    return argv[:i], argv[i + 1:]


def probe_cli_version(claude_bin, timeout=5.0):
    """Run `<claude> --version` locally (0 tokens, 0 network) and parse semver if present."""
    if not claude_bin:
        return None
    code, out, err, timed_out = run_command(
        ["env", "-u", "ANTHROPIC_API_KEY", claude_bin, "--version"], None, timeout
    )
    if timed_out or code != 0:
        return None
    text = clean(out).strip()
    # Ignore JSON responses from minimal test mocks that do not implement --version.
    if text.startswith("{") or text.startswith("["):
        return None
    m = VERSION_RE.search(text)
    return m.group(1) if m else None


def main(argv=None):
    head, cmd = split_command(list(sys.argv[1:] if argv is None else argv))
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--mode")
    run_p.add_argument("--model")
    run_p.add_argument("--json", action="store_true")
    run_p.add_argument("--timeout", type=float)
    run_p.add_argument("--cwd")
    chk_p = sub.add_parser("check")
    chk_p.add_argument("--json", action="store_true")
    chk_p.add_argument("--timeout", type=float, default=20.0)
    chk_p.add_argument("--claude-bin")
    args = parser.parse_args(head)
    if not cmd:
        parser.error("missing command after --")

    if args.action == "run":
        cmd, effective_model = apply_model_override(cmd, args.model)
        prompt = sys.stdin.buffer.read()
        code, out, err, timed_out = run_command(cmd, prompt, args.timeout, args.cwd)
        if code == 127 and not timed_out:
            envelope = {"ok": False, "provider": "claude", "mode": args.mode, "model": effective_model,
                        "session_id": None, "text": "",
                        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                        "error": error_dict("dependency_missing", clean(err).strip()), "raw": {}}
            return emit(envelope, 127, args.json)
        envelope, status = normalize(code, out, err, args.mode, effective_model, timed_out, args.timeout)
        return emit(envelope, status, args.json)

    code, out, err, timed_out = run_command(cmd, None, args.timeout)
    res, status = check_status(code, out, err, timed_out)
    if res["ready"]:
        ver = probe_cli_version(args.claude_bin, timeout=min(5.0, args.timeout))
        if ver:
            res["details"]["cli_version"] = ver
        overrides = load_claude_overrides()
        if overrides:
            res["details"]["model_overrides"] = overrides
    if args.json:
        sys.stdout.write(json.dumps(res) + "\n")
    elif res["ready"]:
        extra = []
        if res["details"].get("cli_version"):
            extra.append("CLI %s" % res["details"]["cli_version"])
        if res["details"].get("model_overrides"):
            pairs = ", ".join("%s->%s" % (k, v) for k, v in sorted(res["details"]["model_overrides"].items()))
            extra.append("overrides: %s" % pairs)
        suffix = (" (%s)" % "; ".join(extra)) if extra else ""
        sys.stdout.write("claude: ready - %s%s\n" % (res["message"], suffix))
    if not res["ready"]:
        sys.stderr.write("claude: not ready (%s) - %s\n" % (res["code"], res["message"]))
    return status


if __name__ == "__main__":
    sys.exit(main())
