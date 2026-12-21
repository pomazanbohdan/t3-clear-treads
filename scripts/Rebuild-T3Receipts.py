#!/usr/bin/env python3
"""Rebuild T3 archive receipts + selection CSV from statev2 after a direct-tools run.

Use when step 1 was executed through Code Mode T3 tools (no filesystem access
inside the executor), so per-batch receipt lines could not be written at
archive time. Deterministically reconstructs them from the DB: subagent
children with archived_at >= --window-start (taken BEFORE the first batch,
not at capture return), ordered by archived_at, thread_id.

Safety: --expected-count (when given) is asserted against the DB window
BEFORE anything is written; every output path is preflight-checked and
written with open('x') — existing files abort the run untouched.

usage: Rebuild-T3Receipts.py --database <statev2.sqlite> --workdir <dir>
       --date <YYYYMMDD> --window-start <ISO8601 UTC> [--expected-count N]
       [--batch-size 100]
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--database", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--date", required=True, help="receipt date YYYYMMDD")
    ap.add_argument("--window-start", required=True,
                    help="ISO8601 UTC start of the archive window (before first batch)")
    ap.add_argument("--expected-count", type=int, default=None,
                    help="abort unless the DB window contains exactly this many subagent archives")
    ap.add_argument("--batch-size", type=int, default=100)
    ap.add_argument("--receipt-prefix", default=None,
                    help="default t3-<date>; use a distinct prefix (e.g. t3-<date>b) for a second same-day run")
    args = ap.parse_args()
    prefix = args.receipt_prefix or f"t3-{args.date}"
    if not prefix or not all(ch.isalnum() or ch in "_.-" for ch in prefix):
        ap.error("--receipt-prefix may only contain letters, digits, '_', '.', '-'")
    if not (len(args.date) == 8 and args.date.isdigit()):
        ap.error("--date must be YYYYMMDD")
    if "T" not in args.window_start:
        ap.error("--window-start must be a full ISO8601 datetime (window start is taken before the first batch)")
    if args.batch_size < 1:
        ap.error("--batch-size must be >= 1")

    work = Path(args.workdir)
    con = sqlite3.connect(Path(args.database).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select thread_id, archived_at from orchestration_v2_projection_threads "
            "where archived_at >= ? and deleted_at is null "
            "and json_extract(payload_json,'$.lineage.relationshipToParent')='subagent' "
            "order by archived_at, thread_id", (args.window_start,)).fetchall()
    finally:
        con.close()

    if args.expected_count is not None and len(rows) != args.expected_count:
        print(json.dumps({"error": "window count mismatch",
                          "expected": args.expected_count, "found": len(rows)}))
        return 1

    stamp = "".join(ch for ch in args.window_start if ch.isdigit())[:14]
    receipt_paths = [work / f"{prefix}-{i // args.batch_size:04d}.jsonl"
                     for i in range(0, len(rows), args.batch_size)] or \
                    [work / f"{prefix}-0000.jsonl"]
    selection_path = work / f"selection-{args.date}-{stamp}.csv"
    meta_path = work / f"selection-meta-{args.date}-{stamp}.json"
    collisions = [str(p) for p in [*receipt_paths, selection_path, meta_path] if p.exists()]
    if collisions:
        print(json.dumps({"error": "refusing to overwrite existing outputs", "collisions": collisions}))
        return 1

    written = []
    for i in range(0, len(rows), args.batch_size):
        path = receipt_paths[i // args.batch_size]
        with path.open("x", encoding="utf-8") as fh:
            for tid, _ in rows[i:i + args.batch_size]:
                fh.write(json.dumps({"threadId": tid, "result": "archived"}) + "\n")
        written.append(path.name)
    if not rows:
        # Match the batch-driver convention of an (empty) reserved receipt is
        # intentionally NOT done: an empty window writes no receipt files.
        pass
    with selection_path.open("x", encoding="utf-8", newline="") as fh:
        fh.write("threadId\n" + "".join(f'"{tid}"\n' for tid, _ in rows))
    with meta_path.open("x", encoding="utf-8") as fh:
        json.dump({"capturedAt": args.window_start, "selected": len(rows),
                   "window": f"archived_at >= {args.window_start}, subagent lineage, deleted excluded",
                   "reconstructedFrom": "statev2 archived_at window",
                   "batches": len(written)}, fh, indent=2)
        fh.write("\n")
    print(json.dumps({"selected": len(rows), "receipts": written,
                      "selection": selection_path.name, "meta": meta_path.name}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
