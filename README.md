# t3-clear-treads

An [Agent Skill](https://agentskills.io/specification) for **T3 Code** (and other harnesses): archives inactive subagent threads together with their proven native Codex / OpenCode / Pi sessions — receipted, reversible, and honest about what stays unresolved.

![Python](https://img.shields.io/badge/Python-3.11%2B-blue) ![License](https://img.shields.io/badge/License-MIT-green)

## What it does

- Archives inactive **subagent child threads** in T3 (3h minimum age, state rechecked immediately before every change, verified after) — main threads are never touched.
- Archives bound native **Codex** sessions (related sessions, spawn descendants, proven leaves) and purges their sidebar/catalog ghost rows.
- **OpenCode** worker with the skill's coverage guards (multi-server scope is never assumed).
- **Pi** sessions are quarantined selectively (move-out, never delete) with a 7-day compress / 30-day purge lifecycle.
- Every run writes JSONL **receipts that are never overwritten**; unresolved items (provider refusals, missing bindings, unsupported native stores) are reported separately — never silently dropped.
- A daily **scheduled cleanup** prompt template is bundled (`references/scheduled-task-prompt.txt`) with placeholders for local paths.

## Install

The skill folder is this repository's root, so any of these work:

```powershell
# Windows installer (copy + MANIFEST hash verification)
pwsh -File install.ps1
# or: pwsh -File install.ps1 -TargetDir <dir> [-Force]

# Or clone straight into a skills source root (the folder MUST be named
# archive-agent-sessions — the frontmatter `name` has to match the directory):
git clone https://github.com/pomazanbohdan/t3-clear-treads.git "$HOME/.agents/skills/archive-agent-sessions"   # OpenCode / T3 Code / Codex (USER scope)
git clone https://github.com/pomazanbohdan/t3-clear-treads.git "$HOME/.claude/skills/archive-agent-sessions"  # Claude Code
```

Per-harness notes:

- **Codex** (CLI/desktop): reads `~/.agents/skills` (USER scope) and repo `.agents/skills`, follows symlinked folders, and ships optional UI metadata from `agents/openai.yaml`. Since Codex CLI 0.176 the initial skill list carries names/locations only — invoke explicitly as `$archive-agent-sessions` if implicit matching misses.
- **Claude Code**: personal skills from `~/.claude/skills`, project skills from `.claude/skills` in a repo (commit them there to share); symlinked skill folders are supported.

A directory junction to a clone works too (Claude Code and OpenCode both follow it), which turns updates into `git pull`.

**Requirements:** Python 3.11+ (scripts are stdlib-only), PowerShell on Windows, Node.js only for the optional spawn-based step-1 driver, `codex.exe` only for Codex native stages. No secrets to configure — T3 injects its `T3_ACP_MCP_*` variables into scheduled runs.

**Daily schedule (T3):** create a cleanup thread, substitute the placeholders in `references/scheduled-task-prompt.txt` (`<SKILL_DIR>`, `<WORKDIR>`, `<T3_DATABASE>`, `<CODEX_DATABASE>`), and schedule it daily 09:00 bound to that thread. After reporting, the prompt snoozes the thread until the next morning 09:00 local time (snooze only — no settle call), so the thread stays on pause between runs. The prompt also includes the direct-tools fallback for step 1 and the closed-Desktop guard for sidebar writes.

## Tests

```powershell
python -m unittest discover -s tests
```

Synthetic temp DBs/dirs only — no network, no real session stores touched.

## Layout

```
SKILL.md                  skill entrypoint (frontmatter + rules)
references/
  usage.md                fast path, manual path, storage/lifecycle inventory
  scheduled-task-prompt.txt   daily cleanup prompt template (placeholders)
scripts/                  deterministic workers (T3, Codex, OpenCode, Pi, sidebar, artifacts)
tests/                    unittest suite (synthetic fixtures)
install.ps1               Windows installer with MANIFEST verification
MANIFEST.json             sha256 inventory of the bundle
```

## Safety model

Preview by default; `--apply` only after scope review. Native identities come from strong, unique T3 `nativeThreadRef` bindings — titles/timestamps alone are never treated as proof. Receipts are never overwritten; a second same-day run uses distinct names. Manual sqlite surgery on live databases is never presented as cleanup.

## License

MIT — see [LICENSE](LICENSE).
