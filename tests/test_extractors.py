import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from thread_parents import parent_ids


def run_script(name, *args):
    proc = subprocess.run([sys.executable, str(SCRIPTS / name), *(str(a) for a in args)],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(f"{name} failed rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def ref_payload(native_id, driver="codex", strength="strong", status_pending=None):
    return json.dumps({
        "nativeThreadRef": {"driver": driver, "nativeId": native_id, "strength": strength},
        "pendingBackgroundTasks": [] if status_pending is None else status_pending,
    })


class ThreadParentsTest(unittest.TestCase):
    def test_string_json_and_memo(self):
        pid = str(uuid.uuid4())
        s = json.dumps({"parentThreadId": pid, "nested": [{"parent_thread_id": pid}]})
        self.assertEqual(parent_ids(s), {pid})
        self.assertEqual(parent_ids(s), {pid})  # memoized path
        self.assertEqual(parent_ids("not json"), set())
        self.assertEqual(parent_ids(None), set())
        self.assertEqual(parent_ids({"ParentThread": pid}), {pid})
        self.assertEqual(parent_ids({"short": "x"}), set())


class CodexT3RelatedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.old = int(time.time()) - 4 * 3600
        self.recent = int(time.time()) - 60
        ids = {k: str(uuid.uuid4()) for k in
               ("root", "child", "shared1", "shared2", "text", "archived", "recent")}
        self.ids = ids

        def rollout(name):
            p = self.sessions / f"rollout-{name}.jsonl"
            p.write_text("{}\n", encoding="utf-8")
            return str(p)

        t3 = sqlite3.connect(self.root / "statev2.sqlite")
        t3.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                   "(thread_id TEXT, status TEXT, payload_json TEXT)")
        t3.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?)", [
            ("T1", "idle", ref_payload(ids["root"])),
            ("T2", "idle", ref_payload(ids["shared1"])),
            ("T3", "idle", ref_payload(ids["shared1"])),
            ("T4", "idle", ref_payload(ids["recent"])),
            ("T-corrupt", "idle", "this is not json"),  # malformed payload: SQL fast path must not break
        ])
        t3.commit(); t3.close()

        codex = sqlite3.connect(self.root / "state_5.sqlite")
        codex.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, archived INT, updated_at INT, "
                      "source TEXT, thread_source TEXT, attached_thread_parent_id TEXT, "
                      "title TEXT, name TEXT, preview TEXT, first_user_message TEXT)")
        codex.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
        rows = [
            (ids["root"], rollout("root"), 0, self.old, None, None, None, "root", "", "", ""),
            (ids["child"], rollout("child"), 0, self.old, None, None, None, "child", "", "", ""),
            (ids["shared1"], rollout("shared"), 0, self.old, None, None, None, "shared", "", "", ""),
            (ids["recent"], rollout("recent"), 0, self.recent, None, None, None, "recent", "", "", ""),
            (ids["text"], rollout("text"), 0, self.old, None, None, None, "a subagent task", "", "", ""),
            (ids["archived"], rollout("archived"), 1, self.old, None, None, None, "subagent archived", "", "", ""),
        ]
        codex.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        codex.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (ids["root"], ids["child"]))
        codex.commit(); codex.close()
        self.out = self.root / "items.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_bound_descendant_and_text_pattern_selection(self):
        run_script("Get-CodexT3Related.py", "--t3-database", self.root / "statev2.sqlite",
                   "--codex-database", self.root / "state_5.sqlite", "--output", self.out,
                   "--text-regex", "subagent")
        items = {i["nativeId"]: i for i in json.loads(self.out.read_text(encoding="utf-8"))}
        root = items[self.ids["root"]]
        self.assertEqual((root["threadId"], root["depth"], root["subtree"], root["eligible"]),
                         ("T1", 0, False, True))
        child = items[self.ids["child"]]
        self.assertEqual((child["threadId"], child["depth"], child["subtree"], child["rootNativeId"]),
                         ("T1", 1, True, self.ids["root"]))
        self.assertNotIn(self.ids["shared1"], items)   # shared binding excluded
        self.assertNotIn(self.ids["recent"], items)    # too-new excluded
        self.assertNotIn(self.ids["archived"], items)  # archived excluded
        text = items[self.ids["text"]]
        self.assertEqual((text["match"], text["noBinding"], text["threadId"]), ("text", True, "codex-text-pattern"))


class CodexLeavesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.ids = {k: str(uuid.uuid4()) for k in ("leaf", "parent", "kid", "done")}

        def rollout(name):
            p = self.sessions / f"{name}.jsonl"
            p.write_text("{}\n", encoding="utf-8")
            return str(p)

        codex = sqlite3.connect(self.root / "state_5.sqlite")
        codex.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, archived INT, updated_at INT, "
                      "source TEXT, thread_source TEXT, attached_thread_parent_id TEXT)")
        codex.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
        codex.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?)", [
            (self.ids["leaf"], rollout("leaf"), 0, 0, None, None, None),
            (self.ids["parent"], rollout("parent"), 0, 0, None, None, None),
            (self.ids["kid"], rollout("kid"), 0, 0, None, None, None),
            (self.ids["done"], rollout("done"), 1, 0, None, None, None),
        ])
        codex.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (self.ids["parent"], self.ids["kid"]))
        codex.commit(); codex.close()

        self.manifest = self.root / "bindings.json"
        self.manifest.write_text(json.dumps([
            {"threadId": "T-leaf", "provider": "codex", "nativeDriver": "codex", "nativeId": self.ids["leaf"], "result": "bound"},
            {"threadId": "T-parent", "provider": "codex", "nativeDriver": "codex", "nativeId": self.ids["parent"], "result": "bound"},
            {"threadId": "T-done", "provider": "codex", "nativeDriver": "codex", "nativeId": self.ids["done"], "result": "bound"},
            {"threadId": "T-missing", "provider": "codex", "nativeDriver": "codex", "nativeId": str(uuid.uuid4()), "result": "bound"},
        ]), encoding="utf-8")
        self.out = self.root / "leaves.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_leaf_classification(self):
        run_script("Get-CodexLeaves.py", "--manifest", self.manifest, "--database",
                   self.root / "state_5.sqlite", "--output", self.out)
        rows = {r["threadId"]: r for r in json.loads(self.out.read_text(encoding="utf-8"))}
        self.assertEqual((rows["T-leaf"]["result"], rows["T-leaf"]["eligible"]), ("bound", True))
        self.assertEqual((rows["T-parent"]["result"], rows["T-parent"]["eligible"]), ("has-children", False))
        self.assertEqual(rows["T-done"]["result"], "already-archived")
        self.assertEqual(rows["T-missing"]["result"], "missing")

    def test_include_descendants_emits_child_rows(self):
        run_script("Get-CodexLeaves.py", "--manifest", self.manifest, "--database",
                   self.root / "state_5.sqlite", "--output", self.out, "--include-descendants")
        rows = json.loads(self.out.read_text(encoding="utf-8"))
        kid = [r for r in rows if r["nativeId"] == self.ids["kid"]]
        self.assertEqual(len(kid), 1)
        self.assertEqual((kid[0]["result"], kid[0]["eligible"], kid[0]["subtree"],
                          kid[0]["rootNativeId"], kid[0]["depth"]),
                         ("bound", True, True, self.ids["parent"], 1))


class NativeBindingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        nid_a, nid_s = str(uuid.uuid4()), str(uuid.uuid4())
        con = sqlite3.connect(self.root / "statev2.sqlite")
        con.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                    "(thread_id TEXT, provider TEXT, status TEXT, payload_json TEXT)")
        con.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)", [
            ("T-valid", "codex", "idle", ref_payload(nid_a)),
            ("T-shared-1", "codex", "idle", ref_payload(nid_s)),
            ("T-shared-2", "codex", "idle", ref_payload(nid_s)),
            ("T-from-receipt", "opencode", "idle",
             json.dumps({"nativeThreadRef": {"driver": "opencode", "nativeId": "ses_abc123", "strength": "strong"},
                         "pendingBackgroundTasks": []})),
            ("T-unselected", "codex", "idle", ref_payload(str(uuid.uuid4()))),
        ])
        con.commit(); con.close()
        self.csv_path = self.root / "sel.csv"
        self.csv_path.write_text("threadId\nT-valid\nT-shared-1\nT-missing\n", encoding="utf-8")
        self.receipt = self.root / "receipt.jsonl"
        self.receipt.write_text(json.dumps({"threadId": "T-from-receipt", "result": "archived"}) + "\n"
                                + json.dumps({"threadId": "T-valid", "result": "too-new"}) + "\n", encoding="utf-8")
        self.out = self.root / "bindings.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_selection_receipt_union_and_shared_exclusion(self):
        stdout = run_script("Get-T3NativeBindings.py", "--database", self.root / "statev2.sqlite",
                            "--csv", self.csv_path, "--receipt", self.receipt, "--output", self.out)
        summary = json.loads(stdout)
        self.assertEqual((summary["selected"], summary["bound"], summary["unresolved"]), (4, 2, 2))
        rows = {r["threadId"]: r for r in json.loads(self.out.read_text(encoding="utf-8"))}
        self.assertEqual(rows["T-valid"]["result"], "bound")
        self.assertEqual(rows["T-from-receipt"]["result"], "bound")
        self.assertEqual(rows["T-shared-1"]["result"], "unproven-or-shared")
        self.assertEqual(rows["T-missing"]["result"], "missing-or-multiple-bindings")
        self.assertNotIn("T-unselected", rows)


class ArchivedSelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        con = sqlite3.connect(self.root / "statev2.sqlite")
        con.execute("CREATE TABLE orchestration_v2_projection_threads "
                    "(thread_id TEXT, payload_json TEXT, archived_at TEXT, deleted_at TEXT)")

        def row(tid, relationship, parent, archived=True):
            payload = json.dumps({"lineage": {"relationshipToParent": relationship, "parentThreadId": parent}})
            return (tid, payload, "2026-12-01T00:00:00Z" if archived else None, None)

        con.executemany("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?)", [
            row("child-1", "subagent", "parent-1"),
            row("child-2", "subagent", "parent-1"),
            row("fork-1", "fork", "parent-1"),
            row("live-1", "subagent", "parent-1", archived=False),
            ("no-lineage", json.dumps({"x": 1}), "2026-12-01T00:00:00Z", None),
        ])
        con.commit(); con.close()
        self.exclude = self.root / "exclude.json"
        self.exclude.write_text(json.dumps([{"threadId": "child-2"}]), encoding="utf-8")
        self.out = self.root / "sel.csv"

    def tearDown(self):
        self.tmp.cleanup()

    def test_onlyArchivedSubagentsMinusExclusions(self):
        run_script("Get-ArchivedT3Selection.py", "--database", self.root / "statev2.sqlite",
                   "--exclude-manifest", self.exclude, "--output", self.out)
        with self.out.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["threadId"], r["parentThreadId"]) for r in rows], [("child-1", "parent-1")])


if __name__ == "__main__":
    unittest.main()
