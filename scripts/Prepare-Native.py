import argparse
import glob
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def expand(patterns):
    paths = []
    for pattern in patterns:
        matches = sorted(glob.glob(os.path.expanduser(pattern)))
        paths.extend(matches or [pattern])
    return paths


def run(script, *args):
    result = subprocess.run([sys.executable, str(HERE / script), *(str(arg) for arg in args)])
    if result.returncode:
        raise SystemExit(result.returncode)


parser = argparse.ArgumentParser()
parser.add_argument('--database', required=True)
parser.add_argument('--csv', action='append', default=[])
parser.add_argument('--receipt', action='append', default=[])
parser.add_argument('--exclude-manifest', action='append', default=[])
parser.add_argument('--include-archived', action='store_true')
parser.add_argument('--bindings-output', required=True)
parser.add_argument('--codex-database')
parser.add_argument('--codex-output')
parser.add_argument('--codex-include-descendants', action='store_true')
parser.add_argument('--avoid-receipt', action='append', default=[])
args = parser.parse_args()

csv_paths = expand(args.csv)
receipt_paths = expand(args.receipt)
exclude_paths = expand(args.exclude_manifest)
avoid_paths = expand(args.avoid_receipt)
if args.exclude_manifest and not args.include_archived:
    raise SystemExit('--exclude-manifest requires --include-archived')
if bool(args.codex_database) != bool(args.codex_output):
    raise SystemExit('--codex-database and --codex-output must be used together')
if args.codex_output and args.codex_output == args.bindings_output:
    raise SystemExit('Codex output must differ from bindings output')
for output in [args.bindings_output, *([args.codex_output] if args.codex_output else [])]:
    if Path(output).exists():
        raise SystemExit('Output exists: ' + output)

with tempfile.TemporaryDirectory() as tmp:
    csvs = list(csv_paths)
    if args.include_archived:
        archived = Path(tmp) / 'archived-selection.csv'
        command = ['--database', args.database, '--output', str(archived)]
        for path in exclude_paths:
            command += ['--exclude-manifest', path]
        run('Get-ArchivedT3Selection.py', *command)
        csvs.append(str(archived))
    command = ['--database', args.database, '--output', args.bindings_output]
    for path in csvs:
        command += ['--csv', path]
    for path in receipt_paths:
        command += ['--receipt', path]
    run('Get-T3NativeBindings.py', *command)
    if args.codex_database:
        command = ['--manifest', args.bindings_output, '--database', args.codex_database, '--output', args.codex_output]
        if args.codex_include_descendants:
            command.append('--include-descendants')
        for path in avoid_paths:
            command += ['--avoid-receipt', path]
        run('Get-CodexLeaves.py', *command)

print(json.dumps({'bindings': args.bindings_output, 'codex': args.codex_output, 'includeArchived': args.include_archived}))
