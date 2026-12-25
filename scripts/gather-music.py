#!/usr/bin/env python3
"""Safe Music Gatherer for Linux/Windows/macOS — finds loose music files across your home
folder (Downloads, Desktop, Documents, etc.) and gathers them into ~/Music for DoomBox / BT Bouncer.

Safety features:
- DRY-RUN by default (shows everything it found without touching any files).
- Skips hidden/system/app/cache directories (.cache, .local, .steam, node_modules, etc.).
- Skips tiny sound effects (< 500 KB by default) so UI beeps aren't mixed into your music.
- Deduplicates by SHA-256 so exact duplicate songs are never copied twice.
- Never overwrites existing files (auto-suffixes collisions).
- Writes an undo/audit log to <dest>/.gather-manifest.json.

Examples:
    # 1. Preview what loose music files exist on the laptop (safe dry run):
    python3 scripts/gather-music.py

    # 2. Copy everything safely into ~/Music/Gathered (leaves originals untouched):
    python3 scripts/gather-music.py --apply --copy

    # 3. Move everything into ~/Music organized by Artist/Album (reads FLAC/MP3 tags):
    python3 scripts/gather-music.py --apply --move --organize
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AUDIO_EXTENSIONS = {
    ".flac", ".wav", ".aiff", ".aif", ".alac", ".m4a", ".mp3", ".ogg", ".opus", ".wv", ".aac",
    ".dsf", ".dff", ".ape", ".wma",
}

SKIP_DIR_NAMES = {
    ".cache", ".config", ".local", ".mozilla", ".thunderbird", ".steam", ".wine",
    ".vscode", ".gemini", ".git", ".svn", ".venv", "venv", "node_modules",
    "__pycache__", "snap", "flatpak", "Trash", ".Trash", "build", "dist",
    "Android", "go", "cargo", ".cargo", ".rustup", ".npm", ".pyenv", ".conda",
    "miniconda3", "anaconda3", "bt-bouncer", "doombox",
    "Takeout", "Gemini_Takeout", "My Activity", "Gemini Apps",
    "Voice Recorder", "Call Recordings", "WhatsApp Voice Notes",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def safe_folder_name(name: str, fallback: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "").strip()).strip(". ")
    return (clean[:80] or fallback)


def _primary_folder_artist(raw_artist: str) -> str:
    """Keep multi-feature albums together in one Artist folder (e.g. '2Pac, Snoop Dogg' -> '2Pac')."""
    txt = (raw_artist or "").strip()
    txt = re.split(r"\s*(?:,|;|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b)\s*", txt, maxsplit=1, flags=re.IGNORECASE)[0]
    return safe_folder_name(txt, "Unknown Artist")


def read_artist_album(path: Path) -> tuple[str, str]:
    """Best-effort Artist/Album tag reader using project's pure-Python metadata parser."""
    try:
        from bouncer.jukebox import inspect_track_file
        t = inspect_track_file(path)
        return _primary_folder_artist(t.artist), safe_folder_name(t.album, "Singles")
    except Exception:
        try:
            from doombox.library import inspect_track_file
            t = inspect_track_file(path)
            return _primary_folder_artist(t.artist), safe_folder_name(t.album, "Singles")
        except Exception:
            pass
    stem = path.stem
    if " - " in stem:
        return _primary_folder_artist(stem.split(" - ", 1)[0]), "Singles"
    return "Unknown Artist", "Singles"


def unique_dest_path(target: Path) -> Path:
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    idx = 2
    while True:
        cand = target.with_name(f"{stem}_{idx}{suffix}")
        if not cand.exists():
            return cand
        idx += 1


def format_bytes(num: int) -> str:
    if num >= 1024 ** 3:
        return f"{num / (1024 ** 3):.2f} GB"
    if num >= 1024 ** 2:
        return f"{num / (1024 ** 2):.1f} MB"
    return f"{num / 1024:.0f} KB"


