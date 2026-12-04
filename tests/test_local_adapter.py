"""Offline tests for the local OpenAI-compatible adapter (no external network)."""
import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugin" / "skills" / "model-delegate" / "scripts"
HELPER = SCRIPTS / "lib" / "local_openai.py"
SHIM = SCRIPTS / "providers" / "local.sh"


class FakeServer:
    def __init__(self):
        self.models_status = 200
        self.chat_status = 200
        self.models = ["fake-model", "other-model"]
        self.reply = "hello from fake"
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, obj):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append({"method": "GET", "path": self.path,
                                       "headers": dict(self.headers), "body": None})
                if self.path != "/v1/models":
                    return self._send(404, {"error": "nope"})
                if outer.models_status != 200:
                    return self._send(outer.models_status, {"error": "status"})
                self._send(200, {"data": [{"id": m} for m in outer.models]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.requests.append({"method": "POST", "path": self.path,
                                       "headers": dict(self.headers), "body": body})
                if self.path != "/v1/chat/completions":
                    return self._send(404, {"error": "nope"})
                if outer.chat_status != 200:
                    return self._send(outer.chat_status, {"error": "status"})
                self._send(200, {"choices": [{"message": {"role": "assistant", "content": outer.reply}}],
                                 "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        return "http://127.0.0.1:%d/v1" % self.httpd.server_address[1]

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.srv = FakeServer()
        self.addCleanup(self.srv.close)
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.sessdir = self.tmp / "sessions"
        self.work = self.tmp / "work"
        self.work.mkdir()

    def run_helper(self, args, env=None, stdin="", with_base=True, script=None):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("LOCAL_LLM_", "MODEL_DELEGATE_"))}
        e["MODEL_DELEGATE_SESSION_DIR"] = str(self.sessdir)
        e["XDG_CONFIG_HOME"] = str(self.tmp / "xdg-config")
        if with_base:
            e["LOCAL_LLM_BASE_URL"] = self.srv.base_url
        e.update(env or {})
        cmd = [str(script)] if script else [sys.executable, str(HELPER)]
        return subprocess.run(cmd + list(args), input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, env=e, timeout=60)

    def run_json(self, args, **kw):
        args = list(args)
        i = args.index("--") if "--" in args else len(args)
        r = self.run_helper(args[:i] + ["--json"] + args[i:], **kw)
        return r, json.loads(r.stdout)


class CheckTests(Base):
    def test_check_ok(self):
        r, out = self.run_json(["--check"], env={"LOCAL_LLM_BASE_URL": self.srv.base_url + "/"})
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out["ok"] and out["ready"])
        self.assertIsNone(out["code"])
        self.assertEqual(out["provider"], "local")
        self.assertEqual(out["details"]["base_url"], self.srv.base_url)
        self.assertEqual(out["details"]["models"], ["fake-model", "other-model"])
        self.assertEqual(self.srv.requests[0]["path"], "/v1/models")

    def test_check_plain_text(self):
        r = self.run_helper(["--check"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("ready", r.stdout)

    def test_check_unset(self):
        r, out = self.run_json(["--check"], with_base=False)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(out["ok"] or out["ready"])
        self.assertEqual(out["code"], "invalid_args")
        self.assertIsNone(out["details"]["base_url"])

    def test_check_auth(self):
        for status in (401, 403):
            self.srv.models_status = status
            r, out = self.run_json(["--check"])
            self.assertEqual(r.returncode, 10)
            self.assertEqual(out["code"], "auth_error")
            self.assertFalse(out["ready"])

    def test_check_5xx(self):
        self.srv.models_status = 503
        r, out = self.run_json(["--check"])
        self.assertEqual(r.returncode, 12)
        self.assertEqual(out["code"], "backend_unavailable")

    def test_check_unreachable(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        r, out = self.run_json(["--check"], env={"LOCAL_LLM_BASE_URL": "http://127.0.0.1:%d/v1" % port})
        self.assertEqual(r.returncode, 12)
        self.assertEqual(out["code"], "backend_unavailable")

    def test_api_key_header_only_when_set(self):
        self.run_helper(["--check"])
        self.assertNotIn("Authorization", self.srv.requests[-1]["headers"])
        self.run_helper(["--check"], env={"LOCAL_LLM_API_KEY": "sekret"})
        self.assertEqual(self.srv.requests[-1]["headers"]["Authorization"], "Bearer sekret")
        self.run_helper(["--check", "--", "--api-key", "flagkey"])
        self.assertEqual(self.srv.requests[-1]["headers"]["Authorization"], "Bearer flagkey")


class AskTests(Base):
    def test_ask_envelope_and_discovery(self):
        r, out = self.run_json(["--mode", "ask", "-p", "hi"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out["ok"])
        self.assertEqual(out["provider"], "local")
        self.assertEqual(out["mode"], "ask")
        self.assertEqual(out["model"], "fake-model")
        self.assertIsNone(out["session_id"])
        self.assertEqual(out["text"], "hello from fake")
        self.assertEqual(out["usage"], {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10})
        self.assertIsNone(out["error"])
        self.assertIn("choices", out["raw"])
        body = self.srv.posts()[0]["body"]
        self.assertEqual(body["model"], "fake-model")
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["messages"][-1], {"role": "user", "content": "hi"})

    def test_model_precedence_and_no_discovery(self):
        r, out = self.run_json(["--mode", "ask", "-p", "hi", "--model", "flag-model"])
        self.assertEqual(out["model"], "flag-model")
        r, out = self.run_json(["--mode", "ask", "-p", "hi"], env={"LOCAL_LLM_MODEL": "env-model"})
        self.assertEqual(out["model"], "env-model")
        self.assertFalse([x for x in self.srv.requests if x["method"] == "GET"])

    def test_plain_text_stdin_and_prompt_file(self):
        r = self.run_helper(["--mode", "ask"], stdin="from stdin")
        self.assertEqual(r.stdout, "hello from fake\n")
        self.assertEqual(self.srv.posts()[-1]["body"]["messages"][-1]["content"], "from stdin")
        pf = self.tmp / "p.txt"
        pf.write_text("from file")
        self.run_helper(["--mode", "ask", "-f", str(pf)])
        self.assertEqual(self.srv.posts()[-1]["body"]["messages"][-1]["content"], "from file")

    def test_invalid_args(self):
        for args in (["--mode", "bogus", "-p", "x"], ["--mode", "ask"], ["-p", "x", "--cwd", "/nonexistent-dir-xyz"],
                     ["-p", "x", "--effort", "ultra"], ["-p", "x", "--timeout", "abc"], ["-p", "x", "--", "--nope"]):
            r, out = self.run_json(args)
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(out["error"]["code"], "invalid_args")
            self.assertFalse(out["error"]["failover"])

    def test_accepts_standard_flags(self):
        r, out = self.run_json(["--mode", "ask", "-p", "x", "--effort", "max", "--allow-bash", "git *",
                                "--allow-bash", "ls", "--timeout", "30"])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_error_mapping(self):
        cases = [(401, 10, "auth_error", False, False), (403, 10, "auth_error", False, False),
                 (429, 11, "rate_limited", False, True), (503, 12, "backend_unavailable", True, True)]
        for status, exit_code, code, retryable, failover in cases:
            self.srv.chat_status = status
            r, out = self.run_json(["--mode", "ask", "-p", "x", "--model", "m"])
            self.assertEqual(r.returncode, exit_code, status)
            self.assertFalse(out["ok"])
            self.assertEqual(out["text"], "")
            self.assertEqual(out["error"]["code"], code)
            self.assertEqual(out["error"]["retryable"], retryable)
            self.assertEqual(out["error"]["failover"], failover)
            self.assertTrue(r.stderr.strip())

    def test_shim(self):
        self.assertTrue(os.access(str(SHIM), os.X_OK))
        r = self.run_helper(["--mode", "ask", "-p", "hi", "--json"], script=SHIM)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["text"], "hello from fake")
        r = self.run_helper(["--check"], script=SHIM)
        self.assertEqual(r.returncode, 0)

    def test_shim_no_args_empty_array_safe(self):
        r = self.run_helper([], script=SHIM, with_base=False)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("unbound", r.stderr)

    def test_helper_executable_bit(self):
        self.assertTrue(HELPER.stat().st_mode & stat.S_IXUSR)


class ReviewTests(Base):
    def test_context_file(self):
        (self.work / "sub").mkdir()
        (self.work / "sub" / "a.py").write_text("print('needle-123')\n")
        r, out = self.run_json(["--mode", "review", "-p", "review it", "--cwd", str(self.work),
                                "--", "--context-file", "sub/a.py"])
        self.assertEqual(r.returncode, 0, r.stderr)
        body = self.srv.posts()[0]["body"]
        self.assertIn("needle-123", body["messages"][-1]["content"])
        self.assertIn("review it", body["messages"][-1]["content"])
        self.assertIn("read-only", body["messages"][0]["content"])

    def test_path_traversal_rejected(self):
        (self.tmp / "secret.txt").write_text("TOPSECRET")
        os.symlink(str(self.tmp / "secret.txt"), str(self.work / "link.txt"))
        for rel in ("../secret.txt", str(self.tmp / "secret.txt"), "link.txt", "missing.txt", "."):
            r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--", "--context-file", rel])
            self.assertEqual(r.returncode, 2, rel)
            self.assertEqual(out["error"]["code"], "invalid_args")
        self.assertEqual(self.srv.posts(), [])

    def test_truncation(self):
        (self.work / "big.txt").write_text("A" * 1000)
        r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--",
                                "--context-file", "big.txt", "--max-context-bytes", "100"])
        self.assertEqual(r.returncode, 0)
        content = self.srv.posts()[0]["body"]["messages"][-1]["content"]
        self.assertIn("A" * 100, content)
        self.assertNotIn("A" * 101, content)
        self.assertIn("truncated", content)

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_git_diff(self):
        def git(*a):
            subprocess.run(["git", "-C", str(self.work), "-c", "user.email=t@example.com", "-c", "user.name=t",
                            "-c", "commit.gpgsign=false"] + list(a), check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        git("init", "-q")
        (self.work / "f.txt").write_text("one\n")
        git("add", "f.txt")
        git("commit", "-q", "-m", "init")
        (self.work / "f.txt").write_text("one\nUNIQUE-DIFF-LINE\n")
        r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--", "--git-diff"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("UNIQUE-DIFF-LINE", self.srv.posts()[-1]["body"]["messages"][-1]["content"])
        r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--", "--git-diff", "HEAD"])
        self.assertIn("UNIQUE-DIFF-LINE", self.srv.posts()[-1]["body"]["messages"][-1]["content"])
        r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--", "--git-diff", "--output=/tmp/x"])
        self.assertEqual(r.returncode, 2)
        r, out = self.run_json(["-p", "x", "--cwd", str(self.work), "--", "--git-diff", "nonexistent-rev"])
        self.assertEqual(r.returncode, 1)


class SessionTests(Base):
    def test_keep_and_resume(self):
        r, out = self.run_json(["--mode", "ask", "-p", "first", "--keep-session"])
        self.assertEqual(r.returncode, 0, r.stderr)
        sid = out["session_id"]
        self.assertTrue(sid)
        path = self.sessdir / (sid + ".json")
        self.assertEqual(json.loads(path.read_text()),
                         [{"role": "user", "content": "first"},
                          {"role": "assistant", "content": "hello from fake"}])
        self.assertEqual(stat.S_IMODE(self.sessdir.stat().st_mode), 0o700)

        r, out2 = self.run_json(["--mode", "ask", "-p", "second", "--resume", sid])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out2["session_id"], sid)
        msgs = self.srv.posts()[-1]["body"]["messages"]
        self.assertEqual([m["content"] for m in msgs[1:]], ["first", "hello from fake", "second"])
        self.assertEqual(len(json.loads(path.read_text())), 4)

    def test_bad_resume_ids(self):
        for sid in ("../x", "..", "a/b", "/etc/passwd", "nope", "", ".hidden", "a b", "x\n"):
            r, out = self.run_json(["--mode", "ask", "-p", "x", "--resume", sid])
            self.assertEqual(r.returncode, 2, repr(sid))
            self.assertEqual(out["error"]["code"], "invalid_args")
        self.assertEqual(self.srv.posts(), [])

    def test_no_session_without_flag(self):
        self.run_helper(["--mode", "ask", "-p", "x"])
        self.assertFalse(self.sessdir.exists())


class EditTests(Base):
    def test_edit_unsupported_by_default(self):
        r, out = self.run_json(["--mode", "edit", "-p", "change stuff"])
        self.assertEqual(r.returncode, 13)
        self.assertEqual(out["error"]["code"], "unsupported_capability")
        self.assertTrue(out["error"]["failover"])
        self.assertIn("LOCAL_LLM_EDIT_CMD", out["error"]["message"])
        self.assertEqual(self.srv.posts(), [])

    def test_edit_hook(self):
        hook = self.tmp / "hook.py"
        hook.write_text(
            "import json, os, sys\n"
            "print(json.dumps({'stdin': sys.stdin.read(), 'base': os.environ['LOCAL_LLM_BASE_URL'],\n"
            "                  'model': os.environ['LOCAL_LLM_MODEL'], 'cwd': os.getcwd()}))\n")
        cmd = "%s %s" % (shlex.quote(sys.executable), shlex.quote(str(hook)))
        r, out = self.run_json(["--mode", "edit", "-p", "do the edit", "--cwd", str(self.work)],
                               env={"LOCAL_LLM_EDIT_CMD": cmd})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out["ok"])
        self.assertEqual(out["mode"], "edit")
        self.assertEqual(out["model"], "fake-model")
        seen = json.loads(out["text"])
        self.assertEqual(seen["stdin"], "do the edit")
        self.assertEqual(seen["base"], self.srv.base_url)
        self.assertEqual(seen["model"], "fake-model")
        self.assertEqual(os.path.realpath(seen["cwd"]), str(self.work))

    def test_edit_hook_failure(self):
        r, out = self.run_json(["--mode", "edit", "-p", "x", "--cwd", str(self.work)],
                               env={"LOCAL_LLM_EDIT_CMD": "echo boom >&2; exit 3"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(out["error"]["code"], "execution_error")
        self.assertIn("boom", out["error"]["message"])

    def test_prompt_value_looking_like_json_flag_does_not_enable_json_errors(self):
        r = self.run_helper(["--mode", "ask", "-p", "--json", "--bogus-flag"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout.strip(), "")
        self.assertTrue(r.stderr.strip())


class ProfileTests(Base):
    def setUp(self):
        super().setUp()
        self.srv2 = FakeServer()
        self.srv2.models = ["deep-70b"]
        self.srv2.reply = "hello from deep"
        self.addCleanup(self.srv2.close)

    def write_cfg(self, data, path=None):
        p = path or (self.tmp / "local.json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data), encoding="utf-8")
        return p

    def test_multi_profile_selection_by_model_and_flag(self):
        cfg = self.write_cfg({
            "default": "fast",
            "profiles": {
                "fast": {"base_url": self.srv.base_url, "model": "fake-model"},
                "deep": {"base_url": self.srv2.base_url, "model": "deep-70b", "api_key_env": "DEEP_KEY"},
            },
        })
        env = {"LOCAL_LLM_CONFIG": str(cfg), "DEEP_KEY": "deep-secret"}
        # Default profile when neither --model nor LOCAL_LLM_BASE_URL is set
        r, out = self.run_json(["--mode", "ask", "-p", "hi"], env=env, with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((out["model"], out["text"]), ("fake-model", "hello from fake"))

        # Shorthand --model <profile> routes to second server + reads api_key_env
        r, out = self.run_json(["--mode", "ask", "--model", "deep", "-p", "think"], env=env, with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((out["model"], out["text"]), ("deep-70b", "hello from deep"))
        self.assertEqual(self.srv2.posts()[-1]["headers"]["Authorization"], "Bearer deep-secret")

        # Explicit -- --profile with --model override targets server 1 with custom model id
        r, out = self.run_json(["--mode", "ask", "--model", "other-model", "-p", "hi", "--", "--profile", "fast"],
                               env=env, with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out["model"], "other-model")
        self.assertEqual(self.srv.posts()[-1]["body"]["model"], "other-model")

    def test_xdg_default_config_discovery_and_env_precedence(self):
        xdg_cfg = self.tmp / "xdg-config" / "hybrid-swarm" / "local.json"
        self.write_cfg({
            "default": "deep",
            "profiles": {"deep": {"base_url": self.srv2.base_url, "model": "deep-70b"}},
        }, path=xdg_cfg)
        # Auto-discovered from XDG_CONFIG_HOME when LOCAL_LLM_BASE_URL is unset
        r, out = self.run_json(["--mode", "ask", "-p", "hi"], with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out["text"], "hello from deep")
        # Explicit LOCAL_LLM_BASE_URL wins over config default
        r, out = self.run_json(["--mode", "ask", "-p", "hi"], with_base=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out["text"], "hello from fake")

    def test_multi_profile_check_all_partial_and_none(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead_port = s.getsockname()[1]
        s.close()

        # Both healthy
        cfg = self.write_cfg({
            "default": "fast",
            "profiles": {
                "fast": {"base_url": self.srv.base_url, "model": "fake-model", "description": "Fast"},
                "deep": {"base_url": self.srv2.base_url, "model": "deep-70b"},
            },
        })
        r, out = self.run_json(["--check"], env={"LOCAL_LLM_CONFIG": str(cfg)}, with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out["ready"])
        self.assertEqual(out["details"]["ready_profiles"], ["deep", "fast"])
        self.assertEqual(out["details"]["profiles"]["fast"]["description"], "Fast")
        # Plain text lists each profile
        r_txt = self.run_helper(["--check"], env={"LOCAL_LLM_CONFIG": str(cfg)}, with_base=False)
        self.assertEqual(r_txt.returncode, 0)
        self.assertIn("fast: ready", r_txt.stdout)
        self.assertIn("deep: ready", r_txt.stdout)

        # Single-profile check
        r_one, out_one = self.run_json(["--check", "--", "--profile", "deep"],
                                       env={"LOCAL_LLM_CONFIG": str(cfg)}, with_base=False)
        self.assertEqual(r_one.returncode, 0)
        self.assertEqual(out_one["details"]["profile"], "deep")
        self.assertEqual(out_one["details"]["models"], ["deep-70b"])

        # Partial availability still exits 0 and reports the reachable profile
        cfg_partial = self.write_cfg({
            "profiles": {
                "fast": {"base_url": self.srv.base_url},
                "dead": {"base_url": "http://127.0.0.1:%d/v1" % dead_port},
            },
        })
        r_p, out_p = self.run_json(["--check"], env={"LOCAL_LLM_CONFIG": str(cfg_partial)}, with_base=False)
        self.assertEqual(r_p.returncode, 0)
        self.assertEqual(out_p["details"]["ready_profiles"], ["fast"])
        self.assertFalse(out_p["details"]["profiles"]["dead"]["ready"])
        self.assertEqual(out_p["details"]["profiles"]["dead"]["code"], "backend_unavailable")

        # All dead -> exit 12
        cfg_dead = self.write_cfg({
            "profiles": {"dead": {"base_url": "http://127.0.0.1:%d/v1" % dead_port}},
        })
        r_d, out_d = self.run_json(["--check"], env={"LOCAL_LLM_CONFIG": str(cfg_dead)}, with_base=False)
        self.assertEqual(r_d.returncode, 12)
        self.assertFalse(out_d["ready"])
        self.assertEqual(out_d["code"], "backend_unavailable")

    def test_profile_errors_and_edit_cmd(self):
        # Missing explicit config -> exit 2
        r, out = self.run_json(["--check"], env={"LOCAL_LLM_CONFIG": str(self.tmp / "missing.json")}, with_base=False)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(out["code"], "invalid_args")

        # Multiple profiles with no default -> exit 2 unless selected
        cfg = self.write_cfg({
            "profiles": {
                "a": {"base_url": self.srv.base_url, "edit_cmd": "cat"},
                "b": {"base_url": self.srv2.base_url},
            },
        })
        env = {"LOCAL_LLM_CONFIG": str(cfg)}
        r, out = self.run_json(["--mode", "ask", "-p", "hi"], env=env, with_base=False)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(out["error"]["code"], "invalid_args")

        # Unknown profile -> exit 2
        r, out = self.run_json(["--mode", "ask", "-p", "hi", "--", "--profile", "ghost"], env=env, with_base=False)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(out["error"]["code"], "invalid_args")

        # Per-profile edit_cmd runs in edit mode
        r, out = self.run_json(["--mode", "edit", "--model", "a", "-p", "edit prompt", "--cwd", str(self.work)],
                               env=env, with_base=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out["text"].strip(), "edit prompt")


if __name__ == "__main__":
    unittest.main()
