"""Offline tests for quota-route.py (mock run.sh, fixture usage/models; no live agy)."""

import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugin", "skills", "hybrid-swarm", "scripts", "quota-route.py")
FIX = os.path.join(ROOT, "tests", "fixtures")


def load_quota_route():
    spec = importlib.util.spec_from_file_location("quota_route", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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

    def route(self, usage, run_script=None, *extra, models_file=None):
        cmd = [sys.executable, SCRIPT, "--json"]
        if usage:
            cmd += ["--usage-file", usage]
        if models_file:
            cmd += ["--models-file", models_file]
        else:
            cmd += ["--skip-model-discovery"]
        if run_script:
            cmd += ["--run-script", run_script]
        else:
            cmd += ["--skip-provider-checks"]
        cmd += list(extra)
        env = dict(os.environ)
        env.pop("HYBRID_SWARM_MODELS_CONFIG", None)
        env["XDG_CONFIG_HOME"] = self.tmp.name
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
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
             "--models-file", fixture("models_current.txt"),
             "--skip-provider-checks"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("offload-heavy", proc.stdout)
        self.assertIn("6.4%", proc.stdout)
        self.assertIn("gemini-helium-low", proc.stdout)
        self.assertIn("gemini-4-neon-high", proc.stdout)

    def test_summary_shows_local_ready_profiles_and_claude_meta(self):
        payload = json.dumps({
            "ok": True,
            "ready_providers": ["claude", "local"],
            "providers": {
                "claude": {
                    "ready": True,
                    "details": {
                        "cli_version": "2.1.354",
                        "model_overrides": {"opus": "claude-opus-5-6"},
                    },
                },
                "local": {"ready": True, "details": {"ready_profiles": ["fast", "deep"]}},
            },
        })
        mock = self.mock_run([], raw=payload)
        r = self.route(fixture("usage_healthy.json"), mock, models_file=fixture("models_current.txt"))
        self.assertIn("local (fast, deep)", r["summary"])
        self.assertIn("claude (CLI 2.1.354; opus->claude-opus-5-6)", r["summary"])

    def test_live_models_resolution_current_catalog(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       models_file=fixture("models_current.txt"))
        self.assertTrue(r["native_models_available"])
        self.assertEqual(r["discovered_models_count"], 23)
        nm = r["native_models"]
        self.assertEqual(nm["wrapper"]["id"], "gemini-helium-low")
        self.assertEqual(nm["fast"]["id"], "gemini-helium-high")
        self.assertEqual(nm["frontier"]["id"], "gemini-4-neon-high")
        self.assertEqual(nm["claude_opus"]["id"], "claude-opus-5-5-high")
        self.assertEqual(nm["claude_sonnet"]["id"], "claude-sonnet-5-5-high")

    def test_future_model_upgrades_auto_selected_without_code_changes(self):
        path = os.path.join(self.tmp.name, "models_future.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join([
                "\r\x1b[36m⠋ Fetching available models...\r"
                "gemini-5-argon-high   Gemini Argon (High)",
                "gemini-4-neon-high    Gemini Neon (High)",
                "gemini-5-flash-high   Gemini 5 Flash (High)",
                "gemini-5-flash-low    Gemini 5 Flash (Low)",
                "gemini-helium-low     Gemini Helium (Low)",
                "claude-opus-5-5-high  Claude Opus 5.5 (High)",
                "claude-opus-5-6-high  Claude Opus 5.6 (High)",
                "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)",
                "claude-sonnet-5-6-high\tClaude Sonnet 5.6 (High)",
            ]) + "\n")
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       models_file=path)
        nm = r["native_models"]
        self.assertEqual(nm["frontier"]["id"], "gemini-5-argon-high")
        self.assertEqual(nm["fast"]["id"], "gemini-5-flash-high")
        self.assertEqual(nm["wrapper"]["id"], "gemini-5-flash-low")
        self.assertEqual(nm["claude_opus"]["id"], "claude-opus-5-6-high")
        self.assertEqual(nm["claude_sonnet"]["id"], "claude-sonnet-5-6-high")

    def test_models_config_native_overrides(self):
        cfg = os.path.join(self.tmp.name, "models.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"native": {"wrapper": "gemini-4-carbon-low", "frontier": "custom-frontier"}}, fh)
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       "--models-config", cfg, models_file=fixture("models_current.txt"))
        nm = r["native_models"]
        self.assertEqual(nm["wrapper"]["id"], "gemini-4-carbon-low")
        self.assertEqual(nm["wrapper"]["label"], "Gemini Carbon (Low)")
        self.assertEqual(nm["wrapper"]["source"], "override")
        self.assertEqual(nm["frontier"]["id"], "custom-frontier")
        self.assertEqual(nm["frontier"]["source"], "override")
        self.assertEqual(nm["fast"]["source"], "discovered")
        self.assertIn("*(override)*", r["summary"])

    def test_missing_models_file_degrades_gracefully(self):
        r = self.route(fixture("usage_healthy.json"), self.mock_run(["claude"]),
                       models_file=os.path.join(self.tmp.name, "no_models.txt"))
        self.assertFalse(r["native_models_available"])
        self.assertEqual(r["native_models"], {})
        self.assertTrue(r["warnings"])


class ModelResolutionPropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qr = load_quota_route()

    def test_property_parser_delimiter_and_ansi_invariance(self):
        """Property: tab, multi-space, ANSI, and spinner CR prefixes parse identically."""
        rng = random.Random(20261222)
        base_entries = [
            ("gemini-4-neon-high", "Gemini Neon (High)"),
            ("gemini-helium-low", "Gemini Helium (Low)"),
            ("claude-opus-5-6-high", "Claude Opus 5.6 (High)"),
            ("claude-sonnet-5-6-medium", "Claude Sonnet 5.6 (Medium)"),
        ]
        for _ in range(30):
            sample = list(base_entries)
            rng.shuffle(sample)
            lines = []
            for mid, label in sample:
                sep = rng.choice(["\t", "\t\t", "  ", "      "])
                prefix = rng.choice(["", "\r⠋ Fetching available models...\r", "\x1b[0m"])
                suffix = rng.choice(["", "\x1b[0m", "   "])
                lines.append(prefix + mid + sep + label + suffix)
            parsed = self.qr.parse_models_output("\n".join(lines) + "\n")
            self.assertEqual([(e["id"], e["label"]) for e in parsed], sample)

    def test_property_version_monotonicity_for_same_family(self):
        """Property: regardless of catalog order, highest semver within a family always wins."""
        rng = random.Random(42)
        for _ in range(40):
            versions = sorted({(rng.randint(3, 8), rng.randint(0, 12)) for _ in range(rng.randint(2, 6))})
            expected_max = max(versions)
            entries = []
            for maj, minor in versions:
                for eff in ("low", "medium", "high"):
                    entries.append({
                        "id": "claude-opus-%d-%d-%s" % (maj, minor, eff),
                        "label": "Claude Opus %d.%d (%s)" % (maj, minor, eff.title()),
                    })
            rng.shuffle(entries)
            resolved = self.qr.resolve_native_models(entries)
            self.assertEqual(
                resolved["claude_opus"]["id"],
                "claude-opus-%d-%d-high" % expected_max,
            )

    def test_property_catalog_order_beats_legacy_version_prefix_for_distinct_codenames(self):
        """Property: unversioned newer fast codename listed first beats older numbered codename."""
        for legacy_ver in (2, 3, 4, 9):
            entries = [
                {"id": "gemini-%d-neon-high" % legacy_ver, "label": "Gemini Neon (High)"},
                {"id": "gemini-helium-low", "label": "Gemini Helium (Low)"},
                {"id": "gemini-helium-high", "label": "Gemini Helium (High)"},
                {"id": "gemini-%d-hydrogen-low" % legacy_ver, "label": "Gemini Hydrogen (Low)"},
                {"id": "gemini-%d-hydrogen-high" % legacy_ver, "label": "Gemini Hydrogen (High)"},
            ]
            resolved = self.qr.resolve_native_models(entries)
            self.assertEqual(resolved["wrapper"]["id"], "gemini-helium-low")
            self.assertEqual(resolved["fast"]["id"], "gemini-helium-high")

    def test_property_orchestrator_never_picked_when_worker_models_exist(self):
        entries = [
            {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
            {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"},
            {"id": "gemini-5-pro-high", "label": "Gemini 5 Pro (High)"},
            {"id": "gemini-5-flash-low", "label": "Gemini 5 Flash (Low)"},
        ]
        resolved = self.qr.resolve_native_models(entries)
        for role in ("wrapper", "fast", "frontier"):
            self.assertNotIn("orchestrator", resolved[role]["id"])


if __name__ == "__main__":
    unittest.main()
