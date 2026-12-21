import base64
import concurrent.futures
import json
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from native_binding import verify_t3_bindings

items = json.loads(base64.b64decode(sys.argv[1], validate=True))
t3db, receipt, native_db = Path(sys.argv[2]).resolve(), Path(sys.argv[3]), Path(sys.argv[4]).resolve()
mode = sys.argv[5] if len(sys.argv) > 5 else 'preview'
if mode not in ('preview', 'apply'): raise SystemExit('Invalid mode')
if not isinstance(items, list) or not 1 <= len(items) <= 20: raise SystemExit('Invalid batch')
codex_home = native_db.parent
MIN_AGE_SECONDS = 3 * 3600

_NORM_CACHE = {}
def normalized_path(value):
    key = str(value)
    hit = _NORM_CACHE.get(key)
    if hit is not None: return hit
    if key.startswith('\\\\?\\UNC\\'):
        key = '\\\\' + key[8:]
    elif key.startswith('\\\\?\\'):
        key = key[4:]
    result = Path(key).resolve()
    _NORM_CACHE[str(value)] = result
    return result

_ROOTS = {}
def _root(archived):
    # classify() runs per item; the two roots never change during a batch.
    if archived not in _ROOTS:
        _ROOTS[archived] = normalized_path(codex_home / ('archived_sessions' if archived else 'sessions'))
    return _ROOTS[archived]

def classify(row, require_file=True):
    if not row or row[1] not in (0, 1): return None
    path = normalized_path(row[0])
    if require_file and not path.is_file(): return None
    if not path.is_relative_to(_root(row[1])): return None
    return bool(row[1])

_META_LOCAL = threading.local()
def metadata(sid, require_file=True):
    # Thread-local read-only connection: post-archive verification runs on
    # pool threads after every successful archive; reopening per item was
    # pure overhead (PK lookup on an unchanged DB file within the batch).
    conn = getattr(_META_LOCAL, 'conn', None)
    if conn is None:
        conn = sqlite3.connect(native_db.as_uri() + '?mode=ro', uri=True)
        _META_LOCAL.conn = conn
    row = conn.execute('select rollout_path, archived from threads where id=?', (sid,)).fetchone()
    return classify(row, require_file)

def prefetch(ids):
    if not ids: return {}
    marks = ','.join('?' for _ in ids)
    out = {}
    with closing(sqlite3.connect(native_db.as_uri() + '?mode=ro', uri=True)) as c:
        for sid, path, archived, updated_at, created_at in c.execute(
                'select id, rollout_path, archived, updated_at, created_at from threads where id in (' + marks + ')', tuple(ids)):
            stamps = [v for v in (updated_at, created_at) if isinstance(v, (int, float))]
            out[sid] = {'row': (path, archived), 'activity': max(stamps) if stamps else None}
    return out

prefetched = prefetch([item['nativeId'] for item in items])

# Batch binding check: one snapshot for the whole batch instead of a fresh
# connection + owners scan per item. Codex archival cannot change T3
# bindings, so the batch-start snapshot is equivalent for other items.
binding_errors = verify_t3_bindings(
    t3db,
    [(item['threadId'], item.get('rootNativeId') or item['nativeId'])
     for item in items if item.get('eligible') is True and not item.get('noBinding')],
    'codex')

def archive(item):
    sid, tid = item['nativeId'], item['threadId']
    root_native = item.get('rootNativeId') or sid
    extra = {'rootNativeId': root_native, 'depth': item.get('depth'), 'subtree': bool(item.get('subtree'))}
    if item.get('eligible') is not True: return {'threadId':tid,'nativeId':sid,'result':'t3-active-or-unknown',**extra}
    try:
        if str(uuid.UUID(sid)) != sid.lower(): raise RuntimeError('Invalid native ID')
        if not item.get('noBinding'):
            error = binding_errors.get((tid, root_native), 'Missing or multiple T3 bindings')
            if error: raise RuntimeError(error)
        allow_missing = bool(item.get('noBinding'))
        info = prefetched.get(sid)
        before = classify(info['row'], require_file=not allow_missing) if info else None
        if before is None: return {'threadId':tid,'nativeId':sid,'result':'missing-or-invalid',**extra}
        if before: return {'threadId':tid,'nativeId':sid,'result':'already-archived',**extra}
        activity = info['activity']
        if activity is None or time.time() - activity < MIN_AGE_SECONDS: return {'threadId':tid,'nativeId':sid,'result':'too-new',**extra}
        if mode == 'preview': return {'threadId':tid,'nativeId':sid,'result':'would-archive',**extra}
        proc = subprocess.run(['codex.exe','archive',sid],capture_output=True,text=True,timeout=30)
        if proc.returncode != 0: raise RuntimeError('codex archive failed: ' + str(proc.returncode) + '; ' + (proc.stderr or proc.stdout).strip()[:1000])
        if metadata(sid, require_file=not allow_missing) is not True: raise RuntimeError('Archive verification failed')
        return {'threadId':tid,'nativeId':sid,'result':'archived',**extra}
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        return {'threadId':tid,'nativeId':sid,'result':'error','detail':str(exc),**extra}

with receipt.open('x', encoding='utf-8') as out:
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(items), 3)) as pool:
        futures = [pool.submit(archive, item) for item in items]
        for future in concurrent.futures.as_completed(futures):
            row = future.result()
            out.write(json.dumps(row, ensure_ascii=True) + '\n'); out.flush(); results.append(row)
    counts = {key:sum(row['result'] == key for row in results) for key in {row['result'] for row in results}}
    print(json.dumps({'count':len(results),'counts':counts}))
    if any(row['result'] == 'error' for row in results): sys.exit(1)
