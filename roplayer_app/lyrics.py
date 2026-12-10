"""The lyrics view: loading .lrc/.txt files and syncing them to playback."""
import os
from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QSize,
    QTimer,
    QVariantAnimation,
    Qt,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics
from PyQt6.QtWidgets import QListWidgetItem
from typing import Optional
from roplayer_app.common import UI_FONT_FAMILIES, parse_lrc, read_text_file_any_encoding


class LyricsMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    # ------------------------------------------------------------ Lyrics view --
    def _load_lyrics_for_track(self, track_path: Optional[str]):
        # Parses the .lrc/.txt for whatever's about to play, unconditionally
        # on every track change - not just when the lyrics view happens to
        # be open. That's what lets sync_lyrics_scroll() keep tracking the
        # active line in the background the whole time a track plays, so
        # by the time someone actually opens the lyrics view it already
        # knows exactly where to land instead of starting from scratch.
        self.lyric_timestamps = []
        self._parsed_lyric_lines = []
        self._lyrics_have_real_data = False
        self._lyrics_synced = False
        self.last_active_lyric_index = -1
        self.last_scrolled_lyric_index = -1

        if track_path:
            base_path, _ = os.path.splitext(track_path)
            lrc_path = base_path + ".lrc"
            txt_path = base_path + ".txt"
            target_file = lrc_path if os.path.exists(lrc_path) else (txt_path if os.path.exists(txt_path) else None)

            if target_file:
                try:
                    parsed_lines, synced = parse_lrc(read_text_file_any_encoding(target_file))
                    if parsed_lines:
                        self._parsed_lyric_lines = [(ts, text if text else "...") for ts, text in parsed_lines]
                        self.lyric_timestamps = [ts for ts, _ in self._parsed_lyric_lines]
                        self._lyrics_have_real_data = True
                        self._lyrics_synced = synced
                except OSError as e:
                    print(f"[Lyrics] Couldn't read {target_file}: {e}")  # Debug

        if not self._lyrics_have_real_data:
            fallback_lines = ["", "", "Lyrics not available", "...", "Enjoy the music!"]
            self._parsed_lyric_lines = [(0, line) for line in fallback_lines]
            self.lyric_timestamps = [0] * len(fallback_lines)

    def _wrap_lyric_line_text(self, text: str, max_width: int) -> str:
        # Fits on one line as-is, or is split onto (at most) two lines at
        # whichever word boundary makes the two lines' rendered widths as
        # close to equal as possible - a "balanced" break instead of the
        # greedy default (cram as much as fits onto line 1, dump the
        # remainder onto line 2), which tends to produce one long line
        # stacked over one short one.
        #
        # The break point is baked in as a literal newline rather than
        # left to lyrics_box's own word-wrap to work out live. That
        # matters because this line's font smoothly grows/shrinks between
        # its dim (16px) and highlighted (19px) states (see
        # _animate_lyric_item) - if the break point were recomputed live
        # against the animating size, how many words fit per line changes
        # every frame, so the break visibly slides mid-animation - text
        # jumping between lines reads as the line "expanding and
        # contracting". A fixed break means only the glyphs' size
        # changes, not which words are on which line.
        #
        # Measured against 19px bold - the biggest a lyric line's font
        # ever gets, once it becomes the highlighted/active line - not
        # the resting 16px size, so a line that fits while dim doesn't
        # overflow the moment it becomes active and grows.
        metrics = QFontMetrics(QFont(UI_FONT_FAMILIES, 19, QFont.Weight.Bold))

        if metrics.horizontalAdvance(text) <= max_width:
            return text  # fits on one line

        words = text.split(" ")

        def width_of(word_slice) -> int:
            return metrics.horizontalAdvance(" ".join(word_slice))

        best_split = None
        best_diff = None
        for i in range(1, len(words)):
            w1 = width_of(words[:i])
            w2 = width_of(words[i:])
            if w1 <= max_width and w2 <= max_width:
                diff = abs(w1 - w2)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_split = i

        if best_split is not None:
            return " ".join(words[:best_split]) + "\n" + " ".join(words[best_split:])

        # Even the most balanced 2-line split can't fit both halves - pack
        # as much as fits onto line 1, then shorten line 2 with a trailing
        # ellipsis until it fits too.
        i = 1
        while i < len(words) and width_of(words[:i + 1]) <= max_width:
            i += 1
        remainder = words[i:]

        while remainder and width_of(remainder) > max_width:
            remainder = remainder[:-1]

        line2 = (" ".join(remainder).rstrip(",.;:- ") + "\u2026") if remainder else "\u2026"
        return " ".join(words[:i]) + "\n" + line2

    def open_lyrics_view(self):
        meta = self.album_display_meta.get(self.active_playing_album_key)
        track_title = self.now_playing_label.text()
        
        if meta:
            hi_res_art = self.cover_bytes_to_pixmap(self._current_display_cover_bytes(), size=340, radius=16)
            self.lyrics_art.setPixmap(hi_res_art)
            # Same fix as Showcase - real per-track artist, not a virtual
            # mix's descriptive subtitle.
            self.lyrics_artist_lbl.setText(self.now_playing_artist_label.text() or meta.get("artist", ""))
        else:
            self.lyrics_artist_lbl.setText("")
            
        self.lyrics_title_lbl.setText(track_title)
        
        for anim in self.lyric_item_anims.values():
            if anim is not None and anim.state() == QVariantAnimation.State.Running:
                anim.stop()

        self.lyrics_box.clear()
        self.lyric_item_anims = {}

        # Switch the page (and button state) over right away so the click
        # feels instant.
        self._enter_detail_view(self.VIEW_LYRICS, self.lyrics_back_btn)
        self.lyrics_btn.setProperty("active", "1")
        self.lyrics_btn.setIcon(self._lyrics_icon_active)
        self.lyrics_btn.style().unpolish(self.lyrics_btn)
        self.lyrics_btn.style().polish(self.lyrics_btn)

        # Everything below - spacer sizing, item population, initial scroll
        # position - depends on lyrics_box's *actual* final viewport size.
        # setCurrentIndex() above gives the page itself real geometry
        # immediately, but that still has to cascade down through the
        # nested layouts (page -> body row -> lyrics_box) before
        # viewport().height() reports the real, final number - which on a
        # fresh/first open can take one more trip through the event loop
        # than we get by just calling straight through synchronously. That
        # gap is exactly what was making the view open a few pixels off and
        # then "fix itself" as soon as anything else (like playback
        # starting) triggered another sync_lyrics_scroll() call later, once
        # the layout had caught up. singleShot(0, ...) runs this after the
        # event loop has processed that pending layout, so it's correct the
        # first time.
        QTimer.singleShot(0, self._populate_lyrics_content)

    def _populate_lyrics_content(self):
        if self.view_stack.currentIndex() != self.VIEW_LYRICS:
            return  # user already navigated away before this fired

        # Resized here (in addition to LyricsListWidget's own resizeEvent)
        # because this is the one moment we've already proven has settled,
        # correct page geometry - see viewport_h below, which relies on
        # the exact same guarantee.
        self.lyrics_box.resize_to_whole_lines()

        # The lyrics themselves were already parsed back when this track
        # started playing (see _load_lyrics_for_track), regardless of
        # whether this view was even open at the time - just build the
        # widgets from that now.
        viewport_h = self.lyrics_box.viewport().height() or 400
        spacer_h = viewport_h // 2
        top_spacer = QListWidgetItem("")
        top_spacer.setFlags(Qt.ItemFlag.NoItemFlags)
        top_spacer.setSizeHint(QSize(10, spacer_h))
        self.lyrics_box.addItem(top_spacer)

        # A little breathing room on each side rather than letting wrapped
        # text run edge-to-edge against the panel.
        lyric_max_width = max(100, self.lyrics_box.viewport().width() - 48)

        for _, text in self._parsed_lyric_lines:
            wrapped_text = self._wrap_lyric_line_text(text, lyric_max_width)
            item = QListWidgetItem(wrapped_text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if self._lyrics_have_real_data and self._lyrics_synced:
                item.setFont(QFont(UI_FONT_FAMILIES, 16, QFont.Weight.Medium))
                item.setForeground(QColor(255, 255, 255, 80))
            elif self._lyrics_have_real_data:
                # Untimed lyrics: nothing gets highlighted, so show every
                # line readable rather than dimmed.
                item.setFont(QFont(UI_FONT_FAMILIES, 16, QFont.Weight.Medium))
                item.setForeground(QColor(255, 255, 255, 220))
            else:
                item.setFont(QFont(UI_FONT_FAMILIES, 16, QFont.Weight.Bold))
                item.setForeground(QColor(255, 255, 255, 255))
            self.lyrics_box.addItem(item)

        # Matching invisible bottom spacer so the last line can reach center too.
        bottom_spacer = QListWidgetItem("")
        bottom_spacer.setFlags(Qt.ItemFlag.NoItemFlags)
        bottom_spacer.setSizeHint(QSize(10, spacer_h))
        self.lyrics_box.addItem(bottom_spacer)

        # sync_lyrics_scroll() has been tracking last_active_lyric_index
        # in the background this whole time, even while the view was
        # closed - so rather than replaying the highlight/scroll
        # transition from nothing (which is what visibly "catches up"
        # every time you open mid-song), just snap straight to where
        # we already know we are.
        scroll_idx = self.last_active_lyric_index if self.last_active_lyric_index != -1 else 0
        self.last_scrolled_lyric_index = scroll_idx
        if self.last_active_lyric_index != -1:
            self._animate_lyric_item(self.last_active_lyric_index, 19, 19, 255, 255, QFont.Weight.Bold, duration=0)
        self._scroll_lyrics_to_index(scroll_idx, animate=False)

    def _animate_lyric_item(self, index: int, start_size: int, end_size: int,
                             start_alpha: int, end_alpha: int, weight: QFont.Weight, duration: int = 220):
        if not (0 <= index < len(self.lyric_timestamps)):
            return
        item = self.lyrics_box.item(index + 1)  # +1 skips the leading spacer row
        if item is None:
            return

        existing = self.lyric_item_anims.get(index)
        if existing is not None and existing.state() == QVariantAnimation.State.Running:
            existing.stop()

        if duration <= 0:
            # Snap straight to the end state, no fade - used when the
            # lyrics view opens already knowing which line is active (see
            # _populate_lyrics_content), so it doesn't replay a transition
            # that effectively already happened while the view was closed.
            item.setFont(QFont(UI_FONT_FAMILIES, round(end_size), weight))
            item.setForeground(QColor(255, 255, 255, end_alpha))
            self.lyric_item_anims.pop(index, None)
            return

        anim = QVariantAnimation(self)
        anim.setDuration(duration)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _apply(t, item=item, start_size=start_size, end_size=end_size,
                   start_alpha=start_alpha, end_alpha=end_alpha, weight=weight):
            size = start_size + (end_size - start_size) * t
            alpha = int(start_alpha + (end_alpha - start_alpha) * t)
            item.setFont(QFont(UI_FONT_FAMILIES, round(size), weight))
            item.setForeground(QColor(255, 255, 255, alpha))

        anim.valueChanged.connect(_apply)
        self.lyric_item_anims[index] = anim
        anim.start()

    def _measure_chromecast_delay(self):
        # Polled once a second (only while a Chromecast is connected) to
        # keep chromecast_lyric_delay_ms tracking the actual audio delay.
        if not (self.chromecast_device and self.cast_media_controller):
            return

        status = getattr(self.cast_media_controller, "status", None)
        if status is None or status.player_state != "PLAYING":
            # Paused/buffering/idle - either position isn't moving right now
            # or adjusted_current_time can't be trusted, so skip this tick
            # rather than feed in a bad sample.
            return

        try:
            cast_position_ms = status.adjusted_current_time * 1000.0
        except (TypeError, AttributeError):
            return

        local_position_ms = self.player.position()
        if local_position_ms <= 0:
            return

        delay_sample = local_position_ms - cast_position_ms

        # Sanity bounds - throw out samples taken right after a seek/track
        # change before the two positions have settled relative to each
        # other, or anything implausibly large for a home network.
        if not (-500 <= delay_sample <= 8000):
            return

        if self.chromecast_lyric_delay_ms <= 0:
            self.chromecast_lyric_delay_ms = delay_sample
        else:
            # Exponential smoothing so one noisy sample doesn't yank the
            # lyric highlight around; settles to the average delay within
            # a handful of seconds.
            self.chromecast_lyric_delay_ms = (
                0.8 * self.chromecast_lyric_delay_ms + 0.2 * delay_sample
            )

    def _lyric_sync_position(self, local_position_ms: int) -> int:
        # What the lyric view should treat as "now": the local player's
        # position, pulled back by the estimated Chromecast delay so the
        # highlighted line lines up with what's actually audible from the
        # speaker instead of the (earlier) local decode position. No-op
        # when we're not casting or haven't measured a delay yet.
        if (self.chromecast_device and self.cast_media_controller
                and self.chromecast_lyric_delay_ms > 0):
            return max(0, local_position_ms - int(self.chromecast_lyric_delay_ms))
        return local_position_ms

    def sync_lyrics_scroll(self, position: int):
        # Plain (untimed) lyrics just sit there to be read/scrolled -
        # there's no "current line" to highlight or follow.
        if not self.lyric_timestamps or not self._lyrics_synced:
            return

        # The line that's actually being sung right now (or -1 if we're still before the first line).
        highlighted_idx = -1
        for i, ts in enumerate(self.lyric_timestamps):
            if position >= ts:
                highlighted_idx = i
            else:
                break

        index_changed = highlighted_idx != self.last_active_lyric_index

        if self.view_stack.currentIndex() != self.VIEW_LYRICS:
            # Lyrics view isn't on screen right now, so there's nothing to
            # animate or scroll - but keep tracking which line is active
            # regardless, so open_lyrics_view() already knows where to
            # land the moment it's opened instead of having to scroll up
            # from the top to catch up.
            self.last_active_lyric_index = highlighted_idx
            return

        # The line that should be centered on screen. This can move to the upcoming line
        # right away (e.g. line 1 as soon as the view opens), even before it's bold/sung -
        # only the visual highlight waits for the timestamp.
        scroll_idx = highlighted_idx if highlighted_idx != -1 else 0

        if not index_changed and scroll_idx == self.last_scrolled_lyric_index:
            return

        # --- Bold/dim highlight transition ---
        if index_changed:
            previous_idx = self.last_active_lyric_index
            self.last_active_lyric_index = highlighted_idx

            # Smoothly fade/shrink the line that's losing focus, and fade/grow the new one in.
            if previous_idx != -1 and previous_idx != highlighted_idx:
                self._animate_lyric_item(previous_idx, 19, 16, 255, 80, QFont.Weight.Medium)

            if highlighted_idx != -1:
                self._animate_lyric_item(highlighted_idx, 16, 19, 80, 255, QFont.Weight.Bold)

        # --- Centering scroll ---
        if scroll_idx != self.last_scrolled_lyric_index:
            self.last_scrolled_lyric_index = scroll_idx
            self._scroll_lyrics_to_index(scroll_idx, animate=True)

    def _scroll_lyrics_to_index(self, index: int, animate: bool):
        target_item = self.lyrics_box.item(index + 1)  # +1 skips the leading spacer row
        if target_item is None:
            return
        item_visual_rect = self.lyrics_box.visualItemRect(target_item)

        if item_visual_rect.isEmpty():
            return

        scrollbar = self.lyrics_box.verticalScrollBar()

        current_scroll_val = scrollbar.value()
        item_top_in_viewport = item_visual_rect.top()
        item_height = item_visual_rect.height()
        viewport_height = self.lyrics_box.viewport().height()

        target_scroll_val = current_scroll_val + item_top_in_viewport - (viewport_height // 2) + (item_height // 2)
        target_scroll_val = max(int(scrollbar.minimum()), min(int(scrollbar.maximum()), int(target_scroll_val)))

        if self.lyric_scroll_anim and self.lyric_scroll_anim.state() == QPropertyAnimation.State.Running:
            self.lyric_scroll_anim.stop()

        if not animate:
            # Jump straight there - used when the view just opened already
            # knowing the right line, so there's no visible "catch up"
            # scroll to watch.
            scrollbar.setValue(target_scroll_val)
            return

        self.lyric_scroll_anim = QPropertyAnimation(scrollbar, b"value")
        self.lyric_scroll_anim.setDuration(450) 
        self.lyric_scroll_anim.setStartValue(current_scroll_val)
        self.lyric_scroll_anim.setEndValue(target_scroll_val)
        self.lyric_scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic) 
        self.lyric_scroll_anim.start()

    def toggle_lyrics_view(self):
        if self.view_stack.currentIndex() == self.VIEW_LYRICS:
            self.close_current_view()
        else:
            self.open_lyrics_view()
