#!/usr/bin/env python3
"""Selectively quarantine Pi native session files for bound T3 threads.

Pi has no archive command and no retention setting (see usage.md Pi
subsection): a session exists iff its .jsonl is in the sessions tree.
This worker emulates archiving reversibly for Pi threads already archived
in T3: it MOVES the bound session file out of the tree into a quarantine
directory (preserving its bucket-relative path, never overwriting) and
records every outcome in a JSONL receipt. Move back (or /import) restores.

Inputs are a Get-T3NativeBindings/Prepare-Native bindings manifest; only
rows with provider == --provider (default pi) and result == bound are
candidates. For Pi, nativeId is usually the full session file path; a bare
session id is also accepted (matched by filename suffix, must be unique).

Safety gates, in order: strong-unique T3 binding re-verified in one batch
(native_binding.verify_t3_bindings); process scope on apply (any running
pi-coding-agent process aborts all moves as 'process-scope'); resolved path
must stay inside the sessions tree; file mtime at least --min-age-hours old.

usage: Archive-Pi.py <bindings.json> <receipt.jsonl> <statev2.sqlite> [preview|apply]
       [--sessions-dir DIR] [--quarantine-dir DIR] [--provider pi] [--min-age-hours 3]
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from native_binding import verify_t3_bindings

MIN_AGE_SECONDS = 3 * 3600


def pi_process_count():
    query = ("Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine "
             "| ConvertTo-Json -Compress")
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command", query],
                          capture_output=True, text=True, timeout=30)
    if proc.returncode or not proc.stdout.strip():
        return None  # unknown scope: caller treats None as busy on apply
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    rows = data if isinstance(data, list) else [data]
    hits = 0
    for row in rows:
        cmd = row.get("CommandLine") or ""
        if "Get-CimInstance" in cmd:
            continue  # this query process matches its own pattern text
        name = (row.get("Name") or "").lower()
        if "pi-coding-agent" in cmd or name in ("pi.exe", "pi.cmd"):
            hits += 1
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bindings")
    ap.add_argument("receipt")
    ap.add_argument("database")
    ap.add_argument("mode", nargs="?", default="preview", choices=("preview", "apply"))
    ap.add_argument("--sessions-dir", default=str(Path.home() / ".pi" / "agent" / "sessions"))
    ap.add_argument("--quarantine-dir", default=None,
                    help="default: <receipt parent>/pi-quarantine")
    ap.add_argument("--provider", default="pi")
    ap.add_argument("--min-age-hours", type=float, default=3.0)
    args = ap.parse_args()

    bindings = json.loads(Path(args.bindings).read_text(encoding="utf-8"))
    if not isinstance(bindings, list):
        raise SystemExit("bindings must be a JSON list")
    candidates = [r for r in bindings
                  if r.get("provider") == args.provider and r.get("result") == "bound" and r.get("nativeId")]
    sessions_root = Path(args.sessions_dir).resolve()
    quarantine_root = Path(args.quarantine_dir).resolve() if args.quarantine_dir \
        else Path(args.receipt).resolve().parent / "pi-quarantine"
    min_age = args.min_age_hours * 3600
    db_path = Path(args.database).resolve()

    binding_errors = verify_t3_bindings(
        db_path, [(r["threadId"], r["nativeId"]) for r in candidates], args.provider) if candidates else {}

    # Filename-suffix index for bare-id nativeIds.
    suffix_index = {}
    if sessions_root.is_dir():
        for f in sessions_root.rglob("*.jsonl"):
            suffix_index.setdefault(f.name, []).append(f)

    def resolve_target(native_id):
        """Return (path_or_None, ambiguous_bool)."""
        p = Path(native_id)
        if p.is_absolute():
            return p, False
        matches = [f for name, files in suffix_index.items()
                   if name.endswith("_" + native_id + ".jsonl") for f in files]
        if len(matches) == 1:
            return matches[0], False
        return None, len(matches) > 1

    def quarantine_path_for(target):
        try:
            rel = target.resolve().relative_to(sessions_root)
        except ValueError:
            return None
        return quarantine_root / rel

    busy = None
    if args.mode == "apply":
        busy = pi_process_count()

    receipt_path = Path(args.receipt)
    counts = {}
    with receipt_path.open("x", encoding="utf-8") as out:
        for row in candidates:
            tid, nid = row["threadId"], row["nativeId"]
            extra = {"threadId": tid, "nativeId": nid}
            error = binding_errors.get((tid, nid), "Missing or multiple T3 bindings")
            if error:
                result = {"result": "error", "detail": error, **extra}
            elif args.mode == "apply" and busy != 0:
                detail = "pi process scope unknown" if busy is None else f"{busy} pi process(es) running"
                result = {"result": "process-scope", "detail": detail, **extra}
            else:
                target, ambiguous = resolve_target(nid)
                if ambiguous:
                    result = {"result": "ambiguous", **extra}
                elif target is None:
                    result = {"result": "missing", **extra}
                else:
                    qpath = quarantine_path_for(target)
                    if qpath is None:
                        result = {"result": "outside-sessions", **extra}
                    elif not target.is_file():
                        result = {"result": "already-quarantined" if qpath.is_file() else "missing",
                                  "quarantinePath": str(qpath), **extra}
                    elif time.time() - target.stat().st_mtime < min_age:
                        result = {"result": "too-new", "file": str(target), **extra}
                    elif args.mode == "preview":
                        result = {"result": "would-quarantine", "file": str(target),
                                  "quarantinePath": str(qpath), **extra}
                    elif qpath.exists():
                        result = {"result": "quarantine-exists", "quarantinePath": str(qpath), **extra}
                    else:
                        try:
                            qpath.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(target), str(qpath))
                            ok = qpath.is_file() and not target.exists()
                            result = {"result": "quarantined" if ok else "error",
                                      "file": str(target), "quarantinePath": str(qpath), **extra}
                            if not ok:
                                result["detail"] = "move verification failed"
                        except OSError as e:
                            result = {"result": "error", "detail": str(e), **extra}
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            out.flush()
            counts[result["result"]] = counts.get(result["result"], 0) + 1
    print(json.dumps({"mode": args.mode, "candidates": len(candidates), "counts": counts,
                      "quarantineDir": str(quarantine_root)}))
    return 1 if counts.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
