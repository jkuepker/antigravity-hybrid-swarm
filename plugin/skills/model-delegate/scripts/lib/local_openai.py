#!/usr/bin/env python3
"""OpenAI-compatible local LLM adapter for model-delegate (Python 3.9+ stdlib only).

Talks to any server exposing GET <base>/models and POST <base>/chat/completions
(oMLX, vLLM, llama.cpp, SGLang, LM Studio, Ollama /v1).
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

PROVIDER = "local"

# exit code -> (error.code, retryable, failover)
ERRORS = {
    1: ("execution_error", False, False),
    2: ("invalid_args", False, False),
    10: ("auth_error", False, False),
    11: ("rate_limited", False, True),
    12: ("backend_unavailable", True, True),
    13: ("unsupported_capability", False, True),
    127: ("dependency_missing", False, True),
}

SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")

SYSTEM_PROMPTS = {
    "ask": "You are a helpful assistant. Answer concisely and accurately.",
    "review": (
        "You are a read-only code reviewer. Examine the provided code, diffs and context "
        "for correctness bugs, security problems and risky edge cases. You cannot modify "
        "files or run commands. Report concrete findings with file/line references where "
        "possible, ordered by severity, and say so plainly if you find nothing."
    ),
}

NO_EDIT_MESSAGE = (
    "local provider has no built-in edit backend (Option A): edit mode is unsupported by "
    "default so local models cannot silently corrupt a worktree. To enable it, set "
    "LOCAL_LLM_EDIT_CMD to a shell command for an external coding harness (e.g. aider or "
    "opencode pointed at your OpenAI-compatible server); it is run inside --cwd with the "
    "prompt on stdin and LOCAL_LLM_BASE_URL / LOCAL_LLM_MODEL in its environment. "
    "Otherwise fail over to another provider."
)


class AdapterError(Exception):
    def __init__(self, exit_code, message, raw=None, details=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.message = message
        self.raw = raw or {}
        self.details = details


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AdapterError(2, message)


# --------------------------------------------------------------------------- args

def build_parser():
    p = _Parser(prog="local.sh", allow_abbrev=False,
                description="Local OpenAI-compatible provider for model-delegate.")
    p.add_argument("--check", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--mode", choices=["ask", "review", "edit"], default="review")
    p.add_argument("--cwd", default=".")
    p.add_argument("--model")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--keep-session", action="store_true")
    p.add_argument("--resume", metavar="SESSION_ID")
    p.add_argument("--allow-bash", action="append", default=[])
    p.add_argument("--timeout", default=None)
    p.add_argument("-p", "--prompt")
    p.add_argument("-f", "--prompt-file")
    return p


def build_extras_parser():
    p = _Parser(prog="local.sh -- ", allow_abbrev=False)
    p.add_argument("--profile")
    p.add_argument("--base-url")
    p.add_argument("--api-key")
    p.add_argument("--context-file", action="append", default=[])
    p.add_argument("--git-diff", nargs="?", const="", default=None)
    p.add_argument("--max-context-bytes", type=int, default=65536)
    return p


def config_path():
    """Return (Path, explicit_bool) for the optional local profiles config file."""
    env_cfg = os.environ.get("LOCAL_LLM_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg), True
    cfg_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(cfg_home) / "hybrid-swarm" / "local.json", False


def load_profiles_config():
    """Load optional local.json -> (path_str_or_None, default_name_or_None, profiles_dict)."""
    path, explicit = config_path()
    if not path.is_file():
        if explicit:
            raise AdapterError(2, "LOCAL_LLM_CONFIG file not found: %s" % path)
        return None, None, {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise AdapterError(2, "invalid local profiles config %s: %s" % (path, e))
    if not isinstance(raw, dict):
        raise AdapterError(2, "local profiles config %s must be a JSON object" % path)
    profiles = raw.get("profiles")
    if profiles is None:
        profiles = {}
    if not isinstance(profiles, dict):
        raise AdapterError(2, "'profiles' in %s must be a JSON object" % path)
    cleaned = {}
    for name, entry in profiles.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(entry, dict):
            raise AdapterError(2, "invalid profile entry %r in %s" % (name, path))
        cleaned[name] = entry
    default_name = raw.get("default")
    if default_name is not None:
        if not isinstance(default_name, str) or default_name not in cleaned:
            raise AdapterError(2, "default profile %r not found in %s" % (default_name, path))
    return str(path), default_name, cleaned


def _profile_api_key(profile):
    if not profile:
        return ""
    key = profile.get("api_key")
    if isinstance(key, str) and key:
        return key
    key_env = profile.get("api_key_env")
    if isinstance(key_env, str) and key_env:
        return os.environ.get(key_env, "")
    return ""


def _validate_base_url(base):
    base = (base or "").strip().rstrip("/")
    if not base:
        raise AdapterError(2, "LOCAL_LLM_BASE_URL is not set (or configure ~/.config/hybrid-swarm/local.json or pass -- --base-url <url>)")
    if not re.match(r"^https?://[^/\s]+", base):
        raise AdapterError(2, "base URL must start with http:// or https://: %s" % base)
    return base


def select_target(args, extras, default_name, profiles):
    """Resolve effective target settings -> (profile_name, profile_dict, base_url, api_key, model_override)."""
    selected_name = None
    profile = None
    explicit_model = args.model

    if extras.profile is not None:
        if extras.profile not in profiles:
            avail = ", ".join(sorted(profiles)) or "none"
            raise AdapterError(2, "unknown local profile %r (available: %s)" % (extras.profile, avail))
        selected_name = extras.profile
        profile = profiles[selected_name]
    elif args.model and args.model in profiles:
        selected_name = args.model
        profile = profiles[selected_name]
        explicit_model = None
    elif not extras.base_url and not os.environ.get("LOCAL_LLM_BASE_URL", "").strip() and profiles:
        if default_name:
            selected_name = default_name
            profile = profiles[selected_name]
        elif len(profiles) == 1:
            selected_name = next(iter(profiles))
            profile = profiles[selected_name]
        else:
            avail = ", ".join(sorted(profiles))
            raise AdapterError(
                2,
                "multiple local profiles configured (%s); pass --model <profile>, -- --profile <name>, or set 'default' in local.json" % avail,
            )

    raw_base = (
        extras.base_url
        or (profile.get("base_url") if profile and isinstance(profile.get("base_url"), str) else "")
        or os.environ.get("LOCAL_LLM_BASE_URL", "")
    )
    base = _validate_base_url(raw_base)

    if extras.api_key is not None:
        api_key = extras.api_key
    elif profile is not None:
        api_key = _profile_api_key(profile) or os.environ.get("LOCAL_LLM_API_KEY", "")
    else:
        api_key = os.environ.get("LOCAL_LLM_API_KEY", "")

    model = (
        explicit_model
        or (profile.get("model") if profile and isinstance(profile.get("model"), str) else "")
        or os.environ.get("LOCAL_LLM_MODEL", "")
    )
    return selected_name, profile, base, api_key, model


def parse_timeout(value, env_name, default, profile=None):
    raw = value
    if raw is None and profile is not None and profile.get("timeout") is not None:
        raw = profile.get("timeout")
    if raw is None:
        raw = os.environ.get(env_name, "")
    if raw in (None, ""):
        return float(default)
    try:
        t = float(raw)
    except (ValueError, TypeError):
        raise AdapterError(2, "invalid timeout %r" % (raw,))
    if t <= 0:
        raise AdapterError(2, "timeout must be > 0")
    return t


def resolve_base_url(extras):
    return _validate_base_url(extras.base_url or os.environ.get("LOCAL_LLM_BASE_URL", ""))


def resolve_api_key(extras):
    return extras.api_key if extras.api_key is not None else os.environ.get("LOCAL_LLM_API_KEY", "")


# --------------------------------------------------------------------------- HTTP

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_exit_code(status):
    if status in (401, 403):
        return 10
    if status in (429, 529):
        return 11
    if status >= 500:
        return 12
    return 1


def http_json(method, url, api_key, timeout, payload=None):
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(300).decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        msg = "HTTP %d from %s" % (e.code, url)
        if detail:
            msg += ": " + detail
        raise AdapterError(http_exit_code(e.code), msg, raw={"status": e.code})
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        reason = getattr(e, "reason", e)
        raise AdapterError(12, "cannot reach %s: %s" % (url, reason))
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise AdapterError(1, "non-JSON response from %s" % url)


def list_models(base, api_key, timeout):
    data = http_json("GET", base + "/models", api_key, timeout)
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise AdapterError(1, "unexpected /models response shape")
    return [m["id"] for m in items if isinstance(m, dict) and isinstance(m.get("id"), str)]


# --------------------------------------------------------------------------- sessions

def validate_session_id(sid):
    if not SESSION_ID_RE.fullmatch(sid or ""):
        raise AdapterError(2, "invalid session id %r (allowed: letters, digits, '_' and '-')" % (sid,))
    return sid


def session_dir():
    d = os.environ.get("MODEL_DELEGATE_SESSION_DIR")
    if not d:
        cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
        d = os.path.join(cache, "hybrid-swarm", "sessions", "local")
    return Path(d)


def session_path(sid):
    d = session_dir().resolve()
    p = (d / (sid + ".json")).resolve()
    if p.parent != d:
        raise AdapterError(2, "invalid session id %r" % (sid,))
    return p


def load_session(sid):
    p = session_path(validate_session_id(sid))
    if not p.is_file():
        raise AdapterError(2, "unknown session id %r" % (sid,))
    try:
        msgs = json.loads(p.read_text(encoding="utf-8"))
        ok = isinstance(msgs, list) and all(
            isinstance(m, dict) and isinstance(m.get("role"), str) and isinstance(m.get("content"), str)
            for m in msgs)
    except (OSError, ValueError):
        ok = False
    if not ok:
        raise AdapterError(1, "session file for %r is corrupt" % (sid,))
    return msgs


def save_session(sid, messages):
    d = session_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(str(d), 0o700)
    except OSError:
        pass
    p = session_path(sid)
    tmp = p.with_name(p.name + ".tmp.%s" % uuid.uuid4().hex)
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(messages, f)
    os.replace(str(tmp), str(p))


# --------------------------------------------------------------------------- context

class Budget:
    def __init__(self, limit):
        self.left = limit

    def take(self, data):
        """Return text for bytes `data` clipped to the remaining budget."""
        if len(data) <= self.left:
            self.left -= len(data)
            return data.decode("utf-8", "replace")
        clipped = data[:max(self.left, 0)]
        self.left = 0
        return clipped.decode("utf-8", "ignore") + "\n[... truncated ...]"


def read_context_file(root, rel, budget):
    if not rel:
        raise AdapterError(2, "empty --context-file path")
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise AdapterError(2, "--context-file %r resolves outside --cwd" % rel)
    if not target.is_file():
        raise AdapterError(2, "--context-file %r is not a readable file inside --cwd" % rel)
    try:
        with open(str(target), "rb") as f:
            data = f.read(max(budget.left, 0) + 1)
    except OSError as e:
        raise AdapterError(2, "cannot read --context-file %r: %s" % (rel, e))
    return '<context-file path="%s">\n%s\n</context-file>' % (rel, budget.take(data))


def read_git_diff(root, rev, budget):
    if rev.startswith("-"):
        raise AdapterError(2, "invalid --git-diff revision %r" % rev)
    cmd = ["git", "-C", str(root), "diff"] + ([rev] if rev else []) + ["--"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except FileNotFoundError:
        raise AdapterError(127, "git not found in PATH")
    except subprocess.TimeoutExpired:
        raise AdapterError(1, "git diff timed out")
    if proc.returncode != 0:
        raise AdapterError(1, "git diff failed: %s" % proc.stderr.decode("utf-8", "replace").strip()[:300])
    return '<git-diff rev="%s">\n%s\n</git-diff>' % (rev or "working tree", budget.take(proc.stdout))


def build_user_message(prompt, root, extras):
    if extras.max_context_bytes < 0:
        raise AdapterError(2, "--max-context-bytes must be >= 0")
    parts = []
    budget = Budget(extras.max_context_bytes)
    for rel in extras.context_file:
        parts.append(read_context_file(root, rel, budget))
    if extras.git_diff is not None:
        parts.append(read_git_diff(root, extras.git_diff, budget))
    if not parts:
        return prompt
    return "\n\n".join(parts) + "\n\nTask:\n" + prompt


# --------------------------------------------------------------------------- output

def empty_usage():
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def envelope(ok, mode, model, session_id, text, usage, error, raw):
    return {"ok": ok, "provider": PROVIDER, "mode": mode, "model": model,
            "session_id": session_id, "text": text, "usage": usage or empty_usage(),
            "error": error, "raw": raw or {}}


def emit_json(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def report_error(err, is_check, want_json, state):
    code, retryable, failover = ERRORS.get(err.exit_code, ERRORS[1])
    sys.stderr.write("local: %s\n" % err.message)
    if want_json:
        if is_check:
            details = err.details if err.details is not None else {"base_url": None, "models": []}
            emit_json({"ok": False, "provider": PROVIDER, "ready": False, "code": code,
                       "message": err.message, "details": details})
        else:
            emit_json(envelope(False, state.get("mode"), state.get("model"), state.get("session_id"), "",
                               None, {"code": code, "retryable": retryable, "failover": failover,
                                      "message": err.message}, err.raw))
    return err.exit_code


# --------------------------------------------------------------------------- commands

def _probe_endpoint(base, api_key, timeout, configured_model=None):
    """Probe one OpenAI-compatible endpoint -> (ready, exit_code, code, message, models)."""
    try:
        valid_base = _validate_base_url(base)
        models = list_models(valid_base, api_key, timeout)
    except AdapterError as e:
        code = ERRORS.get(e.exit_code, ERRORS[1])[0]
        return False, e.exit_code, code, e.message, []
    msg = "ready: %d model(s) available at %s" % (len(models), valid_base)
    if configured_model:
        msg += " (model: %s)" % configured_model
    return True, 0, None, msg, models


def do_check(args, extras, want_json):
    timeout = parse_timeout(None, "LOCAL_LLM_CHECK_TIMEOUT", 5)
    cfg_path, default_name, profiles = load_profiles_config()

    single_profile = extras.profile is not None or (args.model is not None and args.model in profiles)
    has_direct_url = bool(extras.base_url or os.environ.get("LOCAL_LLM_BASE_URL", "").strip())

    # Multi-profile check when local.json defines profiles and no single endpoint/profile was pinned.
    if profiles and not single_profile and not has_direct_url:
        results = {}
        ready_profiles = []
        first_fail_exit = 12
        first_fail_code = "backend_unavailable"
        saw_fail = False
        for name in sorted(profiles):
            p = profiles[name]
            raw_base = p.get("base_url") if isinstance(p.get("base_url"), str) else ""
            api_key = _profile_api_key(p) or os.environ.get("LOCAL_LLM_API_KEY", "")
            p_model = p.get("model") if isinstance(p.get("model"), str) and p.get("model") else None
            ready, rc, code, msg, models = _probe_endpoint(raw_base, api_key, timeout, p_model)
            entry = {
                "ready": ready,
                "base_url": raw_base.strip().rstrip("/") or None,
                "model": p_model or (models[0] if models else None),
                "models": models,
                "code": code,
                "message": msg,
            }
            if isinstance(p.get("description"), str) and p.get("description"):
                entry["description"] = p["description"]
            results[name] = entry
            if ready:
                ready_profiles.append(name)
            elif not saw_fail:
                saw_fail = True
                first_fail_exit = rc
                first_fail_code = code

        details = {
            "config": cfg_path,
            "default": default_name,
            "ready_profiles": ready_profiles,
            "profiles": results,
        }
        if ready_profiles:
            msg = "ready: %d/%d profile(s) available (%s)" % (
                len(ready_profiles), len(results), ", ".join(ready_profiles),
            )
            if want_json:
                emit_json({"ok": True, "provider": PROVIDER, "ready": True, "code": None,
                           "message": msg, "details": details})
            else:
                print("local: " + msg)
                for name in sorted(results):
                    r = results[name]
                    tag = "ready" if r["ready"] else ("not ready (%s)" % r["code"])
                    print("  - %s: %s - %s" % (name, tag, r["message"]))
            return 0

        msg = "no configured local profiles are reachable (%d checked)" % len(results)
        sys.stderr.write("local: %s\n" % msg)
        if want_json:
            emit_json({"ok": False, "provider": PROVIDER, "ready": False, "code": first_fail_code,
                       "message": msg, "details": details})
        return first_fail_exit

    # Single-endpoint or single-profile check.
    details = {"base_url": None, "models": []}
    try:
        profile_name, _, base, api_key, _ = select_target(args, extras, default_name, profiles)
        if profile_name:
            details["profile"] = profile_name
        details["base_url"] = base
        models = list_models(base, api_key, timeout)
    except AdapterError as e:
        e.details = details
        raise
    details["models"] = models
    msg = "ready: %d model(s) available at %s" % (len(models), base)
    if profile_name:
        msg = "ready (%s): %d model(s) available at %s" % (profile_name, len(models), base)
    if want_json:
        emit_json({"ok": True, "provider": PROVIDER, "ready": True, "code": None,
                   "message": msg, "details": details})
    else:
        print("local: " + msg)
    return 0


def read_prompt(args):
    if args.prompt is not None and args.prompt_file is not None:
        raise AdapterError(2, "use only one of --prompt / --prompt-file")
    if args.prompt is not None:
        text = args.prompt
    elif args.prompt_file is not None:
        try:
            text = Path(args.prompt_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise AdapterError(2, "cannot read --prompt-file: %s" % e)
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        raise AdapterError(2, "no prompt given (use -p, -f or stdin)")
    if not text.strip():
        raise AdapterError(2, "prompt is empty")
    return text


def do_edit(args, extras, state, root, timeout, profile, base, api_key, model):
    p_cmd = profile.get("edit_cmd") if profile and isinstance(profile.get("edit_cmd"), str) else ""
    cmd = (p_cmd or os.environ.get("LOCAL_LLM_EDIT_CMD", "")).strip()
    if not cmd:
        raise AdapterError(13, NO_EDIT_MESSAGE)
    prompt = read_prompt(args)
    if base and not model:
        try:
            ids = list_models(base, api_key, parse_timeout(None, "LOCAL_LLM_CHECK_TIMEOUT", 5))
            model = ids[0] if ids else ""
        except AdapterError:
            model = ""
    state["model"] = model or None
    env = dict(os.environ)
    env["LOCAL_LLM_BASE_URL"] = base
    env["LOCAL_LLM_MODEL"] = model
    if api_key:
        env["LOCAL_LLM_API_KEY"] = api_key
    try:
        proc = subprocess.run(cmd, shell=True, cwd=str(root), input=prompt, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AdapterError(12, "LOCAL_LLM_EDIT_CMD timed out after %ss" % timeout)
    raw = {"returncode": proc.returncode, "stderr": proc.stderr[-2000:]}
    if proc.returncode != 0:
        raise AdapterError(1, "LOCAL_LLM_EDIT_CMD exited %d: %s" % (proc.returncode, proc.stderr.strip()[-300:]),
                           raw=raw)
    return finish(args, state, proc.stdout, empty_usage(), raw)


def finish(args, state, text, usage, raw):
    if args.json:
        emit_json(envelope(True, state["mode"], state["model"], state["session_id"], text, usage, None, raw))
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def do_run(args, extras, state):
    root = Path(args.cwd).resolve()
    if not root.is_dir():
        raise AdapterError(2, "--cwd %r is not a directory" % args.cwd)
    keep = args.keep_session or args.resume is not None
    history = []
    if args.resume is not None:
        history = load_session(args.resume)

    _, default_name, profiles = load_profiles_config()

    if args.mode == "edit":
        profile_name = None
        profile = None
        base = (extras.base_url or os.environ.get("LOCAL_LLM_BASE_URL", "")).strip().rstrip("/")
        api_key = resolve_api_key(extras)
        model = args.model or os.environ.get("LOCAL_LLM_MODEL", "")
        if extras.profile is not None or (args.model and args.model in profiles) or (not base and profiles):
            profile_name, profile, base, api_key, model = select_target(args, extras, default_name, profiles)
        timeout = parse_timeout(args.timeout, "LOCAL_LLM_TIMEOUT", 300, profile)
        return do_edit(args, extras, state, root, timeout, profile, base, api_key, model)

    prompt = read_prompt(args)
    _, profile, base, api_key, model = select_target(args, extras, default_name, profiles)
    timeout = parse_timeout(args.timeout, "LOCAL_LLM_TIMEOUT", 300, profile)
    user_msg = build_user_message(prompt, root, extras)

    if not model:
        ids = list_models(base, api_key, parse_timeout(None, "LOCAL_LLM_CHECK_TIMEOUT", 5))
        if not ids:
            raise AdapterError(1, "server reports no models; set LOCAL_LLM_MODEL or --model")
        model = ids[0]
    state["model"] = model

    new_msgs = [{"role": "user", "content": user_msg}]
    messages = [{"role": "system", "content": SYSTEM_PROMPTS[args.mode]}] + history + new_msgs
    data = http_json("POST", base + "/chat/completions", api_key, timeout,
                     {"model": model, "messages": messages, "stream": False})
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AdapterError(1, "unexpected /chat/completions response shape",
                           raw=data if isinstance(data, dict) else {})
    if isinstance(content, list):  # content-part arrays
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    if not isinstance(content, str):
        content = ""

    u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    inp = int(u.get("prompt_tokens") or 0)
    out = int(u.get("completion_tokens") or 0)
    usage = {"input_tokens": inp, "output_tokens": out, "total_tokens": int(u.get("total_tokens") or (inp + out))}

    if keep:
        sid = args.resume if args.resume is not None else "local-" + uuid.uuid4().hex[:16]
        try:
            save_session(sid, history + new_msgs + [{"role": "assistant", "content": content}])
        except OSError as e:
            raise AdapterError(1, "cannot save session: %s" % e)
        state["session_id"] = sid
    return finish(args, state, content, usage, data)


def split_dashdash(argv):
    if "--" in argv:
        i = argv.index("--")
        return argv[:i], argv[i + 1:]
    return list(argv), []


def _prescan_flags(pre):
    """Detect --check and --json before parse_args without tripping on flag values."""
    value_flags = {
        "--mode", "--cwd", "--model", "--effort", "--resume",
        "--allow-bash", "--timeout", "-p", "--prompt", "-f", "--prompt-file",
    }
    is_check = False
    want_json = False
    skip = False
    for tok in pre:
        if skip:
            skip = False
            continue
        if tok in value_flags:
            skip = True
            continue
        if tok == "--check":
            is_check = True
        elif tok == "--json":
            want_json = True
    return is_check, want_json


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pre, post = split_dashdash(argv)
    is_check, want_json = _prescan_flags(pre)
    state = {"mode": None, "model": None, "session_id": None}
    try:
        args = build_parser().parse_args(pre)
        extras = build_extras_parser().parse_args(post)
        is_check = bool(args.check)
        want_json = bool(args.json)
        state["mode"] = args.mode
        if args.check:
            return do_check(args, extras, args.json)
        return do_run(args, extras, state)
    except AdapterError as e:
        return report_error(e, is_check, want_json, state)


if __name__ == "__main__":
    sys.exit(main())
