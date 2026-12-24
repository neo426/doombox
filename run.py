#!/usr/bin/env python3
"""CLI entry point for DoomBox — Standalone TouchTunes-Style Local Hi-Fi Jukebox."""

from __future__ import annotations

import argparse
import signal
import threading
from pathlib import Path

from doombox.server import create_server, get_lan_ip


def main() -> int:
    parser = argparse.ArgumentParser(
        description="DoomBox — TouchTunes-style local Hi-Fi jukebox with fair round-robin queues."
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8770, help="HTTP port (default: 8770)")
    parser.add_argument("--music-dir", default=None, help="Path to local music library (default: ~/Music)")
    parser.add_argument("--pin", default=None, help="Set or reset Host PIN")
    parser.add_argument("--config", default=None, help="Custom config.json path")
    parser.add_argument("--demo", action="store_true", help="Run with built-in demo Hi-Fi catalog")
    args = parser.parse_args()

    httpd, app, new_pin = create_server(
        host=args.host,
        port=args.port,
        music_dir=Path(args.music_dir) if args.music_dir else None,
        config_path=Path(args.config) if args.config else None,
        explicit_pin=args.pin,
        demo=args.demo,
    )

    lan_ip = get_lan_ip()
    print("\n╔════════════════════════════════════════════════════════════╗")
    print("║            DOOMBOX — TOUCHTUNES HI-FI JUKEBOX             ║")
    print("╚════════════════════════════════════════════════════════════╝")
    print(f"  Library    : {app.library.music_dir} ({app.library.stats()['total_tracks']} tracks)")
    print(f"  Player     : {app.player.backend}")
    print(f"  Turns      : {app.config.get('songs_per_turn', 2)} songs per guest")
    print(f"  Kiosk URL  : http://127.0.0.1:{args.port}")
    print(f"  Wi-Fi QR   : http://{lan_ip}:{args.port}   (guests scan to queue!)")
    if new_pin:
        print(f"  Host PIN   : {new_pin}   (unlocks Host Override / Missing Requests)")
    else:
        print("  Host PIN   : [already set — use --pin XXXX to reset]")
    print("\n  Press Ctrl+C to stop.\n", flush=True)

    shutting_down = False

    def _handle_signal(_signum: int, _frame: object) -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        print("\nShutting down DoomBox...", flush=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        httpd.serve_forever()
    finally:
        app.player.stop()
        app.library.stop_watcher()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
