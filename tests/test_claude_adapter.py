"""Offline tests for providers/claude.sh and lib/normalize_claude.py (mock claude CLI only)."""
import importlib.util
import json
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugin" / "skills" / "model-delegate" / "scripts"
CLAUDE_SH = SCRIPTS / "providers" / "claude.sh"
TEMPLATE_SH = SCRIPTS / "providers" / "_template.sh"
NORMALIZER = SCRIPTS / "lib" / "normalize_claude.py"

MOCK_CLAUDE = r"""#!/usr/bin/env bash
echo "KEY=${ANTHROPIC_API_KEY-<unset>}" >> "$MOCK_LOG"
echo "PWD=$(pwd -P)" >> "$MOCK_LOG"
if [[ "${1:-}" == "--version" ]]; then
  if [[ -n "${MOCK_VERSION:-}" ]]; then
    printf '%s\n' "$MOCK_VERSION"
    exit 0
  fi
fi
if [[ "${1:-}" == "auth" ]]; then
  echo "AUTH $*" >> "$MOCK_LOG"
  case "${MOCK_AUTH:-ok}" in
    ok) printf '\033[0m{"loggedIn": true, "authMethod": "claude.ai", "subscriptionType": "max"}\r\n'; exit 0 ;;
    out) printf '{"loggedIn": false}\r\n'; exit 1 ;;
    apikey) printf '{"loggedIn": true, "authMethod": "api_key"}\n'; exit 0 ;;
    text_out) printf 'Not logged in\r\n'; exit 1 ;;
  esac
fi
: > "$MOCK_ARGS"
for a in "$@"; do printf '%s\n' "$a" >> "$MOCK_ARGS"; done
cat > "$MOCK_STDIN"
case "${MOCK_SCENARIO:-success}" in
  success)
    printf '{"type":"result","subtype":"success","is_error":false,"result":"hello","session_id":"sess_1","usage":{"input_tokens":12,"output_tokens":3},"modelUsage":{"claude-opus-x":{}}}\n' ;;
  is_error_rate)
    printf '{"type":"result","subtype":"success","is_error":true,"result":"You have hit your limit for today","session_id":"s"}\n'; exit 1 ;;
  stderr_rate) echo "API Error: 429 rate limit exceeded" >&2; exit 1 ;;
  overloaded) echo "529 Overloaded" >&2; exit 1 ;;
  auth) echo "Not logged in - please run /login" >&2; exit 1 ;;
  backend) echo "connect ECONNREFUSED 127.0.0.1:443" >&2; exit 1 ;;
  boom) echo "kaboom" >&2; exit 1 ;;
  sleep) sleep 20 ;;
  garbage) echo "plain text answer" ;;
esac
"""


