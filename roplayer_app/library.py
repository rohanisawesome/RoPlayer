"""Scanning the music folder (LibraryScanner) and the library cache."""
import base64
import binascii
import json
import os
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QFileDialog
from typing import Optional
from roplayer_app.common import (
    SUPPORTED_EXTENSIONS,
    app_data_dir,
    read_track_tags,
    read_track_title,
)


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
            root_folder = os.path.normpath(self.root_folder)
            for root, dirs, files in os.walk(self.root_folder):
                dirs.sort()
                matching = [f for f in sorted(files) if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS]
                if not matching:
                    continue
                folder_key = os.path.normpath(root)
                for filename in matching:
                    folders.setdefault(folder_key, []).append(os.path.join(root, filename))
                try:
                    folder_mtimes[folder_key] = os.path.getmtime(root)
                except OSError:
                    folder_mtimes[folder_key] = 0.0

            albums: dict[str, dict] = {}
            total = len(folders)
            for index, (folder_key, paths) in enumerate(folders.items(), start=1):
                # Loose files directly in the library folder itself.
                folder_name = "Singles" if folder_key == root_folder else os.path.basename(folder_key)
                artist, album_title, year, cover_bytes = read_track_tags(paths[0])
                if not album_title:
                    album_title = folder_name

                # One extra tag read per track (title only, no cover art)
                # so real embedded titles (e.g. from Picard) are used
                # instead of always falling back to the filename - paths
                # with no title tag simply aren't added here, and the
                # caller falls back to the filename for those.
                track_titles = {}
                for p in paths:
                    title = read_track_title(p)
                    if title:
                        track_titles[p] = title

                added_ts = folder_mtimes.get(folder_key, 0.0)
                key = f"{artist.lower()}|||{year}|||{album_title.lower()}"
                if key in albums:
                    albums[key]["paths"].extend(paths)
                    albums[key]["track_titles"].update(track_titles)
                    albums[key]["added_ts"] = max(albums[key].get("added_ts", 0.0), added_ts)
                else:
                    albums[key] = {
                        "title": album_title,
                        "artist": artist,
                        "year": year,
                        "paths": paths,
                        "cover_bytes": cover_bytes,
                        "track_titles": track_titles,
                        "added_ts": added_ts,
                    }
                self.progress.emit(index, total)
            self.scan_complete.emit(albums)
        except Exception as exc:
            self.scan_failed.emit(str(exc))


class LibraryMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    # -------------------------------------------------------- Library scan --
    def restore_last_folder(self):
        last_folder = self.settings.value("music_folder", "")
        if last_folder and os.path.isdir(last_folder):
            self.music_folder = last_folder
            self.folder_label.setText(os.path.basename(last_folder))

            cached_albums = self._load_library_cache(last_folder)
            if cached_albums is not None:
                # Instant load from the last scan's cache - no "Scanning
                # library..." wait on every launch. Use Options > Rescan
                # Folder to pick up changes made on disk since then.
                self.on_scan_complete(cached_albums)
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

        try:
            albums = {}
            for key, record in cached.get("albums", {}).items():
                cover_b64 = record.get("cover_bytes")
                albums[key] = {
                    "title": record["title"],
                    "artist": record["artist"],
                    "year": record["year"],
                    "paths": record["paths"],
                    "cover_bytes": base64.b64decode(cover_b64) if cover_b64 else None,
                    "track_titles": record.get("track_titles", {}),
                    "added_ts": record.get("added_ts", 0),
                }
            return albums
        except (KeyError, ValueError, TypeError, binascii.Error):
            # Malformed/corrupt cache - fall back to a real scan rather
            # than crash on launch.
            return None

    def _save_library_cache(self, folder: str, albums: dict):
        try:
            serializable_albums = {}
            for key, record in albums.items():
                cover_bytes = record.get("cover_bytes")
                serializable_albums[key] = {
                    "title": record["title"],
                    "artist": record["artist"],
                    "year": record["year"],
                    "paths": record["paths"],
                    "cover_bytes": base64.b64encode(cover_bytes).decode("ascii") if cover_bytes else None,
                    "track_titles": record.get("track_titles", {}),
                    "added_ts": record.get("added_ts", 0),
                }
            with open(self._library_cache_path(), "w", encoding="utf-8") as f:
                json.dump({"folder": folder, "albums": serializable_albums}, f)
        except OSError:
            # Non-fatal - worst case we just re-scan next launch instead of
            # loading from cache.
            pass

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
        self.album_tracks = {}
        self.track_to_album_key = {}
        self.album_display_meta = {}
        self.sorted_album_keys = []
        self.track_titles = {}
        if not albums:
            self.status_label.setText("No supported audio files found.")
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
            }
            sortable.append((record["artist"].lower(), record["year"], record["title"].lower(), key))
        
        sortable.sort(key=lambda row: (row[0], row[1], row[2]))
        self.sorted_album_keys = [row[3] for row in sortable]

        # Resolved *before* the grid is (re)built below, on the very first
        # library load this launch only - pre-setting browsing_album_key
        # here means the resumed album's card picks up its selection
        # highlight through the exact same mechanism a normal click uses
        # (see _add_card), rather than needing separate lookup/selection
        # code after the fact.
        resume_album_key, resume_row, resume_position_ms = (None, -1, 0)
        if not self._resume_attempted:
            resume_album_key, resume_row, resume_position_ms = self._resolve_resume_target()
            if resume_album_key:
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
        if not self._resume_attempted:
            self._resume_attempted = True
            if resume_album_key:
                self._start_playing_browsed_album()
                self.play_track_at(resume_row, autoplay=False, resume_position_ms=resume_position_ms)

        self.refresh_home_shelves(force=True)
        self.refresh_artist_grid()
        self.rebuild_playlist_grid()
