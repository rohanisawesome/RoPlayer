"""Last.fm: API worker threads, the login dialog, and scrobbling."""
import hashlib
import html
import json
import os
import re
import time
import unicodedata
import webbrowser
import urllib.error
import urllib.parse
import urllib.request
from PyQt6.QtCore import (
    QSettings,
    QThread,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)
from roplayer_app.common import (
    APP_NAME,
    LASTFM_API_KEY,
    LASTFM_API_SECRET,
    ORG_NAME,
    USER_AGENT,
    app_data_dir,
    read_track_tags,
    write_json_atomic,
)
from roplayer_app.settings_dialog import SettingsDialog


# --------------------------------------------------------------------------
# Background Worker Engines (Scanner & Last.FM)
# --------------------------------------------------------------------------
class LastfmWorker(QThread):
    status_msg = pyqtSignal(str)
    task_finished = pyqtSignal(bool, str)
    # 9 = invalid session key (fixed by logging in again), 11 = service
    # offline, 16 = temporary error, 29 = rate limit exceeded.
    RETRYABLE_ERROR_CODES = (9, 11, 16, 29)

    def __init__(self, method_type, params):
        super().__init__()
        self.method_type = method_type  # "scrobble", "nowplaying", etc.
        self.initial_params = params if isinstance(params, dict) else {}
        # Set when a failure is temporary (offline, timeout, Last.fm down,
        # rate-limited, expired session) - scrobbles that fail this way
        # get saved and resent later instead of being thrown away.
        self.retryable = False
        self.response: dict = {}  # the parsed JSON reply, once it succeeds
        self.error_code = None  # Last.fm's error number on failure (9 = login no longer valid)
        self.accepted = 0  # for scrobbles: how many Last.fm actually kept
        self.ignored = 0   # ...and how many it quietly dropped (too old, bad tags, ...)
        self.ignored_codes: list = []  # per scrobble sent, in order: "0" = kept, "5" = daily limit, ...

    def run(self):
        settings = QSettings(ORG_NAME, APP_NAME)
        api_key = LASTFM_API_KEY
        api_secret = LASTFM_API_SECRET
        saved_sk = settings.value("lfm_sk", "").strip()

        if not api_key or not api_secret:
            self.task_finished.emit(False, "Missing Last.fm API Key or Secret in source configuration.")
            return

        params = self.initial_params.copy()
        params["api_key"] = api_key
        params["format"] = "json"

        # --- Map the API method to a friendly action name for logging/dispatch ---
        method = params.get("method", "")
        action_map = {
            "auth.getToken": "get_token",
            "auth.getSession": "get_session",
            "track.updateNowPlaying": "now_playing",
            "track.scrobble": "scrobble",
        }
        action_name = action_map.get(method, self.method_type)

        # Only calls that act on behalf of an already-authorized user need a session key.
        # get_token / get_session are part of establishing that session in the first place.
        if action_name in ("now_playing", "scrobble") and "sk" not in params and saved_sk:
            params["sk"] = saved_sk

        # Generate API signature protocols: sort, concatenate, append secret.
        # CRITICAL: Exclude 'format' and 'callback' from the signature calculation!
        sig_params = {k: v for k, v in params.items() if k not in ["format", "callback"]}
        sig_str = "".join(f"{k}{sig_params[k]}" for k in sorted(sig_params.keys())) + api_secret
        params["api_sig"] = hashlib.md5(sig_str.encode("utf-8")).hexdigest()

        try:
            data = urllib.parse.urlencode(params).encode("utf-8")
            req = urllib.request.Request("https://ws.audioscrobbler.com/2.0/", data=data)
            req.add_header("User-Agent", USER_AGENT)

            with urllib.request.urlopen(req, timeout=6) as response:
                resp_data = json.loads(response.read().decode("utf-8"))

                if "error" in resp_data:
                    error_msg = resp_data.get("message", "API Error")
                    self.error_code = resp_data.get("error")
                    self.retryable = self.error_code in self.RETRYABLE_ERROR_CODES
                    print(f"[Last.fm Error] {action_name} failed: {error_msg}")
                    self.task_finished.emit(False, error_msg)
                else:
                    if action_name == "get_token":
                        token = resp_data.get("token", "")
                        if token:
                            print("[Last.fm Log] Request token obtained.")
                            self.task_finished.emit(True, token)
                        else:
                            self.task_finished.emit(False, "Failed to obtain a request token.")
                    elif action_name in ("auth", "get_session"):
                        sk = resp_data.get("session", {}).get("key", "")
                        if sk:
                            print("[Last.fm Log] Session key received and verified successfully!")
                            self.task_finished.emit(True, sk)
                        else:
                            self.task_finished.emit(False, "Failed to parse session key.")
                    elif action_name == "scrobble" and self._scrobbles_ignored(resp_data):
                        # A "successful" reply can still drop scrobbles
                        # (e.g. older than 14 days, or bad artist/track).
                        self.response = resp_data
                        reason = self._ignored_reason(resp_data)
                        print(f"[Last.fm Error] {self.ignored} scrobble(s) ignored: {reason}")
                        self.task_finished.emit(False, f"Last.fm ignored {self.ignored} scrobble(s): {reason}")
                    else:
                        print(f"[Last.fm Log] Successfully executed API call: {action_name}")
                        self.response = resp_data
                        self.task_finished.emit(True, action_name)

        except urllib.error.HTTPError as e:
            try:
                error_body = json.loads(e.read().decode("utf-8"))
                error_msg = error_body.get("message", f"HTTP {e.code}: {e.reason}")
                error_code = error_body.get("error", "?")
                self.error_code = error_code if isinstance(error_code, int) else None
                self.retryable = e.code >= 500 or error_code in self.RETRYABLE_ERROR_CODES
                print(f"[Last.fm Error] {action_name} failed (code {error_code}): {error_msg}")
            except Exception:
                error_msg = f"HTTP {e.code}: {e.reason}"
                self.retryable = e.code >= 500
                print(f"[Last.fm Error] {action_name} failed: {error_msg}")
            self.task_finished.emit(False, error_msg)
        except Exception as e:
            self.retryable = True  # no connection, DNS failure, timeout...
            print(f"[Last.fm Exception] Network error during {action_name}: {str(e)}")
            self.task_finished.emit(False, str(e))

    def _scrobbles_ignored(self, resp_data: dict) -> bool:
        attr = (resp_data.get("scrobbles") or {}).get("@attr") or {}
        try:
            self.accepted = int(attr.get("accepted", 0))
            self.ignored = int(attr.get("ignored", 0))
        except (TypeError, ValueError):
            return False
        items = (resp_data.get("scrobbles") or {}).get("scrobble") or []
        if isinstance(items, dict):
            items = [items]
        self.ignored_codes = [
            str(((item.get("ignoredMessage") or {}) if isinstance(item, dict) else {}).get("code", "0"))
            for item in items
        ]
        return self.ignored > 0

    @property
    def hit_daily_limit(self) -> bool:
        # Ignored code 5 = Last.fm's daily scrobble limit: fine to send again tomorrow.
        return "5" in self.ignored_codes

    @staticmethod
    def _ignored_reason(resp_data: dict) -> str:
        items = (resp_data.get("scrobbles") or {}).get("scrobble") or []
        if isinstance(items, dict):
            items = [items]
        for item in items:
            message = (item.get("ignoredMessage") or {}) if isinstance(item, dict) else {}
            if str(message.get("code", "0")) != "0":
                return message.get("#text") or {
                    "1": "artist was ignored", "2": "track was ignored",
                    "3": "timestamp too old", "4": "timestamp too new",
                    "5": "daily scrobble limit reached",
                }.get(str(message.get("code")), "rejected by Last.fm")
        return "rejected by Last.fm"

