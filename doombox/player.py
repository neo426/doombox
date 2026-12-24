"""Local lossless audio playback engine for DoomBox (mpv IPC / ffplay / Demo clock)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .config import DoomBoxConfig
from .scheduler import QueueItem, RoundRobinScheduler


class JukeboxPlayer:
    """Drives local lossless playback (mpv/ffplay) and auto-advances round-robin turns."""

    def __init__(
        self,
        config: DoomBoxConfig,
        scheduler: RoundRobinScheduler,
        demo: bool = False,
    ) -> None:
        self.config = config
        self.scheduler = scheduler
        self.demo = demo
        self._lock = threading.RLock()
        self._mpv_bin = None if demo else shutil.which("mpv")
        self._ffplay_bin = None if demo else shutil.which("ffplay")
        self._proc: subprocess.Popen[Any] | None = None
        self._ipc_path: str = ""
        self._paused: bool = False
        self._started_at: float = 0.0
        self._elapsed_accum: float = 0.0
        self._stop_event = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._volume: int = int(config.get("volume", 85))

    @property
    def backend(self) -> str:
        if self.demo:
            return "demo"
        if self._mpv_bin:
            return "mpv"
        if self._ffplay_bin:
            return "ffplay"
        return "simulated"

    def start(self) -> None:
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._stop_event.clear()
        self._monitor_thread = threading.Thread(target=self._loop, name="doombox-player-loop", daemon=True)
        self._monitor_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._kill_proc()
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=2.0)

    def _kill_proc(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            ipc = self._ipc_path
            self._ipc_path = ""
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if ipc and os.path.exists(ipc):
            try:
                os.unlink(ipc)
            except OSError:
                pass

    def _send_mpv_ipc(self, command: list[Any]) -> bool:
        if not self._ipc_path or sys.platform == "win32" or not os.path.exists(self._ipc_path):
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.8)
                s.connect(self._ipc_path)
                payload = (json.dumps({"command": command}) + "\n").encode("utf-8")
                s.sendall(payload)
            return True
        except OSError:
            return False

    def _start_item(self, item: QueueItem) -> None:
        self._kill_proc()
        path = str(item.track.get("path", ""))
        with self._lock:
            self._paused = False
            self._elapsed_accum = 0.0
            self._started_at = time.time()

        if self.demo or path.startswith("demo://"):
            return

        audio_dev = str(self.config.get("audio_device") or "").strip()
        vol = int(self.config.get("volume", self._volume))

        if self._mpv_bin:
            ipc_file = ""
            cmd = [
                self._mpv_bin,
                "--no-video",
                "--really-quiet",
                f"--volume={vol}",
            ]
            if sys.platform != "win32":
                ipc_file = os.path.join(tempfile.gettempdir(), f"doombox-mpv-{os.getpid()}-{int(time.time()*1000)}.sock")
                cmd.append(f"--input-ipc-server={ipc_file}")
            if audio_dev:
                cmd.append(f"--audio-device={audio_dev}")
            cmd.append(path)
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self._lock:
                    self._proc = proc
                    self._ipc_path = ipc_file
                return
            except OSError:
                pass

        if self._ffplay_bin:
            cmd = [self._ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(vol), path]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self._lock:
                    self._proc = proc
            except OSError:
                pass

    def _loop(self) -> None:
        while not self._stop_event.wait(0.4):
            try:
                self._tick()
            except Exception:
                pass

    def _tick(self) -> None:
        cur = self.scheduler.now_playing()
        if cur is None:
            nxt = self.scheduler.pop_next()
            if nxt is not None:
                self._start_item(nxt)
            return

        with self._lock:
            proc = self._proc
            paused = self._paused

        if proc is not None:
            if proc.poll() is not None:
                # Track finished playing! Advance automatically to next turn.
                nxt = self.scheduler.pop_next()
                if nxt is not None:
                    self._start_item(nxt)
                else:
                    self._kill_proc()
            return

        # Demo or headless simulation mode: advance when duration elapses
        if not paused:
            dur = float(cur.track.get("duration_sec") or 180.0)
            sim_dur = min(dur, 45.0) if self.demo else dur
            if self.elapsed_seconds() >= sim_dur:
                nxt = self.scheduler.pop_next()
                if nxt is not None:
                    self._start_item(nxt)

    def ensure_playing(self) -> None:
        """Immediately kick off playback if idle and a song was just queued."""
        if self.scheduler.now_playing() is None:
            nxt = self.scheduler.pop_next()
            if nxt is not None:
                self._start_item(nxt)

    def skip(self) -> QueueItem | None:
        self._kill_proc()
        nxt = self.scheduler.pop_next()
        if nxt is not None:
            self._start_item(nxt)
            self.scheduler.log_event("skip", f"Skipped to: {nxt.track.get('artist')} — {nxt.track.get('title')}")
        else:
            self.scheduler.log_event("skip", "Skipped track — queue is now empty.")
        return nxt

    def toggle_pause(self) -> bool:
        with self._lock:
            if self.scheduler.now_playing() is None:
                return False
            if self._paused:
                self._paused = False
                self._started_at = time.time()
                self._send_mpv_ipc(["set_property", "pause", False])
            else:
                self._elapsed_accum += max(0.0, time.time() - self._started_at)
                self._paused = True
                self._send_mpv_ipc(["set_property", "pause", True])
            return self._paused

    def set_volume(self, percent: int) -> int:
        clamped = max(0, min(100, int(percent)))
        with self._lock:
            self._volume = clamped
        self.config.update_settings({"volume": clamped})
        self._send_mpv_ipc(["set_property", "volume", clamped])
        return clamped

    def elapsed_seconds(self) -> float:
        with self._lock:
            if self.scheduler.now_playing() is None:
                return 0.0
            if self._paused:
                return round(self._elapsed_accum, 1)
            return round(self._elapsed_accum + max(0.0, time.time() - self._started_at), 1)

    def status(self) -> dict[str, Any]:
        cur = self.scheduler.now_playing()
        dur = float(cur.track.get("duration_sec") or 0.0) if cur else 0.0
        elapsed = min(dur, self.elapsed_seconds()) if dur > 0 else self.elapsed_seconds()
        return {
            "backend": self.backend,
            "playing": bool(cur is not None and not self._paused),
            "paused": bool(cur is not None and self._paused),
            "elapsed_sec": elapsed,
            "duration_sec": dur,
            "volume": self._volume,
            "mpv_available": bool(self._mpv_bin),
            "ffplay_available": bool(self._ffplay_bin),
        }
