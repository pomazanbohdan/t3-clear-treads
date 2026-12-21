#!/usr/bin/env python3
"""Clean old temp/stray artifacts left by agent harnesses (preview by default).

Categories (all age/size-guarded, receipt required for --apply, never overwritten):
  temp-opencode        subdirs of %TEMP%/opencode whose newest file is older
                       than --temp-days (default 3). Root files are never touched.
  codex-stray-tmp      leaked atomic-write temp files in the Codex home
                       (`*.tmp-*`, `*.bak.tmp-*`) older than --stray-days (default 2).
  codex-sidebar-backups  `session_index.jsonl.bak-*` / `.codex-global-state.json.bak-*`
                       backups written by Clean-CodexSidebar.py; keeps the newest
                       --keep-backups (default 3) per file prefix, deletes the rest.
                       Other tools' `*.bak-*` files (hooks.json, config.toml) are untouched.
  codex-catalog-backups  `sqlite/codex.db.bak-*` / `sqlite/codex-dev.db.bak-*` catalog
                       reset backups; same keep-newest policy.
  pi-quarantine        lifecycle for Archive-Pi.py quarantine trees (discovered
                       under ~/.t3/scratch/*/pi-quarantine unless --pi-quarantine-dir):
                       files older than --quarantine-compress-days (default 7) are
                       zip-compressed in place (verified, source removed);
                       files (plain or .zip) older than --quarantine-purge-days
                       (default 30) are purged with sha256 recorded in the receipt.
                       Cleanup receipts/manifests themselves are audit evidence
                       and are never deleted by this script.

This script deliberately does NOT delete session stores, the ~/.codex/backups
owner snapshots, scratch projects, caches, toolchains, or databases — those
need separate, explicit decisions (see references/usage.md storage inventory).

usage: Clean-Artifacts.py [--codex-home DIR] [--temp-root DIR]
       [--temp-days N] [--stray-days N] [--keep-backups N] [--apply --receipt NEW.json]
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

SIDEBAR_BACKUP_PREFIXES = ("session_index.jsonl.bak-", ".codex-global-state.json.bak-")


def dir_size(path):
    total, newest, count = 0, 0, 0
    for f in path.rglob("*"):
        if f.is_file() and not f.is_symlink():
            try:
                st = f.stat()
            except OSError:
                continue
            total += st.st_size
            newest = max(newest, st.st_mtime)
            count += 1
    return total, newest, count


def is_within(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def collect_temp(temp_root, cutoff):
    items = []
    if not temp_root.is_dir():
        return items
    for sub in sorted(p for p in temp_root.iterdir() if p.is_dir() and not p.is_symlink()):
        size, newest, count = dir_size(sub)
        if newest and newest <= cutoff:
            items.append({"category": "temp-opencode", "path": str(sub), "kind": "dir",
                          "bytes": size, "files": count, "newest_mtime": int(newest)})
    return items


def collect_stray(codex_home, cutoff):
    items = []
    if not codex_home.is_dir():
        return items
    for f in codex_home.iterdir():
        if not f.is_file() or f.is_symlink():
            continue
        if ".tmp-" not in f.name and ".bak.tmp-" not in f.name:
            continue
        st = f.stat()
        if st.st_mtime <= cutoff:
            items.append({"category": "codex-stray-tmp", "path": str(f), "kind": "file",
                          "bytes": st.st_size, "files": 1, "newest_mtime": int(st.st_mtime)})
    return items


def collect_sidebar_backups(codex_home, keep):
    items = []
    if not codex_home.is_dir():
        return items
    for prefix in SIDEBAR_BACKUP_PREFIXES:
        matches = sorted((f for f in codex_home.iterdir()
                          if f.is_file() and not f.is_symlink() and f.name.startswith(prefix)),
                         key=lambda f: f.stat().st_mtime, reverse=True)
        for f in matches[keep:]:
            st = f.stat()
            items.append({"category": "codex-sidebar-backups", "path": str(f), "kind": "file",
                          "bytes": st.st_size, "files": 1, "newest_mtime": int(st.st_mtime)})
    return items


def collect_catalog_backups(codex_home, keep):
    items = []
    sqlite_dir = codex_home / "sqlite"
    if not sqlite_dir.is_dir():
        return items
    for prefix in ("codex.db.bak-", "codex-dev.db.bak-"):
        matches = sorted((f for f in sqlite_dir.iterdir()
                          if f.is_file() and not f.is_symlink() and f.name.startswith(prefix)),
                         key=lambda f: f.stat().st_mtime, reverse=True)
        for f in matches[keep:]:
            st = f.stat()
            items.append({"category": "codex-catalog-backups", "path": str(f), "kind": "file",
                          "bytes": st.st_size, "files": 1, "newest_mtime": int(st.st_mtime)})
    return items


def discover_quarantine_dirs(explicit):
    if explicit:
        return [Path(explicit)]
    scratch = Path.home() / ".t3" / "scratch"
    if not scratch.is_dir():
        return []
    return sorted(p for p in scratch.glob("*/pi-quarantine") if p.is_dir())


def collect_pi_quarantine(roots, compress_cutoff, purge_cutoff):
    items = []
    for root in roots:
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*")):
            if not f.is_file() or f.is_symlink():
                continue
            is_zip = f.name.endswith(".jsonl.zip")
            if not is_zip and not f.name.endswith(".jsonl"):
                continue
            st = f.stat()
            if st.st_mtime <= purge_cutoff:
                category = "pi-quarantine-purge"
            elif not is_zip and st.st_mtime <= compress_cutoff:
                category = "pi-quarantine-compress"
            else:
                continue
            items.append({"category": category, "path": str(f), "kind": "file",
                          "bytes": st.st_size, "files": 1, "newest_mtime": int(st.st_mtime)})
    return items


def compress_in_place(f):
    dest = f.with_name(f.name + ".zip")
    if dest.exists():
        return "exists"
    tmp = f.with_name(f.name + f".zip.tmp-{os.getpid()}")
    try:
        with zipfile.ZipFile(tmp, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.write(f, arcname=f.name)
        with zipfile.ZipFile(tmp, "r") as zf:
            bad = zf.testzip()
            infos = zf.infolist()
            if bad or len(infos) != 1 or infos[0].file_size != f.stat().st_size:
                raise ValueError("zip verification failed")
        os.replace(tmp, dest)
        f.unlink()
        return "compressed"
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def sha256_of(f):
    h = hashlib.sha256()
    with f.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--codex-home", default=str(Path.home() / ".codex"))
    ap.add_argument("--temp-root", default=None, help="default: TEMP/opencode under the OS temp dir")
    ap.add_argument("--temp-days", type=float, default=3)
    ap.add_argument("--stray-days", type=float, default=2)
    ap.add_argument("--keep-backups", type=int, default=3)
    ap.add_argument("--pi-quarantine-dir", default=None,
                    help="default: discover ~/.t3/scratch/*/pi-quarantine")
    ap.add_argument("--quarantine-compress-days", type=float, default=7)
    ap.add_argument("--quarantine-purge-days", type=float, default=30)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--receipt", help="JSON receipt path (required with --apply, must not exist)")
    args = ap.parse_args()

    if args.quarantine_purge_days < args.quarantine_compress_days:
        ap.error("--quarantine-purge-days must be >= --quarantine-compress-days")
    now = time.time()
    temp_root = Path(args.temp_root) if args.temp_root else Path(os.environ.get("TEMP", "")) / "opencode"
    codex_home = Path(args.codex_home)
    quarantine_roots = discover_quarantine_dirs(args.pi_quarantine_dir)
    items = []
    items += collect_temp(temp_root, now - args.temp_days * 86400)
    items += collect_stray(codex_home, now - args.stray_days * 86400)
    items += collect_sidebar_backups(codex_home, args.keep_backups)
    items += collect_catalog_backups(codex_home, args.keep_backups)
    items += collect_pi_quarantine(quarantine_roots,
                                   now - args.quarantine_compress_days * 86400,
                                   now - args.quarantine_purge_days * 86400)

    roots = [temp_root.resolve(), codex_home.resolve(), *[r.resolve() for r in quarantine_roots]]
    for it in items:
        if not any(is_within(Path(it["path"]), root) for root in roots):
            raise SystemExit("refusing path outside roots: " + it["path"])

    summary = {"mode": "apply" if args.apply else "preview", "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "temp_root": str(temp_root), "codex_home": str(codex_home),
               "items": len(items), "bytes": sum(i["bytes"] for i in items),
               "by_category": {}}
    for it in items:
        c = summary["by_category"].setdefault(it["category"], {"items": 0, "bytes": 0})
        c["items"] += 1
        c["bytes"] += it["bytes"]

    if args.apply and not args.receipt:
        ap.error("--receipt is required with --apply")
    if args.apply:
        receipt_path = Path(args.receipt)
        if receipt_path.exists():
            ap.error(f"receipt exists, refusing to overwrite: {receipt_path}")
        results = []
        for it in items:
            p = Path(it["path"])
            try:
                if it["category"] == "pi-quarantine-compress":
                    outcome = compress_in_place(p)
                    results.append({**it, "result": outcome})
                elif it["category"] == "pi-quarantine-purge":
                    digest = sha256_of(p)
                    p.unlink()
                    results.append({**it, "result": "purged", "sha256": digest})
                elif it["kind"] == "dir":
                    shutil.rmtree(p)
                    results.append({**it, "result": "deleted"})
                else:
                    p.unlink()
                    results.append({**it, "result": "deleted"})
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                results.append({**it, "result": "error", "detail": str(e)})
        summary["results"] = results
        summary["deleted"] = sum(1 for r in results if r["result"] in ("deleted", "compressed", "purged"))
        summary["errors"] = sum(1 for r in results if r["result"] == "error")
        with receipt_path.open("x", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
            f.write("\n")
        summary["receipt"] = str(receipt_path)
    else:
        summary["candidates"] = items
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:4000])
    return 1 if summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
