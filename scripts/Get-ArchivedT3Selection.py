import argparse
import csv
import json
import sqlite3
from pathlib import Path

p=argparse.ArgumentParser()
p.add_argument('--database',required=True)
p.add_argument('--exclude-manifest',action='append',default=[])
p.add_argument('--output',required=True)
a=p.parse_args()
known=set()
for path in a.exclude_manifest:
    file = Path(path)
    content = file.read_text(encoding='utf-8-sig')
    if not content.strip(): raise SystemExit('Empty manifest: '+path)
    data = [json.loads(line) for line in content.splitlines() if line.strip()] if file.suffix == '.jsonl' else json.loads(content)
    if not isinstance(data, list): raise SystemExit('Invalid manifest: '+path)
    known.update(item['threadId'] for item in data if item.get('threadId'))
db=Path(a.database).resolve()
rows=[]
with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as conn:
    for tid,raw in conn.execute("select thread_id,payload_json from orchestration_v2_projection_threads where archived_at is not null and deleted_at is null and json_extract(payload_json,'$.lineage.relationshipToParent')='subagent' and json_extract(payload_json,'$.lineage.parentThreadId') is not null"):
        item=json.loads(raw); lineage=item.get('lineage')
        if not isinstance(lineage,dict): raise SystemExit('Missing lineage: '+tid)
        if lineage.get('relationshipToParent')=='subagent' and lineage.get('parentThreadId') and tid not in known:
            rows.append({'threadId':tid,'parentThreadId':lineage['parentThreadId']})
with Path(a.output).open('x',encoding='utf-8',newline='') as out:
    writer=csv.DictWriter(out,fieldnames=['threadId','parentThreadId']);writer.writeheader();writer.writerows(rows)
print(json.dumps({'selected':len(rows)}))
