import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def ref_payload(native_id):
    return json.dumps({
        "nativeThreadRef": {"driver": "codex", "nativeId": native_id, "strength": "strong"},
        "pendingBackgroundTasks": [],
    })


class CodexWorkerPreviewTest(unittest.TestCase):
    """Archive-CodexBatch in preview mode: classify + binding paths, no codex spawn."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / ".codex"
        (self.home / "sessions").mkdir(parents=True)
        (self.home / "archived_sessions").mkdir(parents=True)
        self.ids = {k: str(uuid.uuid4()) for k in ("live", "done", "ghost")}
        import time
        old = int(time.time()) - 4 * 3600
        live_path = self.home / "sessions" / "rollout-live.jsonl"
        done_path = self.home / "archived_sessions" / "rollout-done.jsonl"
        live_path.write_text("{}\n", encoding="utf-8")
        done_path.write_text("{}\n", encoding="utf-8")
        codex = sqlite3.connect(self.home / "state_5.sqlite")
        codex.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, archived INT, updated_at INT, created_at INT)")
        codex.executemany("INSERT INTO threads VALUES (?,?,?,?,?)", [
            (self.ids["live"], str(live_path), 0, old, old),
            (self.ids["done"], str(done_path), 1, old, old),
        ])
        codex.commit(); codex.close()
        t3 = sqlite3.connect(self.root / "statev2.sqlite")
        t3.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                   "(thread_id TEXT, provider TEXT, status TEXT, payload_json TEXT)")
        t3.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)", [
            ("T-live", "codex", "idle", ref_payload(self.ids["live"])),
            ("T-done", "codex", "idle", ref_payload(self.ids["done"])),
            ("T-ghost", "codex", "idle", ref_payload(self.ids["ghost"])),
        ])
        t3.commit(); t3.close()
        self.items = self.root / "items.json"
        self.items.write_text(json.dumps([
            {"threadId": "T-live", "nativeId": self.ids["live"], "eligible": True},
            {"threadId": "T-done", "nativeId": self.ids["done"], "eligible": True},
            {"threadId": "T-ghost", "nativeId": self.ids["ghost"], "eligible": True},
            {"threadId": "T-live", "nativeId": self.ids["live"], "eligible": False},
        ]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_classification_and_eligible_filter(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "Archive-CodexBatch.py"), str(self.items), "test-prev",
             str(self.root / "statev2.sqlite"), str(self.home / "state_5.sqlite"), "preview", str(self.root)],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("skipped 1 non-eligible items", proc.stdout)
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(summary["counts"], {"would-archive": 1, "already-archived": 1, "missing-or-invalid": 1})
        rows = {}
        for line in (self.root / "test-prev-0000.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            rows[r["threadId"]] = r["result"]
        self.assertEqual(rows, {"T-live": "would-archive", "T-done": "already-archived",
                                "T-ghost": "missing-or-invalid"})


if __name__ == "__main__":
    unittest.main()
