"""Scanning the music folder (LibraryScanner) and the library cache."""
import base64
from collections import Counter
import binascii
import hashlib
import json
import os
import re
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QThread, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QImage, QImageReader
from PyQt6.QtWidgets import QFileDialog
from typing import Optional
from roplayer_app.common import (
    app_data_dir,
    decode_image,
    natural_sort_key,
    read_track_info,
    read_track_tags,
    SUPPORTED_EXTENSIONS,
    write_json_atomic,
)


# Covers are never shown bigger than 340px (680px on a high-DPI screen),
# so anything larger is shrunk to this before it's cached on disk.
CACHED_COVER_MAX_PX = 800


def shrink_cover_bytes(data: bytes, max_px: int = CACHED_COVER_MAX_PX) -> bytes:
    """Returns the cover scaled down to max_px (JPEG, or PNG if it has
    transparency), or the original bytes if it's already small enough or
    can't be read."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    size = QImageReader(buffer).size()  # reads just the header, no decoding
    if size.isValid() and max(size.width(), size.height()) <= max_px:
        return data
    image = decode_image(data, fill_px=max_px)
    if image.isNull() or max(image.width(), image.height()) <= max_px:
        return data
    image = image.scaled(max_px, max_px, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    out = QByteArray()
    out_buffer = QBuffer(out)
    out_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if image.hasAlphaChannel():
        image.save(out_buffer, "PNG")
    else:
        image.save(out_buffer, "JPEG", 90)
    return bytes(out) if out.size() else data


# Bumped when the scanner starts grouping/ordering albums differently, so a
# library cached by an older version gets rescanned once (in the background).
SCANNER_VERSION = 2


class LibraryChangeChecker(QThread):
    # Quick startup check: lists the audio files in the music folder (no
    # tag reading, so it's fast) and reports whether anything was added,
    # removed, or edited since the library cache was written.
    result = pyqtSignal(bool, int, int)  # changed?, songs added, songs removed

    def __init__(self, root_folder: str, known_paths: set, cache_mtime: float):
        super().__init__()
        self.root_folder = root_folder
        self.known_paths = known_paths
        self.cache_mtime = cache_mtime

    def run(self):
        found = set()
        edited = False
        try:
            for root, dirs, files in os.walk(self.root_folder):
                for filename in files:
                    if os.path.splitext(filename)[1].lower() in SUPPORTED_EXTENSIONS:
                        path = os.path.join(root, filename)
                        found.add(path)
                        if not edited and path in self.known_paths:
                            try:
                                edited = os.path.getmtime(path) > self.cache_mtime
                            except OSError:
                                pass
        except OSError:
            return  # folder gone/unreadable - leave the cached library alone
        added = len(found - self.known_paths)
        removed = len(self.known_paths - found)
        self.result.emit(bool(added or removed or edited), added, removed)


class LibraryScanner(QThread):
    progress = pyqtSignal(int, int) 
    scan_complete = pyqtSignal(dict) 
    scan_failed = pyqtSignal(str)

    def __init__(self, root_folder: str):
        super().__init__()
        self.root_folder = root_folder

    def run(self):
        try:
            # Keyed by each folder's full path, not just its name - two
            # different albums in same-named folders (Artist A/Greatest
            # Hits and Artist B/Greatest Hits, or several "Disc 1"s) used
            # to be lumped together and all credited using the first
            # one's tags. Folders that really are the same album (e.g.
            # Disc 1/Disc 2) still merge below, via the album key built
            # from their tags.
            folders: dict[str, list[str]] = {}
            folder_mtimes: dict[str, float] = {}
            folder_images: dict[str, list[str]] = {}
            root_folder = os.path.normpath(self.root_folder)
            for root, dirs, files in os.walk(self.root_folder):
                dirs.sort(key=natural_sort_key)
                matching = [f for f in sorted(files, key=natural_sort_key)
                            if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS]
                folder_images[os.path.normpath(root)] = [
                    f for f in files if os.path.splitext(f)[1].lower() in (".jpg", ".jpeg", ".png")]
                if not matching:
                    continue
                folder_key = os.path.normpath(root)
                for filename in matching:
                    folders.setdefault(folder_key, []).append(os.path.join(root, filename))
                try:
                    folder_mtimes[folder_key] = os.path.getmtime(root)
                except OSError:
                    folder_mtimes[folder_key] = 0.0

            # 1) Read each folder (one album, or one disc of one).
            folder_infos = []
            total = len(folders)
            for index, (folder_key, paths) in enumerate(folders.items(), start=1):
                folder_infos.append(self._read_folder(folder_key, paths, root_folder, folder_images, folder_mtimes))
                self.progress.emit(index, total)

            # 2) Group folders into albums.
            albums: dict[str, dict] = {}
            for info in folder_infos:
                group_artist = info["album_artist"] or info["artist"]
                key = f"{group_artist.lower()}|||{info['year']}|||{info['title'].lower()}{info['key_suffix']}"
                self._add_folder_to_album(albums, key, info, group_artist)

            # 3) A disc folder whose tracks lack the album-artist tag joins
            # the matching album that has it (same title/year, shared artists).
            for key in [k for k, r in albums.items() if not r["has_album_artist"]]:
                record = albums[key]
                for other_key, other in albums.items():
                    if (other_key != key and other["has_album_artist"] and other["base"] == record["base"]
                            and (record["artist"].lower() == other["artist"].lower()
                                 or record["track_artists"] & other["track_artists"])):
                        for info in record["folders"]:
                            self._add_folder_to_album(albums, other_key, info, other["artist"])
                        del albums[key]
                        break

            # 4) Order each album's songs: disc (or which folder - CD1, CD2...
            # when there are no disc tags), then track number, then filename.
            for record in albums.values():
                ordered = []
                for folder_number, info in enumerate(record["folders"], start=1):
                    for position, p in enumerate(info["paths"]):
                        disc, track = info["order"][p]
                        ordered.append(((disc or folder_number, track or 10**6, folder_number, position), p))
                ordered.sort(key=lambda pair: pair[0])
                record["paths"] = [p for _, p in ordered]
                for field in ("folders", "has_album_artist", "base", "track_artists"):
                    del record[field]
            self.scan_complete.emit(albums)
        except Exception as exc:
            self.scan_failed.emit(str(exc))

    DISC_FOLDER_RE = re.compile(r"(cd|disc|disk)\s*\d+", re.IGNORECASE)

    def _read_folder(self, folder_key, paths, root_folder, folder_images, folder_mtimes) -> dict:
        folder_name = "Singles" if folder_key == root_folder else os.path.basename(folder_key)
        artist, album_title, year, cover_bytes = read_track_tags(paths[0])

        # One light tag read per track (no cover art): real titles (e.g.
        # from Picard), disc/track numbers, album artist, album.
        infos = {p: read_track_info(p) for p in paths}
        track_titles = {p: i["title"] for p, i in infos.items() if i["title"]}
        album_artists = [i["albumartist"] for i in infos.values() if i["albumartist"]]
        album_artist = Counter(album_artists).most_common(1)[0][0] if album_artists else None
        # Track numbers only mean something if the folder is one album -
        # a "Singles"/downloads folder keeps plain filename order.
        album_tags = {(i["album"] or "").lower() for i in infos.values()}
        one_album = len(album_tags) == 1 and "" not in album_tags
        order = {p: (i["disc"], i["track"]) if one_album else (0, 0) for p, i in infos.items()}

        is_disc_folder = bool(self.DISC_FOLDER_RE.fullmatch(folder_name.strip()))
        if not album_title:
            # Untagged: named after the folder (its parent for "CD1"/"Disc 2"),
            # keyed by that folder's path - so untagged albums elsewhere that
            # share a name don't merge, but the discs of one album do.
            album_folder = os.path.dirname(folder_key) if is_disc_folder else folder_key
            album_title = os.path.basename(album_folder) or folder_name
            key_suffix = f"|||{album_folder}"
        else:
            key_suffix = ""

        if not cover_bytes:
            cover_bytes = self._find_cover(paths[1:], folder_key, folder_images.get(folder_key, []))

        return {
            "paths": list(paths), "artist": artist, "album_artist": album_artist, "title": album_title,
            "year": year, "cover_bytes": cover_bytes, "track_titles": track_titles, "order": order,
            "key_suffix": key_suffix, "added_ts": folder_mtimes.get(folder_key, 0.0),
            "track_artists": {i["artist"].lower() for i in infos.values() if i["artist"]},
        }

    @staticmethod
    def _add_folder_to_album(albums: dict, key: str, info: dict, group_artist: str):
        record = albums.get(key)
        if record is None:
            record = albums[key] = {
                "title": info["title"], "artist": group_artist, "year": info["year"], "paths": [],
                "cover_bytes": None, "track_titles": {}, "added_ts": 0.0, "folders": [],
                "has_album_artist": False, "track_artists": set(),
                "base": (info["year"], info["title"].lower(), info["key_suffix"]),
            }
        record["folders"].append(info)
        record["paths"].extend(info["paths"])
        record["track_titles"].update(info["track_titles"])
        record["track_artists"] |= info["track_artists"]
        record["has_album_artist"] = record["has_album_artist"] or bool(info["album_artist"])
        record["added_ts"] = max(record["added_ts"], info["added_ts"])
        if not record["cover_bytes"]:
            record["cover_bytes"] = info["cover_bytes"]

    COVER_FILE_NAMES = ("cover", "folder", "front", "album", "albumart")

    @staticmethod
    def _find_cover(other_paths: list, folder: str, image_files: list) -> Optional[bytes]:
        # The first song had no embedded art: try the others, then a cover
        # image saved in the folder (cover.jpg, folder.png, ...).
        for p in other_paths[:10]:
            cover = read_track_tags(p)[3]
            if cover:
                return cover
        named = sorted(f for f in image_files if os.path.splitext(f)[0].lower() in LibraryScanner.COVER_FILE_NAMES)
        # A cover-named image, or the folder's only image (not e.g. one of
        # several booklet scans).
        candidates = named or (image_files if len(image_files) == 1 else [])
        for name in candidates[:1]:
            try:
                with open(os.path.join(folder, name), "rb") as f:
                    return f.read()
            except OSError:
                pass
        return None


class LibraryMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    # -------------------------------------------------------- Library scan --
    def restore_last_folder(self):
        last_folder = self.settings.value("music_folder", "")
        if last_folder and os.path.isdir(last_folder):
            self.music_folder = last_folder
            self.folder_label.setText(os.path.basename(last_folder))

            # Read before loading: loading re-saves the cache, which would
            # make every song look older than it and hide edited ones.
            try:
                cache_mtime = os.path.getmtime(self._library_cache_path())
            except OSError:
                cache_mtime = 0.0
            cached_albums = self._load_library_cache(last_folder)
            if cached_albums is not None:
                # Instant load from the last scan's cache - no "Scanning
                # library..." wait on every launch - then check in the
                # background whether songs were added/removed since, and
                # quietly rescan if so.
                self.on_scan_complete(cached_albums)
                if getattr(self, "_loaded_cache_scanner_version", 1) != SCANNER_VERSION:
                    # Cached by an older scanner: rescan once in the background
                    # so albums get the newer grouping/track order.
                    self._on_library_change_check(last_folder, True, 0, 0)
                else:
                    self._check_library_for_changes(last_folder, cache_mtime)
            else:
                self.start_scan(last_folder)

    def _library_cache_path(self) -> str:
        cache_dir = app_data_dir()
        return os.path.join(cache_dir, "library_cache.json")

    def _load_library_cache(self, folder: str) -> Optional[dict]:
        try:
            with open(self._library_cache_path(), "r", encoding="utf-8") as f:
                cached = json.load(f)
        except (OSError, ValueError):
            return None

        # Cache is keyed to a single folder - if the person picked a
        # different library since it was written, it doesn't apply here.
        if cached.get("folder") != folder:
            return None
        self._loaded_cache_scanner_version = cached.get("scanner_version", 1)

        try:
            albums = {}
            covers_dir = self._library_covers_dir()
            for key, record in cached.get("albums", {}).items():
                cover_bytes = None
                if record.get("cover"):
                    # Current format: the cover is its own file.
                    try:
                        with open(os.path.join(covers_dir, record["cover"]), "rb") as f:
                            cover_bytes = f.read()
                    except OSError:
                        cover_bytes = None  # missing - the album just shows no art
                elif record.get("cover_bytes"):
                    # Old format (up to 1.2.7): base64 inside this JSON file.
                    cover_bytes = base64.b64decode(record["cover_bytes"])
                albums[key] = {
                    "title": record["title"],
                    "artist": record["artist"],
                    "year": record["year"],
                    "paths": record["paths"],
                    "cover_bytes": cover_bytes,
                    "track_titles": record.get("track_titles", {}),
                    "added_ts": record.get("added_ts", 0),
                }
            return albums
        except (KeyError, ValueError, TypeError, binascii.Error):
            # Malformed/corrupt cache - fall back to a real scan rather
            # than crash on launch.
            return None

    def _library_covers_dir(self) -> str:
        path = os.path.join(app_data_dir(), "library_covers")
        os.makedirs(path, exist_ok=True)
        return path

    def _save_library_cache(self, folder: str, albums: dict):
        # The JSON holds only the album/track list; each cover is saved once
        # as its own file (named by its content, so unchanged covers are
        # never rewritten) and shrunk to CACHED_COVER_MAX_PX. That keeps
        # this file tiny instead of tens of MB rewritten on every launch.
        try:
            covers_dir = self._library_covers_dir()
            used_covers = set()
            serializable_albums = {}
            for key, record in albums.items():
                cover_bytes = record.get("cover_bytes")
                cover_name = None
                if cover_bytes:
                    small = shrink_cover_bytes(cover_bytes)
                    # Keep the small one in memory too: it's all any view
                    # needs, it's what a cached launch loads anyway, and a
                    # fresh scan otherwise held every album's original
                    # (up to several MB each) until the next restart.
                    record["cover_bytes"] = small
                    cover_name = hashlib.sha1(small).hexdigest()
                    cover_path = os.path.join(covers_dir, cover_name)
                    if not os.path.exists(cover_path):
                        tmp = cover_path + ".tmp"
                        with open(tmp, "wb") as f:
                            f.write(small)
                        os.replace(tmp, cover_path)
                    used_covers.add(cover_name)
                serializable_albums[key] = {
                    "title": record["title"],
                    "artist": record["artist"],
                    "year": record["year"],
                    "paths": record["paths"],
                    "cover": cover_name,
                    "track_titles": record.get("track_titles", {}),
                    "added_ts": record.get("added_ts", 0),
                }
            write_json_atomic(self._library_cache_path(),
                              {"folder": folder, "scanner_version": SCANNER_VERSION, "albums": serializable_albums})
            # Only now that the new list is safely saved: delete covers no
            # album uses anymore (removed albums, changed art).
            for name in os.listdir(covers_dir):
                if name not in used_covers:
                    try:
                        os.remove(os.path.join(covers_dir, name))
                    except OSError:
                        pass
        except OSError:
            # Non-fatal - worst case we just re-scan next launch instead of
            # loading from cache.
            pass

    def _migrate_pinned_albums(self, old_album_tracks: dict):
        # An album's key can change on a rescan (e.g. now grouped by its
        # album artist). Follow each pinned album to its new key through
        # its songs, instead of silently dropping the pin.
        changed = False
        migrated = []
        for key in self.pinned_album_keys:
            if key not in self.album_tracks:
                new_key = next((self.track_to_album_key[p] for p in old_album_tracks.get(key, [])
                                if p in self.track_to_album_key), None)
                if new_key:
                    key, changed = new_key, True
            if key not in migrated:
                migrated.append(key)
        if changed:
            self.pinned_album_keys = migrated
            self.settings.setValue("pinned_albums", json.dumps(migrated))

    def _check_library_for_changes(self, folder: str, cache_mtime: float):
        # Only real albums (playlists/mixes live in album_tracks too).
        known = {p for key, paths in self.album_tracks.items()
                 if not self._is_synthetic_playback_key(key) for p in paths}
        self._change_checker = LibraryChangeChecker(folder, known, cache_mtime)
        self._change_checker.result.connect(
            lambda changed, added, removed, f=folder: self._on_library_change_check(f, changed, added, removed))
        self._change_checker.start()

    def _on_library_change_check(self, folder: str, changed: bool, added: int, removed: int):
        if not changed or folder != self.music_folder:
            return
        if self.scanner and self.scanner.isRunning():
            return  # a scan is already happening
        print(f"[Library] Changed on disk (+{added} / -{removed}) - rescanning in the background")  # Debug
        self._background_scan_counts = (added, removed)
        # Its own slot, not self.scanner: a background scan must never stop
        # you from rescanning or picking another folder yourself.
        generation = self._scan_generation
        self._bg_scanner = LibraryScanner(folder)
        self._bg_scanner.scan_complete.connect(
            lambda albums, f=folder, g=generation: self._on_background_scan_complete(albums, f, g))
        self._bg_scanner.scan_failed.connect(lambda msg: print(f"[Library] Background rescan failed: {msg}"))  # Debug
        self._bg_scanner.start()

    def _on_background_scan_complete(self, albums: dict, folder: str, generation: int):
        if not albums:
            return  # never swap a working library for an empty one in the background
        if folder != self.music_folder or generation != self._scan_generation:
            return  # you changed folder or rescanned since - this result is out of date
        if self.scanner and self.scanner.isRunning():
            return
        # Keep whatever you're looking at: a search or an artist page would
        # otherwise turn back into the plain album grid.
        grid_mode = self.grid_mode
        artist = self.artist_filter_name
        query = self.search_box.text()
        self.on_scan_complete(albums)
        if grid_mode == "search" and len(query.strip()) >= 3:
            self.filter_library(query)
        elif grid_mode == "artist" and artist:
            self.filter_library_by_artist(artist)
        added, removed = getattr(self, "_background_scan_counts", (0, 0))
        parts = []
        if added:
            parts.append(f"{added} new song{'s' if added != 1 else ''}")
        if removed:
            parts.append(f"{removed} removed")
        self.show_toast("Library updated" + (f": {', '.join(parts)}" if parts else ""))

    def rescan_current_folder(self):
        if not self.music_folder or not os.path.isdir(self.music_folder):
            self.status_label.setText("No music folder selected yet.")
            self.status_label.setVisible(True)
            return
        self.start_scan(self.music_folder)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Music Folder")
        if folder:
            self.music_folder = folder
            self.folder_label.setText(os.path.basename(folder))
            self.settings.setValue("music_folder", folder)
            self.start_scan(folder)

    def start_scan(self, folder: str):
        if self.scanner and self.scanner.isRunning():
            return
        self._scan_generation += 1  # any background rescan still running is now out of date
        self.library_sort_row.setVisible(False)  # nothing to sort while the grid is empty
        self.album_grid.clear()
        self.album_grid.update_height()
        self._clear_card_selection()
        self.song_list_widget.clear()
        self.status_label.setText("Scanning library\u2026")
        self.status_label.setVisible(True)

        # Total album count isn't known until the folder walk finishes, so
        # start in Qt's built-in "busy" mode (range 0,0 animates a moving
        # bar with no fixed endpoint) and switch to a real N/total bar as
        # soon as the first progress signal gives us a total.
        self.scan_progress_bar.setRange(0, 0)
        self.scan_progress_bar.setFormat("Scanning library\u2026")
        self.scan_progress_bar.setVisible(True)

        self.rescan_folder_action.setEnabled(False)
        self.choose_folder_action.setEnabled(False)

        self.scanner = LibraryScanner(folder)
        self.scanner.progress.connect(self.on_scan_progress)
        self.scanner.scan_complete.connect(self.on_scan_complete)
        self.scanner.scan_failed.connect(self.on_scan_failed)
        self.scanner.start()

    def on_scan_progress(self, done: int, total: int):
        if total:
            self.status_label.setText(f"Scanning library\u2026 {done}/{total} albums")
            if self.scan_progress_bar.maximum() != total:
                self.scan_progress_bar.setRange(0, total)
            self.scan_progress_bar.setValue(done)
            self.scan_progress_bar.setFormat(f"Scanning\u2026 {done}/{total} albums")

    def _finish_scan_ui(self):
        self.scan_progress_bar.setVisible(False)
        self.rescan_folder_action.setEnabled(True)
        self.choose_folder_action.setEnabled(True)

    def on_scan_failed(self, message: str):
        self.status_label.setText(f"Couldn't read folder: {message}")
        self._finish_scan_ui()

    def on_scan_complete(self, albums: dict):
        # Album keys / which files exist may have changed - re-derive them.
        self._history_cache = None
        self._path_exists_cache = None
        self._home_pixmap_cache = None  # old covers' pixmaps - don't keep them alive forever
        old_album_tracks = self.album_tracks
        self.album_tracks = {}
        self.track_to_album_key = {}
        self.album_display_meta = {}
        self.sorted_album_keys = []
        self.track_titles = {}
        if not albums:
            self.status_label.setText("No supported audio files found.")
            self.library_sort_row.setVisible(False)
            self._finish_scan_ui()
            return
        self.status_label.setVisible(False)
        self._finish_scan_ui()

        if self.music_folder:
            self._save_library_cache(self.music_folder, albums)
        
        sortable = []
        for key, record in albums.items():
            self.album_tracks[key] = record["paths"]
            for path in record["paths"]:
                self.track_to_album_key[path] = key
            self.track_titles.update(record.get("track_titles", {}))
            pixmap = self.cover_bytes_to_pixmap(record["cover_bytes"])
            self.album_display_meta[key] = {
                "title": record["title"],
                "artist": record["artist"],
                "icon": QIcon(pixmap),
                "pixmap": pixmap,
                "cover_bytes": record["cover_bytes"],
                "added_ts": record.get("added_ts", 0),
                "year": record.get("year", 9999),
            }
            sortable.append((record["artist"].lower(), record["year"], record["title"].lower(), key))
        
        sortable.sort(key=lambda row: (row[0], row[1], row[2]))
        self.sorted_album_keys = [row[3] for row in sortable]
        self._migrate_pinned_albums(old_album_tracks)

        # Resolved *before* the grid is (re)built below, on the very first
        # library load this launch only - pre-setting browsing_album_key
        # here means the resumed album's card picks up its selection
        # highlight through the exact same mechanism a normal click uses
        # (see _add_card), rather than needing separate lookup/selection
        # code after the fact.
        resume_album_key, resume_row, resume_position_ms, resume_tracks = (None, -1, 0, [])
        if not self._resume_attempted:
            resume_album_key, resume_row, resume_position_ms, resume_tracks = self._resolve_resume_target()
            if resume_album_key and not self._is_synthetic_playback_key(resume_album_key):
                self.browsing_album_key = resume_album_key

        self.rebuild_album_grid()

        # start_scan() clears the right-hand song list up front (there's
        # nothing to show mid-scan), and rebuild_album_grid() above only
        # restores which *card* is highlighted - it doesn't touch the song
        # list widget. Without this, whatever album you had open goes
        # blank after every scan even though it's still selected. Re-fill
        # it now that album_tracks is populated again - if the album
        # doesn't exist anymore, this just leaves the list empty. This
        # also doubles as the resumed album's track list on first launch,
        # since browsing_album_key may have just been set above.
        if self.browsing_album_key is not None:
            self.display_album_tracks_by_key(self.browsing_album_key)

        # Actually load (but don't auto-play) the resumed track, now that
        # the library/UI around it is all in place. Only on the very first
        # library load each launch - not on a manual rescan/folder change
        # later, which shouldn't yank whatever the person is actively
        # doing back to some old saved track.
        first_load = not self._resume_attempted
        self._resume_attempted = True

        self.refresh_home_shelves(force=True)
        self.refresh_artist_grid()
        self.rebuild_playlist_grid()

        # Done after the playlists and mixes above exist, so a resumed
        # playlist/mix has its name and cover ready.
        if first_load:
            self._restore_queue_state()
            if resume_album_key:
                if resume_album_key.startswith(self.MIX_KEY_PREFIX) and resume_album_key in self.album_tracks:
                    # The mix was just regenerated from fresh history - show
                    # the version you were actually playing, so its page and
                    # Play button match what's playing.
                    self.album_tracks[resume_album_key] = list(resume_tracks)
                self.active_playing_tracks = resume_tracks
                self.active_playing_album_key = resume_album_key
                self._refresh_now_playing_outlines()
                self.play_track_at(resume_row, autoplay=False, resume_position_ms=resume_position_ms)
