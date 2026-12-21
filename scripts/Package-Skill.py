#!/usr/bin/env python3
"""Package this skill into a portable bundle for transfer to another PC.

Output layout:
  <output-dir>/
    <skill-name>/            SKILL.md, references/, scripts/ (no __pycache__), tests/
    MANIFEST.json            every bundled file with byte size + sha256
    README-PORTABLE.md       install targets per harness, env/secrets notes,
                             scheduled-task recreation, verification steps
    install.ps1              Windows installer (copy + hash-verify, -Force to overwrite)

The bundle contains no secrets and no machine-specific paths: scripts resolve
homes via Path.home()/env, and the scheduled-task text lives in
references/scheduled-task-prompt.txt with <placeholders> to substitute.

usage: Package-Skill.py --output-dir <dir> [--skill-dir <dir>]
"""
import argparse
import hashlib
import json
import re
import shutil
import time
from pathlib import Path

README_TEMPLATE = """# archive-agent-sessions — portable bundle

Transfer this whole folder (or the .zip built from it) to the other PC by any
channel you trust (git repo, Syncthing, USB, cloud drive). It contains no
secrets and no machine-specific absolute paths.

## Install

Windows (PowerShell):

    pwsh -File install.ps1                      # default: %USERPROFILE%\\.agents\\skills\\archive-agent-sessions
    pwsh -File install.ps1 -TargetDir <dir>     # custom target
    pwsh -File install.ps1 -Force               # overwrite an existing install

Or manually copy the `__SKILL_NAME__/` folder into any skills source root:

| Harness | Global source root | Notes |
|---|---|---|
| OpenCode (incl. T3 Code agents) | `~/.config/opencode/skills/` or `~/.agents/skills/` | Both are auto-discovered; `~/.agents/skills` is the source-machine layout |
| Claude Code | `~/.claude/skills/` | Personal scope; a junction/symlink to a cloned repo folder also works (Claude Code reads SKILL.md from the target) |
| Project scope (any) | `.opencode/skills/`, `.claude/skills/`, or `.agents/skills/` in the repo | Commit the folder to git to share with everyone who clones the repo |

Windows junction alternative (single source of truth, updates via git pull):

    git clone <your-repo> <some-path>\\archive-agent-sessions
    mklink /J %USERPROFILE%\\.agents\\skills\\archive-agent-sessions <some-path>\\archive-agent-sessions

## Verify on the new PC

    python -m unittest discover -s <installed-skill>\\tests

(Tests use synthetic temp DBs/dirs only; no network, no real session stores.)

## Runtime requirements (nothing to install beyond the harness itself)

- Python 3.11+ (stdlib only in scripts/).
- Node.js — only for the optional spawn-based step-1 driver (`scripts/Run-T3Cleanup.cjs`);
  the direct-tools path needs no Node.
- T3 Code (for T3 thread tools + scheduled tasks) and/or Claude Code/OpenCode for loading.
- Codex CLI (`codex.exe`) only for the Codex native stages; Pi/OpenCode stages degrade to unresolved without their binaries.
- Env vars: **none to set by hand.** `T3_ACP_MCP_*` endpoint/authorization are
  injected by T3 into scheduled runs; scripts resolve homes via `Path.home()`/env.

## Recreate the daily scheduled task (T3)

1. Create a cleanup thread in T3 (the task binds to one thread; any thread works).
2. Substitute placeholders in `__SKILL_NAME__/references/scheduled-task-prompt.txt`:
   `<SKILL_DIR>` (installed skill path), `<WORKDIR>` (a writable scratch/work dir
   for receipts and manifests — create it), `<T3_DATABASE>` (`~/.t3/userdata/statev2.sqlite`),
   `<CODEX_DATABASE>` (`~/.codex/state_5.sqlite`), `<CODEX_HOME>` (`~/.codex`), `<YYYYMMDD>`/`<date>` per run.
3. Create the scheduled task from that prompt: daily 09:00 local, sendMode queue,
   bound to the cleanup thread, enabled. On the source machine it is
   `fixed_time 09:00, weekdays [0..6]`.
4. Never copy `statev2.sqlite` between machines as a transfer mechanism — the
   prompt + skill folder are the portable artifacts; DBs and receipts stay per-machine.

## Optional: ai-memory layer

If both machines share one ai-memory MCP server, standing rules can also live
there (profile/global scope pages) and travel without files. The skill folder
remains the executable source of truth; treat ai-memory as a cross-machine
annotation layer, not a replacement for the bundle.

## Layout provenance

Built per the Agent Skills specification (agentskills.io/specification):
`SKILL.md` frontmatter (`name` must match the directory), `scripts/` for
executable code, `references/` for on-demand docs, relative file references.
"""

