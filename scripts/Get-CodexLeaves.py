import argparse
import collections
import json
import sqlite3
import time
from pathlib import Path
from thread_parents import parent_ids

p = argparse.ArgumentParser()
p.add_argument('--manifest', required=True)
p.add_argument('--database', required=True)
p.add_argument('--output', required=True)
p.add_argument('--avoid-receipt', action='append', default=[])
p.add_argument('--include-descendants', action='store_true')
a = p.parse_args()
rows = json.loads(Path(a.manifest).read_text(encoding='utf-8'))
targets = [r for r in rows if r.get('provider') == 'codex' and r.get('nativeDriver') == 'codex' and r.get('result') == 'bound']
avoid = set()
for receipt in a.avoid_receipt:
    path = Path(receipt)
    content = path.read_text(encoding='utf-8-sig')
    if not content.strip(): raise SystemExit('Empty receipt: ' + str(path))
    entries = [json.loads(line) for line in content.splitlines() if line.strip()] if path.suffix == '.jsonl' else json.loads(content)
    if not isinstance(entries, list): raise SystemExit('Invalid receipt: ' + str(path))
    for entry in entries:
        if entry.get('result') == 'error':
            if not entry.get('nativeId'): raise SystemExit('Error receipt lacks native ID: ' + str(path))
            avoid.add(entry['nativeId'])
db = Path(a.database).resolve()
counts = collections.Counter()
out = []

with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as c:
    c.execute('BEGIN')
    ids = list(dict.fromkeys(r['nativeId'] for r in targets))
    target_ids = set(ids)
    native_rows = {}
    parents = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        placeholders = ','.join('?' for _ in chunk)
        for ident, path, archived in c.execute('select id, rollout_path, archived from threads where id in (' + placeholders + ')', chunk):
            native_rows[ident] = (path, archived)
        parents.update(row[0] for row in c.execute('select distinct parent_thread_id from thread_spawn_edges where parent_thread_id in (' + placeholders + ')', chunk))
    children = collections.defaultdict(set)
    all_threads = {}
    if a.include_descendants:
        for ident, path, archived, updated_at, source, thread_source, attached in c.execute('select id, rollout_path, archived, updated_at, source, thread_source, attached_thread_parent_id from threads'):
            all_threads[ident] = (path, archived, updated_at, source, thread_source, attached)
        edge_parents = collections.defaultdict(set)
        for parent, child in c.execute('select parent_thread_id, child_thread_id from thread_spawn_edges'):
            edge_parents[child].add(parent)
        for ident, (_, _, _, source, thread_source, attached) in all_threads.items():
            cands = set(edge_parents.get(ident, ())) | parent_ids(source) | parent_ids(thread_source)
            if attached: cands.add(attached)
            for parent in cands:
                if parent and parent != ident:
                    children[parent].add(ident)
    def descendants(root):
        seen, queue = {root}, collections.deque([root])
        found = []
        while queue:
            cur = queue.popleft()
            for child in sorted(children.get(cur, ())):
                if child in seen: continue
                seen.add(child)
                found.append(child)
                queue.append(child)
        return found
    for r in targets:
        native = r['nativeId']
        row = native_rows.get(native)
        child = native in parents
        if row is None:
            result = 'missing'
        elif not a.include_descendants and child:
            result = 'has-children'
        elif not Path(row[0]).is_file():
            result = 'missing-file'
        elif row[1] not in (0, 1):
            result = 'unknown-state'
        elif row[1] == 1:
            result = 'already-archived'
        elif native in avoid:
            result = 'prior-error'
        else:
            result = 'bound'
        counts[result] += 1
        base = {**r, 'result': result, 'eligible': result == 'bound', 'rootThreadId': r['threadId'], 'rootNativeId': native, 'depth': 0, 'subtree': False}
        out.append(base)
        if not a.include_descendants or native in avoid or native not in all_threads:
            continue
        for depth, desc in enumerate(descendants(native), 1):
            info = all_threads.get(desc)
            if not info: continue
            path, archived, updated_at, _, _, _ = info
            if desc in target_ids or desc in avoid or archived != 0 or not Path(path).is_file() or not isinstance(updated_at, (int, float)) or time.time() - updated_at < 3 * 3600:
                counts['descendant-skip'] += 1
                continue
            counts['descendant'] += 1
            out.append({**r, 'threadId': r['threadId'], 'nativeId': desc, 'result': 'bound', 'eligible': True, 'rootThreadId': r['threadId'], 'rootNativeId': native, 'depth': depth, 'subtree': True})
with Path(a.output).open('x', encoding='utf-8') as output:
    json.dump(out, output, ensure_ascii=True, indent=2)
print(json.dumps({'targets': len(targets), 'rows': len(out), 'counts': counts}))
