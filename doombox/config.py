"""Persistent configuration and PBKDF2 Host PIN auth for DoomBox."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "doombox"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"


def hash_pin(pin: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, 120_000)
    return salt.hex(), digest.hex()


def verify_pin(pin: str, salt_hex: str, digest_hex: str) -> bool:
    if not salt_hex or not digest_hex:
        return False
    _, computed = hash_pin(pin, salt_hex)
    return hmac.compare_digest(computed, digest_hex)


class DoomBoxConfig:
    """Thread-safe JSON config store for DoomBox jukebox rules & Host PIN."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_CONFIG_PATH
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._defaults()
        self.load()

    @staticmethod
    def _defaults() -> dict[str, Any]:
        return {
            "jukebox_name": "DoomBox Hi-Fi Jukebox",
            "host_name": "Host",
            "music_dir": str(Path.home() / "Music"),
            "songs_per_turn": 2,
            "max_track_minutes": 12,
            "block_duplicates": True,
            "guest_queue_frozen": False,
            "auto_queue_fulfilled": True,
            "audio_device": "",
            "volume": 85,
            "pin_salt": "",
            "pin_hash": "",
        }

    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = self._defaults()
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                merged = self._defaults()
                if isinstance(raw, dict):
                    merged.update(raw)
                self._data = merged
            except (OSError, json.JSONDecodeError):
                self._data = self._defaults()

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            tmp.replace(self.path)

    def ensure_pin(self, explicit_pin: str | None = None) -> str | None:
        with self._lock:
            if explicit_pin:
                self.set_pin(explicit_pin)
                return explicit_pin
            if not self._data.get("pin_hash"):
                pin = "".join(str(secrets.randbelow(10)) for _ in range(4))
                self.set_pin(pin)
                return pin
            return None

    def set_pin(self, pin: str) -> None:
        clean = str(pin).strip()
        if len(clean) < 4 or len(clean) > 32:
            raise ValueError("Host PIN must be between 4 and 32 characters.")
        with self._lock:
            salt, digest = hash_pin(clean)
            self._data["pin_salt"] = salt
            self._data["pin_hash"] = digest
            self.save()

    def check_pin(self, pin: str) -> bool:
        with self._lock:
            return verify_pin(str(pin).strip(), self._data.get("pin_salt", ""), self._data.get("pin_hash", ""))

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def public_settings(self) -> dict[str, Any]:
        with self._lock:
            return {
                "jukebox_name": self._data.get("jukebox_name", "DoomBox Hi-Fi Jukebox"),
                "host_name": self._data.get("host_name", "Host"),
                "music_dir": self._data.get("music_dir", str(Path.home() / "Music")),
                "songs_per_turn": int(self._data.get("songs_per_turn", 2)),
                "max_track_minutes": int(self._data.get("max_track_minutes", 12)),
                "block_duplicates": bool(self._data.get("block_duplicates", True)),
                "guest_queue_frozen": bool(self._data.get("guest_queue_frozen", False)),
                "auto_queue_fulfilled": bool(self._data.get("auto_queue_fulfilled", True)),
                "audio_device": str(self._data.get("audio_device", "")),
                "volume": int(self._data.get("volume", 85)),
            }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "jukebox_name" in patch and str(patch["jukebox_name"]).strip():
                self._data["jukebox_name"] = str(patch["jukebox_name"]).strip()[:60]
            if "host_name" in patch and str(patch["host_name"]).strip():
                self._data["host_name"] = str(patch["host_name"]).strip()[:32]
            if "music_dir" in patch and str(patch["music_dir"]).strip():
                self._data["music_dir"] = str(Path(str(patch["music_dir"]).strip()).expanduser())
            if "songs_per_turn" in patch:
                self._data["songs_per_turn"] = max(1, min(5, int(patch["songs_per_turn"])))
            if "max_track_minutes" in patch:
                self._data["max_track_minutes"] = max(0, min(60, int(patch["max_track_minutes"])))
            if "block_duplicates" in patch:
                self._data["block_duplicates"] = bool(patch["block_duplicates"])
            if "guest_queue_frozen" in patch:
                self._data["guest_queue_frozen"] = bool(patch["guest_queue_frozen"])
            if "auto_queue_fulfilled" in patch:
                self._data["auto_queue_fulfilled"] = bool(patch["auto_queue_fulfilled"])
            if "audio_device" in patch:
                self._data["audio_device"] = str(patch["audio_device"]).strip()
            if "volume" in patch:
                self._data["volume"] = max(0, min(100, int(patch["volume"])))
            self.save()
            return self.public_settings()
