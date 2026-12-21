#!/usr/bin/env python3
"""Remove archived Codex thread IDs from app-side sidebar catalogs.

`codex archive` updates state_5.sqlite and moves rollout files, but the
Codex desktop app keeps additional catalogs that are not updated:

- session_index.jsonl (legacy session index still read by the app)
- .codex-global-state.json (Electron persisted state: projectless-thread-ids,
  thread-project-*, thread-writable-roots, thread-workspace-root-hints,
  thread-projectless-output-directories, sidebar-project-thread-orders,
  electron-thread-read-state-v1)

Archived IDs left in those catalogs render as ghost rows in the sidebar.
This script deletes only IDs whose threads.archived = 1 in state_5.sqlite.
IDs missing from the threads table are reported but never removed.

Default mode is preview; pass --apply to write. Backups are written next to
each modified file with a UTC timestamp suffix and are never overwritten.
"""
import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

SIDEBAR_STATE_KEYS = [
    'projectless-thread-ids',
    'thread-project-assignments',
    'thread-project-membership-host-ids',
    'thread-writable-roots',
    'thread-workspace-root-hints',
    'thread-projectless-output-directories',
    'sidebar-project-thread-orders',
    'electron-thread-read-state-v1',
]


def utc_stamp():
    return time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())


def backup(path):
    target = path.with_name(path.name + '.bak-' + utc_stamp())
    n = 1
    while target.exists():
        target = path.with_name(path.name + '.bak-' + utc_stamp() + '-' + str(n))
        n += 1
    shutil.copy2(path, target)
    return target


def atomic_write(path, data_bytes):
    tmp = path.with_name(path.name + '.tmp-' + utc_stamp())
    tmp.write_bytes(data_bytes)
    tmp.replace(path)


def load_thread_ids(db_path):
    uri = db_path.resolve().as_uri() + '?mode=ro'
    con = sqlite3.connect(uri, uri=True)
    try:
        all_ids, archived = set(), set()
        for tid, is_archived in con.execute('select id, archived from threads'):
            all_ids.add(tid)
            if is_archived == 1:
                archived.add(tid)
    finally:
        con.close()
    return all_ids, archived


def clean_session_index(path, archived, all_ids, apply):
    result = {'file': str(path), 'status': 'missing'}
    if not path.exists():
        return result
    kept, removed, unknown = [], [], []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            kept.append(line)
            continue
        tid = entry.get('id')
        if tid in archived:
            removed.append(tid)
        elif tid not in all_ids:
            unknown.append(tid)
            kept.append(line)
        else:
            kept.append(line)
    result.update(status='ok', kept=len(kept), removed=len(removed),
                  unknown_not_in_db=len(unknown), removed_ids=sorted(set(removed)))
    if apply and removed:
        try:
            result['backup'] = str(backup(path))
            atomic_write(path, ('\n'.join(kept) + '\n').encode('utf-8'))
            result['status'] = 'cleaned'
        except OSError as e:
            result.update(status='error', error=str(e))
    elif apply:
        result['status'] = 'unchanged'
    return result


def scrub(node, archived, removed):
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k in archived:
                removed.append(k)
                continue
            out[k] = scrub(v, archived, removed)
        return out
    if isinstance(node, list):
        out = []
        for item in node:
            if isinstance(item, str) and item in archived:
                removed.append(item)
                continue
            out.append(scrub(item, archived, removed))
        return out
    return node


def clean_global_state(path, archived, apply):
    result = {'file': str(path), 'status': 'missing'}
    if not path.exists():
        return result
    raw = path.read_bytes()
    try:
        text = raw.decode('utf-8')
        state = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        result.update(status='error', error=str(e))
        return result
    removed = []
    per_key = {}
    for key in SIDEBAR_STATE_KEYS:
        if key in state:
            before = len(removed)
            state[key] = scrub(state[key], archived, removed)
            per_key[key] = len(removed) - before
    result.update(status='ok', removed_total=len(removed), removed_ids=sorted(set(removed)),
                  per_key=per_key)
    if apply and removed:
        compact = '\n' not in text.strip()[:200]
        payload = json.dumps(state, ensure_ascii=False,
                             separators=(',', ':') if compact else None,
                             indent=None if compact else 2)
        try:
            result['backup'] = str(backup(path))
            atomic_write(path, payload.encode('utf-8'))
            result['status'] = 'cleaned'
        except OSError as e:
            result.update(status='error', error=str(e))
    elif apply:
        result['status'] = 'unchanged'
    return result


def verify(archived, index_path, state_path):
    # Reuse the sets already loaded by main(); the DB does not change during
    # a sidebar run, so reloading it here only repeated both table scans.
    check = {'archived_total': len(archived), 'remaining': {}}
    if index_path.exists():
        ids = set()
        for line in index_path.read_text(encoding='utf-8', errors='replace').splitlines():
            if line.strip():
                try:
                    ids.add(json.loads(line).get('id'))
                except json.JSONDecodeError:
                    pass
        check['remaining']['session_index'] = len(ids & archived)
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding='utf-8'))
        remaining = []

        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in archived:
                        remaining.append(k)
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    if isinstance(item, str) and item in archived:
                        remaining.append(item)
                    walk(item)

        for key in SIDEBAR_STATE_KEYS:
            if key in state:
                walk(state[key])
        check['remaining']['global_state'] = len(remaining)
    return check


