import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from native_binding import verify_t3_binding, verify_t3_bindings


def payload(native_id, strength="strong", pending=None):
    return json.dumps({
        "nativeThreadRef": {"driver": "codex", "nativeId": native_id, "strength": strength},
        "pendingBackgroundTasks": [] if pending is None else pending,
    })


class NativeBindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "statev2.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                    "(thread_id TEXT, provider TEXT, status TEXT, payload_json TEXT)")
        rows = [
            ("t-valid", "codex", "idle", payload("nid-a")),
            ("t-shared-1", "codex", "idle", payload("nid-shared")),
            ("t-shared-2", "codex", "idle", payload("nid-shared")),
            ("t-weak", "codex", "idle", payload("nid-weak", strength="weak")),
            ("t-running", "codex", "running", payload("nid-running")),
            ("t-pending", "codex", "idle", payload("nid-pending", pending=[{"taskId": "x"}])),
        ]
        con.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)", rows)
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_batch_classification(self):
        checks = [
            ("t-valid", "nid-a"),
            ("t-shared-1", "nid-shared"),
            ("t-shared-2", "nid-shared"),
            ("t-weak", "nid-weak"),
            ("t-running", "nid-running"),
            ("t-pending", "nid-pending"),
            ("t-missing", "nid-a"),
            ("t-valid", "nid-shared"),  # mismatched pairing
            ("t-valid", "nid-a"),       # duplicate input dedupes
        ]
        out = verify_t3_bindings(self.db, checks, "codex")
        self.assertIsNone(out[("t-valid", "nid-a")])
        self.assertEqual(out[("t-shared-1", "nid-shared")], "Native session is shared or has unknown ownership")
        self.assertEqual(out[("t-shared-2", "nid-shared")], "Native session is shared or has unknown ownership")
        self.assertEqual(out[("t-weak", "nid-weak")], "T3 binding or provider state changed")
        self.assertEqual(out[("t-running", "nid-running")], "T3 binding or provider state changed")
        self.assertEqual(out[("t-pending", "nid-pending")], "T3 binding or provider state changed")
        self.assertEqual(out[("t-missing", "nid-a")], "Missing or multiple T3 bindings")
        self.assertIsNotNone(out[("t-valid", "nid-shared")])
        self.assertEqual(len(out), 8)

    def test_single_wrapper_raises_same_messages(self):
        self.assertIsNone(verify_t3_binding(self.db, "t-valid", "codex", "nid-a"))
        with self.assertRaises(RuntimeError) as cm:
            verify_t3_binding(self.db, "t-shared-1", "codex", "nid-shared")
        self.assertEqual(str(cm.exception), "Native session is shared or has unknown ownership")
        with self.assertRaises(RuntimeError) as cm:
            verify_t3_binding(self.db, "t-missing", "codex", "nid-a")
        self.assertEqual(str(cm.exception), "Missing or multiple T3 bindings")

    def test_empty_checks(self):
        self.assertEqual(verify_t3_bindings(self.db, [], "codex"), {})


if __name__ == "__main__":
    unittest.main()
