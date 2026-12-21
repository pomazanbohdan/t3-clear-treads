#!/usr/bin/env python3
"""Run Archive-Codex.py over an items JSON file in batches of <=20.

usage: Archive-CodexBatch.py <items.json> <receiptPrefix> <t3db> <codexdb> [preview|apply] [receiptDir]

Items must be a JSON list of Archive-Codex.py worker items
({nativeId, threadId, eligible, rootNativeId?, depth?, subtree?, noBinding?}).
Existing receipt files <receiptPrefix>-NNNN.jsonl are skipped, so a run is
resumable; a batch is retried only when its receipt is absent.
"""
import base64
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    items_path, prefix, t3db, nativedb = map(Path, sys.argv[1:5])
    mode = sys.argv[5] if len(sys.argv) > 5 else 'apply'
    outdir = Path(sys.argv[6]) if len(sys.argv) > 6 else items_path.parent
    if mode not in ('preview', 'apply'):
        raise SystemExit('mode must be preview or apply')
    items = json.loads(items_path.read_text(encoding='utf-8'))
    if not isinstance(items, list):
        raise SystemExit('items must be a JSON list')
    skipped = sum(1 for i in items if not isinstance(i, dict) or i.get('eligible') is not True)
    items = [i for i in items if isinstance(i, dict) and i.get('eligible') is True]
    if skipped:
        print(f'skipped {skipped} non-eligible items')
    if not items:
        print(json.dumps({'processed': 0, 'counts': {}}))
        return
    total, allcounts = 0, {}
    for i in range(0, len(items), 20):
        chunk = items[i:i + 20]
        receipt = outdir / f'{prefix}-{i // 20:04d}.jsonl'
        if receipt.exists():
            print('skip existing', receipt.name)
            continue
        b64 = base64.b64encode(json.dumps(chunk).encode()).decode()
        r = subprocess.run(
            [sys.executable, str(HERE / 'Archive-Codex.py'), b64,
             str(t3db), str(receipt), str(nativedb), mode],
            capture_output=True, text=True, timeout=900)
        print(f'batch {i // 20} rc={r.returncode} {r.stdout.strip()[:300]} {r.stderr.strip()[:300]}')
        if not receipt.exists():
            print('STOP: worker produced no receipt for batch', i // 20)
            break
        for line in r.stdout.splitlines():
            if line.startswith('{"count"'):
                summ = json.loads(line)
                total += summ['count']
                for k, v in summ['counts'].items():
                    allcounts[k] = allcounts.get(k, 0) + v
    print(json.dumps({'processed': total, 'counts': allcounts}))


if __name__ == '__main__':
    main()
