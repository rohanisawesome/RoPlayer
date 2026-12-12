"""RoPlayer's main window: builds the UI and ties all the feature mixins together."""
import json
import os
import pychromecast
from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSettings,
    QSize,
    QTimer,
    QVariantAnimation,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from typing import Optional
from roplayer_app.cards import AlbumCardWidget, TopSongsHighlightOverlay
from roplayer_app.common import (
    APP_NAME,
    ARTIST_DETAIL_PHOTO_SIZE,
    CARD_SIZE,
    clean_track_name,
    COVER_SIZE,
    GRID_SIZE,
    ORG_NAME,
    simplify_multi_artist_credit,
    SUPPORTED_EXTENSIONS,
)
from roplayer_app.lastfm import ArtistImageFetcher, ArtistInfoFetcher
from roplayer_app.library import LibraryScanner
from roplayer_app.widgets import (
    ArtistHeroBanner,
    AutoHeightIconGrid,
    ClickAnywhereSliderStyle,
    ToastLabel,
    ControlledScrollArea,
    CustomTitleBar,
    FadingStackedWidget,
    JumpSeekSlider,
    LyricsListWidget,
    ManualSizeGrip,
    MonthlyBarsWidget,
    MorphingLoopButton,
    MorphingPlayPauseButton,
    NowPlayingListWidget,
    RollingDurationLabel,
    RollingStatLabel,
    TwoLineHeadingLabel,
)
from roplayer_app.home import HomeMixin
from roplayer_app.playlists import PlaylistsMixin
from roplayer_app.artists import ArtistsMixin
from roplayer_app.play_queue import QueueMixin
from roplayer_app.theme import ThemeMixin
from roplayer_app.library import LibraryMixin
from roplayer_app.lastfm import LastfmMixin
from roplayer_app.history import PlayHistoryMixin
from roplayer_app.cast import CastMixin
from roplayer_app.lyrics import LyricsMixin
from roplayer_app.mpris import MprisMixin
from roplayer_app.playback import PlaybackMixin


