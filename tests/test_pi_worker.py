import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def ref_payload(native_id):
    return json.dumps({
        "nativeThreadRef": {"driver": "pi", "nativeId": native_id, "strength": "strong"},
        "pendingBackgroundTasks": [],
    })


class ArchivePiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        now = time.time()
        self.ids = {k: str(uuid.uuid4()) for k in ("old", "new", "missing", "ambig", "shared")}
        self.files = {}
        for key, bucket, age_h in (("old", "--C--proj--", 10), ("new", "--C--proj--", 0.5)):
            f = self.sessions / bucket / f"2026-01-01T00-00-00-000Z_{self.ids[key]}.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("{}\n", encoding="utf-8")
            ts = now - age_h * 3600
            os.utime(f, (ts, ts))
            self.files[key] = f
        for i, bucket in enumerate(("--C--one--", "--C--two--")):
            f = self.sessions / bucket / f"2026-01-01T00-00-00-000Z_{self.ids['ambig']}.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("{}\n", encoding="utf-8")
            ts = now - 10 * 3600
            os.utime(f, (ts, ts))
            self.files[f"ambig{i}"] = f

        self.db = self.root / "statev2.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                    "(thread_id TEXT, provider TEXT, status TEXT, payload_json TEXT)")
        rows = [
            ("T-old", "pi", "idle", ref_payload(str(self.files["old"]))),
            ("T-new", "pi", "idle", ref_payload(str(self.files["new"]))),
            ("T-missing", "pi", "idle", ref_payload(str(self.sessions / "--C--proj--" / f"x_{self.ids['missing']}.jsonl"))),
            ("T-ambig", "pi", "idle", ref_payload(self.ids["ambig"])),
            ("T-shared-1", "pi", "idle", ref_payload(str(self.files["old"]))),
        ]
        con.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)", rows)
        con.commit(); con.close()

        self.bindings = self.root / "bindings.json"
        self.bindings.write_text(json.dumps([
            {"threadId": "T-old", "provider": "pi", "nativeDriver": "pi",
             "nativeId": str(self.files["old"]), "result": "bound"},
            {"threadId": "T-new", "provider": "pi", "nativeDriver": "pi",
             "nativeId": str(self.files["new"]), "result": "bound"},
            {"threadId": "T-missing", "provider": "pi", "nativeDriver": "pi",
             "nativeId": str(self.sessions / "--C--proj--" / f"x_{self.ids['missing']}.jsonl"), "result": "bound"},
            {"threadId": "T-ambig", "provider": "pi", "nativeDriver": "pi",
             "nativeId": self.ids["ambig"], "result": "bound"},
            {"threadId": "T-shared-1", "provider": "pi", "nativeDriver": "pi",
             "nativeId": str(self.files["old"]), "result": "bound"},
            {"threadId": "T-codex", "provider": "codex", "nativeDriver": "codex",
             "nativeId": "whatever", "result": "bound"},
        ]), encoding="utf-8")
        self.quarantine = self.root / "quarantine"

    def tearDown(self):
        self.tmp.cleanup()

    def run_worker(self, mode, receipt_name):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "Archive-Pi.py"), str(self.bindings),
             str(self.root / receipt_name), str(self.db), mode,
             "--sessions-dir", str(self.sessions), "--quarantine-dir", str(self.quarantine)],
            capture_output=True, text=True, timeout=120)

    def test_preview_classification(self):
        proc = self.run_worker("preview", "r1.jsonl")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)  # shared binding -> error row
        rows = {json.loads(l)["threadId"]: json.loads(l)["result"]
                for l in (self.root / "r1.jsonl").read_text(encoding="utf-8").splitlines()}
        self.assertEqual(rows["T-new"], "too-new")
        self.assertEqual(rows["T-missing"], "missing")
        self.assertEqual(rows["T-ambig"], "ambiguous")
        self.assertEqual(rows["T-shared-1"], "error")
        # T-old shares its nativeId path with T-shared-1, so binding is shared -> error, not would-quarantine
        self.assertEqual(rows["T-old"], "error")
        self.assertTrue(self.files["old"].is_file())  # preview moves nothing

    def test_apply_moves_only_gated_old_file(self):
        # Fix the fixture: give T-old a unique path by pointing it at the 'new'-age file is wrong;
        # instead drop the shared row from bindings for the apply scenario.
        bindings = json.loads(self.bindings.read_text(encoding="utf-8"))
        bindings = [r for r in bindings if r["threadId"] != "T-shared-1"]
        # T-old still shares the ref in DB with T-shared-1 row; remove that DB row too.
        con = sqlite3.connect(self.db)
        con.execute("delete from orchestration_v2_projection_provider_threads where thread_id='T-shared-1'")
        con.commit(); con.close()
        self.bindings.write_text(json.dumps(bindings), encoding="utf-8")
        proc = self.run_worker("apply", "r2.jsonl")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rows = {json.loads(l)["threadId"]: json.loads(l) for l in
                (self.root / "r2.jsonl").read_text(encoding="utf-8").splitlines()}
        self.assertEqual(rows["T-old"]["result"], "quarantined")
        self.assertFalse(self.files["old"].exists())
        self.assertTrue(Path(rows["T-old"]["quarantinePath"]).is_file())
        self.assertTrue(self.files["new"].is_file())  # too-new untouched
        self.assertEqual(rows["T-new"]["result"], "too-new")


if __name__ == "__main__":
    unittest.main()