# --------------------------------------------------------------------------
# Artist photo lookup for Artist view - a real photo reads much better on
# an artist tile than reusing one of their album covers (which is what
# every other "grabber" in this file, e.g. the cover-art extraction above,
# is already keyed off). Uses Deezer's public search API, which needs no
# API key/auth for this - same spirit as the Last.fm identity notice near
# LASTFM_API_KEY above, just a different, key-less service.
# --------------------------------------------------------------------------
class ArtistImageFetcher(QThread):
    image_fetched = pyqtSignal(str, bytes)  # artist name, raw image bytes
    image_missing = pyqtSignal(str)  # artist name - Deezer has no matching photo (not a network error)

    def __init__(self, artist_names: list):
        super().__init__()
        self.artist_names = artist_names
        self._stop_requested = False

    def stop(self):
        # Best-effort - an in-flight urlopen() for the current artist
        # still runs to completion (nothing clean to interrupt it with),
        # but every artist still queued behind it is skipped. Used when
        # the library changes again before a previous run has finished,
        # so two overlapping fetch runs can't both be writing/emitting at
        # once.
        self._stop_requested = True

    # Not real artists - searching for these only finds random people.
    SKIP_NAMES = {"unknown artist", "various artists", "various", "va"}

    def run(self):
        for name in self.artist_names:
            if self._stop_requested:
                return
            if name.strip().lower() in self.SKIP_NAMES:
                continue
            self._last_was_miss = False
            image_bytes = self._fetch_one(name)
            if image_bytes and not self._stop_requested:
                self.image_fetched.emit(name, image_bytes)
            elif self._last_was_miss and not self._stop_requested:
                self.image_missing.emit(name)
            time.sleep(0.2)  # Deezer allows ~50 requests / 5s; stay well under it

    @staticmethod
    def _normalize_name(name: str) -> str:
        # "The Weeknd" ~ "weeknd", "Beyoncé" ~ "beyonce", "Simon & Garfunkel" ~ "simon and garfunkel"
        text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
        text = text.replace("&", " and ")
        text = re.sub(r"[^a-z0-9 ]+", " ", text)
        words = text.split()
        if words and words[0] == "the":
            words = words[1:]
        return " ".join(words)

    def _deezer_get(self, url: str):
        for attempt in range(2):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            error = data.get("error") if isinstance(data, dict) else None
            if error and attempt == 0 and (error.get("code") == 4 or "quota" in str(error.get("message", "")).lower()):
                time.sleep(5)  # rate-limited - wait and try once more
                continue
            return data
        return {}

    def _fetch_one(self, name: str):
        try:
            query = urllib.parse.quote(name)
            # limit=10, not 1 - Deezer's search ranking isn't always the
            # correct artist first (this is what was showing up as
            # completely wrong photos for some artists - a same-named or
            # loosely-matched entry outranking the actual one). Asking for
            # several candidates and picking the best match ourselves
            # (exact name match, then most fans - i.e. "the one people
            # have actually heard of") is far more reliable than trusting
            # whichever one the search put first.
            search_url = f"https://api.deezer.com/search/artist?q={query}&limit=10"
            data = self._deezer_get(search_url)
            results = data.get("data") or []
            if not results:
                self._last_was_miss = True
                return None

            # Only an artist whose name actually matches - picking "the
            # closest one with the most fans" put famous, unrelated people's
            # photos on lesser-known artists. No match = keep the avatar.
            wanted = self._normalize_name(name)
            if wanted:
                candidates = [r for r in results if self._normalize_name(r.get("name", "")) == wanted]
            else:  # all symbols (e.g. "¥$") - compare as-is
                candidates = [r for r in results if r.get("name", "").strip().casefold() == name.strip().casefold()]
            if not candidates:
                self._last_was_miss = True
                return None
            best = max(candidates, key=lambda r: r.get("nb_fan", 0) or 0)

            # "big" (500x500), not "medium" (250x250) - this same cached
            # photo now also backs the larger artist-detail panel photo,
            # not just the small grid tile, so it needs more resolution
            # headroom before scaling starts looking soft.
            picture_url = best.get("picture_big") or best.get("picture_medium") or best.get("picture")
            if not picture_url or "/artist//" in picture_url:
                self._last_was_miss = True
                return None  # Deezer's blank placeholder (artist has no photo)
            img_req = urllib.request.Request(picture_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(img_req, timeout=6) as response:
                return response.read()
        except Exception:
            # Non-fatal by design - worst case this one artist just keeps
            # showing its generated initial-avatar placeholder, same
            # tolerance _log_play/_save_library_cache use for their own
            # best-effort I/O.
            return None


# --------------------------------------------------------------------------
# Artist bio + public listener/scrobble stats, and (optionally) top tracks
# by global scrobble count, for the Artist detail panel - both Last.fm
# artist.getinfo and artist.gettoptracks are plain read-only calls. Unlike
# LastfmWorker above (which handles the *authenticated* scrobbling
# endpoints - session key, request signing, all of it), this only ever
# needs the same api_key already used for scrobbling and nothing else, so
# it doesn't share that machinery.
# --------------------------------------------------------------------------
class ArtistInfoFetcher(QThread):
    info_fetched = pyqtSignal(str, str, str, str)  # artist name, bio text, listeners, playcount
    top_tracks_fetched = pyqtSignal(str, list)  # artist name, [{"title": str, "playcount": str}, ...]
    top_albums_fetched = pyqtSignal(str, list)  # artist name, [album name, ...] ranked by Last.fm listeners, most first

    def __init__(self, artist_name: str, fetch_top_tracks: bool = False, fetch_top_albums: bool = False):
        super().__init__()
        self.artist_name = artist_name
        self.fetch_top_tracks = fetch_top_tracks
        self.fetch_top_albums = fetch_top_albums

    def run(self):
        try:
            query = urllib.parse.quote(self.artist_name)
            url = (
                "https://ws.audioscrobbler.com/2.0/"
                f"?method=artist.getinfo&artist={query}&api_key={LASTFM_API_KEY}"
                "&format=json&autocorrect=1"
            )
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            artist_data = data.get("artist")
            if artist_data:
                stats = artist_data.get("stats", {}) or {}
                listeners = stats.get("listeners", "") or ""
                playcount = stats.get("playcount", "") or ""
                bio_html = (artist_data.get("bio", {}) or {}).get("summary", "") or ""
                bio_text = self._clean_bio(bio_html)
                self.info_fetched.emit(self.artist_name, bio_text, listeners, playcount)
        except Exception:
            # Non-fatal - the detail panel just keeps showing no bio/stats
            # for this artist, same tolerance ArtistImageFetcher._fetch_one
            # uses above for a missing/unreachable photo.
            pass

        if self.fetch_top_tracks:
            try:
                query = urllib.parse.quote(self.artist_name)
                url = (
                    "https://ws.audioscrobbler.com/2.0/"
                    f"?method=artist.gettoptracks&artist={query}&api_key={LASTFM_API_KEY}"
                    "&format=json&autocorrect=1&limit=15"
                )
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=6) as response:
                    data = json.loads(response.read().decode("utf-8"))
                raw_tracks = ((data.get("toptracks", {}) or {}).get("track", [])) or []
                tracks = [
                    {"title": t.get("name", ""), "playcount": t.get("playcount", "") or ""}
                    for t in raw_tracks if t.get("name")
                ]
                if tracks:
                    self.top_tracks_fetched.emit(self.artist_name, tracks)
            except Exception:
                # Non-fatal, same as above - Top Songs just stays empty/stale
                # for this artist rather than the whole fetch failing.
                pass

        if self.fetch_top_albums:
            try:
                # Last.fm doesn't offer a genuinely time-windowed ("this
                # week") version of this for a single artist - chart.*
                # is global-only across every artist, and
                # artist.getTopAlbums itself has never supported a date
                # range, only an all-time ranking. This is the closest
                # real "what fans actually listen to most" signal that's
                # actually available without needing a paid/OAuth-gated
                # API (e.g. Spotify) - the community's all-time favorite
                # by scrobble count, not a fabricated "this week" claim
                # from data that was never week-scoped to begin with.
                # Several candidates, not just #1 - Last.fm's top result
                # for an artist is sometimes a "Greatest Hits"/"Best Of"
                # compilation that isn't actually in someone's own
                # library, so the caller tries each in rank order against
                # what's actually owned locally (see
                # _resolve_fan_favorite_album_key).
                query = urllib.parse.quote(self.artist_name)
                url = (
                    "https://ws.audioscrobbler.com/2.0/"
                    f"?method=artist.gettopalbums&artist={query}&api_key={LASTFM_API_KEY}"
                    "&format=json&autocorrect=1&limit=10"
                )
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=6) as response:
                    data = json.loads(response.read().decode("utf-8"))
                raw_albums = ((data.get("topalbums", {}) or {}).get("album", [])) or []
                album_names = [a.get("name", "") for a in raw_albums if a.get("name")]
                if album_names:
                    self.top_albums_fetched.emit(self.artist_name, album_names)
            except Exception:
                # Non-fatal, same as above - the flame badge just stays
                # off for this artist rather than the whole fetch failing.
                pass

    @staticmethod
    def _clean_bio(bio_html: str) -> str:
        # Last.fm's summary field is HTML, and always ends with a
        # "<a href=...>Read more on Last.fm</a>" sentence - strip that and
        # every other tag rather than showing raw markup in a QLabel.
        text = re.sub(r"<a[^>]*>.*?</a>", "", bio_html, flags=re.DOTALL)
        text = re.sub(r"<[^>]+>", "", text)
        return html.unescape(text).strip()


