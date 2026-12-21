import base64
import concurrent.futures
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from native_binding import verify_t3_bindings

items = json.loads(base64.b64decode(sys.argv[1], validate=True))
db_path, receipt = Path(sys.argv[2]).resolve(), Path(sys.argv[3])
mode = sys.argv[5] if len(sys.argv) > 5 else 'preview'
if mode not in ('preview', 'apply'): raise SystemExit('Invalid mode')
if not isinstance(items, list) or not 1 <= len(items) <= 20:
    raise SystemExit('Invalid batch')
MIN_AGE_MS = 3 * 3600 * 1000

def call(*args):
    result = subprocess.run(['opencode.exe', 'api', *args], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('OpenCode API failed: ' + str(result.returncode))
    return json.loads(result.stdout) if result.stdout.strip() else None

def check_process_scope():
    if sys.platform != 'win32':
        raise RuntimeError('Cannot verify OpenCode process scope on this platform')
    query = "Get-CimInstance Win32_Process -Filter \"Name='opencode.exe'\" | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress"
    proc = subprocess.run(['powershell.exe', '-NoProfile', '-Command', query], capture_output=True, text=True, timeout=15)
    if proc.returncode or not proc.stdout.strip():
        raise RuntimeError('Cannot enumerate OpenCode processes')
    data = json.loads(proc.stdout)
    rows = data if isinstance(data, list) else [data]
    ids = {row['ProcessId'] for row in rows}
    roots = {row['ProcessId'] for row in rows if row['ParentProcessId'] not in ids}
    if len(roots) != 1:
        raise RuntimeError('OpenCode process scope is ambiguous')

def archive(item, active):
    sid, tid = item['nativeId'], item['threadId']
    if item.get('eligible') is not True:
        return {'threadId': tid, 'nativeId': sid, 'result': 't3-active-or-unknown'}
    try:
        if not re.fullmatch(r'ses_[A-Za-z0-9]+', sid): raise RuntimeError('Invalid native ID')
        error = binding_errors.get((tid, sid), 'Missing or multiple T3 bindings')
        if error: raise RuntimeError(error)
        if sid in active: return {'threadId': tid, 'nativeId': sid, 'result': 'active'}
        data = call('session.get', '--param', 'sessionID=' + sid)['data']
        if data.get('id') != sid: raise RuntimeError('Session ID mismatch')
        times = data.get('time') or {}
        if times.get('archived'): return {'threadId': tid, 'nativeId': sid, 'result': 'already-archived'}
        if times.get('busy') and (not times.get('idle') or times['busy'] > times['idle']):
            return {'threadId': tid, 'nativeId': sid, 'result': 'active-or-unknown'}
        stamps = [v for v in (times.get('updated'), times.get('created')) if isinstance(v, (int, float))]
        if not stamps or time.time() * 1000 - max(stamps) < MIN_AGE_MS:
            return {'threadId': tid, 'nativeId': sid, 'result': 'too-new'}
        if mode == 'preview': return {'threadId': tid, 'nativeId': sid, 'result': 'would-archive'}
        call('session.update', '--param', 'sessionID=' + sid, '--data', json.dumps({'archived': True}))
        verified = call('session.get', '--param', 'sessionID=' + sid)['data']
        if verified.get('id') != sid or not (verified.get('time') or {}).get('archived'):
            raise RuntimeError('Archive verification failed')
        return {'threadId': tid, 'nativeId': sid, 'result': 'archived', 'archivedAt': verified['time']['archived']}
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        return {'threadId': tid, 'nativeId': sid, 'result': 'error', 'detail': str(exc)}

with receipt.open('x', encoding='utf-8') as out:
    if mode == 'apply':
        try:
            check_process_scope()
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
            for item in items:
                out.write(json.dumps({'threadId': item['threadId'], 'nativeId': item['nativeId'], 'result': 'error', 'detail': str(exc)}, ensure_ascii=True) + '\n')
            out.flush()
            print(json.dumps({'count': len(items), 'counts': {'error': len(items)}}))
            sys.exit(1)
    active = call('session.active')
    if not isinstance(active, dict) or not isinstance(active.get('data'), dict):
        raise RuntimeError('Invalid active sessions response')
    # Batch binding snapshot (see Archive-Codex.py): one check for the batch
    # instead of a fresh connection + owners scan per item.
    binding_errors = verify_t3_bindings(
        db_path,
        [(item['threadId'], item['nativeId']) for item in items if item.get('eligible') is True],
        'opencode')
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(items), 5)) as pool:
        futures = [pool.submit(archive, item, active['data']) for item in items]
        for future in concurrent.futures.as_completed(futures):
            row = future.result()
            out.write(json.dumps(row, ensure_ascii=True) + '\n')
            out.flush()
            results.append(row)
    counts = {key: sum(row['result'] == key for row in results) for key in {row['result'] for row in results}}
    print(json.dumps({'count': len(results), 'counts': counts}))
    if any(row['result'] == 'error' for row in results): sys.exit(1)
