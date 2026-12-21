# Installs this skill (repo root) into a skills source root and verifies MANIFEST.json hashes.
param(
    [string]$TargetDir = "$HOME\.agents\skills\archive-agent-sessions",
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $src "SKILL.md"))) { throw "SKILL.md not found next to this script: $src" }
if ((Test-Path -LiteralPath $TargetDir) -and (Get-ChildItem -LiteralPath $TargetDir -Force) -and -not $Force) {
    throw "target exists and is non-empty (use -Force to overwrite): $TargetDir"
}
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
foreach ($item in @("SKILL.md", "references", "scripts", "tests")) {
    Copy-Item -Recurse -Force -Path (Join-Path $src $item) -Destination $TargetDir
}
$manifest = Get-Content -Raw -LiteralPath (Join-Path $src "MANIFEST.json") | ConvertFrom-Json
foreach ($f in $manifest.files) {
    if ($f.path -in @("README.md", "LICENSE", "install.ps1", ".gitignore", "MANIFEST.json")) { continue }
    $local = Join-Path $TargetDir $f.path
    $hash = (Get-FileHash -LiteralPath $local -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $f.sha256) { throw "hash mismatch after copy: $($f.path)" }
}
Write-Host "installed archive-agent-sessions -> $TargetDir (manifest hashes verified)"
Write-Host "next: python -m unittest discover -s `"$TargetDir\tests`" and recreate the scheduled task from references\scheduled-task-prompt.txt — see README.md"
