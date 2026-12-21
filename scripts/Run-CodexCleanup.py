#!/usr/bin/env python3
"""Run the Codex-related cleanup stages (T3-bound, native leaves, sidebar) in order."""
import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(*args):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run([sys.executable, *(str(x) for x in args)], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--workdir', required=True)
    ap.add_argument('--date', default=dt.datetime.now().strftime('%Y%m%d'), help='receipt date, YYYYMMDD')
    ap.add_argument('--t3-database', required=True)
    ap.add_argument('--codex-database', required=True)
    ap.add_argument('--codex-home', required=True)
    ap.add_argument('--selection', action='append', required=True, help='selection CSV from Run-T3Cleanup')
    ap.add_argument('--t3-receipt', action='append', required=True, help='successful T3 archive receipt JSONL')
    ap.add_argument('--avoid-receipt', action='append', default=[])
    ap.add_argument('--text-regex', default=r'act as the|sub-agent|subagent|delegated-task|delegate-task|node:delegated|command%3Amcp')
    a = ap.parse_args()
    if not (len(a.date) == 8 and a.date.isdigit()):
        ap.error('--date must be YYYYMMDD')
    work = Path(a.workdir)
    work.mkdir(parents=True, exist_ok=True)
    selections = [Path(p) for p in a.selection]
    receipts = [Path(p) for p in a.t3_receipt]
    for p in [*selections, *receipts, *(Path(p) for p in a.avoid_receipt)]:
        if not p.is_file():
            ap.error(f'input file not found: {p}')

    related = work / f'codex-t3rel-items-{a.date}.json'
    bindings = work / f'codex-bindings-{a.date}.json'
    leaves = work / f'codex-native-items-{a.date}.json'
    sidebar = work / f'codex-sidebar-clean-{a.date}.json'
    fixed = [related, bindings, leaves, sidebar]
    collisions = [str(p) for p in fixed if p.exists()]
    collisions += [str(p) for pattern in
                   (f'codex-t3rel-{a.date}-*.jsonl', f'codex-native-{a.date}-*.jsonl')
                   for p in work.glob(pattern)]
    if collisions:
        ap.error('refusing to overwrite existing output/receipt: ' + ', '.join(collisions[:8]))

    run(HERE / 'Get-CodexT3Related.py', '--t3-database', a.t3_database,
        '--codex-database', a.codex_database, '--output', related,
        '--text-regex', a.text_regex)
    run(HERE / 'Archive-CodexBatch.py', related, f'codex-t3rel-{a.date}',
        a.t3_database, a.codex_database, 'apply', work)

    cmd = [HERE / 'Prepare-Native.py', '--database', a.t3_database,
           '--bindings-output', bindings, '--codex-database', a.codex_database,
           '--codex-output', leaves]
    for p in selections:
        cmd += ['--csv', p]
    for p in receipts:
        cmd += ['--receipt', p]
    for p in a.avoid_receipt:
        cmd += ['--avoid-receipt', p]
    run(*cmd)
    run(HERE / 'Archive-CodexBatch.py', leaves, f'codex-native-{a.date}',
        a.t3_database, a.codex_database, 'apply', work)
    run(HERE / 'Clean-CodexSidebar.py', '--codex-home', a.codex_home,
        '--database', a.codex_database, '--apply', '--receipt', sidebar)
    print(f'Completed Codex stages. Receipts/manifests: {work}', flush=True)


if __name__ == '__main__':
    main()