def gather_music(
    search_roots: list[Path],
    dest_dir: Path,
    min_kb: int = 500,
    mode: str = "dry-run",  # "dry-run" | "copy" | "move"
    organize: bool = False,
    include_hidden: bool = False,
    exclude_patterns: list[str] | None = None,
) -> dict:
    dest_resolved = dest_dir.resolve()
    min_bytes = max(0, min_kb) * 1024
    extra_excludes = [p.strip().lower() for p in (exclude_patterns or []) if p.strip()]

    # 1. Index existing files already in dest_dir so we never create duplicates
    existing_hashes: set[str] = set()
    existing_count = 0
    if dest_resolved.exists():
        for root, dirs, files in os.walk(dest_resolved):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in files:
                p = Path(root) / fn
                if p.suffix.lower() in AUDIO_EXTENSIONS:
                    existing_count += 1
                    try:
                        existing_hashes.add(sha256_file(p))
                    except OSError:
                        pass

    # 2. Scan search roots for loose music files
    candidates: list[Path] = []
    skipped_small = 0
    seen_paths: set[Path] = set()

    for sroot in search_roots:
        sr = sroot.expanduser().resolve()
        if not sr.exists():
            continue
        for root, dirs, files in os.walk(sr):
            cur = Path(root).resolve()
            # Never recurse into dest_dir itself
            if cur == dest_resolved or str(cur).startswith(str(dest_resolved) + os.sep):
                dirs[:] = []
                continue
            filtered_dirs = []
            for d in dirs:
                if not include_hidden and d.startswith("."):
                    continue
                if d in SKIP_DIR_NAMES or "takeout" in d.lower():
                    continue
                cand_dir = (cur / d).resolve()
                if cand_dir == dest_resolved:
                    continue
                if extra_excludes and any(pat in str(cand_dir).lower() for pat in extra_excludes):
                    continue
                filtered_dirs.append(d)
            dirs[:] = filtered_dirs

            for fn in files:
                if fn.startswith("."):
                    continue
                p = (cur / fn).resolve()
                if p in seen_paths or p.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                try:
                    sz = p.stat().st_size
                except OSError:
                    continue
                if sz < min_bytes:
                    skipped_small += 1
                    continue
                seen_paths.add(p)
                candidates.append(p)

    # 3. Deduplicate & plan destinations
    planned: list[dict] = []
    skipped_dups = 0
    total_bytes = 0
    by_ext: dict[str, int] = {}

    for src in sorted(candidates):
        try:
            digest = sha256_file(src)
            sz = src.stat().st_size
        except OSError:
            continue
        if digest in existing_hashes:
            skipped_dups += 1
            continue
        existing_hashes.add(digest)

        if organize:
            artist, album = read_artist_album(src)
            target_dir = dest_resolved / artist / album
        else:
            target_dir = dest_resolved / "Gathered"

        target_path = target_dir / src.name
        planned.append(
            {
                "src": str(src),
                "dest": str(target_path),
                "size": sz,
                "ext": src.suffix.lower(),
                "sha256": digest,
            }
        )
        total_bytes += sz
        by_ext[src.suffix.lower()] = by_ext.get(src.suffix.lower(), 0) + 1

    # 4. Execute if --apply
    applied: list[dict] = []
    if mode in ("copy", "move") and planned:
        dest_resolved.mkdir(parents=True, exist_ok=True)
        for item in planned:
            src = Path(item["src"])
            dst = unique_dest_path(Path(item["dest"]))
            dst.parent.mkdir(parents=True, exist_ok=True)
            if mode == "move":
                shutil.move(str(src), str(dst))
            else:
                shutil.copy2(str(src), str(dst))
            entry = {**item, "dest": str(dst), "action": mode}
            applied.append(entry)

        manifest_path = dest_resolved / ".gather-manifest.json"
        history = []
        if manifest_path.exists():
            try:
                history = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                history = []
        history.append({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "mode": mode, "files": applied})
        manifest_path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")

    return {
        "mode": mode,
        "dest_dir": str(dest_resolved),
        "existing_in_dest": existing_count,
        "found_unique": len(planned),
        "total_bytes": total_bytes,
        "by_ext": by_ext,
        "skipped_duplicates": skipped_dups,
        "skipped_small_sfx": skipped_small,
        "planned": planned,
        "applied": applied,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely gather loose music files on your laptop into ~/Music (dry-run by default)."
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="Folder(s) to scan (repeatable; default: your entire home directory ~ excluding system/cache folders)",
    )
    parser.add_argument("--dest", default=str(Path.home() / "Music"), help="Destination music library (default: ~/Music)")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Skip any folder path containing this text (repeatable, e.g. --exclude Backup)",
    )
    parser.add_argument("--min-kb", type=int, default=500, help="Skip audio files smaller than this KB size (default: 500)")
    parser.add_argument("--apply", action="store_true", help="Actually copy or move files (without this, runs as safe dry-run)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--copy", action="store_true", help="Copy files into destination (safest; keeps originals)")
    group.add_argument("--move", action="store_true", help="Move files into destination (cleans up loose files)")
    parser.add_argument("--organize", action="store_true", help="Sort into Artist/Album subfolders using FLAC/MP3 tags")
    args = parser.parse_args()

    roots = [Path(s) for s in args.source] if args.source else [Path.home()]
    dest = Path(args.dest).expanduser()
    mode = "dry-run"
    if args.apply:
        mode = "move" if args.move else "copy"

    print(f"Scanning {', '.join(str(r.expanduser()) for r in roots)} -> {dest} [{mode.upper()}]...")
    res = gather_music(
        roots,
        dest,
        min_kb=args.min_kb,
        mode=mode,
        organize=args.organize,
        exclude_patterns=args.exclude,
    )

    print("\n=== Loose Music Gather Summary ===")
    print(f"  Already in {res['dest_dir']}: {res['existing_in_dest']} track(s)")
    print(f"  Loose unique tracks found : {res['found_unique']} ({format_bytes(res['total_bytes'])})")
    if res["by_ext"]:
        ext_str = ", ".join(f"{k}: {v}" for k, v in sorted(res["by_ext"].items(), key=lambda kv: -kv[1]))
        print(f"  Formats                   : {ext_str}")
    print(f"  Skipped exact duplicates  : {res['skipped_duplicates']}")
    print(f"  Skipped < {args.min_kb} KB (SFX)  : {res['skipped_small_sfx']}")

    sample = res["applied"] if args.apply else res["planned"]
    if sample:
        by_folder: dict[str, int] = {}
        for item in sample:
            parent = str(Path(item["src"]).parent)
            by_folder[parent] = by_folder.get(parent, 0) + 1
        print("\nFolders containing loose music (top 15):")
        for folder, cnt in sorted(by_folder.items(), key=lambda kv: (-kv[1], kv[0]))[:15]:
            print(f"  {cnt:>4} track(s)  {folder}")

        print("\nTracks (showing up to 25):")
        for item in sample[:25]:
            print(f"  {Path(item['src'])}  -->  {item['dest']}")
        if len(sample) > 25:
            print(f"  ... and {len(sample) - 25} more track(s).")

    if not args.apply and res["found_unique"] > 0:
        print("\nDRY-RUN COMPLETE — no files were touched.")
        print("To copy safely (keep originals):  python3 scripts/gather-music.py --apply --copy --organize")
        print("To move & clean up loose files :  python3 scripts/gather-music.py --apply --move --organize")
    elif args.apply:
        print(f"\nDONE! {len(res['applied'])} track(s) {mode}d into {res['dest_dir']}.")
        print(f"Manifest saved to: {Path(res['dest_dir']) / '.gather-manifest.json'}")
    else:
        print("\nAll clear — no new loose music files found outside your destination folder.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