class AdaptiveMusicPlayer(HomeMixin, PlaylistsMixin, ArtistsMixin, QueueMixin, ThemeMixin, LibraryMixin, LastfmMixin, PlayHistoryMixin, CastMixin, LyricsMixin, MprisMixin, PlaybackMixin,
                          QMainWindow):
    chromecast_devices_found = pyqtSignal(list)
    chromecast_scan_failed = pyqtSignal(str)
    chromecast_connected = pyqtSignal(object)
    chromecast_connect_failed = pyqtSignal(str)
    chromecast_media_status = pyqtSignal(str)
    chromecast_app_changed = pyqtSignal(str, str)  # app_id, display name of what's running on the speaker
    chromecast_load_failed = pyqtSignal(str, bool, str, str)  # path that failed to load, already retried?, reason, URL of that load
    chromecast_seek_failed = pyqtSignal(str, int)  # path, position_ms - fall back to a full reload there
    chromecast_player_state = pyqtSignal(str, str, str, float)  # player_state, idle_reason, content_id, current_time (s)
    chromecast_volume_changed = pyqtSignal(float)  # speaker volume 0.0-1.0, however it was changed
    chromecast_repeat_mode = pyqtSignal(str)  # REPEAT_OFF / REPEAT_ALL / REPEAT_SINGLE, as the speaker reports it
    chromecast_reconnect_found = pyqtSignal(object, object)  # last-used speaker found at startup: cast, discovery browser
    mprisArtReady = pyqtSignal()  # fires whenever a background art write finishes
    mprisServiceReady = pyqtSignal()

    # view_stack page indices. Home/Library/Artists/Playlists are real
    # peer tabs - switching between them updates active_top_level_tab
    # (see switch_top_level_tab). Showcase/Lyrics/Queue are detail views
    # you drop into and back out of, not tabs - "back"
    # (close_current_view) returns to whichever of the four tabs you
    # were actually on, not unconditionally to one fixed page.
    TAB_HOME = 0
    TAB_LIBRARY = 1
    TAB_ARTISTS = 2
    TAB_PLAYLISTS = 3
    VIEW_SHOWCASE = 4
    VIEW_LYRICS = 5
    VIEW_QUEUE = 6
    # A dedicated "what's in this playlist" screen, fully separate from the
    # Library page's album panel/song_list_widget - opened via a playlist
    # card's "View Tracks" (see handle_playlist_card_clicked/
    # open_playlist_detail_view), not a detour through Library the way
    # opening a playlist used to work.
    VIEW_PLAYLIST_TRACKS = 7
    TAB_NAMES = {TAB_HOME: "Home", TAB_LIBRARY: "Library", TAB_ARTISTS: "Artists", TAB_PLAYLISTS: "Playlists"}

    # Prefix for a user-created playlist's synthetic "album" key, mirroring
    # "__mix__..." (see REPLAY_MIX_KEY etc. below) - a playlist is stored
    # and played back through the exact same _set_mix()/album_tracks/
    # album_display_meta machinery the smart mixes use, just persisted to
    # disk (see self.user_playlists) instead of being regenerated from
    # listening history on every refresh. Kept as its own distinct prefix
    # (not "__mix__...") so playlists can be told apart from smart mixes
    # anywhere that matters - e.g. show_album_card_context_menu offering
    # Rename/Delete only for playlists, never for a generated mix.
    PLAYLIST_KEY_PREFIX = "__playlist__"

    # Every smart mix (Replay Mix, Night Owl, an artist's own "Top Songs
    # as Mix", etc. - see _set_mix) uses this prefix. The Playlist Tracks
    # view (see open_playlist_detail_view/_refresh_playlist_detail_header)
    # checks this prefix to show a mix there too, read-only - browsable
    # and playable exactly like a real playlist, but with no rename/
    # cover/delete and no add/remove-track support, since a mix's
    # contents are algorithmically generated rather than something a
    # person builds track-by-track.
    MIX_KEY_PREFIX = "__mix__"

    # Historical manual add/remove edits some earlier build of this app
    # let someone layer on top of a smart mix's own algorithmic picks
    # (see _set_mix) - key -> {"added": [paths...], "removed":
    # [paths...]}. That editing UI is gone now (mixes are read-only, see
    # MIX_KEY_PREFIX above), but _set_mix still honors whatever overrides
    # were already saved here before, rather than silently discarding
    # anyone's existing customization.
    MIX_OVERRIDES_SETTINGS_KEY = "mix_track_overrides"

    # Sentinel active_playing_album_key while a manually-queued track (one
    # added via "Play Next"/"Add to Queue", not part of whatever album/mix/
    # playlist is currently being browsed) is what's actually playing - see
    # _play_next_from_queue().
    QUEUE_KEY = "__queue__"
    SEARCH_MAX_SONGS = 200  # song results shown at most, so a broad search stays quick

    # How the Playlists grid can be ordered - see _ordered_playlists() and
    # the sort button built in _build_playlists_view(). Persisted (see
    # "playlist_sort_mode" in __init__) so the choice sticks across
    # launches instead of always resetting to alphabetical.
    LIBRARY_SORT_MODES = ("artist", "title", "year_new", "year_old", "added", "played")
    LIBRARY_SORT_LABELS = {
        "artist": "Artist",
        "title": "Album Title",
        "year_new": "Year (Newest)",
        "year_old": "Year (Oldest)",
        "added": "Recently Added",
        "played": "Most Played",
    }

    PLAYLIST_SORT_MODES = ("alphabetical", "most_listened", "newest", "oldest")
    PLAYLIST_SORT_LABELS = {
        "alphabetical": "Alphabetical",
        "most_listened": "Most Listened",
        "newest": "Newest",
        "oldest": "Oldest",
    }

    # (gradient-top-left, gradient-bottom-right) options a playlist's cover
    # can be assigned from - see _playlist_cover_colors(). Deliberately a
    # separate palette from MIX_STYLES below rather than reusing it: the
    # smart mixes each have one fixed, meaningful color (Night Owl is
    # always midnight blue, Morning Mix is always sunrise orange, ...),
    # while playlists just need *variety* from one to the next so a
    # Playlists grid with several of them doesn't read as a wall of
    # identical tiles. Modeled on Morning Mix's own look specifically -
    # both stops stay bright/light/saturated rather than sinking toward
    # near-black the way the smart-mix palette above often does, so every
    # playlist reads as poppy and sunny, just in a different hue.
    PLAYLIST_COVER_PALETTE = [
        (QColor(255, 170, 66), QColor(255, 92, 74)),   # sunrise orange - Morning Mix's own pairing
        (QColor(255, 214, 90), QColor(255, 140, 66)),  # golden yellow
        (QColor(255, 130, 168), QColor(255, 84, 120)), # bubblegum pink
        (QColor(190, 130, 255), QColor(140, 90, 240)), # bright violet
        (QColor(110, 180, 255), QColor(70, 120, 255)), # sky blue
        (QColor(90, 220, 200), QColor(50, 190, 170)),  # mint teal
        (QColor(160, 224, 90), QColor(110, 195, 70)),  # lime green
        (QColor(255, 120, 100), QColor(240, 70, 90)),  # coral red
        (QColor(150, 140, 255), QColor(100, 90, 235)), # periwinkle
        (QColor(255, 150, 210), QColor(230, 90, 170)), # hot pink
    ]

    def __init__(self):
        super().__init__()
        self.setWindowTitle("RoPlayer")
        self.setGeometry(100, 100, 1150, 750)  # default for first-ever launch
        self.setMinimumSize(820, 560)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        app_icon_pixmap = self._build_app_icon()
        self._app_icon_pixmap = app_icon_pixmap  # reused by SettingsDialog's About page
        self.setWindowIcon(QIcon(app_icon_pixmap))
        self._install_desktop_icon(app_icon_pixmap)
        self.settings = QSettings(ORG_NAME, APP_NAME)

        # Restores size/position and whether the window was
        # maximized/full-screen when it was last closed - saveGeometry()
        # captures all of that in one blob, written back out in
        # closeEvent(). Falls through to the setGeometry() default above on
        # first-ever launch (no saved value) or if the saved blob is no
        # longer valid (e.g. that monitor isn't connected anymore).
        saved_geometry = self.settings.value("window_geometry")
        if saved_geometry is not None:
            self.restoreGeometry(saved_geometry)

        # --- Audio engine -----------------------------------------------
        self.player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.player.setAudioOutput(self.audio_output)
        
        self.player.mediaStatusChanged.connect(self.handle_media_status)
        self.player.positionChanged.connect(self.update_timeline_position)
        self.player.durationChanged.connect(self.update_timeline_duration)
        self.player.errorOccurred.connect(self.handle_player_error)
        
        # Remembers the volume from last session (defaults to 30% the very
        # first time the app runs, before anything's been saved) instead of
        # always resetting to a fixed level on launch.
        try:
            self.initial_volume_pct = max(0, min(100, int(self.settings.value("volume_pct", 30))))
        except (TypeError, ValueError):
            self.initial_volume_pct = 30
        self.audio_output.setVolume(self.initial_volume_pct / 100.0)
        # Remembers whatever the volume was right before an M-key mute, so
        # pressing M again restores it instead of just jumping to some
        # arbitrary fixed level.
        self._pre_mute_volume_pct = self.initial_volume_pct or 30

        # Pinned albums stay at the front of the grid regardless of sort
        # order, so a favorite never ends up buried a long scroll away.
        # Persisted the same way as everything else in `settings`.
        try:
            self.pinned_album_keys: list[str] = json.loads(self.settings.value("pinned_albums", "[]") or "[]")
            if not isinstance(self.pinned_album_keys, list):
                self.pinned_album_keys = []
        except Exception:
            self.pinned_album_keys = []

        # User-created playlists: playlist_id -> {"name", "track_paths",
        # "created_ts", and optionally "cover_bytes" (a user-picked PNG/JPEG,
        # base64-encoded - see set_playlist_cover_image()). This dict is the
        # actual source of truth (saved back out via _save_user_playlists()
        # after every create/rename/delete/track/cover edit); the
        # "__playlist__<id>" entries mirrored into album_tracks/
        # album_display_meta by _sync_user_playlists_into_library() are just
        # a derived view for the existing album-shaped playback/display code
        # to read, and get rebuilt from this dict, not the other way around.
        try:
            self.user_playlists: dict = json.loads(self.settings.value("user_playlists", "{}") or "{}")
            if not isinstance(self.user_playlists, dict):
                self.user_playlists = {}
        except Exception:
            self.user_playlists = {}

        # See MIX_OVERRIDES_SETTINGS_KEY above for what this holds and why.
        try:
            self.mix_track_overrides: dict = json.loads(self.settings.value(self.MIX_OVERRIDES_SETTINGS_KEY, "{}") or "{}")
            if not isinstance(self.mix_track_overrides, dict):
                self.mix_track_overrides = {}
        except Exception:
            self.mix_track_overrides = {}

        # How the Playlists grid is currently ordered - see
        # PLAYLIST_SORT_MODES/_ordered_playlists().
        self.playlist_sort_mode = self.settings.value("playlist_sort_mode", "alphabetical")
        if self.playlist_sort_mode not in self.PLAYLIST_SORT_MODES:
            self.playlist_sort_mode = "alphabetical"

        # Resume-last-session state - see _save_resume_state() (writes it)
        # and _try_resume_last_session() (reads it back on launch).
        # Position is saved periodically while playing (this timer) and
        # immediately on pause/close, rather than only on a clean exit -
        # a crash or force-quit shouldn't lose more than ~10s of progress.
        self._resume_attempted = False
        self._pending_resume_position_ms = 0
        self.resume_save_timer = QTimer(self)
        self.resume_save_timer.setInterval(10000)
        self.resume_save_timer.timeout.connect(self._save_resume_state)

        # path -> duration in milliseconds, read once via mutagen and
        # cached for the rest of the session - the Playlist Tracks view is
        # the only place that needs a track's duration up front (without
        # it ever having been played), and re-parsing every file's header
        # on each visit would be wasteful for a playlist you open often.
        # Declared here (rather than down with the rest of the playlist/
        # grid state below) because _load_listening_time()'s one-time
        # backfill, right below, calls _track_duration_ms() and needs
        # this cache to already exist.
        self._track_duration_cache: dict[str, int] = {}

        # Real, exact elapsed-listening-time per track (path -> ms
        # actually heard, all-time) - deliberately separate from play
        # COUNT (see _maybe_log_play's 30-second/half-track threshold),
        # which stays discrete and threshold-gated for everything else
        # in the app (Statistics, Jump Back In, etc). This is a
        # continuous, second-by-second ledger instead, and is what the
        # artist page's live "Time Listened" ticker
        # (_accumulate_listening_time/_tick_live_artist_listening_time)
        # and get_artist_stats() are both built from - loaded once here,
        # saved alongside resume state (see _save_resume_state) so it
        # survives a crash the same tolerant way resume position does.
        self.track_listening_ms: dict = self._load_listening_time()
        self._listening_time_dirty = False
        self._listening_time_last_position: Optional[int] = None
        self._listening_time_last_path: Optional[str] = None
        # Genuine accumulated listening time for whichever track is
        # currently playing, this playthrough only - reset to 0 on every
        # track change (see play_track_at). This, not raw playback
        # position, is what _maybe_log_play checks before counting a
        # "play" - so jumping straight past the 30-second mark via a
        # seek the moment a track starts doesn't count as a play the
        # way it used to; only actually listening that long does.
        self._current_track_elapsed_listened_ms = 0
        # The running baseline _tick_live_artist_listening_time adds
        # onto for whichever track is currently playing, and how much of
        # that total is this track's own delta since the baseline was
        # last refreshed (see _refresh_artist_your_stats) - both reset
        # on every track change.
        self._artist_live_listening_baseline_ms = 0
        self._artist_live_listening_delta_ms = 0

        # Sleep timer - a plain single-shot QTimer for the minute-based
        # options ("15 minutes", "1 hour", ...); "End of current track"
        # instead just sets _sleep_at_track_end and is handled directly in
        # handle_media_status() when EndOfMedia is reached, since there's
        # no fixed duration to time out on. Session-only, deliberately not
        # persisted to settings - a sleep timer that silently resumed
        # counting down from a past session on next launch would be
        # surprising, not helpful.
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setSingleShot(True)
        self._sleep_timer.timeout.connect(self._pause_for_sleep_timer)
        self._sleep_at_track_end = False
        # Ticks once a second while a timer runs: updates the countdown in
        # the player bar and fades the music out over the last stretch.
        self._sleep_tick = QTimer(self)
        self._sleep_tick.setInterval(1000)
        self._sleep_tick.timeout.connect(self._on_sleep_tick)
        self._sleep_deadline = 0.0
        self._scan_generation = 0  # bumped by every real scan - see LibraryMixin
        self._sleep_fade_factor = 1.0

        # --- State ---------------------------------------------------------
        # Whether the Home shelves (Jump Back In, Made For You, Recently
        # Played/Added, Most Played, Favorites) need recomputing before
        # they're next shown - refresh_home_shelves() is genuinely
        # expensive (8 separate mix rebuilds, several play-history scans,
        # regenerating cover art), so it's wasteful to redo all of that
        # every single time the Home tab is merely switched to, when
        # nothing about the underlying data has actually changed since
        # the last time it ran. Starts True so the very first real
        # computation still happens on startup/first scan. See
        # mark_home_shelves_dirty().
        self.home_shelves_dirty = True
        # Combined repeat/shuffle button state: 0=off, 1=repeat playlist, 2=repeat song, 3=shuffle
        self.playback_mode = 0
        # Shuffle (playback_mode == 3) walks this precomputed order of
        # indices into active_playing_tracks, instead of play_next() just
        # picking an independent random index every single call - that
        # older approach had no fixed order for anything to preview ahead
        # of time (a "next 5 shuffled tracks" list can't show what hasn't
        # been decided yet), and could replay a track shortly after it
        # just finished. shuffle_position is where "now" sits within
        # shuffle_order; _shuffle_order_for_tracks records which
        # active_playing_tracks list (by identity, not content - a new
        # context always gets a fresh list object) this order was built
        # for, so a real context change is detected and reshuffled for,
        # while simply replaying the same list doesn't reshuffle for no
        # reason. See _ensure_shuffle_order()/_regenerate_shuffle_order().
        self.shuffle_order: list[int] = []
        self.shuffle_position: int = -1
        self._shuffle_order_for_tracks: Optional[list] = None
        self.user_is_dragging_slider = False
        self.music_folder = ""
        
        self.album_tracks: dict[str, list[str]] = {}
        # path -> the real, scanned album_key it belongs to (never a
        # synthetic "__mix__..." key) - built alongside album_tracks in
        # on_scan_complete(). Exists so a play can always be attributed to
        # its actual album even when it was pressed play on from a smart
        # mix shelf (Replay Mix, Morning Mix, etc.), whose own key would
        # otherwise get logged instead - see _maybe_log_play().
        self.track_to_album_key: dict[str, str] = {}
        self.album_display_meta: dict[str, dict] = {}
        self.sorted_album_keys: list[str] = []
        
        self.browsing_tracks: list[str] = []
        self.browsing_album_key: Optional[str] = None
        # Which playlist (an album_tracks key) is currently open in the
        # dedicated Playlist Tracks view (see open_playlist_detail_view) -
        # None whenever that view isn't showing anything. Deliberately its
        # own separate piece of state from browsing_album_key above, since
        # that view no longer routes through the Library page's track
        # panel at all.
        self.playlist_detail_key: Optional[str] = None
        self.grid_mode = "album"
        # Set while the Library page's album grid is showing one
        # artist's albums only (via Artist view -> click an artist), so
        # it can be restored/cleared correctly (see
        # filter_library_by_artist/clear_artist_filter). None the rest
        # of the time.
        self.artist_filter_name: Optional[str] = None
        # Whether clicking a Top Songs row plays it as part of a loopable
        # "Top 10" mix (True) or jumps into that track's real album
        # (False) - see _toggle_artist_top_songs_play_mode. Persisted so
        # it's remembered across launches.
        self.artist_top_songs_play_as_mix = self.settings.value("artist_top_songs_play_as_mix", "true") == "true"
        # Whether the Artist view's flame badge (fan-favorite album, per
        # Last.fm - see _apply_fan_favorite_badge) shows at all -
        # toggleable in Settings > Preferences. Defaults on; persisted so
        # a "no thanks" choice is remembered across launches.
        self.show_trending_badge = self.settings.value("show_trending_badge", "true") == "true"
        # normalize_track_title(title) -> (album_key, track_path) for the
        # artist currently showing in the detail panel - rebuilt fresh
        # each time by filter_library_by_artist(); see
        # _render_artist_top_songs.
        self._artist_top_songs_track_index: dict = {}
        # The background ArtistImageFetcher currently populating Artist
        # view's tiles, if one is running - see _kick_off_artist_image_fetch().
        self._artist_image_fetcher: Optional[ArtistImageFetcher] = None
        # A fetcher that's been told to stop() (because a newer one is
        # replacing it) but may still be mid-request for its current
        # artist - stop() just sets a flag checked between artists, not
        # an instant interrupt, so dropping the only Python reference to
        # a QThread while its thread is still actually running is unsafe.
        # Held here until its own `finished` signal confirms run() has
        # actually returned - see _kick_off_artist_image_fetch().
        self._retiring_artist_fetchers: list = []
        # The background ArtistInfoFetcher currently populating the
        # artist detail panel's bio/stats, if one is running - see
        # _kick_off_artist_info_fetch(). Same retiring-list treatment as
        # _retiring_artist_fetchers above, for the same reason.
        self._artist_info_fetcher: Optional[ArtistInfoFetcher] = None
        self._retiring_artist_info_fetchers: list = []
        # Which top-level tab "back" (close_current_view) returns to after
        # a detour into Showcase/Lyrics, and the tab the app opens on at
        # launch.
        self.active_top_level_tab = self.TAB_HOME
        # A pinned album has two on-screen card widgets (one in the
        # pinned strip, one in its normal alphabetical spot) - both
        # should show the selection highlight together, so this tracks
        # every currently-selected widget, not just one.
        self.selected_cards: list[AlbumCardWidget] = []
        self._current_accent = QColor("#FFFFFF")
        
        self.active_playing_tracks: list[str] = []
        self.active_playing_album_key: Optional[str] = None
        # Manual play queue - track paths waiting to play next, independent
        # of whatever album/mix/playlist is currently being browsed or
        # playing. Session-only (not persisted across launches), same as
        # "what plays next" always has been for the regular album-order
        # case. See play_next()/_play_next_from_queue() for how this gets
        # drained, and _add_queue_and_playlist_actions() for how things get
        # added to it.
        self.play_queue: list[str] = []
        # Snapshot of (active_playing_tracks, active_playing_album_key,
        # current_track_index) taken the moment playback first dips into
        # the queue - so once the queue drains, play_next() can hand
        # playback back to exactly wherever regular context left off,
        # instead of just stopping. None whenever nothing's been diverted
        # into the queue (i.e. most of the time).
        self._queue_return_context: Optional[tuple] = None
        # Cache for the "now playing" outline - which cards currently have
        # it (self._now_playing_card_widgets) and which (album key, track
        # path) pair that cache reflects, so _refresh_now_playing_outlines()
        # can skip its full grid walk whenever neither has actually
        # changed. The track path half matters for "track" mode cards
        # (e.g. a Jump Back In single) - the album key alone doesn't
        # change as playback moves on to the next song in the same
        # album, but a track card's own ring still needs to turn off at
        # that point since it's no longer the specific thing playing.
        self._now_playing_card_widgets: list[AlbumCardWidget] = []
        self._now_playing_outline_key: Optional[str] = None
        self._now_playing_outline_track_path: Optional[str] = None
        self.current_track_index = -1
        self.track_titles: dict[str, str] = {}
        
        # Lyric Timestamps State
        self.lyric_timestamps: list[int] = []  
        self.last_active_lyric_index = -1
        self.last_scrolled_lyric_index = -1
        # (timestamp, text) pairs for the current track, parsed once per
        # track change rather than once per lyrics-view-open - see
        # _load_lyrics_for_track(). Lets sync_lyrics_scroll() keep tracking
        # the active line continuously even while the lyrics view is
        # closed, so opening it doesn't need to scroll up from scratch.
        self._parsed_lyric_lines: list[tuple[int, str]] = []
        self._lyrics_have_real_data = False
        self._lyrics_synced = False

        # Smooth Lyric Animation handle
        self.lyric_scroll_anim = None
        self.lyric_item_anims = {}  # lyric line index -> QVariantAnimation, for the bold/fade highlight transition
        
        self.is_playing = False
        self.scanner: Optional[LibraryScanner] = None

        # --- Last.fm Tracker Variables --------------------------------------
        self.lfm_async_threads = []
        self.current_scrobbled = False  # Track if the current track play instance has scrobbled
        self._scrobble_flush_in_flight = False
        # Resend scrobbles saved while offline - shortly after launch, then
        # periodically in case the connection comes back mid-session.
        QTimer.singleShot(5000, self._flush_pending_scrobbles)
        self._pending_scrobble_retry_timer = QTimer(self)
        self._pending_scrobble_retry_timer.timeout.connect(self._flush_pending_scrobbles)
        self._pending_scrobble_retry_timer.start(10 * 60 * 1000)

        # --- Local play-history log ------------------------------------------
        # Backend-only for now (no UI reads from this yet) - the shared
        # foundation Recently Played, Most Played/On Repeat, and
        # recommendations will all read from later, rather than each
        # bolting on a slightly different tracker of its own. See
        # _maybe_log_play()/_log_play() for the write side and
        # get_recent_plays()/get_recently_played_albums()/
        # get_album_play_counts() for reading it back.
        self._play_logged_for_current_track = False
        # Set on every track change (see play_track_at) - lets
        # Showcase/Lyrics show a mix track's actual embedded art instead
        # of a virtual mix's generic tile, without re-reading the file
        # themselves. See _current_display_cover_bytes().
        self._current_track_cover_bytes = None

        # === CHROMECAST SUPPORT ===
        self.chromecast_device = None
        self.cast_media_controller = None
        self.chromecast_browser = None
        self.local_http_server = None
        self.local_server_thread = None
        self.local_server_port = 8010
        self._cast_served_files = {}  # URL token -> local path; only the songs in the speaker's queue
        self._cast_loaded_path = None  # track the Chromecast currently has loaded, if any
        self.chromecast_devices_found.connect(self._show_chromecast_device_menu)
        self.chromecast_scan_failed.connect(self._handle_chromecast_scan_failure)
        self.chromecast_connected.connect(self._handle_chromecast_connected)
        self.chromecast_reconnect_found.connect(self._handle_chromecast_reconnect_found)
        self.chromecast_connect_failed.connect(self._handle_chromecast_connect_failed)
        self.chromecast_media_status.connect(self._handle_chromecast_media_status)
        self.chromecast_app_changed.connect(self._handle_chromecast_app_changed)
        self.chromecast_load_failed.connect(self._handle_chromecast_load_failed)
        self.chromecast_seek_failed.connect(self._handle_chromecast_seek_failed)
        self.chromecast_player_state.connect(self._handle_chromecast_player_state)
        self._cast_loaded_url = None
        self._cast_last_command_ts = 0.0
        self._suppress_cast_commands = False  # True while mirroring a pause/play that came from the speaker
        self.chromecast_volume_changed.connect(self._handle_chromecast_volume_changed)
        self.chromecast_repeat_mode.connect(self._handle_chromecast_repeat_mode)
        self._cast_repeat_mode_sent = None
        self._suppress_cast_volume = False
        self._cast_last_volume_set_ts = 0.0
        # The small queue kept on the speaker (previous, current, next...)
        # so "Hey Google, next/previous song" and the Google Home app's
        # skip buttons have somewhere to go - see cast_current_track.
        self._cast_queue_urls = []   # in speaker queue order
        self._cast_url_paths = {}    # url -> local path, for every item in that queue
        self._speaker_moved_to_url = None  # set while following a skip the speaker made itself
        self._track_change_counter = 0
        self._cast_load_started = 0.0

        # --- Chromecast lyric-sync delay compensation -----------------------
        # Our local QMediaPlayer keeps decoding (muted) alongside the cast so
        # its positionChanged signal can drive the lyric highlight/scroll -
        # but that local position is essentially "real time", while the
        # Chromecast has to fetch the file over HTTP, buffer it, and decode
        # it before any sound actually comes out of the speaker. That gap
        # means lyrics highlight noticeably ahead of what's audible.
        #
        # We periodically compare the cast device's own reported playback
        # position (MediaStatus.adjusted_current_time, which already accounts
        # for time elapsed since the receiver's last status push) against our
        # local position to estimate that gap, smooth it over a few samples,
        # and subtract it before feeding the position into sync_lyrics_scroll
        # - only for the lyric view, never for the seek bar/local playback.
        self.chromecast_lyric_delay_ms = 0
        self._chromecast_delay_timer = QTimer(self)
        self._chromecast_delay_timer.setInterval(1000)
        self._chromecast_delay_timer.timeout.connect(self._measure_chromecast_delay)

        # Debounces rapid/repeated seeks before actually telling the cast
        # device to seek - see on_timeline_released() for why.
        self._pending_cast_seek_ms = 0
        self._chromecast_seek_debounce_timer = QTimer(self)
        self._chromecast_seek_debounce_timer.setSingleShot(True)
        self._chromecast_seek_debounce_timer.timeout.connect(self._perform_debounced_chromecast_seek)
        # =========================


        self.init_ui()
        # Must run before restore_last_folder() below: resuming a saved
        # session (see on_scan_complete/_resolve_resume_target) can call
        # play_track_at() synchronously during startup, which pings MPRIS -
        # self._mpris_service has to already exist by then, not just get
        # created later.
        self._setup_mpris()
        self.restore_last_folder()
        # Reconnect to the speaker used last time, if it's on the network.
        QTimer.singleShot(1500, self._auto_reconnect_chromecast)
        # Send scrobbles saved last time (offline, or quit mid-request).
        QTimer.singleShot(5000, self._flush_pending_scrobbles)

        # Restoring a maximized/full-screen window above doesn't need a
        # resize handle - set the size grip's initial visibility to match
        # whatever state we actually launched into.
        self._update_size_grip_visibility()

        # Frameless windows don't get mouse-move events for hover-only
        # (no button held) unless tracking is explicitly enabled - needed
        # so the resize cursor can update just from hovering near an edge,
        # not only while dragging. The event filter is installed on the
        # whole application (not just this window) so edge detection
        # still works even when the cursor is technically over a child
        # widget near the border, not the bare window background.
        self.setMouseTracking(True)
        self._resize_cursor_active = None
        self._resize_active_edges = Qt.Edge(0)
        self._resize_start_mouse = None
        self._resize_start_geometry = None
        QApplication.instance().installEventFilter(self)

    def init_ui(self):
        master_layout = QVBoxLayout()
        master_layout.setContentsMargins(0, 0, 0, 0)
        master_layout.setSpacing(0)

        self.title_bar = self._build_custom_title_bar()
        master_layout.addWidget(self.title_bar)

        body_layout = QVBoxLayout()
        body_layout.setContentsMargins(20, 14, 20, 20)
        body_layout.setSpacing(14)

        self.nav_tab_bar = self._build_nav_tab_bar()
        body_layout.addWidget(self.nav_tab_bar)

        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(14) 

        self.album_panel_widget = self._build_album_panel()
        self.track_panel_widget = self._build_track_panel()

        content_layout.addWidget(self.album_panel_widget, stretch=2)
        content_layout.addWidget(self.track_panel_widget, stretch=1)

        library_page = QWidget()
        library_page.setLayout(content_layout)

        home_page = self._build_home_view()
        artists_page = self._build_artists_view()
        playlists_page = self._build_playlists_view()
        self.showcase_page = self._build_showcase_view()
        self.lyrics_page = self._build_lyrics_view()
        self.queue_page = self._build_queue_view()
        self.playlist_detail_page = self._build_playlist_detail_view()

        self.view_stack = FadingStackedWidget()
        self.view_stack.addWidget(home_page)       # TAB_HOME = 0
        self.view_stack.addWidget(library_page)    # TAB_LIBRARY = 1
        self.view_stack.addWidget(artists_page)    # TAB_ARTISTS = 2
        self.view_stack.addWidget(playlists_page)  # TAB_PLAYLISTS = 3
        self.view_stack.addWidget(self.showcase_page)  # VIEW_SHOWCASE = 4
        self.view_stack.addWidget(self.lyrics_page)    # VIEW_LYRICS = 5
        self.view_stack.addWidget(self.queue_page)     # VIEW_QUEUE = 6
        self.view_stack.addWidget(self.playlist_detail_page)  # VIEW_PLAYLIST_TRACKS = 7
        # The base class's setCurrentIndex, deliberately - this is the
        # startup default, not a real navigation event, so it shouldn't
        # crossfade through the Home placeholder on every single launch
        # the way FadingStackedWidget's own override would.
        QStackedWidget.setCurrentIndex(self.view_stack, self.active_top_level_tab)

        body_layout.addWidget(self.view_stack, stretch=1)
        self._transport_panel = self._build_transport_panel()
        body_layout.addWidget(self._transport_panel)
        self.toast.bottom_widget = self._transport_panel

        master_layout.addLayout(body_layout, stretch=1)

        container = QWidget()
        container.setLayout(master_layout)
        self.setCentralWidget(container)

        # Lets dragging audio files/folders in from outside the app reach
        # dragEnterEvent/dropEvent below - see _resolve_dropped_audio_paths
        # for what counts as a valid drop.
        self.setAcceptDrops(True)

        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self.toggle_play)
        QShortcut(QKeySequence(Qt.Key.Key_Tab), self, activated=self.toggle_showcase_view)

        # Playback shortcuts: seek, volume, track skip, and mute - global,
        # the same as Space/Tab above. Safe to bind globally because almost
        # every widget in this app is NoFocus (see all the setFocusPolicy
        # calls) - the search box is the only real exception, and Qt's own
        # shortcut-override handling there already lets typing (including
        # arrow-key cursor movement and spaces) through untouched, the same
        # reason Space above never breaks typing a search query.
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=lambda: self._seek_by(-5000))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=lambda: self._seek_by(5000))
        QShortcut(QKeySequence(Qt.Key.Key_Up), self, activated=lambda: self._adjust_volume_by(5))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self, activated=lambda: self._adjust_volume_by(-5))
        QShortcut(QKeySequence("Ctrl+Left"), self, activated=self.play_previous)
        QShortcut(QKeySequence("Ctrl+Right"), self, activated=self.play_next)
        QShortcut(QKeySequence(Qt.Key.Key_M), self, activated=self.toggle_mute)
        # Ctrl+F jumps to search; Esc leaves it. Q / L open the queue / lyrics.
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search_box)
        QShortcut(QKeySequence(Qt.Key.Key_Q), self, activated=self.toggle_queue_view)
        QShortcut(QKeySequence(Qt.Key.Key_L), self, activated=self.toggle_lyrics_view)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.search_box, activated=self.search_box.clearFocus,
                  context=Qt.ShortcutContext.WidgetShortcut)

        # Backs _crossfade_window() - a plain QLabel showing a frozen
        # snapshot of the window right before something's about to
        # change instantly (a new track's theme color, leaving the
        # artist-detail view...), fading away to reveal the real change
        # underneath. Named for its original use (apply_theme's own
        # color-change fade) but general-purpose now - see
        # _crossfade_window for the other case. Parented straight to the
        # window itself, not the central widget, so it sits above
        # literally everything, title bar included.
        self._theme_fade_overlay = QLabel(self)
        self._theme_fade_overlay.setObjectName("ThemeFadeOverlay")
        self._theme_fade_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._theme_fade_overlay.hide()
        self._theme_fade_opacity_effect = QGraphicsOpacityEffect(self._theme_fade_overlay)
        self._theme_fade_opacity_effect.setOpacity(0.0)
        self._theme_fade_overlay.setGraphicsEffect(self._theme_fade_opacity_effect)
        self._theme_fade_anim: Optional[QPropertyAnimation] = None
        # Flips True after the very first apply_theme() call below - that
        # first call is just the startup default color, not a real
        # transition, so it shouldn't fade from a blank/pre-launch grab.
        self._theme_initialized = False

        self.apply_theme(QColor(18, 20, 24))
        self._refresh_queue_panel()

    def _load_bundled_icon_pixmap(self) -> Optional[QPixmap]:
        # When installed via the Arch package, a proper hand-designed icon
        # ships alongside the app at a known system path - prefer that
        # over the plain programmatically-drawn circle below. Also checks
        # next to player.py (one folder up from this package), for running
        # from source.
        candidates = [
            "/usr/share/pixmaps/roplayer.png",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icon.png"),
        ]
        for candidate in candidates:
            if os.path.isfile(candidate):
                pixmap = QPixmap(candidate)
                if not pixmap.isNull():
                    return pixmap
        return None

    def _build_app_icon(self) -> QPixmap:
        bundled = self._load_bundled_icon_pixmap()
        if bundled is not None:
            return bundled

        size = 128
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        path = QPainterPath()
        path.addEllipse(0, 0, size, size)
        painter.setClipPath(path)
        painter.fillRect(0, 0, size, size, QColor(70, 78, 200))
        painter.setPen(QColor(255, 255, 255))
        font = QFont()
        font.setPixelSize(int(size * 0.5))
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "\u266a")
        painter.end()
        return pixmap

    def _install_desktop_icon(self, pixmap: QPixmap):
        # roplayer.desktop (see earlier setup) currently points Icon= at a
        # generic system icon name - now that setDesktopFileName() ties
        # this window firmly to that .desktop entry, KDE's taskbar appears
        # to prefer *that* file's icon over setWindowIcon(). Installing our
        # actual icon under the standard XDG hicolor theme location lets
        # Icon=roplayer resolve to it - written fresh on every launch so it
        # always matches whatever this method currently draws.
        try:
            icon_dir = os.path.expanduser("~/.local/share/icons/hicolor/128x128/apps")
            os.makedirs(icon_dir, exist_ok=True)
            pixmap.save(os.path.join(icon_dir, "roplayer.png"), "PNG")
        except Exception as e:
            print(f"[Icon] Could not install desktop icon: {e}")  # Debug

    def _build_mic_icon(self, color: QColor, size: int = 22) -> QIcon:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = size / 24.0  # design on a 24x24 grid, then scale

        # Mic capsule (head)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        capsule = QRectF(9 * s, 3 * s, 6 * s, 11 * s)
        painter.drawRoundedRect(capsule, 3 * s, 3 * s)

        # Stand (the U-shaped cage below the capsule) + stem + base
        pen = QPen(color, max(1.4, 1.6 * s))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        stand_rect = QRectF(6 * s, 9 * s, 12 * s, 10 * s)
        painter.drawArc(stand_rect, 180 * 16, 180 * 16)

        painter.drawLine(QPointF(12 * s, 15 * s), QPointF(12 * s, 19 * s))
        painter.drawLine(QPointF(8.5 * s, 20.5 * s), QPointF(15.5 * s, 20.5 * s))

        painter.end()
        return QIcon(pixmap)

    def _build_custom_title_bar(self) -> QWidget:
        bar = CustomTitleBar()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 6, 10, 6)
        layout.setSpacing(10)

        logo_mark = QLabel("\u266a", bar)
        logo_mark.setObjectName("LogoMark")
        self.logo_mark = logo_mark  # its accent color is set per song in apply_theme
        logo_mark.setFixedSize(26, 26)
        logo_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title_lbl = QLabel("RoPlayer<sup>\u2122</sup>", bar)
        title_lbl.setObjectName("AppTitle")
        title_lbl.setTextFormat(Qt.TextFormat.RichText)

        layout.addWidget(logo_mark)
        layout.addWidget(title_lbl)
        layout.addStretch(1)

        self.options_btn = QPushButton("Options", bar)
        self.options_btn.setObjectName("OptionsButton")
        self.options_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.options_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.options_menu = QMenu(self)
        self.choose_folder_action = QAction("Choose Library Folder...", self)
        self.choose_folder_action.triggered.connect(self.choose_folder)
        self.options_menu.addAction(self.choose_folder_action)

        # Library is loaded from a cache on launch (see restore_last_folder)
        # so startup doesn't re-scan the whole folder every time - this is
        # the manual way to pick up files added/removed/retagged on disk
        # since the last real scan.
        self.rescan_folder_action = QAction("Rescan Folder", self)
        self.rescan_folder_action.triggered.connect(self.rescan_current_folder)
        self.options_menu.addAction(self.rescan_folder_action)
        
        # New Integration Action Node
        self.lastfm_action = QAction("\ud83d\udcca Last.fm Login Setup...", self)
        self.lastfm_action.triggered.connect(self.open_lastfm_configuration)
        self.options_menu.addAction(self.lastfm_action)
        

        # === CHROMECAST MENU ITEM ===
        self.chromecast_action = QAction("🎥 Chromecast to Speaker...", self)
        self.chromecast_action.triggered.connect(self.show_chromecast_menu)
        self.options_menu.addAction(self.chromecast_action)
        # ============================

        # === SLEEP TIMER SUBMENU ===
        # Same checkable-QActionGroup pattern as show_playlist_sort_menu -
        # exactly one option checked at a time, "Off" by default.
        sleep_menu = self.options_menu.addMenu("\U0001F319 Sleep Timer")
        self._sleep_timer_group = QActionGroup(self)
        self._sleep_timer_group.setExclusive(True)
        self._sleep_timer_actions = {}
        for label, option in (
            ("Off", None), ("15 minutes", 15), ("30 minutes", 30),
            ("45 minutes", 45), ("1 hour", 60), ("End of current track", "track_end"),
        ):
            action = QAction(label, self, checkable=True)
            action.setChecked(option is None)
            action.triggered.connect(lambda checked=False, o=option: self.set_sleep_timer(o))
            self._sleep_timer_group.addAction(action)
            sleep_menu.addAction(action)
            self._sleep_timer_actions[option] = action
        # ============================

        self.options_menu.addSeparator()
        self.settings_action = QAction("Settings...", self)
        self.settings_action.triggered.connect(self.open_settings_dialog)
        self.options_menu.addAction(self.settings_action)

        self.options_menu.addSeparator()
        self.exit_action = QAction("Exit", self)
        self.exit_action.triggered.connect(self.close)
        self.options_menu.addAction(self.exit_action)
        self.options_btn.setMenu(self.options_menu)

        self.folder_label = QLabel("Library", bar)
        self.folder_label.setObjectName("FolderLabel")

        self.search_box = QLineEdit(bar)
        self.search_box.setPlaceholderText("Search (min 3 chars)...")
        self.search_box.setClearButtonEnabled(True)
        # Waits for a short pause in typing before searching, so a big
        # library isn't re-searched on every single keystroke.
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(180)
        self._search_debounce.timeout.connect(lambda: self.filter_library(self.search_box.text()))
        self.search_box.textChanged.connect(lambda _text: self._search_debounce.start())
        self.search_box.setFixedWidth(180)
        self.search_box.setObjectName("SearchBox")
        self.search_box.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # Enter should "confirm and dismiss" like a normal search field -
        # otherwise the box just stays focused forever afterward (see the
        # click-outside handling in eventFilter() for the other half of
        # this), silently swallowing keys like Space that are meant to
        # hit the global play/pause shortcut instead of getting typed in.
        self.search_box.returnPressed.connect(self.search_box.clearFocus)

        layout.addWidget(self.options_btn)
        layout.addWidget(self.folder_label)
        layout.addWidget(self.search_box)
        layout.addSpacing(16)

        self.min_btn = QPushButton("\u2013", bar)
        self.min_btn.setObjectName("WinControlButton")
        self.min_btn.setFixedSize(34, 28)
        self.min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.min_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.min_btn.clicked.connect(self.showMinimized)

        self.max_btn = QPushButton("\u25a2", bar)
        self.max_btn.setObjectName("WinControlButton")
        self.max_btn.setFixedSize(34, 28)
        self.max_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.max_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.max_btn.clicked.connect(self.toggle_maximize)

        self.close_btn = QPushButton("\u00d7", bar)
        self.close_btn.setObjectName("WinCloseButton")
        self.close_btn.setFixedSize(34, 28)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.clicked.connect(self.close)

        layout.addWidget(self.min_btn)
        layout.addWidget(self.max_btn)
        layout.addWidget(self.close_btn)

        return bar

    def toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # ------------------------------------------------------ Top-level tabs --
    def _build_nav_tab_bar(self) -> QWidget:
        bar = QWidget(self)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.tab_buttons = {}
        for index in (self.TAB_HOME, self.TAB_LIBRARY, self.TAB_ARTISTS, self.TAB_PLAYLISTS):
            btn = QPushButton(self.TAB_NAMES[index], bar)
            btn.setObjectName("NavTabButton")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setProperty("active", "1" if index == self.active_top_level_tab else "0")
            btn.clicked.connect(lambda checked=False, i=index: self.switch_top_level_tab(i))
            layout.addWidget(btn)
            self.tab_buttons[index] = btn

        layout.addStretch(1)

        self._nav_tab_bar_effect = QGraphicsOpacityEffect(bar)
        self._nav_tab_bar_effect.setOpacity(1.0)
        bar.setGraphicsEffect(self._nav_tab_bar_effect)

        return bar

    def _set_nav_tab_bar_visible(self, visible: bool):
        # Opacity, not setVisible() - setVisible removes the bar from
        # body_layout's space calculations entirely, which resizes
        # view_stack at the exact moment a Showcase/Lyrics crossfade
        # animation is starting (or ending) - two competing visual
        # changes landing on the same frame is what was making entering/
        # leaving those views feel janky instead of a clean fade. This
        # keeps the bar's layout footprint constant either way, so
        # view_stack's size never changes - only the crossfade itself is
        # visible.
        self._nav_tab_bar_effect.setOpacity(1.0 if visible else 0.0)
        self.nav_tab_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not visible)

    def switch_top_level_tab(self, index: int):
        # Clicking Library while "inside" the artist-detail trick
        # (active_top_level_tab pretending to be TAB_ARTISTS while
        # view_stack is actually already sitting on TAB_LIBRARY, filtered
        # down to one artist - see handle_artist_card_clicked) needs to
        # reset back to a normal, unfiltered grid - but since view_stack's
        # own index isn't literally changing in that case, its "already on
        # this page, do nothing" guard would otherwise make clicking
        # Library here silently do nothing at all instead of resetting.
        if (index == self.TAB_LIBRARY and self.artist_filter_name is not None
                and self.view_stack.currentIndex() == self.TAB_LIBRARY):
            # The content about to change (artist bio/photo/Top Songs ->
            # a plain album grid) is a real, visually big swap - but
            # since view_stack's own index isn't moving, FadingStackedWidget
            # never gets a chance to crossfade it the way a normal tab
            # switch does, and it would otherwise just snap instantly.
            # Reuses the same grab-a-snapshot-and-fade-it-away trick
            # apply_theme() uses for the same underlying reason (see
            # _crossfade_window) - safe to rebuild the grid right
            # underneath it because that snapshot is a frozen QPixmap,
            # not a live effect on the widget being rebuilt (unlike
            # FadingStackedWidget's own crossfade, which close_artist_detail_view's
            # own comment notes can NOT tolerate mutating the outgoing
            # page mid-fade).
            self._crossfade_window()
            self.clear_artist_filter()

        self.active_top_level_tab = index
        self.view_stack.setCurrentIndex(index)
        self._refresh_nav_tab_buttons()
        if index == self.TAB_HOME:
            self.refresh_home_shelves()
        elif index == self.TAB_PLAYLISTS:
            self.rebuild_playlist_grid()
        elif index == self.TAB_ARTISTS:
            # Fresh play counts, shelves and now-playing ring, plus the
            # tiles' fade-in - the grid itself is only rebuilt if its
            # order changed (see on_artists_tab_shown).
            self.on_artists_tab_shown()
        # Artist view isn't refreshed here on every switch, unlike Home
        # above - grouping only changes when the library itself changes
        # (a scan/rescan), which already calls refresh_artist_grid()
        # directly (see on_scan_complete). That method retries itself a
        # bounded number of times on its own if the page's real width
        # isn't knowable yet, rather than depending on some later,
        # unrelated event like a tab switch to ever correct it.

    def _refresh_nav_tab_buttons(self):
        for index, btn in self.tab_buttons.items():
            btn.setProperty("active", "1" if index == self.active_top_level_tab else "0")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    REPLAY_MIX_KEY = "__mix__replay"
    ON_REPEAT_KEY = "__mix__on_repeat"
    FORGOTTEN_FAVORITES_KEY = "__mix__forgotten_favorites"
    NIGHT_OWL_KEY = "__mix__night_owl"
    MORNING_MIX_KEY = "__mix__morning_mix"
    WEEKEND_MIX_KEY = "__mix__weekend_mix"
    ALBUM_REWIND_KEY = "__mix__album_rewind"
    MONTH_REWIND_KEY = "__mix__month_rewind"

    # Every "Made For You" mix - the personal, algorithmic ones, as
    # opposed to an artist's own "Top Songs as Mix" (built from a
    # per-artist key instead - see _artist_top_songs_mix_key). Used to
    # let Jump Back In recognize heavy listening to one of *these*
    # specifically (see get_jump_back_in_entries) without also picking
    # up every artist's Top Songs mix, which isn't really "made for you"
    # in the same sense - it's just that one artist's own popular tracks.
    MADE_FOR_YOU_MIX_KEYS = (
        REPLAY_MIX_KEY, ON_REPEAT_KEY, FORGOTTEN_FAVORITES_KEY, NIGHT_OWL_KEY,
        MORNING_MIX_KEY, WEEKEND_MIX_KEY, ALBUM_REWIND_KEY, MONTH_REWIND_KEY,
    )

    # Shared cap on how many tracks any single generated smart mix can
    # hold - keeps them feeling like a curated mix rather than "your
    # entire history for this window" once play counts grow.
    MIX_TRACK_LIMIT = 50

    # Play counts below this don't really mean "used to love it" yet -
    # applies to both Forgotten Favorites (tracks) and Album Rewind
    # (albums) so a track/album played twice ever doesn't qualify just
    # because it also happens to have 0 recent plays.
    _FORGOTTEN_MIN_ALL_TIME_PLAYS = 3
    _FORGOTTEN_RECENT_WINDOW_DAYS = 30
    _FORGOTTEN_RECENT_MAX_PLAYS = 1

    # Jump Back In looks at your real listening across the whole play-
    # history log, not just some recent window - nothing in here ever
    # "expires" out of the log itself, so this only ever surfaces less
    # once something genuinely more recent/heavier bumps it, not just
    # because a day passed. JUMP_BACK_IN_LIMIT below is what actually
    # keeps the bar from growing without bound.
    JUMP_BACK_IN_LIMIT = 15
    # A track needs at least this many plays in the window to surface on
    # its own as a singular-track card (as opposed to just being part of
    # an album that's shown as a whole).
    _JUMP_BACK_IN_MIN_TRACK_PLAYS = 3
    # An album counts as "played track-by-track" if at least this large a
    # fraction of its tracks were played in the window (with a floor of
    # 3, so a 2-track single doesn't count as "the whole album" off one
    # play of each song).
    _JUMP_BACK_IN_ALBUM_MIN_FRACTION = 0.6
    _JUMP_BACK_IN_ALBUM_MIN_TRACKS = 3
    # A Made For You mix or a user playlist earns its own Jump Back In
    # card once at least this many qualifying plays (see
    # _maybe_log_play's threshold) came through it specifically within
    # the window - counted by distinct track, the same way an album's
    # own "played track-by-track" check above is, so replaying one song
    # from it a bunch of times doesn't by itself count as "been
    # listening to this mix/playlist a lot."
    _JUMP_BACK_IN_CONTEXT_MIN_TRACKS = 3

    def _build_album_panel(self) -> QWidget:
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        # Pinned albums get their own labeled section above the main
        # library grid, rather than just being reordered to the front of
        # it - both start hidden and only appear once something's
        # actually pinned (see rebuild_pinned_grid()). This section and
        # the main grid both live inside one shared scroll area (built at
        # the bottom of this method) - so pinned albums are the first
        # thing you see, but scroll away naturally along with everything
        # else as you scroll down, rather than staying fixed on screen no
        # matter how far into the library you've scrolled.
        self.pinned_heading = QLabel("Pinned Albums", self)
        self.pinned_heading.setObjectName("PinnedSectionHeading")
        self.pinned_heading.setVisible(False)

        # Shown only while the grid below is filtered to one artist (via
        # Artist view -> click an artist - see filter_library_by_artist).
        # "Clear" returns to the normal, unfiltered library grid. Built up
        # front here; populated per-artist by filter_library_by_artist()
        # and the async fetch callbacks below it. The background itself
        # isn't set here - see _apply_artist_banner_backdrop, which tints
        # it fresh from each artist's own photo every time this is shown.
        self.artist_filter_banner = ArtistHeroBanner(self)
        self.artist_filter_banner.setObjectName("ArtistHeroBanner")
        artist_detail_layout = QVBoxLayout(self.artist_filter_banner)
        artist_detail_layout.setContentsMargins(20, 18, 20, 20)
        artist_detail_layout.setSpacing(10)

        detail_top_row = QHBoxLayout()
        detail_top_row.setSpacing(20)

        self.artist_detail_photo = QLabel(self)
        self.artist_detail_photo.setObjectName("ArtistDetailPhoto")
        self.artist_detail_photo.setFixedSize(ARTIST_DETAIL_PHOTO_SIZE, ARTIST_DETAIL_PHOTO_SIZE)
        self.artist_detail_photo.setScaledContents(True)
        detail_top_row.addWidget(self.artist_detail_photo, alignment=Qt.AlignmentFlag.AlignTop)

        detail_info_col = QVBoxLayout()
        detail_info_col.setSpacing(6)

        detail_name_row = QHBoxLayout()
        self.artist_filter_label = QLabel("", self)
        self.artist_filter_label.setObjectName("ArtistDetailName")
        artist_filter_back_btn = QPushButton("\u2190 Back", self)
        artist_filter_back_btn.setObjectName("ArtistFilterClearButton")
        artist_filter_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        artist_filter_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        artist_filter_back_btn.clicked.connect(self.close_artist_detail_view)
        detail_name_row.addWidget(self.artist_filter_label)
        detail_name_row.addStretch(1)
        # Play everything you have by this artist, in album order or
        # shuffled - see _play_artist_all.
        self.artist_play_all_btn = QPushButton("\u25B6  Play", self)
        self.artist_play_all_btn.setObjectName("ArtistPlayButton")
        self.artist_play_all_btn.setToolTip("Play every song you have by this artist")
        self.artist_play_all_btn.clicked.connect(lambda: self._play_artist_all(shuffle=False))
        self.artist_shuffle_btn = QPushButton("\U0001F500  Shuffle", self)
        self.artist_shuffle_btn.setObjectName("ArtistShuffleButton")
        self.artist_shuffle_btn.setToolTip("Shuffle every song you have by this artist")
        self.artist_shuffle_btn.clicked.connect(lambda: self._play_artist_all(shuffle=True))
        detail_name_row.addWidget(artist_filter_back_btn, alignment=Qt.AlignmentFlag.AlignTop)
        detail_info_col.addLayout(detail_name_row)

        # Genre tags from Last.fm ("indie pop", "rap" ...) as small chips -
        # filled in by _render_artist_tags, hidden until there are some.
        self.artist_tags_row = QWidget(self)
        self.artist_tags_layout = QHBoxLayout(self.artist_tags_row)
        self.artist_tags_layout.setContentsMargins(0, 0, 0, 0)
        self.artist_tags_layout.setSpacing(6)
        self.artist_tags_row.setVisible(False)
        detail_info_col.addWidget(self.artist_tags_row)

        # Public listener/scrobble counts from Last.fm - same kind of
        # numbers Last.fm's own artist pages show, not anything tied to
        # this person's own listening. Hidden until a fetch actually
        # returns something (see _on_artist_info_fetched) rather than
        # showing "—" the whole time it's loading.
        detail_stats_row = QHBoxLayout()
        detail_stats_row.setSpacing(14)
        self.artist_detail_listeners_label = QLabel("", self)
        self.artist_detail_listeners_label.setObjectName("ArtistDetailStat")
        self.artist_detail_scrobbles_label = QLabel("", self)
        self.artist_detail_scrobbles_label.setObjectName("ArtistDetailStat")
        detail_stats_row.addWidget(self.artist_detail_listeners_label)
        detail_stats_row.addWidget(self.artist_detail_scrobbles_label)
        detail_stats_row.addStretch(1)
        detail_info_col.addLayout(detail_stats_row)

        self.artist_detail_bio_label = QLabel("", self)
        self.artist_detail_bio_label.setObjectName("ArtistDetailBio")
        self.artist_detail_bio_label.setWordWrap(True)
        self.artist_detail_bio_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # Shortened to 3 lines until "Read more" is clicked - see
        # _update_bio_collapse.
        self.artist_bio_expanded = False
        detail_info_col.addWidget(self.artist_detail_bio_label)
        self.artist_bio_toggle_btn = QPushButton("Read more", self)
        self.artist_bio_toggle_btn.setObjectName("ArtistBioToggle")
        self.artist_bio_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.artist_bio_toggle_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.artist_bio_toggle_btn.clicked.connect(self._toggle_artist_bio)
        self.artist_bio_toggle_btn.setVisible(False)
        # The bio wraps differently at a new width - recheck "Read more".
        self.artist_filter_banner.resized.connect(lambda: QTimer.singleShot(0, self._update_bio_collapse))
        detail_info_col.addWidget(self.artist_bio_toggle_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        detail_info_col.addStretch(1)
        # Own row under the bio, so the name row stays narrow enough for
        # smaller windows.
        play_row = QHBoxLayout()
        play_row.setContentsMargins(0, 6, 0, 0)
        play_row.setSpacing(8)
        for btn in (self.artist_play_all_btn, self.artist_shuffle_btn):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            play_row.addWidget(btn)
        play_row.addStretch(1)
        detail_info_col.addLayout(play_row)

        detail_top_row.addLayout(detail_info_col, stretch=1)

        # "Your Stats" - this person's own listening with this specific
        # artist (see get_artist_stats), not anything from Last.fm. Sits
        # on a slightly darkened overlay of its own so it stays readable
        # regardless of what color _apply_artist_banner_backdrop happens
        # to tint the banner itself. Hidden whenever there's nothing to
        # show yet (an artist with zero logged plays) - see
        # _refresh_artist_your_stats.
        self.artist_detail_stats_card = QWidget(self)
        self.artist_detail_stats_card.setObjectName("ArtistYourStatsCard")
        self.artist_detail_stats_card.setFixedWidth(168)
        stats_card_layout = QVBoxLayout(self.artist_detail_stats_card)
        stats_card_layout.setContentsMargins(14, 12, 14, 12)
        stats_card_layout.setSpacing(2)

        stats_card_heading = QLabel("YOUR STATS", self.artist_detail_stats_card)
        stats_card_heading.setObjectName("ArtistYourStatsHeading")
        stats_card_layout.addWidget(stats_card_heading)
        stats_card_layout.addSpacing(4)

        self.artist_detail_plays_value = RollingStatLabel(self.artist_detail_stats_card, object_name="ArtistYourStatsValue")
        self.artist_detail_plays_caption = QLabel("Plays", self.artist_detail_stats_card)
        self.artist_detail_plays_caption.setObjectName("ArtistYourStatsCaption")
        stats_card_layout.addWidget(self.artist_detail_plays_value)
        stats_card_layout.addWidget(self.artist_detail_plays_caption)

        stats_divider = QFrame(self.artist_detail_stats_card)
        stats_divider.setFrameShape(QFrame.Shape.HLine)
        stats_divider.setStyleSheet("background-color: rgba(255,255,255,0.1); border: none; max-height: 1px; margin: 6px 0px;")
        stats_card_layout.addWidget(stats_divider)

        self.artist_detail_time_value = RollingDurationLabel(self.artist_detail_stats_card, object_name="ArtistYourStatsValue")
        self.artist_detail_time_caption = QLabel("Time listened", self.artist_detail_stats_card)
        self.artist_detail_time_caption.setObjectName("ArtistYourStatsCaption")
        stats_card_layout.addWidget(self.artist_detail_time_value)
        stats_card_layout.addWidget(self.artist_detail_time_caption)

        self.artist_detail_since_label = QLabel("", self.artist_detail_stats_card)
        self.artist_detail_since_label.setObjectName("ArtistYourStatsSince")
        self.artist_detail_since_label.setWordWrap(True)
        stats_card_layout.addSpacing(6)
        stats_card_layout.addWidget(self.artist_detail_since_label)

        # "Your #3 artist" and your most-played song by them.
        self.artist_detail_rank_label = QLabel("", self.artist_detail_stats_card)
        self.artist_detail_rank_label.setObjectName("ArtistYourStatsRank")
        self.artist_detail_rank_label.setWordWrap(True)
        stats_card_layout.addWidget(self.artist_detail_rank_label)
        self.artist_detail_top_song_label = QLabel("", self.artist_detail_stats_card)
        self.artist_detail_top_song_label.setObjectName("ArtistYourStatsSince")
        self.artist_detail_top_song_label.setWordWrap(True)
        stats_card_layout.addWidget(self.artist_detail_top_song_label)

        # Plays per month, last 12 months.
        stats_card_layout.addSpacing(6)
        self.artist_detail_months_caption = QLabel("LAST 12 MONTHS", self.artist_detail_stats_card)
        self.artist_detail_months_caption.setObjectName("ArtistYourStatsHeading")
        stats_card_layout.addWidget(self.artist_detail_months_caption)
        self.artist_detail_monthly_bars = MonthlyBarsWidget(self.artist_detail_stats_card)
        stats_card_layout.addWidget(self.artist_detail_monthly_bars)

        self.artist_detail_stats_card.setVisible(False)
        detail_top_row.addWidget(self.artist_detail_stats_card, alignment=Qt.AlignmentFlag.AlignTop)

        artist_detail_layout.addLayout(detail_top_row)
        self.artist_filter_banner.setVisible(False)

        self.pinned_grid = AutoHeightIconGrid(self, max_rows=2)
        self.pinned_grid.setObjectName("AlbumGrid")  # same look as the main grid
        self.pinned_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.pinned_grid.setGridSize(GRID_SIZE)
        self.pinned_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.pinned_grid.setMovement(QListWidget.Movement.Static)
        self.pinned_grid.setSpacing(12)
        self.pinned_grid.setWordWrap(False)
        self.pinned_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        # Capped at 2 rows (max_rows above) - pinning enough albums to
        # exceed that scrolls *within* this strip via the wheelEvent it
        # already inherits, same hidden-but-functional scrollbar approach
        # used throughout this file, rather than this section growing
        # forever.
        self.pinned_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pinned_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pinned_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pinned_grid.setVisible(False)

        # AutoHeightIconGrid, not a self-scrolling grid - the shared
        # scroll area below is what actually scrolls now, so this just
        # needs to accurately report however tall its real content is
        # (see AutoHeightIconGrid for the startup-timing fix that makes
        # that reliable even before the window's ever been shown).
        self.album_grid = AutoHeightIconGrid(self)
        self.album_grid.setObjectName("AlbumGrid")
        self.album_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.album_grid.setGridSize(GRID_SIZE)
        self.album_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.album_grid.setMovement(QListWidget.Movement.Static)
        self.album_grid.setSpacing(12)
        self.album_grid.setWordWrap(False)
        self.album_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.album_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.album_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.album_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        
        self.status_label = QLabel("", self)
        self.status_label.setObjectName("StatusLabel")
        self.status_label.setVisible(False)
        # The old always-on status banner is gone (it was noisy). Code all
        # over the app still does status_label.setText(...) then
        # .setVisible(True) for messages worth seeing - that second call now
        # pops the text up as a short toast instead. setText alone stays
        # silent, which keeps routine updates (e.g. "Casting: <song>") quiet.
        self.toast = ToastLabel(self)
        self.status_label.setVisible = (
            lambda visible=True, *args, **kwargs: self.show_toast(self.status_label.text()) if visible else None
        )

        # Unlike status_label above, this one is meant to be seen - it's the
        # only visible feedback while a (re)scan is running, since a full
        # library scan can take a couple of seconds with no other UI change
        # to show for it.
        self.scan_progress_bar = QProgressBar(self)
        self.scan_progress_bar.setObjectName("LibraryScanProgress")
        self.scan_progress_bar.setTextVisible(True)
        self.scan_progress_bar.setFixedHeight(18)
        self.scan_progress_bar.setVisible(False)

        # Shown only alongside artist_filter_banner above, in the same
        # artist-filtered mode - the artist detail panel's "Top Songs"
        # list (see filter_library_by_artist/_render_artist_top_songs).
        # Only ever contains tracks that are both one of this artist's
        # Last.fm top tracks by global scrobble count AND actually in
        # this person's own library - Last.fm's ranking has no idea what
        # anyone actually owns, and a row that can't be clicked to play
        # anything doesn't belong in a local player the way it might on a
        # streaming service's artist page.
        self.artist_top_songs_section = QWidget(self)
        top_songs_layout = QVBoxLayout(self.artist_top_songs_section)
        top_songs_layout.setContentsMargins(2, 20, 2, 4)
        top_songs_layout.setSpacing(6)
        top_songs_header_row = QHBoxLayout()
        top_songs_heading = QLabel("Top Songs", self)
        top_songs_heading.setObjectName("PinnedSectionHeading")
        top_songs_header_row.addWidget(top_songs_heading)
        top_songs_header_row.addStretch(1)
        # Toggles whether clicking a row plays it as part of a loopable
        # "Top 10" mix, or jumps into that track's real album like any
        # other track card would - see _toggle_artist_top_songs_play_mode/
        # _render_artist_top_songs. Persisted so the choice sticks across
        # launches rather than resetting to the default every time.
        self.artist_top_songs_mode_btn = QPushButton(self)
        self.artist_top_songs_mode_btn.setObjectName("TopSongsModeButton")
        self.artist_top_songs_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.artist_top_songs_mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.artist_top_songs_mode_btn.clicked.connect(self._toggle_artist_top_songs_play_mode)
        top_songs_header_row.addWidget(self.artist_top_songs_mode_btn)
        top_songs_layout.addLayout(top_songs_header_row)
        self._update_artist_top_songs_mode_button()
        self.artist_top_songs_rows_layout = QVBoxLayout()
        self.artist_top_songs_rows_layout.setSpacing(0)
        top_songs_layout.addLayout(self.artist_top_songs_rows_layout)
        # A floating sibling of the row widgets above, not part of the
        # layout itself - see TopSongsHighlightOverlay for why.
        self.artist_top_songs_highlight = TopSongsHighlightOverlay(self.artist_top_songs_section)
        self.artist_top_songs_section.setVisible(False)

        # Everything on an artist page below the album grid lives in one
        # box, so it can all be hidden in one go when leaving the page.
        self.artist_extras = QWidget(self)
        extras_layout = QVBoxLayout(self.artist_extras)
        extras_layout.setContentsMargins(0, 0, 0, 0)
        extras_layout.setSpacing(0)

        # Popular albums (on Last.fm) that aren't in this library.
        self.artist_missing_albums_label = QLabel("", self)
        self.artist_missing_albums_label.setObjectName("ArtistMissingAlbums")
        self.artist_missing_albums_label.setWordWrap(True)
        self.artist_missing_albums_label.setVisible(False)
        extras_layout.addWidget(self.artist_missing_albums_label)

        # Top Songs (what fans play) and Your Most Played (what you play),
        # side by side.
        songs_row = QWidget(self)
        songs_row_layout = QHBoxLayout(songs_row)
        songs_row_layout.setContentsMargins(0, 0, 0, 0)
        songs_row_layout.setSpacing(28)
        songs_row_layout.addWidget(self.artist_top_songs_section, 1, Qt.AlignmentFlag.AlignTop)
        self.artist_your_songs_section = QWidget(self)
        your_songs_layout = QVBoxLayout(self.artist_your_songs_section)
        your_songs_layout.setContentsMargins(2, 20, 2, 4)
        your_songs_layout.setSpacing(6)
        your_songs_heading_row = QHBoxLayout()
        your_songs_heading = QLabel("Your Most Played", self)
        your_songs_heading.setObjectName("PinnedSectionHeading")
        your_songs_heading_row.addWidget(your_songs_heading)
        your_songs_heading_row.addStretch(1)
        your_songs_layout.addLayout(your_songs_heading_row)
        self.artist_your_songs_rows_layout = QVBoxLayout()
        self.artist_your_songs_rows_layout.setSpacing(0)
        your_songs_layout.addLayout(self.artist_your_songs_rows_layout)
        self.artist_your_songs_section.setVisible(False)
        songs_row_layout.addWidget(self.artist_your_songs_section, 1, Qt.AlignmentFlag.AlignTop)
        extras_layout.addWidget(songs_row)

        # "Fans also like" - similar artists from Last.fm, the ones in
        # this library first (and clickable). See _render_similar_artists.
        self.artist_similar_section = QWidget(self)
        similar_layout = QVBoxLayout(self.artist_similar_section)
        similar_layout.setContentsMargins(2, 22, 2, 4)
        similar_layout.setSpacing(4)
        similar_heading = QLabel("Fans Also Like", self)
        similar_heading.setObjectName("PinnedSectionHeading")
        similar_layout.addWidget(similar_heading)
        self.artist_similar_grid = AutoHeightIconGrid(self, max_rows=2)
        self.artist_similar_grid.setObjectName("AlbumGrid")
        self.artist_similar_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.artist_similar_grid.setGridSize(QSize(104, 120))
        self.artist_similar_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.artist_similar_grid.setMovement(QListWidget.Movement.Static)
        self.artist_similar_grid.setSpacing(4)
        self.artist_similar_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.artist_similar_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.artist_similar_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.artist_similar_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        similar_layout.addWidget(self.artist_similar_grid)
        self.artist_similar_section.setVisible(False)
        extras_layout.addWidget(self.artist_similar_section)
        self.artist_extras.setVisible(False)

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.addWidget(self.artist_filter_banner)
        scroll_layout.addWidget(self.pinned_heading)
        scroll_layout.addWidget(self.pinned_grid)
        scroll_layout.addWidget(self.status_label)
        scroll_layout.addWidget(self.scan_progress_bar)
        # Sort button for the album grid (hidden during a search or on an artist page).
        self.library_sort_mode = self.settings.value("library_sort_mode", "artist")
        if self.library_sort_mode not in self.LIBRARY_SORT_MODES:
            self.library_sort_mode = "artist"
        self.library_sort_row = QWidget()
        sort_row_layout = QHBoxLayout(self.library_sort_row)
        sort_row_layout.setContentsMargins(0, 0, 4, 4)
        sort_row_layout.addStretch(1)
        self.library_sort_btn = QPushButton("", self.library_sort_row)
        self.library_sort_btn.setObjectName("PlaylistSortButton")  # same look as the Playlists page's
        self.library_sort_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.library_sort_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.library_sort_btn.clicked.connect(self.show_library_sort_menu)
        sort_row_layout.addWidget(self.library_sort_btn)
        self._update_library_sort_button_text()
        scroll_layout.addWidget(self.library_sort_row)
        scroll_layout.addWidget(self.album_grid)
        scroll_layout.addWidget(self.artist_extras)
        # Claims any leftover vertical space itself, rather than leaving
        # it split above/below the content - setWidgetResizable(True)
        # below stretches scroll_content to fill the whole viewport even
        # when there's not enough here to need scrolling (e.g. an artist
        # filter with only a handful of albums), and without something
        # here to absorb that extra space, everything above gets pushed
        # down and away from the top instead of staying anchored there.
        # Never actually visible itself once there's enough content to
        # fill/overflow the viewport (the normal, unfiltered library case).
        scroll_layout.addStretch(1)

        scroll_area = ControlledScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(scroll_content)
        self.library_scroll_area = scroll_area

        left_layout.addWidget(scroll_area)
        return left_widget

    def _build_track_panel(self) -> QWidget:
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        
        self.album_heading = TwoLineHeadingLabel("Select an album", self)
        self.album_heading.setObjectName("AlbumHeading")
        
        self.song_list_widget = NowPlayingListWidget(self)
        self.song_list_widget.setObjectName("SongListWidget")
        # Ctrl/Shift-click to select several tracks at once, so the bulk
        # "Play Next"/"Add to Queue"/"Add to Playlist" actions in
        # _show_song_list_context_menu below have more than one row to act
        # on. A plain click still just selects (and, via
        # handle_song_list_item_clicked, opens Showcase if it happens to
        # land on the now-playing row) - only a double-click plays a
        # track, so turning this on doesn't change what a normal click
        # does.
        self.song_list_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.song_list_widget.itemClicked.connect(self.handle_song_list_item_clicked)
        self.song_list_widget.itemDoubleClicked.connect(self.play_item)
        self.song_list_widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.song_list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.song_list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.song_list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.song_list_widget.customContextMenuRequested.connect(self._show_song_list_context_menu)
        # Pinned to a known pixel size (keeping whatever font family was
        # already inherited) so the now-playing grow/shrink animation has
        # a fixed, known baseline to animate from instead of guessing at
        # an inherited default.
        list_font = self.song_list_widget.font()
        list_font.setPixelSize(NowPlayingListWidget.BASE_PIXEL_SIZE)
        self.song_list_widget.setFont(list_font)
        
        right_layout.addWidget(self.album_heading)
        right_layout.addWidget(self.song_list_widget)
        return right_widget

    def _build_showcase_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("ShowcasePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        top_row = QHBoxLayout()
        self.showcase_back_btn = QPushButton("\u2190  Library", page)
        self.showcase_back_btn.setObjectName("ShowcaseBackButton")
        self.showcase_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.showcase_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.showcase_back_btn.clicked.connect(self.close_current_view)
        top_row.addWidget(self.showcase_back_btn)
        top_row.addStretch(1)
        layout.addLayout(top_row)

        body = QHBoxLayout()
        body.setContentsMargins(30, 0, 30, 0)
        body.setSpacing(40)
        body.addStretch(1)

        self.showcase_art = QLabel(page)
        self.showcase_art.setFixedSize(340, 340)
        self.showcase_art.setObjectName("ShowcaseArt")
        self.showcase_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.showcase_art)

        text_col = QVBoxLayout()
        text_col.setSpacing(8)
        text_col.addStretch(1)

        self.showcase_artist_lbl = QLabel("", page)
        self.showcase_artist_lbl.setObjectName("ShowcaseArtist")

        self.showcase_title_lbl = QLabel("", page)
        self.showcase_title_lbl.setObjectName("ShowcaseTitle")
        self.showcase_title_lbl.setWordWrap(True)

        text_col.addWidget(self.showcase_artist_lbl)
        text_col.addWidget(self.showcase_title_lbl)
        text_col.addStretch(1)

        body.addLayout(text_col, stretch=1)
        body.addStretch(1)
        layout.addLayout(body, stretch=1)

        return page

    def _build_lyrics_view(self) -> QWidget:
        page = QWidget()
        page.setObjectName("LyricsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        top_row = QHBoxLayout()
        self.lyrics_back_btn = QPushButton("\u2190  Library", page)
        self.lyrics_back_btn.setObjectName("ShowcaseBackButton")
        self.lyrics_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lyrics_back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lyrics_back_btn.clicked.connect(self.close_current_view)
        top_row.addWidget(self.lyrics_back_btn)
        top_row.addStretch(1)
        layout.addLayout(top_row)

        body = QHBoxLayout()
        body.setContentsMargins(30, 0, 30, 0)
        body.setSpacing(50)

        left_col = QVBoxLayout()
        left_col.setSpacing(0)
        left_col.addStretch(1)
        
        self.lyrics_art = QLabel(page)
        self.lyrics_art.setFixedSize(340, 340)
        self.lyrics_art.setObjectName("ShowcaseArt")
        self.lyrics_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lyrics_art, alignment=Qt.AlignmentFlag.AlignCenter)
        
        left_col.addSpacing(20)
        
        self.lyrics_title_lbl = QLabel("", page)
        self.lyrics_title_lbl.setStyleSheet("font-size: 26px; font-weight: 800; color: #FFFFFF;")
        self.lyrics_title_lbl.setWordWrap(True)
        self.lyrics_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lyrics_title_lbl)
        
        left_col.addSpacing(6)
        
        self.lyrics_artist_lbl = QLabel("", page)
        self.lyrics_artist_lbl.setStyleSheet("font-size: 14px; font-weight: 500; color: rgba(255,255,255,0.6);")
        self.lyrics_artist_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lyrics_artist_lbl)
        left_col.addStretch(1)
        
        body.addLayout(left_col, stretch=2)

        self.lyrics_box = LyricsListWidget(page)
        self.lyrics_box.setObjectName("LyricsBox")
        self.lyrics_box.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.lyrics_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lyrics_box.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.lyrics_box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lyrics_box.setWordWrap(True)
        self.lyrics_box.setStyleSheet("""
            QListWidget#LyricsBox {
                background: transparent;
                border: none;
            }
            QListWidget#LyricsBox::item {
                background: transparent;
                border: none;
                margin-bottom: 12px;
            }
        """)
        
        body.addWidget(self.lyrics_box, stretch=3, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(body, stretch=1)
        self.lyrics_box.set_top_overhead(self.lyrics_back_btn.sizeHint().height() + layout.spacing())
        return page

    def _build_transport_panel(self) -> QWidget:
        bottom_panel = QWidget()
        bottom_panel.setObjectName("BottomPanel")
        bottom_layout = QVBoxLayout(bottom_panel)
        bottom_layout.setContentsMargins(20, 14, 20, 14)
        bottom_layout.setSpacing(8)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, -2)
        shadow.setColor(QColor(0, 0, 0, 110))
        bottom_panel.setGraphicsEffect(shadow)

        timeline_layout = QHBoxLayout()
        self.time_elapsed_lbl = QLabel("0:00", self)
        self.time_elapsed_lbl.setObjectName("TimeLabel")
        self.time_elapsed_lbl.setFixedWidth(40)
        self.time_elapsed_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        
        self.timeline_slider = JumpSeekSlider(Qt.Orientation.Horizontal, self)
        self.timeline_slider.setObjectName("TimelineSlider")
        self.timeline_slider.setRange(0, 0)
        self.timeline_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.timeline_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        
        self.timeline_slider.sliderPressed.connect(self.on_timeline_pressed)
        self.timeline_slider.sliderReleased.connect(self.on_timeline_released)
        self.timeline_slider.sliderMoved.connect(self.on_timeline_moved)
        
        self.time_total_lbl = QLabel("0:00", self)
        self.time_total_lbl.setObjectName("TimeLabel")
        self.time_total_lbl.setFixedWidth(40)
        
        timeline_layout.addWidget(self.time_elapsed_lbl)
        timeline_layout.addWidget(self.timeline_slider)
        timeline_layout.addWidget(self.time_total_lbl)
        bottom_layout.addLayout(timeline_layout)

        controls_row_layout = QHBoxLayout()
        controls_row_layout.setContentsMargins(0, 0, 0, 0)

        now_playing_layout = QHBoxLayout()
        now_playing_layout.setSpacing(12)

        self.now_playing_art = QLabel(self)
        self.now_playing_art.setFixedSize(60, 60) 
        self.now_playing_art.setObjectName("NowPlayingArt")
        
        text_stack_layout = QVBoxLayout()
        text_stack_layout.setContentsMargins(0, 2, 0, 2)
        text_stack_layout.setSpacing(2)

        self.now_playing_label = QLabel("Nothing playing", self)
        self.now_playing_label.setObjectName("NowPlayingLabel")
        
        self.now_playing_artist_label = QLabel("", self)
        self.now_playing_artist_label.setObjectName("NowPlayingArtistLabel")
        
        text_stack_layout.addWidget(self.now_playing_label)
        text_stack_layout.addWidget(self.now_playing_artist_label)

        now_playing_layout.addWidget(self.now_playing_art)
        now_playing_layout.addLayout(text_stack_layout)

        # Love/unlove the playing song on Last.fm (only shown when logged in).
        self.love_btn = QPushButton("\u2661", self)
        self.love_btn.setObjectName("LoveButton")
        self.love_btn.setFixedSize(32, 32)
        self.love_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.love_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.love_btn.setStyleSheet(
            "QPushButton#LoveButton { background: transparent; border: none; font-size: 20px;"
            " color: rgba(255,255,255,0.55); padding: 0px; }"
            "QPushButton#LoveButton:hover { color: #FFFFFF; }"
            "QPushButton#LoveButton[loved=\"1\"] { color: #FF4D6D; }"
        )
        self.love_btn.clicked.connect(self.toggle_love_current_track)
        self.love_btn.setVisible(False)
        now_playing_layout.addWidget(self.love_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        now_playing_layout.addStretch(1)  # keeps the heart right next to the song name
        controls_row_layout.addLayout(now_playing_layout, stretch=3)
        
        controls_row_layout.addStretch(1)

        media_buttons_layout = QHBoxLayout()
        media_buttons_layout.setSpacing(10)
        media_buttons_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.prev_btn = QPushButton("\u23ee", self) 
        self.prev_btn.setObjectName("PrevButton")
        self.prev_btn.setFixedSize(40, 40)
        self.prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_btn.clicked.connect(self.play_previous)
        media_buttons_layout.addWidget(self.prev_btn)

        self.play_btn = MorphingPlayPauseButton(self) 
        self.play_btn.setObjectName("PlayButton")
        self.play_btn.setFixedSize(46, 46) 
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_btn.clicked.connect(self.toggle_play)
        media_buttons_layout.addWidget(self.play_btn)

        self.next_btn = QPushButton("\u23ed", self) 
        self.next_btn.setObjectName("NextButton")
        self.next_btn.setFixedSize(40, 40)
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_btn.clicked.connect(self.play_next)
        media_buttons_layout.addWidget(self.next_btn)

        controls_row_layout.addLayout(media_buttons_layout)
        
        controls_row_layout.addStretch(1)

        volume_container = QWidget()
        volume_layout = QHBoxLayout(volume_container)
        volume_layout.setContentsMargins(0, 0, 0, 0)
        volume_layout.setSpacing(6)
        volume_layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Sleep timer countdown - only shown while one is running; click to cancel.
        self.sleep_timer_btn = QPushButton("", self)
        self.sleep_timer_btn.setObjectName("SleepTimerButton")
        self.sleep_timer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sleep_timer_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sleep_timer_btn.setToolTip("Sleep timer - click to cancel")
        self.sleep_timer_btn.setStyleSheet(
            "QPushButton#SleepTimerButton { background: rgba(255,255,255,0.08); border: none;"
            " border-radius: 12px; padding: 4px 10px; font-size: 12px; font-weight: 600; color: #FFFFFF; }"
            "QPushButton#SleepTimerButton:hover { background: rgba(255,255,255,0.16); }"
        )
        self.sleep_timer_btn.clicked.connect(self._cancel_sleep_timer_from_button)
        self.sleep_timer_btn.setVisible(False)
        volume_layout.addWidget(self.sleep_timer_btn)

        self.loop_btn = MorphingLoopButton(self)
        self.loop_btn.setObjectName("LoopButton")
        self.loop_btn.setFixedSize(36, 36)
        self.loop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.loop_btn.clicked.connect(self.cycle_playback_mode)
        volume_layout.addWidget(self.loop_btn)

        self._lyrics_icon_inactive = self._build_mic_icon(QColor(255, 255, 255, 140))
        self._lyrics_icon_active = self._build_mic_icon(QColor(255, 255, 255, 255))

        self.lyrics_btn = QPushButton("", self)
        self.lyrics_btn.setObjectName("LyricsButton")
        self.lyrics_btn.setFixedSize(36, 36)
        self.lyrics_btn.setIcon(self._lyrics_icon_inactive)
        self.lyrics_btn.setIconSize(QSize(17, 17))
        self.lyrics_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lyrics_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lyrics_btn.clicked.connect(self.toggle_lyrics_view)
        self.lyrics_btn.setProperty("active", "0")
        volume_layout.addWidget(self.lyrics_btn)

        # Lights up (via the "active" property, same mechanism as
        # LyricsButton above) whenever the manual play queue has anything
        # waiting in it - see _refresh_queue_panel(). Toggles the Queue
        # detail view, same "drop into it, back button returns" pattern
        # Showcase/Lyrics use.
        self.queue_btn = QPushButton("\u2630", self)
        self.queue_btn.setObjectName("QueueButton")
        self.queue_btn.setFixedSize(36, 36)
        self.queue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.queue_btn.clicked.connect(self.toggle_queue_view)
        self.queue_btn.setProperty("active", "0")
        self.queue_btn.setToolTip("View Queue")
        volume_layout.addWidget(self.queue_btn)

        volume_layout.addSpacing(8)
        
        self.volume_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.volume_slider.setObjectName("VolumeSlider")
        self._volume_slider_style = ClickAnywhereSliderStyle(self.volume_slider.style())
        self.volume_slider.setStyle(self._volume_slider_style)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(self.initial_volume_pct)
        self.volume_slider.setFixedWidth(100)
        self.volume_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume_slider.valueChanged.connect(self.change_volume)

        self.volume_label = QLabel(f"Vol: {self.initial_volume_pct}%", self)
        self.volume_label.setObjectName("VolumeLabel")
        # Fix the width to fit the widest possible value ("Vol: 100%") so the
        # label doesn't grow/shrink as the digit count changes (e.g. 9% vs
        # 15% vs 100%) - that reflow was what made the slider next to it
        # appear to jitter/move while dragging.
        self.volume_label.setFixedWidth(self.volume_label.fontMetrics().horizontalAdvance("Vol: 100%") + 4)

        # Dims slightly at rest and brightens to full opacity (plus bold
        # text) while the slider is actively being adjusted - see
        # _set_volume_label_adjusting(), wired to sliderPressed/Released
        # below. Animated via a per-widget stylesheet (alpha channel of the
        # text color) rather than a QGraphicsOpacityEffect - this label's
        # text also changes constantly while dragging (change_volume() calls
        # setText() on every tick), and combining that with an active
        # opacity-compositing effect made the label flicker out entirely
        # mid-drag instead of fading smoothly.
        self._volume_label_alpha = 0.7
        self._volume_label_fade_anim: Optional[QVariantAnimation] = None

        self.volume_slider.sliderPressed.connect(lambda: self._set_volume_label_adjusting(True))
        self.volume_slider.sliderReleased.connect(lambda: self._set_volume_label_adjusting(False))
        
        volume_layout.addWidget(self.volume_slider)
        volume_layout.addWidget(self.volume_label)

        self.size_grip = ManualSizeGrip(self)
        volume_layout.addWidget(self.size_grip)

        controls_row_layout.addWidget(volume_container, stretch=3, alignment=Qt.AlignmentFlag.AlignRight)
        bottom_layout.addLayout(controls_row_layout)

        return bottom_panel

    def get_track_title(self, path: str) -> str:
        # Prefers the real embedded title tag (e.g. from Picard) over the
        # filename - a tag with a properly clean title is exactly what
        # was missing before, when everything was derived from the
        # filename regardless of what the file was actually tagged with.
        # Falls back to the filename for tracks with no title tag at all.
        return self.track_titles.get(path) or clean_track_name(os.path.basename(path))

    def _start_playing_browsed_album(self):
        # Every place playback kicks off from whatever's currently being
        # browsed used to repeat these same two lines independently, which
        # meant the "now playing" outline had no single place to hook into
        # and could silently drift out of sync with active_playing_album_key.
        # Centralized here instead.
        self.active_playing_tracks = list(self.browsing_tracks)
        self.active_playing_album_key = self.browsing_album_key
        self._refresh_now_playing_outlines()

    # ---------------------------------------------------------- Card grid --
    def _add_card(self, key: str, mode: str, title: str, artist: str, pixmap: QPixmap,
                   track_path: Optional[str] = None, target_grid: Optional[QListWidget] = None,
                   card_size: QSize = CARD_SIZE, is_mix: bool = False):
        target_grid = target_grid if target_grid is not None else self.album_grid

        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setSizeHint(card_size)
        target_grid.addItem(item)

        card = AlbumCardWidget(pixmap, title, simplify_multi_artist_credit(artist), card_size=card_size, is_mix=is_mix)
        card.mode = mode
        card.album_key = key
        card.track_path = track_path
        card.clicked.connect(lambda c=card: self.handle_card_clicked(c))
        card.doubleClicked.connect(lambda c=card: self.handle_card_double_clicked(c))
        card.rightClicked.connect(lambda c=card: self.show_album_card_context_menu(c))
        target_grid.setItemWidget(item, card)

        if mode == "album":
            card.set_pinned(key in self.pinned_album_keys)
            if key == self.browsing_album_key:
                self.set_selected_card(card)
            # Covers every grid an album card can land in - Library,
            # Pinned, and every Home shelf - so a freshly (re)built card
            # picks up the outline immediately without needing a separate
            # pass afterward. "track" mode cards (individual songs, even
            # ones from this same album) are never touched here.
            #
            # Also registers into _now_playing_card_widgets - the list
            # _refresh_now_playing_outlines()'s own clearing loop walks
            # through whenever playback moves on. Without this, a card
            # marked playing here (rather than by that method's own grid
            # scan) was invisible to that bookkeeping: if this exact grid
            # got rebuilt again later without an intervening force=True
            # refresh, the fresh replacement card would keep its "now
            # playing" outline forever, stuck alongside whatever new
            # card correctly lit up next - the "two outlines at once"
            # bug.
            if key == self.active_playing_album_key:
                card.set_accent(self._current_accent)
                card.set_now_playing(True)
                self._now_playing_card_widgets.append(card)

        return card

    def rebuild_album_grid(self):
        self.rebuild_pinned_grid()

        self.album_grid.clear()
        self._clear_card_selection()
        self.grid_mode = "album"
        self.artist_filter_name = None
        self.artist_filter_banner.setVisible(False)
        self.artist_top_songs_section.setVisible(False)
        self.artist_extras.setVisible(False)
        # Pinned albums also get a shortcut copy in their own section
        # above (see rebuild_pinned_grid) - but stay right here too, in
        # their normal alphabetical spot, rather than being pulled out of
        # the library entirely. Both copies pick up the star badge
        # automatically via _add_card's set_pinned() call below.
        self.library_sort_row.setVisible(bool(self.sorted_album_keys))
        for key in self._library_display_order():
            meta = self.album_display_meta[key]
            self._add_card(key, "album", meta["title"], meta["artist"], meta["pixmap"])
        self.album_grid.update_height()
        self._refresh_now_playing_outlines(force=True)

    def _library_display_order(self) -> list:
        # The Library grid's album order for the chosen sort. sorted_album_keys
        # (artist, year, title) is the base order and the tie-breaker.
        keys = list(self.sorted_album_keys)
        meta = self.album_display_meta
        mode = self.library_sort_mode
        if mode == "title":
            keys.sort(key=lambda k: meta[k]["title"].lower())
        elif mode == "year_new":
            keys.sort(key=lambda k: -meta[k].get("year", 9999) if meta[k].get("year", 9999) != 9999 else 1)  # unknown years last
        elif mode == "year_old":
            keys.sort(key=lambda k: meta[k].get("year", 9999))
        elif mode == "added":
            keys.sort(key=lambda k: -(meta[k].get("added_ts") or 0))
        elif mode == "played":
            counts = self.get_album_play_counts()
            keys.sort(key=lambda k: -counts.get(k, 0))
        return keys

    def show_library_sort_menu(self):
        menu = QMenu(self)
        group = QActionGroup(menu)
        group.setExclusive(True)
        for mode in self.LIBRARY_SORT_MODES:
            action = QAction(self.LIBRARY_SORT_LABELS[mode], menu, checkable=True)
            action.setChecked(mode == self.library_sort_mode)
            action.triggered.connect(lambda checked=False, m=mode: self.set_library_sort_mode(m))
            group.addAction(action)
            menu.addAction(action)
        menu.exec(self.library_sort_btn.mapToGlobal(QPoint(0, self.library_sort_btn.height())))

    def set_library_sort_mode(self, mode: str):
        if mode not in self.LIBRARY_SORT_MODES or mode == self.library_sort_mode:
            return
        self.library_sort_mode = mode
        self.settings.setValue("library_sort_mode", mode)
        self._update_library_sort_button_text()
        if self.grid_mode == "album":
            self.rebuild_album_grid()

    def _update_library_sort_button_text(self):
        self.library_sort_btn.setText(f"\u2195  {self.LIBRARY_SORT_LABELS[self.library_sort_mode]}")

    def rebuild_pinned_grid(self):
        self.pinned_grid.clear()
        self._clear_card_selection()
        pinned_keys = [k for k in self.pinned_album_keys if k in self.album_display_meta]
        has_pinned = bool(pinned_keys)
        self.pinned_heading.setVisible(has_pinned)
        self.pinned_grid.setVisible(has_pinned)
        for key in pinned_keys:
            meta = self.album_display_meta[key]
            self._add_card(key, "album", meta["title"], meta["artist"], meta["pixmap"], target_grid=self.pinned_grid)
        self.pinned_grid.update_height()
        self._refresh_now_playing_outlines(force=True)

    def show_album_card_context_menu(self, card: AlbumCardWidget):
        # Playlist tiles on their own Playlists grid are wired straight
        # to show_playlist_card_context_menu and never reach here at all
        # (see rebuild_playlist_grid) - but a playlist card can also show
        # up somewhere else entirely now (Jump Back In - see
        # get_jump_back_in_entries), built through the ordinary _add_card
        # path that wires every card's right-click to this generic
        # handler. That function only ever needed card.mode/album_key to
        # begin with, so it works unchanged for a playlist card found
        # here too - just delegate to it rather than duplicating Rename/
        # Set Cover/Delete/View Tracks a second time.
        if card.mode == "playlist":
            self.show_playlist_card_context_menu(card)
            return
        if card.mode == "album" and card.album_key and card.album_key.startswith(self.MIX_KEY_PREFIX):
            # A Home mix: not pinnable, but it can be queued or kept as a playlist.
            menu = QMenu(self)
            menu.addAction("Save as Playlist...").triggered.connect(
                lambda checked=False, k=card.album_key: self.save_mix_as_playlist(k))
            menu.addSeparator()
            self._add_queue_and_playlist_actions(menu, self.album_tracks.get(card.album_key, []))
            menu.exec(QCursor.pos())
            return
        if card.mode == "album":
            if not card.album_key:
                return
            is_pinned = card.album_key in self.pinned_album_keys
            menu = QMenu(self)
            action = QAction("Unpin" if is_pinned else "Pin to top", self)
            action.triggered.connect(lambda checked=False, key=card.album_key: self.toggle_album_pin(key))
            menu.addAction(action)
            menu.addSeparator()
            self._add_queue_and_playlist_actions(menu, self.album_tracks.get(card.album_key, []))
            menu.exec(QCursor.pos())
        elif card.mode == "track" and card.track_path:
            # A single-track card (a Home shelf single, a Jump Back In
            # track, or a search result) - no Pin option (that's an
            # album-level concept), just the same queue/playlist actions
            # for this one track.
            menu = QMenu(self)
            self._add_queue_and_playlist_actions(menu, [card.track_path])
            menu.exec(QCursor.pos())

    def _add_queue_and_playlist_actions(self, menu: QMenu, track_paths: list):
        # Shared by every place a person can right-click one or more
        # tracks (album cards, single-track cards, playlist cards, and
        # song_list_widget rows) - "Play Next"/"Add to Queue" for the
        # session-only play queue, plus an "Add to Playlist" submenu
        # listing every saved playlist and a "New Playlist..." shortcut
        # that creates one already containing these tracks. Deliberately
        # no equivalent "Add to Mix" here - the Made For You mixes
        # (Replay Mix, Night Owl, ...) are algorithmically generated, not
        # something a person builds track-by-track the way a real
        # playlist is, so there's no add/remove entry point for them
        # anywhere (see _show_playlist_detail_context_menu, which
        # likewise only offers "Remove from Playlist" for a real
        # playlist's own key).
        if not track_paths:
            return

        play_next_action = QAction("Play Next", self)
        play_next_action.triggered.connect(lambda checked=False, paths=track_paths: self.play_next_tracks(paths))
        menu.addAction(play_next_action)

        add_queue_action = QAction("Add to Queue", self)
        add_queue_action.triggered.connect(lambda checked=False, paths=track_paths: self.add_tracks_to_queue(paths))
        menu.addAction(add_queue_action)

        playlist_menu = menu.addMenu("Add to Playlist")
        ordered = sorted(self.user_playlists.items(), key=lambda kv: kv[1]["name"].lower())
        for playlist_id, record in ordered:
            action = QAction(record["name"], self)
            action.triggered.connect(
                lambda checked=False, pid=playlist_id, paths=track_paths: self.add_tracks_to_playlist(pid, paths)
            )
            playlist_menu.addAction(action)
        if ordered:
            playlist_menu.addSeparator()
        new_playlist_action = QAction("New Playlist...", self)
        new_playlist_action.triggered.connect(lambda checked=False, paths=track_paths: self.prompt_new_playlist(paths))
        playlist_menu.addAction(new_playlist_action)

    def toggle_album_pin(self, key: str):
        if key in self.pinned_album_keys:
            self.pinned_album_keys.remove(key)
        else:
            self.pinned_album_keys.append(key)
        self.settings.setValue("pinned_albums", json.dumps(self.pinned_album_keys))
        # Only actually rebuilds the grids while browsing albums normally -
        # pinning from a search result shouldn't yank the view out of
        # search mode.
        if self.grid_mode == "album":
            self.rebuild_album_grid()
        self.mark_home_shelves_dirty()

    # ------------------------------------------------------- Search Engine --
    def filter_library(self, text: str):
        query = text.strip().lower()
        if len(query) < 3:
            if self.grid_mode != "album":
                self.rebuild_album_grid()
            return

        # The pinned section is a library-browsing affordance - it'd just
        # compete with actual search results for attention, so it hides
        # for the duration of a search rather than sitting above them.
        self.pinned_heading.setVisible(False)
        self.pinned_grid.setVisible(False)
        self.artist_filter_name = None
        self.artist_filter_banner.setVisible(False)
        self.artist_top_songs_section.setVisible(False)
        self.artist_extras.setVisible(False)

        self.album_grid.clear()
        self._clear_card_selection()
        self.grid_mode = "search"
        self.library_sort_row.setVisible(False)
        # Results show in the Library tab - go there if you searched from
        # somewhere else (Home, Playlists, Lyrics...), or nothing would show.
        current = self.view_stack.currentIndex()
        if current not in (self.TAB_HOME, self.TAB_LIBRARY, self.TAB_ARTISTS, self.TAB_PLAYLISTS):
            # In Lyrics/Queue/Showcase/a playlist page: leave it the normal
            # way (brings the tab bar back), landing straight on Library -
            # a second page switch during the fade would be ignored.
            self.active_top_level_tab = self.TAB_LIBRARY
            self.close_current_view()
        elif current != self.TAB_LIBRARY:
            self.switch_top_level_tab(self.TAB_LIBRARY)

        # Results in this order: artists, playlists, albums, then songs.
        # A click opens an artist/playlist/album; a song plays right away.
        for group in self._artist_groups():
            name = group["name"]
            if query in name.lower():
                pixmap = self.artist_image_bytes_to_pixmap(self._load_cached_artist_image(name), name, size=COVER_SIZE)
                self._add_card(name, "artist", name, "Artist", pixmap)

        for playlist_id, record in self._ordered_playlists():
            key = self._playlist_key(playlist_id)
            meta = self.album_display_meta.get(key)
            if meta and query in str(record.get("name", "")).lower():
                self._add_card(key, "playlist", meta["title"], "Playlist", meta["pixmap"], is_mix=True)

        for album_key in self.sorted_album_keys:
            meta = self.album_display_meta[album_key]
            if query in meta["title"].lower():
                self._add_card(album_key, "album", meta["title"], meta["artist"], meta["pixmap"])

        song_count = 0
        for album_key in self.sorted_album_keys:
            meta = self.album_display_meta[album_key]
            tracks = self.album_tracks[album_key]

            for path in tracks:
                if song_count >= self.SEARCH_MAX_SONGS:
                    break  # plenty - more typing narrows it down
                track_title = self.get_track_title(path)
                if query in track_title.lower() or query in meta["artist"].lower():
                    card = self._add_card(album_key, "track", track_title, meta["artist"], meta["pixmap"], track_path=path)
                    # Search results keep the single-click-to-play
                    # convention they've always had - only Home's track
                    # cards (see refresh_home_shelves) need the
                    # double-click gate.
                    card.plays_immediately_on_click = True
                    song_count += 1
        self.album_grid.update_height()
        self._refresh_now_playing_outlines(force=True)

    # -------------------------------------------------------- Card actions --
    def _cards_for_album(self, album_key: str) -> list:
        # Both album_grid and pinned_grid can contain a card for the same
        # album (a pinned album shows in both) - "the card for this
        # album" can mean more than one on-screen widget, so this finds
        # all of them.
        matches = []
        for grid in (self.album_grid, self.pinned_grid):
            for i in range(grid.count()):
                widget = grid.itemWidget(grid.item(i))
                if isinstance(widget, AlbumCardWidget) and widget.mode == "album" and widget.album_key == album_key:
                    matches.append(widget)
        return matches

    def _all_grids_with_cards(self) -> list:
        # Every grid that can hold an AlbumCardWidget - unlike
        # _cards_for_album() above (Library + Pinned only, used for the
        # browsing-selection outline, which only ever needs to live on
        # the page it was clicked from), the "now playing" outline should
        # show up wherever this album's card happens to be on screen,
        # Home shelves included.
        grids = [self.album_grid, self.pinned_grid]
        if hasattr(self, "home_shelves"):
            grids.extend(grid for _container, grid in self.home_shelves.values())
        if hasattr(self, "playlist_grid"):
            grids.append(self.playlist_grid)
        return grids

    def _refresh_now_playing_outlines(self, force: bool = False):
        # A full walk of every grid (Library alone can mean the whole
        # library) only actually needs to happen when the playing album or
        # track has changed since last time, or right after a grid holding
        # cards gets rebuilt from scratch (force=True, used by the
        # rebuild_*/refresh_home_shelves methods below, since that's the
        # only time old widget references can go stale). Skipping it
        # otherwise matters because this used to run unconditionally on
        # every single play_track_at() call - including replaying another
        # track from the same album, by far the most common case during
        # normal playback - which is what made rapid/repeated clicks
        # visibly stutter.
        current_track_path = None
        if 0 <= self.current_track_index < len(self.active_playing_tracks):
            current_track_path = self.active_playing_tracks[self.current_track_index]

        if (not force
                and self._now_playing_outline_key == self.active_playing_album_key
                and self._now_playing_outline_track_path == current_track_path):
            return
        self._now_playing_outline_key = self.active_playing_album_key
        self._now_playing_outline_track_path = current_track_path
        # Artist tiles get their own ring (whose song is playing, not
        # which album) - see _refresh_artist_now_playing_rings.
        self._refresh_artist_now_playing_rings()

        # Clears every album/playlist card across every grid outright,
        # rather than only the ones _now_playing_card_widgets happened to
        # be tracking from last time - a card that ends up lit without
        # ever making it into that list (any desync between it and
        # what's actually on screen - a grid rebuilt via a path that
        # skipped registering into it, timing between two grids sharing
        # one card, etc.) would otherwise stay stuck outlined forever,
        # alongside whatever the real current match is. That's the "two
        # outlines at once" bug - see _add_card's own registration
        # comment for the first version of it; this removes the whole
        # class rather than patching another specific cause of it.
        #
        # A playlist/mix's own card is meant to be the one clear "this is
        # what's playing" indicator whenever that's the context playback
        # actually started from - a "track" mode card elsewhere (Jump
        # Back In, a search result, ...) that happens to be this exact
        # same song stays dark rather than also lighting up right
        # alongside it. Without this, playing a mix and then having Jump
        # Back In gain a fresh entry for that same track ~30 seconds in
        # (see _maybe_log_play/mark_home_shelves_dirty) made a second
        # card suddenly light up too, which read as "now it's highlighted
        # somewhere else" even though the mix's own card never actually
        # lost its outline. Doesn't apply to a real album or the
        # QUEUE_KEY context - there, a track card lighting up alongside
        # its album is the only indicator that exact song is the one
        # playing, not just some other track from that same album.
        key = self.active_playing_album_key
        is_playlist_or_mix_context = bool(key) and (
            key.startswith(self.MIX_KEY_PREFIX) or key.startswith(self.PLAYLIST_KEY_PREFIX)
        )
        matches = []
        for grid in self._all_grids_with_cards():
            for i in range(grid.count()):
                widget = grid.itemWidget(grid.item(i))
                if not isinstance(widget, AlbumCardWidget):
                    continue
                # "album"/"playlist" mode cards light up for as long as
                # the album is playing at all, regardless of which of its
                # tracks - a "track" mode card (a single song on a Home
                # shelf or in search results) only lights up while that
                # exact track is the one currently playing, not just
                # because the album it's from happens to be (see
                # current_track_path above).
                if (widget.mode in ("album", "playlist") and self.active_playing_album_key
                        and widget.album_key == self.active_playing_album_key):
                    is_match = True
                elif (widget.mode == "track" and not is_playlist_or_mix_context
                        and current_track_path is not None and widget.track_path == current_track_path):
                    is_match = True
                else:
                    is_match = False
                widget.set_now_playing(is_match)
                if is_match:
                    widget.set_accent(self._current_accent)
                    matches.append(widget)

        self._now_playing_card_widgets = matches
        for grid in self._all_grids_with_cards():
            grid.viewport().update()

    def _push_accent_to_now_playing_cards(self):
        # Reuses whichever cards _refresh_now_playing_outlines() last
        # found instead of re-walking every grid again - accent updates
        # happen once per *track* (even two tracks on the same album can
        # have different cover art), which is far more often than the
        # playing album actually changes, so this path needs to stay
        # cheap rather than repeating that full-grid walk on every track.
        for card in self._now_playing_card_widgets:
            try:
                card.set_accent(self._current_accent)
            except RuntimeError:
                pass  # already destroyed by a grid rebuild since the last scan
        self._push_accent_to_artist_rings()

    def _clear_card_selection(self):
        # Unlike a bare `self.selected_cards = []`, this actually tells
        # each widget to visually deselect itself first - just dropping
        # the references would leave whichever card(s) they pointed to
        # permanently stuck showing their selected border, with nothing
        # left able to find and turn it back off.
        for card in self.selected_cards:
            try:
                card.set_selected(False)
            except RuntimeError:
                pass  # already destroyed by a grid rebuild since it was selected
        self.selected_cards = []

    def set_selected_card(self, card: AlbumCardWidget):
        self.set_browsing_selection(card.album_key, extra_card=card)

    def set_browsing_selection(self, album_key: Optional[str], extra_card: Optional[AlbumCardWidget] = None):
        # Every place that changes what's being browsed funnels through
        # here now (display_album_tracks_by_key, _browse_to_track,
        # _resync_now_playing_top_song_context) - not just a direct click
        # on the card itself. Without that, the selection ring only ever
        # moved when you clicked an AlbumCardWidget directly; browsing in
        # some other way (a Top Song, a search result, a smart card, the
        # toggle between "Playing as Mix"/"Playing from Album"...) left
        # whichever card was last actually clicked stuck ringed as
        # "selected" forever, alongside whatever card was correctly
        # ringed as "now playing" instead - two rings, for two different
        # reasons neither of which was wrong on its own.
        self._clear_card_selection()
        # _cards_for_album finds every on-screen copy of this album
        # together, not just one - otherwise, for a pinned album, only
        # one of its two copies ever lit up (whichever was created most
        # recently), and since the pinned strip is the one place that's
        # always on screen without scrolling, that made it look like the
        # selection was missing entirely even when the other copy still
        # had it.
        matches = self._cards_for_album(album_key) if album_key else []
        # extra_card covers a direct click even in the unlikely case this
        # card scan somehow doesn't turn up the exact widget that was
        # clicked (a timing edge case, not the normal path).
        if extra_card is not None and extra_card not in matches:
            matches.append(extra_card)
        for widget in matches:
            widget.set_selected(True, self._current_accent)
        self.selected_cards = matches
        self.album_grid.viewport().update()
        self.pinned_grid.viewport().update()

    def handle_card_clicked(self, card: AlbumCardWidget):
        # Artist and playlist cards only show up in Library as search results.
        if card.mode == "artist":
            # Clear the search without re-running it (that would rebuild
            # the Library grid right over the artist page).
            self.search_box.blockSignals(True)
            self.search_box.clear()
            self.search_box.blockSignals(False)
            self._search_debounce.stop()
            self.handle_artist_card_clicked(card.album_key)
            return
        if card.mode == "playlist" and self.album_grid.isAncestorOf(card):
            # A playlist in search results (other playlist cards, e.g. on
            # Home, keep their usual double-click behaviour).
            self.open_playlist_detail_view(card.album_key)
            return
        if card.mode == "track":
            # Deliberately not set_selected_card() here - a "selected"
            # ring on a track card would just be a static "you clicked
            # this once" marker with nothing to ever turn it back off
            # again once playback moves on to the next track. Its ring
            # comes entirely from _refresh_now_playing_outlines() instead
            # (see play_track_at), which re-evaluates on every track
            # change and only lights up while this exact track is the one
            # actually playing - still clear any other card's stale
            # selection ring though, for the same reason clicking
            # anywhere else always does.
            self._clear_card_selection()
        else:
            self.set_selected_card(card)
        if card.plays_immediately_on_click:
            # Home has no track-list panel of its own (that lives on the
            # Library page) - a single click here plays right away
            # instead of just updating an off-screen selection, and
            # stays on Home rather than navigating to Library. Search
            # results (also "track" mode cards) opt into this too, for
            # the same single-click-to-play convention search results
            # elsewhere already use.
            self._play_card(card)
            return
        if card.mode == "track":
            self._browse_to_track(card.album_key, card.track_path, autoplay=False)
        else:
            self.display_album_tracks_by_key(card.album_key)

    def _browse_to_track(self, album_key: Optional[str], track_path: Optional[str], autoplay: bool = True):
        # Opens a track's underlying album in the track panel with that
        # specific track cued up - used for search results, single-track
        # "smart" cards (e.g. a Jump Back In track card), and the artist
        # detail panel's Top Songs list, so clicking one continues
        # naturally into the rest of the album it's from. autoplay=False
        # just cues up the browsing state without starting playback - used
        # by handle_card_clicked above for cards that need a second
        # click/double-click to actually play.
        self.browsing_album_key = album_key
        self.browsing_tracks = self.album_tracks.get(album_key, [])
        self.set_browsing_selection(album_key)

        meta = self.album_display_meta.get(album_key, {})
        self.album_heading.setText(f"{meta.get('title', '')} \u2014 {meta.get('artist', '')}")

        self.song_list_widget.clear()
        target_row = 0
        for i, path in enumerate(self.browsing_tracks):
            self.song_list_widget.addItem(self.get_track_title(path))
            if path == track_path:
                target_row = i

        if autoplay:
            self._start_playing_browsed_album()
            self.play_track_at(target_row)
        return target_row

    def _play_card(self, card: AlbumCardWidget):
        # Shared by Home's "single click plays immediately" cards and
        # Library's double-click-to-play - jumps straight into playback
        # rather than just updating the browsing selection.
        if card.mode == "track":
            self._browse_to_track(card.album_key, card.track_path, autoplay=True)
        else:
            self.display_album_tracks_by_key(card.album_key)
            if self.browsing_tracks:
                self._start_playing_browsed_album()
                self.play_track_at(0)

    def handle_card_double_clicked(self, card: AlbumCardWidget):
        if card.mode == "artist":
            return  # the single click already opened the artist page
        if card.plays_immediately_on_click:
            return  # already started playing on the single click above
        is_mix_card = card.mode == "album" and card.album_key and card.album_key.startswith(self.MIX_KEY_PREFIX)
        if is_mix_card or card.mode == "playlist":
            # A smart mix (Made For You, etc.) or a playlist card showing
            # up somewhere other than its own Playlists grid (Jump Back
            # In, say - see get_jump_back_in_entries) - double-click
            # opens its own dedicated tracklist view instead of jumping
            # straight into playback, the same treatment a playlist's
            # card on its own grid already gets (see
            # handle_playlist_card_clicked) rather than the "double-click
            # plays immediately" convention a real album's card keeps.
            # The Play button inside that view still starts it playing,
            # same as a playlist's own.
            self.open_playlist_detail_view(card.album_key)
            return
        self._play_card(card)

# ------------------------------------------------------------- Track panel --
    def _library_row_for_playing_track(self) -> int:
        # Which row in whatever's currently browsed (browsing_tracks)
        # matches the file that's actually playing right now, if any -
        # matched by real file path rather than by checking
        # "browsing_album_key == active_playing_album_key" literally, so
        # the Library page's own track panel stays correctly in sync (or
        # correctly shows no highlight at all) even when playback is
        # coming from somewhere that isn't what's currently browsed here -
        # a playlist, a Home mix, Artist Top Songs, and so on. Without
        # this, the panel's highlight could only ever update while
        # browsing the exact thing that's playing, and would otherwise
        # just sit stuck on whatever it last was once playback moved on.
        if not (0 <= self.current_track_index < len(self.active_playing_tracks)):
            return -1
        path = self.active_playing_tracks[self.current_track_index]
        try:
            return self.browsing_tracks.index(path)
        except ValueError:
            return -1

    def display_album_tracks_by_key(self, key: Optional[str]):
        self.song_list_widget.clear()
        self.browsing_album_key = key
        self.browsing_tracks = self.album_tracks.get(key, [])
        self.set_browsing_selection(key)

        meta = self.album_display_meta.get(key, {})
        self.album_heading.setText(f"{meta.get('title', '')} \u2014 {meta.get('artist', '')}")
        for path in self.browsing_tracks:
            self.song_list_widget.addItem(self.get_track_title(path))

        # Matched by real file path (see _library_row_for_playing_track),
        # not by checking browsing_album_key == active_playing_album_key -
        # so navigating into an album correctly shows its playing track
        # highlighted even if playback actually started from a playlist,
        # a Home mix, etc., and correctly shows nothing if what's playing
        # isn't in this album at all, rather than only ever working for
        # the "browsing exactly what's playing" case.
        self.song_list_widget.set_now_playing_row(self._library_row_for_playing_track(), animate=False)

    def handle_song_list_item_clicked(self, item: QListWidgetItem):
        row = self.song_list_widget.row(item)
        # A Ctrl/Shift-click is someone building a multi-selection (see
        # ExtendedSelection above), not a request to jump into Showcase -
        # without this check, ctrl-clicking the now-playing row as part of
        # selecting several tracks would yank them out to Showcase mid-
        # selection instead of just adding that row to the selection.
        modifiers = QApplication.keyboardModifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        is_now_playing_row = row == self._library_row_for_playing_track() and self.is_playing
        if is_now_playing_row:
            self.open_showcase_view()

    def play_item(self, item: QListWidgetItem):
        row = self.song_list_widget.row(item)
        self._start_playing_browsed_album()
        self.play_track_at(row)

    def _show_song_list_context_menu(self, pos):
        item = self.song_list_widget.itemAt(pos)
        if item is None:
            return
        clicked_row = self.song_list_widget.row(item)
        if not (0 <= clicked_row < len(self.browsing_tracks)):
            return

        # Right-clicking a row that's already part of a multi-selection
        # (Ctrl/Shift-click - see setSelectionMode above) acts on the
        # whole selection; right-clicking outside it collapses the
        # selection down to just this one row first, the same as
        # right-click behaves in most desktop file/list managers.
        selected_rows = sorted({index.row() for index in self.song_list_widget.selectedIndexes()})
        if clicked_row not in selected_rows:
            self.song_list_widget.clearSelection()
            item.setSelected(True)
            selected_rows = [clicked_row]

        rows = [r for r in selected_rows if 0 <= r < len(self.browsing_tracks)]
        paths = [self.browsing_tracks[r] for r in rows]

        menu = QMenu(self)
        self._add_queue_and_playlist_actions(menu, paths)

        if self.browsing_album_key and self.browsing_album_key.startswith(self.PLAYLIST_KEY_PREFIX):
            playlist_id = self.browsing_album_key[len(self.PLAYLIST_KEY_PREFIX):]
            menu.addSeparator()
            label = "Remove from Playlist" if len(rows) == 1 else f"Remove {len(rows)} from Playlist"
            remove_action = QAction(label, self)
            remove_action.triggered.connect(
                lambda checked=False, pid=playlist_id, rs=rows: self.remove_tracks_from_playlist_at_rows(pid, rs)
            )
            menu.addAction(remove_action)

        menu.exec(self.song_list_widget.viewport().mapToGlobal(pos))

    def _enter_detail_view(self, index: int, back_btn: QPushButton):
        # Only remember the tab if we're actually leaving one - if we're
        # already inside a detail view (e.g. jumping from Showcase
        # straight to Lyrics without going back to a tab first),
        # active_top_level_tab already holds the right answer, and
        # switching Showcase->Lyrics shouldn't overwrite it with
        # "Showcase", since Showcase isn't a tab itself.
        if self.view_stack.currentIndex() in (self.TAB_HOME, self.TAB_LIBRARY, self.TAB_ARTISTS, self.TAB_PLAYLISTS):
            self.active_top_level_tab = self.view_stack.currentIndex()
        back_btn.setText(f"\u2190  {self.TAB_NAMES[self.active_top_level_tab]}")
        self._set_nav_tab_bar_visible(False)
        self.view_stack.setCurrentIndex(index)

    # ------------------------------------------------------------ Showcase view --
    def open_showcase_view(self):
        meta = self.album_display_meta.get(self.active_playing_album_key)
        if meta:
            hi_res_art = self.cover_bytes_to_pixmap(self._current_display_cover_bytes(), size=340, radius=16)
            self.showcase_art.setPixmap(hi_res_art)
            # The real per-track artist (same value shown in the
            # now-playing label and sent to MPRIS), not meta.get("artist") -
            # a virtual mix's "artist" field is actually a descriptive
            # subtitle ("Your top tracks, last 2 weeks"), not a person's
            # name.
            self.showcase_artist_lbl.setText(self.now_playing_artist_label.text() or meta.get("artist", ""))
        self.showcase_title_lbl.setText(self.now_playing_label.text())
        self._enter_detail_view(self.VIEW_SHOWCASE, self.showcase_back_btn)

    def toggle_showcase_view(self):
        if self.view_stack.currentIndex() == self.VIEW_SHOWCASE:
            self.close_current_view()
        else:
            self.open_showcase_view()

    def close_current_view(self):
        self.view_stack.setCurrentIndex(self.active_top_level_tab)
        self._set_nav_tab_bar_visible(True)
        self._refresh_nav_tab_buttons()
        self.lyrics_btn.setProperty("active", "0")
        self.lyrics_btn.setIcon(self._lyrics_icon_inactive)
        self.lyrics_btn.style().unpolish(self.lyrics_btn)
        self.lyrics_btn.style().polish(self.lyrics_btn)

    def refresh_views_if_active(self):
        if self.view_stack.currentIndex() == self.VIEW_SHOWCASE:
            self.open_showcase_view()
        elif self.view_stack.currentIndex() == self.VIEW_LYRICS:
            self.open_lyrics_view()
        elif self.view_stack.currentIndex() == self.VIEW_QUEUE:
            self._refresh_queue_panel()
        elif self.view_stack.currentIndex() == self.VIEW_PLAYLIST_TRACKS:
            self._refresh_playlist_detail_now_playing()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._update_size_grip_visibility()
            QTimer.singleShot(0, self._on_window_unhidden)

    # -------------------------------------------------------- Drag & drop --
    def dragEnterEvent(self, event):
        # Only reached when nothing under the cursor claimed the drag
        # itself (a playlist card's own dragEnterEvent handles landing
        # directly on it - see AlbumCardWidget) - anywhere else in the
        # window, a dropped file/folder queues up instead.
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = self._resolve_dropped_audio_paths(event.mimeData().urls())
        if not paths:
            self.status_label.setText("No supported audio files in that drop")
            self.status_label.setVisible(True)
            return
        self.add_tracks_to_queue(paths)
        event.acceptProposedAction()

    def _resolve_dropped_audio_paths(self, urls: list) -> list:
        # Shared by dropping onto the window (queues everything) and onto
        # a playlist card (adds everything to that playlist) -
        # a dropped folder is walked the same way LibraryScanner walks a
        # chosen library folder, so dropping an album folder in behaves
        # just like dropping the individual files inside it would.
        paths = []
        for url in urls:
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if os.path.isdir(local_path):
                for root, _dirs, files in os.walk(local_path):
                    for name in sorted(files):
                        if os.path.splitext(name)[1].lower() in SUPPORTED_EXTENSIONS:
                            paths.append(os.path.join(root, name))
            elif os.path.splitext(local_path)[1].lower() in SUPPORTED_EXTENSIONS:
                paths.append(local_path)
        return paths

    def handle_files_dropped_on_playlist(self, playlist_id: str, urls: list):
        paths = self._resolve_dropped_audio_paths(urls)
        if not paths:
            self.status_label.setText("No supported audio files in that drop")
            self.status_label.setVisible(True)
            return
        # add_tracks_to_playlist already sets its own "Added N tracks to
        # ..." status message on success, so there's nothing more to do
        # here on the happy path.
        self.add_tracks_to_playlist(playlist_id, paths)

    def _update_size_grip_visibility(self):
        # A resize handle doesn't make sense once the window is
        # maximized/full-screen - there's no free edge to drag.
        # changeEvent can fire a WindowStateChange synchronously from
        # inside restoreGeometry() in __init__, before init_ui() has built
        # size_grip yet - harmless to skip that early call, since
        # __init__ explicitly calls this again right after init_ui() runs.
        if not hasattr(self, "size_grip"):
            return
        self.size_grip.setVisible(not (self.isMaximized() or self.isFullScreen()))

    # Frameless windows (Qt.WindowType.FramelessWindowHint) lose the OS's
    # native edge-drag resize entirely - that's normal Qt behavior for a
    # frameless window, not something that broke. This rebuilds it by
    # hand: hovering near any edge/corner shows the matching resize
    # cursor, and dragging from there recomputes the window's geometry
    # directly from the mouse delta - no dependency on the window
    # system's own resize support (startSystemResize()), which isn't
    # reliably available for frameless windows on every Wayland/X11
    # compositor. The event filter is installed on the whole application
    # (not just this window) so edge detection still works even when the
    # cursor is technically over a child widget near the border, not the
    # bare window background.
    _RESIZE_EDGE_MARGIN = 6
    _RESIZE_CURSOR_FOR_EDGES = {
        Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor,
        Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
        Qt.Edge.LeftEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeFDiagCursor,
        Qt.Edge.RightEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeFDiagCursor,
        Qt.Edge.RightEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeBDiagCursor,
        Qt.Edge.LeftEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeBDiagCursor,
    }

    def _resize_edges_at(self, global_pos: QPoint) -> Qt.Edge:
        if self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)  # nothing to drag when there's no free edge
        local = self.mapFromGlobal(global_pos)
        rect = self.rect()
        if not rect.adjusted(-self._RESIZE_EDGE_MARGIN, -self._RESIZE_EDGE_MARGIN,
                              self._RESIZE_EDGE_MARGIN, self._RESIZE_EDGE_MARGIN).contains(local):
            return Qt.Edge(0)  # nowhere near this window at all
        edges = Qt.Edge(0)
        if local.x() <= self._RESIZE_EDGE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif local.x() >= rect.width() - self._RESIZE_EDGE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if local.y() <= self._RESIZE_EDGE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif local.y() >= rect.height() - self._RESIZE_EDGE_MARGIN:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _apply_manual_edge_resize(self, global_pos: QPoint):
        if self._resize_start_geometry is None or self._resize_start_mouse is None:
            return
        delta = global_pos - self._resize_start_mouse
        geo = QRect(self._resize_start_geometry)
        min_w, min_h = self.minimumWidth(), self.minimumHeight()

        if self._resize_active_edges & Qt.Edge.LeftEdge:
            new_left = geo.left() + delta.x()
            max_left = geo.right() - min_w + 1
            geo.setLeft(min(new_left, max_left))
        elif self._resize_active_edges & Qt.Edge.RightEdge:
            geo.setWidth(max(min_w, geo.width() + delta.x()))

        if self._resize_active_edges & Qt.Edge.TopEdge:
            new_top = geo.top() + delta.y()
            max_top = geo.bottom() - min_h + 1
            geo.setTop(min(new_top, max_top))
        elif self._resize_active_edges & Qt.Edge.BottomEdge:
            geo.setHeight(max(min_h, geo.height() + delta.y()))

        self.setGeometry(geo)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Expose and obj is self.windowHandle():
            # Shown again after being minimized/covered (Wayland reports
            # this as exposure, not a window state change) - catch the
            # timeline etc. up. Deferred so isExposed() is settled.
            QTimer.singleShot(0, self._on_window_unhidden)
            return False
        if event.type() == QEvent.Type.MouseMove:
            global_pos = event.globalPosition().toPoint()
            if self._resize_active_edges:
                self._apply_manual_edge_resize(global_pos)
                return True
            edges = self._resize_edges_at(global_pos)
            cursor_shape = self._RESIZE_CURSOR_FOR_EDGES.get(edges)
            if cursor_shape != self._resize_cursor_active:
                if self._resize_cursor_active is not None:
                    QApplication.restoreOverrideCursor()
                if cursor_shape is not None:
                    QApplication.setOverrideCursor(QCursor(cursor_shape))
                self._resize_cursor_active = cursor_shape
        elif event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            edges = self._resize_edges_at(event.globalPosition().toPoint())
            if edges:
                self._resize_active_edges = edges
                self._resize_start_mouse = event.globalPosition().toPoint()
                self._resize_start_geometry = self.geometry()
                return True  # consume - don't also let it click through to whatever's underneath

            # Most of this window's transport buttons deliberately use
            # Qt.FocusPolicy.NoFocus (so clicking play/pause etc. doesn't
            # show a focus ring on them) - which also means clicking them
            # would never naturally take focus away from the search box
            # the way clicking a normal focusable widget would. Do it
            # explicitly instead, so e.g. Space still hits the play/pause
            # shortcut instead of getting typed into the search box.
            # Don't consume the event - the click should still go through
            # to whatever's actually under the cursor.
            if self.search_box.hasFocus():
                clicked_widget = obj if isinstance(obj, QWidget) else None
                if clicked_widget is not self.search_box and not (
                    clicked_widget is not None and self.search_box.isAncestorOf(clicked_widget)
                ):
                    self.search_box.clearFocus()
        elif event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._resize_active_edges:
                self._resize_active_edges = Qt.Edge(0)
                self._resize_start_mouse = None
                self._resize_start_geometry = None
                return True
        return super().eventFilter(obj, event)

    def _focus_search_box(self):
        self.search_box.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_box.selectAll()

    def paintEvent(self, event):
        # The window's background is the playing song's color (set by
        # apply_theme). Painted here rather than through the stylesheet:
        # changing the window's stylesheet restyles every widget in it,
        # which took ~100ms on every song change.
        painter = QPainter(self)
        painter.fillRect(self.rect(), getattr(self, "_theme_bg_color", QColor(18, 20, 24)))
        painter.end()
        super().paintEvent(event)

    def show_toast(self, text: str, duration_ms: Optional[int] = None):
        print(f"[Toast] {text}")  # Debug
        if hasattr(self, "toast"):
            self.toast.show_message(text, duration_ms)

    def closeEvent(self, event):
        self.settings.setValue("window_geometry", self.saveGeometry())
        # Must happen before player.stop() below - stopping resets position
        # back to 0, which would otherwise get saved instead of wherever
        # playback actually was.
        self._save_resume_state()

        # Scrobbles whose request hasn't answered yet would die with the
        # app (os._exit doesn't wait for worker threads) - park them in the
        # offline queue so the next launch sends them.
        for entry in list(getattr(self, "_inflight_scrobbles", {}).values()):
            self._add_pending_scrobble(entry)

        self.player.stop()
        self._chromecast_delay_timer.stop()

        if self.chromecast_device:
            # Fire-and-forget STOP - cast_media_controller.stop() waits up
            # to 10s for an answer, which hung quitting when the speaker
            # was unreachable.
            self._send_cast_media_command({"type": "STOP"})
            try:
                # The STOP above only sends a STOP command
                # over the existing connection - it doesn't close it. The
                # Chromecast object keeps its own persistent background
                # thread alive (reading/writing the cast socket, parsing
                # protobuf CastChannel messages) until disconnect() is
                # called on it directly. Without this, that thread is still
                # running native code when the interpreter starts tearing
                # down module state on exit - which is what was segfaulting
                # on quit.
                self.chromecast_device.disconnect(timeout=2)
            except TypeError:
                # Older/newer pychromecast versions may not take these
                # kwargs - fall back to the bare call rather than skip
                # disconnecting entirely.
                try:
                    self.chromecast_device.disconnect()
                except Exception:
                    pass
            except Exception:
                pass

        if self.chromecast_browser:
            try:
                pychromecast.discovery.stop_discovery(self.chromecast_browser)
            except Exception:
                pass

        self._stop_local_http_server()

        event.accept()