# --------------------------------------------------------------------------
# Similar artists (Deezer) and genre tags (MusicBrainz) for an artist page.
# Neither needs an API key. Last.fm's artist.getsimilar/gettoptags would be
# the obvious source, but Last.fm now answers those (and artist.getinfo)
# with "Pro Required" for this app's key.
# --------------------------------------------------------------------------
class ArtistExtrasFetcher(QThread):
    # artist name, [similar artist name, ...] or None, [genre tag, ...] or
    # None - None means that source couldn't be reached (keep the cache).
    extras_fetched = pyqtSignal(str, object, object)

    def __init__(self, artist_name: str):
        super().__init__()
        self.artist_name = artist_name

    def _get_json(self, url: str):
        # USER_AGENT names the app and links its repo - MusicBrainz asks
        # every client to identify itself like that.
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))

    def run(self):
        similar = None
        tags = None
        wanted = ArtistImageFetcher._normalize_name(self.artist_name)
        query = urllib.parse.quote(self.artist_name)
        try:
            data = self._get_json(f"https://api.deezer.com/search/artist?q={query}&limit=10")
            results = [r for r in (data.get("data") or [])
                       if ArtistImageFetcher._normalize_name(r.get("name", "")) == wanted]
            if results:
                best = max(results, key=lambda r: r.get("nb_fan", 0) or 0)
                related = self._get_json(f"https://api.deezer.com/artist/{best['id']}/related?limit=40")
                similar = [a.get("name", "") for a in (related.get("data") or []) if a.get("name")]
            else:
                similar = []
        except Exception:
            pass  # network trouble - leave whatever's cached alone
        try:
            mb_query = urllib.parse.quote(f'artist:"{self.artist_name}"')
            mb_url = f"https://musicbrainz.org/ws/2/artist/?query={mb_query}&limit=5&fmt=json"
            try:
                data = self._get_json(mb_url)
            except urllib.error.HTTPError as e:
                if e.code != 503:  # 503 = MusicBrainz's "slow down" - wait and retry once
                    raise
                time.sleep(1.5)
                data = self._get_json(mb_url)
            matches = [a for a in (data.get("artists") or [])
                       if ArtistImageFetcher._normalize_name(a.get("name", "")) == wanted]
            # Several artists can share a name; the best-scoring one that
            # actually has tags is almost always the one people mean.
            tagged = [a for a in matches if a.get("tags")]
            chosen = tagged[0] if tagged else None
            tags = []
            if chosen:
                ranked = sorted(chosen["tags"], key=lambda t: t.get("count", 0), reverse=True)
                tags = [t.get("name", "") for t in ranked if t.get("name") and t.get("count", 0) > 0]
        except Exception:
            pass
        if similar is not None or tags is not None:
            self.extras_fetched.emit(self.artist_name, similar, tags)


