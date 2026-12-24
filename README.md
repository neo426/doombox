# DoomBox — TouchTunes-Style Local Hi-Fi Jukebox

Turn any Linux, Windows, or macOS laptop hooked up to your Hi-Fi system into a **TouchTunes-style party jukebox** with fair round-robin turns, a live auto-watching local lossless music library, a missing-song host inbox, and an offline Wi-Fi QR code.

> **Looking for the full "Latverian Experience" with Bluetooth Bouncer, PipeWire 10-Band Parametric EQ, iFi GO blu Studio, and Fake FLAC Analyzer?** Check out [`neo426/bt-bouncer`](https://github.com/neo426/bt-bouncer), which incorporates DoomBox right alongside Host Lock & real-time DSP!

---

## Features
- **Zero Python Dependencies:** Pure Python 3 standard library + SQLite (`mpv` or `ffplay` recommended for local lossless playback).
- **Strict Fair Round-Robin Turn Hierarchy (`2 songs / turn` default, configurable `1–5`):**
  - `You ×2 → Guest A ×2 → Guest B ×2 → back to You` — even if someone queues 10 tracks at once, turns automatically interleave so nobody hogs the speakers.
- **Auto-Watching Local Lossless Library (`~/Music`):**
  - Native pure-Python FLAC (`STREAMINFO`, Vorbis tags, embedded cover art), MP3 (ID3v2), and WAV reader (+ optional `ffprobe`).
  - Watches your music folder every few seconds—drop a new file into `~/Music` and it shows up live without restarting.
- **Missing Song Request Inbox:**
  - If a guest searches a track not in your library yet, they tap **Request Song for Next Round** to ping the Host.
  - The moment a matching file appears in your music folder, DoomBox automatically marks it **READY** and (optionally) slots it straight into their next turn!
- **TouchTunes Kiosk + Offline Wi-Fi QR Code:**
  - Guests scan the QR code on the laptop screen and queue songs from their phones—no Bluetooth pairing swaps and zero access to PIN-protected Host controls (**Skip**, **Veto**, **Play Next Priority**, **Freeze Queue**).

---

## Quick Start

```bash
git clone https://github.com/neo426/doombox.git
cd doombox

# Linux / macOS (install mpv for best lossless playback: sudo pacman -S mpv / sudo apt install mpv)
python3 run.py --music-dir ~/Music --pin 2187
# Or launch frameless TouchTunes Kiosk window:
./launch-jukebox.sh

# Windows:
launch-jukebox.bat
```

### Demo Mode (No Local Music Files Required)
```bash
python3 run.py --demo --pin 2187
```
Open `http://127.0.0.1:8770` — queue tracks as different guests to see the `2 songs each` round-robin hierarchy in action, submit a missing-song request, and test **Simulate Drop New FLAC** inside Host Controls!
