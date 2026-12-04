"""Offline tests for model-delegate run.sh (dispatcher) using mock provider adapters."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN_SH = ROOT / "plugin" / "skills" / "model-delegate" / "scripts" / "run.sh"
REAL_PROVIDERS = RUN_SH.parent / "providers"

ECHO_ADAPTER = """#!/usr/bin/env bash
if [[ " $* " == *" --check "* ]]; then
  echo '{"ok": true, "provider": "%(name)s", "ready": %(ready)s, "code": %(code)s, "message": "%(name)s msg", "details": {"k": 1}}'
  exit %(rc)s
fi
printf 'ARGC=%%s\\n' "$#"
for a in "$@"; do printf 'ARG=%%s\\n' "$a"; done
"""


class DispatcherBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dispatcher-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.providers = self.tmp / "providers"
        self.providers.mkdir()

    def add_provider(self, name, body=None, executable=True, ready=True, code=None, rc=0):
        path = self.providers / (name + ".sh")
        path.write_text(body or ECHO_ADAPTER % {
            "name": name, "ready": "true" if ready else "false",
            "code": '"%s"' % code if code else "null", "rc": rc})
        path.chmod(0o755 if executable else 0o644)
        return path

    def run_dispatch(self, args, env_extra=None, stdin="", providers_dir=True):
        env = dict(os.environ)
        env.pop("MODEL_DELEGATE_DEFAULT_PROVIDER", None)
        if providers_dir:
            env["MODEL_DELEGATE_PROVIDERS_DIR"] = str(self.providers)
        env.update(env_extra or {})
        return subprocess.run(["bash", str(RUN_SH)] + args, input=stdin, capture_output=True,
                              text=True, env=env, timeout=60)


class TestListProviders(DispatcherBase):
    def test_sorted_and_skips_underscore_and_nonexec(self):
        self.add_provider("zeta")
        self.add_provider("alpha")
        self.add_provider("_template")
        self.add_provider("noexec", executable=False)
        (self.providers / "notes.txt").write_text("x")
        r = self.run_dispatch(["--list-providers"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.split(), ["alpha", "zeta"])

    def test_json(self):
        self.add_provider("b")
        self.add_provider("a")
        self.add_provider("_skip")
        r = self.run_dispatch(["--list-providers", "--json"])
        self.assertEqual(json.loads(r.stdout), {"providers": ["a", "b"]})

    def test_empty_dir(self):
        r = self.run_dispatch(["--list-providers", "--json"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {"providers": []})
        r = self.run_dispatch(["--list-providers"])
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_real_providers_dir_default(self):
        r = self.run_dispatch(["--list-providers", "--json"], providers_dir=False)
        names = json.loads(r.stdout)["providers"]
        self.assertIn("claude", names)
        self.assertNotIn("_template", names)
        self.assertEqual(names, sorted(names))


class TestDelegation(DispatcherBase):
    def test_default_provider_is_claude_and_env_override(self):
        self.add_provider("claude")
        self.add_provider("other")
        r = self.run_dispatch(["-p", "hi"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ARG=-p", r.stdout)
        r = self.run_dispatch(["-p", "hi"], env_extra={"MODEL_DELEGATE_DEFAULT_PROVIDER": "other"})
        self.assertIn("ARG=hi", r.stdout)

    def test_explicit_provider_overrides_default(self):
        self.add_provider("one", body="#!/usr/bin/env bash\necho one\n")
        self.add_provider("two", body="#!/usr/bin/env bash\necho two\n")
        r = self.run_dispatch(["--provider", "two"], env_extra={"MODEL_DELEGATE_DEFAULT_PROVIDER": "one"})
        self.assertEqual(r.stdout.strip(), "two")

    def test_args_passed_through_without_provider_flag(self):
        self.add_provider("claude")
        r = self.run_dispatch(["--provider", "claude", "--mode", "ask", "--json", "--", "--x", "y"])
        args = [l[4:] for l in r.stdout.splitlines() if l.startswith("ARG=")]
        self.assertEqual(args, ["--mode", "ask", "--json", "--", "--x", "y"])

    def test_empty_pass_args_is_safe_under_set_u(self):
        self.add_provider("claude")
        r = self.run_dispatch([])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ARGC=0", r.stdout)
        self.assertNotIn("unbound", r.stderr)

    def test_exit_code_propagates(self):
        self.add_provider("claude", body="#!/usr/bin/env bash\nexit 11\n")
        self.assertEqual(self.run_dispatch(["-p", "x"]).returncode, 11)

    def test_prompt_value_that_looks_like_flag_is_not_interpreted(self):
        self.add_provider("claude")
        r = self.run_dispatch(["-p", "--list-providers"])
        self.assertIn("ARG=--list-providers", r.stdout)

    def test_stdin_forwarded(self):
        self.add_provider("claude", body="#!/usr/bin/env bash\ncat\n")
        r = self.run_dispatch([], stdin="piped prompt")
        self.assertEqual(r.stdout, "piped prompt")

    def test_help_default_and_provider(self):
        self.add_provider("claude", body="#!/usr/bin/env bash\necho CLAUDE_HELP\n")
        self.add_provider("p2", body="#!/usr/bin/env bash\necho P2_HELP \"$@\"\n")
        r = self.run_dispatch(["--help"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("--list-providers", r.stdout)
        self.assertIn("CLAUDE_HELP", r.stdout)
        r = self.run_dispatch(["--provider", "p2", "--help"])
        self.assertEqual(r.stdout.strip(), "P2_HELP --help")


class TestUnknownProvider(DispatcherBase):
    def assert_invalid(self, args):
        r = self.run_dispatch(args)
        self.assertEqual(r.returncode, 2, r.stderr)
        return r

    def test_unknown_text(self):
        r = self.assert_invalid(["--provider", "nope", "-p", "x"])
        self.assertIn("nope", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_unknown_json_envelope(self):
        r = self.assert_invalid(["--provider", "nope", "--mode", "ask", "--json", "-p", "x"])
        data = json.loads(r.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(data["provider"], "nope")
        self.assertEqual(data["mode"], "ask")
        self.assertEqual(data["text"], "")
        self.assertEqual(data["usage"], {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
        self.assertEqual(data["error"], {"code": "invalid_args", "retryable": False,
                                         "failover": False, "message": data["error"]["message"]})
        self.assertEqual(data["raw"], {})

    def test_non_executable_provider(self):
        self.add_provider("locked", executable=False)
        self.assert_invalid(["--provider", "locked", "-p", "x"])

    def test_underscore_and_traversal_rejected(self):
        self.add_provider("_template")
        self.assert_invalid(["--provider", "_template", "-p", "x"])
        self.assert_invalid(["--provider", "../providers/claude", "-p", "x"])

    def test_missing_default_provider_json(self):
        r = self.assert_invalid(["--json", "-p", "x"])
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")

    def test_missing_provider_value(self):
        r = self.assert_invalid(["--json", "--provider"])
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")


class TestCheck(DispatcherBase):
    def test_single_provider_delegates_check(self):
        self.add_provider("alpha", ready=False, code="auth_error", rc=10)
        r = self.run_dispatch(["--check", "--provider", "alpha", "--json"])
        self.assertEqual(r.returncode, 10)
        self.assertEqual(json.loads(r.stdout)["provider"], "alpha")

    def test_single_provider_default(self):
        self.add_provider("claude")
        r = self.run_dispatch(["--check", "--json"])
        self.assertEqual(r.returncode, 0)
        self.assertTrue(json.loads(r.stdout)["ready"])

    def test_check_unknown_provider(self):
        r = self.run_dispatch(["--check", "--provider", "ghost", "--json"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], "invalid_args")

    def test_check_all_mixed(self):
        self.add_provider("good")
        self.add_provider("bad", ready=False, code="auth_error", rc=10)
        self.add_provider("_template")
        self.add_provider("noexec", executable=False)
        r = self.run_dispatch(["--check", "--all", "--json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["ready_providers"], ["good"])
        self.assertEqual(sorted(data["providers"]), ["bad", "good"])
        self.assertEqual(data["providers"]["good"], {"ready": True, "code": None,
                                                     "message": "good msg", "details": {"k": 1}})
        self.assertEqual(data["providers"]["bad"]["ready"], False)
        self.assertEqual(data["providers"]["bad"]["code"], "auth_error")

    def test_check_all_zero_ready_still_exit_zero(self):
        self.add_provider("bad", ready=False, code="dependency_missing", rc=127)
        r = self.run_dispatch(["--check", "--all", "--json"])
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data["ready_providers"], [])
        self.assertTrue(data["ok"])

    def test_check_all_no_providers(self):
        r = self.run_dispatch(["--check", "--all", "--json"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {"ok": True, "ready_providers": [], "providers": {}})

    def test_check_all_garbage_and_crashing_adapters(self):
        self.add_provider("garbage", body="#!/usr/bin/env bash\necho not-json\nexit 3\n")
        self.add_provider("silent", body="#!/usr/bin/env bash\nexit 9\n")
        r = self.run_dispatch(["--check", "--all", "--json"])
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data["ready_providers"], [])
        for name in ("garbage", "silent"):
            self.assertFalse(data["providers"][name]["ready"])
            self.assertEqual(data["providers"][name]["code"], "execution_error")

    def test_check_all_with_provider_is_invalid(self):
        self.add_provider("a")
        r = self.run_dispatch(["--check", "--all", "--provider", "a", "--json"])
        self.assertEqual(r.returncode, 2)

    def test_check_all_text_mode(self):
        self.add_provider("good", ready=True)
        self.add_provider("bad", ready=False, code="auth_error", rc=10)
        r = self.run_dispatch(["--check", "--all"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("good: ready - good msg", r.stdout)
        self.assertIn("bad: not ready (auth_error) - bad msg", r.stdout)

    def test_check_all_real_claude_with_mock_bin(self):
        env = {"CLAUDE_BIN": str(self.tmp / "missing-claude")}
        r = self.run_dispatch(["--check", "--all", "--json"], env_extra=env, providers_dir=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["providers"]["claude"]["code"], "dependency_missing")
        self.assertNotIn("_template", data["providers"])


if __name__ == "__main__":
    unittest.main()
