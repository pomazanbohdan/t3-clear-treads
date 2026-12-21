import collections
import glob
import json
import sys
from pathlib import Path

paths = {Path(name) for pattern in sys.argv[1:] for name in glob.glob(pattern)}
if not paths: raise SystemExit('No receipts matched')
records = {}
empty = []
for path in sorted(paths, key=lambda p: (p.stat().st_mtime_ns, str(p))):
    content = path.read_text(encoding='utf-8-sig')
    if not content.strip():
        empty.append(str(path))
        continue
    rows = [json.loads(line) for line in content.splitlines() if line.strip()] if path.suffix == '.jsonl' else json.loads(content)
    for row in rows:
        key = row.get('nativeId') or row.get('threadId')
        if key: records[key] = row.get('result')
print(json.dumps({'files': len(paths), 'unique': len(records), 'results': collections.Counter(records.values()), 'emptyReceipts': empty}))
