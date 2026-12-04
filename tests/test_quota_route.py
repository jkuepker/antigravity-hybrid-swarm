"""Offline tests for quota-route.py (mock run.sh, fixture usage; no live agy)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugin", "skills", "hybrid-swarm", "scripts", "quota-route.py")
FIX = os.path.join(ROOT, "tests", "fixtures")


def fixture(name):
    return os.path.join(FIX, name)


class QuotaRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def mock_run(self, ready, exit_code=0, raw=None):
        path = os.path.join(self.tmp.name, "run.sh")
        payload = raw if raw is not None else json.dumps(
            {"ok": True, "ready_providers": ready,
             "providers": {p: {"ready": True} for p in ready}})
        with open(path, "w") as fh:
            fh.write("#!/usr/bin/env bash\ncat <<'EOF'\n%s\nEOF\nexit %d\n" % (payload, exit_code))
        os.chmod(path, 0o755)
        return path

    def route(self, usage, run_script=None, *extra):
        cmd = [sys.executable, SCRIPT, "--json"]
        if usage:
            cmd += ["--usage-file", usage]
        if run_script:
            cmd += ["--run-script", run_script]
        else:
            cmd += ["--skip-provider-checks"]
        cmd += list(extra)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_low_weekly_offload_heavy(self):
        r = self.route(fixture("usage_low_weekly.json"), self.mock_run(["claude"]))
        self.assertEqual(r["posture"], "offload-heavy")
        self.assertAlmostEqual(r["antigravity_usage"]["gemini_effective"], 0.064)
        self.assertTrue(r["usage_available"])
        self.assertFalse(r["override_applied"])

    def test_low_5h_offload_heavy(self):
        r = self.route(fixture("usage_low_5h.json"), self.mock_run(["claude", "local"]))
        self.assertEqual(r["posture"], "offload-heavy")
        self.assertAlmostEqual(r["antigravity_usage"]["gemini_effective"], 0.05)
        self.assertEqual(r["ready_providers"], ["claude", "local"])

    def test_healthy_balanced(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]))
        self.assertEqual(r["posture"], "balanced")
        self.assertAlmostEqual(r["antigravity_usage"]["gemini_effective"], 0.85)
        self.assertIn("Recommended posture", r["summary"])

    def test_threshold_flag(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       "--threshold", "0.9")
        self.assertEqual(r["posture"], "offload-heavy")

    def test_disabled_bucket_ignored(self):
        path = os.path.join(self.tmp.name, "usage.json")
        data = {"command": {"data": {"groups": [{"buckets": [
            {"id": "gemini-weekly", "remaining_fraction": 0.01, "disabled": True},
            {"id": "gemini-5h", "remaining_fraction": 0.7}]}]}}}
        with open(path, "w") as fh:
            json.dump(data, fh)
        r = self.route(path, self.mock_run(["claude"]))
        self.assertEqual(r["posture"], "balanced")
        self.assertAlmostEqual(r["antigravity_usage"]["gemini_effective"], 0.7)
        self.assertNotIn("gemini-weekly", r["antigravity_usage"]["buckets"])

    def test_no_ready_providers_native_heavy(self):
        r = self.route(fixture("usage_low_weekly.json"), self.mock_run([]))
        self.assertEqual(r["posture"], "native-heavy")
        self.assertTrue(r["warnings"])

    def test_override_respected(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       "--override", "native-heavy")
        self.assertEqual(r["posture"], "native-heavy")
        self.assertTrue(r["override_applied"])

    def test_override_offload_heavy_without_providers_warns(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run([]),
                       "--override", "offload-heavy")
        self.assertEqual(r["posture"], "offload-heavy")
        self.assertTrue(r["override_applied"])
        self.assertTrue(any("offload-heavy" in w for w in r["warnings"]))

    def test_malformed_usage_fallback(self):
        bad = os.path.join(self.tmp.name, "bad.json")
        with open(bad, "w") as fh:
            fh.write("{not json")
        r = self.route(bad, self.mock_run(["claude"]))
        self.assertFalse(r["usage_available"])
        self.assertIsNone(r["antigravity_usage"]["gemini_effective"])
        self.assertEqual(r["posture"], "balanced")
        self.assertTrue(r["warnings"])

    def test_missing_usage_file_fallback(self):
        r = self.route(os.path.join(self.tmp.name, "nope.json"), self.mock_run(["claude"]))
        self.assertFalse(r["usage_available"])
        self.assertTrue(r["warnings"])

    def test_missing_run_script_warns(self):
        r = self.route(fixture("usage_low_weekly.json"),
                       os.path.join(self.tmp.name, "absent.sh"))
        self.assertEqual(r["posture"], "offload-heavy")
        self.assertTrue(r["warnings"])

    def test_failed_run_script_warns(self):
        r = self.route(fixture("usage_healthy.json"),
                       self.mock_run([], exit_code=1, raw="boom"))
        self.assertEqual(r["posture"], "balanced")
        self.assertTrue(r["warnings"])

    def test_providers_dir_passed_via_env(self):
        path = os.path.join(self.tmp.name, "run.sh")
        with open(path, "w") as fh:
            fh.write('#!/usr/bin/env bash\nprintf \'{"ok": true, "ready_providers": ["%s"], '
                     '"providers": {}}\' "$MODEL_DELEGATE_PROVIDERS_DIR"\n')
        os.chmod(path, 0o755)
        r = self.route(fixture("usage_healthy.json"), path, "--providers-dir", "/tmp/xyz")
        self.assertEqual(r["ready_providers"], ["/tmp/xyz"])

    def test_markdown_output(self):
        proc = subprocess.run(
            [sys.executable, SCRIPT, "--usage-file", fixture("usage_low_weekly.json"),
             "--skip-provider-checks"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("offload-heavy", proc.stdout)
        self.assertIn("6.4%", proc.stdout)

    def test_summary_shows_local_ready_profiles(self):
        payload = json.dumps({
            "ok": True,
            "ready_providers": ["claude", "local"],
            "providers": {
                "claude": {"ready": True, "details": {}},
                "local": {"ready": True, "details": {"ready_profiles": ["fast", "deep"]}},
            },
        })
        mock = self.mock_run([], raw=payload)
        r = self.route(fixture("usage_healthy.json"), mock)
        self.assertIn("local (fast, deep)", r["summary"])


if __name__ == "__main__":
    unittest.main()
