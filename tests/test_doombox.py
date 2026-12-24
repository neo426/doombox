"""Unit and HTTP API tests for DoomBox standalone TouchTunes Jukebox."""

from __future__ import annotations

import json
import math
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path

from doombox.config import DoomBoxConfig
from doombox.library import MusicLibrary, demo_tracks
from doombox.scheduler import RoundRobinScheduler
from doombox.server import create_server


def _write_test_wav(path: Path, freq_hz: float = 440.0, duration_sec: float = 0.5) -> None:
    sr = 44100
    nframes = int(sr * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        for n in range(nframes):
            s = 0.4 * math.sin(2.0 * math.pi * freq_hz * n / sr)
            buf.extend(struct.pack("<h", int(s * 32767)))
        wf.writeframes(bytes(buf))


class TestRoundRobinScheduler(unittest.TestCase):
    def test_fair_two_songs_per_turn_interleaving(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = DoomBoxConfig(Path(tmp) / "cfg.json")
            cfg.update_settings({"songs_per_turn": 2})
            sched = RoundRobinScheduler(cfg)
            tracks = demo_tracks()

            # Rob queues 3, Sarah queues 3, Mike queues 2
            sched.enqueue(tracks[0], "Rob", is_host=True)
            sched.enqueue(tracks[1], "Rob", is_host=True)
            sched.enqueue(tracks[2], "Rob", is_host=True)
            sched.enqueue(tracks[3], "Sarah")
            sched.enqueue(tracks[4], "Sarah")
            sched.enqueue(tracks[5], "Sarah")
            sched.enqueue(tracks[6], "Mike")
            sched.enqueue(tracks[7], "Mike")

            # Verify exact preview order: Rob x2 -> Sarah x2 -> Mike x2 -> Rob x1 -> Sarah x1
            preview_users = [item["requester"] for item in sched.preview_queue()]
            self.assertEqual(preview_users, ["Rob", "Rob", "Sarah", "Sarah", "Mike", "Mike", "Rob", "Sarah"])

            # Verify actual pop_next() order matches 100%
            popped_users = []
            while True:
                nxt = sched.pop_next()
                if not nxt:
                    break
                popped_users.append(nxt.requester)
            self.assertEqual(popped_users, ["Rob", "Rob", "Sarah", "Sarah", "Mike", "Mike", "Rob", "Sarah"])

    def test_host_priority_and_duplicate_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = DoomBoxConfig(Path(tmp) / "cfg.json")
            sched = RoundRobinScheduler(cfg)
            tracks = demo_tracks()

            sched.enqueue(tracks[0], "Sarah")
            with self.assertRaises(ValueError):
                sched.enqueue(tracks[0], "Mike")  # Duplicate blocked

            sched.enqueue(tracks[5], "Rob", is_host=True, priority=True)
            first = sched.pop_next()
            self.assertIsNotNone(first)
            assert first is not None
            self.assertTrue(first.priority)
            self.assertEqual(first.track["track_id"], tracks[5].track_id)

    def test_live_folder_scan_auto_fulfills_missing_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            music_dir = Path(tmp) / "Music"
            music_dir.mkdir()
            cfg = DoomBoxConfig(Path(tmp) / "cfg.json")
            cfg.update_settings({"music_dir": str(music_dir), "auto_queue_fulfilled": True})
            sched = RoundRobinScheduler(cfg)
            lib = MusicLibrary(music_dir, Path(tmp) / "lib.db", demo=False, on_tracks_added=sched.match_new_tracks)

            lib.scan()
            req = sched.submit_missing_request("Sarah", "Black Sabbath - War Pigs")
            self.assertEqual(req.status, "pending")

            # Now drop the requested file into ~/Music and rescan
            _write_test_wav(music_dir / "01 - Black Sabbath - War Pigs.wav")
            res = lib.scan()
            self.assertEqual(res["added"], 1)

            snap = sched.snapshot()
            matched_req = next(r for r in snap["missing_requests"] if r["request_id"] == req.request_id)
            self.assertEqual(matched_req["status"], "queued")
            self.assertEqual(len(snap["queue"]), 1)
            self.assertEqual(snap["queue"][0]["requester"], "Sarah")


class TestDoomBoxHTTPAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.httpd, self.app, _ = create_server(
            host="127.0.0.1",
            port=0,
            config_path=Path(self._tmp.name) / "config.json",
            explicit_pin="2187",
            demo=True,
        )
        port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.app.player.stop()
        self.app.library.stop_watcher()
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-DoomBox-Token"] = token
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_guest_can_queue_but_cannot_use_host_controls(self) -> None:
        status, lib = self._req("/api/jukebox/library?q=Sabbath")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(lib["tracks"]), 2)
        tid = lib["tracks"][0]["track_id"]

        # Guest queues without PIN
        status, qres = self._req("/api/jukebox/queue", "POST", {"track_id": tid, "requester": "Sarah"})
        self.assertEqual(status, 200)
        self.assertIsNotNone(qres["state"]["jukebox"]["now_playing"])

        # Guest tries to skip -> blocked (401)
        status, _ = self._req("/api/host/skip", "POST", {})
        self.assertEqual(status, 401)

        # Host unlocks with PIN 2187 and skips
        status, login = self._req("/api/host/login", "POST", {"pin": "2187"})
        self.assertEqual(status, 200)
        tok = login["token"]

        status, skip = self._req("/api/host/skip", "POST", {}, token=tok)
        self.assertEqual(status, 200)
        self.assertTrue(skip["ok"])

        # Missing song request + demo drop auto-fulfillment via API
        status, mreq = self._req(
            "/api/jukebox/request-missing",
            "POST",
            {"requester": "Mike", "query": "Pink Floyd - Echoes"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(mreq["request"]["status"], "pending")

        status, drop = self._req(
            "/api/host/demo-drop",
            "POST",
            {"artist": "Pink Floyd", "title": "Echoes"},
            token=tok,
        )
        self.assertEqual(status, 200)
        reqs = drop["state"]["jukebox"]["missing_requests"]
        self.assertEqual(reqs[0]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
