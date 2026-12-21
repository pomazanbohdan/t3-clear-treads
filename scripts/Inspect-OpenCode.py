import argparse
import concurrent.futures
import csv
import json
import re
import subprocess
from collections import Counter
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--manifest', required=True)
parser.add_argument('--csv', required=True)
parser.add_argument('--output', required=True)
args = parser.parse_args()
with open(args.csv, encoding='utf-8-sig', newline='') as f:
    selected = {row['threadId'] for row in csv.DictReader(f)}
manifest = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
rows = [r for r in manifest if r.get('threadId') in selected and r.get('provider') == 'opencode']
if not rows: raise SystemExit('No OpenCode targets')

def inspect(row):
    tid, sid = row['threadId'], row.get('nativeId')
    if row.get('result') != 'bound' or not isinstance(sid, str) or not re.fullmatch(r'ses_[A-Za-z0-9]+', sid):
        return {'threadId': tid, 'result': 'unresolved-binding'}
    try:
        proc = subprocess.run(['opencode.exe', 'api', 'session.get', '--param', 'sessionID=' + sid], capture_output=True, text=True, timeout=30)
        if proc.returncode: return {'threadId': tid, 'nativeId': sid, 'result': 'query-failed'}
        data = json.loads(proc.stdout)['data']
        if data.get('id') != sid: return {'threadId': tid, 'nativeId': sid, 'result': 'identity-mismatch'}
        times = data.get('time')
        if not isinstance(times, dict) or 'created' not in times or 'updated' not in times:
            return {'threadId': tid, 'nativeId': sid, 'result': 'query-failed'}
        return {'threadId': tid, 'nativeId': sid, 'result': 'archived' if times.get('archived') else 'unarchived'}
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return {'threadId': tid, 'nativeId': sid, 'result': 'query-failed'}

with Path(args.output).open('x', encoding='utf-8') as out:
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(inspect, rows))
    json.dump(results, out, ensure_ascii=True, indent=2)
print(json.dumps({'selected': len(results), 'results': Counter(r['result'] for r in results)}))
