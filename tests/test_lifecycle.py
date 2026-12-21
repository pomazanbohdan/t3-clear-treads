import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def run_script(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "Clean-Artifacts.py"), *(str(a) for a in args)],
                          capture_output=True, text=True, timeout=120)


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / ".codex"
        (self.home / "sqlite").mkdir(parents=True)
        self.temp_root = self.root / "temp-opencode"
        self.temp_root.mkdir()
        self.quarantine = self.root / "pi-quarantine"
        now = time.time()

        def aged(path, days):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("payload-" + path.name + "\n" * 50, encoding="utf-8")
            ts = now - days * 86400
            os.utime(path, (ts, ts))
            return path

        self.fresh = aged(self.quarantine / "bucket-a" / "fresh.jsonl", 1)
        self.mid = aged(self.quarantine / "bucket-a" / "mid.jsonl", 10)
        self.old = aged(self.quarantine / "bucket-b" / "old.jsonl", 40)
        self.old_zip = aged(self.quarantine / "bucket-b" / "old.jsonl.zip", 40)
        self.fresh_zip = aged(self.quarantine / "bucket-b" / "fresh.jsonl.zip", 2)

        self.catalog_backups = []
        for i in range(5):
            b = self.home / "sqlite" / f"codex.db.bak-2026010{i}T000000Z-catalogreset"
            b.write_text(f"cat{i}", encoding="utf-8")
            ts = now - (5 - i) * 86400
            os.utime(b, (ts, ts))
            self.catalog_backups.append(b)

    def tearDown(self):
        self.tmp.cleanup()

    def args(self):
        return ["--temp-root", self.temp_root, "--codex-home", self.home,
                "--pi-quarantine-dir", self.quarantine]

    def test_preview_categories(self):
        proc = run_script(*self.args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        d = json.loads(proc.stdout)
        cats = d["by_category"]
        self.assertEqual(cats["pi-quarantine-compress"]["items"], 1)
        self.assertEqual(cats["pi-quarantine-purge"]["items"], 2)
        self.assertEqual(cats["codex-catalog-backups"]["items"], 2)
        self.assertTrue(self.mid.is_file())

    def test_apply_compress_purge_and_keep_newest(self):
        receipt = self.root / "receipt.json"
        proc = run_script(*self.args(), "--apply", "--receipt", receipt)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        d = json.loads(proc.stdout)
        self.assertEqual(d["errors"], 0)
        # mid compressed in place, verified zip, source gone
        self.assertFalse(self.mid.exists())
        zipped = self.mid.with_name(self.mid.name + ".zip")
        self.assertTrue(zipped.is_file())
        with zipfile.ZipFile(zipped) as zf:
            self.assertIsNone(zf.testzip())
            self.assertIn("payload-", zf.read(self.mid.name).decode())
        # old plain + old zip purged with sha256 recorded
        self.assertFalse(self.old.exists())
        self.assertFalse(self.old_zip.exists())
        results = {r["path"]: r for r in d["results"]}
        self.assertEqual(results[str(self.old)]["result"], "purged")
        self.assertEqual(len(results[str(self.old)]["sha256"]), 64)
        self.assertEqual(results[str(self.mid)]["result"], "compressed")
        # fresh untouched
        self.assertTrue(self.fresh.is_file())
        self.assertTrue(self.fresh_zip.is_file())
        # catalog backups: newest 3 kept
        remaining = sorted(p.name for p in (self.home / "sqlite").glob("codex.db.bak-*"))
        self.assertEqual(len(remaining), 3)
        self.assertTrue(receipt.is_file())


if __name__ == "__main__":
    unittest.main()
