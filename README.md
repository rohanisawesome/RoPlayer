# RoPlayer

A desktop music player for Linux, built with PyQt6. Point it at a folder of local audio files and it organizes everything into a browsable library — albums, artists, and a YouTube Music-style home screen — with cover art, lyrics, Last.fm scrobbling, Chromecast support, and native Linux desktop integration.

## Features

### Home

Auto-generated, YouTube Music-style shelves built entirely from your own local listening history — nothing pulled from an online account:

- **Replay Mix** — your top tracks over the last 2 weeks
- **On Repeat** — what you're playing right now
- **Forgotten Favorites** — old favorites you've drifted away from
- **Night Owl** / **Morning Mix** / **Weekend Mix** — mixes built around when you actually listen
- **Album Rewind** — whole albums you used to spin and have since stopped
- **Month Rewind** — your top tracks from a specific past month

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/d96105d7-15c2-41fb-95b9-46ba601cd2a6" />

### Library

Recursively scans a folder of local audio files — `.mp3`, `.flac`, `.m4a`, `.mp4`, `.ogg`, `.oga`, `.wav`, `.wma`, `.aac` — grouping tracks into albums by folder and tag metadata, with cover art and metadata pulled straight from your files via Mutagen. Pin favorite albums to keep them anchored at the front of the grid regardless of sort order, and use the search bar (3+ characters) for instant filtering across your whole collection. New, removed or edited files are picked up automatically when the app starts. Sort the Library by artist, album title, year, recently added or most played. Songs are ordered by disc and track number, compilations group by album artist, and a `cover.jpg` in the folder is used when a song has no embedded art.

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/fdaed95e-41ad-414e-a0ba-49ebc7b6db7c" />

### Artists View

Dedicated pages per artist, pulling public bio text, listener counts, and play counts straight from Last.fm's read-only artist API (no login needed for this part), plus artist photos, top tracks — cross-referenced against your own library so anything you actually own is playable straight from the list — and top albums ranked by Last.fm listener count.

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/b40b1812-6a39-43fc-a651-9ff8fa019bc6" />

### Playlists

Build your own playlists from any tracks in your library: add and remove tracks (select several with Ctrl/Shift-click), drag to reorder, rename, duplicate, delete, import/export M3U, and set a custom cover image per playlist, independent of whatever art the tracks themselves carry. Any Home mix can be saved as a regular playlist with **Save as Playlist**.

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/3ade342e-442f-4d81-bafe-44beddc72b4d" />

### Lyrics

A dedicated full-screen panel that follows along as a track plays. RoPlayer reads lyrics from a `.lrc` or `.txt` file sitting next to the audio file itself (same filename, different extension) — a `.lrc` with timestamps gets line-by-line synced highlighting, while a plain `.txt` just displays as static lyrics. Lyrics aren't fetched from the internet automatically, so you'll need to supply your own files for a track to show anything beyond "Lyrics not available."

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/245ad591-8d65-4eb7-951f-c4295ad71c52" />

### Playback

- **Playback modes** — shuffle and repeat (off / repeat playlist / repeat one track)
- **Picks up where you left off** — the song, position, playlist/mix and your queue are all remembered between sessions
- **Queue** — a dedicated up-next view separate from whatever playlist or album you're currently browsing
- **Sleep timer** — shows a countdown in the player bar (click it to cancel) and fades the music out before pausing
- **Search** — finds artists, playlists, albums and songs
- **Showcase view** — hit `Tab` for a distraction-free, full-screen now-playing view
- **Dynamic theming** — the app's accent color shifts to match whatever's playing, pulled straight from that track's own cover art, with a smooth crossfade between themes
- **Keyboard shortcuts** — `Space` play/pause, `Tab` Showcase view, `←`/`→` seek 5s, `Ctrl+←`/`Ctrl+→` previous/next, `↑`/`↓` volume, `M` mute, `Ctrl+F` search, `Q` queue, `L` lyrics
- **Pop-up messages** — short notices for things like "Added to queue" or errors

### Integration

