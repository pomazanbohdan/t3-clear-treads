import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
SKILL_DIR = SCRIPTS.parent


class PackagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "bundle"
        proc = subprocess.run([sys.executable, str(SCRIPTS / "Package-Skill.py"),
                               "--output-dir", str(self.out), "--skill-dir", str(SKILL_DIR)],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bundle_layout_and_manifest_hashes(self):
        skill = self.out / "archive-agent-sessions"
        self.assertTrue((skill / "SKILL.md").is_file())
        self.assertTrue((skill / "references" / "scheduled-task-prompt.txt").is_file())
        self.assertTrue((skill / "scripts" / "Package-Skill.py").is_file())
        self.assertTrue((skill / "agents" / "openai.yaml").is_file())
        self.assertTrue((self.out / "README-PORTABLE.md").is_file())
        self.assertTrue((self.out / "install.ps1").is_file())
        self.assertFalse(any(p.name == "__pycache__" for p in self.out.rglob("*")))
        manifest = json.loads((self.out / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["skill"], "archive-agent-sessions")
        prompt = (skill / "references" / "scheduled-task-prompt.txt").read_text(encoding="utf-8")
        self.assertIn("<SKILL_DIR>", prompt)
        self.assertNotIn("pomaz", prompt)
        for entry in manifest["files"]:
            f = self.out / entry["path"]
            self.assertTrue(f.is_file(), entry["path"])
            digest = hashlib.sha256(f.read_bytes()).hexdigest()
            self.assertEqual(digest, entry["sha256"], entry["path"])

    def test_packaged_tests_run_from_bundle(self):
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s",
             str(self.out / "archive-agent-sessions" / "tests"), "-p", "test_native_binding.py"],
            capture_output=True, text=True, timeout=300, cwd=str(self.out / "archive-agent-sessions"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_refuses_nonempty_output(self):
        proc = subprocess.run([sys.executable, str(SCRIPTS / "Package-Skill.py"),
                               "--output-dir", str(self.out)],
                              capture_output=True, text=True, timeout=120)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