def catalog_report(home, archived, all_ids):
    """Read-only report on Desktop sidebar catalogs in sqlite/*.db.

    `codex archive`/`delete` via CLI never reconciles these catalogs
    (upstream #53175): rows for archived/deleted threads stay listed until
    a full reconciliation runs, which only happens when
    last_full_reconciled_at IS NULL. This reports overlap with state_5;
    it never writes.
    """
    out = {}
    for name in ("codex.db", "codex-dev.db"):
        path = home / "sqlite" / name
        entry = {"file": str(path), "status": "missing"}
        if path.exists():
            try:
                con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
                    if "local_thread_catalog" in tables:
                        ids = {r[0] for r in con.execute("select thread_id from local_thread_catalog")}
                        entry.update(status="ok", rows=len(ids),
                                     archived_overlap=len(ids & archived),
                                     unknown_not_in_state=len(ids - all_ids))
                    else:
                        entry.update(status="no-catalog-table")
                    if "local_thread_catalog_sync_state" in tables:
                        entry["sync_state"] = [
                            {"host_id": r[0], "last_full_reconciled_at": r[1]}
                            for r in con.execute(
                                "select host_id, last_full_reconciled_at from local_thread_catalog_sync_state")]
                finally:
                    con.close()
            except sqlite3.Error as e:
                entry.update(status="error", error=str(e))
        out[name] = entry
    return out


def catalog_reset(home):
    """Reset last_full_reconciled_at=NULL in Desktop catalog DBs (unofficial).

    Forces a full catalog reconciliation on next Desktop start (#53175
    workaround). Backs up each DB first via the sqlite backup API to a
    never-overwritten `.bak-<stamp>-catalogreset` file. Caller must ensure
    the Codex desktop app is fully closed; this function does not check.
    """
    results = {}
    for name in ("codex.db", "codex-dev.db"):
        path = home / "sqlite" / name
        entry = {"file": str(path), "status": "missing"}
        if path.exists():
            try:
                src = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    tables = {r[0] for r in src.execute("select name from sqlite_master where type='table'")}
                    if "local_thread_catalog_sync_state" not in tables:
                        entry.update(status="no-sync-table")
                        results[name] = entry
                        continue
                    backup_path = path.with_name(path.name + ".bak-" + utc_stamp() + "-catalogreset")
                    n = 1
                    while backup_path.exists():
                        backup_path = path.with_name(path.name + ".bak-" + utc_stamp() + f"-catalogreset-{n}")
                        n += 1
                    dst = sqlite3.connect(str(backup_path))
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                finally:
                    src.close()
                con = sqlite3.connect(str(path), timeout=10)
                try:
                    cur = con.execute(
                        "UPDATE local_thread_catalog_sync_state SET last_full_reconciled_at = NULL "
                        "WHERE last_full_reconciled_at IS NOT NULL")
                    con.commit()
                    entry.update(status="reset", rows_updated=cur.rowcount, backup=str(backup_path))
                finally:
                    con.close()
            except sqlite3.Error as e:
                entry.update(status="error", error=str(e))
        results[name] = entry
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--codex-home', default=str(Path.home() / '.codex'))
    ap.add_argument('--database', help='state_5.sqlite path (default <codex-home>/state_5.sqlite)')
    ap.add_argument('--apply', action='store_true', help='write changes (default preview)')
    ap.add_argument('--catalog-reset', action='store_true',
                    help='with --apply: also reset Desktop catalog sync state in sqlite/codex*.db '
                         '(unofficial #53175 workaround; Codex desktop app must be fully closed)')
    ap.add_argument('--receipt', help='write JSON receipt to this new path')
    args = ap.parse_args()

    home = Path(args.codex_home)
    db = Path(args.database) if args.database else home / 'state_5.sqlite'
    index = home / 'session_index.jsonl'
    state = home / '.codex-global-state.json'
    if not db.exists():
        print(json.dumps({'status': 'error', 'error': f'missing database {db}'}))
        return 2

    all_ids, archived = load_thread_ids(db)
    receipt = {
        'status': 'preview' if not args.apply else 'applied',
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'database': str(db),
        'threads_total': len(all_ids),
        'archived_total': len(archived),
        'session_index': clean_session_index(index, archived, all_ids, args.apply),
        'global_state': clean_global_state(state, archived, args.apply),
        'desktop_catalog': catalog_report(home, archived, all_ids),
    }
    if args.catalog_reset and not args.apply:
        print('--catalog-reset ignored without --apply (preview is read-only)', file=sys.stderr)
    if args.apply and args.catalog_reset:
        print('resetting Desktop catalog sync state; Codex desktop app must be fully closed', file=sys.stderr)
        receipt['desktop_catalog_reset'] = catalog_reset(home)
        receipt['desktop_catalog_after_reset'] = catalog_report(home, archived, all_ids)
    if args.apply:
        receipt['verify'] = verify(archived, index, state)
    text = json.dumps(receipt, ensure_ascii=False, indent=2)
    print(text)
    if args.receipt:
        rp = Path(args.receipt)
        if rp.exists():
            print(f'receipt exists, not overwriting: {rp}', file=sys.stderr)
            return 3
        rp.write_text(text + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
