"""Artists tab and artist pages: photos, Last.fm bio/stats, top songs."""
import hashlib
import json
import os
import shutil
import time
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from typing import Optional
from roplayer_app.cards import AlbumCardWidget, TopSongRow
from roplayer_app.common import (
    ARTIST_BIO_MAX_AGE_SECONDS,
    ARTIST_CARD_SIZE,
    ARTIST_COVER_SIZE,
    ARTIST_DETAIL_PHOTO_SIZE,
    ARTIST_GRID_SIZE,
    ARTIST_STATS_MAX_AGE_SECONDS,
    COVER_SIZE,
    UI_FONT_FAMILIES,
    app_data_dir,
    decode_image,
    format_stat_count,
    normalize_track_title,
    primary_artist_name,
)
from roplayer_app.lastfm import ArtistImageFetcher, ArtistInfoFetcher
from roplayer_app.widgets import AutoHeightIconGrid, CenteredGridColumnWidget, ControlledScrollArea


class ArtistsMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

    def _build_artists_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("ArtistsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        heading = QLabel("Artists", page)
        heading.setObjectName("ArtistsHeading")
        layout.addWidget(heading)

        # Shown instead of the grid when the library has no albums yet
        # (matches home_empty_label's role on the Home page) - the grid
        # itself is always built (see refresh_artist_grid), just empty.
        self.artists_empty_label = QLabel(
            "Artists will show up here once your library's been scanned.", page
        )
        self.artists_empty_label.setObjectName("ArtistsEmptyLabel")
        self.artists_empty_label.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.5);")
        self.artists_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.artists_empty_label.setWordWrap(True)
        self.artists_empty_label.setVisible(False)
        layout.addWidget(self.artists_empty_label)

        # Same AlbumCardWidget component the Library/Home grids use -
        # "mode" is set to "artist" per-card in refresh_artist_grid() and
        # wired directly to handle_artist_card_clicked() below rather
        # than through handle_card_clicked/_add_card, since an artist
        # tile's click behavior (jump straight to a filtered album grid)
        # doesn't fit the play/browse semantics those share for actual
        # album and track cards.
        self.artist_grid = AutoHeightIconGrid(self)
        self.artist_grid.setObjectName("AlbumGrid")  # same visual language as the album grid
        self.artist_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.artist_grid.setGridSize(ARTIST_GRID_SIZE)
        self.artist_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.artist_grid.setMovement(QListWidget.Movement.Static)
        self.artist_grid.setSpacing(12)
        self.artist_grid.setWordWrap(False)
        self.artist_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.artist_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.artist_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.artist_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # Centers the grid's content (however many whole columns fit)
        # within the page, splitting any leftover width evenly across
        # both margins - see CenteredGridColumnWidget. Still a plain,
        # non-scrollable wrapper as far as the scroll area below is
        # concerned (it's not itself a QAbstractScrollArea), so it
        # doesn't reintroduce the nested-scroll-area wheel issue
        # CenteredColumnWidget's sibling comment below describes.
        scroll_content = CenteredGridColumnWidget(cell_width=ARTIST_GRID_SIZE.width(), spacing=12)
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.addWidget(self.artist_grid)
        # Same top-anchoring fix as _build_album_panel's scroll_layout -
        # see the comment there for why this is needed at all.
        scroll_layout.addStretch(1)

        scroll_area = ControlledScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Wrapped in scroll_content rather than handed to the scroll area
        # directly - artist_grid is itself a QAbstractScrollArea (it's a
        # QListWidget), and nesting one scroll area straight into
        # another's setWidget() breaks the "ignore, let it bubble to the
        # parent" chain AutoHeightIconGrid's wheelEvent depends on (see
        # that class) to hand scrolling off to this outer scroll area - a
        # plain, non-scrollable wrapper widget in between (exactly what
        # _build_album_panel does for album_grid) is what lets that
        # bubbling actually reach here.
        scroll_area.setWidget(scroll_content)
        layout.addWidget(scroll_area)

        return page

    def _artist_groups(self) -> list:
        # [{"name": display name, "album_keys": [...]}], alphabetical by
        # name. Grouped case-insensitively (so e.g. "kendrick lamar" and
        # "Kendrick Lamar" tag-casing variants merge into one tile rather
        # than becoming two) via primary_artist_name(), so a featured-
        # artist credit buckets under the main artist instead of becoming
        # a one-album "artist" of its own. Built fresh each call from
        # sorted_album_keys (which already excludes smart mixes - see
        # on_scan_complete) rather than cached, mirroring how
        # rebuild_album_grid() itself always re-derives from current data.
        groups: dict = {}
        for key in self.sorted_album_keys:
            meta = self.album_display_meta.get(key)
            if not meta:
                continue
            primary = primary_artist_name(meta["artist"])
            norm = primary.lower()
            bucket = groups.setdefault(norm, {"name": primary, "album_keys": []})
            bucket["album_keys"].append(key)
        return sorted(groups.values(), key=lambda g: g["name"].lower())

    def refresh_artist_grid(self):
        if not hasattr(self, "artist_grid"):
            return
        self.artist_grid.clear()
        groups = self._artist_groups()
        self.artists_empty_label.setVisible(not groups)
        for group in groups:
            name = group["name"]
            album_count = len(group["album_keys"])
            subtitle = f"{album_count} album{'s' if album_count != 1 else ''}"
            # Prefer an already-cached real photo (from a previous
            # fetch) so a returning artist doesn't flash the placeholder
            # avatar before the network catches up - only artists that
            # come up empty here get queued in _kick_off_artist_image_fetch.
            image_bytes = self._load_cached_artist_image(name)
            pixmap = self.artist_image_bytes_to_pixmap(image_bytes, name, size=ARTIST_COVER_SIZE)

            item = QListWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.setSizeHint(ARTIST_CARD_SIZE)
            self.artist_grid.addItem(item)

            card = AlbumCardWidget(pixmap, name, subtitle, card_size=ARTIST_CARD_SIZE)
            card.mode = "artist"
            card.album_key = name  # repurposed here as "which artist this tile is" - see _on_artist_image_fetched
            card.clicked.connect(lambda n=name: self.handle_artist_card_clicked(n))
            self.artist_grid.setItemWidget(item, card)
        self.artist_grid.update_height()
        self._kick_off_artist_image_fetch(groups)

    def handle_artist_card_clicked(self, artist_name: str):
        self.filter_library_by_artist(artist_name)
        # This reuses the exact same "Library filtered down to one
        # artist" page/grid that Library's own artist-name clicks already
        # show, rather than building an entirely separate page with an
        # identical photo/bio/album-grid/Top Songs layout - it's just
        # presented as its own dedicated Artists-tab destination instead
        # of a detour through Library. Artists stays the highlighted tab
        # (active_top_level_tab), independent of which page is actually
        # on screen (view_stack) - see close_artist_detail_view() for the
        # way back out, which returns to the real Artists grid rather
        # than an unfiltered Library.
        self.active_top_level_tab = self.TAB_ARTISTS
        self.view_stack.setCurrentIndex(self.TAB_LIBRARY)
        self._refresh_nav_tab_buttons()

    def filter_library_by_artist(self, artist_name: str):
        # Same album grid Library normally shows, just restricted to one
        # artist's albums - mirrors filter_library()'s search-mode grid
        # takeover (hide Pinned, clear + repopulate album_grid with
        # "album" mode cards) but grouped by primary_artist_name()
        # instead of a text query.
        self.pinned_heading.setVisible(False)
        self.pinned_grid.setVisible(False)
        self.album_grid.clear()
        self._clear_card_selection()
        self.grid_mode = "artist"
        self.library_sort_row.setVisible(False)
        self.artist_filter_name = artist_name

        # normalize_track_title(track title) -> (album_key, track_path) for
        # every track this artist actually has in the library - built
        # alongside the album cards below so _render_artist_top_songs can
        # cheaply check "is this Last.fm top track something I actually
        # own" without re-scanning album_tracks itself.
        self._artist_top_songs_track_index = {}
        norm = artist_name.lower()
        for key in self.sorted_album_keys:
            meta = self.album_display_meta.get(key)
            if not meta or primary_artist_name(meta["artist"]).lower() != norm:
                continue
            self._add_card(key, "album", meta["title"], meta["artist"], meta["pixmap"])
            for path in self.album_tracks.get(key, []):
                normalized = normalize_track_title(self.get_track_title(path))
                if normalized:
                    self._artist_top_songs_track_index[normalized] = (key, path)
        self.album_grid.update_height()
        self._refresh_now_playing_outlines(force=True)

        self.artist_filter_label.setText(artist_name)
        # Reuses whatever Artist view's own photo cache already has for
        # this artist (same cache, same fetcher - see
        # _kick_off_artist_image_fetch) rather than fetching a second time
        # - if it's not cached yet either, this shows the same generated
        # initial-avatar placeholder Artist view's tiles fall back to.
        cached_photo = self._load_cached_artist_image(artist_name)
        photo_pixmap = self.artist_image_bytes_to_pixmap(
            cached_photo, artist_name, size=ARTIST_DETAIL_PHOTO_SIZE
        )
        self.artist_detail_photo.setPixmap(photo_pixmap)
        self._apply_artist_banner_backdrop(photo_pixmap)

        # Blank/hidden rather than "Loading..." placeholders - these
        # populate asynchronously via _on_artist_info_fetched, and a
        # missing bio/stat isn't unusual enough (an obscure or newly-
        # added artist, Last.fm being unreachable, etc.) to need an
        # explicit "still loading" state that might just sit there
        # forever instead.
        self.artist_detail_listeners_label.setText("")
        self.artist_detail_scrobbles_label.setText("")
        self.artist_detail_bio_label.setText("")
        self._render_artist_top_songs([])

        cached_info = self._load_cached_artist_info(artist_name)
        if cached_info:
            self._apply_artist_info(
                artist_name, cached_info.get("bio", ""), cached_info.get("listeners", ""), cached_info.get("playcount", "")
            )
            self._render_artist_top_songs(cached_info.get("top_tracks", []))
            # The flame badge - whichever album is this artist's fan
            # favorite on Last.fm (see _resolve_fan_favorite_album_key),
            # not anything about this person's own local listening.
            # Already-cached candidates get applied immediately; a fresh
            # fetch (see the staleness check below) will re-apply once it
            # lands if this cache is stale or missing.
            if "top_album_candidates" in cached_info:
                self._apply_fan_favorite_badge(artist_name, cached_info["top_album_candidates"])
        stats_stale, bio_stale, top_tracks_needed, top_albums_needed = self._artist_info_staleness(cached_info)
        if stats_stale or bio_stale or top_tracks_needed or top_albums_needed:
            self._kick_off_artist_info_fetch(
                artist_name, update_stats=stats_stale, update_bio=bio_stale,
                fetch_top_tracks=top_tracks_needed, fetch_top_albums=top_albums_needed,
            )

        # This person's own listening with this artist - entirely local,
        # nothing to fetch or wait on, unlike everything above.
        self._refresh_artist_your_stats(artist_name)

        self.artist_filter_banner.setVisible(True)

    def _refresh_artist_your_stats(self, artist_name: str, animate: bool = False):
        stats = self.get_artist_stats(artist_name)
        if not stats["total_plays"] and not stats["total_listening_ms"]:
            # Genuinely nothing yet - not even a few seconds of a track
            # that got skipped before counting as a full "play" (see
            # get_artist_stats' docstring on why these two are checked
            # separately rather than just total_plays).
            self.artist_detail_stats_card.setVisible(False)
            return
        self.artist_detail_stats_card.setVisible(True)
        self.artist_detail_plays_value.set_value(str(stats["total_plays"]), animate=animate)
        self.artist_detail_time_value.set_duration_ms(stats["total_listening_ms"], animate=animate)
        if stats["first_played_ts"]:
            since_text = time.strftime("%b %Y", time.localtime(stats["first_played_ts"]))
            self.artist_detail_since_label.setText(f"Listening since {since_text}")
        else:
            self.artist_detail_since_label.setText("")
        # Baseline the live per-tick ticker (_tick_live_artist_listening_
        # time) builds on top of for whatever's playing right now - reset
        # to 0 here since this fresh total already reflects everything
        # counted so far, including the currently-playing track's own
        # listening_ms up to this exact moment.
        self._artist_live_listening_baseline_ms = stats["total_listening_ms"]
        self._artist_live_listening_delta_ms = 0

    def _maybe_refresh_live_artist_stats(self, played_album_key: Optional[str]):
        # Called right after a play is logged (see _maybe_log_play) -
        # if the artist page currently open happens to belong to the
        # same artist that track came from, its "Your Stats" card rolls
        # to the new numbers immediately (see RollingStatLabel) instead
        # of only catching up the next time the page happens to be
        # reopened.
        if not self.artist_filter_name or not played_album_key:
            return
        meta = self.album_display_meta.get(played_album_key)
        if not meta:
            return
        if primary_artist_name(meta.get("artist", "")).lower() != primary_artist_name(self.artist_filter_name).lower():
            return
        self._refresh_artist_your_stats(self.artist_filter_name, animate=True)

    def clear_artist_filter(self):
        self.artist_filter_name = None
        self.rebuild_album_grid()

    def close_artist_detail_view(self):
        # The "Back" button on the artist-detail banner - returns to the
        # real Artists tab/grid via the exact same path clicking the
        # Artists nav tab itself already uses (plain switch_top_level_tab,
        # normal crossfade). Deliberately does NOT clear the artist filter
        # here - doing that immediately before the switch (rebuilding
        # Library's whole album grid right as the crossfade starts
        # capturing a render of it) was what actually caused the visible
        # ghosting/bleed-through, not the crossfade or page complexity in
        # general. The filter clears itself lazily instead, the next time
        # Library is genuinely revisited (see switch_top_level_tab) -
        # harmless to leave as-is meanwhile since nothing is looking at
        # the Library page while we're over on Artists.
        self.switch_top_level_tab(self.TAB_ARTISTS)

    # -------------------------------------------------------- Artist photos --
    def _artist_image_cache_dir(self) -> str:
        data_dir = app_data_dir()
        # "_v3", not "artist_images" - bumped once already so already-
        # cached photos fetched under the old "just take Deezer's first
        # search result" logic (which is what produced completely wrong
        # photos for some artists) get transparently treated as uncached
        # and re-fetched under the corrected exact-name/most-fans
        # matching in ArtistImageFetcher._fetch_one. Bumped again here
        # since that fetcher now also asks for a higher resolution photo
        # (see the picture_big comment there) - existing v2 photos are
        # correctly-matched but lower-res, and this saves them from
        # sticking around blurry until someone manually clears the cache.
        # v4: matching became exact-name only (no "closest artist with the
        # most fans" guess), so photos picked by the older, looser rules -
        # some of them the wrong person - are dropped and fetched again.
        cache_dir = os.path.join(data_dir, "artist_images_v4")
        if not os.path.isdir(cache_dir):
            for old in ("artist_images", "artist_images_v2", "artist_images_v3"):
                shutil.rmtree(os.path.join(data_dir, old), ignore_errors=True)
        os.makedirs(cache_dir, exist_ok=True)
        return cache_dir

    ARTIST_PHOTO_MISS_RETRY_DAYS = 7

    def _artist_photo_recently_missed(self, artist_name: str) -> bool:
        # Deezer had no matching photo recently - don't ask again on every
        # launch; try again after a week (it may have one by then).
        try:
            age = time.time() - os.path.getmtime(self._artist_image_cache_path(artist_name) + ".none")
        except OSError:
            return False
        return age < self.ARTIST_PHOTO_MISS_RETRY_DAYS * 86400

    def _on_artist_image_missing(self, artist_name: str):
        try:
            with open(self._artist_image_cache_path(artist_name) + ".none", "w"):
                pass
        except OSError:
            pass

    def _artist_image_cache_path(self, artist_name: str) -> str:
        # Hashed rather than the raw name as the filename - artist names
        # can contain slashes, quotes, or other characters that aren't
        # safe as a filename on every platform.
        digest = hashlib.sha1(artist_name.lower().encode("utf-8")).hexdigest()
        return os.path.join(self._artist_image_cache_dir(), f"{digest}.jpg")

    def _load_cached_artist_image(self, artist_name: str) -> Optional[bytes]:
        try:
            with open(self._artist_image_cache_path(artist_name), "rb") as f:
                return f.read()
        except OSError:
            return None

    def _save_cached_artist_image(self, artist_name: str, image_bytes: bytes):
        try:
            with open(self._artist_image_cache_path(artist_name), "wb") as f:
                f.write(image_bytes)
        except OSError:
            pass  # non-fatal - worst case this artist just gets re-fetched next launch

    # ---------------------------------------------------- Artist bio/stats --
    def _artist_info_cache_path(self, artist_name: str) -> str:
        data_dir = app_data_dir()
        cache_dir = os.path.join(data_dir, "artist_info_v1")
        os.makedirs(cache_dir, exist_ok=True)
        digest = hashlib.sha1(artist_name.lower().encode("utf-8")).hexdigest()
        return os.path.join(cache_dir, f"{digest}.json")

    def _load_cached_artist_info(self, artist_name: str) -> Optional[dict]:
        try:
            with open(self._artist_info_cache_path(artist_name), "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    def _save_cached_artist_info(self, artist_name: str, info: dict):
        try:
            with open(self._artist_info_cache_path(artist_name), "w", encoding="utf-8") as f:
                json.dump(info, f)
        except OSError:
            pass  # non-fatal - worst case this artist's bio/stats just get re-fetched next time

    def _artist_info_staleness(self, cached_info: Optional[dict]) -> tuple:
        # (stats_stale, bio_stale, top_tracks_needed, top_albums_needed) -
        # the first two are independent time-based checks, since stats and
        # bio are allowed to go stale at different rates (see
        # ARTIST_STATS_MAX_AGE_SECONDS/ARTIST_BIO_MAX_AGE_SECONDS). No
        # cache at all counts as everything being needed - there's nothing
        # yet to even consider fresh.
        #
        # top_tracks_needed/top_albums_needed aren't purely time-based
        # like the other two - each is also true whenever the cache
        # simply doesn't have that key at all yet, regardless of how
        # fresh stats otherwise are. Without that, an artist whose stats
        # were already cached before Top Songs/the flame badge existed
        # would just never get either fetched for it until the next time
        # stats happen to go stale on their own, which could be up to a
        # full day away.
        if not cached_info:
            return True, True, True, True
        now = time.time()
        stats_stale = (now - cached_info.get("stats_updated_at", 0)) > ARTIST_STATS_MAX_AGE_SECONDS
        bio_stale = (now - cached_info.get("bio_updated_at", 0)) > ARTIST_BIO_MAX_AGE_SECONDS
        top_tracks_needed = stats_stale or "top_tracks" not in cached_info
        top_albums_needed = stats_stale or "top_album_candidates" not in cached_info
        return stats_stale, bio_stale, top_tracks_needed, top_albums_needed

    def _kick_off_artist_info_fetch(self, artist_name: str, update_stats: bool, update_bio: bool,
                                     fetch_top_tracks: bool, fetch_top_albums: bool = False):
        if self._artist_info_fetcher is not None:
            old_fetcher = self._artist_info_fetcher
            # Same keep-alive-until-actually-finished handling
            # _kick_off_artist_image_fetch uses for the photo fetcher - a
            # QThread whose run() might still be executing shouldn't have
            # its last Python reference dropped just because a newer
            # request superseded it.
            self._retiring_artist_info_fetchers.append(old_fetcher)
            old_fetcher.finished.connect(lambda f=old_fetcher: self._retiring_artist_info_fetchers.remove(f))
            self._artist_info_fetcher = None
        fetcher = ArtistInfoFetcher(artist_name, fetch_top_tracks=fetch_top_tracks, fetch_top_albums=fetch_top_albums)
        # update_stats/update_bio say which half of the cache this
        # particular request is actually allowed to overwrite once it
        # comes back - captured here rather than threaded through the
        # fetcher/signal itself, since which fields were due is a
        # decision _kick_off_artist_info_fetch's caller already made and
        # the fetcher itself doesn't need to know or care about.
        fetcher.info_fetched.connect(
            lambda name, bio, listeners, playcount, us=update_stats, ub=update_bio:
                self._on_artist_info_fetched(name, bio, listeners, playcount, us, ub)
        )
        fetcher.top_tracks_fetched.connect(self._on_artist_top_tracks_fetched)
        fetcher.top_albums_fetched.connect(self._on_artist_top_albums_fetched)
        fetcher.finished.connect(lambda f=fetcher: self._on_artist_info_fetch_finished(f))
        self._artist_info_fetcher = fetcher
        fetcher.start()

    def _on_artist_info_fetched(self, artist_name: str, bio: str, listeners: str, playcount: str, update_stats: bool, update_bio: bool):
        # Re-loads whatever's already cached and only overlays the
        # field(s) this particular request was actually meant to refresh -
        # e.g. stats going stale (weekly) fetches this same response, but
        # shouldn't reset the bio's own 90-day clock (and overwrite it
        # with what's presumably the same text anyway) unless the bio
        # itself was also due.
        info = self._load_cached_artist_info(artist_name) or {}
        now = time.time()
        if update_stats:
            info["listeners"] = listeners
            info["playcount"] = playcount
            info["stats_updated_at"] = now
        if update_bio:
            info["bio"] = bio
            info["bio_updated_at"] = now
        self._save_cached_artist_info(artist_name, info)
        # Guards against a slow response for an artist the person has
        # since clicked away from (or past, to a different one) landing
        # on the wrong panel - only apply it if it's still the one
        # actually showing.
        if self.artist_filter_name == artist_name:
            self._apply_artist_info(artist_name, info.get("bio", ""), info.get("listeners", ""), info.get("playcount", ""))

    def _on_artist_top_tracks_fetched(self, artist_name: str, tracks: list):
        info = self._load_cached_artist_info(artist_name) or {}
        info["top_tracks"] = tracks
        self._save_cached_artist_info(artist_name, info)
        if self.artist_filter_name == artist_name:
            self._render_artist_top_songs(tracks)

    def _on_artist_top_albums_fetched(self, artist_name: str, album_names: list):
        info = self._load_cached_artist_info(artist_name) or {}
        info["top_album_candidates"] = album_names
        self._save_cached_artist_info(artist_name, info)
        if self.artist_filter_name == artist_name:
            self._apply_fan_favorite_badge(artist_name, album_names)

    def _on_artist_info_fetch_finished(self, fetcher=None):
        # Only forget the fetcher if it's the *current* one - an older,
        # superseded fetcher finishing must not drop the reference to the
        # newer one that's still running (Qt aborts the whole app when a
        # running QThread gets garbage collected).
        if fetcher is None or fetcher is self._artist_info_fetcher:
            self._artist_info_fetcher = None

    def _resolve_fan_favorite_album_key(self, artist_name: str, candidate_names: list) -> Optional[str]:
        # Last.fm's top-albums ranking (candidate_names, highest-listened
        # first) matched against what this artist's albums are actually
        # called in the local library - the two rarely agree on
        # punctuation/casing exactly, so this compares normalized forms
        # the same way Last.fm top-track titles get matched against local
        # tracks (see normalize_track_title). Returns the highest-ranked
        # candidate that's actually owned locally, skipping over anything
        # further down the list that isn't (e.g. a "Greatest Hits"
        # compilation ranked #1 on Last.fm that this library doesn't
        # have) - None if nothing in the whole ranked list matches
        # anything local.
        norm_artist = artist_name.lower()
        local_albums_by_normalized_title = {}
        for key in self.sorted_album_keys:
            meta = self.album_display_meta.get(key)
            if not meta or primary_artist_name(meta["artist"]).lower() != norm_artist:
                continue
            normalized = normalize_track_title(meta["title"])
            if normalized:
                local_albums_by_normalized_title[normalized] = key
        for candidate in candidate_names:
            normalized = normalize_track_title(candidate)
            if normalized in local_albums_by_normalized_title:
                return local_albums_by_normalized_title[normalized]
        return None

    def _apply_fan_favorite_badge(self, artist_name: str, candidate_names: list):
        # Turns the flame badge on for whichever currently-displayed
        # album card matches the resolved fan-favorite album, and off for
        # every other card - the grid itself may hold cards for more than
        # this one artist's albums in principle, so this only ever acts
        # on ones actually belonging to artist_name. Also doubles as the
        # "make sure every badge is off" path when the Settings toggle is
        # disabled (see open_settings_dialog) - forcing favorite_key to
        # None here means every card below ends up with is_favorite=False,
        # the same as if nothing had matched.
        favorite_key = self._resolve_fan_favorite_album_key(artist_name, candidate_names) if self.show_trending_badge else None
        for i in range(self.album_grid.count()):
            widget = self.album_grid.itemWidget(self.album_grid.item(i))
            if not isinstance(widget, AlbumCardWidget) or widget.mode != "album":
                continue
            is_favorite = favorite_key is not None and widget.album_key == favorite_key
            widget.set_trending(is_favorite)
            if is_favorite:
                widget.setToolTip("Fans' favorite album (Last.fm)")

    def _apply_artist_info(self, artist_name: str, bio: str, listeners: str, playcount: str):
        self.artist_detail_listeners_label.setText(
            f"{format_stat_count(listeners)} listeners" if listeners else ""
        )
        self.artist_detail_scrobbles_label.setText(
            f"{format_stat_count(playcount)} scrobbles" if playcount else ""
        )
        self.artist_detail_bio_label.setText(bio)

    def _render_artist_top_songs(self, tracks: list):
        # Clears and rebuilds the row widgets from Last.fm's top-tracks
        # response, keeping only whichever ones are also actually in this
        # person's own library (see the _artist_top_songs_track_index this
        # was built alongside in filter_library_by_artist) - the whole
        # section just stays hidden if there's no overlap at all, rather
        # than showing a list of songs that can't actually be played here.
        self.artist_top_songs_highlight.hide_highlight()
        self.artist_top_songs_highlight.setGeometry(QRect())
        while self.artist_top_songs_rows_layout.count():
            item = self.artist_top_songs_rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        artist_name = self.artist_filter_name
        mix_key = self._artist_top_songs_mix_key(artist_name) if artist_name else None
        matched_paths = []
        rank = 0
        for track in tracks:
            match = self._artist_top_songs_track_index.get(normalize_track_title(track.get("title", "")))
            if not match:
                continue
            rank += 1
            album_key, track_path = match
            matched_paths.append(track_path)
            playcount_text = f"{format_stat_count(track.get('playcount', ''))} plays"
            row = TopSongRow(
                rank, track.get("title", ""), playcount_text, playable=True,
                track_path=track_path, parent=self.artist_top_songs_section,
            )
            # Which of these two a double-click actually does is decided
            # at click time (self.artist_top_songs_play_as_mix), not
            # baked in here - toggling the mode shouldn't require
            # rebuilding this whole list, just change what happens on the
            # next click.
            row.doubleClicked.connect(
                lambda tp=track_path, ak=album_key, mk=mix_key: self._browse_to_track(
                    mk if self.artist_top_songs_play_as_mix else ak, tp, autoplay=True
                )
            )
            self.artist_top_songs_rows_layout.addWidget(row)
            if rank >= 10:
                break

        if mix_key:
            self._set_mix(
                mix_key, f"{artist_name} \u2014 Top Songs", "Their most popular tracks", "artist_top", matched_paths
            )
        self.artist_top_songs_section.setVisible(rank > 0)
        self._refresh_top_songs_now_playing(animate=False)

    def _artist_top_songs_mix_key(self, artist_name: str) -> str:
        return f"__mix__artist_top__{artist_name.lower()}"

    def _toggle_artist_top_songs_play_mode(self):
        self.artist_top_songs_play_as_mix = not self.artist_top_songs_play_as_mix
        self.settings.setValue("artist_top_songs_play_as_mix", "true" if self.artist_top_songs_play_as_mix else "false")
        self._update_artist_top_songs_mode_button()
        self._resync_now_playing_top_song_context()

    def _resync_now_playing_top_song_context(self):
        # If the track actually playing right now is one of this artist's
        # Top Songs, switches it into whichever context (mix vs its real
        # album) the toggle was just switched to - without this, flipping
        # the toggle only changed what happens the *next* time you click a
        # row, not what you're already listening to, which read as the
        # toggle just not working for whatever happened to be playing when
        # you touched it.
        if not (0 <= self.current_track_index < len(self.active_playing_tracks)):
            return
        current_path = self.active_playing_tracks[self.current_track_index]
        match = next(
            (
                (album_key, track_path)
                for album_key, track_path in self._artist_top_songs_track_index.values()
                if track_path == current_path
            ),
            None,
        )
        if match is None:
            return
        album_key, track_path = match
        mix_key = self._artist_top_songs_mix_key(self.artist_filter_name) if self.artist_filter_name else None
        target_key = mix_key if self.artist_top_songs_play_as_mix else album_key
        if target_key == self.active_playing_album_key:
            return  # already in the context being toggled to - nothing to change

        # Only re-labels which album/mix this already-playing track is
        # considered part of (for next/prev/loop and the track panel) -
        # deliberately never touches self.player at all. The exact same
        # file keeps playing either way; routing this through
        # play_track_at would reload it from scratch via setSource(),
        # which is what was causing an audible blip on toggle even though
        # nothing about the actual audio needed to change. Scrobble state
        # (current_scrobbled, current_track_start_ts, the Last.fm "now
        # playing" ping) is left alone for the same reason - this isn't a
        # new play starting, just a relabel of an ongoing one.
        new_tracks = self.album_tracks.get(target_key, [])
        if track_path not in new_tracks:
            return
        self.browsing_album_key = target_key
        self.browsing_tracks = new_tracks
        self.set_browsing_selection(target_key)
        self._start_playing_browsed_album()
        self.current_track_index = new_tracks.index(track_path)

        meta = self.album_display_meta.get(target_key, {})
        self.album_heading.setText(f"{meta.get('title', '')} \u2014 {meta.get('artist', '')}")
        self.song_list_widget.clear()
        for path in new_tracks:
            self.song_list_widget.addItem(self.get_track_title(path))
        self.song_list_widget.set_now_playing_row(self.current_track_index, animate=False)
        self._refresh_top_songs_now_playing(animate=False)
        self._mpris_notify({"Metadata": self.mpris_metadata()})

    def _update_artist_top_songs_mode_button(self):
        if self.artist_top_songs_play_as_mix:
            self.artist_top_songs_mode_btn.setText("\U0001F500 Playing as Mix")
            self.artist_top_songs_mode_btn.setToolTip(
                "Clicking a song plays it as part of a loopable Top 10 mix.\nClick to switch to playing from its album instead."
            )
        else:
            self.artist_top_songs_mode_btn.setText("\U0001F4BF Playing from Album")
            self.artist_top_songs_mode_btn.setToolTip(
                "Clicking a song jumps into its real album, like any other track.\nClick to switch to a loopable Top 10 mix instead."
            )

    def _refresh_top_songs_now_playing(self, animate: bool = True):
        # Highlights whichever Top Songs row (if any) matches the track
        # actually playing right now - called both when the list itself
        # is rebuilt (_render_artist_top_songs, always animate=False - see
        # there) and whenever playback moves to a different track
        # (play_track_at, animate=autoplay - same convention
        # NowPlayingListWidget's own set_now_playing_row call uses), so it
        # stays correct whether the track started playing from this list,
        # from the album grid above it, or from anywhere else entirely.
        if not hasattr(self, "artist_top_songs_rows_layout"):
            return
        current_path = None
        if 0 <= self.current_track_index < len(self.active_playing_tracks):
            current_path = self.active_playing_tracks[self.current_track_index]

        # If the currently playing track is already shown highlighted in
        # the main track panel to the right (song_list_widget) - e.g. you
        # clicked this exact Top Song and it's now sitting highlighted in
        # its real album's/mix's own tracklist there - that panel is
        # already the one clear "this is what's playing" indicator.
        # Lighting up the same track a second time here just reads as two
        # conflicting answers to "what's playing" instead of one, even
        # though both would technically be correct. Only a Top Songs row
        # still lights up when the panel ISN'T already showing that same
        # track - e.g. you're still browsing some earlier album while a
        # Top Song from elsewhere plays - where this is genuinely the
        # only indicator around.
        if current_path is not None and self._library_row_for_playing_track() != -1:
            current_path = None

        target_row = None
        for i in range(self.artist_top_songs_rows_layout.count()):
            widget = self.artist_top_songs_rows_layout.itemAt(i).widget()
            if not isinstance(widget, TopSongRow):
                continue
            is_match = current_path is not None and widget.track_path == current_path
            widget.set_now_playing(is_match)
            if is_match:
                target_row = widget

        if target_row is not None:
            self.artist_top_songs_highlight.move_to(target_row.geometry(), animate=animate)
        else:
            self.artist_top_songs_highlight.hide_highlight()

    def generate_artist_avatar_pixmap(self, name: str, size: int = COVER_SIZE) -> QPixmap:
        # Placeholder shown before a real photo's been fetched (or if the
        # grabber couldn't find/reach one) - a colored circle with the
        # artist's initial. Colored via a stable hash of their name so
        # the same artist always gets the same color rather than it
        # shuffling between launches/relaunches.
        digest = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()
        hue = int(digest[:8], 16) % 360
        color_a = QColor.fromHsv(hue, 130, 210)
        color_b = QColor.fromHsv((hue + 40) % 360, 150, 120)
        pixmap = QPixmap(size, size)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        gradient = QLinearGradient(0, 0, size, size)
        gradient.setColorAt(0.0, color_a)
        gradient.setColorAt(1.0, color_b)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRect(0, 0, size, size)
        painter.setPen(QColor(255, 255, 255, 225))
        font = QFont(UI_FONT_FAMILIES, int(size * 0.38), QFont.Weight.Bold)
        painter.setFont(font)
        initial = (name.strip()[:1] or "?").upper()
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, initial)
        painter.end()
        # Circular, not rounded-square - a person's photo reads as a
        # "who", which a circle communicates at a glance better than the
        # square/rounded-square every actual album cover already uses,
        # so an artist tile doesn't get mistaken for one more album.
        return self.make_pixmap_rounded(pixmap, radius=size // 2)

    def artist_image_bytes_to_pixmap(self, image_bytes: Optional[bytes], name: str, size: int = COVER_SIZE) -> QPixmap:
        if image_bytes:
            image = decode_image(image_bytes, fill_px=size)
            if not image.isNull():
                square = QPixmap.fromImage(image).scaled(
                    size, size,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                ).copy(0, 0, size, size)
                return self.make_pixmap_rounded(square, radius=size // 2)
        return self.generate_artist_avatar_pixmap(name, size=size)

    def _apply_artist_banner_backdrop(self, pixmap: QPixmap):
        # A soft per-widget gradient wash behind the artist hero banner,
        # tinted from that artist's own photo - reuses the same
        # compute_average_color() the track-playback theme uses, but
        # applied only to this one widget's own stylesheet rather than
        # going through apply_theme(), which would recolor the entire
        # app just because someone's browsing an artist rather than
        # actually playing something. Purely decorative - never touches
        # self._current_accent.
        base = self.compute_average_color(pixmap)
        # Lightened copy for the gradient's far edge - a single flat
        # color read as a plain background fill rather than the subtle
        # "glow behind a portrait" look a hero banner wants.
        edge = QColor(
            min(255, base.red() + 14), min(255, base.green() + 14), min(255, base.blue() + 18)
        )
        self.artist_filter_banner.setStyleSheet(f"""
            QWidget#ArtistHeroBanner {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0.6,
                    stop:0 {edge.name()}, stop:1 {base.name()}
                );
                border-radius: 16px;
                border: 1px solid rgba(255,255,255,0.06);
            }}
        """)

    def _kick_off_artist_image_fetch(self, groups: list):
        # Only actually reaches the network for artists that don't
        # already have a cached photo on disk - most launches after the
        # first should need to fetch nothing at all.
        if self._artist_image_fetcher is not None:
            old_fetcher = self._artist_image_fetcher
            old_fetcher.stop()
            self._retiring_artist_fetchers.append(old_fetcher)
            old_fetcher.finished.connect(lambda f=old_fetcher: self._retiring_artist_fetchers.remove(f))
            self._artist_image_fetcher = None

        names_needing_fetch = [
            g["name"] for g in groups
            if not os.path.exists(self._artist_image_cache_path(g["name"]))
            and not self._artist_photo_recently_missed(g["name"])
        ]
        if not names_needing_fetch:
            return
        fetcher = ArtistImageFetcher(names_needing_fetch)
        fetcher.image_fetched.connect(self._on_artist_image_fetched)
        fetcher.image_missing.connect(self._on_artist_image_missing)
        fetcher.finished.connect(lambda f=fetcher: self._on_artist_image_fetch_finished(f))
        self._artist_image_fetcher = fetcher
        fetcher.start()

    def _on_artist_image_fetched(self, name: str, image_bytes: bytes):
        self._save_cached_artist_image(name, image_bytes)
        # Update just this one tile in place, if it's still on screen -
        # rebuilding the whole grid for one photo landing would be
        # wasteful, and could fight with whatever the person's doing on
        # the page right now (e.g. mid-scroll).
        pixmap = self.artist_image_bytes_to_pixmap(image_bytes, name, size=ARTIST_COVER_SIZE)
        for i in range(self.artist_grid.count()):
            widget = self.artist_grid.itemWidget(self.artist_grid.item(i))
            if isinstance(widget, AlbumCardWidget) and widget.mode == "artist" and widget.album_key == name:
                widget.cover_label.setPixmap(pixmap)
                break
        # The (bigger) artist detail panel on Library also shows this same
        # photo - if it's currently displaying this exact artist, refresh
        # it too rather than leaving it stuck on the generated avatar
        # placeholder until the next time the filter's re-applied.
        if self.artist_filter_name == name:
            detail_pixmap = self.artist_image_bytes_to_pixmap(image_bytes, name, size=ARTIST_DETAIL_PHOTO_SIZE)
            self.artist_detail_photo.setPixmap(detail_pixmap)
            self._apply_artist_banner_backdrop(detail_pixmap)

    def _on_artist_image_fetch_finished(self, fetcher=None):
        # Same rule as _on_artist_info_fetch_finished.
        if fetcher is None or fetcher is self._artist_image_fetcher:
            self._artist_image_fetcher = None
