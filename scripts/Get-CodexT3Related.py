import argparse
import collections
import json
import re
import sqlite3
import time
from pathlib import Path
from thread_parents import parent_ids

p = argparse.ArgumentParser()
p.add_argument('--t3-database', required=True)
p.add_argument('--codex-database', required=True)
p.add_argument('--output', required=True)
p.add_argument('--min-age-hours', type=float, default=3.0)
p.add_argument('--text-regex')
a = p.parse_args()
cutoff = time.time() - a.min_age_hours * 3600

# T3 strong unique codex bindings with idle provider status.
# Fast path pushes driver/strength/status filters into SQL json_extract so
# Python only parses bound candidates (for the pendingBackgroundTasks check);
# owners come from extracts alone. Malformed payload JSON makes json_extract
# raise where the legacy loop skipped the row, so fall back to the legacy
# full-parse scan on any SQL error — output must stay identical either way.
owners = collections.defaultdict(set)
bound = {}
t3 = sqlite3.connect(Path(a.t3_database).resolve().as_uri() + '?mode=ro', uri=True)
try:
    for thread_id, native_id in t3.execute(
            "select thread_id, json_extract(payload_json,'$.nativeThreadRef.nativeId') "
            "from orchestration_v2_projection_provider_threads "
            "where json_extract(payload_json,'$.nativeThreadRef.driver')='codex' "
            "and json_extract(payload_json,'$.nativeThreadRef.nativeId') is not null "
            "and json_extract(payload_json,'$.nativeThreadRef.nativeId') != ''"):
        owners[native_id].add(thread_id)
    for thread_id, native_id, raw in t3.execute(
            "select thread_id, json_extract(payload_json,'$.nativeThreadRef.nativeId'), payload_json "
            "from orchestration_v2_projection_provider_threads "
            "where json_extract(payload_json,'$.nativeThreadRef.driver')='codex' "
            "and json_extract(payload_json,'$.nativeThreadRef.strength')='strong' and status='idle'"):
        try: obj = json.loads(raw)
        except Exception: continue
        if obj.get('pendingBackgroundTasks') == []:
            bound[native_id] = thread_id
except sqlite3.Error:
    owners = collections.defaultdict(set)
    bound = {}
    for thread_id, status, raw in t3.execute('select thread_id, status, payload_json from orchestration_v2_projection_provider_threads'):
        try: obj = json.loads(raw)
        except Exception: continue
        ref = obj.get('nativeThreadRef') or {}
        if ref.get('driver') != 'codex' or not ref.get('nativeId'):
            continue
        owners[ref['nativeId']].add(thread_id)
        if ref.get('strength') == 'strong' and status == 'idle' and obj.get('pendingBackgroundTasks') == []:
            bound[ref['nativeId']] = thread_id
t3.close()
bound = {nid: tid for nid, tid in bound.items() if len(owners.get(nid, ())) == 1}

c = sqlite3.connect(Path(a.codex_database).resolve().as_uri() + '?mode=ro', uri=True)
threads = {}
textmap = {}
cols = 'id,rollout_path,archived,updated_at,source,thread_source,attached_thread_parent_id'
if a.text_regex:
    cols += ',title,name,preview,first_user_message'
for row in c.execute('select ' + cols + ' from threads'):
    threads[row[0]] = row[1:7]
    # Lazy textmap: only rows passing the relaxed viability gate (unarchived
    # + age cutoff) can ever match the text-pattern pass; on a mostly-archived
    # DB this skips joining text for ~95% of rows.
    if a.text_regex and row[2] == 0 and isinstance(row[3], (int, float)) and row[3] <= cutoff:
        textmap[row[0]] = ' '.join(str(x or '') for x in row[7:11])
edge_parents = collections.defaultdict(set)
for parent, child in c.execute('select parent_thread_id, child_thread_id from thread_spawn_edges'):
    edge_parents[child].add(parent)
children = collections.defaultdict(set)
for ident, (_, _, _, source, thread_source, attached) in threads.items():
    cands = set(edge_parents.get(ident, ())) | parent_ids(source) | parent_ids(thread_source)
    if attached: cands.add(attached)
    for parent in cands:
        if parent and parent != ident:
            children[parent].add(ident)
c.close()

_viable_cache = {}
def viable(ident):
    # Cached: the same descendant is re-checked under every bound root, and
    # is_file() is a syscall per check.
    if ident in _viable_cache: return _viable_cache[ident]
    info = threads.get(ident)
    if not info:
        _viable_cache[ident] = False
        return False
    path, archived, updated_at, _, _, _ = info
    result = archived == 0 and isinstance(updated_at, (int, float)) and updated_at <= cutoff and Path(path).is_file()
    _viable_cache[ident] = result
    return result

_viable_relaxed_cache = {}
def viable_relaxed(ident):
    if ident in _viable_relaxed_cache: return _viable_relaxed_cache[ident]
    info = threads.get(ident)
    if not info:
        _viable_relaxed_cache[ident] = False
        return False
    _, archived, updated_at, _, _, _ = info
    result = archived == 0 and isinstance(updated_at, (int, float)) and updated_at <= cutoff
    _viable_relaxed_cache[ident] = result
    return result

sorted_children = {k: sorted(v) for k, v in children.items()}
def descendants(root):
    seen, queue = {root}, collections.deque([root])
    found = []
    while queue:
        cur = queue.popleft()
        for child in sorted_children.get(cur, ()):
            if child in seen: continue
            seen.add(child); found.append(child); queue.append(child)
    return found

items, counts = [], collections.Counter()
for root, tid in sorted(bound.items()):
    if root not in threads: counts['root-missing'] += 1; continue
    depth = 0
    if viable(root):
        items.append({'threadId': tid, 'nativeId': root, 'eligible': True, 'rootNativeId': root, 'depth': 0, 'subtree': False})
        counts['root'] += 1
    else:
        counts['root-skip'] += 1
    for d, desc in enumerate(descendants(root), 1):
        if desc in bound: counts['descendant-bound-skip'] += 1; continue
        if viable(desc):
            items.append({'threadId': tid, 'nativeId': desc, 'eligible': True, 'rootNativeId': root, 'depth': d, 'subtree': True})
            counts['descendant'] += 1
        else:
            counts['descendant-skip'] += 1
emitted = {item['nativeId'] for item in items}
if a.text_regex:
    rx = re.compile(a.text_regex, re.I)
    for ident, info in threads.items():
        if ident in emitted or not viable_relaxed(ident):
            continue
        if rx.search(textmap.get(ident, '')):
            items.append({'threadId': 'codex-text-pattern', 'nativeId': ident, 'eligible': True, 'rootNativeId': ident, 'depth': 0, 'subtree': False, 'noBinding': True, 'match': 'text'})
            counts['text-pattern'] += 1
            emitted.add(ident)
with Path(a.output).open('x', encoding='utf-8') as f:
    json.dump(items, f, ensure_ascii=True, indent=2)
print(json.dumps({'boundRoots': len(bound), 'items': len(items), 'counts': counts, 'output': a.output}))
