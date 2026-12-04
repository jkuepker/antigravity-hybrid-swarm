#!/usr/bin/env python3
"""Run / normalize the Claude Code CLI for the model-delegate claude adapter.

Subcommands (command to run follows a literal ``--``):

  run    [--mode M] [--model X] [--json] [--timeout S] [--cwd D] -- <cmd...>
         Reads the prompt from stdin, feeds it to <cmd>, normalizes the result.
  check  [--timeout S] -- <cmd...>
         Runs `<claude> auth status` and reports readiness (zero tokens).

Python 3.9+ standard library only.
"""
import argparse
import json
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
    if isinstance(obj.get("model"), str):
        envelope["model"] = obj["model"]
    elif not model and isinstance(obj.get("modelUsage"), dict) and obj["modelUsage"]:
        envelope["model"] = next(iter(obj["modelUsage"]))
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
    args = parser.parse_args(head)
    if not cmd:
        parser.error("missing command after --")

    if args.action == "run":
        prompt = sys.stdin.buffer.read()
        code, out, err, timed_out = run_command(cmd, prompt, args.timeout, args.cwd)
        if code == 127 and not timed_out:
            envelope = {"ok": False, "provider": "claude", "mode": args.mode, "model": args.model,
                        "session_id": None, "text": "",
                        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                        "error": error_dict("dependency_missing", clean(err).strip()), "raw": {}}
            return emit(envelope, 127, args.json)
        envelope, status = normalize(code, out, err, args.mode, args.model, timed_out, args.timeout)
        return emit(envelope, status, args.json)

    code, out, err, timed_out = run_command(cmd, None, args.timeout)
    res, status = check_status(code, out, err, timed_out)
    if args.json:
        sys.stdout.write(json.dumps(res) + "\n")
    elif res["ready"]:
        sys.stdout.write("claude: ready - %s\n" % res["message"])
    if not res["ready"]:
        sys.stderr.write("claude: not ready (%s) - %s\n" % (res["code"], res["message"]))
    return status


if __name__ == "__main__":
    sys.exit(main())
