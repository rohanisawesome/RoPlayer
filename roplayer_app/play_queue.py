"""The play queue (Up Next) and its panel."""
import os
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import (
    QAction,
    QColor,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from typing import Optional
from roplayer_app.cards import QueueTrackRowWidget
from roplayer_app.widgets import ElidingLabel


class QueueMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    # -------------------------------------------------------- Queue view --
    def _build_queue_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("QueuePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 0, 30, 20)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        self.queue_back_btn = QPushButton("\u2190  Library", page)
        self.queue_back_btn.setObjectName("ShowcaseBackButton")
        self.queue_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.queue_back_btn.clicked.connect(self.close_current_view)
        top_row.addWidget(self.queue_back_btn)
        top_row.addStretch(1)

        self.queue_clear_btn = QPushButton("Clear Queue", page)
        self.queue_clear_btn.setObjectName("ArtistFilterClearButton")
        self.queue_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.queue_clear_btn.clicked.connect(self.clear_queue)
        top_row.addWidget(self.queue_clear_btn)
        layout.addLayout(top_row)

        self.queue_heading = QLabel("Queue", page)
        self.queue_heading.setObjectName("ArtistsHeading")
        layout.addWidget(self.queue_heading)

        # --- Now Playing card ---------------------------------------------
        # Always shown whenever something's loaded, independent of whether
        # the manual queue below has anything in it - answers "what's
        # playing, and where is it playing from" (a real album/playlist/
        # mix, or a manually-queued track) before the sections below answer
        # "what's coming after it". Kept in sync by _refresh_queue_panel(),
        # called both on every queue mutation and (via refresh_views_if_active)
        # on every track change while this view happens to be open.
        now_playing_card = QWidget(page)
        now_playing_card.setObjectName("QueueNowPlayingCard")
        # Capped - without this, this card was the widget that ended up
        # absorbing leftover vertical space whenever both lists below it
        # were empty/hidden (e.g. a single-track playlist with nothing
        # manually queued), stretching it into a tall, oddly-spaced-out
        # mess instead of staying a compact row.
        now_playing_card.setMaximumHeight(80)
        now_playing_row = QHBoxLayout(now_playing_card)
        now_playing_row.setContentsMargins(10, 10, 14, 10)
        now_playing_row.setSpacing(12)

        self.queue_now_playing_art = QLabel(now_playing_card)
        self.queue_now_playing_art.setFixedSize(52, 52)
        self.queue_now_playing_art.setObjectName("QueueNowPlayingArt")
        self.queue_now_playing_art.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.queue_now_playing_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        now_playing_row.addWidget(self.queue_now_playing_art)

        now_playing_text_col = QVBoxLayout()
        now_playing_text_col.setSpacing(2)
        self.queue_now_playing_title = ElidingLabel("Nothing playing", now_playing_card)
        self.queue_now_playing_title.setObjectName("QueueNowPlayingTitle")
        self.queue_now_playing_subtitle = ElidingLabel("", now_playing_card)
        self.queue_now_playing_subtitle.setObjectName("QueueNowPlayingSubtitle")
        now_playing_text_col.addWidget(self.queue_now_playing_title)
        now_playing_text_col.addWidget(self.queue_now_playing_subtitle)
        now_playing_row.addLayout(now_playing_text_col, stretch=1)

        layout.addWidget(now_playing_card)

        # --- "Next in Queue" - the manual queue, reorderable ---------------
        self.queue_next_heading = QLabel("Next in Queue", page)
        self.queue_next_heading.setObjectName("PinnedSectionHeading")
        layout.addWidget(self.queue_next_heading)

        # Shown instead of the list while nothing's manually queued -
        # _refresh_queue_panel() toggles this and queue_list_widget's
        # visibility together based on whether play_queue has anything in
        # it.
        self.queue_empty_label = QLabel(
            "Nothing manually queued. Right-click any track or album and "
            "choose \u201cPlay Next\u201d or \u201cAdd to Queue\u201d.", page
        )
        self.queue_empty_label.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.45); padding-left: 2px;")
        self.queue_empty_label.setWordWrap(True)
        self.queue_empty_label.setVisible(False)
        layout.addWidget(self.queue_empty_label)

        # Drag-and-drop reorderable (InternalMove) - _on_queue_reordered()
        # re-derives self.play_queue's order from the widget afterward.
        # Capped height (rather than stretch=1) since this is usually a
        # short, deliberately-added list - "Next from X" below is what
        # gets the remaining page space.
        self.queue_list_widget = QListWidget(page)
        self.queue_list_widget.setObjectName("QueueListWidget")
        self.queue_list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.queue_list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_list_widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.queue_list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.queue_list_widget.setMaximumHeight(220)
        self.queue_list_widget.model().rowsMoved.connect(self._on_queue_reordered)
        self.queue_list_widget.itemDoubleClicked.connect(self._handle_queue_item_double_clicked)
        self.queue_list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_list_widget.customContextMenuRequested.connect(self._show_queue_context_menu)
        self.queue_list_widget.setVisible(False)
        layout.addWidget(self.queue_list_widget)

        # --- "Next from X" - preview of the current context continuing ----
        # Not reorderable/removable (it's just a preview of an order
        # that's already determined by the album/playlist/mix itself) -
        # double-click jumps straight to that track; right-click offers
        # Play Now plus the same Play Next/Add to Queue/Add to Playlist
        # actions available everywhere else.
        self.queue_context_heading = QLabel("", page)
        self.queue_context_heading.setObjectName("PinnedSectionHeading")
        self.queue_context_heading.setVisible(False)
        layout.addWidget(self.queue_context_heading)

        self.queue_context_list_widget = QListWidget(page)
        self.queue_context_list_widget.setObjectName("QueueListWidget")
        self.queue_context_list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.queue_context_list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_context_list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.queue_context_list_widget.itemDoubleClicked.connect(self._handle_queue_context_item_double_clicked)
        self.queue_context_list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_context_list_widget.customContextMenuRequested.connect(self._show_queue_context_preview_menu)
        self.queue_context_list_widget.setVisible(False)
        layout.addWidget(self.queue_context_list_widget, stretch=1)

        # Takes the list's place (same slot, right below the same always-
        # visible heading) when there's genuinely nothing left to preview -
        # e.g. the last track of an album with repeat/shuffle both off.
        # Previously the whole section (heading and list both) just
        # vanished at that point, which meant everything below the Now
        # Playing card visibly shifted position the moment the second-to-
        # last track finished - jarring for something that's just normal
        # playback progressing, not a real layout change.
        self.queue_context_empty_label = QLabel("That's the last track \u2014 nothing queued up after this.", page)
        self.queue_context_empty_label.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.45); padding-left: 2px;")
        self.queue_context_empty_label.setWordWrap(True)
        self.queue_context_empty_label.setVisible(False)
        layout.addWidget(self.queue_context_empty_label, stretch=1)

        # Shown instead of everything above when nothing's loaded at all.
        self.queue_nothing_playing_label = QLabel(
            "Nothing's playing yet. Start an album, mix, or playlist, and "
            "this view will show what's up next.", page
        )
        self.queue_nothing_playing_label.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.5);")
        self.queue_nothing_playing_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.queue_nothing_playing_label.setWordWrap(True)
        self.queue_nothing_playing_label.setVisible(False)
        layout.addWidget(self.queue_nothing_playing_label)

        return page

    def open_queue_view(self):
        self._refresh_queue_panel()
        self._enter_detail_view(self.VIEW_QUEUE, self.queue_back_btn)

    def toggle_queue_view(self):
        if self.view_stack.currentIndex() == self.VIEW_QUEUE:
            self.close_current_view()
        else:
            self.open_queue_view()

    # --------------------------------------------------------- Play queue --
    def _play_next_from_queue(self):
        if self.active_playing_album_key != self.QUEUE_KEY:
            # First dip into the queue since regular playback last
            # advanced on its own - remember exactly where to resume once
            # the queue drains. If we're already mid-queue (consuming a
            # second/third queued track in a row), the real context to
            # return to was already captured on the way in.
            self._queue_return_context = (
                self.active_playing_tracks, self.active_playing_album_key, self.current_track_index,
            )
        path = self.play_queue.pop(0)
        self._refresh_queue_panel()
        if not os.path.exists(path):
            self.status_label.setText(f"File missing, skipping: {os.path.basename(path)}")
            self.status_label.setVisible(True)
            self.play_next()  # try the next queued item, or fall through to restoring context
            return
        self.active_playing_tracks = [path]
        self.active_playing_album_key = self.QUEUE_KEY
        self._refresh_now_playing_outlines()
        self.play_track_at(0)

    def _play_queue_item_at(self, index: int):
        # "Play Now" from the queue view - jumps straight to that item,
        # the same as if everything ahead of it in the queue had already
        # played through and been consumed.
        if not (0 <= index < len(self.play_queue)):
            return
        if self.active_playing_album_key != self.QUEUE_KEY:
            self._queue_return_context = (
                self.active_playing_tracks, self.active_playing_album_key, self.current_track_index,
            )
        del self.play_queue[:index]
        path = self.play_queue.pop(0)
        self._refresh_queue_panel()
        if not os.path.exists(path):
            self.status_label.setText(f"File missing, skipping: {os.path.basename(path)}")
            self.status_label.setVisible(True)
            self.play_next()
            return
        self.active_playing_tracks = [path]
        self.active_playing_album_key = self.QUEUE_KEY
        self._refresh_now_playing_outlines()
        self.play_track_at(0)

    def play_next_tracks(self, track_paths: list):
        # Inserts at the very front of the queue, so these play
        # immediately after whatever's currently playing - ahead of
        # anything already waiting.
        existing = [p for p in track_paths if os.path.exists(p)]
        if not existing:
            return
        self.play_queue[0:0] = existing
        self._refresh_queue_panel()
        self._pulse_queue_rows(range(0, len(existing)))
        noun = "track" if len(existing) == 1 else "tracks"
        self.status_label.setText(f"Playing next: {len(existing)} {noun}")
        self.status_label.setVisible(True)

    def add_tracks_to_queue(self, track_paths: list):
        existing = [p for p in track_paths if os.path.exists(p)]
        if not existing:
            return
        start = len(self.play_queue)
        self.play_queue.extend(existing)
        self._refresh_queue_panel()
        self._pulse_queue_rows(range(start, start + len(existing)))
        noun = "track" if len(existing) == 1 else "tracks"
        self.status_label.setText(f"Added to queue: {len(existing)} {noun}")
        self.status_label.setVisible(True)

    def _remove_from_queue_at(self, row: int):
        if 0 <= row < len(self.play_queue):
            del self.play_queue[row]
            self._refresh_queue_panel()

    def clear_queue(self):
        self.play_queue = []
        self._refresh_queue_panel()

    def _effective_playback_context(self) -> tuple:
        # (tracks, album_key, current_index) - the "real" playback context
        # that the manual queue will eventually hand playback back to once
        # it drains (see play_next()), whether or not we're actually
        # mid-queue right now. Used to preview what's coming up after the
        # queue empties out, rather than just going blank while a manually
        # queued track happens to be what's sounding this exact moment.
        if self.active_playing_album_key == self.QUEUE_KEY and self._queue_return_context is not None:
            return self._queue_return_context
        return self.active_playing_tracks, self.active_playing_album_key, self.current_track_index

    def _compute_upcoming_context_tracks(self) -> list:
        tracks, _album_key, index = self._effective_playback_context()
        if not tracks or index < 0:
            return []

        # Only meaningful for the actual live context, not the ephemeral
        # single-track manual-queue detour (shuffle_order isn't tracked
        # for that, and repeat-playlist wrapping the queue's own single
        # "track list" back to itself wouldn't mean anything either) - a
        # plain running-order preview is a reasonable fallback for that
        # edge case.
        is_live_context = self.active_playing_album_key != self.QUEUE_KEY

        if self.playback_mode == 3 and is_live_context:
            # Shuffle - walk the exact same precomputed order play_next()
            # itself advances through (see _ensure_shuffle_order), so this
            # always matches what will actually play next instead of
            # showing the plain album order shuffle wouldn't follow.
            self._ensure_shuffle_order()
            upcoming_indices = self.shuffle_order[self.shuffle_position + 1:]
            return [tracks[i] for i in upcoming_indices if 0 <= i < len(tracks)]

        if self.playback_mode == 1 and is_live_context:
            # Repeat playlist - once the plain remaining tracks run out,
            # keep going by wrapping back around to the start, since
            # that's genuinely what plays next rather than the preview
            # just trailing off into empty space.
            return tracks[index + 1:] + tracks[:index]

        # Off, or repeat-single - repeat-single doesn't actually change
        # the underlying album/playlist order, it just holds the current
        # track in place, so it gets the same plain running-order preview
        # "off" does rather than anything special (showing this one track
        # forever, or nothing at all, would be more confusing than just
        # leaving the preview as the normal, stable order it'll resume
        # once repeat-single gets turned back off).
        return tracks[index + 1:]

    def _effective_playback_context_label(self) -> str:
        _tracks, album_key, _index = self._effective_playback_context()
        meta = self.album_display_meta.get(album_key)
        return meta.get("title", "") if meta else ""

    def _queue_row_art_pixmap(self, source_pixmap: Optional[QPixmap], size: int, radius: int) -> QPixmap:
        # Paints straight onto a fresh, guaranteed-exact size x size
        # canvas in one pass - the same direct approach cover_bytes_to_pixmap
        # already uses for every other cover in the app - rather than
        # chaining separate scaled()/copy() calls on an already-processed
        # cached pixmap, which could compound rounding/DPI quirks from
        # however that pixmap was produced upstream (e.g. a smart mix's
        # generated tile, or a real album cover already scaled once at
        # COVER_SIZE) into a mis-sized or misaligned result.
        target = QPixmap(size, size)
        target.fill(Qt.GlobalColor.transparent)
        painter = QPainter(target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(0, 0, size, size, radius, radius)
        painter.setClipPath(clip_path)

        if source_pixmap is not None and not source_pixmap.isNull():
            # Scale so the shorter side exactly fills `size`, then draw
            # centered - covers the whole target (KeepAspectRatioByExpanding),
            # cropping evenly on whichever axis overflows.
            scaled = source_pixmap.scaled(
                size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation,
            )
            x = (scaled.width() - size) // 2
            y = (scaled.height() - size) // 2
            painter.drawPixmap(-x, -y, scaled)
        else:
            painter.fillRect(0, 0, size, size, QColor(38, 42, 50))

        painter.end()
        return target

    def _pulse_queue_rows(self, indices):
        # Flashes the just-added row(s) in "Next in Queue" - visual
        # confirmation of exactly what landed where, right after a
        # Play Next/Add to Queue action. Called right after
        # _refresh_queue_panel() has freshly (re)built the row widgets, so
        # these are guaranteed to be brand new instances, not ones about
        # to be immediately torn down.
        if not hasattr(self, "queue_list_widget"):
            return
        for i in indices:
            item = self.queue_list_widget.item(i)
            if item is None:
                continue
            widget = self.queue_list_widget.itemWidget(item)
            if isinstance(widget, QueueTrackRowWidget):
                widget.play_click_pulse()

    def _build_queue_row_widget(self, path: str) -> QueueTrackRowWidget:
        # Cover art + title + artist - the same shape the Now Playing card
        # above these lists uses, rather than a bare text line. Reuses
        # whatever pixmap is already cached for this track's real album
        # (decoded once at scan time) instead of re-reading the file.
        title = self.get_track_title(path)
        album_key = self.track_to_album_key.get(path)
        meta = self.album_display_meta.get(album_key) if album_key else None
        artist_name = (meta.get("artist") if meta else None) or "Unknown Artist"
        pixmap = self._queue_row_art_pixmap(meta["pixmap"] if meta else None, size=40, radius=6)
        return QueueTrackRowWidget(pixmap, title, artist_name)

    def _refresh_queue_panel(self):
        self._save_queue_state()  # the queue is remembered between launches
        # Lights up queue_btn whenever anything's manually queued,
        # independent of whether the queue view itself is currently open -
        # a quick visual "yes, something's queued" affordance from the
        # transport bar. Only pulses on the empty->non-empty transition
        # (not every refresh) - that's the one moment worth calling
        # attention to; reordering/removing items shouldn't re-flash it.
        if hasattr(self, "queue_btn"):
            is_active = bool(self.play_queue)
            self.queue_btn.setProperty("active", "1" if is_active else "0")
            self.queue_btn.style().unpolish(self.queue_btn)
            self.queue_btn.style().polish(self.queue_btn)

        if not hasattr(self, "queue_list_widget"):
            return  # UI not built yet - called too early during init

        has_current_track = 0 <= self.current_track_index < len(self.active_playing_tracks)

        # --- Now Playing card -----------------------------------------
        # Same plain "track title / artist" format as every row below it -
        # no "Playing from X" here (that context is what the "Next from X"
        # section heading is for).
        self.queue_now_playing_art.setVisible(has_current_track)
        if has_current_track:
            self.queue_now_playing_art.setPixmap(
                self._queue_row_art_pixmap(self.now_playing_art.pixmap(), size=52, radius=8)
            )
            self.queue_now_playing_title.setText(self.now_playing_label.text() or "Nothing playing")
            self.queue_now_playing_subtitle.setText(self.now_playing_artist_label.text())
        else:
            self.queue_now_playing_title.setText("Nothing playing")
            self.queue_now_playing_subtitle.setText("")

        # --- "Next in Queue" (the manual queue, reorderable) -----------
        self.queue_list_widget.blockSignals(True)
        self.queue_list_widget.clear()
        for path in self.play_queue:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setSizeHint(QSize(0, 54))
            self.queue_list_widget.addItem(item)
            self.queue_list_widget.setItemWidget(item, self._build_queue_row_widget(path))
        self.queue_list_widget.blockSignals(False)

        has_queue_items = bool(self.play_queue)
        queue_count = len(self.play_queue)
        self.queue_next_heading.setText(
            f"Next in Queue \u2014 {queue_count} track{'s' if queue_count != 1 else ''}" if has_queue_items else "Next in Queue"
        )
        self.queue_empty_label.setVisible(not has_queue_items)
        self.queue_list_widget.setVisible(has_queue_items)
        self.queue_clear_btn.setEnabled(has_queue_items)

        # --- "Next from X" (preview of the current context continuing) --
        upcoming = self._compute_upcoming_context_tracks()
        self.queue_context_list_widget.clear()
        for path in upcoming:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setSizeHint(QSize(0, 54))
            self.queue_context_list_widget.addItem(item)
            self.queue_context_list_widget.setItemWidget(item, self._build_queue_row_widget(path))

        has_upcoming = bool(upcoming)
        context_label = self._effective_playback_context_label()
        has_context = bool(context_label)
        self.queue_context_heading.setText(f"Next from {context_label}" if context_label else "Next Up")
        # The heading and one of {list, empty label} stay part of the
        # same always-present structural slot whenever there's a real
        # context to name, regardless of whether anything's actually left
        # to preview right now - letting the whole section vanish
        # whenever the list ran dry (e.g. the last track of an album)
        # was what made everything below the Now Playing card visibly
        # jump position on every ordinary "second-to-last -> last track"
        # transition.
        self.queue_context_heading.setVisible(has_context)
        self.queue_context_list_widget.setVisible(has_context and has_upcoming)
        self.queue_context_empty_label.setVisible(has_context and not has_upcoming)

        # --- Overall empty state -----------------------------------------
        # Only when there's truly nothing to show anywhere - something
        # loaded (even just paused, with nothing queued or upcoming) still
        # counts as "there's a Now Playing card to show".
        self.queue_nothing_playing_label.setVisible(not has_current_track and not has_queue_items and not has_context)

    def _on_queue_reordered(self, *args):
        # Drag-and-drop reordering inside queue_list_widget (InternalMove)
        # already moved the on-screen rows themselves by the time this
        # fires - just re-derive self.play_queue's order (the actual
        # source of truth play_next()/_play_next_from_queue() read from)
        # from whatever order the items now sit in, rather than clearing
        # and rebuilding the widget mid-drag.
        self.play_queue = [
            self.queue_list_widget.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.queue_list_widget.count())
        ]
        self._save_queue_state()

    def _handle_queue_item_double_clicked(self, item: QListWidgetItem):
        self._play_queue_item_at(self.queue_list_widget.row(item))

    def _show_queue_context_menu(self, pos):
        item = self.queue_list_widget.itemAt(pos)
        if item is None:
            return
        row = self.queue_list_widget.row(item)
        menu = QMenu(self)
        play_now_action = QAction("Play Now", self)
        play_now_action.triggered.connect(lambda checked=False, r=row: self._play_queue_item_at(r))
        menu.addAction(play_now_action)
        remove_action = QAction("Remove from Queue", self)
        remove_action.triggered.connect(lambda checked=False, r=row: self._remove_from_queue_at(r))
        menu.addAction(remove_action)
        menu.exec(self.queue_list_widget.viewport().mapToGlobal(pos))

    def _handle_queue_context_item_double_clicked(self, item: QListWidgetItem):
        self._play_upcoming_context_track_at(self.queue_context_list_widget.row(item))

    def _play_upcoming_context_track_at(self, row: int):
        # "Play Now" on a "Next from X" preview row - jumps straight to
        # that track in its real context (not through the manual queue),
        # the same as if you'd let everything before it play out normally.
        # Whatever's still in the manual queue is untouched and still
        # plays next after this once it finishes, same priority rule
        # play_next() always applies.
        tracks, album_key, current_index = self._effective_playback_context()
        if not album_key or album_key == self.QUEUE_KEY:
            return  # nothing real to jump back into

        is_live_context = self.active_playing_album_key != self.QUEUE_KEY
        target_shuffle_position = None

        if self.playback_mode == 3 and is_live_context:
            # The preview's rows came from shuffle_order (see
            # _compute_upcoming_context_tracks), not a plain sequential
            # offset from current_index - resolving "row" as if it were
            # sequential here would jump to whatever track happens to
            # sit that many slots ahead in the real track list, which is
            # essentially never the track that was actually shown/clicked.
            self._ensure_shuffle_order()
            upcoming_positions = list(range(self.shuffle_position + 1, len(self.shuffle_order)))
            if not (0 <= row < len(upcoming_positions)):
                return
            target_shuffle_position = upcoming_positions[row]
            target_index = self.shuffle_order[target_shuffle_position]
        elif self.playback_mode == 1 and is_live_context:
            # Repeat playlist - the preview can wrap past the end back to
            # the start (see _compute_upcoming_context_tracks), so a
            # clicked row can correspond to an index before current_index,
            # not just after it.
            wrapped = list(range(current_index + 1, len(tracks))) + list(range(0, current_index))
            if not (0 <= row < len(wrapped)):
                return
            target_index = wrapped[row]
        else:
            target_index = current_index + 1 + row
            if not (0 <= target_index < len(tracks)):
                return

        if not is_live_context:
            # Was mid-queue - this is the one case that actually needs to
            # restore active_playing_tracks/album_key from the saved
            # context. When already live, tracks IS self.active_playing_tracks
            # already (see _effective_playback_context) - reassigning it
            # to a new list() copy here would needlessly change its
            # identity and trip _ensure_shuffle_order() into thinking the
            # context changed, forcing an unwanted reshuffle.
            self.active_playing_tracks = list(tracks)
            self.active_playing_album_key = album_key
            self._queue_return_context = None  # we've now returned to this context directly

        if target_shuffle_position is not None:
            self.shuffle_position = target_shuffle_position

        self._refresh_now_playing_outlines()
        self.play_track_at(target_index)

    def _show_queue_context_preview_menu(self, pos):
        item = self.queue_context_list_widget.itemAt(pos)
        if item is None:
            return
        row = self.queue_context_list_widget.row(item)
        path = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        play_now_action = QAction("Play Now", self)
        play_now_action.triggered.connect(lambda checked=False, r=row: self._play_upcoming_context_track_at(r))
        menu.addAction(play_now_action)
        menu.addSeparator()
        self._add_queue_and_playlist_actions(menu, [path])
        menu.exec(self.queue_context_list_widget.viewport().mapToGlobal(pos))
