"""Offline plugin manifest / skill hygiene tests."""

import json
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "plugin")
SKILLS = ("model-delegate", "hybrid-swarm", "offload", "cross-review")
ALLOWED_KEYS = {"name", "displayName", "version", "description", "logo",
                "suggestedPrompts", "author", "homepage", "repository",
                "license", "keywords"}
FORBIDDEN = ("/Users/", "~/.gemini/config/skills/")


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter in %s" % path
    fields, key = {}, None
    for line in m.group(1).splitlines():
        top = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if top and not line.startswith(" "):
            key = top.group(1)
            val = top.group(2).strip()
            fields[key] = "" if val in (">-", ">", "|", "|-") else val
        elif key:
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return fields


class ManifestTests(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(PLUGIN, "plugin.json"), encoding="utf-8") as fh:
            self.manifest = json.load(fh)

    def test_allowed_keys(self):
        self.assertEqual(self.manifest["name"], "hybrid-swarm")
        extra = set(self.manifest) - ALLOWED_KEYS
        self.assertFalse(extra, "unsupported manifest keys: %s" % extra)

    def test_logo_exists(self):
        self.assertTrue(os.path.isfile(os.path.join(PLUGIN, self.manifest["logo"])))

    def test_suggested_prompts(self):
        prompts = self.manifest["suggestedPrompts"]
        self.assertLessEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p for p in prompts))

    def test_skill_frontmatter(self):
        for name in SKILLS:
            path = os.path.join(PLUGIN, "skills", name, "SKILL.md")
            self.assertTrue(os.path.isfile(path), path)
            fm = frontmatter(path)
            self.assertEqual(fm.get("name"), name)
            self.assertGreater(len(fm.get("description", "")), 40, name)

    def test_no_hardcoded_paths(self):
        for dirpath, _, files in os.walk(PLUGIN):
            for f in files:
                path = os.path.join(dirpath, f)
                try:
                    with open(path, encoding="utf-8") as fh:
                        text = fh.read()
                except (UnicodeDecodeError, OSError):
                    continue
                for bad in FORBIDDEN:
                    self.assertNotIn(bad, text, "%s contains %s" % (path, bad))

    def test_hybrid_swarm_uses_dynamic_model_discovery(self):
        path = os.path.join(PLUGIN, "skills", "hybrid-swarm", "SKILL.md")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("quota-route.py", text)
        self.assertIn("agy models", text)
        for stale in ("gemini-helium-low", "gemini-4-hydrogen", "claude-opus-5-5", "claude-opus-5-6"):
            self.assertNotIn(stale, text, "SKILL.md should not hardcode model version/codename %s" % stale)

    @unittest.skipUnless(shutil.which("agy"), "agy not installed")
    def test_agy_validate_strict(self):
        proc = subprocess.run(["agy", "plugin", "validate", "--strict", "./plugin"],
                              cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
