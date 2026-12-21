import argparse
import csv
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--database', required=True)
parser.add_argument('--csv', action='append', default=[])
parser.add_argument('--receipt', action='append', default=[])
parser.add_argument('--output', required=True)
args = parser.parse_args()
selected = set()
for path in args.csv:
    with open(path, encoding='utf-8-sig', newline='') as f:
        selected.update(r['threadId'] for r in csv.DictReader(f))
for path in args.receipt:
    file = Path(path)
    content = file.read_text(encoding='utf-8-sig')
    if not content.strip():
        raise SystemExit('Empty receipt: ' + str(file))
    rows = [json.loads(line) for line in content.splitlines() if line.strip()] if file.suffix == '.jsonl' else json.loads(content)
    if not isinstance(rows, list):
        raise SystemExit('Invalid receipt: ' + str(file))
    for row in rows:
        if row.get('result') in ('archived', 'already-archived'):
            if not row.get('threadId'):
                raise SystemExit('Receipt entry lacks thread ID: ' + str(file))
            selected.add(row['threadId'])
if not selected:
    with Path(args.output).open('x', encoding='utf-8') as output:
        json.dump([], output)
    print(json.dumps({'selected': 0, 'bound': 0, 'unresolved': 0}))
    raise SystemExit(0)
db = Path(args.database).resolve()
owners, records = defaultdict(set), defaultdict(list)
with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as c:
    # Pass 1: parse payloads only for selected threads (chunked IN), instead
    # of json.loads on every provider_thread row in the DB.
    ordered = sorted(selected)
    for start in range(0, len(ordered), 500):
        chunk = ordered[start:start + 500]
        marks = ','.join('?' for _ in chunk)
        for tid, provider, status, raw in c.execute(
                f'select thread_id, provider, status, payload_json from orchestration_v2_projection_provider_threads where thread_id in ({marks})', chunk):
            obj = json.loads(raw)
            ref = obj.get('nativeThreadRef') or {}
            records[tid].append((provider, status, ref))
    # Pass 2: owners only for the (driver, nativeId) keys the selection
    # actually references, filtered in SQL via json_extract.
    needed = defaultdict(set)
    for entries in records.values():
        for _, _, ref in entries:
            if ref.get('driver') and ref.get('nativeId'):
                needed[ref['driver']].add(ref['nativeId'])
    for driver, native_ids in needed.items():
        ids = sorted(native_ids)
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ','.join('?' for _ in chunk)
            for tid, nid in c.execute(
                    "select thread_id, json_extract(payload_json, '$.nativeThreadRef.nativeId') "
                    "from orchestration_v2_projection_provider_threads "
                    "where json_extract(payload_json, '$.nativeThreadRef.driver')=? "
                    f"and json_extract(payload_json, '$.nativeThreadRef.nativeId') in ({marks})",
                    (driver, *chunk)):
                owners[(driver, nid)].add(tid)
out = []
for tid in sorted(selected):
    entries = records.get(tid, [])
    if len(entries) != 1:
        out.append({'threadId': tid, 'result': 'missing-or-multiple-bindings'})
        continue
    provider, status, ref = entries[0]
    key = (ref.get('driver'), ref.get('nativeId'))
    if ref.get('strength') != 'strong' or not all(key) or len(owners[key]) != 1:
        out.append({'threadId': tid, 'provider': provider, 'result': 'unproven-or-shared'})
        continue
    out.append({'threadId': tid, 'provider': provider, 'nativeDriver': key[0], 'nativeId': key[1], 'projectionStatus': status, 'result': 'bound'})
with Path(args.output).open('x', encoding='utf-8') as output:
    json.dump(out, output, ensure_ascii=True, indent=2)
print(json.dumps({'selected': len(selected), 'bound': sum(r['result'] == 'bound' for r in out), 'unresolved': sum(r['result'] != 'bound' for r in out)}))
