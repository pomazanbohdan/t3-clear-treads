import json
import sqlite3
from contextlib import closing

CHUNK = 500


def _chunks(seq):
    for i in range(0, len(seq), CHUNK):
        yield seq[i:i + CHUNK]


def verify_t3_bindings(database, checks, provider):
    """Batch form of verify_t3_binding: one connection, O(1) queries per chunk.

    checks: iterable of (thread_id, native_id) pairs.
    Returns {(thread_id, native_id): error_message_or_None} with the same
    conditions and messages as verify_t3_binding.
    """
    checks = list(dict.fromkeys(checks))
    errors = {pair: 'Missing or multiple T3 bindings' for pair in checks}
    if not checks:
        return errors
    thread_ids = sorted({tid for tid, _ in checks})
    native_ids = sorted({nid for _, nid in checks})
    rows_by_thread = {}
    owners = {}
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as conn:
        for chunk in _chunks(thread_ids):
            marks = ','.join('?' for _ in chunk)
            for tid, status, payload in conn.execute(
                    'select thread_id, status, payload_json from orchestration_v2_projection_provider_threads'
                    f' where provider=? and thread_id in ({marks})', (provider, *chunk)):
                rows_by_thread.setdefault(tid, []).append((status, payload))
        for chunk in _chunks(native_ids):
            marks = ','.join('?' for _ in chunk)
            for tid, nid in conn.execute(
                    "select distinct thread_id, json_extract(payload_json, '$.nativeThreadRef.nativeId')"
                    " from orchestration_v2_projection_provider_threads"
                    " where json_extract(payload_json, '$.nativeThreadRef.driver')=?"
                    f" and json_extract(payload_json, '$.nativeThreadRef.nativeId') in ({marks})",
                    (provider, *chunk)):
                owners.setdefault(nid, set()).add(tid)
    for tid, nid in checks:
        rows = rows_by_thread.get(tid, [])
        if len(rows) != 1:
            continue
        status, payload = rows[0]
        try:
            obj = json.loads(payload)
        except ValueError as exc:
            errors[(tid, nid)] = str(exc)
            continue
        ref = {'driver': provider, 'nativeId': nid, 'strength': 'strong'}
        if status != 'idle' or obj.get('nativeThreadRef') != ref or obj.get('pendingBackgroundTasks') != []:
            errors[(tid, nid)] = 'T3 binding or provider state changed'
            continue
        if owners.get(nid, set()) != {tid}:
            errors[(tid, nid)] = 'Native session is shared or has unknown ownership'
            continue
        errors[(tid, nid)] = None
    return errors


def verify_t3_binding(database, thread_id, provider, native_id):
    error = verify_t3_bindings(database, [(thread_id, native_id)], provider)[(thread_id, native_id)]
    if error:
        raise RuntimeError(error)