# Last.FM Connection Management Dialog UI
# --------------------------------------------------------------------------
class LastfmLovedFetcher(QThread):
    # Asks Last.fm whether you've already loved a song (a plain read-only
    # request, so no signing needed).
    loved_status = pyqtSignal(str, str, bool)  # artist, title, loved?

    def __init__(self, artist: str, title: str, username: str):
        super().__init__()
        self.artist, self.title, self.username = artist, title, username

    def run(self):
        query = urllib.parse.urlencode({
            "method": "track.getInfo", "api_key": LASTFM_API_KEY, "artist": self.artist,
            "track": self.title, "username": self.username, "autocorrect": "1", "format": "json",
        })
        try:
            req = urllib.request.Request(f"https://ws.audioscrobbler.com/2.0/?{query}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            loved = str(data.get("track", {}).get("userloved", "0")) == "1"
            self.loved_status.emit(self.artist, self.title, loved)
        except Exception as e:
            print(f"[Last.fm] Couldn't check loved status: {e}")  # Debug


class LastfmLoginDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configure Last.fm Scrobbler")
        self.setFixedSize(380, 300)
        self.settings = QSettings(ORG_NAME, APP_NAME)

        # Frameless dark design styling override
        self.setStyleSheet("""
            QDialog { background-color: #1e222b; border: 1px solid rgba(255,255,255,0.1); }
            QLabel { color: #FFFFFF; font-weight: 600; font-size: 11px; }
            QLabel#hint { color: #AAAAAA; font-weight: 400; font-size: 10px; }
            QPushButton { background-color: rgba(255,255,255,0.1); color: white; border-radius: 6px; padding: 8px; }
            QPushButton:hover { background-color: rgba(255,255,255,0.2); }
            QPushButton:disabled { color: rgba(255,255,255,0.4); }
            QCheckBox { color: #FFFFFF; font-size: 11px; }
        """)

        layout = QVBoxLayout(self)

        # --- Dynamic Status Row ---
        status_row = QHBoxLayout()
        status_title = QLabel("Status:", self)
        self.status_lbl = QLabel(self)
        self.status_lbl.setFont(QFont("Arial", 10, QFont.Weight.Bold))
        self.status_lbl.setWordWrap(True)
        status_row.addWidget(status_title)
        status_row.addWidget(self.status_lbl, 1)
        layout.addLayout(status_row)

        hint = QLabel(
            "Click Connect, authorize this app on Last.fm in your browser, "
            "then come back and click Continue.", self
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # --- Browser-auth flow buttons ---
        self.connect_btn = QPushButton("Connect with Last.fm", self)
        self.connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connect_btn.clicked.connect(self.start_authorization)
        layout.addWidget(self.connect_btn)

        self.confirm_btn = QPushButton("I've Authorized \u2014 Continue", self)
        self.confirm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_btn.setStyleSheet("background-color: #2ECC71; color: white;")
        self.confirm_btn.clicked.connect(self.confirm_authorization)
        self.confirm_btn.setVisible(False)
        layout.addWidget(self.confirm_btn)

        layout.addStretch()

        # --- Dynamic Interactive Checkbox & Logout Layout controls ---
        self.toggle_cb = QCheckBox("Enable Scrobbling", self)
        self.toggle_cb.stateChanged.connect(self.handle_toggle_changed)
        layout.addWidget(self.toggle_cb)

        # Scrobbles that couldn't be sent yet (offline, Last.fm down...) -
        # only shown when there are some.
        pending_row = QHBoxLayout()
        self.pending_lbl = QLabel("", self)
        self.pending_lbl.setStyleSheet("color: #F1C40F;")
        self.retry_btn = QPushButton("Retry now", self)
        self.retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_btn.clicked.connect(self.retry_pending_scrobbles)
        pending_row.addWidget(self.pending_lbl, 1)
        pending_row.addWidget(self.retry_btn)
        layout.addLayout(pending_row)

        self.logout_btn = QPushButton("Logout from Last.fm", self)
        self.logout_btn.setStyleSheet("background-color: #c0392b; color: white; padding: 5px;")
        self.logout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.logout_btn.clicked.connect(self.process_logout)
        layout.addWidget(self.logout_btn)

        # Build button matrix manually to control exactly when the window hides
        self.button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.button_box.rejected.connect(self.reject)
        close_button = self.button_box.button(QDialogButtonBox.StandardButton.Close)
        close_button.clicked.connect(self.reject)
        layout.addWidget(self.button_box)

        self.worker = None
        self.pending_token = None
        self._auth_in_progress = False

        # Populate initial UI constraints safely
        self.refresh_ui_state()

    def refresh_ui_state(self):
        """Updates color indicators and active states safely without breaking the layout context."""
        session_key = self.settings.value("lfm_sk", None)

        if not session_key:
            self.status_lbl.setText("Not connected")
            self.status_lbl.setStyleSheet("color: #888888; font-weight: bold;")
            self.connect_btn.setVisible(True)
            self.connect_btn.setEnabled(True)
            self.confirm_btn.setVisible(False)
            self.toggle_cb.setEnabled(False)
            self.logout_btn.setEnabled(False)
            self._refresh_pending_row()  # hides it - nothing to send without a login
        else:
            self.connect_btn.setVisible(False)
            self.confirm_btn.setVisible(False)
            self.toggle_cb.setEnabled(True)
            self.logout_btn.setEnabled(True)

            is_enabled = self.settings.value("lfm_scrobble_enabled", "true") == "true"

            self.toggle_cb.blockSignals(True)
            self.toggle_cb.setChecked(is_enabled)
            self.toggle_cb.blockSignals(False)

            self._refresh_pending_row()
            if is_enabled:
                self.status_lbl.setText("Scrobbling enabled")
                self.status_lbl.setStyleSheet("color: #2ECC71; font-weight: bold;")
            else:
                self.status_lbl.setText("Scrobbling disabled")
                self.status_lbl.setStyleSheet("color: #E74C3C; font-weight: bold;")

    def _pending_count(self) -> int:
        player = self.parent()
        if player is None or not hasattr(player, "_load_pending_scrobbles"):
            return 0
        return len(player._load_pending_scrobbles())

    def _refresh_pending_row(self):
        count = self._pending_count()
        logged_in = bool(self.settings.value("lfm_sk", None))
        self.pending_lbl.setText(f"{count} scrobble{'s' if count != 1 else ''} waiting to send")
        self.pending_lbl.setVisible(logged_in and count > 0)
        self.retry_btn.setVisible(logged_in and count > 0)
        self.retry_btn.setEnabled(True)
        self.retry_btn.setText("Retry now")

    def retry_pending_scrobbles(self):
        player = self.parent()
        if player is None:
            return
        self.retry_btn.setEnabled(False)
        self.retry_btn.setText("Sending\u2026")
        player._flush_pending_scrobbles()
        QTimer.singleShot(4000, self._refresh_pending_row)  # the request has a 6s timeout; check back

    def handle_toggle_changed(self, state):
        try:
            is_checked = self.toggle_cb.isChecked()
            self.settings.setValue("lfm_scrobble_enabled", "true" if is_checked else "false")
            QTimer.singleShot(0, self.refresh_ui_state)
        except Exception as e:
            print(f"Error handling toggle: {e}")

    def process_logout(self):
        self.settings.remove("lfm_sk")
        self.settings.remove("lfm_user")
        player = self.parent()
        if player is not None and hasattr(player, "love_btn"):
            player.love_btn.setVisible(False)
        self.pending_token = None
        QTimer.singleShot(0, self.refresh_ui_state)

    def start_authorization(self):
        """Step 1: fetch a request token, then send the user to Last.fm to authorize it."""
        self.status_lbl.setText("Requesting authorization link...")
        self.status_lbl.setStyleSheet("color: #FFFFFF; font-weight: bold;")
        self.connect_btn.setEnabled(False)
        self._auth_in_progress = True

        params = {"method": "auth.getToken"}
        self.worker = LastfmWorker("get_token", params)
        self.worker.task_finished.connect(self.on_token_received)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()

    def on_token_received(self, success, response_data):
        self._auth_in_progress = False
        self.connect_btn.setEnabled(True)

        if success:
            self.pending_token = str(response_data).strip()
            auth_url = f"https://www.last.fm/api/auth/?api_key={LASTFM_API_KEY}&token={self.pending_token}"
            webbrowser.open(auth_url)

            self.status_lbl.setText("Authorize in your browser, then click Continue")
            self.status_lbl.setStyleSheet("color: #FFFFFF; font-weight: bold;")
            self.connect_btn.setVisible(False)
            self.confirm_btn.setVisible(True)
            self.confirm_btn.setEnabled(True)
        else:
            self.status_lbl.setText(f"Error: {response_data}")
            self.status_lbl.setStyleSheet("color: #E74C3C; font-weight: bold;")

    def confirm_authorization(self):
        """Step 2: once the user has clicked Allow on Last.fm, trade the token for a session key."""
        if not self.pending_token:
            self.status_lbl.setText("No pending authorization \u2014 click Connect again")
            self.status_lbl.setStyleSheet("color: #E74C3C; font-weight: bold;")
            return

        self.status_lbl.setText("Verifying authorization...")
        self.status_lbl.setStyleSheet("color: #FFFFFF; font-weight: bold;")
        self.confirm_btn.setEnabled(False)
        self._auth_in_progress = True

        params = {"method": "auth.getSession", "token": self.pending_token}
        self.worker = LastfmWorker("get_session", params)
        self.worker.task_finished.connect(self.on_lastfm_finished)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()

    def on_lastfm_finished(self, success, response_data):
        """Slot that catches the custom task_finished signal from LastfmWorker."""
        self._auth_in_progress = False
        self.confirm_btn.setEnabled(True)

        if success:
            # Save the raw session token safely
            session_key = str(response_data).strip()
            self.settings.setValue("lfm_sk", session_key)
            self.settings.setValue("lfm_scrobble_enabled", "true")
            self.pending_token = None

            self.refresh_ui_state()

            # Dismiss the dialog only now that the token is committed
            self.accept()
        else:
            # Display any server exceptions or bad inputs directly into UI
            self.status_lbl.setText(
                f"Error: {response_data}. Make sure you clicked Allow Access, then try Continue again."
            )
            self.status_lbl.setStyleSheet("color: #E74C3C; font-weight: bold;")

    def closeEvent(self, event):
        if self._auth_in_progress:
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if self._auth_in_progress:
            return
        super().reject()


class LastfmMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.


# ------------------------------------------------------------- Last.FM Scrobble Operations --
    def open_lastfm_configuration(self):
        dialog = LastfmLoginDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.status_label.setText("Last.fm session connected and verified successfully!")
            self.status_label.setVisible(True)
        if self.settings.value("lfm_sk", None):
            self.settings.remove("lfm_session_expired")
            # (Re)logged in: send anything that waited for it, and bring the heart back.
            QTimer.singleShot(1000, self._flush_pending_scrobbles)
            if getattr(self, "_love_track", None):
                self._update_love_button(*self._love_track)

    def open_settings_dialog(self):
        dialog = SettingsDialog(getattr(self, "_app_icon_pixmap", None), self)
        dialog.exec()
        # The flame-badge toggle (Settings > Preferences) may have
        # changed while this was open - if an artist's currently being
        # viewed, reflect that immediately rather than waiting for the
        # next time the artist view happens to refresh on its own.
        # _apply_fan_favorite_badge already handles both directions (show
        # it if there's cached data and the toggle's on, or clear every
        # badge if it's off) from the exact same call.
        if self.artist_filter_name:
            cached_info = self._load_cached_artist_info(self.artist_filter_name)
            candidates = cached_info.get("top_album_candidates", []) if cached_info else []
            self._apply_fan_favorite_badge(self.artist_filter_name, candidates)

    def _get_lastfm_credentials(self):
        """Shared credential/settings check used by both now-playing and scrobble calls."""
        api_key = LASTFM_API_KEY
        secret = LASTFM_API_SECRET
        sk = str(self.settings.value("lfm_sk", "")).strip()
        scrobble_enabled = self.settings.value("lfm_scrobble_enabled", "true") == "true"

        if not api_key or not secret or not sk or not scrobble_enabled:
            return None
        return api_key, sk, secret

    def send_now_playing_update(self, artist: str, track: str, album: str):
        """Tell Last.fm a track has started playing. Does NOT count as a scrobble."""
        creds = self._get_lastfm_credentials()
        if creds is None:
            return
        api_key, sk, secret = creds

        np_params = {
            "method": "track.updateNowPlaying",
            "artist": artist,
            "track": track,
            "api_key": api_key,
            "sk": sk
        }
        if album:
            np_params["album"] = album

        np_worker = LastfmWorker("nowplaying", np_params)
        np_worker.task_finished.connect(
            # Sent on every song - never worth a pop-up, success or not
            # (a failed one is usually just being offline).
            lambda success, msg, w=np_worker: self._check_lastfm_session(w) or self.log_lastfm_response(
                "Last.fm: Now Playing registered!" if success else f"Last.fm NP Error: {msg}",
                show=False,
            )
        )
        self.lfm_async_threads.append(np_worker)
        np_worker.start()

    def submit_scrobble(self, artist: str, track: str, album: str, started_at: int = None):
        """Submit a completed listen to Last.fm as a scrobble. Call this once, after playback finishes."""
        creds = self._get_lastfm_credentials()
        if creds is None:
            # Login stopped working (see _check_lastfm_session): keep it for
            # after you log back in, as the message promised.
            if (self.settings.value("lfm_session_expired", "false") == "true"
                    and self.settings.value("lfm_scrobble_enabled", "true") == "true"):
                ts = started_at if started_at else int(time.time())
                self._add_pending_scrobble({"artist": artist, "track": track, "album": album or "", "timestamp": int(ts)})
            return
        api_key, sk, secret = creds

        # Per Last.fm spec, 'timestamp' should be when the track STARTED playing (UTC unix time),
        # not when the scrobble is submitted. Fall back to "now" if a start time wasn't tracked.
        ts = started_at if started_at else int(time.time())

        scrobble_params = {
            "method": "track.scrobble",
            "artist": artist,
            "track": track,
            "timestamp": str(ts),
            "api_key": api_key,
            "sk": sk
        }
        if album:
            scrobble_params["album"] = album

        entry = {"artist": artist, "track": track, "album": album or "", "timestamp": int(ts)}
        scrobble_worker = LastfmWorker("scrobble", scrobble_params)
        # Remembered until the answer comes back, so quitting (or being
        # offline and quitting before the request times out) saves it to
        # the pending queue instead of losing it - see closeEvent.
        if not hasattr(self, "_inflight_scrobbles"):
            self._inflight_scrobbles = {}
        self._inflight_scrobbles[id(scrobble_worker)] = entry
        scrobble_worker.task_finished.connect(
            lambda success, msg, w=scrobble_worker, e=entry: self._on_scrobble_finished(success, msg, w, e)
        )
        self.lfm_async_threads.append(scrobble_worker)
        scrobble_worker.start()

    def _check_lastfm_session(self, worker) -> bool:
        # Error 9 = the saved login no longer works (e.g. RoPlayer's access
        # was removed on last.fm). Stop using it and ask to log in again;
        # scrobbles stay saved and are sent after logging back in.
        if getattr(worker, "error_code", None) != 9:
            return False
        current_sk = str(self.settings.value("lfm_sk", "") or "")
        sent_sk = (getattr(worker, "initial_params", None) or {}).get("sk")
        if current_sk and sent_sk and sent_sk != current_sk:
            return True  # a late reply about an old login - you've logged in again since
        if current_sk:
            self.settings.remove("lfm_sk")
            self.settings.remove("lfm_user")
            self.settings.setValue("lfm_session_expired", "true")  # keep queuing scrobbles meanwhile
            self.love_btn.setVisible(False)
            self.show_toast("Your Last.fm login stopped working \u2014 log in again from "
                            "Options \u203a Last.fm Login Setup. Scrobbles are kept until then.", 8000)
        return True

    def _on_scrobble_finished(self, success: bool, msg: str, worker, entry: dict):
        getattr(self, "_inflight_scrobbles", {}).pop(id(worker), None)
        if self._check_lastfm_session(worker):
            self._add_pending_scrobble(entry)
            return
        if success:
            self.log_lastfm_response("Last.fm: Track scrobbled successfully!", show=False)
            # We're evidently online again - send anything that failed earlier.
            self._flush_pending_scrobbles()
        elif worker.retryable or worker.hit_daily_limit:
            self._add_pending_scrobble(entry)
            self.log_lastfm_response(f"Last.fm unavailable - scrobble saved, will retry ({msg})")
        else:
            self.log_lastfm_response(f"Last.fm Scrobble Error: {msg}")

    def _maybe_scrobble(self):
        # Last.fm's own rule: a track counts once it's been listened to
        # for half its length or 4 minutes, whichever comes first, and
        # tracks of 30 seconds or less never count. Checked on every
        # position tick against genuinely listened time (same counter
        # _maybe_log_play uses), so seeking ahead doesn't cheat it, and
        # skipping near the end or quitting mid-song still scrobbles.
        if self.current_scrobbled or not self.is_playing:
            return
        if not (0 <= self.current_track_index < len(self.active_playing_tracks)):
            return
        duration_ms = self.player.duration()
        if duration_ms <= 30000:
            return
        if self._current_track_elapsed_listened_ms < min(240000, duration_ms / 2):
            return

        self.current_scrobbled = True
        path = self.active_playing_tracks[self.current_track_index]
        artist, album, _, _ = read_track_tags(path)
        meta = self.album_display_meta.get(self.active_playing_album_key)
        final_artist = artist if artist != "Unknown Artist" else (meta.get("artist", "Unknown Artist") if meta else "Unknown Artist")
        final_album = album if album else (meta.get("title", "") if meta else "")
        if final_artist == "Unknown Artist":
            return
        # Same title "Now Playing" uses - the real title tag, falling back
        # to the filename only for untagged files. Using the filename here
        # was scrobbling e.g. "05 - Justin Bieber - Love Yourself.mp3" as
        # "Justin Bieber - Love Yourself".
        started_at = getattr(self, "current_track_start_ts", None) or int(
            time.time() - self._current_track_elapsed_listened_ms / 1000)
        self.submit_scrobble(final_artist, self.get_track_title(path), final_album, started_at)

    # --- Offline scrobble queue ---------------------------------------------
    # Last.fm accepts scrobbles up to 14 days old, so ones that fail for a
    # temporary reason are kept on disk and resent in batches later.
    PENDING_SCROBBLE_MAX_AGE_S = 14 * 24 * 3600

    def _pending_scrobbles_path(self) -> str:
        data_dir = app_data_dir()
        return os.path.join(data_dir, "pending_scrobbles.json")

    def _load_pending_scrobbles(self) -> list:
        try:
            with open(self._pending_scrobbles_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        cutoff = time.time() - self.PENDING_SCROBBLE_MAX_AGE_S
        return [s for s in data if isinstance(s, dict) and s.get("timestamp", 0) > cutoff]

    def _save_pending_scrobbles(self, pending: list):
        try:
            write_json_atomic(self._pending_scrobbles_path(), pending)
        except OSError:
            pass

    def _add_pending_scrobble(self, entry: dict):
        pending = self._load_pending_scrobbles()
        if entry not in pending:
            pending.append(entry)
        self._save_pending_scrobbles(pending)

    def _flush_pending_scrobbles(self):
        if getattr(self, "_scrobble_flush_in_flight", False):
            return
        creds = self._get_lastfm_credentials()
        if creds is None:
            return
        pending = self._load_pending_scrobbles()
        if not pending:
            return
        api_key, sk, secret = creds
        batch = pending[:50]  # Last.fm's per-request limit
        params = {"method": "track.scrobble", "api_key": api_key, "sk": sk}
        for i, s in enumerate(batch):
            params[f"artist[{i}]"] = s["artist"]
            params[f"track[{i}]"] = s["track"]
            params[f"timestamp[{i}]"] = str(s["timestamp"])
            if s.get("album"):
                params[f"album[{i}]"] = s["album"]

        worker = LastfmWorker("scrobble", params)

        def _done(success, msg, w=worker, sent=batch):
            self._scrobble_flush_in_flight = False
            if self._check_lastfm_session(w):
                return  # keep them all queued for after logging back in
            if success or not w.retryable:
                # Sent - or rejected for good (bad data), in which case
                # retrying would just block everything queued behind it.
                # Ones refused only for the daily limit stay for tomorrow.
                keep = [s for s, code in zip(sent, w.ignored_codes) if code == "5"]
                remaining = [s for s in self._load_pending_scrobbles() if s not in sent or s in keep]
                self._save_pending_scrobbles(remaining)
                if success:
                    self.log_lastfm_response(f"Last.fm: sent {len(sent)} saved scrobble(s)")
                elif w.ignored:
                    self.log_lastfm_response(f"Last.fm: sent {w.accepted} saved scrobble(s); {msg}")
                else:
                    self.log_lastfm_response(f"Last.fm rejected saved scrobbles: {msg}")
                # Carry on with the next batch - unless the daily limit is hit.
                if (success or w.ignored) and remaining and not w.hit_daily_limit:
                    QTimer.singleShot(2000, self._flush_pending_scrobbles)

        worker.task_finished.connect(_done)
        self._scrobble_flush_in_flight = True
        self.lfm_async_threads.append(worker)
        worker.start()

    # --- Love button ---------------------------------------------------------
    def _get_lastfm_session(self):
        # Like _get_lastfm_credentials, but loving songs works even with
        # scrobbling switched off - only a login is needed.
        sk = str(self.settings.value("lfm_sk", "") or "").strip()
        if not LASTFM_API_KEY or not LASTFM_API_SECRET or not sk:
            return None
        return LASTFM_API_KEY, sk

    def _lastfm_username(self) -> str:
        # Needed to ask whether a song is already loved. Looked up once from
        # the session (user.getInfo) and remembered.
        name = str(self.settings.value("lfm_user", "") or "")
        if name or getattr(self, "_lfm_user_lookup_running", False):
            return name
        session = self._get_lastfm_session()
        if session is None:
            return ""
        api_key, sk = session
        worker = LastfmWorker("user_info", {"method": "user.getInfo", "api_key": api_key, "sk": sk})

        def _done(success, msg, w=worker):
            self._lfm_user_lookup_running = False
            user = (w.response.get("user") or {}).get("name", "") if success else ""
            if user:
                self.settings.setValue("lfm_user", user)
                if getattr(self, "_love_track", None):
                    self._update_love_button(*self._love_track)  # now we can check this song

        worker.task_finished.connect(_done)
        self._lfm_user_lookup_running = True
        self.lfm_async_threads.append(worker)
        worker.start()
        return ""

    def _update_love_button(self, artist: str, title: str):
        # Called on every song change: show the heart (empty until we know
        # better) and ask Last.fm whether this song is already loved.
        self._love_track = (artist, title)
        self._set_love_button_state(False)
        logged_in = bool(self.settings.value("lfm_sk", None))
        show = logged_in and artist != "Unknown Artist"
        self.love_btn.setVisible(show)
        if not show:  # (isVisible() is always False before the window first appears)
            return
        username = self._lastfm_username()
        if not username:
            return
        fetcher = LastfmLovedFetcher(artist, title, username)
        fetcher.loved_status.connect(self._on_loved_status)
        self.lfm_async_threads.append(fetcher)
        fetcher.start()

    def _on_loved_status(self, artist: str, title: str, loved: bool):
        if getattr(self, "_love_track", None) == (artist, title):
            self._set_love_button_state(loved)

    def _set_love_button_state(self, loved: bool):
        self._love_track_loved = loved
        self.love_btn.setText("\u2665" if loved else "\u2661")
        self.love_btn.setToolTip("Loved on Last.fm - click to unlove" if loved else "Love on Last.fm")
        self.love_btn.setProperty("loved", "1" if loved else "0")
        self.love_btn.style().unpolish(self.love_btn)
        self.love_btn.style().polish(self.love_btn)

    def toggle_love_current_track(self):
        track = getattr(self, "_love_track", None)
        session = self._get_lastfm_session()
        if not track or session is None:
            self.show_toast("Log in to Last.fm to love songs")
            return
        api_key, sk = session
        artist, title = track
        love = not getattr(self, "_love_track_loved", False)
        self._set_love_button_state(love)  # update right away; undone below if it fails
        worker = LastfmWorker("love", {"method": "track.love" if love else "track.unlove",
                                       "artist": artist, "track": title, "api_key": api_key, "sk": sk})

        def _done(success, msg, t=track, was_love=love, w=worker):
            if self._check_lastfm_session(w):
                self._set_love_button_state(not was_love)
                return
            if success:
                self.log_lastfm_response(f"Last.fm: {'loved' if was_love else 'unloved'} {t[1]}", show=False)
            else:
                if getattr(self, "_love_track", None) == t:
                    self._set_love_button_state(not was_love)
                self.show_toast(f"Couldn't {'love' if was_love else 'unlove'} that song on Last.fm: {msg}")

        worker.task_finished.connect(_done)
        self.lfm_async_threads.append(worker)
        worker.start()

    def log_lastfm_response(self, msg: str, show: bool = True):
        print(f"[Last.fm] {msg}")  # Debug
        if show:
            self.show_toast(msg)
        # Garbage collect finished worker thread instances to keep memory consumption low
        self.lfm_async_threads = [t for t in self.lfm_async_threads if t.isRunning()]
