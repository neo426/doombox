"""HTTP API and static server for DoomBox standalone TouchTunes Jukebox."""

from __future__ import annotations

import json
import mimetypes
import secrets
import socket
import threading
import time
from collections import defaultdict
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import DoomBoxConfig
from .library import MusicLibrary
from .player import JukeboxPlayer
from .scheduler import RoundRobinScheduler

HOST_COOKIE = "doombox_host_session"
SESSION_TTL_SEC = 60 * 60 * 24 * 7


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class DoomBoxApp:
    """Container coordinating config, auto-watching library, round-robin scheduler, and player."""

    def __init__(
        self,
        config: DoomBoxConfig,
        library: MusicLibrary,
        scheduler: RoundRobinScheduler,
        player: JukeboxPlayer,
        web_dir: Path,
        port: int = 8770,
        demo: bool = False,
    ) -> None:
        self.config = config
        self.library = library
        self.scheduler = scheduler
        self.player = player
        self.web_dir = web_dir
        self.port = port
        self.demo = demo
        self._sessions: dict[str, float] = {}
        self._failed_logins: dict[str, list[float]] = defaultdict(list)
        self._auth_lock = threading.Lock()

    def create_session(self) -> str:
        tok = secrets.token_urlsafe(24)
        with self._auth_lock:
            self._sessions[tok] = time.time() + SESSION_TTL_SEC
        return tok

    def validate_session(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.time()
        with self._auth_lock:
            exp = self._sessions.get(token)
            if not exp or now > exp:
                self._sessions.pop(token, None)
                return False
            return True

    def revoke_session(self, token: str | None) -> None:
        if token:
            with self._auth_lock:
                self._sessions.pop(token, None)

    def check_rate_limit(self, ip: str) -> bool:
        now = time.time()
        with self._auth_lock:
            recent = [t for t in self._failed_logins[ip] if now - t < 60.0]
            self._failed_logins[ip] = recent
            return len(recent) < 6

    def record_failed_login(self, ip: str) -> None:
        with self._auth_lock:
            self._failed_logins[ip].append(time.time())

    def state_payload(self, is_host: bool) -> dict[str, Any]:
        lan_ip = get_lan_ip()
        kiosk_url = f"http://{lan_ip}:{self.port}"
        return {
            "demo": self.demo,
            "is_host": is_host,
            "kiosk_url": kiosk_url,
            "settings": self.config.public_settings(),
            "library": self.library.stats(),
            "player": self.player.status(),
            "jukebox": self.scheduler.snapshot(),
        }


def make_handler(app: DoomBoxApp) -> type[BaseHTTPRequestHandler]:
    class DoomBoxHandler(BaseHTTPRequestHandler):
        server_version = "DoomBox/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _extract_token(self) -> str | None:
            hdr = self.headers.get("X-DoomBox-Token")
            if hdr:
                return hdr.strip()
            cookie_hdr = self.headers.get("Cookie")
            if cookie_hdr:
                c = SimpleCookie()
                c.load(cookie_hdr)
                if HOST_COOKIE in c:
                    return c[HOST_COOKIE].value
            return None

        def _is_host(self) -> bool:
            return app.validate_session(self._extract_token())

        def _send_json(
            self,
            payload: dict[str, Any],
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            if length > 65536:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw) if raw.strip() else {}
            if not isinstance(data, dict):
                raise ValueError("Body must be a JSON object")
            return data

        def _serve_static(self, req_path: str) -> None:
            clean = req_path.lstrip("/") or "index.html"
            target = (app.web_dir / clean).resolve()
            root = app.web_dir.resolve()
            if not str(target).startswith(str(root)) or not target.is_file():
                target = root / "index.html"
            if not target.is_file():
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/jukebox/state":
                self._send_json(app.state_payload(is_host=self._is_host()))
                return

            if path == "/api/jukebox/library":
                q = (qs.get("q") or [""])[0]
                artist = (qs.get("artist") or [""])[0]
                limit = int((qs.get("limit") or ["80"])[0])
                self._send_json(
                    {
                        "tracks": app.library.search(query=q, artist=artist, limit=max(1, min(300, limit))),
                        "artists": app.library.artists()[:40],
                        "stats": app.library.stats(),
                    }
                )
                return

            if path.startswith("/api/jukebox/art/"):
                tid = path.rsplit("/", 1)[-1]
                art = app.library.get_cover_art(tid)
                if not art:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.end_headers()
                    return
                img, mime = art
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(img)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(img)
                return

            if path.startswith("/api/"):
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            client_ip = self.client_address[0] if self.client_address else "unknown"

            try:
                body = self._read_json()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            # Guest-accessible endpoints (no Host PIN needed — sandboxed strictly to jukebox requests!)
            if path == "/api/jukebox/queue":
                track_id = str(body.get("track_id", "")).strip()
                requester = str(body.get("requester", "Guest")).strip()
                priority = bool(body.get("priority", False)) and self._is_host()
                track = app.library.get_track(track_id)
                if not track:
                    self._send_json({"error": "Track not found in library."}, HTTPStatus.NOT_FOUND)
                    return
                try:
                    item = app.scheduler.enqueue(
                        track,
                        requester=requester,
                        is_host=self._is_host(),
                        priority=priority,
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.player.ensure_playing()
                self._send_json({"ok": True, "item": item.to_dict(), "state": app.state_payload(self._is_host())})
                return

            if path == "/api/jukebox/request-missing":
                requester = str(body.get("requester", "Guest")).strip()
                query = str(body.get("query", "")).strip()
                artist = str(body.get("artist", "")).strip()
                title = str(body.get("title", "")).strip()
                try:
                    req = app.scheduler.submit_missing_request(requester, query, artist=artist, title=title)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"ok": True, "request": req.to_dict(), "state": app.state_payload(self._is_host())})
                return

            if path == "/api/host/login":
                if not app.check_rate_limit(client_ip):
                    self._send_json({"error": "Too many PIN attempts. Wait 60s."}, HTTPStatus.TOO_MANY_REQUESTS)
                    return
                pin = str(body.get("pin", ""))
                if not app.config.check_pin(pin):
                    app.record_failed_login(client_ip)
                    self._send_json({"error": "Incorrect Host PIN."}, HTTPStatus.UNAUTHORIZED)
                    return
                token = app.create_session()
                cookie = f"{HOST_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL_SEC}"
                self._send_json(
                    {"ok": True, "token": token, "state": app.state_payload(True)},
                    extra_headers={"Set-Cookie": cookie},
                )
                return

            if path == "/api/host/logout":
                app.revoke_session(self._extract_token())
                cookie = f"{HOST_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                self._send_json({"ok": True, "state": app.state_payload(False)}, extra_headers={"Set-Cookie": cookie})
                return

            # Everything below requires Host PIN ("Latverian Control")
            if not self._is_host():
                self._send_json({"error": "Host PIN required."}, HTTPStatus.UNAUTHORIZED)
                return

            if path == "/api/host/skip":
                app.player.skip()
                self._send_json({"ok": True, "state": app.state_payload(True)})
                return

            if path == "/api/host/pause":
                paused = app.player.toggle_pause()
                self._send_json({"ok": True, "paused": paused, "state": app.state_payload(True)})
                return

            if path == "/api/host/volume":
                vol = app.player.set_volume(int(body.get("volume", 85)))
                self._send_json({"ok": True, "volume": vol, "state": app.state_payload(True)})
                return

            if path == "/api/host/veto":
                qid = str(body.get("queue_id", "")).strip()
                ok = app.scheduler.remove_item(qid, actor=str(app.config.get("host_name", "Host")))
                self._send_json({"ok": ok, "state": app.state_payload(True)})
                return

            if path == "/api/host/promote":
                qid = str(body.get("queue_id", "")).strip()
                ok = app.scheduler.promote_to_priority(qid)
                self._send_json({"ok": ok, "state": app.state_payload(True)})
                return

            if path == "/api/host/clear-guests":
                removed = app.scheduler.clear_guest_queues()
                self._send_json({"ok": True, "removed": removed, "state": app.state_payload(True)})
                return

            if path == "/api/host/dismiss-request":
                rid = str(body.get("request_id", "")).strip()
                ok = app.scheduler.dismiss_missing_request(rid)
                self._send_json({"ok": ok, "state": app.state_payload(True)})
                return

            if path == "/api/host/rescan":
                res = app.library.scan()
                self._send_json({"ok": True, "scan": res, "state": app.state_payload(True)})
                return

            if path == "/api/host/settings":
                prev_dir = str(app.config.get("music_dir", ""))
                updated = app.config.update_settings(body)
                if updated["music_dir"] != prev_dir:
                    app.library.set_music_dir(updated["music_dir"])
                self._send_json({"ok": True, "settings": updated, "state": app.state_payload(True)})
                return

            if path == "/api/host/demo-drop" and app.demo:
                title = str(body.get("title", "New Track")).strip()
                artist = str(body.get("artist", "Artist")).strip()
                track = app.library.add_demo_track(title=title, artist=artist)
                app.player.ensure_playing()
                self._send_json({"ok": True, "track": track.to_dict(), "state": app.state_payload(True)})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return DoomBoxHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8770,
    music_dir: Path | str | None = None,
    config_path: Path | str | None = None,
    explicit_pin: str | None = None,
    demo: bool = False,
) -> tuple[ThreadingHTTPServer, DoomBoxApp, str | None]:
    config = DoomBoxConfig(config_path)
    if music_dir:
        config.update_settings({"music_dir": str(music_dir)})
    new_pin = config.ensure_pin("2187" if (demo and not explicit_pin and not config.get("pin_hash")) else explicit_pin)

    scheduler = RoundRobinScheduler(config)
    db_path = config.path.parent / "library.db"
    library = MusicLibrary(
        music_dir=config.get("music_dir", str(Path.home() / "Music")),
        db_path=db_path,
        demo=demo,
        on_tracks_added=scheduler.match_new_tracks,
    )
    player = JukeboxPlayer(config=config, scheduler=scheduler, demo=demo)
    web_dir = Path(__file__).resolve().parent.parent / "web"
    app = DoomBoxApp(
        config=config,
        library=library,
        scheduler=scheduler,
        player=player,
        web_dir=web_dir,
        port=port,
        demo=demo,
    )
    library.start_watcher()
    player.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd, app, new_pin
