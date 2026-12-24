"""Auto-watching local lossless music library indexer (SQLite + pure-Python FLAC/ID3/WAV tags)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
import wave
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

AUDIO_EXTENSIONS = {
    ".flac",
    ".wav",
    ".aiff",
    ".aif",
    ".alac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".opus",
    ".wv",
    ".aac",
}

LOSSLESS_EXTENSIONS = {".flac", ".wav", ".aiff", ".aif", ".alac", ".wv"}

TRACK_PREFIX_RE = re.compile(r"^\s*\d{1,3}[\s._-]+")


@dataclass
class Track:
    track_id: str
    path: str
    title: str
    artist: str
    album: str
    genre: str
    duration_sec: float
    sample_rate: int
    bit_depth: int
    fmt: str
    is_lossless: bool
    is_hires: bool
    has_art: bool
    mtime: float
    size: int

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["quality_badge"] = (
            f"HI-RES {self.bit_depth}/{self.sample_rate // 1000}k"
            if self.is_hires
            else ("LOSSLESS" if self.is_lossless else self.fmt.upper())
        )
        return d


def _parse_filename_fallback(path: Path) -> tuple[str, str, str]:
    """Infer (artist, title, album) cleanly from filename/parent folders when tags are absent."""
    stem = TRACK_PREFIX_RE.sub("", path.stem).strip()
    album = path.parent.name if path.parent.name.lower() not in ("music", "downloads", "audio", "") else "Single"
    if " - " in stem:
        parts = stem.split(" - ", 1)
        return parts[0].strip() or "Unknown Artist", parts[1].strip() or stem, album
    artist = path.parent.parent.name if path.parent.parent.name.lower() not in ("music", "home", "") else "Unknown Artist"
    return artist, stem or path.name, album


def _parse_flac_metadata(path: Path) -> dict[str, Any]:
    """Pure-Python FLAC STREAMINFO + VORBIS_COMMENT + PICTURE metadata reader."""
    meta: dict[str, Any] = {}
    try:
        with path.open("rb") as f:
            if f.read(4) != b"fLaC":
                return meta
            while True:
                hdr = f.read(4)
                if len(hdr) < 4:
                    break
                is_last = bool(hdr[0] & 0x80)
                block_type = hdr[0] & 0x7F
                length = int.from_bytes(hdr[1:4], "big")
                if block_type == 0 and length >= 34:
                    data = f.read(length)
                    packed = int.from_bytes(data[10:18], "big")
                    sr = (packed >> 44) & 0xFFFFF
                    bps = ((packed >> 36) & 0x1F) + 1
                    total_samples = packed & 0xFFFFFFFFF
                    meta["sample_rate"] = sr
                    meta["bit_depth"] = bps
                    if sr > 0 and total_samples > 0:
                        meta["duration_sec"] = round(total_samples / float(sr), 2)
                elif block_type == 4 and length <= 2 * 1024 * 1024:
                    data = f.read(length)
                    pos = 0
                    if len(data) >= 4:
                        vlen = struct.unpack("<I", data[0:4])[0]
                        pos = 4 + vlen
                        if pos + 4 <= len(data):
                            count = struct.unpack("<I", data[pos : pos + 4])[0]
                            pos += 4
                            for _ in range(min(count, 256)):
                                if pos + 4 > len(data):
                                    break
                                clen = struct.unpack("<I", data[pos : pos + 4])[0]
                                pos += 4
                                comment = data[pos : pos + clen].decode("utf-8", errors="ignore")
                                pos += clen
                                if "=" in comment:
                                    k, v = comment.split("=", 1)
                                    kl = k.strip().lower()
                                    if kl in ("title", "artist", "album", "genre") and v.strip():
                                        meta.setdefault(kl, v.strip())
                elif block_type == 6 and length <= 10 * 1024 * 1024:
                    # Embedded PICTURE block (album cover art)
                    meta["has_art"] = True
                    f.seek(length, os.SEEK_CUR)
                else:
                    f.seek(length, os.SEEK_CUR)
                if is_last:
                    break
    except OSError:
        pass
    return meta


def extract_flac_art(path: Path) -> tuple[bytes, str] | None:
    """Extract embedded cover art bytes and MIME type from a FLAC PICTURE block."""
    try:
        with path.open("rb") as f:
            if f.read(4) != b"fLaC":
                return None
            while True:
                hdr = f.read(4)
                if len(hdr) < 4:
                    break
                is_last = bool(hdr[0] & 0x80)
                block_type = hdr[0] & 0x7F
                length = int.from_bytes(hdr[1:4], "big")
                if block_type == 6 and 32 <= length <= 8 * 1024 * 1024:
                    data = f.read(length)
                    pos = 4
                    mime_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4
                    mime = data[pos : pos + mime_len].decode("ascii", errors="ignore") or "image/jpeg"
                    pos += mime_len
                    desc_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4 + desc_len + 16
                    img_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4
                    img = data[pos : pos + img_len]
                    if img:
                        return img, mime
                else:
                    f.seek(length, os.SEEK_CUR)
                if is_last:
                    break
    except OSError:
        return None
    return None


def _parse_id3v2_metadata(path: Path) -> dict[str, Any]:
    """Lightweight pure-Python ID3v2.3/v2.4 parser for MP3 title/artist/album/genre."""
    meta: dict[str, Any] = {}
    try:
        with path.open("rb") as f:
            hdr = f.read(10)
            if len(hdr) < 10 or hdr[0:3] != b"ID3":
                return meta
            ver = hdr[3]
            tag_size = (
                ((hdr[6] & 0x7F) << 21)
                | ((hdr[7] & 0x7F) << 14)
                | ((hdr[8] & 0x7F) << 7)
                | (hdr[9] & 0x7F)
            )
            raw = f.read(min(tag_size, 512 * 1024))
        pos = 0
        frame_map = {"TIT2": "title", "TPE1": "artist", "TALB": "album", "TCON": "genre"}
        while pos + 10 <= len(raw):
            fid = raw[pos : pos + 4].decode("ascii", errors="ignore")
            if not fid or fid[0] == "\x00":
                break
            if ver == 4:
                fsize = (
                    ((raw[pos + 4] & 0x7F) << 21)
                    | ((raw[pos + 5] & 0x7F) << 14)
                    | ((raw[pos + 6] & 0x7F) << 7)
                    | (raw[pos + 7] & 0x7F)
                )
            else:
                fsize = int.from_bytes(raw[pos + 4 : pos + 8], "big")
            pos += 10
            if fsize <= 0 or pos + fsize > len(raw):
                break
            body = raw[pos : pos + fsize]
            pos += fsize
            if fid == "APIC":
                meta["has_art"] = True
            elif fid in frame_map and body:
                enc = body[0]
                payload = body[1:]
                if enc == 0:
                    txt = payload.decode("latin-1", errors="ignore")
                elif enc == 1:
                    txt = payload.decode("utf-16", errors="ignore")
                elif enc == 2:
                    txt = payload.decode("utf-16-be", errors="ignore")
                else:
                    txt = payload.decode("utf-8", errors="ignore")
                txt = txt.replace("\x00", "").strip()
                if txt:
                    meta[frame_map[fid]] = txt
    except OSError:
        pass
    return meta


def _probe_with_ffprobe(path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
        fmt_info = data.get("format") or {}
        tags = {str(k).lower(): str(v).strip() for k, v in (fmt_info.get("tags") or {}).items() if v}
        audio_stream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), {})
        has_pic = any(
            s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") == 1
            for s in data.get("streams") or []
        )
        out: dict[str, Any] = {}
        for k in ("title", "artist", "album", "genre"):
            if tags.get(k):
                out[k] = tags[k]
        if fmt_info.get("duration"):
            out["duration_sec"] = round(float(fmt_info["duration"]), 2)
        if audio_stream.get("sample_rate"):
            out["sample_rate"] = int(audio_stream["sample_rate"])
        bits = audio_stream.get("bits_per_raw_sample") or audio_stream.get("bits_per_sample")
        if bits and str(bits).isdigit() and int(bits) > 0:
            out["bit_depth"] = int(bits)
        if has_pic:
            out["has_art"] = True
        return out
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return {}


def inspect_track_file(path: Path) -> Track:
    """Read metadata for a local audio file using pure Python parsers + optional ffprobe."""
    st = path.stat()
    ext = path.suffix.lower()
    fallback_artist, fallback_title, fallback_album = _parse_filename_fallback(path)

    meta: dict[str, Any] = {}
    if ext == ".flac":
        meta.update(_parse_flac_metadata(path))
    elif ext == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                sr = wf.getframerate()
                meta["sample_rate"] = sr
                meta["bit_depth"] = wf.getsampwidth() * 8
                meta["duration_sec"] = round(wf.getnframes() / float(max(1, sr)), 2)
        except (OSError, wave.Error):
            pass
    elif ext == ".mp3":
        meta.update(_parse_id3v2_metadata(path))

    if not meta.get("duration_sec") or not meta.get("title"):
        probe = _probe_with_ffprobe(path)
        for k, v in probe.items():
            meta.setdefault(k, v)

    sr = int(meta.get("sample_rate") or 44100)
    bit_depth = int(meta.get("bit_depth") or (16 if ext in LOSSLESS_EXTENSIONS else 0))
    duration_sec = float(meta.get("duration_sec") or 0.0)
    is_lossless = ext in LOSSLESS_EXTENSIONS
    is_hires = is_lossless and (sr >= 88200 or bit_depth >= 24)
    tid = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:16]

    return Track(
        track_id=tid,
        path=str(path.resolve()),
        title=str(meta.get("title") or fallback_title),
        artist=str(meta.get("artist") or fallback_artist),
        album=str(meta.get("album") or fallback_album),
        genre=str(meta.get("genre") or ""),
        duration_sec=duration_sec,
        sample_rate=sr,
        bit_depth=bit_depth,
        fmt=ext.lstrip(".") or "audio",
        is_lossless=is_lossless,
        is_hires=is_hires,
        has_art=bool(meta.get("has_art", False)),
        mtime=float(st.st_mtime),
        size=int(st.st_size),
    )


def demo_tracks() -> list[Track]:
    """Curated demo Hi-Fi catalog for previewing DoomBox without local audio files."""
    raw = [
        ("N.I.B.", "Black Sabbath", "Black Sabbath (Remastered)", "Rock", 367, 96000, 24, "flac"),
        ("Paranoid", "Black Sabbath", "Paranoid", "Rock", 172, 96000, 24, "flac"),
        ("Dreams", "Fleetwood Mac", "Rumours", "Classic Rock", 257, 96000, 24, "flac"),
        ("The Chain", "Fleetwood Mac", "Rumours", "Classic Rock", 270, 96000, 24, "flac"),
        ("Giorgio by Moroder", "Daft Punk", "Random Access Memories", "Electronic", 544, 88200, 24, "flac"),
        ("Instant Crush", "Daft Punk", "Random Access Memories", "Electronic", 337, 88200, 24, "flac"),
        ("Midnight City", "M83", "Hurry Up, We're Dreaming", "Synthwave", 243, 44100, 16, "flac"),
        ("Teardrop", "Massive Attack", "Mezzanine", "Trip-Hop", 330, 96000, 24, "flac"),
        ("Angel", "Massive Attack", "Mezzanine", "Trip-Hop", 379, 96000, 24, "flac"),
        ("Time", "Pink Floyd", "The Dark Side of the Moon", "Prog Rock", 413, 96000, 24, "flac"),
        ("Money", "Pink Floyd", "The Dark Side of the Moon", "Prog Rock", 382, 96000, 24, "flac"),
        ("Pneuma", "Tool", "Fear Inoculum", "Metal", 713, 96000, 24, "flac"),
        ("Schism", "Tool", "Lateralus", "Metal", 407, 44100, 16, "flac"),
        ("Aja", "Steely Dan", "Aja", "Jazz Rock", 479, 192000, 24, "flac"),
        ("Peg", "Steely Dan", "Aja", "Jazz Rock", 237, 192000, 24, "flac"),
        ("Nude", "Radiohead", "In Rainbows", "Alternative", 255, 44100, 16, "flac"),
        ("Weird Fishes / Arpeggi", "Radiohead", "In Rainbows", "Alternative", 318, 44100, 16, "flac"),
        ("Rapp Snitch Knishes", "MF DOOM", "MM..FOOD", "Hip-Hop", 172, 44100, 16, "flac"),
    ]
    tracks: list[Track] = []
    for title, artist, album, genre, dur, sr, bits, fmt in raw:
        tid = hashlib.sha1(f"demo:{artist}:{title}".encode("utf-8")).hexdigest()[:16]
        tracks.append(
            Track(
                track_id=tid,
                path=f"demo://{tid}",
                title=title,
                artist=artist,
                album=album,
                genre=genre,
                duration_sec=float(dur),
                sample_rate=sr,
                bit_depth=bits,
                fmt=fmt,
                is_lossless=True,
                is_hires=(sr >= 88200 or bits >= 24),
                has_art=False,
                mtime=0.0,
                size=0,
            )
        )
    return tracks


class MusicLibrary:
    """SQLite-backed auto-watching local music catalog."""

    def __init__(
        self,
        music_dir: Path | str,
        db_path: Path | str,
        demo: bool = False,
        on_tracks_added: Callable[[list[Track]], None] | None = None,
    ) -> None:
        self.music_dir = Path(music_dir).expanduser()
        self.db_path = Path(db_path)
        self.demo = demo
        self.on_tracks_added = on_tracks_added
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._last_scan_ts: float = 0.0
        self._tracks: dict[str, Track] = {}
        self._init_db()
        if demo:
            for t in demo_tracks():
                self._tracks[t.track_id] = t
            self._last_scan_ts = time.time()
        else:
            self._load_cached()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracks (
                    track_id TEXT PRIMARY KEY,
                    path TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    album TEXT NOT NULL,
                    genre TEXT NOT NULL,
                    duration_sec REAL NOT NULL,
                    sample_rate INTEGER NOT NULL,
                    bit_depth INTEGER NOT NULL,
                    fmt TEXT NOT NULL,
                    is_lossless INTEGER NOT NULL,
                    is_hires INTEGER NOT NULL,
                    has_art INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def _load_cached(self) -> None:
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT track_id, path, title, artist, album, genre, duration_sec, sample_rate, "
                "bit_depth, fmt, is_lossless, is_hires, has_art, mtime, size FROM tracks"
            ).fetchall()
            self._tracks = {}
            for r in rows:
                t = Track(
                    track_id=r[0],
                    path=r[1],
                    title=r[2],
                    artist=r[3],
                    album=r[4],
                    genre=r[5],
                    duration_sec=float(r[6]),
                    sample_rate=int(r[7]),
                    bit_depth=int(r[8]),
                    fmt=r[9],
                    is_lossless=bool(r[10]),
                    is_hires=bool(r[11]),
                    has_art=bool(r[12]),
                    mtime=float(r[13]),
                    size=int(r[14]),
                )
                if Path(t.path).is_file():
                    self._tracks[t.track_id] = t

    def set_music_dir(self, new_dir: Path | str) -> None:
        with self._lock:
            self.music_dir = Path(new_dir).expanduser()
        self.scan()

    def scan(self) -> dict[str, int]:
        """Incrementally scan music_dir, indexing new/modified files and pruning deleted ones."""
        if self.demo:
            self._last_scan_ts = time.time()
            return {"total": len(self._tracks), "added": 0, "removed": 0}

        if not self.music_dir.exists():
            self._last_scan_ts = time.time()
            return {"total": len(self._tracks), "added": 0, "removed": 0}

        discovered_paths: dict[str, tuple[float, int]] = {}
        for root, dirs, files in os.walk(self.music_dir):
            # Skip hidden directories (.git, .Trash, etc.)
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in files:
                if fn.startswith("."):
                    continue
                p = Path(root) / fn
                if p.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                try:
                    st = p.stat()
                    discovered_paths[str(p.resolve())] = (float(st.st_mtime), int(st.st_size))
                except OSError:
                    continue

        with self._lock:
            by_path = {t.path: t for t in self._tracks.values()}
            new_tracks: list[Track] = []
            updated_tracks: list[Track] = []

            for fpath, (mtime, size) in discovered_paths.items():
                existing = by_path.get(fpath)
                if existing and abs(existing.mtime - mtime) < 0.01 and existing.size == size:
                    continue
                try:
                    track = inspect_track_file(Path(fpath))
                except OSError:
                    continue
                self._tracks[track.track_id] = track
                if existing is None:
                    new_tracks.append(track)
                else:
                    updated_tracks.append(track)

            removed_ids = [tid for tid, t in self._tracks.items() if t.path not in discovered_paths]
            for tid in removed_ids:
                self._tracks.pop(tid, None)

            if new_tracks or updated_tracks or removed_ids:
                with closing(sqlite3.connect(self.db_path)) as conn:
                    for tid in removed_ids:
                        conn.execute("DELETE FROM tracks WHERE track_id = ?", (tid,))
                    for t in new_tracks + updated_tracks:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO tracks (
                                track_id, path, title, artist, album, genre, duration_sec,
                                sample_rate, bit_depth, fmt, is_lossless, is_hires, has_art, mtime, size
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                t.track_id,
                                t.path,
                                t.title,
                                t.artist,
                                t.album,
                                t.genre,
                                t.duration_sec,
                                t.sample_rate,
                                t.bit_depth,
                                t.fmt,
                                int(t.is_lossless),
                                int(t.is_hires),
                                int(t.has_art),
                                t.mtime,
                                t.size,
                            ),
                        )
                    conn.commit()
            self._last_scan_ts = time.time()
            total = len(self._tracks)

        if new_tracks and self.on_tracks_added:
            try:
                self.on_tracks_added(new_tracks)
            except Exception:
                pass

        return {"total": total, "added": len(new_tracks), "removed": len(removed_ids)}

    def start_watcher(self, interval_sec: float = 4.0) -> None:
        if self.demo or (self._watcher_thread and self._watcher_thread.is_alive()):
            return
        self._stop_event.clear()

        def _loop() -> None:
            self.scan()
            while not self._stop_event.wait(interval_sec):
                try:
                    self.scan()
                except Exception:
                    pass

        self._watcher_thread = threading.Thread(target=_loop, name="doombox-library-watcher", daemon=True)
        self._watcher_thread.start()

    def stop_watcher(self) -> None:
        self._stop_event.set()
        if self._watcher_thread and self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=2.0)

    def get_track(self, track_id: str) -> Track | None:
        with self._lock:
            return self._tracks.get(track_id)

    def add_demo_track(self, title: str, artist: str, album: str = "Live Drop") -> Track:
        """Demo helper: simulate dropping a requested lossless track into the music folder."""
        tid = hashlib.sha1(f"demo-drop:{artist}:{title}:{time.time()}".encode("utf-8")).hexdigest()[:16]
        t = Track(
            track_id=tid,
            path=f"demo://{tid}",
            title=title.strip() or "Untitled",
            artist=artist.strip() or "Unknown Artist",
            album=album,
            genre="Added Live",
            duration_sec=242.0,
            sample_rate=96000,
            bit_depth=24,
            fmt="flac",
            is_lossless=True,
            is_hires=True,
            has_art=False,
            mtime=time.time(),
            size=42_000_000,
        )
        with self._lock:
            self._tracks[t.track_id] = t
        if self.on_tracks_added:
            self.on_tracks_added([t])
        return t

    def search(self, query: str = "", artist: str = "", limit: int = 80) -> list[dict[str, Any]]:
        q_tokens = [tok for tok in re.split(r"\s+", query.strip().lower()) if tok]
        artist_l = artist.strip().lower()
        with self._lock:
            items = list(self._tracks.values())

        results: list[tuple[int, Track]] = []
        for t in items:
            if artist_l and t.artist.lower() != artist_l:
                continue
            if not q_tokens:
                results.append((0, t))
                continue
            hay = f"{t.title} {t.artist} {t.album} {t.genre} {Path(t.path).stem}".lower()
            if all(tok in hay for tok in q_tokens):
                # Boost title/artist prefix matches to the top
                score = 0
                if t.title.lower().startswith(q_tokens[0]):
                    score -= 3
                if t.artist.lower().startswith(q_tokens[0]):
                    score -= 2
                results.append((score, t))

        results.sort(key=lambda pair: (pair[0], pair[1].artist.lower(), pair[1].title.lower()))
        return [t.to_dict() for _, t in results[:limit]]

    def artists(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        with self._lock:
            for t in self._tracks.values():
                counts[t.artist] = counts.get(t.artist, 0) + 1
        return [{"artist": a, "count": c} for a, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = len(self._tracks)
            hires = sum(1 for t in self._tracks.values() if t.is_hires)
            lossless = sum(1 for t in self._tracks.values() if t.is_lossless)
            artist_count = len({t.artist.lower() for t in self._tracks.values()})
        return {
            "music_dir": str(self.music_dir),
            "total_tracks": total,
            "lossless_tracks": lossless,
            "hires_tracks": hires,
            "artists": artist_count,
            "last_scan_ts": self._last_scan_ts,
        }

    def get_cover_art(self, track_id: str) -> tuple[bytes, str] | None:
        track = self.get_track(track_id)
        if not track or self.demo or not track.has_art:
            return None
        p = Path(track.path)
        if p.suffix.lower() == ".flac":
            return extract_flac_art(p)
        return None
