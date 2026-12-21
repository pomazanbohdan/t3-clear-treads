import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def run_script(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "Rebuild-T3Receipts.py"),
                           *(str(a) for a in args)], capture_output=True, text=True, timeout=120)


class RebuildReceiptsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "statev2.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE orchestration_v2_projection_threads "
                    "(thread_id TEXT, payload_json TEXT, archived_at TEXT, deleted_at TEXT)")

        def row(tid, rel, archived_at, deleted=False):
            payload = json.dumps({"lineage": {"relationshipToParent": rel, "parentThreadId": "p"}})
            return (tid, payload, archived_at, "2026-12-16T06:00:00Z" if deleted else None)

        con.executemany("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?)", [
            row("in-1", "subagent", "2026-12-16T05:17:01.000Z"),
            row("in-2", "subagent", "2026-12-16T05:17:02.000Z"),
            row("in-3", "subagent", "2026-12-16T05:17:03.000Z"),
            row("before", "subagent", "2026-12-16T05:16:59.000Z"),
            row("fork", "fork", "2026-12-16T05:17:01.000Z"),
            row("deleted", "subagent", "2026-12-16T05:17:01.000Z", deleted=True),
            row("live", "subagent", None),
        ])
        con.commit(); con.close()
        self.work = self.root / "work"
        self.work.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, *extra):
        return ["--database", self.db, "--workdir", self.work, "--date", "20261216",
                "--window-start", "2026-12-16T05:17:00Z", "--batch-size", "2", *extra]

    def test_window_batches_and_selection(self):
        proc = run_script(*self.args("--expected-count", "3"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["selected"], 3)
        self.assertEqual(summary["receipts"], ["t3-20261216-0000.jsonl", "t3-20261216-0001.jsonl"])
        b0 = [json.loads(l) for l in (self.work / "t3-20261216-0000.jsonl").read_text().splitlines()]
        b1 = [json.loads(l) for l in (self.work / "t3-20261216-0001.jsonl").read_text().splitlines()]
        self.assertEqual([r["threadId"] for r in b0], ["in-1", "in-2"])
        self.assertEqual([r["threadId"] for r in b1], ["in-3"])
        self.assertTrue(all(r["result"] == "archived" for r in b0 + b1))
        with (self.work / summary["selection"]).open(encoding="utf-8", newline="") as f:
            ids = [r["threadId"] for r in csv.DictReader(f)]
        self.assertEqual(ids, ["in-1", "in-2", "in-3"])

    def test_custom_receipt_prefix_for_same_day_rerun(self):
        proc = run_script(*self.args("--receipt-prefix", "t3-20261216b"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["receipts"], ["t3-20261216b-0000.jsonl", "t3-20261216b-0001.jsonl"])
        self.assertTrue((self.work / "t3-20261216b-0000.jsonl").is_file())

    def test_expected_count_mismatch_writes_nothing(self):
        proc = run_script(*self.args("--expected-count", "99"))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_existing_outputs_refused(self):
        (self.work / "t3-20261216-0000.jsonl").write_text("{}\n", encoding="utf-8")
        proc = run_script(*self.args())
        self.assertEqual(proc.returncode, 1)
        self.assertIn("refusing to overwrite", proc.stdout)
        self.assertEqual((self.work / "t3-20261216-0000.jsonl").read_text(), "{}\n")


if __name__ == "__main__":
    unittest.main()
