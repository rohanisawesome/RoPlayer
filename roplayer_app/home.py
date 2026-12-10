"""Home tab: the auto-generated shelves and smart mixes built from play history."""
import math
import os
import time
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from roplayer_app.common import CARD_SIZE, COVER_SIZE, HOME_CARD_SIZE
from roplayer_app.widgets import CenteredColumnWidget, ControlledScrollArea, HorizontalShelfList


class HomeMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    def _build_home_shelf(self, title: str):
        # A heading row (title + prev/next paging arrows) above a real
        # horizontally-scrolling single-row strip of cards. Returns
        # (container, grid); container is what gets added to the page
        # layout, and is what refresh_home_shelves() shows/hides based on
        # whether the shelf actually has anything in it.
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(8)

        header_row = QHBoxLayout()
        header_row.setSpacing(6)
        heading = QLabel(title, container)
        heading.setObjectName("HomeShelfHeading")
        header_row.addWidget(heading)
        header_row.addStretch(1)

        prev_btn = QPushButton("\u2039", container)
        prev_btn.setObjectName("ShelfNavButton")
        prev_btn.setFixedSize(26, 26)
        prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header_row.addWidget(prev_btn)

        next_btn = QPushButton("\u203a", container)
        next_btn.setObjectName("ShelfNavButton")
        next_btn.setFixedSize(26, 26)
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header_row.addWidget(next_btn)

        container_layout.addLayout(header_row)

        grid = HorizontalShelfList(container)
        grid.setObjectName("HomeShelfGrid")
        container_layout.addWidget(grid)

        prev_btn.clicked.connect(lambda: grid.page_by(-1))
        next_btn.clicked.connect(lambda: grid.page_by(1))

        return container, grid

    def _build_home_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("HomePage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)

        # Margins computed explicitly on resize (see CenteredColumnWidget)
        # to keep the shelf column centered at a comfortable width rather
        # than left-hugging the full window with all the leftover space
        # dumped on one side. 1500px comfortably fits several more
        # full-size cards per row than the previous 1120px cap did.
        scroll_content = CenteredColumnWidget(target_width=1500, parent=page)
        self.home_scroll_content = scroll_content
        content_layout = QVBoxLayout(scroll_content)
        content_layout.setContentsMargins(20, 4, 20, 20)
        content_layout.setSpacing(26)

        # (shelf id, heading text) - refresh_home_shelves() decides what
        # actually goes in each one and hides any shelf with nothing to
        # show (e.g. Favorites before anything's ever been pinned).
        self.home_shelves = {}
        for shelf_id, title in (
            ("jump_back_in", "Jump Back In"),
            ("made_for_you", "Made For You"),
            ("recently_played", "Recently Played"),
            ("recently_added", "Recently Added"),
            ("most_played", "Most Played"),
            ("favorites", "Favorites"),
        ):
            container, grid = self._build_home_shelf(title)
            content_layout.addWidget(container)
            self.home_shelves[shelf_id] = (container, grid)

        self.home_empty_label = QLabel(
            "Nothing to show yet - play a few albums and pin your favorites, and they'll start showing up here.",
            scroll_content,
        )
        self.home_empty_label.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.5);")
        self.home_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.home_empty_label.setWordWrap(True)
        self.home_empty_label.setVisible(False)
        content_layout.addWidget(self.home_empty_label)

        content_layout.addStretch(1)

        scroll_area = ControlledScrollArea(page)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(scroll_content)

        page_layout.addWidget(scroll_area)
        return page

    def get_jump_back_in_entries(self) -> list:
        # Builds the mixed track/album/mix/playlist Jump Back In bar. A
        # singular track you've been playing on repeat surfaces as its
        # own track card; an album you've been working through track-by-
        # track surfaces as an album card; a Made For You mix or a
        # playlist you've been drawing several different tracks from
        # surfaces as its own card too (see context_track_plays below).
        # All of them are ranked together by how recently they qualified
        # (play count only breaks a tie) so the bar reads left to right
        # as "what you were most recently into" regardless of what kind
        # of thing that was.
        #
        # Returns a list of dicts: {"mode": "track"|"album"|"playlist",
        # "album_key", "track_path" (only for "track")}.

        # album_key -> {track_path: [play ts, ...]} for real, still-
        # scanned albums only - a play logged under a synthetic mix key
        # (Replay Mix etc.) has no stable "album" to attribute it to, so
        # those are excluded here rather than recursively feeding a smart
        # mix's plays back into Jump Back In as an album.
        #
        # context_key -> {track_path: [play ts, ...]} alongside it, for
        # whichever plays came through a Made For You mix or a real
        # playlist specifically (see _log_play's context_key) - an
        # artist's own Top Songs mix and anything else synthetic is
        # deliberately excluded (see MADE_FOR_YOU_MIX_KEYS), and a
        # play started directly from its own real album never has a
        # context_key at all, so it only ever shows up in the dict above.
        album_track_plays: dict[str, dict[str, list]] = {}
        context_track_plays: dict[str, dict[str, list]] = {}
        for record in self.get_recent_plays():
            path = record.get("path")
            ts = record.get("ts")
            if not path or ts is None or not self._path_exists(path):
                continue

            album_key = record.get("album_key")
            if album_key and not album_key.startswith("__mix__") and album_key in self.album_tracks:
                album_track_plays.setdefault(album_key, {}).setdefault(path, []).append(ts)

            context_key = record.get("context_key")
            if (context_key and context_key in self.album_tracks
                    and (context_key in self.MADE_FOR_YOU_MIX_KEYS or context_key.startswith(self.PLAYLIST_KEY_PREFIX))):
                context_track_plays.setdefault(context_key, {}).setdefault(path, []).append(ts)

        # --- Album candidates: played through track-by-track --------------
        album_candidates = []
        for album_key, per_track in album_track_plays.items():
            total_tracks = len(self.album_tracks.get(album_key, []))
            if total_tracks == 0:
                continue
            required = max(
                self._JUMP_BACK_IN_ALBUM_MIN_TRACKS,
                math.ceil(self._JUMP_BACK_IN_ALBUM_MIN_FRACTION * total_tracks),
            )
            if len(per_track) < required:
                continue
            album_candidates.append({
                "mode": "album",
                "album_key": album_key,
                "track_path": None,
                "score": sum(len(ts_list) for ts_list in per_track.values()),
                "recent_ts": max(max(ts_list) for ts_list in per_track.values()),
            })

        # --- Track candidates: one singular track played a lot ------------
        # At most one per album - otherwise a heavily-replayed album can
        # crowd the bar with several near-duplicate single-track cards in
        # a row, which is exactly what this caps.
        best_track_per_album: dict[str, tuple] = {}
        for album_key, per_track in album_track_plays.items():
            for path, ts_list in per_track.items():
                count = len(ts_list)
                if count < self._JUMP_BACK_IN_MIN_TRACK_PLAYS:
                    continue
                most_recent = max(ts_list)
                current = best_track_per_album.get(album_key)
                if current is None or (count, most_recent) > (current[1], current[2]):
                    best_track_per_album[album_key] = (path, count, most_recent)

        track_candidates = [
            {
                "mode": "track",
                "album_key": album_key,
                "track_path": path,
                "score": count,
                "recent_ts": most_recent,
            }
            for album_key, (path, count, most_recent) in best_track_per_album.items()
        ]

        # --- Mix/playlist candidates: drawn from a lot within it ----------
        # Distinct tracks, not total plays - qualifies the same way an
        # album counts as "played track-by-track" above (several
        # different songs from it, not just one song replayed a bunch of
        # times, which the track-candidate check above already covers on
        # its own terms).
        context_candidates = []
        for context_key, per_track in context_track_plays.items():
            if len(per_track) < self._JUMP_BACK_IN_CONTEXT_MIN_TRACKS:
                continue
            context_candidates.append({
                "mode": "playlist" if context_key.startswith(self.PLAYLIST_KEY_PREFIX) else "album",
                "album_key": context_key,
                "track_path": None,
                "score": sum(len(ts_list) for ts_list in per_track.values()),
                "recent_ts": max(max(ts_list) for ts_list in per_track.values()),
            })

        combined = album_candidates + track_candidates + context_candidates
        # Recency first, not score first - "you seem pretty sad" from
        # earlier this week shouldn't sit ahead of something you only
        # just crossed the replay threshold on today just because it has
        # a couple more total plays within the window. score only breaks
        # a tie between two entries whose most recent qualifying play
        # landed at the exact same moment, which in practice is rare.
        combined.sort(key=lambda e: (e["recent_ts"], e["score"]), reverse=True)
        return combined[:self.JUMP_BACK_IN_LIMIT]

    def _set_mix(self, key: str, title: str, subtitle: str, style: str, track_paths: list):
        # Shared plumbing behind every synthetic "smart mix" playlist
        # (Replay Mix, On Repeat, etc.) - stored in album_tracks/
        # album_display_meta under a special __mix__ key, exactly like a
        # real scanned album, which is what lets every existing piece of
        # album-handling code (play_track_at, the track panel, scrobbling,
        # etc.) treat it correctly without any special-casing.
        self.album_tracks.pop(key, None)
        self.album_display_meta.pop(key, None)

        # Layers any manual edits from MIX_OVERRIDES_SETTINGS_KEY on top
        # of whatever the algorithm just picked, every single time it
        # recomputes - a leftover from an earlier build's mix-editing UI
        # (see that constant's own comment). Nothing writes new overrides
        # anymore, but honoring ones that already exist means nobody's
        # past customization just silently vanished when that UI was
        # removed. A manual removal always wins even over a fresh
        # algorithmic pick, on the theory that "I don't want this here"
        # is a deliberate choice
        # that shouldn't get silently overridden the moment the algorithm
        # agrees to disagree.
        overrides = self.mix_track_overrides.get(key)
        if overrides:
            removed = set(overrides.get("removed", []))
            track_paths = [p for p in track_paths if p not in removed]
            for path in overrides.get("added", []):
                if path not in track_paths and self._path_exists(path):
                    track_paths.append(path)

        if not track_paths:
            return

        self.album_tracks[key] = track_paths
        self.album_display_meta[key] = {
            "title": title,
            "artist": subtitle,
            "icon": QIcon(),
            "pixmap": self.generate_mix_cover_pixmap(style=style),
            "cover_bytes": None,
            "added_ts": 0,
            "is_mix": True,
            "mix_style": style,
        }

    def refresh_replay_mix(self):
        # Deliberately track-level, not album-level - two favorite tracks
        # from two different albums both count on equal footing, unlike
        # the Most Played shelf above.
        since_ts = int(time.time()) - 14 * 86400
        track_paths = self.get_top_tracks(since_ts=since_ts, limit=self.MIX_TRACK_LIMIT)
        self._set_mix(self.REPLAY_MIX_KEY, "Replay Mix", "Your top tracks, last 2 weeks", "replay", track_paths)

    def refresh_on_repeat(self):
        # Same idea as Replay Mix but tighter - last 7 days instead of 2
        # weeks, so this reads as "what you're currently obsessed with"
        # rather than a broader recent snapshot.
        since_ts = int(time.time()) - 7 * 86400
        track_paths = self.get_top_tracks(since_ts=since_ts, limit=self.MIX_TRACK_LIMIT)
        self._set_mix(self.ON_REPEAT_KEY, "On Repeat", "What you're playing right now", "on_repeat", track_paths)

    def refresh_forgotten_favorites(self):
        # Tracks with a high all-time play count but almost none in the
        # last 30 days - a diff between an all-time and a recent-window
        # top-tracks count, no new data needed.
        all_time_counts = self.get_track_play_counts()
        recent_counts = self.get_track_play_counts(
            since_ts=int(time.time()) - self._FORGOTTEN_RECENT_WINDOW_DAYS * 86400
        )
        candidates = [
            path for path, count in all_time_counts.items()
            if count >= self._FORGOTTEN_MIN_ALL_TIME_PLAYS
            and recent_counts.get(path, 0) <= self._FORGOTTEN_RECENT_MAX_PLAYS
        ]
        candidates.sort(key=lambda p: all_time_counts[p], reverse=True)
        self._set_mix(
            self.FORGOTTEN_FAVORITES_KEY, "Forgotten Favorites",
            "Old favorites you've drifted away from", "forgotten_favorites",
            candidates[:self.MIX_TRACK_LIMIT],
        )

    def _track_counts_in_hours(self, hours: set) -> dict:
        # path -> all-time play count restricted to plays that happened
        # during one of the given hours-of-day (0-23, local time). Shared
        # by Night Owl and Morning Mix - each just passes a different
        # set of hours.
        counts: dict = {}
        for record in self.get_recent_plays():
            path = record.get("path")
            ts = record.get("ts")
            if not path or ts is None or not self._path_exists(path):
                continue
            if time.localtime(ts).tm_hour not in hours:
                continue
            counts[path] = counts.get(path, 0) + 1
        return counts

    def refresh_night_owl_mix(self):
        # Whatever you tend to reach for late at night, bucketed by
        # hour-of-day from the existing play-record timestamps.
        counts = self._track_counts_in_hours(set(range(22, 24)) | set(range(0, 5)))
        ranked = sorted(counts.keys(), key=lambda p: counts[p], reverse=True)
        self._set_mix(self.NIGHT_OWL_KEY, "Night Owl", "What you reach for late at night", "night_owl", ranked[:self.MIX_TRACK_LIMIT])

    def refresh_morning_mix(self):
        # Same idea as Night Owl, first-thing-in-the-morning hours.
        counts = self._track_counts_in_hours(set(range(5, 10)))
        ranked = sorted(counts.keys(), key=lambda p: counts[p], reverse=True)
        self._set_mix(self.MORNING_MIX_KEY, "Morning Mix", "Your first-thing-in-the-morning tracks", "morning_mix", ranked[:self.MIX_TRACK_LIMIT])

    def refresh_weekend_mix(self):
        # Same idea as Night Owl/Morning Mix, but bucketed by
        # day-of-week instead of time-of-day - tm_wday is 0=Monday, so
        # weekend is 5 (Saturday) and 6 (Sunday).
        counts: dict = {}
        for record in self.get_recent_plays():
            path = record.get("path")
            ts = record.get("ts")
            if not path or ts is None or not self._path_exists(path):
                continue
            if time.localtime(ts).tm_wday not in (5, 6):
                continue
            counts[path] = counts.get(path, 0) + 1
        ranked = sorted(counts.keys(), key=lambda p: counts[p], reverse=True)
        self._set_mix(self.WEEKEND_MIX_KEY, "Weekend Mix", "Your Saturday & Sunday soundtrack", "weekend_mix", ranked[:self.MIX_TRACK_LIMIT])

    def refresh_album_rewind(self):
        # The album-level version of Forgotten Favorites, using
        # get_album_play_counts() instead of track-level counts. The mix
        # itself is still a flat track playlist (same __mix__ machinery
        # as everything else) - just built from a handful of tracks per
        # forgotten album rather than one track at a time, so one very
        # long-forgotten album doesn't crowd out the rest of the mix.
        all_time_counts = self.get_album_play_counts()
        recent_counts = self.get_album_play_counts(
            since_ts=int(time.time()) - self._FORGOTTEN_RECENT_WINDOW_DAYS * 86400
        )
        candidates = [
            key for key, count in all_time_counts.items()
            if count >= self._FORGOTTEN_MIN_ALL_TIME_PLAYS
            and recent_counts.get(key, 0) <= self._FORGOTTEN_RECENT_MAX_PLAYS
            and key in self.album_tracks
        ]
        candidates.sort(key=lambda k: all_time_counts[k], reverse=True)
        track_paths = []
        for key in candidates[:10]:
            track_paths.extend(self.album_tracks[key][:4])
        self._set_mix(
            self.ALBUM_REWIND_KEY, "Album Rewind",
            "Whole albums you used to spin and stopped", "album_rewind",
            track_paths[:self.MIX_TRACK_LIMIT],
        )

    def _previous_month_bounds(self):
        # (since_ts, until_ts, month-name label) for the most recently
        # completed calendar month - e.g. running this in July returns
        # all of June. until_ts is exclusive, matching get_recent_plays.
        now = time.localtime()
        year, month = now.tm_year, now.tm_mon - 1
        if month == 0:
            month, year = 12, year - 1
        since_ts = int(time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1)))
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        until_ts = int(time.mktime((next_year, next_month, 1, 0, 0, 0, 0, 0, -1)))
        label = time.strftime("%B", (year, month, 1, 0, 0, 0, 0, 0, -1))
        return since_ts, until_ts, label

    def refresh_month_rewind(self):
        # A Wrapped-style retrospective for last calendar month - just
        # windowed top-tracks aggregation using get_recent_plays' since/
        # until bounds together instead of an open-ended floor.
        since_ts, until_ts, label = self._previous_month_bounds()
        track_paths = self.get_top_tracks(since_ts=since_ts, until_ts=until_ts, limit=self.MIX_TRACK_LIMIT)
        self._set_mix(
            self.MONTH_REWIND_KEY, f"{label} Rewind",
            f"Your top tracks from {label}", "month_rewind",
            track_paths,
        )

    def _home_card_pixmap(self, meta: dict) -> QPixmap:
        # Home's cards are meaningfully bigger than Library's (see
        # HOME_CARD_SIZE) - reusing the small pre-decoded pixmap built for
        # Library-sized cards would mean upscaling it ~1.6x, which reads
        # as noticeably soft/blurry compared to a properly decoded cover
        # at the actual size it's being displayed at. cover_bytes (the
        # raw original) is already cached per-album from the scan, so
        # this just re-decodes at the right size - no disk I/O needed.
        home_cover_size = round(COVER_SIZE * (HOME_CARD_SIZE.width() / CARD_SIZE.width()))
        # Each cover is drawn once and reused - Home refreshes often (every
        # logged play while it's open) and decoding ~50 covers each time
        # was most of its cost. Keyed by the cover data object itself, so a
        # changed cover is redrawn.
        cache = getattr(self, "_home_pixmap_cache", None)
        if cache is None:
            cache = self._home_pixmap_cache = {}
        playlist_id = meta.get("playlist_id")
        if playlist_id:
            record = self.user_playlists.get(playlist_id) or {}
            source = record.get("cover_bytes") or playlist_id
            cached = cache.get(("playlist", playlist_id))
            if cached is None or cached[0] is not source:
                cached = (source, self._playlist_cover_pixmap(playlist_id, record, size=home_cover_size))
                cache[("playlist", playlist_id)] = cached
            return cached[1]
        cover_bytes = meta.get("cover_bytes")
        if cover_bytes:
            cached = cache.get(("cover", id(cover_bytes)))
            if cached is None or cached[0] is not cover_bytes:
                cached = (cover_bytes, self.cover_bytes_to_pixmap(cover_bytes, size=home_cover_size))
                cache[("cover", id(cover_bytes))] = cached
            return cached[1]
        # Generated mix covers (Replay Mix etc.) have no real cover_bytes -
        # regenerated at the right size for the same reason real covers
        # are above, rather than upscaling the small one built for
        # Library-sized cards (a smooth gradient scales up fine, but the
        # glyph text on top of it turned out to show the same softness a
        # photo would).
        if meta.get("is_mix"):
            return self.generate_mix_cover_pixmap(style=meta.get("mix_style", "replay"), size=home_cover_size)
        return meta.get("pixmap")

    def refresh_home_shelves(self, force: bool = False):
        if not hasattr(self, "home_shelves"):
            return
        if not force and not self.home_shelves_dirty:
            return  # nothing's changed since these were last computed
        self.home_shelves_dirty = False

        if hasattr(self, "home_scroll_content"):
            self.home_scroll_content.update_margins()

        self.refresh_replay_mix()
        self.refresh_on_repeat()
        self.refresh_month_rewind()
        self.refresh_night_owl_mix()
        self.refresh_morning_mix()
        self.refresh_weekend_mix()
        self.refresh_forgotten_favorites()
        self.refresh_album_rewind()

        jump_back_in_entries = self.get_jump_back_in_entries()
        jump_back_in_album_keys = {e["album_key"] for e in jump_back_in_entries}
        recently_played_keys = [k for k in self.get_recently_played_albums(limit=12) if k not in jump_back_in_album_keys]
        # Ordered roughly "freshest/most relevant first" - each one is
        # only included if it actually had enough play history to build
        # from (see the individual refresh_* methods / _set_mix).
        candidate_mix_keys = [
            key for key in (
                self.REPLAY_MIX_KEY, self.ON_REPEAT_KEY, self.MONTH_REWIND_KEY,
                self.NIGHT_OWL_KEY, self.MORNING_MIX_KEY, self.WEEKEND_MIX_KEY,
                self.FORGOTTEN_FAVORITES_KEY, self.ALBUM_REWIND_KEY,
            )
            if key in self.album_display_meta
        ]
        # Early on (a young/small play-history log), different windows can
        # legitimately end up drawing from the exact same handful of plays
        # - e.g. "last 14 days" and "last 7 days" cover identical records,
        # or every recent play happened to land in the 5-10am bucket. Two
        # cards with literally the same tracks in the same order is just
        # confusing, so once a track-set has already been claimed by an
        # earlier (higher-priority) mix, later mixes with that exact same
        # set are dropped from the shelf rather than shown again. The data
        # itself is untouched - this only affects what's displayed here.
        seen_track_sets = []
        made_for_you_keys = []
        for key in candidate_mix_keys:
            track_set = frozenset(self.album_tracks.get(key, []))
            if track_set and track_set in seen_track_sets:
                continue
            seen_track_sets.append(track_set)
            made_for_you_keys.append(key)
        shelf_key_lists = {
            # jump_back_in is handled separately below - its entries are
            # {"mode", "album_key", "track_path"} dicts, not plain keys,
            # since it can mix real tracks and real albums.
            "made_for_you": made_for_you_keys,
            "recently_played": recently_played_keys,
            "recently_added": self.get_recently_added_albums(limit=12),
            "most_played": self.get_most_played_albums(limit=12),
            "favorites": [k for k in self.pinned_album_keys if k in self.album_display_meta],
        }

        any_visible = False

        jump_container, jump_grid = self.home_shelves["jump_back_in"]
        jump_grid.clear()
        valid_entries = [e for e in jump_back_in_entries if e["album_key"] in self.album_display_meta]
        has_content = bool(valid_entries)
        jump_container.setVisible(has_content)
        any_visible = any_visible or has_content
        for entry in valid_entries:
            meta = self.album_display_meta[entry["album_key"]]
            if entry["mode"] == "track":
                card = self._add_card(
                    entry["album_key"], "track", self.get_track_title(entry["track_path"]), meta["artist"],
                    self._home_card_pixmap(meta), track_path=entry["track_path"],
                    target_grid=jump_grid, card_size=HOME_CARD_SIZE,
                )
                # plays_immediately_on_click deliberately left False (its
                # default) - single click just selects/cues the card like
                # everywhere else on Home now, double-click actually
                # plays it (see handle_card_clicked/
                # handle_card_double_clicked/_browse_to_track).
            else:
                # entry["mode"] is "album" for both a real album and a
                # Made For You mix (mode alone doesn't distinguish them -
                # meta["is_mix"] below does), or "playlist" for a real
                # user playlist - matters for right-click ("View Tracks"
                # vs regular album actions) and keeps _refresh_now_playing_outlines'
                # own mode check correct either way.
                card = self._add_card(
                    entry["album_key"], entry["mode"], meta["title"], meta["artist"], self._home_card_pixmap(meta),
                    target_grid=jump_grid, card_size=HOME_CARD_SIZE, is_mix=meta.get("is_mix", False),
                )
                # Double-click to play here, same as Library - see the
                # shelf loop below for why this one isn't set to True.

        for shelf_id, keys in shelf_key_lists.items():
            container, grid = self.home_shelves[shelf_id]
            grid.clear()
            valid_keys = [k for k in keys if k in self.album_display_meta]
            has_content = bool(valid_keys)
            container.setVisible(has_content)
            any_visible = any_visible or has_content
            for key in valid_keys:
                meta = self.album_display_meta[key]
                card = self._add_card(
                    key, "album", meta["title"], meta["artist"], self._home_card_pixmap(meta),
                    target_grid=grid, card_size=HOME_CARD_SIZE, is_mix=meta.get("is_mix", False),
                )
                # plays_immediately_on_click deliberately left False (its
                # default) - single click just selects/browses the card
                # like Library does, double-click actually plays it (see
                # handle_card_clicked/handle_card_double_clicked). This
                # shelf used to force single-click-to-play here, which is
                # the "why did that just start playing" behavior that
                # didn't match Library's double-click convention.

        self.home_empty_label.setVisible(not any_visible)
        self._refresh_now_playing_outlines(force=True)

    def mark_home_shelves_dirty(self):
        # Called from anywhere that genuinely changes what the Home
        # shelves should show (a play got logged, an album got pinned/
        # unpinned) - rather than eagerly recomputing everything right
        # then and there regardless of whether anyone's even looking at
        # Home, this just flags it as stale. refresh_home_shelves() picks
        # that up and does the real work next time it's actually shown
        # (see switch_top_level_tab), which is the common case (the
        # change happened while browsing Library/Artists/Playlists, not
        # Home).
        #
        # The one exception: if Home is what's on screen right this
        # moment, the shelves need to visibly update live, not silently
        # go stale until the person happens to leave and come back - so
        # this refreshes immediately for that specific case only.
        self.home_shelves_dirty = True
        if self.active_top_level_tab == self.TAB_HOME and self.view_stack.currentIndex() == self.TAB_HOME:
            self.refresh_home_shelves()
