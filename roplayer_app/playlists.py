"""User playlists: create/edit/import/export, the Playlists grid and playlist page."""
import base64
import binascii
import hashlib
import json
import os
import random
import re
import time
import uuid
from PyQt6.QtCore import (
    QBuffer,
    QIODevice,
    QPoint,
    QSize,
    Qt,
    QTimer,
)
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QCursor,
    QIcon,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from mutagen import File as MutagenFile
from typing import Optional
from roplayer_app.cards import AlbumCardWidget, PlaylistDetailListWidget, PlaylistTrackRowWidget
from roplayer_app.common import (
    CARD_SIZE,
    COVER_SIZE,
    format_time,
    GRID_SIZE,
    read_track_tags,
    SUPPORTED_EXTENSIONS,
)
from roplayer_app.widgets import (
    AutoHeightIconGrid,
    CenteredGridColumnWidget,
    ControlledScrollArea,
    TwoLineHeadingLabel,
)


class PlaylistsMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    # --------------------------------------------------- User playlists --
    # Real, user-created "make my own playlist, add whatever I want, name
    # it, save it" playlists - built on top of the exact same __mix__-style
    # machinery above (_set_mix's sibling, _sync_user_playlists_into_library,
    # is what actually mirrors these into album_tracks/album_display_meta),
    # just with self.user_playlists as the persisted source of truth
    # instead of listening history. See PLAYLIST_KEY_PREFIX up in the class
    # constants for how a playlist's synthetic key is told apart from a
    # smart mix's.
    def _playlist_key(self, playlist_id: str) -> str:
        return f"{self.PLAYLIST_KEY_PREFIX}{playlist_id}"

    def _save_user_playlists(self):
        self.settings.setValue("user_playlists", json.dumps(self.user_playlists))

    def _on_playlist_changed(self, playlist_id: str):
        # Everything that has to happen after a playlist is created/edited:
        # save it, mirror it into the library, redraw the Playlists grid, and
        # refresh the track panel / detail page if that playlist is open.
        self._save_user_playlists()
        if hasattr(self, "playlist_grid"):
            self.rebuild_playlist_grid()  # syncs into the library itself
        else:
            self._sync_user_playlists_into_library()
        key = self._playlist_key(playlist_id)
        self._sync_playing_playlist(key)
        if self.browsing_album_key == key:
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(key)

    @staticmethod
    def _remap_track_index(old_tracks: list, index: int, new_tracks: list) -> int:
        # Where song `index` of old_tracks sits in new_tracks. If it was
        # removed: the spot just before whatever followed it, so "next"
        # carries on with that song (-1 = start of the list).
        if 0 <= index < len(old_tracks) and old_tracks[index] in new_tracks:
            return new_tracks.index(old_tracks[index])
        for path in old_tracks[index + 1:]:
            if path in new_tracks:
                return new_tracks.index(path) - 1
        return len(new_tracks) - 1

    def _sync_playing_playlist(self, key: str):
        # If the edited playlist is the one playing (or the one to go back
        # to after the queue), play on from its new track list - otherwise
        # "next" follows the old order, removed songs still play, and the
        # playing-row highlight lands on the wrong song.
        new_tracks = list(self.album_tracks.get(key, []))
        ctx = self._queue_return_context
        if ctx is not None and ctx[1] == key:
            tracks, ctx_key, index = ctx
            self._queue_return_context = (new_tracks, ctx_key, self._remap_track_index(tracks, index, new_tracks))
        if self.active_playing_album_key != key:
            return
        old = self.active_playing_tracks
        self.current_track_index = self._remap_track_index(old, self.current_track_index, new_tracks)
        self.active_playing_tracks = new_tracks
        if self.playback_mode == 3:
            self._remap_shuffle_order(old, new_tracks)

    def _remap_shuffle_order(self, old_tracks: list, new_tracks: list):
        # Keeps the shuffle going instead of starting over: songs already
        # played this round stay played, upcoming ones keep their order,
        # and newly added songs are slotted in at random.
        order, pos = self.shuffle_order, self.shuffle_position
        if self._shuffle_order_for_tracks is not old_tracks or not order:
            self._regenerate_shuffle_order()
            return
        first_index = {}
        for i, path in enumerate(new_tracks):
            first_index.setdefault(path, i)
        used, played, upcoming = set(), [], []
        for n, old_i in enumerate(order):
            if not (0 <= old_i < len(old_tracks)):
                continue
            new_i = first_index.get(old_tracks[old_i])
            if new_i is None or new_i in used:
                continue
            used.add(new_i)
            (played if n <= pos else upcoming).append(new_i)
        for i in range(len(new_tracks)):
            if i not in used:
                upcoming.insert(random.randint(0, len(upcoming)), i)
        self.shuffle_order = played + upcoming
        self.shuffle_position = len(played) - 1
        self._shuffle_order_for_tracks = new_tracks

    def _sync_user_playlists_into_library(self):
        # Mirrors every saved playlist into album_tracks/album_display_meta
        # under its own "__playlist__<id>" key - the same shape _set_mix()
        # gives the smart mixes, which is what lets play_track_at, the
        # track panel, scrobbling, and everything else treat an opened
        # playlist exactly like a real album with zero special-casing.
        # Deliberately not just calling _set_mix() itself for this though -
        # that helper drops the key entirely for an empty track list (fine
        # for a smart mix, which just has nothing to show that way), but a
        # playlist someone just created with 0 tracks still needs its own
        # card to click into and start adding things to.
        #
        # Called after on_scan_complete() (which wipes album_tracks/
        # album_display_meta back down to just the real, freshly-scanned
        # albums) and after any playlist create/rename/delete/track edit,
        # so this mirror never drifts from self.user_playlists (the actual
        # saved source of truth).
        stale_keys = [
            key for key in self.album_tracks
            if key.startswith(self.PLAYLIST_KEY_PREFIX)
            and key[len(self.PLAYLIST_KEY_PREFIX):] not in self.user_playlists
        ]
        for key in stale_keys:
            self.album_tracks.pop(key, None)
            self.album_display_meta.pop(key, None)

        for playlist_id, record in self.user_playlists.items():
            key = self._playlist_key(playlist_id)
            track_paths = record.get("track_paths", [])
            count = len(track_paths)
            subtitle = "No tracks yet" if count == 0 else f"{count} track{'s' if count != 1 else ''}"
            self.album_tracks[key] = list(track_paths)
            self.album_display_meta[key] = {
                "title": record.get("name", "Untitled Playlist"),
                "artist": subtitle,
                "icon": QIcon(),
                "pixmap": self._playlist_cover_pixmap(playlist_id, record),
                "cover_bytes": None,
                "added_ts": record.get("created_ts", 0),
                "is_mix": True,
                "mix_style": "playlist",
                "playlist_id": playlist_id,  # lets Home draw the real cover (see _home_card_pixmap)
            }

    def _playlist_cover_colors(self, playlist_id: str) -> tuple:
        # A stable pick from PLAYLIST_COVER_PALETTE, so each playlist gets
        # its own consistent gradient across refreshes/restarts instead of
        # every playlist sharing MIX_STYLES' one fixed "playlist" look.
        # Hashed via hashlib rather than Python's own hash() - str hash()
        # is randomized per-process (PYTHONHASHSEED) specifically so it
        # *isn't* stable across runs, which would otherwise reshuffle
        # every playlist's color on every single launch.
        digest = hashlib.md5(playlist_id.encode("utf-8")).hexdigest()
        index = int(digest[:8], 16) % len(self.PLAYLIST_COVER_PALETTE)
        return self.PLAYLIST_COVER_PALETTE[index]

    def _playlist_cover_pixmap(self, playlist_id: str, record: dict, size: int = COVER_SIZE) -> QPixmap:
        # A user-picked custom image (see set_playlist_cover_image()) wins
        # if one's been set; otherwise falls back to a generated gradient
        # tile in this playlist's own stable palette color.
        cover_b64 = record.get("cover_bytes")
        if cover_b64:
            try:
                return self.cover_bytes_to_pixmap(base64.b64decode(cover_b64), size=size)
            except (ValueError, binascii.Error):
                pass  # corrupt/truncated data somehow - fall through to the generated cover
        return self.generate_mix_cover_pixmap(
            style="playlist", override_colors=self._playlist_cover_colors(playlist_id), size=size
        )

    def create_playlist(self, name: str, initial_track_paths: Optional[list] = None) -> str:
        name = name.strip() or "New Playlist"
        playlist_id = uuid.uuid4().hex[:12]
        self.user_playlists[playlist_id] = {
            "name": name,
            "track_paths": list(initial_track_paths) if initial_track_paths else [],
            "created_ts": int(time.time()),
        }
        self._on_playlist_changed(playlist_id)
        return playlist_id

    def duplicate_playlist(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        new_id = self.create_playlist(f"{record.get('name', 'Playlist')} (copy)", record.get("track_paths", []))
        if record.get("cover_bytes"):
            self.user_playlists[new_id]["cover_bytes"] = record["cover_bytes"]
            self._on_playlist_changed(new_id)
        self.show_toast(f"Made a copy: \u201c{self.user_playlists[new_id]['name']}\u201d")

    def save_mix_as_playlist(self, mix_key: str):
        # Turns a Home mix (which changes as you listen) into a normal
        # playlist you can edit and that stays as it is.
        tracks = self.album_tracks.get(mix_key, [])
        if not tracks:
            self.show_toast("That mix is empty right now")
            return
        meta = self.album_display_meta.get(mix_key) or {}
        default = meta.get("title") or "Saved Mix"
        name, ok = QInputDialog.getText(self, "Save as Playlist", "Playlist name:", QLineEdit.EchoMode.Normal, default)
        if not ok:
            return
        new_id = self.create_playlist(name.strip() or default, tracks)
        noun = "song" if len(tracks) == 1 else "songs"
        self.show_toast(f"Saved \u201c{self.user_playlists[new_id]['name']}\u201d with {len(tracks)} {noun}")

    def prompt_new_playlist(self, initial_track_paths: Optional[list] = None):
        name, ok = QInputDialog.getText(self, "New Playlist", "Playlist name:")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        self.create_playlist(name, initial_track_paths)
        count = len(initial_track_paths) if initial_track_paths else 0
        suffix = f" with {count} track{'s' if count != 1 else ''}" if count else ""
        self.status_label.setText(f"Created \u201c{name}\u201d{suffix}")
        self.status_label.setVisible(True)

    def prompt_rename_playlist(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        name, ok = QInputDialog.getText(self, "Rename Playlist", "Playlist name:", QLineEdit.EchoMode.Normal, record["name"])
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        self.rename_playlist(playlist_id, name)

    def rename_playlist(self, playlist_id: str, new_name: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        new_name = new_name.strip()
        if not new_name:
            return
        record["name"] = new_name
        self._on_playlist_changed(playlist_id)  # also refreshes the open heading's name

    def prompt_delete_playlist(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        reply = QMessageBox.question(
            self, "Delete Playlist",
            f"Delete \u201c{record['name']}\u201d? This can't be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.delete_playlist(playlist_id)

    def delete_playlist(self, playlist_id: str):
        if playlist_id not in self.user_playlists:
            return
        key = self._playlist_key(playlist_id)
        was_browsing = self.browsing_album_key == key
        was_viewing_detail = self.playlist_detail_key == key
        was_playing = self.active_playing_album_key == key
        del self.user_playlists[playlist_id]
        self._save_user_playlists()
        self.album_tracks.pop(key, None)
        self.album_display_meta.pop(key, None)
        self.rebuild_playlist_grid()
        if was_browsing:
            self.browsing_album_key = None
            self.browsing_tracks = []
            self.song_list_widget.clear()
            self.album_heading.setText("Select an album")
        if was_viewing_detail:
            # The playlist this view was showing no longer exists -
            # there's nothing left to browse/edit here, so back out to
            # the Playlists grid rather than leaving a stale/empty screen
            # up.
            self.playlist_detail_key = None
            if self.view_stack.currentIndex() == self.VIEW_PLAYLIST_TRACKS:
                self.close_current_view()
        if was_playing:
            # The deleted playlist's own tracks can't keep playing under a
            # key that no longer exists anywhere - stop cleanly rather
            # than leaving active_playing_album_key pointing at nothing.
            self.player.stop()
            self.active_playing_tracks = []
            self.active_playing_album_key = None
            self.current_track_index = -1
            self.play_btn.set_playing(False)
            self.is_playing = False
            self._refresh_now_playing_outlines(force=True)
            self._refresh_playlist_detail_play_button()
            # Nothing is loaded anymore: clear the player bar, the speaker,
            # the desktop media controls, and the saved resume point.
            if self.chromecast_device and self.cast_media_controller and self._cast_loaded_path is not None:
                self._send_cast_media_command({"type": "STOP"})
                self._cast_loaded_path = None
            self.now_playing_label.setText("Nothing playing")
            self.now_playing_artist_label.setText("")
            self.now_playing_art.clear()
            self.love_btn.setVisible(False)
            self.timeline_slider.setRange(0, 0)
            self.time_elapsed_lbl.setText("0:00")
            self.time_total_lbl.setText("0:00")
            self._mpris_clear()
            for name in ("resume_album_key", "resume_track_row", "resume_track_path", "resume_position_ms", "resume_tracks"):
                self.settings.remove(name)
        ctx = self._queue_return_context
        if ctx is not None and ctx[1] == key:
            self._queue_return_context = None  # the queue can't go back to a playlist that's gone
            self._save_queue_state()

    def export_playlist_as_m3u(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        track_paths = record.get("track_paths", [])
        if not track_paths:
            self.status_label.setText("Nothing to export \u2014 this playlist is empty")
            self.status_label.setVisible(True)
            return

        # Same handful of characters QFileDialog's own save dialog would
        # reject in a filename anyway - just swapped for underscores up
        # front so the suggested name doesn't get silently mangled.
        default_name = re.sub(r'[\\/:"*?<>|]+', "_", record["name"]).strip() or "Playlist"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Playlist", f"{default_name}.m3u8", "M3U Playlist (*.m3u8 *.m3u)"
        )
        if not path:
            return

        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for track_path in track_paths:
                    title = self.get_track_title(track_path)
                    artist, _album, _year, _cover = read_track_tags(track_path)
                    # -1 is the standard M3U convention for "duration not
                    # given" - actually measuring every track's runtime
                    # just for this cosmetic header would mean loading
                    # each file a second time for no real benefit, since
                    # most players (including RoPlayer) read a track's
                    # real duration from the file itself once it's queued.
                    f.write(f"#EXTINF:-1,{artist} - {title}\n")
                    f.write(f"{track_path}\n")
            self.status_label.setText(f"Exported \u201c{record['name']}\u201d to {os.path.basename(path)}")
        except OSError as e:
            self.status_label.setText(f"Couldn't export playlist: {e}")
        self.status_label.setVisible(True)

    def import_playlist_from_m3u(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Playlist", "", "M3U Playlist (*.m3u8 *.m3u)"
        )
        if not path:
            return

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError as e:
            self.status_label.setText(f"Couldn't read that file: {e}")
            self.status_label.setVisible(True)
            return

        # M3U entries are usually relative to the playlist file's own
        # folder (that's how e.g. Winamp/foobar2000/VLC all write them),
        # not to whatever folder RoPlayer's own library happens to be
        # scanning - resolved against playlist_dir rather than assumed to
        # already be absolute, or a playlist made elsewhere would import
        # as a list of tracks that don't exist anywhere.
        playlist_dir = os.path.dirname(path)
        track_paths = []
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue  # blank line or a directive (#EXTM3U, #EXTINF, ...)
            candidate = line if os.path.isabs(line) else os.path.normpath(os.path.join(playlist_dir, line))
            if os.path.isfile(candidate) and os.path.splitext(candidate)[1].lower() in SUPPORTED_EXTENSIONS:
                track_paths.append(candidate)

        if not track_paths:
            self.status_label.setText("No playable tracks found in that M3U file")
            self.status_label.setVisible(True)
            return

        name = os.path.splitext(os.path.basename(path))[0]
        self.create_playlist(name, track_paths)
        noun = "track" if len(track_paths) == 1 else "tracks"
        self.status_label.setText(f"Imported \u201c{name}\u201d with {len(track_paths)} {noun}")
        self.status_label.setVisible(True)

    def add_tracks_to_playlist(self, playlist_id: str, track_paths: list):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        existing = set(record["track_paths"])
        added = 0
        for path in track_paths:
            if path not in existing:
                record["track_paths"].append(path)
                existing.add(path)
                added += 1
        self._on_playlist_changed(playlist_id)
        if added:
            noun = "track" if added == 1 else "tracks"
            self.status_label.setText(f"Added {added} {noun} to \u201c{record['name']}\u201d")
        else:
            self.status_label.setText(f"Already in \u201c{record['name']}\u201d")
        self.status_label.setVisible(True)

    def remove_track_from_playlist_at(self, playlist_id: str, row: int):
        record = self.user_playlists.get(playlist_id)
        if not record or not (0 <= row < len(record["track_paths"])):
            return
        del record["track_paths"][row]
        self._on_playlist_changed(playlist_id)

    def remove_tracks_from_playlist_at_rows(self, playlist_id: str, rows: list):
        # Batch version of remove_track_from_playlist_at, for the song
        # list's multi-select "Remove N from Playlist" action - removed
        # highest index first so deleting one row never shifts what a
        # still-pending index further down the list actually points to.
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        for row in sorted(set(rows), reverse=True):
            if 0 <= row < len(record["track_paths"]):
                del record["track_paths"][row]
        self._on_playlist_changed(playlist_id)

    # Custom cover images are re-encoded down to this max dimension before
    # being stored (see set_playlist_cover_image) - a phone photo can
    # easily be 4000px+ per side and several MB, and the cover is only
    # ever displayed at COVER_SIZE (125px) or so; storing it at full
    # resolution would just bloat settings for no visible benefit.
    _PLAYLIST_COVER_MAX_DIMENSION = 500

    def set_playlist_cover_image(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Playlist Cover", "", "Images (*.png *.jpg *.jpeg)"
        )
        if not path:
            return

        source = QPixmap(path)
        if source.isNull():
            self.status_label.setText("That file doesn't look like a valid PNG or JPEG.")
            self.status_label.setVisible(True)
            return

        # Downscale before storing (see _PLAYLIST_COVER_MAX_DIMENSION),
        # but never upscale a smaller source image.
        if source.width() > self._PLAYLIST_COVER_MAX_DIMENSION or source.height() > self._PLAYLIST_COVER_MAX_DIMENSION:
            source = source.scaled(
                self._PLAYLIST_COVER_MAX_DIMENSION, self._PLAYLIST_COVER_MAX_DIMENSION,
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )

        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        source.save(buffer, "JPEG", 88)
        image_bytes = bytes(buffer.data())
        buffer.close()

        record["cover_bytes"] = base64.b64encode(image_bytes).decode("ascii")
        self._on_playlist_changed(playlist_id)
        self.status_label.setText(f"Updated cover for \u201c{record['name']}\u201d")
        self.status_label.setVisible(True)

    def clear_playlist_cover_image(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record or not record.get("cover_bytes"):
            return
        del record["cover_bytes"]
        self._on_playlist_changed(playlist_id)

    # ------------------------------------------------------ Playlists tab --
    def _build_playlists_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("PlaylistsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        header_row = QHBoxLayout()
        heading = QLabel("Playlists", page)
        heading.setObjectName("ArtistsHeading")
        header_row.addWidget(heading)
        header_row.addStretch(1)

        # Opens show_playlist_sort_menu() - a checkable QActionGroup menu
        # of PLAYLIST_SORT_MODES. Label text is kept in sync with the
        # current mode by _update_playlist_sort_button_text().
        self.playlist_sort_btn = QPushButton("", page)
        self.playlist_sort_btn.setObjectName("PlaylistSortButton")
        self.playlist_sort_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playlist_sort_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_sort_btn.clicked.connect(self.show_playlist_sort_menu)
        header_row.addWidget(self.playlist_sort_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._update_playlist_sort_button_text()

        self.import_playlist_btn = QPushButton("Import M3U...", page)
        self.import_playlist_btn.setObjectName("PlaylistSortButton")
        self.import_playlist_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_playlist_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.import_playlist_btn.clicked.connect(self.import_playlist_from_m3u)
        header_row.addWidget(self.import_playlist_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.new_playlist_btn = QPushButton("+  New Playlist", page)
        self.new_playlist_btn.setObjectName("NewPlaylistButton")
        self.new_playlist_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_playlist_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.new_playlist_btn.clicked.connect(lambda: self.prompt_new_playlist(None))
        header_row.addWidget(self.new_playlist_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header_row)

        # Shown instead of the grid while there are no saved playlists yet
        # (matches artists_empty_label's role on the Artists page) - the
        # grid itself is always built (see rebuild_playlist_grid), just
        # empty.
        self.playlists_empty_label = QLabel(
            "You haven't made any playlists yet. Click \u201c+ New Playlist\u201d to start one, "
            "or right-click any song or album and choose \u201cAdd to Playlist\u201d.", page
        )
        self.playlists_empty_label.setObjectName("ArtistsEmptyLabel")
        self.playlists_empty_label.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.5);")
        self.playlists_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playlists_empty_label.setWordWrap(True)
        self.playlists_empty_label.setVisible(False)
        layout.addWidget(self.playlists_empty_label)

        # Same AlbumCardWidget/grid component Library and Artists use -
        # "mode" is set to "playlist" per-card in rebuild_playlist_grid()
        # and wired directly to play_playlist()/show_playlist_card_context_menu()
        # below, the same way Artist tiles bypass the generic
        # handle_card_clicked() machinery (a playlist tile's click
        # behavior - double-click to play in place, right-click for
        # everything else - doesn't fit the single-click-to-browse/
        # double-click-to-play semantics that machinery is shared for
        # real album/track cards).
        self.playlist_grid = AutoHeightIconGrid(self)
        self.playlist_grid.setObjectName("AlbumGrid")  # same visual language as the album grid
        self.playlist_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.playlist_grid.setGridSize(GRID_SIZE)
        self.playlist_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.playlist_grid.setMovement(QListWidget.Movement.Static)
        self.playlist_grid.setSpacing(12)
        self.playlist_grid.setWordWrap(False)
        self.playlist_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.playlist_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.playlist_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.playlist_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        scroll_content = CenteredGridColumnWidget(cell_width=GRID_SIZE.width(), spacing=12)
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.addWidget(self.playlist_grid)
        scroll_layout.addStretch(1)

        scroll_area = ControlledScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(scroll_content)
        layout.addWidget(scroll_area)

        return page

    def _ordered_playlists(self) -> list:
        # (playlist_id, record) pairs in whatever order self.playlist_sort_mode
        # currently calls for - see PLAYLIST_SORT_MODES/set_playlist_sort_mode().
        items = list(self.user_playlists.items())
        mode = self.playlist_sort_mode

        if mode == "most_listened":
            # Sum of all-time play counts across every track the playlist
            # currently contains - not tracked per-playlist anywhere, just
            # derived fresh from the same play-history counts Most Played
            # already uses. created_ts as a tiebreaker (newer first) so a
            # tie between two never-played playlists doesn't fall back to
            # dict insertion order.
            counts = self.get_track_play_counts()
            def listen_score(record):
                return sum(counts.get(p, 0) for p in record.get("track_paths", []))
            items.sort(key=lambda kv: (listen_score(kv[1]), kv[1].get("created_ts", 0)), reverse=True)
        elif mode == "newest":
            items.sort(key=lambda kv: kv[1].get("created_ts", 0), reverse=True)
        elif mode == "oldest":
            items.sort(key=lambda kv: kv[1].get("created_ts", 0))
        else:  # "alphabetical", and the fallback for any unrecognized value
            items.sort(key=lambda kv: kv[1]["name"].lower())

        return items

    def set_playlist_sort_mode(self, mode: str):
        if mode not in self.PLAYLIST_SORT_MODES or mode == self.playlist_sort_mode:
            return
        self.playlist_sort_mode = mode
        self.settings.setValue("playlist_sort_mode", mode)
        self._update_playlist_sort_button_text()
        self.rebuild_playlist_grid()

    def _update_playlist_sort_button_text(self):
        if hasattr(self, "playlist_sort_btn"):
            self.playlist_sort_btn.setText(f"\u2195  {self.PLAYLIST_SORT_LABELS[self.playlist_sort_mode]}")

    def show_playlist_sort_menu(self):
        menu = QMenu(self)
        group = QActionGroup(self)
        group.setExclusive(True)
        for mode in self.PLAYLIST_SORT_MODES:
            action = QAction(self.PLAYLIST_SORT_LABELS[mode], self, checkable=True)
            action.setChecked(mode == self.playlist_sort_mode)
            action.triggered.connect(lambda checked=False, m=mode: self.set_playlist_sort_mode(m))
            group.addAction(action)
            menu.addAction(action)
        menu.exec(self.playlist_sort_btn.mapToGlobal(QPoint(0, self.playlist_sort_btn.height())))

    def rebuild_playlist_grid(self):
        if not hasattr(self, "playlist_grid"):
            return  # UI not built yet - called too early during init
        self._sync_user_playlists_into_library()
        self.playlist_grid.clear()
        ordered = self._ordered_playlists()
        self.playlists_empty_label.setVisible(not ordered)
        for playlist_id, record in ordered:
            key = self._playlist_key(playlist_id)
            meta = self.album_display_meta.get(key)
            if not meta:
                continue

            item = QListWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.setSizeHint(CARD_SIZE)
            self.playlist_grid.addItem(item)

            card = AlbumCardWidget(meta["pixmap"], meta["title"], meta["artist"], card_size=CARD_SIZE, is_mix=True)
            card.mode = "playlist"
            card.album_key = key
            # Deliberately no card.clicked wiring - a single click on a
            # playlist tile does nothing (beyond AlbumCardWidget's own
            # built-in press-pulse feedback) rather than navigating
            # anywhere. Double-click opens the dedicated Playlist Tracks
            # view (see open_playlist_detail_view) - the same destination
            # right-click -> "View Tracks" goes to, just one gesture
            # closer. Starting playback is a right-click ("Play") or the
            # Play button inside that view away, not tied to the double-
            # click anymore.
            card.doubleClicked.connect(lambda k=key: self.handle_playlist_card_clicked(k))
            card.rightClicked.connect(lambda c=card: self.show_playlist_card_context_menu(c))
            card.filesDropped.connect(lambda urls, pid=playlist_id: self.handle_files_dropped_on_playlist(pid, urls))
            self.playlist_grid.setItemWidget(item, card)

            if key == self.active_playing_album_key:
                card.set_accent(self._current_accent)
                card.set_now_playing(True)
                self._now_playing_card_widgets.append(card)

        self.playlist_grid.update_height()

    def handle_playlist_card_clicked(self, key: str):
        # "View Tracks" from a playlist card's context menu - opens the
        # dedicated Playlist Tracks view (see open_playlist_detail_view),
        # a standalone screen built just for this rather than a detour
        # through the Library page's shared album panel/song_list_widget.
        # Doesn't start playback - see play_playlist() for that.
        self.open_playlist_detail_view(key)

    def play_playlist(self, key: str, start_row: int = 0):
        # Double-click, "Play" from a context menu, or the big Play button/
        # a row double-click in the Playlist Tracks view - starts the
        # playlist playing right where you are, without navigating
        # anywhere. Deliberately doesn't touch browsing_album_key/
        # browsing_tracks (what the Library page's track panel shows) or
        # switch_top_level_tab - playing something from a playlist card or
        # from the dedicated Playlist Tracks view shouldn't yank you over
        # to the Library page just to do it.
        # start_row lets the Playlist Tracks view start playback from
        # whichever row was actually clicked/double-clicked, rather than
        # always jumping back to track 0 - see _play_playlist_detail_item.
        track_paths = self.album_tracks.get(key, [])
        if not track_paths:
            return
        self.active_playing_tracks = list(track_paths)
        self.active_playing_album_key = key
        self._refresh_now_playing_outlines()
        self.play_track_at(start_row)

    def show_playlist_card_context_menu(self, card: AlbumCardWidget):
        if card.mode != "playlist" or not card.album_key:
            return
        playlist_id = card.album_key[len(self.PLAYLIST_KEY_PREFIX):]
        if playlist_id not in self.user_playlists:
            return

        menu = QMenu(self)
        play_action = QAction("Play", self)
        play_action.triggered.connect(lambda checked=False, k=card.album_key: self.play_playlist(k))
        menu.addAction(play_action)

        view_action = QAction("View Tracks", self)
        view_action.triggered.connect(lambda checked=False, k=card.album_key: self.handle_playlist_card_clicked(k))
        menu.addAction(view_action)

        track_paths = self.album_tracks.get(card.album_key, [])
        menu.addSeparator()
        self._add_queue_and_playlist_actions(menu, track_paths)

        menu.addSeparator()
        self._add_playlist_edit_actions(menu, playlist_id)

        menu.exec(QCursor.pos())

    # ---------------------------------------------------- Playlist Detail view --
    # A fully standalone screen for "what's in this playlist" - built from
    # scratch here rather than reusing the Library page's album panel/
    # song_list_widget (which is what "View Tracks" used to jump you into).
    # Follows the same detail-view pattern as Showcase/Lyrics/Queue above:
    # not a tab, just somewhere you drop into and back out of via
    # _enter_detail_view()/close_current_view().
    def _build_playlist_detail_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("PlaylistDetailPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 0, 30, 20)
        layout.setSpacing(16)

        top_row = QHBoxLayout()
        self.playlist_detail_back_btn = QPushButton("\u2190  Playlists", page)
        self.playlist_detail_back_btn.setObjectName("ShowcaseBackButton")
        self.playlist_detail_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playlist_detail_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_detail_back_btn.clicked.connect(self.close_current_view)
        top_row.addWidget(self.playlist_detail_back_btn)
        top_row.addStretch(1)

        self.playlist_detail_menu_btn = QPushButton("\u22EF", page)
        self.playlist_detail_menu_btn.setObjectName("PlaylistDetailMenuButton")
        self.playlist_detail_menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playlist_detail_menu_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_detail_menu_btn.clicked.connect(self.show_playlist_detail_menu)
        top_row.addWidget(self.playlist_detail_menu_btn)
        layout.addLayout(top_row)

        # --- Hero: cover, name, stats, Play -------------------------------
        hero_row = QHBoxLayout()
        hero_row.setSpacing(20)

        self.playlist_detail_cover = QLabel(page)
        self.playlist_detail_cover.setFixedSize(160, 160)
        self.playlist_detail_cover.setObjectName("PlaylistDetailCover")
        self.playlist_detail_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_row.addWidget(self.playlist_detail_cover)

        hero_info_col = QVBoxLayout()
        hero_info_col.setSpacing(6)
        hero_info_col.addStretch(1)

        self.playlist_detail_title = TwoLineHeadingLabel("", page)
        self.playlist_detail_title.setObjectName("PlaylistDetailTitle")
        self.playlist_detail_title.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playlist_detail_title.setToolTip("Click to rename")
        self.playlist_detail_title.clicked.connect(self._rename_playlist_detail)
        hero_info_col.addWidget(self.playlist_detail_title)

        self.playlist_detail_subtitle = QLabel("", page)
        self.playlist_detail_subtitle.setObjectName("PlaylistDetailSubtitle")
        hero_info_col.addWidget(self.playlist_detail_subtitle)

        hero_info_col.addSpacing(8)

        self.playlist_detail_play_btn = QPushButton("\u25B6  Play", page)
        self.playlist_detail_play_btn.setObjectName("PlaylistDetailPlayButton")
        self.playlist_detail_play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playlist_detail_play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_detail_play_btn.clicked.connect(self._handle_playlist_detail_play_button_clicked)
        play_row = QHBoxLayout()
        play_row.addWidget(self.playlist_detail_play_btn)
        play_row.addStretch(1)
        hero_info_col.addLayout(play_row)

        hero_info_col.addStretch(1)
        hero_row.addLayout(hero_info_col, stretch=1)
        layout.addLayout(hero_row)

        # --- Track list -----------------------------------------------------
        self.playlist_detail_empty_label = QLabel(
            "This playlist is empty. Right-click any song or album and "
            "choose \u201cAdd to Playlist\u201d.", page
        )
        self.playlist_detail_empty_label.setObjectName("ArtistsEmptyLabel")
        self.playlist_detail_empty_label.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.5);")
        self.playlist_detail_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playlist_detail_empty_label.setWordWrap(True)
        self.playlist_detail_empty_label.setVisible(False)
        layout.addWidget(self.playlist_detail_empty_label)

        # A directly-scrolling PlaylistDetailListWidget (see that class) -
        # a custom PlaylistTrackRowWidget per item, same "list widget owns
        # its own scrolling, no nested ControlledScrollArea" approach
        # song_list_widget/queue_list_widget already use, rather than
        # AutoHeightIconGrid's "report your real height, let a parent
        # scroll area handle it" approach the card grids need. Also owns
        # the animated now-playing highlight - see set_now_playing_row.
        self.playlist_detail_list = PlaylistDetailListWidget(page)
        self.playlist_detail_list.setObjectName("PlaylistDetailList")
        self.playlist_detail_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_detail_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.playlist_detail_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Ctrl/Shift-click to select several songs (right-click then acts on
        # all of them); drag rows to reorder a playlist (not a mix).
        self.playlist_detail_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.playlist_detail_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.playlist_detail_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.playlist_detail_list.model().rowsMoved.connect(self._on_playlist_detail_reordered)
        self.playlist_detail_list.itemDoubleClicked.connect(self._play_playlist_detail_item)
        self.playlist_detail_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.playlist_detail_list.customContextMenuRequested.connect(self._show_playlist_detail_context_menu)
        layout.addWidget(self.playlist_detail_list, stretch=1)

        return page

    def open_playlist_detail_view(self, key: str):
        self.playlist_detail_key = key
        self._refresh_playlist_detail_header()
        self._refresh_playlist_detail_list()
        self._enter_detail_view(self.VIEW_PLAYLIST_TRACKS, self.playlist_detail_back_btn)

    def _playlist_hero_cover_pixmap(self, playlist_id: str, record: dict, size: int = 160, radius: int = 16) -> QPixmap:
        # Same source-of-truth as the playlist grid's card cover (see
        # _playlist_cover_pixmap) - a custom image if one's been set,
        # otherwise this playlist's own stable generated gradient tile -
        # just decoded/generated fresh at the larger hero size instead of
        # CARD_SIZE, so it stays sharp rather than a blown-up thumbnail.
        cover_b64 = record.get("cover_bytes")
        if cover_b64:
            try:
                return self.cover_bytes_to_pixmap(base64.b64decode(cover_b64), size=size, radius=radius)
            except (ValueError, binascii.Error):
                pass
        return self.generate_mix_cover_pixmap(
            style="playlist", size=size, radius=radius, override_colors=self._playlist_cover_colors(playlist_id)
        )

    def _track_duration_ms(self, path: str) -> int:
        if path in self._track_duration_cache:
            return self._track_duration_cache[path]
        duration_ms = 0
        try:
            audio = MutagenFile(path)
            if audio is not None and audio.info is not None:
                duration_ms = int(audio.info.length * 1000)
        except Exception:
            pass
        self._track_duration_cache[path] = duration_ms
        return duration_ms

    def _format_total_duration(self, total_ms: int) -> str:
        total_seconds = total_ms // 1000
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        if hours > 0:
            return f"{hours} hr {minutes} min"
        return f"{minutes} min"

    def _refresh_playlist_detail_header(self):
        key = self.playlist_detail_key
        is_playlist = bool(key) and key.startswith(self.PLAYLIST_KEY_PREFIX)
        is_mix = bool(key) and key.startswith(self.MIX_KEY_PREFIX)
        if not is_playlist and not is_mix:
            return

        if is_playlist:
            playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
            record = self.user_playlists.get(playlist_id)
            if not record:
                return
            self.playlist_detail_cover.setPixmap(self._playlist_hero_cover_pixmap(playlist_id, record))
            self.playlist_detail_title.setText(record.get("name", "Untitled Playlist"))
            track_paths = record.get("track_paths", [])
            kind_label = "Playlist"
        else:
            meta = self.album_display_meta.get(key)
            if not meta:
                return
            # Regenerated fresh at hero size rather than reused straight
            # off meta["pixmap"] - that one's decoded/sized for a grid
            # card, not this much bigger cover slot (same reasoning as
            # _playlist_hero_cover_pixmap for a real playlist's cover).
            self.playlist_detail_cover.setPixmap(
                self.generate_mix_cover_pixmap(style=meta.get("mix_style", "replay"), size=160, radius=16)
            )
            self.playlist_detail_title.setText(meta.get("title", "Mix"))
            track_paths = self.album_tracks.get(key, [])
            kind_label = "Mix"

        # Rename-by-click and the "..." menu (Rename/Set Cover/Delete) are
        # playlist-only concepts - a smart mix's name and cover are
        # generated, and "deleting" one isn't a thing the way it is for
        # something someone actually made (see _rename_playlist_detail/
        # show_playlist_detail_menu, which already no-op for a mix key -
        # this just stops them from looking clickable in the first place).
        self.playlist_detail_title.setCursor(
            Qt.CursorShape.PointingHandCursor if is_playlist else Qt.CursorShape.ArrowCursor
        )
        self.playlist_detail_title.setToolTip("Click to rename" if is_playlist else "")
        self.playlist_detail_menu_btn.setVisible(bool(track_paths) or is_playlist)  # mixes get "Save as Playlist" 

        count = len(track_paths)
        track_word = "track" if count == 1 else "tracks"
        subtitle = f"{kind_label} \u2022 {count} {track_word}"
        if track_paths:
            total_ms = sum(self._track_duration_ms(p) for p in track_paths)
            if total_ms > 0:
                subtitle += f" \u2022 {self._format_total_duration(total_ms)}"
        self.playlist_detail_subtitle.setText(subtitle)

    def _refresh_playlist_detail_list(self):
        if not hasattr(self, "playlist_detail_list"):
            return  # UI not built yet - called too early during init
        key = self.playlist_detail_key
        self.playlist_detail_list.clear()
        track_paths = self.album_tracks.get(key, []) if key else []
        is_playlist = bool(key and key.startswith(self.PLAYLIST_KEY_PREFIX))
        self.playlist_detail_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove if is_playlist else QAbstractItemView.DragDropMode.NoDragDrop
        )
        self.playlist_detail_empty_label.setVisible(not track_paths)
        self.playlist_detail_list.setVisible(bool(track_paths))

        for i, path in enumerate(track_paths, start=1):
            title = self.get_track_title(path)
            # Reuses whichever pixmap is already cached for this track's
            # real album (decoded once at scan time), the same shortcut
            # _build_queue_row_widget takes, instead of re-reading each
            # file's embedded cover fresh just for a 40px thumbnail.
            album_key = self.track_to_album_key.get(path)
            meta = self.album_display_meta.get(album_key) if album_key else None
            artist_name = (meta.get("artist") if meta else None) or "Unknown Artist"
            pixmap = self._queue_row_art_pixmap(meta["pixmap"] if meta else None, size=40, radius=6)
            duration_text = format_time(self._track_duration_ms(path))

            row_widget = PlaylistTrackRowWidget(i, pixmap, title, artist_name, duration_text)
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 56))
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.playlist_detail_list.addItem(item)
            self.playlist_detail_list.setItemWidget(item, row_widget)

        self._refresh_playlist_detail_now_playing(animate=False)

    def _refresh_playlist_detail_now_playing(self, animate: bool = True):
        if not hasattr(self, "playlist_detail_list"):
            return
        key = self.playlist_detail_key
        is_active = key is not None and key == self.active_playing_album_key
        target_row = self.current_track_index if is_active else -1
        self.playlist_detail_list.set_now_playing_row(target_row, animate=animate)
        self._refresh_playlist_detail_play_button()

    def _refresh_playlist_detail_play_button(self):
        # Three states: "Playing" while this exact playlist is the one
        # actually playing right now (same note-glyph convention
        # PlaylistTrackRowWidget's own now-playing rows use elsewhere in
        # this view), "Paused" while it's still the active context but
        # playback is paused rather than stopped, and plain "Play" the
        # rest of the time - playback moved to something else entirely
        # (a different playlist, an album, a mix...), or nothing's
        # playing at all.
        if not hasattr(self, "playlist_detail_play_btn"):
            return
        is_active = self.playlist_detail_key is not None and self.playlist_detail_key == self.active_playing_album_key
        if is_active and self.is_playing:
            text = "\u266A  Playing"
        elif is_active:
            text = "\u23F8  Paused"
        else:
            text = "\u25B6  Play"
        self.playlist_detail_play_btn.setText(text)

    def _handle_playlist_detail_play_button_clicked(self):
        # While this playlist is already the active context (whether
        # actually playing or just paused), the button's job is to
        # resume/pause it in place, matching what "Playing"/"Paused"
        # actually promise - restarting from track 0 every time you
        # only meant to un-pause would undo wherever you actually were.
        # play_playlist() (start over from track 0) is reserved for
        # when playback isn't already here at all.
        if not self.playlist_detail_key:
            return
        if self.playlist_detail_key == self.active_playing_album_key:
            self.toggle_play()
        else:
            self.play_playlist(self.playlist_detail_key)

    def _on_playlist_detail_reordered(self, *args):
        # The rows already moved on screen; save the new order once the
        # drop has finished (rebuilding the list mid-drop isn't safe).
        QTimer.singleShot(0, self._save_playlist_detail_order)

    def _save_playlist_detail_order(self):
        key = self.playlist_detail_key
        if not key or not key.startswith(self.PLAYLIST_KEY_PREFIX):
            return
        playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
        record = self.user_playlists.get(playlist_id)
        if not record:
            return
        new_order = [self.playlist_detail_list.item(i).data(Qt.ItemDataRole.UserRole)
                     for i in range(self.playlist_detail_list.count())]
        if None in new_order or sorted(new_order) != sorted(record["track_paths"]):
            self._refresh_playlist_detail_list()  # something odd happened - redraw from saved data
            return
        if new_order != record["track_paths"]:
            record["track_paths"] = new_order
            self._on_playlist_changed(playlist_id)

    def _play_playlist_detail_item(self, item: QListWidgetItem):
        row = self.playlist_detail_list.row(item)
        if self.playlist_detail_key:
            self.play_playlist(self.playlist_detail_key, start_row=row)

    def _show_playlist_detail_context_menu(self, pos):
        item = self.playlist_detail_list.itemAt(pos)
        if item is None:
            return
        row = self.playlist_detail_list.row(item)
        key = self.playlist_detail_key
        track_paths = self.album_tracks.get(key, []) if key else []
        if not (0 <= row < len(track_paths)):
            return
        # Right-clicking one of several selected songs acts on all of them;
        # right-clicking anywhere else acts on just that song.
        selected_rows = sorted(self.playlist_detail_list.row(i) for i in self.playlist_detail_list.selectedItems())
        if row not in selected_rows:
            self.playlist_detail_list.clearSelection()
            item.setSelected(True)
            selected_rows = [row]
        rows = [r for r in selected_rows if 0 <= r < len(track_paths)]
        paths = [track_paths[r] for r in rows]

        menu = QMenu(self)
        if len(rows) == 1:
            play_action = QAction("Play", self)
            play_action.triggered.connect(lambda checked=False, k=key, r=row: self.play_playlist(k, start_row=r))
            menu.addAction(play_action)
            menu.addSeparator()
        self._add_queue_and_playlist_actions(menu, paths)

        if key and key.startswith(self.PLAYLIST_KEY_PREFIX):
            playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
            menu.addSeparator()
            label = "Remove from Playlist" if len(rows) == 1 else f"Remove {len(rows)} Songs from Playlist"
            remove_action = QAction(label, self)
            remove_action.triggered.connect(
                lambda checked=False, pid=playlist_id, rs=rows: self.remove_tracks_from_playlist_at_rows(pid, rs)
            )
            menu.addAction(remove_action)
        # Deliberately no "Remove from Mix" for a __mix__ key here - the
        # Made For You mixes are algorithmically generated, not something
        # a person edits track-by-track, so this view is read-only for
        # them (see _add_queue_and_playlist_actions for the matching "no
        # Add to Mix" side of the same rule).

        menu.exec(self.playlist_detail_list.viewport().mapToGlobal(pos))

    def _rename_playlist_detail(self):
        # Wired to playlist_detail_title's click signal - a quicker path
        # to the same rename dialog as the "..." menu's "Rename..." action,
        # for anyone used to streaming apps where the title itself is the
        # rename shortcut.
        key = self.playlist_detail_key
        if not key or not key.startswith(self.PLAYLIST_KEY_PREFIX):
            return
        self.prompt_rename_playlist(key[len(self.PLAYLIST_KEY_PREFIX):])

    def _add_playlist_edit_actions(self, menu: QMenu, playlist_id: str):
        # Rename / cover / export / delete - shared by the playlist card's
        # right-click menu and the playlist page's "..." button.
        def add(label, slot):
            menu.addAction(label).triggered.connect(lambda checked=False, pid=playlist_id: slot(pid))

        add("Rename...", self.prompt_rename_playlist)
        add("Set Cover Image...", self.set_playlist_cover_image)
        if self.user_playlists[playlist_id].get("cover_bytes"):
            add("Remove Cover Image", self.clear_playlist_cover_image)
        menu.addSeparator()
        add("Duplicate", self.duplicate_playlist)
        add("Export as M3U...", self.export_playlist_as_m3u)
        menu.addSeparator()
        add("Delete Playlist", self.prompt_delete_playlist)

    def show_playlist_detail_menu(self):
        key = self.playlist_detail_key
        if not key:
            return
        menu = QMenu(self)
        if key.startswith(self.PLAYLIST_KEY_PREFIX):
            playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
            if playlist_id not in self.user_playlists:
                return
            self._add_playlist_edit_actions(menu, playlist_id)
        else:  # a Home mix
            menu.addAction("Save as Playlist...").triggered.connect(
                lambda checked=False, k=key: self.save_mix_as_playlist(k))

        menu.exec(self.playlist_detail_menu_btn.mapToGlobal(QPoint(0, self.playlist_detail_menu_btn.height())))

    def _refresh_playlist_detail_if_open(self, key: str):
        # Called after any edit that could change what this view is
        # showing (rename, cover change, tracks added/removed) - a no-op
        # unless that specific playlist happens to be the one currently
        # open here. Only ever a real playlist's key in practice now that
        # mixes are read-only, but takes any key generically since
        # nothing about it actually depends on that.
        if self.playlist_detail_key == key:
            self._refresh_playlist_detail_header()
            self._refresh_playlist_detail_list()