- **Last.fm scrobbling** — logs in via your browser, tracks now-playing status, and scrobbles as you listen; scrobbles made offline are saved and sent later. **Love** songs with the heart in the player bar
- **Chromecast support** — cast playback to any Chromecast device on your network, with "Hey Google" / Google Home app controls; reconnects to your last speaker automatically
- **MPRIS2 integration** — media keys, system tray widgets, and lock-screen "now playing" info on Linux desktops (KDE Plasma, GNOME, etc.) via D-Bus

## Requirements

- Python 3
- PyQt6 (including `QtMultimedia`)
- [Mutagen](https://mutagen.readthedocs.io/) for tag/cover-art reading
- [pychromecast](https://github.com/home-assistant-libs/pychromecast) for Chromecast support
- `dbus-python` and `PyGObject` (optional — enables MPRIS2 desktop integration on Linux; the app runs fine without them, just without media-key/tray support)

## Installation

### Arch Linux

**Via the AUR (recommended)** — installs like a normal package and shows up in future `yay -Syu` / `paru -Syu` runs:

```bash
yay -S roplayer
```

**From source** — useful if you want to build an unreleased change before it's tagged:

```bash
git clone https://github.com/rohanisawesome/RoPlayer.git
cd RoPlayer
makepkg -si
roplayer
```

### Manual (any distro)

```bash
git clone https://github.com/rohanisawesome/RoPlayer.git
cd RoPlayer
pip install PyQt6 mutagen pychromecast
python player.py
```

Optional, for MPRIS2 desktop integration (media keys, tray "now playing"):

```bash
pip install dbus-python PyGObject
```

`dbus-python` and `PyGObject` need system D-Bus/GLib headers to build. If the
`pip install` above fails, install them from your distro's repos instead
(e.g. `sudo pacman -S python-dbus python-gobject` on Arch, or
`sudo apt install python3-dbus python3-gi` on Debian/Ubuntu) — RoPlayer runs
fine without them either way, just without those extras.

#### No sound after launching?

`pip install PyQt6` installs the Qt bindings, but Qt's multimedia playback
still needs a system-level FFmpeg (or GStreamer) backend to actually decode
audio — pip can't install that part for you. If the window opens but nothing
plays:

- **Arch**: `sudo pacman -S qt6-multimedia qt6-multimedia-ffmpeg`
- **Debian/Ubuntu**: `sudo apt install ffmpeg`
- **Fedora**: `sudo dnf install qt6-qtmultimedia ffmpeg`

This is a known Linux-specific PyQt6 packaging quirk, not something specific
to RoPlayer — either Arch install path above avoids it entirely, since the
backend comes in automatically as a dependency either way.

## Usage

Launch RoPlayer and point it at your music folder to build your library. From there:

- Browse by **Home**, **Library**, or **Artist**
- Use the search bar to jump straight to a track, album, or artist
- Enable Last.fm scrobbling from the settings dialog to start tracking plays
- Right-click a Chromecast-capable device to cast playback

## Configuration & data

- Settings are stored via `QSettings` under the `RoPlayer/RoPlayer` namespace (`~/.config/RoPlayer/`).
- Cached artist images, bios, and stats live in `~/.cache/RoPlayer` (or `~/.local/share/RoPlayer` depending on your desktop's XDG config).
- Last.fm session keys are stored locally per-user and are never included in this repository.

## Project layout

`player.py` just starts the app; the code lives in `roplayer_app/`, one file per area:

| File | What's in it |
| --- | --- |
| `main_window.py` | The main window: builds the UI and ties everything together |
| `playback.py` | Playing tracks, next/previous, shuffle/repeat, timeline, volume, sleep timer |
| `play_queue.py` | The play queue (Up Next) |
| `library.py` | Scanning your music folder and the library cache |
| `home.py` | Home shelves and smart mixes |
| `playlists.py` | Your playlists and the playlist page |
| `artists.py` | Artists tab and artist pages |
| `lyrics.py` | The lyrics view |
| `history.py` | Play history, listening time and stats |
| `lastfm.py` | Last.fm login, scrobbling and artist info |
| `cast.py` | Chromecast casting |
| `mpris.py` | Media keys / desktop "now playing" (MPRIS2) |
| `theme.py` | Colors from cover art and image helpers |
| `settings_dialog.py` | The Settings window |
| `widgets.py`, `cards.py` | Custom widgets, album cards and track rows |
| `common.py` | Shared constants and helper functions |

## License

MIT — see [LICENSE](LICENSE).