INSTALL_PS1 = r"""# Installs the bundled skill folder into a skills source root and verifies MANIFEST.json hashes.
param(
    [string]$TargetDir = "$HOME\.agents\skills\__SKILL_NAME__",
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot "__SKILL_NAME__"
if (-not (Test-Path -LiteralPath (Join-Path $src "SKILL.md"))) { throw "skill folder not found next to this script: $src" }
if ((Test-Path -LiteralPath $TargetDir) -and (Get-ChildItem -LiteralPath $TargetDir -Force) -and -not $Force) {
    throw "target exists and is non-empty (use -Force to overwrite): $TargetDir"
}
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
Copy-Item -Recurse -Force -Path (Join-Path $src "*") -Destination $TargetDir
$manifest = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot "MANIFEST.json") | ConvertFrom-Json
$prefix = "__SKILL_NAME__/"
foreach ($f in $manifest.files) {
    if (-not $f.path.StartsWith($prefix)) { continue }
    $local = Join-Path $TargetDir ($f.path.Substring($prefix.Length))
    $hash = (Get-FileHash -LiteralPath $local -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $f.sha256) { throw "hash mismatch after copy: $($f.path)" }
}
Write-Host "installed __SKILL_NAME__ -> $TargetDir (manifest hashes verified)"
Write-Host "next: run the bundled tests (python -m unittest discover -s `"$TargetDir\tests`") and recreate the scheduled task from references\scheduled-task-prompt.txt — see README-PORTABLE.md"
"""


def skill_name(skill_dir):
    md = skill_dir / "SKILL.md"
    if md.is_file():
        m = re.search(r"^name:\s*(\S+)\s*$", md.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1)
    return skill_dir.name


def sha256_of(p):
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--skill-dir", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()

    skill_dir = Path(args.skill_dir).resolve()
    if not (skill_dir / "SKILL.md").is_file():
        ap.error(f"SKILL.md not found in {skill_dir}")
    name = skill_name(skill_dir)
    out = Path(args.output_dir)
    if out.exists() and any(out.iterdir()):
        ap.error(f"output dir exists and is non-empty, refusing: {out}")
    dest = out / name
    dest.mkdir(parents=True, exist_ok=True)
    for sub in ("SKILL.md", "references", "scripts", "tests", "agents", "assets"):
        src = skill_dir / sub
        if not src.exists():
            continue
        if src.is_file():
            shutil.copy2(src, dest / sub)
        else:
            shutil.copytree(src, dest / sub, ignore=shutil.ignore_patterns("__pycache__"))

    files = []
    for f in sorted(dest.rglob("*")):
        if f.is_file():
            files.append({"path": f.relative_to(out).as_posix(), "bytes": f.stat().st_size,
                          "sha256": sha256_of(f)})
    (out / "README-PORTABLE.md").write_text(
        README_TEMPLATE.replace("__SKILL_NAME__", name), encoding="utf-8")
    (out / "install.ps1").write_text(
        INSTALL_PS1.replace("__SKILL_NAME__", name), encoding="utf-8")
    for extra in ("README-PORTABLE.md", "install.ps1"):
        f = out / extra
        files.append({"path": extra, "bytes": f.stat().st_size, "sha256": sha256_of(f)})
    files.sort(key=lambda e: e["path"])
    manifest = {"skill": name, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "files": files}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(out), "skill": name, "files": len(files)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