def load_normalizer():
    spec = importlib.util.spec_from_file_location("normalize_claude", NORMALIZER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClaudeAdapterBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="claude-adapter-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.mock = self.tmp / "mock-claude"
        self.mock.write_text(MOCK_CLAUDE)
        self.mock.chmod(0o755)
        self.log = self.tmp / "log"
        self.args_file = self.tmp / "args"
        self.stdin_file = self.tmp / "stdin"

    def run_claude(self, args, stdin="", env_extra=None, script=CLAUDE_SH, bin_path=None):
        env = dict(os.environ)
        for k in ("HYBRID_SWARM_MODELS_CONFIG", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                  "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
            env.pop(k, None)
        env.update({
            "CLAUDE_BIN": str(bin_path or self.mock),
            "MOCK_LOG": str(self.log), "MOCK_ARGS": str(self.args_file),
            "MOCK_STDIN": str(self.stdin_file),
            "ANTHROPIC_API_KEY": "sk-should-be-removed",
            "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
        })
        env.update(env_extra or {})
        return subprocess.run(["bash", str(script)] + args, input=stdin, capture_output=True,
                              text=True, env=env, timeout=60)

    def mock_args(self):
        return self.args_file.read_text().splitlines()


class TestSyntax(unittest.TestCase):
    def test_bash_syntax(self):
        for path in (CLAUDE_SH, TEMPLATE_SH, SCRIPTS / "run.sh", SCRIPTS / "lib" / "common.sh"):
            with self.subTest(path=path.name):
                r = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_executable_bits(self):
        for path in (CLAUDE_SH, TEMPLATE_SH, SCRIPTS / "run.sh", NORMALIZER):
            self.assertTrue(os.access(path, os.X_OK), path)

    def test_no_bash4_features_or_bare(self):
        for path in (CLAUDE_SH, TEMPLATE_SH, SCRIPTS / "run.sh", SCRIPTS / "lib" / "common.sh"):
            text = "\n".join(l for l in path.read_text().splitlines()
                             if not l.lstrip().startswith("#"))
            self.assertNotIn("declare -A", text)
            self.assertNotIn("mapfile", text)
            self.assertNotRegex(text, r'\(.*--bare|"--bare"', "--bare must never be passed")


class TestCheck(ClaudeAdapterBase):
    def test_check_ready_json(self):
        r = self.run_claude(["--check", "--json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["ready"])
        self.assertEqual(data["provider"], "claude")
        self.assertIsNone(data["code"])
        self.assertEqual(data["details"]["auth_method"], "claude.ai")

    def test_check_unsets_api_key_and_passes_auth_status(self):
        self.run_claude(["--check"])
        log = self.log.read_text()
        self.assertIn("KEY=<unset>", log)
        self.assertIn("AUTH auth status", log)

    def test_check_text_mode(self):
        r = self.run_claude(["--check"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("ready", r.stdout)

    def test_check_not_logged_in(self):
        r = self.run_claude(["--check", "--json"], env_extra={"MOCK_AUTH": "out"})
        self.assertEqual(r.returncode, 10)
        data = json.loads(r.stdout)
        self.assertFalse(data["ok"])
        self.assertFalse(data["ready"])
        self.assertEqual(data["code"], "auth_error")

    def test_check_text_not_logged_in(self):
        r = self.run_claude(["--check", "--json"], env_extra={"MOCK_AUTH": "text_out"})
        self.assertEqual(r.returncode, 10)
        self.assertEqual(json.loads(r.stdout)["code"], "auth_error")

    def test_check_api_key_auth_is_not_ready(self):
        r = self.run_claude(["--check", "--json"], env_extra={"MOCK_AUTH": "apikey"})
        self.assertEqual(r.returncode, 10)
        self.assertFalse(json.loads(r.stdout)["ready"])

    def test_check_missing_binary(self):
        r = self.run_claude(["--check", "--json"], bin_path=self.tmp / "does-not-exist")
        self.assertEqual(r.returncode, 127)
        data = json.loads(r.stdout)
        self.assertFalse(data["ready"])
        self.assertEqual(data["code"], "dependency_missing")


class TestRun(ClaudeAdapterBase):
    def test_success_json_envelope(self):
        r = self.run_claude(["--mode", "review", "--model", "opus", "--json", "-p", "hi"])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(list(data), ["ok", "provider", "mode", "model", "session_id", "text",
                                      "usage", "error", "raw"])
        self.assertTrue(data["ok"])
        self.assertEqual(data["provider"], "claude")
        self.assertEqual(data["mode"], "review")
        self.assertEqual(data["model"], "claude-opus-x")
        self.assertEqual(data["session_id"], "sess_1")
        self.assertEqual(data["text"], "hello")
        self.assertEqual(data["usage"], {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15})
        self.assertIsNone(data["error"])
        self.assertEqual(data["raw"]["subtype"], "success")

    def test_success_text_output(self):
        r = self.run_claude(["-p", "hi"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "hello")

    def test_prompt_passed_via_stdin_not_argv(self):
        self.run_claude(["-p", "my secret prompt"])
        self.assertEqual(self.stdin_file.read_text(), "my secret prompt")
        self.assertNotIn("my secret prompt", self.mock_args())

    def test_prompt_from_stdin_and_file(self):
        self.run_claude([], stdin="from stdin")
        self.assertEqual(self.stdin_file.read_text(), "from stdin")
        pf = self.tmp / "p.txt"
        pf.write_text("from file")
        self.run_claude(["-f", str(pf)])
        self.assertEqual(self.stdin_file.read_text(), "from file")

    def test_safety_flags_and_api_key_unset(self):
        self.run_claude(["-p", "hi"])
        args = self.mock_args()
        self.assertIn("KEY=<unset>", self.log.read_text())
        self.assertIn("--safe-mode", args)
        self.assertNotIn("--bare", args)
        self.assertEqual(args[args.index("--permission-prompts") + 1], "none")
        self.assertIn("--no-session-persistence", args)
        self.assertEqual(args[0], "-p")

    def test_full_env_omits_safe_mode_but_keeps_guardrails(self):
        self.run_claude(["--full-env", "-p", "hi"])
        args = self.mock_args()
        self.assertNotIn("--safe-mode", args)
        self.assertNotIn("--bare", args)
        self.assertIn("--permission-prompts", args)
        self.assertIn("KEY=<unset>", self.log.read_text())

    def test_mode_ask(self):
        self.run_claude(["--mode", "ask", "-p", "hi"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--tools") + 1], "")

    def test_mode_review_default_and_allow_bash(self):
        self.run_claude(["-p", "hi"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--permission-mode") + 1], "plan")
        self.assertEqual(args[args.index("--tools") + 1], "Read,Glob,Grep")
        self.run_claude(["-p", "hi", "--allow-bash", "Bash(pytest *)", "--allow-bash", "Bash(ls)"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--tools") + 1], "Read,Glob,Grep,Bash")
        self.assertEqual(args[args.index("--allowedTools") + 1], "Read,Glob,Grep,Bash(pytest *),Bash(ls)")

    def test_mode_edit(self):
        self.run_claude(["--mode", "edit", "-p", "hi"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--permission-mode") + 1], "acceptEdits")
        self.assertNotIn("--allowedTools", args)
        self.run_claude(["--mode", "edit", "--allow-bash", "Bash(make test)", "-p", "hi"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--allowedTools") + 1],
                         "Read,Glob,Grep,Edit,Write,Bash(make test)")

    def test_model_effort_session_flags(self):
        self.run_claude(["--model", "sonnet", "--effort", "high", "--resume", "abc", "-p", "hi"])
        args = self.mock_args()
        self.assertEqual(args[args.index("--model") + 1], "sonnet")
        self.assertEqual(args[args.index("--effort") + 1], "high")
        self.assertEqual(args[args.index("--resume") + 1], "abc")
        self.assertNotIn("--no-session-persistence", args)  # --resume implies --keep-session
        self.run_claude(["--keep-session", "-p", "hi"])
        self.assertNotIn("--no-session-persistence", self.mock_args())

    def test_extra_args_after_double_dash(self):
        self.run_claude(["-p", "hi", "--", "--max-turns", "3"])
        args = self.mock_args()
        self.assertEqual(args[-2:], ["--max-turns", "3"])

    def test_cwd(self):
        work = self.tmp / "work"
        work.mkdir()
        self.run_claude(["--cwd", str(work), "-p", "hi"])
        self.assertIn("PWD=%s" % work.resolve(), self.log.read_text())

    def test_relative_claude_bin_with_cwd(self):
        work = self.tmp / "work"
        work.mkdir()
        r = subprocess.run(
            ["bash", str(CLAUDE_SH), "--cwd", str(work), "-p", "hi"],
            capture_output=True, text=True, cwd=self.tmp,
            env=dict(os.environ, CLAUDE_BIN="./mock-claude", MOCK_LOG=str(self.log),
                     MOCK_ARGS=str(self.args_file), MOCK_STDIN=str(self.stdin_file)))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_args(self):
        cases = [
            ["--mode", "bogus", "-p", "hi"],
            ["--effort", "extreme", "-p", "hi"],
            ["--cwd", "/nonexistent/dir/xyz", "-p", "hi"],
            ["--bogus-flag"],
            ["--timeout", "abc", "-p", "hi"],
            ["-f", "/nonexistent/prompt.txt"],
            ["--model"],
        ]
        for args in cases:
            with self.subTest(args=args):
                r = self.run_claude(args + ["--json"])
                self.assertEqual(r.returncode, 2, r.stderr)
                data = json.loads(r.stdout)
                self.assertFalse(data["ok"])
                self.assertEqual(data["error"]["code"], "invalid_args")
                self.assertFalse(data["error"]["failover"])
                self.assertEqual(data["text"], "")

    def test_empty_prompt(self):
        r = self.run_claude(["--json"], stdin="")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")

    def test_missing_binary(self):
        r = self.run_claude(["--json", "-p", "hi"], bin_path=self.tmp / "nope")
        self.assertEqual(r.returncode, 127)
        err = json.loads(r.stdout)["error"]
        self.assertEqual(err["code"], "dependency_missing")
        self.assertTrue(err["failover"])
        self.assertFalse(err["retryable"])

    def test_error_classification_exit_codes(self):
        cases = [
            ("is_error_rate", 11, "rate_limited", True, False),
            ("stderr_rate", 11, "rate_limited", True, False),
            ("overloaded", 11, "rate_limited", True, False),
            ("auth", 10, "auth_error", False, False),
            ("backend", 12, "backend_unavailable", True, True),
            ("boom", 1, "execution_error", False, False),
        ]
        for scenario, rc, code, failover, retryable in cases:
            with self.subTest(scenario=scenario):
                r = self.run_claude(["--json", "-p", "hi"], env_extra={"MOCK_SCENARIO": scenario})
                self.assertEqual(r.returncode, rc, r.stderr)
                data = json.loads(r.stdout)
                self.assertFalse(data["ok"])
                self.assertEqual(data["text"], "")
                self.assertEqual(data["error"]["code"], code)
                self.assertEqual(data["error"]["failover"], failover)
                self.assertEqual(data["error"]["retryable"], retryable)
                self.assertTrue(data["error"]["message"])
                self.assertIn(code, r.stderr)

    def test_error_text_mode_goes_to_stderr(self):
        r = self.run_claude(["-p", "hi"], env_extra={"MOCK_SCENARIO": "auth"})
        self.assertEqual(r.returncode, 10)
        self.assertEqual(r.stdout, "")
        self.assertIn("auth_error", r.stderr)

    def test_timeout(self):
        r = self.run_claude(["--json", "--timeout", "1", "-p", "hi"],
                            env_extra={"MOCK_SCENARIO": "sleep"})
        self.assertEqual(r.returncode, 12)
        data = json.loads(r.stdout)
        self.assertEqual(data["error"]["code"], "backend_unavailable")
        self.assertIn("timed out", data["error"]["message"])

    def test_check_reports_cli_version_and_overrides(self):
        cfg = self.tmp / "models.json"
        cfg.write_text(json.dumps({"claude": {"opus": "claude-opus-5-6"}}))
        r = self.run_claude(
            ["--check", "--json"],
            env_extra={"MOCK_VERSION": "2.1.354 (Claude Code)",
                       "HYBRID_SWARM_MODELS_CONFIG": str(cfg),
                       "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-6"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["details"]["cli_version"], "2.1.354")
        self.assertEqual(data["details"]["model_overrides"],
                         {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"})

    def test_models_json_alias_override_and_env_precedence(self):
        cfg = self.tmp / "models.json"
        cfg.write_text(json.dumps({"claude": {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"}}))
        # models.json rewrites --model opus -> claude-opus-5-6
        r = self.run_claude(["--model", "opus", "--json", "-p", "hi"],
                            env_extra={"HYBRID_SWARM_MODELS_CONFIG": str(cfg)})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.mock_args()
        self.assertEqual(args[args.index("--model") + 1], "claude-opus-5-6")

        # Explicit ANTHROPIC_DEFAULT_OPUS_MODEL takes precedence (leaves --model opus for claude CLI)
        r = self.run_claude(["--model", "opus", "--json", "-p", "hi"],
                            env_extra={"HYBRID_SWARM_MODELS_CONFIG": str(cfg),
                                       "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-7"})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.mock_args()
        self.assertEqual(args[args.index("--model") + 1], "opus")

        # Explicit full model ID is passed through untouched
        r = self.run_claude(["--model", "claude-opus-5-5", "--json", "-p", "hi"],
                            env_extra={"HYBRID_SWARM_MODELS_CONFIG": str(cfg)})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.mock_args()
        self.assertEqual(args[args.index("--model") + 1], "claude-opus-5-5")

    def test_non_json_output_is_passed_through(self):
        r = self.run_claude(["--json", "-p", "hi"], env_extra={"MOCK_SCENARIO": "garbage"})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["text"], "plain text answer")


class TestNormalizer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n = load_normalizer()

    def test_success(self):
        env, status = self.n.normalize(0, json.dumps({
            "result": "ok", "session_id": "s1", "usage": {"input_tokens": 5, "output_tokens": 7}}),
            "", mode="ask", model="opus")
        self.assertEqual(status, 0)
        self.assertTrue(env["ok"])
        self.assertEqual(env["usage"]["total_tokens"], 12)
        self.assertEqual(env["model"], "opus")
        self.assertEqual(env["mode"], "ask")

    def test_event_list_output(self):
        stdout = json.dumps([{"type": "system"}, {"type": "result", "result": "done", "is_error": False}])
        env, status = self.n.normalize(0, stdout, "")
        self.assertEqual((status, env["text"]), (0, "done"))

    def test_classify(self):
        c = self.n.classify
        self.assertEqual(c("You've hit your limit"), "rate_limited")
        self.assertEqual(c("usage limit reached"), "rate_limited")
        self.assertEqual(c("HTTP 429"), "rate_limited")
        self.assertEqual(c("Overloaded"), "rate_limited")
        self.assertEqual(c("Invalid API key"), "auth_error")
        self.assertEqual(c("OAuth token has expired"), "auth_error")
        self.assertEqual(c("401 Unauthorized"), "auth_error")
        self.assertEqual(c("getaddrinfo ENOTFOUND"), "backend_unavailable")
        self.assertEqual(c("503 service unavailable"), "backend_unavailable")
        self.assertEqual(c("something odd"), "execution_error")
        self.assertEqual(c("failed parsing oauth docs unrelated"), "execution_error")
        self.assertEqual(c("opaque", status=429), "rate_limited")
        self.assertEqual(c("opaque", status=403), "auth_error")
        self.assertEqual(c("opaque", status=502), "backend_unavailable")

    def test_json_is_error_classified_with_zero_exit(self):
        env, status = self.n.normalize(0, json.dumps({"is_error": True, "result": "rate limit hit"}), "")
        self.assertEqual(status, 11)
        self.assertEqual(env["error"]["code"], "rate_limited")

    def test_control_noise_stripped(self):
        env, status = self.n.normalize(1, "", "\x1b[31mNot logged in\x1b[0m\r\n")
        self.assertEqual(status, 10)
        self.assertEqual(env["error"]["message"], "Not logged in")

    def test_check_status_crlf(self):
        res, status = self.n.check_status(0, '\x1b[0m{"loggedIn": true, "authMethod": "claude.ai"}\r\n', "")
        self.assertEqual(status, 0)
        self.assertTrue(res["ready"])

    def test_cli_run_missing_binary(self):
        r = subprocess.run(
            ["python3", str(NORMALIZER), "run", "--json", "--", "/nonexistent/bin"],
            input=b"x", capture_output=True)
        self.assertEqual(r.returncode, 127)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "dependency_missing")

    def test_property_canonical_model_selected_across_usage_permutations(self):
        """Property: concrete canonicalModel matching requested alias wins regardless of dict order."""
        rng = random.Random(1337)
        for _ in range(30):
            entries = [
                ("claude-haiku-5-5", {"canonicalModel": "claude-haiku-5-5", "inputTokens": 500, "costUSD": 0.001}),
                ("claude-opus-5-6", {"canonicalModel": "claude-opus-5-6", "inputTokens": 20, "costUSD": 0.05}),
                ("claude-sonnet-5-6", {"canonicalModel": "claude-sonnet-5-6", "inputTokens": 100, "costUSD": 0.01}),
            ]
            rng.shuffle(entries)
            payload = {"type": "result", "result": "ok", "modelUsage": dict(entries)}
            env, status = self.n.normalize(0, json.dumps(payload), "", mode="review", model="opus")
            self.assertEqual(status, 0)
            self.assertEqual(env["model"], "claude-opus-5-6")
            env_s, _ = self.n.normalize(0, json.dumps(payload), "", mode="edit", model="sonnet")
            self.assertEqual(env_s["model"], "claude-sonnet-5-6")
            # When no model requested, highest cost model wins
            env_any, _ = self.n.normalize(0, json.dumps(payload), "", mode="ask", model=None)
            self.assertEqual(env_any["model"], "claude-opus-5-6")


class TestTemplate(ClaudeAdapterBase):
    def test_template_contract(self):
        r = self.run_claude(["--help"], script=TEMPLATE_SH)
        self.assertEqual(r.returncode, 0)
        self.assertIn("--check", r.stdout)
        r = self.run_claude(["--bogus", "--json"], script=TEMPLATE_SH)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")
        r = self.run_claude(["--check", "--json"], script=TEMPLATE_SH)
        self.assertEqual(r.returncode, 13)
        self.assertFalse(json.loads(r.stdout)["ready"])
        r = self.run_claude(["-p", "hi", "--json"], script=TEMPLATE_SH)
        self.assertEqual(r.returncode, 13)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "unsupported_capability")

    def test_claude_rejects_both_prompt_and_file_and_empty_prompt_flag(self):
        pf = self.tmp / "p.txt"
        pf.write_text("from file")
        r = self.run_claude(["-p", "inline", "-f", str(pf), "--json"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")
        # -p "" must not fall through to reading stdin
        r = self.run_claude(["-p", "", "--json"], stdin="ignored stdin")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")


if __name__ == "__main__":
    unittest.main()
