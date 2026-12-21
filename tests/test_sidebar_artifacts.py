import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def run_script(name, *args, expect_ok=True):
    proc = subprocess.run([sys.executable, str(SCRIPTS / name), *(str(a) for a in args)],
                          capture_output=True, text=True, timeout=120)
    if expect_ok and proc.returncode != 0:
        raise AssertionError(f"{name} failed rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


class SidebarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / ".codex"
        (self.home / "sqlite").mkdir(parents=True)
        con = sqlite3.connect(self.home / "state_5.sqlite")
        con.execute("CREATE TABLE threads (id TEXT, archived INT)")
        con.executemany("INSERT INTO threads VALUES (?,?)", [("A", 1), ("B", 0), ("C", 1)])
        con.commit(); con.close()
        (self.home / "session_index.jsonl").write_text(
            json.dumps({"id": "A"}) + "\n" + json.dumps({"id": "B"}) + "\n"
            + json.dumps({"id": "UNKNOWN"}) + "\nnot json\n", encoding="utf-8")
        (self.home / ".codex-global-state.json").write_text(json.dumps({
            "projectless-thread-ids": ["A", "B"],
            "thread-project-assignments": {"A": {}, "B": {}},
            "unrelated-key": ["A"],
        }), encoding="utf-8")
        for db_name, rows, sync_host, sync_val in (("codex.db", ["A", "B", "U"], "local", 111),
                                                   ("codex-dev.db", ["A"], "local", 222)):
            con = sqlite3.connect(self.home / "sqlite" / db_name)
            con.execute("CREATE TABLE local_thread_catalog (host_id TEXT, thread_id TEXT)")
            con.execute("CREATE TABLE local_thread_catalog_sync_state "
                        "(host_id TEXT, watermark_updated_at INT, initial_build_complete INT, "
                        "observation_sequence INT, last_full_reconciled_at INT)")
            con.executemany("INSERT INTO local_thread_catalog VALUES ('local',?)", [(r,) for r in rows])
            con.execute("INSERT INTO local_thread_catalog_sync_state VALUES (?,0,1,0,?)", (sync_host, sync_val))
            con.commit(); con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_is_read_only_and_reports_catalog(self):
        before_index = (self.home / "session_index.jsonl").read_text(encoding="utf-8")
        proc = run_script("Clean-CodexSidebar.py", "--codex-home", self.home)
        d = json.loads(proc.stdout)
        self.assertEqual(d["status"], "preview")
        self.assertEqual(d["session_index"]["removed_ids"], ["A"])
        self.assertEqual(d["session_index"]["unknown_not_in_db"], 1)
        self.assertEqual(d["global_state"]["removed_total"], 2)
        cat = d["desktop_catalog"]
        self.assertEqual((cat["codex.db"]["rows"], cat["codex.db"]["archived_overlap"],
                          cat["codex.db"]["unknown_not_in_state"]), (3, 1, 1))
        self.assertEqual((cat["codex-dev.db"]["rows"], cat["codex-dev.db"]["archived_overlap"]), (1, 1))
        self.assertEqual((self.home / "session_index.jsonl").read_text(encoding="utf-8"), before_index)

    def test_apply_scrubs_and_catalog_reset_backs_up(self):
        receipt = self.home / "receipt.json"
        proc = run_script("Clean-CodexSidebar.py", "--codex-home", self.home, "--apply",
                          "--catalog-reset", "--receipt", receipt)
        d = json.loads(proc.stdout)
        self.assertEqual(d["status"], "applied")
        self.assertEqual(d["verify"]["remaining"], {"session_index": 0, "global_state": 0})
        index_ids = []
        for line in (self.home / "session_index.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                index_ids.append(json.loads(line).get("id"))
            except json.JSONDecodeError:
                index_ids.append("<unparseable-kept>")  # script keeps invalid lines verbatim
        self.assertEqual(index_ids, ["B", "UNKNOWN", "<unparseable-kept>"])
        state = json.loads((self.home / ".codex-global-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["projectless-thread-ids"], ["B"])
        self.assertNotIn("A", state["thread-project-assignments"])
        self.assertEqual(state["unrelated-key"], ["A"])  # non-sidebar keys untouched
        for db_name in ("codex.db", "codex-dev.db"):
            reset = d["desktop_catalog_reset"][db_name]
            self.assertEqual(reset["status"], "reset")
            self.assertTrue(Path(reset["backup"]).is_file())
            con = sqlite3.connect(self.home / "sqlite" / db_name)
            val = con.execute("select last_full_reconciled_at from local_thread_catalog_sync_state").fetchone()[0]
            con.close()
            self.assertIsNone(val)
        self.assertTrue(receipt.is_file())


class ArtifactsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.temp_root = self.root / "opencode"
        self.home = self.root / ".codex"
        self.home.mkdir(parents=True)
        now = time.time()
        old_dir = self.temp_root / "old-dir"
        new_dir = self.temp_root / "new-dir"
        old_dir.mkdir(parents=True); new_dir.mkdir(parents=True)
        (old_dir / "f.txt").write_text("old", encoding="utf-8")
        (new_dir / "f.txt").write_text("new", encoding="utf-8")
        os.utime(old_dir / "f.txt", (now - 10 * 86400, now - 10 * 86400))
        (self.temp_root / "rootfile-old.txt").write_text("keep", encoding="utf-8")
        os.utime(self.temp_root / "rootfile-old.txt", (now - 10 * 86400, now - 10 * 86400))
        stray_old = self.home / "..codex-global-state.json.tmp-123-old"
        stray_new = self.home / "..codex-global-state.json.tmp-456-new"
        stray_old.write_text("x", encoding="utf-8"); stray_new.write_text("y", encoding="utf-8")
        os.utime(stray_old, (now - 10 * 86400, now - 10 * 86400))
        self.backups = []
        for i in range(5):
            b = self.home / f"session_index.jsonl.bak-2026010{i}T000000Z"
            b.write_text(f"backup{i}", encoding="utf-8")
            ts = now - (5 - i) * 86400
            os.utime(b, (ts, ts))
            self.backups.append(b)
        self.other_bak = self.home / "hooks.json.bak-old"
        self.other_bak.write_text("{}", encoding="utf-8")
        os.utime(self.other_bak, (now - 90 * 86400, now - 90 * 86400))

    def tearDown(self):
        self.tmp.cleanup()

    def args(self):
        empty_q = self.root / "quarantine-empty"
        empty_q.mkdir(exist_ok=True)
        return ["--temp-root", self.temp_root, "--codex-home", self.home,
                "--pi-quarantine-dir", empty_q]

    def test_preview_then_apply_categories(self):
        proc = run_script("Clean-Artifacts.py", *self.args())
        d = json.loads(proc.stdout)
        paths = {c["path"] for c in d["candidates"]}
        self.assertIn(str(self.temp_root / "old-dir"), paths)
        self.assertNotIn(str(self.temp_root / "new-dir"), paths)
        self.assertEqual(d["by_category"]["codex-sidebar-backups"]["items"], 2)
        receipt = self.root / "receipt.json"
        proc = run_script("Clean-Artifacts.py", *self.args(), "--apply", "--receipt", receipt)
        d = json.loads(proc.stdout)
        self.assertEqual(d["errors"], 0)
        self.assertFalse((self.temp_root / "old-dir").exists())
        self.assertTrue((self.temp_root / "new-dir").exists())
        self.assertTrue((self.temp_root / "rootfile-old.txt").exists())  # root files never touched
        remaining = sorted(p.name for p in self.home.glob("session_index.jsonl.bak-*"))
        self.assertEqual(len(remaining), 3)
        self.assertTrue(self.other_bak.exists())  # other tools' backups untouched
        self.assertTrue(receipt.is_file())

    def test_apply_requires_fresh_receipt(self):
        receipt = self.root / "receipt.json"
        run_script("Clean-Artifacts.py", *self.args(), "--apply", "--receipt", receipt)
        proc = run_script("Clean-Artifacts.py", *self.args(), "--apply", "--receipt", receipt, expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
