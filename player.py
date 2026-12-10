import sys
import os

# Work around a known upstream bug (protobuf issue #22067): protobuf's
# compiled "upb" C extension (_message.abi3.so) can segfault during
# CPython's own interpreter shutdown/GC on Python 3.13+, completely
# independent of whether it was ever actually used for anything. pychromecast
# pulls in protobuf just by being imported below, so this must be set before
# that import happens. Forcing the pure-Python implementation avoids loading
# the buggy extension at all - encode/decode is a hair slower, but at the
# tiny message volume a Cast connection uses, that's not noticeable.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import re
import html
import base64
import binascii
import time
import random
import math
import hashlib
import uuid
import webbrowser
from typing import Optional
import urllib.request
import urllib.parse
import urllib.error
import json
import threading
import socket
import http.server
import mimetypes
import secrets

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QPushButton, QVBoxLayout, QHBoxLayout, QWidget,
    QSlider, QLabel, QFileDialog, QListWidget, QListWidgetItem,
    QAbstractItemView, QLineEdit, QGraphicsDropShadowEffect, QMenu,
    QStackedWidget, QGraphicsOpacityEffect, QDialog, QFormLayout,
    QDialogButtonBox, QCheckBox, QMessageBox, QProxyStyle, QStyle, QProgressBar,
    QScrollArea, QFrame, QInputDialog
)

from PyQt6.QtCore import (
    Qt, QUrl, QSize, QRect, QRectF, QPointF, QThread, pyqtSignal, QObject,
    QSettings, QPropertyAnimation, QVariantAnimation, QEasingCurve,
    pyqtProperty, QTimer, QPoint, QStandardPaths, QEvent, QBuffer, QIODevice,
    QParallelAnimationGroup
)

from PyQt6.QtGui import (
    QPixmap, QIcon, QColor, QImage, QPainter, QPainterPath, QShortcut, 
    QKeySequence, QAction, QActionGroup, QPen, QFont, QCursor, QFontMetrics, QLinearGradient,
    QPalette
)

from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from mutagen import File as MutagenFile

# MPRIS2 (Linux "now playing" desktop integration - media keys, system tray
# widgets, lock screen info) is built on D-Bus, which only really exists on
# Linux/BSD desktops. Built on dbus-python + PyGObject rather than PyQt6's
# own QtDBus bindings - QtDBus's property/adaptor system turned out to have
# multiple real marshaling and notification bugs for building a D-Bus
# *service* (as opposed to being a client), serious enough that desktop
# widgets couldn't reliably read the data even once it was proven correct
# via busctl/playerctl and KDE's own engine. dbus-python is the same,
# far more battle-tested library Tauon (and most other Python media
# players) use for exactly this. Guard the import so RoPlayer still runs
# fine without these installed - see _setup_mpris() for what happens then.
try:
    import dbus
    import dbus.service
    import dbus.mainloop.glib
    from gi.repository import GLib
    HAS_DBUS_PYTHON = True
except ImportError:
    HAS_DBUS_PYTHON = False

# Chromecast
import pychromecast
from pychromecast.controllers.media import MediaController

# "SF Pro Text" is Apple's system font and isn't freely distributable, so it's
# essentially never actually installed on Linux - every QFont() call below asks
# for it first (so it's used if someone genuinely has it) but falls through to
# Inter, then Noto Sans, then whatever generic sans-serif fontconfig resolves
# to, rather than an uncontrolled arbitrary substitution. All the UI's spacing/
# sizing math was tuned against SF Pro Text's metrics, so this doesn't
# guarantee pixel-identical layout on every system, but it keeps every font
# in the fallback chain visually close enough that things stay readable and
# roughly aligned instead of overflowing/misaligning like a random fallback
# font can.
UI_FONT_FAMILIES = ["SF Pro Text", "Inter", "Noto Sans", "sans-serif"]

SUPPORTED_EXTENSIONS = {".mp3", ".flac", ".m4a", ".mp4", ".ogg", ".oga", ".wav", ".wma", ".aac"}
COVER_SIZE = 125
CARD_SIZE = QSize(139, 207)  # +16px over the original 191 - room for a title to wrap to 2 lines
GRID_SIZE = QSize(151, 217)  # grown by the same +16px, keeping the original 10px spacing buffer
# Bigger, more prominent cards for Home shelves specifically, matching the
# YT Music reference - Library/Pinned/search results all keep using the
# full CARD_SIZE above unchanged. AlbumCardWidget scales its cover/text/
# badges proportionally from whatever size it's given (~1.58x here).
HOME_CARD_SIZE = QSize(220, 327)
HOME_GRID_SIZE = QSize(232, 337)  # same 12px spacing buffer relationship as CARD_SIZE -> GRID_SIZE
# A fixed ~12% bump over CARD_SIZE/GRID_SIZE for Artist view specifically -
# tried computing an exact per-window-width stretch instead (scaling tiles
# to fill the row's width to the pixel), but that meant rebuilding the grid
# (and re-kicking the background photo fetcher) on every tab visit and
# window resize, which was fragile enough to be worth abandoning for
# something this simple. Doesn't perfectly eliminate the rightmost margin
# on every window size, just narrows it - see AlbumCardWidget, which scales
# everything inside a card (cover, fonts, badge) proportionally from
# whatever size it's given.
ARTIST_CARD_SIZE = QSize(156, 232)
ARTIST_GRID_SIZE = QSize(169, 243)
ARTIST_COVER_SIZE = 140  # matches the ~1.12x scale AlbumCardWidget derives from ARTIST_CARD_SIZE.width()
ARTIST_DETAIL_PHOTO_SIZE = 132  # the bigger photo shown in the artist detail panel above the filtered album grid
# How long cached artist-detail data is trusted before re-fetching -
# separate windows since listener/scrobble counts climb daily and are
# worth checking often, while a bio is close to static and re-fetching it
# on the same short cycle would just be a wasted network call almost every
# time. Same underlying artist.getinfo call returns both together
# regardless (see ArtistInfoFetcher) - these just control *when* that call
# is worth making and *which* half of a stale cache entry actually gets
# overwritten with the fresh response, not two separate requests.
ARTIST_STATS_MAX_AGE_SECONDS = 1 * 86400
ARTIST_BIO_MAX_AGE_SECONDS = 90 * 86400
ORG_NAME = "RoPlayer"
APP_NAME = "RoPlayer"
APP_VERSION = "1.2.3"
APP_REPO_URL = "https://github.com/rohanisawesome/RoPlayer"

# --------------------------------------------------------------------------
# Last.fm application identity.
#
# This identifies THIS APPLICATION to Last.fm, not any individual user -
# it's normal and expected for open-source scrobblers to ship these in
# public source (Quod Libet, Clementine, mpdscribble, etc. all do this).
# Per-user auth happens separately: each person authorizes via their
# browser and gets their own private session key (stored locally via
# QSettings, never committed to source).
#
# Get your own pair at: https://www.last.fm/api/account/create
# --------------------------------------------------------------------------
LASTFM_API_KEY = "903a1f689f6f7eca4c254a6efc3e7806"
LASTFM_API_SECRET = "3bf3a47d2e3c16f06c1129fb5a665b93"


# --------------------------------------------------------------------------
# Tag / cover-art helpers
# --------------------------------------------------------------------------
def extract_cover_bytes(raw_audio) -> Optional[bytes]:
    if raw_audio is None:
        return None
    try:
        for key in raw_audio.keys():
            if key.startswith("APIC"):
                return raw_audio[key].data
        if "covr" in raw_audio:
            return bytes(raw_audio["covr"][0])
        pictures = getattr(raw_audio, "pictures", None)
        if pictures:
            return pictures[0].data
    except Exception:
        pass
    return None

def read_track_tags(path: str):
    artist, album, year, cover_bytes = "Unknown Artist", None, 9999, None
    try:
        raw_audio = MutagenFile(path)
        cover_bytes = extract_cover_bytes(raw_audio)
        easy_audio = MutagenFile(path, easy=True)
        tags = easy_audio.tags if easy_audio and easy_audio.tags else {}
        if "artist" in tags:
            artist = str(tags["artist"][0])
        if "album" in tags:
            album = str(tags["album"][0])
        date_value = tags.get("date") or tags.get("originaldate")
        if date_value:
            match = re.search(r"\d{4}", str(date_value[0]))
            if match:
                year = int(match.group(0))
    except Exception:
        pass
    return artist.strip(), (album.strip() if album else None), year, cover_bytes

def read_track_title(path: str) -> Optional[str]:
    # Lighter than read_track_tags() - just the embedded title tag,
    # skipping cover art extraction (which needs a separate, heavier
    # MutagenFile(path) call) since this runs once per TRACK during a
    # scan, not once per album. Falls back to the filename (handled by
    # the caller) for files with no title tag - e.g. downloaded/renamed
    # files that were never actually tagged with one.
    try:
        easy_audio = MutagenFile(path, easy=True)
        tags = easy_audio.tags if easy_audio and easy_audio.tags else {}
        if "title" in tags:
            title = str(tags["title"][0]).strip()
            if title:
                return title
    except Exception:
        pass
    return None

# Downloaders (yt-dlp and similar) often swap characters that Windows forbids in
# filenames - < > : " / \ | ? * - for visually-similar fullwidth Unicode punctuation
# so the title can still round-trip through a filename. Most UI fonts don't ship a
# glyph for those fullwidth forms, so they render as a missing-glyph box even though
# the "real" character is right there. Map them back to normal ASCII for display.
_FILENAME_SAFE_CHAR_MAP = str.maketrans({
    "\uFF1C": "<",   # fullwidth less-than sign
    "\uFF1E": ">",   # fullwidth greater-than sign
    "\uFF1A": ":",   # fullwidth colon
    "\uFF02": "\"",  # fullwidth quotation mark
    "\uFF0F": "/",   # fullwidth solidus
    "\uFF3C": "\\",  # fullwidth reverse solidus
    "\uFF5C": "|",   # fullwidth vertical line
    "\uFF1F": "?",   # fullwidth question mark
    "\uFF0A": "*",   # fullwidth asterisk
})

def clean_track_name(filename: str) -> str:
    name, _ = os.path.splitext(filename)
    name = re.sub(r"^\d+[\s\-_.]*", "", name)
    name = name.translate(_FILENAME_SAFE_CHAR_MAP)
    return name.replace("_", " ").strip() or filename

def simplify_multi_artist_credit(artist: str, max_before_simplifying: int = 4, keep: int = 2) -> str:
    # Used for the album grid display only (not scrobbling, MPRIS, or
    # anything else that cares about the exact real credit) - a tag with
    # a long list of featured/collaborating artists was a common cause of
    # album cards needing to wrap/truncate at all, so simplifying it here
    # reduces how often that's ever needed in the first place.
    #
    # "feat."/"ft."/"featuring" reliably marks a guest credit rather than
    # being part of the main artist's own name, so it's always safe to
    # treat as a separate name. Splitting on commas/slashes/semicolons/
    # ampersands too, but only actually simplifying once there are QUITE
    # a few segments (more than max_before_simplifying) - a single comma
    # or ampersand is more likely to just be part of one band's own name
    # (e.g. "Earth, Wind & Fire") than a genuine list, so this stays
    # deliberately conservative about how eagerly it splits.
    if not artist:
        return artist
    parts = re.split(r"\s*(?:,|/|;|&|\bfeat\.?\b|\bfeaturing\b|\bft\.?\b)\s*", artist, flags=re.IGNORECASE)
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) > max_before_simplifying:
        return ", ".join(parts[:keep])
    return artist

# \b before the group, not just after - without a LEADING boundary too,
# "ft" (or "feat") matches as a mere substring anywhere it's followed by a
# word boundary, not just when it's actually its own standalone word. That
# silently truncated any artist name ending in "ft" - "Taylor Swift" became
# "Taylor Swi", "Microsoft" became "Microso", "Croft" became "Cro" - since
# the end of the string right after "...ft" also satisfies a trailing \b.
_FEATURED_CREDIT_SPLIT_RE = re.compile(r"\s*[,\(\[]*\s*\b(?:feat\.?|featuring|ft\.?)\b", re.IGNORECASE)

def primary_artist_name(artist: str) -> str:
    # Buckets a featured-artist credit ("Baby Keem feat. Brent Faiyaz")
    # under the main artist ("Baby Keem") - used for Artist view grouping
    # specifically. Deliberately narrower than simplify_multi_artist_credit()
    # above (display-only, and conservative about splitting on plain
    # commas/ampersands too, since those are often just part of one act's
    # own name - "Earth, Wind & Fire" being the classic example) - this
    # only ever splits on an explicit "feat."/"featuring"/"ft." credit,
    # which reliably marks a guest rather than co-billing, so it's always
    # safe to group under regardless of how many segments there are.
    if not artist:
        return artist
    primary = _FEATURED_CREDIT_SPLIT_RE.split(artist, maxsplit=1)[0].strip()
    return primary or artist.strip()

_TRACK_TITLE_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")

def normalize_track_title(title: str) -> str:
    # Used to match a track name from Last.fm's global top-tracks list
    # against this person's own local library - the two rarely agree on
    # punctuation/casing/parenthetical tags exactly ("Happier" vs
    # "Happier (Bonus Track)", curly vs straight apostrophes, etc.), so
    # comparing on a stripped-down "letters and numbers only" form is far
    # more forgiving than an exact string match while still being
    # specific enough not to conflate two different songs.
    if not title:
        return ""
    stripped = re.sub(r"\(.*?\)|\[.*?\]", "", title.lower())
    return _TRACK_TITLE_NORMALIZE_RE.sub("", stripped)

def write_json_atomic(path: str, data) -> None:
    # Write to a temp file, flush it to disk, then swap it in - a crash or
    # power cut mid-save leaves the old file intact instead of a half-written
    # one. Raises OSError like a plain open() would.
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


_LRC_TIME_TAG = re.compile(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_META_TAG = re.compile(r"^\[([a-zA-Z]+):(.*)\]$")


def parse_lrc(text: str):
    """Parse .lrc/.txt lyrics. Returns (lines, synced): lines is a list of
    (timestamp_ms, text) sorted by time; synced is False when the file has no
    timestamps at all (plain lyrics - shown static, nothing highlighted)."""
    offset_ms = 0
    stamped, plain = [], []
    last_ts = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        meta = _LRC_META_TAG.match(line)
        if meta and not _LRC_TIME_TAG.match(line):
            # Header tags like [ar:Artist] [ti:Title] [offset:+250] - not lyrics.
            if meta.group(1).lower() == "offset":
                try:
                    offset_ms = int(meta.group(2).strip())
                except ValueError:
                    pass
            continue
        times = []
        pos = 0
        while True:
            # A line can carry several timestamps: [00:12.00][01:30.00]chorus
            m = _LRC_TIME_TAG.match(line, pos)
            if not m:
                break
            minutes, seconds, frac = m.groups()
            # The fraction is a decimal: .5 = 500ms, .50 = 500ms, .500 = 500ms
            frac_ms = int(frac.ljust(3, "0")) if frac else 0
            times.append(int(minutes) * 60000 + int(seconds) * 1000 + frac_ms)
            pos = m.end()
        lyric = line[pos:].strip()
        plain.append(lyric)
        if times:
            for ts in times:
                stamped.append((ts, lyric))
            last_ts = max(times)
        elif stamped:
            # Untimed line inside a synced file - keep it with the line before.
            stamped.append((last_ts, lyric))
    if stamped:
        # Positive [offset:] means the lyrics should show up sooner.
        lines = sorted(((max(0, ts - offset_ms), t) for ts, t in stamped), key=lambda x: x[0])
        return lines, True
    return [(0, t) for t in plain if t], False


def read_text_file_any_encoding(path: str) -> str:
    # Lyrics files from the internet are often not UTF-8 (Windows-1252 etc.).
    with open(path, "rb") as f:
        data = f.read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def format_time(ms: int) -> str:
    seconds = int((ms / 1000) % 60)
    minutes = int(ms / 60000)
    return f"{minutes}:{seconds:02d}"


def format_stat_count(raw: str) -> str:
    # Last.fm's stats come back as plain digit strings ("3300000") -
    # rendered compactly ("3.3M") to match how Last.fm's own site shows
    # them, rather than a long unbroken run of digits.
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return "—"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


class ClickAnywhereSliderStyle(QProxyStyle):
    # By default, QSlider only starts a drag if you click exactly on the
    # handle - clicking elsewhere on the groove just jumps the handle to
    # that spot, but doesn't let you continue dragging from there. This
    # makes a left-click anywhere on the slider both jump AND immediately
    # grab the handle for dragging, like most volume/seek sliders behave.
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return int(Qt.MouseButton.LeftButton.value)
        return super().styleHint(hint, option, widget, returnData)



# --------------------------------------------------------------------------
# Background Worker Engines (Scanner & Last.FM)
# --------------------------------------------------------------------------
class LastfmWorker(QThread):
    status_msg = pyqtSignal(str)
    task_finished = pyqtSignal(bool, str)
    # 9 = invalid session key (fixed by logging in again), 11 = service
    # offline, 16 = temporary error, 29 = rate limit exceeded.
    RETRYABLE_ERROR_CODES = (9, 11, 16, 29)

    def __init__(self, method_type, params, secret, session_key=None):
        super().__init__()
        self.method_type = method_type  # "scrobble", "nowplaying", etc.
        self.initial_params = params if isinstance(params, dict) else {}
        self.secret = secret
        self.session_key = session_key
        # Set when a failure is temporary (offline, timeout, Last.fm down,
        # rate-limited, expired session) - scrobbles that fail this way
        # get saved and resent later instead of being thrown away.
        self.retryable = False

    def run(self):
        settings = QSettings(ORG_NAME, APP_NAME)
        api_key = LASTFM_API_KEY
        api_secret = LASTFM_API_SECRET
        saved_sk = settings.value("lfm_sk", "").strip()

        if not api_key or not api_secret or api_secret == "PUT_YOUR_LASTFM_API_SECRET_HERE":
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
            "auth.getMobileSession": "auth",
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
            req.add_header("User-Agent", "RoPlayer/2.0")

            with urllib.request.urlopen(req, timeout=6) as response:
                resp_data = json.loads(response.read().decode("utf-8"))

                if "error" in resp_data:
                    error_msg = resp_data.get("message", "API Error")
                    self.retryable = resp_data.get("error") in self.RETRYABLE_ERROR_CODES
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
                    else:
                        print(f"[Last.fm Log] Successfully executed API call: {action_name}")
                        self.task_finished.emit(True, action_name)

        except urllib.error.HTTPError as e:
            try:
                error_body = json.loads(e.read().decode("utf-8"))
                error_msg = error_body.get("message", f"HTTP {e.code}: {e.reason}")
                error_code = error_body.get("error", "?")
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

    def run(self):
        for name in self.artist_names:
            if self._stop_requested:
                return
            image_bytes = self._fetch_one(name)
            if image_bytes and not self._stop_requested:
                self.image_fetched.emit(name, image_bytes)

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
            req = urllib.request.Request(search_url, headers={"User-Agent": "RoPlayer/1.0"})
            with urllib.request.urlopen(req, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            results = data.get("data") or []
            if not results:
                return None

            exact_matches = [r for r in results if r.get("name", "").strip().lower() == name.strip().lower()]
            candidates = exact_matches or results
            best = max(candidates, key=lambda r: r.get("nb_fan", 0) or 0)

            # "big" (500x500), not "medium" (250x250) - this same cached
            # photo now also backs the larger artist-detail panel photo,
            # not just the small grid tile, so it needs more resolution
            # headroom before scaling starts looking soft.
            picture_url = best.get("picture_big") or best.get("picture_medium") or best.get("picture")
            if not picture_url:
                return None
            img_req = urllib.request.Request(picture_url, headers={"User-Agent": "RoPlayer/1.0"})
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
            req = urllib.request.Request(url, headers={"User-Agent": "RoPlayer/1.0"})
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
                req = urllib.request.Request(url, headers={"User-Agent": "RoPlayer/1.0"})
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
                req = urllib.request.Request(url, headers={"User-Agent": "RoPlayer/1.0"})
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


# Last.FM Connection Management Dialog UI
# --------------------------------------------------------------------------
class LastfmLoginDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configure Last.fm Scrobbler")
        self.setFixedSize(380, 260)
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
        else:
            self.connect_btn.setVisible(False)
            self.confirm_btn.setVisible(False)
            self.toggle_cb.setEnabled(True)
            self.logout_btn.setEnabled(True)

            is_enabled = self.settings.value("lfm_scrobble_enabled", "true") == "true"

            self.toggle_cb.blockSignals(True)
            self.toggle_cb.setChecked(is_enabled)
            self.toggle_cb.blockSignals(False)

            if is_enabled:
                self.status_lbl.setText("Scrobbling enabled")
                self.status_lbl.setStyleSheet("color: #2ECC71; font-weight: bold;")
            else:
                self.status_lbl.setText("Scrobbling disabled")
                self.status_lbl.setStyleSheet("color: #E74C3C; font-weight: bold;")

    def handle_toggle_changed(self, state):
        try:
            is_checked = self.toggle_cb.isChecked()
            self.settings.setValue("lfm_scrobble_enabled", "true" if is_checked else "false")
            QTimer.singleShot(0, self.refresh_ui_state)
        except Exception as e:
            print(f"Error handling toggle: {e}")

    def process_logout(self):
        self.settings.remove("lfm_sk")
        self.pending_token = None
        QTimer.singleShot(0, self.refresh_ui_state)

    def start_authorization(self):
        """Step 1: fetch a request token, then send the user to Last.fm to authorize it."""
        self.status_lbl.setText("Requesting authorization link...")
        self.status_lbl.setStyleSheet("color: #FFFFFF; font-weight: bold;")
        self.connect_btn.setEnabled(False)
        self._auth_in_progress = True

        params = {"method": "auth.getToken"}
        self.worker = LastfmWorker("get_token", params, LASTFM_API_SECRET)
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
        self.worker = LastfmWorker("get_session", params, LASTFM_API_SECRET)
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


# --------------------------------------------------------------------------
# Settings dialog
# --------------------------------------------------------------------------
class _DialogTitleBar(QWidget):
    # Same drag-to-move behavior as the main window's CustomTitleBar (see
    # that class), scaled down for a dialog - no search box/options
    # button, since those are Library-specific and don't belong on a
    # settings window's own header.
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DialogTitleBar")
        self.setFixedHeight(42)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            window_handle = self.window().windowHandle()
            if window_handle is not None:
                window_handle.startSystemMove()
        super().mousePressEvent(event)


class SettingsLinkButton(QPushButton):
    # A plain QPushButton's :pressed QSS state is an instant, static
    # color swap - this adds the same quick fading white click-pulse
    # AlbumCardWidget uses elsewhere in this file for tactile "yep, that
    # registered" feedback, layered on top of the button's own normal
    # rendering via paintEvent.
    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._pulse = 0.0
        self._pulse_anim = QPropertyAnimation(self, b"pulseValue", self)
        self._pulse_anim.setDuration(260)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.clicked.connect(self._play_click_pulse)

    def _get_pulse(self) -> float:
        return self._pulse

    def _set_pulse(self, value: float):
        self._pulse = value
        self.update()

    pulseValue = pyqtProperty(float, fget=_get_pulse, fset=_set_pulse)

    def _play_click_pulse(self):
        self._pulse_anim.stop()
        self._pulse = 1.0
        self._pulse_anim.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._pulse > 0.0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(90 * self._pulse)))
            painter.drawRoundedRect(self.rect(), 8, 8)
            painter.end()


class SettingsDialog(QDialog):
    # A sidebar + stacked content area - Preferences holds actual toggles,
    # Statistics is a read-only fun-facts summary (see get_fun_stats on
    # the main window), About is static informational content.
    # Same red as WinCloseButton's hover state elsewhere in this app - and
    # what the actual bundled app icon (a red circle) already is - rather
    # than introducing a second, unrelated accent color just for this
    # dialog.
    _ACCENT = "#E5484D"

    def __init__(self, app_icon_pixmap: Optional[QPixmap], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setFixedSize(800, 460)
        # Frameless, with its own title bar built below - a native OS
        # title bar (what a plain QDialog gets by default) looks
        # visually disconnected from the rest of this app, which never
        # uses one.
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setStyleSheet(f"""
            QDialog {{ background-color: #17191f; border: 1px solid rgba(255,255,255,0.1); }}
            QWidget#DialogTitleBar {{
                background-color: rgba(255, 255, 255, 0.03);
                border-bottom: 1px solid rgba(255, 255, 255, 0.06);
            }}
            QLabel#DialogTitleBarText {{ font-size: 13px; font-weight: 700; color: rgba(255,255,255,0.85); }}
            QLabel#DialogLogoMark {{
                background-color: {self._ACCENT};
                border-radius: 7px;
                font-size: 13px;
                font-weight: 700;
                color: rgba(255,255,255,0.85);
            }}
            QPushButton#DialogCloseButton {{
                background-color: transparent;
                border: none;
                border-radius: 6px;
                padding: 0px;
                font-size: 15px;
                font-weight: 600;
                color: rgba(255,255,255,0.7);
            }}
            QPushButton#DialogCloseButton:hover {{ background-color: {self._ACCENT}; color: #FFFFFF; }}
            QLabel {{ color: #FFFFFF; }}
            QWidget#SettingsSidebar {{
                background-color: #121317;
                border-right: 1px solid rgba(255,255,255,0.06);
            }}
            QListWidget {{
                background-color: transparent;
                border: none;
                outline: none;
                padding: 12px 6px;
            }}
            QListWidget::item {{
                color: rgba(255,255,255,0.55);
                font-weight: 600;
                font-size: 12px;
                padding: 11px 12px;
                border: none;
                border-radius: 8px;
            }}
            QListWidget::item:hover {{
                background-color: rgba(255,255,255,0.05);
                color: rgba(255,255,255,0.8);
            }}
            QListWidget::item:selected {{
                background-color: rgba(229, 72, 77, 0.16);
                color: #FFFFFF;
            }}
            QWidget#SettingsSidebarFooter {{
                border-top: 1px solid rgba(255,255,255,0.06);
            }}
            QLabel#SettingsSidebarFooterIcon {{
                background-color: {self._ACCENT};
                border-radius: 5px;
                font-size: 10px;
                font-weight: 700;
                color: rgba(255,255,255,0.85);
            }}
            QLabel#SettingsSidebarFooterTitle {{ font-size: 11px; font-weight: 700; color: rgba(255,255,255,0.6); }}
            QLabel#SettingsSidebarFooterVersion {{ font-size: 10px; font-weight: 500; color: rgba(255,255,255,0.35); }}
            QLabel#SettingsSectionLabel {{
                font-size: 10px;
                font-weight: 800;
                color: rgba(255,255,255,0.35);
            }}
            QPushButton#SettingsLinkButton {{
                background-color: rgba(255,255,255,0.05);
                border: 1px solid rgba(255,255,255,0.08);
                border-radius: 8px;
                padding: 8px 12px;
                text-align: left;
                font-weight: 600;
                font-size: 12px;
                color: rgba(255,255,255,0.9);
            }}
            QPushButton#SettingsLinkButton:hover {{
                background-color: rgba(255,255,255,0.14);
            }}
            QLineEdit#SettingsTextInput {{
                background-color: rgba(255,255,255,0.05);
                border: 1px solid rgba(255,255,255,0.1);
                border-radius: 8px;
                padding: 7px 10px;
                font-size: 12px;
                color: #FFFFFF;
            }}
            QLineEdit#SettingsTextInput:focus {{
                border: 1px solid rgba(255,255,255,0.3);
            }}
            QCheckBox#PreferenceToggle {{
                spacing: 0px;
            }}
            QCheckBox#PreferenceToggle::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 5px;
                border: 1px solid rgba(255,255,255,0.25);
                background-color: rgba(255,255,255,0.04);
            }}
            QCheckBox#PreferenceToggle::indicator:hover {{
                border: 1px solid rgba(255,255,255,0.4);
            }}
            QCheckBox#PreferenceToggle::indicator:checked {{
                background-color: {self._ACCENT};
                border: 1px solid {self._ACCENT};
            }}
        """)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        outer_layout.addWidget(self._build_title_bar())

        body = QWidget(self)
        layout = QHBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_sidebar(app_icon_pixmap))

        self._content_stack = QStackedWidget(self)
        self._content_stack.addWidget(self._wrap_settings_page(self._build_preferences_page()))
        self._content_stack.addWidget(self._wrap_settings_page(self._build_statistics_page()))
        self._content_stack.addWidget(self._wrap_settings_page(self._build_about_page(app_icon_pixmap)))
        self._sidebar_list.currentRowChanged.connect(self._content_stack.setCurrentIndex)
        layout.addWidget(self._content_stack, stretch=1)

        outer_layout.addWidget(body, stretch=1)

        # Frameless windows (FramelessWindowHint above) aren't reliably
        # auto-centered over their parent by every window manager the way
        # a normally-decorated dialog would be - left uncentered, this
        # could end up positioned off to one side, with the main window
        # visible/overlapping around it instead of properly behind a
        # centered dialog. Centering explicitly here doesn't depend on
        # any particular window manager's own placement behavior.
        if parent is not None:
            parent_geo = parent.frameGeometry()
            x = parent_geo.x() + (parent_geo.width() - self.width()) // 2
            y = parent_geo.y() + (parent_geo.height() - self.height()) // 2
            self.move(max(0, x), max(0, y))

    def _build_sidebar(self, app_icon_pixmap: Optional[QPixmap]) -> QWidget:
        # A nav list plus a small branded footer underneath, rather than
        # just the list on its own - with only a handful of entries, a
        # bare list left most of this column empty air with nothing
        # anchoring the bottom of it, which is what actually read as
        # "off"/unfinished rather than any single element being
        # technically broken. The footer gives that space a reason to be
        # there instead of trying to force the list to fill it.
        container = QWidget(self)
        container.setObjectName("SettingsSidebar")
        container.setFixedWidth(212)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)

        # Preferences first - it's the actionable page (toggles that
        # actually change something); Statistics and About are both
        # read-only, so they trail behind it rather than either one being
        # the default landing page.
        self._sidebar_list = QListWidget(container)
        self._sidebar_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # QSS margin/spacing on ::item isn't reliably honored by a list
        # view's item delegate the way it is on an ordinary box widget -
        # setSpacing() is the real, dependable way to put visual daylight
        # between rows here, which is what the rounded-pill selection
        # highlight (see the stylesheet) actually needs to not look like
        # it's crowding the row below it.
        self._sidebar_list.setSpacing(4)
        for icon, text in (("\u2699", "Preferences"), ("\U0001F4CA", "Statistics"), ("\u2139", "About")):
            item = QListWidgetItem(self._sidebar_list)
            item.setSizeHint(QSize(0, 40))
            self._sidebar_list.setItemWidget(item, self._build_sidebar_nav_row(icon, text))
        self._sidebar_list.setCurrentRow(0)
        container_layout.addWidget(self._sidebar_list, stretch=1)

        footer = QWidget(container)
        footer.setObjectName("SettingsSidebarFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 12, 16, 12)
        footer_layout.setSpacing(10)

        footer_icon = QLabel(footer)
        footer_icon.setObjectName("SettingsSidebarFooterIcon")
        footer_icon.setFixedSize(26, 26)
        footer_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if app_icon_pixmap is not None and not app_icon_pixmap.isNull():
            footer_icon.setPixmap(app_icon_pixmap.scaled(
                26, 26, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            ))
        else:
            footer_icon.setText("\u266a")
        footer_layout.addWidget(footer_icon)

        footer_text_col = QVBoxLayout()
        footer_text_col.setSpacing(0)
        footer_title = QLabel("RoPlayer", footer)
        footer_title.setObjectName("SettingsSidebarFooterTitle")
        footer_version = QLabel(f"v{APP_VERSION}", footer)
        footer_version.setObjectName("SettingsSidebarFooterVersion")
        footer_text_col.addWidget(footer_title)
        footer_text_col.addWidget(footer_version)
        footer_layout.addLayout(footer_text_col)
        footer_layout.addStretch(1)

        container_layout.addWidget(footer)
        return container

    def _build_sidebar_nav_row(self, icon: str, text: str) -> QWidget:
        # A real per-row widget (separate icon label + text label),
        # rather than an icon character prefixed directly into the
        # item's own plain text - each label sizes independently here,
        # so there's no risk of one glyph's font metrics throwing off the
        # whole row's height the way mixing them into one text run did.
        # Text-style symbols (no emoji variation selector), so they still
        # render with the same plain font as everything else rather than
        # pulling in a separate color-emoji font with its own line-height.
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(10)
        icon_lbl = QLabel(icon, row)
        icon_lbl.setFixedWidth(16)
        icon_lbl.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.7); background: transparent; border: none;")
        text_lbl = QLabel(text, row)
        text_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: rgba(255,255,255,0.85); background: transparent; border: none;")
        layout.addWidget(icon_lbl)
        layout.addWidget(text_lbl)
        layout.addStretch(1)
        return row

    def _wrap_settings_page(self, page: QWidget) -> QWidget:
        # Shared margins for every sidebar page, so each _build_*_page()
        # method only has to build its own content, not repeat the same
        # QVBoxLayout/margins boilerplate.
        wrapper = QWidget(self)
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(24, 20, 24, 20)
        wrapper_layout.addWidget(page)
        return wrapper

    def _build_title_bar(self) -> QWidget:
        bar = _DialogTitleBar(self)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(14, 6, 10, 6)
        bar_layout.setSpacing(10)

        logo_mark = QLabel("\u266a", bar)
        logo_mark.setObjectName("DialogLogoMark")
        logo_mark.setFixedSize(26, 26)
        logo_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar_layout.addWidget(logo_mark)

        title_lbl = QLabel("Settings", bar)
        title_lbl.setObjectName("DialogTitleBarText")
        bar_layout.addWidget(title_lbl)
        bar_layout.addStretch(1)

        close_btn = QPushButton("\u00d7", bar)
        close_btn.setObjectName("DialogCloseButton")
        close_btn.setFixedSize(30, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.clicked.connect(self.reject)
        bar_layout.addWidget(close_btn)

        return bar

    def _build_preferences_page(self) -> QWidget:
        page = QWidget(self)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(14)

        heading = QLabel("Preferences", page)
        heading.setStyleSheet("font-size: 15px; font-weight: 800; color: rgba(255,255,255,0.95);")
        page_layout.addWidget(heading)

        section_lbl = QLabel("GENERAL", page)
        section_lbl.setObjectName("SettingsSectionLabel")
        page_layout.addWidget(section_lbl)

        card, card_layout = self._build_card_container()

        row = QHBoxLayout()
        row.setSpacing(10)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_lbl = QLabel("Fan-favorite flame badge", card)
        title_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent; border: none;")
        desc_lbl = QLabel(
            "Shows a \U0001F525 next to whichever album is each artist's most-listened-to "
            "on Last.fm, in the Artist view.", card
        )
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.5); background: transparent; border: none;")
        text_col.addWidget(title_lbl)
        text_col.addWidget(desc_lbl)
        row.addLayout(text_col, stretch=1)

        # Reads/writes the main window's own persisted preference
        # directly (self.parent() - SettingsDialog is always opened with
        # the main window as its parent, see open_settings_dialog) rather
        # than duplicating a second QSettings-backed copy of the same
        # flag here.
        main_window = self.parent()
        checkbox = QCheckBox(card)
        checkbox.setObjectName("PreferenceToggle")
        checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        checkbox.setChecked(bool(main_window and main_window.show_trending_badge))
        checkbox.toggled.connect(self._on_trending_badge_toggled)
        row.addWidget(checkbox, alignment=Qt.AlignmentFlag.AlignTop)

        card_layout.addLayout(row)
        page_layout.addWidget(card)
        page_layout.addStretch(1)

        return self._wrap_in_scroll_area(page)

    def _on_trending_badge_toggled(self, checked: bool):
        main_window = self.parent()
        if main_window is None:
            return
        main_window.show_trending_badge = checked
        main_window.settings.setValue("show_trending_badge", "true" if checked else "false")
        # The Artist view itself only actually picks this up once the
        # dialog closes (see open_settings_dialog) - this dialog is
        # modal, so nothing behind it is visible to update live anyway.

    def _build_statistics_page(self) -> QWidget:
        # A lightweight, read-only "Wrapped"-style summary, built fresh
        # every time this dialog opens from the main window's own
        # get_fun_stats() - nothing here is cached or stored separately,
        # so it's always exactly as current as play_history.jsonl is.
        # Wrapped in a scroll area (same smooth wheel-scroll as the Home
        # page - see ControlledScrollArea) since there's more here than
        # the dialog's fixed 460px height can show at once.
        main_window = self.parent()
        stats = main_window.get_fun_stats() if main_window is not None else {}

        content = QWidget(self)
        page_layout = QVBoxLayout(content)
        page_layout.setContentsMargins(0, 0, 6, 4)
        page_layout.setSpacing(14)

        heading = QLabel("Statistics", content)
        heading.setStyleSheet("font-size: 15px; font-weight: 800; color: rgba(255,255,255,0.95);")
        page_layout.addWidget(heading)

        if not stats.get("total_plays"):
            section_lbl = QLabel("ALL TIME", content)
            section_lbl.setObjectName("SettingsSectionLabel")
            page_layout.addWidget(section_lbl)
            empty_card, empty_layout = self._build_card_container()
            empty_lbl = QLabel(
                "Nothing tracked yet \u2014 play a few songs and check back here.", empty_card
            )
            empty_lbl.setWordWrap(True)
            empty_lbl.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.6); background: transparent; border: none;")
            empty_layout.addWidget(empty_lbl)
            page_layout.addWidget(empty_card)
            page_layout.addStretch(1)
            return self._wrap_in_scroll_area(content)

        # --- All time --------------------------------------------------
        section_lbl = QLabel("ALL TIME", content)
        section_lbl.setObjectName("SettingsSectionLabel")
        page_layout.addWidget(section_lbl)

        tiles_row = QHBoxLayout()
        tiles_row.setSpacing(10)
        tiles_row.addWidget(self._build_stat_tile(str(stats["total_plays"]), "Total Plays"), stretch=1)
        tiles_row.addWidget(self._build_stat_tile(
            main_window._format_total_duration(stats["total_listening_ms"]), "Time Listened"
        ), stretch=1)
        tiles_row.addWidget(self._build_stat_tile(str(stats["unique_tracks"]), "Unique Tracks"), stretch=1)
        page_layout.addLayout(tiles_row)

        # --- Your Favorites ----------------------------------------------
        favorites_card, favorites_layout = self._build_card_container()
        favorites_title = QLabel("Your Favorites", favorites_card)
        favorites_title.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent; border: none;")
        favorites_layout.addWidget(favorites_title)

        favorite_rows = []
        if stats.get("top_track"):
            title, artist, count = stats["top_track"]
            favorite_rows.append(("Most Played Song", f"{title} \u2014 {artist}", count))
        if stats.get("top_artist"):
            name, count = stats["top_artist"]
            favorite_rows.append(("Most Played Artist", name, count))
        if stats.get("top_album"):
            title, artist, count = stats["top_album"]
            favorite_rows.append(("Most Played Album", f"{title} \u2014 {artist}", count))

        for i, (caption, text, count) in enumerate(favorite_rows):
            if i > 0:
                divider = QFrame(favorites_card)
                divider.setFrameShape(QFrame.Shape.HLine)
                divider.setStyleSheet("background-color: rgba(255,255,255,0.06); border: none; max-height: 1px;")
                favorites_layout.addWidget(divider)
            favorites_layout.addLayout(self._build_favorite_row(favorites_card, caption, text, count))

        page_layout.addWidget(favorites_card)

        # --- Listening habits --------------------------------------------
        habits_lbl = QLabel("LISTENING HABITS", content)
        habits_lbl.setObjectName("SettingsSectionLabel")
        page_layout.addWidget(habits_lbl)

        habits_row = QHBoxLayout()
        habits_row.setSpacing(10)
        if stats.get("busiest_day"):
            busiest_date, busiest_count = stats["busiest_day"]
            habits_row.addWidget(
                self._build_stat_tile(str(busiest_count), f"Busiest Day ({busiest_date})"), stretch=1
            )
        else:
            habits_row.addWidget(self._build_stat_tile("\u2014", "Busiest Day"), stretch=1)
        streak = stats["longest_streak_days"]
        habits_row.addWidget(
            self._build_stat_tile(str(streak), "Longest Streak"), stretch=1
        )
        habits_row.addWidget(
            self._build_stat_tile(f"{stats['avg_plays_per_day']:.1f}", "Plays Per Day"), stretch=1
        )
        page_layout.addLayout(habits_row)

        # --- Your library ----------------------------------------------
        library_lbl = QLabel("YOUR LIBRARY", content)
        library_lbl.setObjectName("SettingsSectionLabel")
        page_layout.addWidget(library_lbl)

        library_row = QHBoxLayout()
        library_row.setSpacing(10)
        library_row.addWidget(self._build_stat_tile(str(stats["library_album_count"]), "Albums"), stretch=1)
        library_row.addWidget(self._build_stat_tile(str(stats["library_artist_count"]), "Artists"), stretch=1)
        library_row.addWidget(self._build_stat_tile(str(stats["library_track_count"]), "Tracks"), stretch=1)
        page_layout.addLayout(library_row)

        # --- Leaderboards ------------------------------------------------
        if stats["top_tracks"] or stats["top_artists"] or stats["top_albums"]:
            leaderboards_lbl = QLabel("LEADERBOARDS", content)
            leaderboards_lbl.setObjectName("SettingsSectionLabel")
            page_layout.addWidget(leaderboards_lbl)

            if stats["top_tracks"]:
                entries = [(title, artist, count) for title, artist, count in stats["top_tracks"]]
                page_layout.addWidget(self._build_leaderboard_card("Top Songs", entries))
            if stats["top_artists"]:
                entries = [(name, None, count) for name, count in stats["top_artists"]]
                page_layout.addWidget(self._build_leaderboard_card("Top Artists", entries))
            if stats["top_albums"]:
                entries = [(title, artist, count) for title, artist, count in stats["top_albums"]]
                page_layout.addWidget(self._build_leaderboard_card("Top Albums", entries))

        # --- Footer -----------------------------------------------------
        if stats.get("tracking_since_ts"):
            since_text = time.strftime("%b %d, %Y", time.localtime(stats["tracking_since_ts"]))
            days = max(0, (int(time.time()) - stats["tracking_since_ts"]) // 86400)
            footer_lbl = QLabel(
                f"Tracking your listening since {since_text} \u2014 {days} day{'s' if days != 1 else ''} and counting.",
                content,
            )
            footer_lbl.setWordWrap(True)
            footer_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.4);")
            page_layout.addWidget(footer_lbl)

        page_layout.addStretch(1)
        return self._wrap_in_scroll_area(content)

    def _wrap_in_scroll_area(self, content: QWidget) -> QWidget:
        scroll_area = ControlledScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(content)
        return scroll_area

    def _build_stat_tile(self, value: str, label: str) -> QWidget:
        # A small "Wrapped"-style number tile - the same accent-bordered
        # card shell as everything else in this dialog (_build_card_
        # container), just tighter spacing and a big number instead of a
        # paragraph of text.
        card, card_layout = self._build_card_container()
        card_layout.setSpacing(2)
        value_lbl = QLabel(value, card)
        value_lbl.setWordWrap(True)
        value_lbl.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {self._ACCENT}; background: transparent; border: none;")
        label_lbl = QLabel(label.upper(), card)
        label_lbl.setWordWrap(True)
        label_lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: rgba(255,255,255,0.45); background: transparent; border: none;")
        card_layout.addWidget(value_lbl)
        card_layout.addWidget(label_lbl)
        return card

    def _build_favorite_row(self, container: QWidget, caption: str, text: str, count: int) -> QVBoxLayout:
        # One "Your Favorites" entry: a small caption + play-count badge
        # on top, the actual title/artist text underneath - wrapped
        # rather than elided, since a long track/album title paired with
        # its artist can easily run past this card's width.
        col = QVBoxLayout()
        col.setSpacing(2)

        caption_row = QHBoxLayout()
        caption_lbl = QLabel(caption.upper(), container)
        caption_lbl.setStyleSheet("font-size: 10px; font-weight: 800; color: rgba(255,255,255,0.4); background: transparent; border: none;")
        count_lbl = QLabel(f"{count}\u00d7 played", container)
        count_lbl.setStyleSheet(f"font-size: 10px; font-weight: 800; color: {self._ACCENT}; background: transparent; border: none;")
        caption_row.addWidget(caption_lbl)
        caption_row.addStretch(1)
        caption_row.addWidget(count_lbl)
        col.addLayout(caption_row)

        text_lbl = QLabel(text, container)
        text_lbl.setWordWrap(True)
        text_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #FFFFFF; background: transparent; border: none;")
        col.addWidget(text_lbl)
        return col

    def _build_leaderboard_card(self, heading: str, entries: list) -> QWidget:
        # entries: [(main_text, sub_text_or_None, count), ...], already
        # ranked and capped at 5 by get_fun_stats - this just lays out
        # whatever it's handed, numbered from 1.
        card, card_layout = self._build_card_container()
        title_lbl = QLabel(heading, card)
        title_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent; border: none;")
        card_layout.addWidget(title_lbl)

        for i, (main_text, sub_text, count) in enumerate(entries, start=1):
            if i > 1:
                divider = QFrame(card)
                divider.setFrameShape(QFrame.Shape.HLine)
                divider.setStyleSheet("background-color: rgba(255,255,255,0.06); border: none; max-height: 1px;")
                card_layout.addWidget(divider)
            card_layout.addLayout(self._build_leaderboard_row(card, i, main_text, sub_text, count))

        return card

    def _build_leaderboard_row(self, container: QWidget, rank: int, main_text: str,
                                sub_text: Optional[str], count: int) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        rank_lbl = QLabel(str(rank), container)
        rank_lbl.setFixedWidth(16)
        rank_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rank_color = self._ACCENT if rank == 1 else "rgba(255,255,255,0.4)"
        rank_lbl.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {rank_color}; background: transparent; border: none;")
        row.addWidget(rank_lbl, alignment=Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        main_lbl = QLabel(main_text, container)
        main_lbl.setWordWrap(True)
        main_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #FFFFFF; background: transparent; border: none;")
        text_col.addWidget(main_lbl)
        if sub_text:
            sub_lbl = QLabel(sub_text, container)
            sub_lbl.setWordWrap(True)
            sub_lbl.setStyleSheet("font-size: 10px; color: rgba(255,255,255,0.45); background: transparent; border: none;")
            text_col.addWidget(sub_lbl)
        row.addLayout(text_col, stretch=1)

        count_lbl = QLabel(f"{count}\u00d7", container)
        count_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: rgba(255,255,255,0.55); background: transparent; border: none;")
        row.addWidget(count_lbl, alignment=Qt.AlignmentFlag.AlignTop)
        return row

    def _build_about_page(self, app_icon_pixmap: Optional[QPixmap]) -> QWidget:
        page = QWidget(self)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(14)

        heading = QLabel("About", page)
        heading.setStyleSheet("font-size: 15px; font-weight: 800; color: rgba(255,255,255,0.95);")
        page_layout.addWidget(heading)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(14)
        cards_row.addWidget(self._build_app_info_card(app_icon_pixmap), stretch=1)
        cards_row.addWidget(self._build_credits_card(), stretch=1)
        page_layout.addLayout(cards_row)
        page_layout.addStretch(1)

        return page

    def _build_card_container(self) -> tuple:
        # Shared shell for both About cards - accent-colored left border,
        # dark panel background, matching the app's general card language.
        # Scoped to #SettingsCard specifically, not a bare "QWidget { }" -
        # an unscoped type selector here cascades down to *every* child
        # widget (including the link buttons below), silently overriding
        # their own :hover styling from this dialog's stylesheet with the
        # card's flat background/border instead.
        card = QWidget(self)
        card.setObjectName("SettingsCard")
        card.setStyleSheet(f"""
            QWidget#SettingsCard {{
                background-color: rgba(255,255,255,0.03);
                border: 1px solid rgba(255,255,255,0.06);
                border-left: 2px solid {self._ACCENT};
                border-radius: 8px;
            }}
        """)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(10)
        return card, card_layout

    def _open_repo_url(self, suffix: str = ""):
        webbrowser.open(APP_REPO_URL + suffix)

    def _build_app_info_card(self, app_icon_pixmap: Optional[QPixmap]) -> QWidget:
        card, card_layout = self._build_card_container()

        top_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("RoPlayer", card)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 800; background: transparent; border: none;")
        version_lbl = QLabel(f"v{APP_VERSION}", card)
        version_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45); background: transparent; border: none;")
        title_col.addWidget(title_lbl)
        title_col.addWidget(version_lbl)
        top_row.addLayout(title_col)
        top_row.addStretch(1)

        if app_icon_pixmap is not None and not app_icon_pixmap.isNull():
            icon_lbl = QLabel(card)
            icon_lbl.setFixedSize(40, 40)
            icon_lbl.setScaledContents(True)
            rounded = app_icon_pixmap.scaled(
                80, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            icon_lbl.setPixmap(rounded)
            icon_lbl.setStyleSheet("background: transparent; border: none; border-radius: 20px;")
            top_row.addWidget(icon_lbl)
        card_layout.addLayout(top_row)

        divider = QFrame(card)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"background-color: {self._ACCENT}; border: none; max-height: 1px;")
        card_layout.addWidget(divider)

        # Current year only, not a range starting from some guessed launch
        # date this dialog has no way to actually know.
        copyright_lbl = QLabel(f"Copyright \u00a9 {time.strftime('%Y')} Rohan", card)
        copyright_lbl.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.75); background: transparent; border: none;")
        card_layout.addWidget(copyright_lbl)

        disclaimer_lbl = QLabel("This program comes with absolutely no warranty.", card)
        disclaimer_lbl.setWordWrap(True)
        disclaimer_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45); background: transparent; border: none;")
        card_layout.addWidget(disclaimer_lbl)

        card_layout.addStretch(1)

        website_btn = SettingsLinkButton("Open website", card)
        website_btn.setObjectName("SettingsLinkButton")
        website_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        website_btn.clicked.connect(lambda: self._open_repo_url())
        card_layout.addWidget(website_btn)

        return card

    def _build_credits_card(self) -> QWidget:
        card, card_layout = self._build_card_container()

        title_lbl = QLabel("Credits", card)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 800; background: transparent; border: none;")
        card_layout.addWidget(title_lbl)

        subtitle_lbl = QLabel("People and project links.", card)
        subtitle_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45); background: transparent; border: none;")
        card_layout.addWidget(subtitle_lbl)

        divider = QFrame(card)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"background-color: {self._ACCENT}; border: none; max-height: 1px;")
        card_layout.addWidget(divider)

        created_row = QHBoxLayout()
        created_label = QLabel("Created by", card)
        created_label.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.55); background: transparent; border: none;")
        created_value = QLabel("Rohan", card)
        created_value.setStyleSheet("font-size: 12px; font-weight: 700; color: #FFFFFF; background: transparent; border: none;")
        created_row.addWidget(created_label)
        created_row.addSpacing(6)
        created_row.addWidget(created_value)
        created_row.addStretch(1)
        card_layout.addLayout(created_row)

        card_layout.addStretch(1)

        source_btn = SettingsLinkButton("Source code", card)
        source_btn.setObjectName("SettingsLinkButton")
        source_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        source_btn.clicked.connect(lambda: self._open_repo_url())
        card_layout.addWidget(source_btn)

        # "Report an Issue" rather than a "Contributors" link - this is a
        # solo project as of this dialog being written, so a contributors
        # page would just be empty; a real, useful link to the repo's
        # issue tracker isn't.
        issues_btn = SettingsLinkButton("Report an Issue", card)
        issues_btn.setObjectName("SettingsLinkButton")
        issues_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        issues_btn.clicked.connect(lambda: self._open_repo_url("/issues"))
        card_layout.addWidget(issues_btn)

        return card


# --------------------------------------------------------------------------
# Smooth Scrolling List View Helper
# --------------------------------------------------------------------------
class ControlledScrollListWidget(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._scroll_target = None
        self._scroll_animation = None

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        slow_delta = int(delta * 0.25)
        if abs(slow_delta) < 1 and delta != 0:
            slow_delta = 1 if delta > 0 else -1

        bar = self.verticalScrollBar()
        # Accumulate onto a running target rather than the bar's current
        # (possibly mid-animation) value, so scrolling several times in
        # quick succession keeps building smoothly on top of itself
        # instead of the animation restarting from wherever it happens to
        # currently be.
        base = self._scroll_target if self._scroll_target is not None else bar.value()
        target = max(bar.minimum(), min(bar.maximum(), base - slow_delta))
        self._scroll_target = target

        if self._scroll_animation is not None and self._scroll_animation.state() == QPropertyAnimation.State.Running:
            self._scroll_animation.stop()

        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(220)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.finished.connect(self._on_scroll_animation_finished)
        self._scroll_animation = anim
        anim.start()

    def _on_scroll_animation_finished(self):
        self._scroll_target = None


class ControlledScrollArea(QScrollArea):
    # Same smooth animated wheel-scroll as ControlledScrollListWidget above -
    # duplicated rather than shared via a mixin, since QScrollArea and
    # QListWidget don't share a convenient common base beyond
    # QAbstractScrollArea (which is what verticalScrollBar() actually comes
    # from), and PyQt multiple inheritance across two different QWidget
    # subclasses isn't worth the risk for ~20 lines of logic.
    def __init__(self, parent=None):
        super().__init__(parent)
        self._scroll_target = None
        self._scroll_animation = None

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        slow_delta = int(delta * 0.25)
        if abs(slow_delta) < 1 and delta != 0:
            slow_delta = 1 if delta > 0 else -1

        bar = self.verticalScrollBar()
        base = self._scroll_target if self._scroll_target is not None else bar.value()
        target = max(bar.minimum(), min(bar.maximum(), base - slow_delta))
        self._scroll_target = target

        if self._scroll_animation is not None and self._scroll_animation.state() == QPropertyAnimation.State.Running:
            self._scroll_animation.stop()

        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(220)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.finished.connect(self._on_scroll_animation_finished)
        self._scroll_animation = anim
        anim.start()

    def _on_scroll_animation_finished(self):
        self._scroll_target = None


class CenteredColumnWidget(QWidget):
    # Centers its content within a target maximum width by computing
    # explicit left/right margins on every resize, rather than the more
    # "normal" Qt approach of sandwiching a max-width child between two
    # stretch spacers in an outer QHBoxLayout - that relies on the child's
    # sizeHint/size-policy correctly reporting "wants to be as wide as
    # possible", which in practice wasn't producing symmetric margins
    # here. Explicit margin math is simpler to reason about and verify.
    def __init__(self, target_width: int, parent=None):
        super().__init__(parent)
        self.target_width = target_width

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_margins()

    def update_margins(self):
        layout = self.layout()
        if layout is None or self.width() <= 0:
            return
        margins = layout.contentsMargins()
        side_margin = max(20, (self.width() - self.target_width) // 2)
        layout.setContentsMargins(side_margin, margins.top(), side_margin, margins.bottom())


class CenteredGridColumnWidget(CenteredColumnWidget):
    # Same margin-centering idea as CenteredColumnWidget above, but for a
    # card grid rather than a fixed-width column of text/content - the
    # "ideal" width isn't one constant, it's however many whole columns of
    # cell_width actually fit in the current width, recomputed the same
    # way on every resize (a wider window centers a wider, more-columns
    # block, rather than being capped at some fixed max column count
    # forever). Used for Artist view specifically: tried actually
    # stretching the cards themselves to fill the row exactly instead of
    # centering the leftover space, but that meant recomputing card sizes
    # (and everything that depends on them - font sizes, the background
    # photo fetcher) on a schedule tied to widget geometry timing that
    # turned out to be genuinely unreliable. This is pure layout math with
    # no such side effects, so it can safely just recompute on every
    # resize without any of that risk.
    def __init__(self, cell_width: int, spacing: int, parent=None):
        super().__init__(target_width=cell_width, parent=parent)
        self.cell_width = cell_width
        self.spacing = spacing

    def update_margins(self):
        layout = self.layout()
        if layout is None or self.width() <= 0:
            return
        columns = max(1, (self.width() + self.spacing) // (self.cell_width + self.spacing))
        content_width = columns * self.cell_width + (columns - 1) * self.spacing
        margins = layout.contentsMargins()
        side_margin = max(0, (self.width() - content_width) // 2)
        layout.setContentsMargins(side_margin, margins.top(), side_margin, margins.bottom())


class RollingStatLabel(QWidget):
    # A single line of text that "rolls" vertically into place - like an
    # odometer digit - whenever its value changes, instead of just
    # swapping the text instantly. Used for the artist page's "Your
    # Stats" numbers (see _refresh_artist_your_stats), which now update
    # live while that artist's page is open (see the hook in
    # _maybe_log_play) rather than only once, on first opening the page.
    #
    # Two QLabels stacked at different y-offsets inside a fixed-height
    # container: the old value slides up and out while the new one
    # slides up into its place from just below - Qt clips both to this
    # widget's own bounds for free, since a child positioned outside its
    # parent's rect is simply not painted there.
    def __init__(self, parent=None, object_name: str = "", height: int = 26, width: Optional[int] = None,
                 auto_width: bool = False,
                 alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter):
        super().__init__(parent)
        self.setFixedHeight(height)
        self._auto_width = auto_width
        if width is not None:
            # Used for a lone full-width stat (e.g. the "Plays" tile) -
            # not used together with auto_width, which manages its own
            # width instead (see set_value).
            self.setFixedWidth(width)
        self._current_text = ""
        self._anim_group: Optional[QParallelAnimationGroup] = None

        self._front_label = QLabel("", self)
        self._back_label = QLabel("", self)
        for label in (self._front_label, self._back_label):
            if object_name:
                label.setObjectName(object_name)
            label.setAlignment(alignment)
            label.setGeometry(0, 0, 0, height)
        self._back_label.hide()

    def _content_width(self, text: str) -> int:
        return QFontMetrics(self._front_label.font()).horizontalAdvance(text) + 2

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._front_label.resize(self.width(), self.height())
        if not self._back_label.isVisible():
            self._back_label.resize(self.width(), self.height())

    def set_value(self, text: str, animate: bool = True):
        if text == self._current_text:
            return
        had_previous_value = bool(self._current_text)
        previous_text = self._current_text
        self._current_text = text

        # Finalizes anything already mid-flight rather than layering a
        # new roll on top of one that hasn't finished - QAbstractAnimation
        # .stop() doesn't emit finished(), so without manually forcing
        # the same front/back swap _on_roll_finished normally does, an
        # interrupted roll would leave the front label stuck showing a
        # stale value forever (its swap never happens) every time a new
        # value arrives faster than the previous roll's 320ms. Done
        # before any width change below so _front_label/_back_label are
        # already settled by the time this resizes them.
        if self._anim_group is not None:
            self._anim_group.stop()
            self._anim_group = None
            self._on_roll_finished()

        if self._auto_width:
            # Keeps this roller's box exactly as wide as whatever it's
            # actually showing (widest of the outgoing/incoming value
            # while a roll is in flight, so neither gets clipped mid-
            # transition) - a fixed guess-sized box instead leaves an
            # awkward, uneven gap on whichever side isn't the text's
            # alignment edge once the real digit count turns out shorter
            # than the guess. Used by RollingDurationLabel, which sits
            # these between static "hr"/"min" labels on both sides.
            needed = self._content_width(text)
            if had_previous_value and animate:
                needed = max(needed, self._content_width(previous_text))
            self.setFixedWidth(needed)

        if not had_previous_value or not animate:
            # Nothing to transition from yet (first time this artist's
            # stats have ever loaded) - or the caller explicitly asked
            # for no animation - so just show it directly.
            self._front_label.setText(text)
            self._front_label.move(0, 0)
            self._back_label.hide()
            return

        height = self.height()
        self._back_label.setText(text)
        self._back_label.setGeometry(0, height, self.width(), height)
        self._back_label.show()

        outgoing = QPropertyAnimation(self._front_label, b"pos", self)
        outgoing.setDuration(320)
        outgoing.setStartValue(QPoint(0, 0))
        outgoing.setEndValue(QPoint(0, -height))
        outgoing.setEasingCurve(QEasingCurve.Type.OutCubic)

        incoming = QPropertyAnimation(self._back_label, b"pos", self)
        incoming.setDuration(320)
        incoming.setStartValue(QPoint(0, height))
        incoming.setEndValue(QPoint(0, 0))
        incoming.setEasingCurve(QEasingCurve.Type.OutCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(outgoing)
        group.addAnimation(incoming)
        group.finished.connect(self._on_roll_finished)
        self._anim_group = group
        group.start()

    def _on_roll_finished(self):
        # The label that just rolled in becomes "front" (parked at
        # y=0); the old one is recycled as the next round's "back"
        # label, hidden and ready to roll in from below again next time.
        self._front_label, self._back_label = self._back_label, self._front_label
        self._back_label.hide()
        self._back_label.move(0, self.height())
        self._anim_group = None


class RollingDurationLabel(QWidget):
    # Compound "X hr Y min" (or just "Y min" under an hour) duration
    # display where the hours and minutes segments roll independently
    # (each is its own RollingStatLabel) - so a minutes-only change
    # (39 -> 40) only animates the minutes digits, not an unchanged
    # hours number sliding along with it for no real reason. Used for
    # the artist page's live "Time Listened" tile.
    def __init__(self, parent=None, object_name: str = "", height: int = 26):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)

        # Each roller sizes its own box to exactly fit whatever digits
        # it's currently showing (see RollingStatLabel's auto_width) -
        # a fixed guess-sized box was leaving an uneven, awkward gap on
        # one side or the other any time the real digit count came in
        # shorter than the guess.
        self._hours_roller = RollingStatLabel(self, object_name=object_name, height=height, auto_width=True)
        self._hours_unit = QLabel("hr", self)
        if object_name:
            self._hours_unit.setObjectName(object_name)
        self._minutes_roller = RollingStatLabel(self, object_name=object_name, height=height, auto_width=True)
        self._minutes_unit = QLabel("min", self)
        if object_name:
            self._minutes_unit.setObjectName(object_name)

        layout.addWidget(self._hours_roller)
        layout.addWidget(self._hours_unit)
        layout.addWidget(self._minutes_roller)
        layout.addWidget(self._minutes_unit)
        layout.addStretch(1)

        self._hours_roller.hide()
        self._hours_unit.hide()
        self._has_hours = False

    def set_duration_ms(self, total_ms: int, animate: bool = True):
        total_seconds = total_ms // 1000
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60

        show_hours = hours > 0
        if show_hours != self._has_hours:
            # Whether the hours segment appears at all just changed
            # (crossing from 59 to 60 minutes, or the very first display
            # for this artist) - there's no sensible "previous value" to
            # roll from in either case, so this one transition is always
            # instant; only ordinary minute-to-minute (or hour-to-hour)
            # ticks from here on actually animate.
            self._hours_roller.set_value(str(hours), animate=False)
            self._hours_roller.setVisible(show_hours)
            self._hours_unit.setVisible(show_hours)
            self._has_hours = show_hours
        elif show_hours:
            self._hours_roller.set_value(str(hours), animate=animate)

        self._minutes_roller.set_value(str(minutes), animate=animate)


class AutoHeightIconGrid(ControlledScrollListWidget):
    # A QListWidget in icon-grid mode that sizes itself to fit exactly as
    # many rows as its content needs, instead of either scrolling (like
    # the main album_grid) or expanding to fill whatever space the layout
    # gives it. Used for the pinned-albums strip: it should only be as
    # tall as it needs to be, with the *main* library grid underneath it
    # taking all the remaining space. Column count depends on available
    # width, so the height gets recomputed on every resize - same reason
    # TwoLineHeadingLabel recomputes its wrap on resize elsewhere in this
    # file.
    def __init__(self, parent=None, max_rows: Optional[int] = None):
        super().__init__(parent)
        # Caps how tall this can grow - beyond that it scrolls internally
        # (via the wheelEvent already inherited from
        # ControlledScrollListWidget) instead of pushing the real library
        # grid further and further down as more things get pinned.
        self.max_rows = max_rows

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_height()

    def update_height(self):
        count = self.count()
        if count == 0:
            self.setFixedHeight(0)
            return

        available_width = self.viewport().width()
        if available_width <= 0:
            # Not laid out yet - this runs the first time during startup,
            # before the window has ever been shown/sized, so the real
            # width isn't known. Computing against a stale/zero width here
            # would badly undercount columns (often down to just 1),
            # wildly overcounting rows and swallowing most of the panel's
            # height until the next real resize happened to fix it -
            # defer instead of guessing wrong.
            QTimer.singleShot(0, self.update_height)
            return

        grid = self.gridSize()
        spacing = self.spacing()

        # Prefer asking Qt directly which row it actually placed the last
        # item on, rather than recomputing columns ourselves from
        # available_width - a manual "columns = available_width //
        # cell_width" calculation and Qt's own internal icon-mode
        # column-fitting can disagree by a few pixels (the same class of
        # mismatch that caused the wheel-scroll bug elsewhere in this
        # file), and disagreeing by even one column is enough to reserve
        # height for a whole extra row here. That row then renders
        # completely empty - only visible as a blank gap once a real row
        # happens to fill exactly to the edge, which is why this only
        # ever showed up intermittently rather than looking broken all
        # the time.
        last_rect = self.visualItemRect(self.item(count - 1))
        if last_rect.height() > 0 and grid.height() > 0:
            rows = round(last_rect.y() / grid.height()) + 1
        else:
            # Qt hasn't actually positioned items yet (e.g. right after
            # addItem() but before a layout pass has run) - fall back to
            # the manual estimate for this one call; the next real
            # update_height() (resize, or another addItem-triggered call)
            # will correct it once Qt's own layout has caught up.
            columns = max(1, (available_width + spacing) // (grid.width() + spacing))
            rows = -(-count // columns)  # ceil division, no float rounding surprises

        if self.max_rows is not None:
            rows = min(rows, self.max_rows)
        self.setFixedHeight(rows * grid.height() + spacing)

    def wheelEvent(self, event):
        # This widget is sized to exactly fit its own content (see
        # update_height above), so it normally has nothing of its own to
        # scroll - the *shared* scroll area wrapping it and album_grid
        # (see _build_album_panel) is what's actually meant to scroll.
        # ControlledScrollListWidget.wheelEvent (inherited) always accepts
        # the event though, which - with nothing to scroll - was silently
        # swallowing every wheel event over the album cards themselves
        # instead of letting it bubble up to that outer scroll area.
        #
        # Gated on max_rows being set, not just "is bar.maximum() nonzero" -
        # only a deliberately-capped grid (the pinned-albums strip) is ever
        # meant to have genuine internal overflow. An auto-height grid
        # (max_rows=None) is sized to fit ALL its content via
        # update_height(), so it should never have real overflow of its
        # own - but a few pixels of rounding mismatch between that manual
        # column/row math and Qt's own internal layout engine can still
        # leave its scrollbar with a tiny (a handful of px) nonzero range.
        # Checking bar.maximum() > bar.minimum() alone was true for that
        # leftover sliver too, so the grid was quietly consuming (and
        # animating!) a couple of invisible pixels of its own hidden-
        # scrollbar "scroll" on every wheel tick, and since it always
        # accepted the event once that fired, the event never reached the
        # real scroll area beneath it - which read on screen as "scrolls
        # about 2px, then does nothing further."
        bar = self.verticalScrollBar()
        if self.max_rows is not None and bar.maximum() > bar.minimum():
            super().wheelEvent(event)
        else:
            event.ignore()


class HorizontalShelfList(ControlledScrollListWidget):
    # A single row of cards that scrolls horizontally rather than
    # wrapping onto further rows - used for Home shelves. Wrapping (like
    # AutoHeightIconGrid, which Pinned Albums uses) doesn't read as a
    # "shelf" the way a real horizontal strip does; this is deliberately
    # a different, simpler widget rather than adding a wrap/no-wrap mode
    # to that one, since the two behave quite differently (fixed-height
    # multi-row vs. fixed-height single-row+horizontal-scroll).
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setFlow(QListWidget.Flow.LeftToRight)
        self.setWrapping(False)
        self.setGridSize(HOME_GRID_SIZE)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setSpacing(12)
        self.setWordWrap(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(HOME_GRID_SIZE.height() + 6)
        self._page_anim = None

    def wheelEvent(self, event):
        # Deliberately does nothing - only the paging arrows (page_by)
        # move a shelf horizontally now. This used to redirect vertical
        # wheel motion into horizontal scrolling, but that meant it
        # accepted (swallowed) every wheel event over any shelf, so
        # scrolling down the Home page never reached the outer scroll
        # area wrapping the whole page - which, since shelves cover most
        # of the visible area, made it hard to scroll down at all.
        # Ignoring it here lets it propagate up to that outer scroll area
        # instead, same fix as AutoHeightIconGrid.wheelEvent uses for the
        # same underlying reason.
        event.ignore()

    def page_by(self, direction: int):
        # direction: -1 for the previous page, +1 for the next.
        bar = self.horizontalScrollBar()
        page = max(HOME_GRID_SIZE.width(), self.viewport().width())
        target = max(bar.minimum(), min(bar.maximum(), bar.value() + direction * page))

        if self._page_anim is not None and self._page_anim.state() == QPropertyAnimation.State.Running:
            self._page_anim.stop()

        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(280)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.start()
        self._page_anim = anim  # keep a reference so it isn't GC'd mid-animation


class NowPlayingListWidget(ControlledScrollListWidget):
    # Draws its own "now playing" pill highlight behind whichever track
    # row is currently playing, and bolds that row's text - instead of
    # relying on native Qt selection styling for either. QSS can't animate
    # a background-color change, so native ::item:selected could only ever
    # jump the highlight instantly; this is what lets it glide smoothly
    # down to the next track when playback advances instead.
    BASE_PIXEL_SIZE = 13  # pinned so the whole list has a known, consistent text size

    def __init__(self, parent=None):
        super().__init__(parent)
        self._now_playing_row = -1
        self._highlight_visible = False
        self._highlight_y = 0.0
        self._highlight_anim: Optional[QVariantAnimation] = None
        self._swept_rows: list[int] = []

    def clear(self):
        # A clear() means whatever row indices we were tracking no longer
        # mean anything (the list is about to be repopulated with a
        # different album's tracks) - reset so a stale highlight can't
        # carry over onto the wrong row.
        self._now_playing_row = -1
        self._highlight_visible = False
        self._swept_rows = []
        if self._highlight_anim is not None and self._highlight_anim.state() == QVariantAnimation.State.Running:
            self._highlight_anim.stop()
        super().clear()

    def _set_bold(self, row: int, is_bold: bool):
        item = self.item(row) if 0 <= row < self.count() else None
        if item is None:
            return
        font = item.font()
        font.setWeight(QFont.Weight.Bold if is_bold else QFont.Weight.Normal)
        item.setFont(font)

    def set_now_playing_row(self, row: int, animate: bool = True):
        previous_row = self._now_playing_row
        previous_item = self.item(previous_row) if 0 <= previous_row < self.count() else None
        # Capture where the highlight actually is on screen right now
        # (before anything changes) as the animation's start point, rather
        # than trusting a possibly-stale cached position.
        start_y = self.visualItemRect(previous_item).y() if previous_item is not None else None

        if self._highlight_anim is not None and self._highlight_anim.state() == QVariantAnimation.State.Running:
            self._highlight_anim.stop()

        # A previous sweep might have left a row bold partway through it
        # (e.g. skipping tracks quickly) - clear anything left over from
        # that before starting a new one, other than whatever's about to
        # become the new now-playing row.
        for r in self._swept_rows:
            if r != row:
                self._set_bold(r, False)
        self._swept_rows = []

        self._now_playing_row = row
        new_item = self.item(row) if 0 <= row < self.count() else None

        if new_item is None:
            self._set_bold(previous_row, False)
            self._highlight_visible = False
            self.viewport().update()
            return

        self.scrollToItem(new_item, QAbstractItemView.ScrollHint.EnsureVisible)
        target_y = float(self.visualItemRect(new_item).y())

        if not animate or start_y is None or previous_row == row:
            self._set_bold(previous_row, False)
            self._set_bold(row, True)
            self._highlight_y = target_y
            self._highlight_visible = True
            self.viewport().update()
            return

        # Every row between the old and new now-playing row - not just
        # those two - gets its bold moment as the highlight visually
        # sweeps across it, same rule applied consistently regardless of
        # how many tracks are being skipped over at once.
        lo, hi = (previous_row, row) if previous_row < row else (row, previous_row)
        affected_rows = [r for r in range(lo, hi + 1) if 0 <= r < self.count()]
        self._swept_rows = affected_rows

        row_height = self.visualItemRect(new_item).height() or 1
        lo_item = self.item(lo)
        lo_row_y = self.visualItemRect(lo_item).y() if lo_item is not None else start_y

        self._highlight_visible = True
        anim = QVariantAnimation(self)
        anim.setDuration(260)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def _apply(t, start_y=start_y, target_y=target_y, lo=lo, hi=hi,
                   lo_row_y=lo_row_y, row_height=row_height, affected_rows=affected_rows):
            self._highlight_y = start_y + (target_y - start_y) * t
            self.viewport().update()

            # Which row is the highlight currently centered over? Bold
            # that one, un-bold every other row in the swept range - so a
            # multi-track skip lights up each row in turn on the way past,
            # the same as a single adjacent transition just does it once.
            virtual_row = lo + (self._highlight_y - lo_row_y) / row_height
            current_row = max(lo, min(hi, round(virtual_row)))

            for r in affected_rows:
                self._set_bold(r, r == current_row)

        def _on_finished():
            # Safety net so every swept row lands on its exact final
            # state even if a rounding quirk left one slightly off after
            # the last tweened frame.
            for r in affected_rows:
                self._set_bold(r, r == row)
            self._swept_rows = []

        anim.valueChanged.connect(_apply)
        anim.finished.connect(_on_finished)
        self._highlight_anim = anim
        anim.start()

    def paintEvent(self, event):
        if self._highlight_visible and 0 <= self._now_playing_row < self.count():
            item = self.item(self._now_playing_row)
            if item is not None:
                row_rect = self.visualItemRect(item)
                is_animating = (
                    self._highlight_anim is not None
                    and self._highlight_anim.state() == QVariantAnimation.State.Running
                )
                # Outside of an active transition, always draw from the
                # item's real current position (so scrolling the list keeps
                # the highlight glued to the right row) - only use the
                # animated value while actually sliding between rows.
                y = self._highlight_y if is_animating else row_rect.y()

                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 36))
                highlight_rect = QRectF(row_rect.x(), y, row_rect.width(), row_rect.height())
                painter.drawRoundedRect(highlight_rect, 8, 8)
                painter.end()
        super().paintEvent(event)


class LyricsListWidget(ControlledScrollListWidget):
    # The lyrics view always scrolls to center the *currently playing*
    # line in the middle of the box - so whatever leftover space is left
    # above/below it essentially never divides evenly into whole extra
    # lines (made worse by lines that wrap to two lines, and by the
    # active line itself being visibly bigger than the rest), routinely
    # leaving a line at the very top/bottom edge only partially visible,
    # cut off mid-character.
    #
    # Fixes this by actually shrinking the box's real height to the
    # nearest whole multiple of one line's height, rather than trying to
    # visually mask/fade the ragged edge (tried and abandoned - overlay
    # widgets never reliably repositioned themselves, and a fade still
    # left a visible partial line). body.addWidget() below passes
    # AlignVCenter so the layout centers this (now smaller than its full
    # allocated row) rather than pinning it to the top.
    def __init__(self, parent=None):
        super().__init__(parent)
        self._top_overhead = 0

    def set_top_overhead(self, px: int):
        # Height of whatever sits above this box within the same page
        # (the back-button row + layout spacing) - see resize_to_whole_lines.
        self._top_overhead = px

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_to_whole_lines()

    def resize_to_whole_lines(self):
        # Deliberately measured from the *page's* height, not this
        # widget's own current height - once this box's height is fixed
        # below, its own size stops reflecting "how much space is
        # actually available" and becomes a moving target chasing its own
        # tail. The page's size is governed by the surrounding
        # QStackedWidget instead, independent of anything done here.
        page = self.parentWidget()
        if page is None:
            return
        available = page.height() - self._top_overhead
        if available <= 0:
            return

        unit = QFontMetrics(QFont(UI_FONT_FAMILIES, 16, QFont.Weight.Medium)).height() + 12  # matches ::item margin-bottom
        if unit <= 0:
            return

        usable = (available // unit) * unit
        if usable <= 0:
            return
        self.setFixedHeight(usable)


# --------------------------------------------------------------------------
# Immediate Jump & Draggable Seek Slider
# --------------------------------------------------------------------------
class JumpSeekSlider(QSlider):
    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            click_ratio = event.position().x() / self.width()
            val = self.minimum() + ((self.maximum() - self.minimum()) * click_ratio)
            val = max(self.minimum(), min(self.maximum(), int(val)))
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
        super().mousePressEvent(event)


# --------------------------------------------------------------------------
# Manual corner resize grip
# --------------------------------------------------------------------------
class ManualSizeGrip(QWidget):
    # A from-scratch replacement for Qt's built-in QSizeGrip. That widget
    # tries to hand resizing off to the platform's native window-resize
    # support, which isn't reliably available for a frameless top-level
    # window on every Wayland/X11 compositor combination - when it isn't,
    # QSizeGrip just silently does nothing. This computes the new window
    # geometry by hand from raw mouse-drag deltas instead, so it works
    # identically regardless of what the compositor supports.
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self._drag_start_mouse = None
        self._drag_start_geometry = None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(255, 255, 255, 110))
        pen.setWidth(2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        w, h = self.width(), self.height()
        for offset in (4, 8, 12):
            painter.drawLine(w - offset, h - 2, w - 2, h - offset)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            self._drag_start_mouse = event.globalPosition().toPoint()
            self._drag_start_geometry = window.geometry()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_start_mouse is None:
            return
        window = self.window()
        delta = event.globalPosition().toPoint() - self._drag_start_mouse
        new_width = max(window.minimumWidth(), self._drag_start_geometry.width() + delta.x())
        new_height = max(window.minimumHeight(), self._drag_start_geometry.height() + delta.y())
        window.resize(new_width, new_height)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_mouse = None
            self._drag_start_geometry = None
            event.accept()


# --------------------------------------------------------------------------
# Custom frameless title bar
# --------------------------------------------------------------------------
class CustomTitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CustomTitleBar")
        self.setFixedHeight(46)
        self._drag_active = False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            window_handle = self.window().windowHandle()
            if window_handle is not None:
                window_handle.startSystemMove()
                self._drag_active = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_active = False
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            if window.isMaximized():
                window.showNormal()
            else:
                window.showMaximized()
        super().mouseDoubleClickEvent(event)


# --------------------------------------------------------------------------
# Fading Stacked Widget for Page Transitions
# --------------------------------------------------------------------------
class FadingStackedWidget(QStackedWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.fade_duration = 250  
        self._is_animating = False
        self._old_idx = -1
        self._new_idx = -1
        
        self.current_eff = None
        self.next_eff = None
        self.anim_current = None
        self.anim_next = None

    def currentIndex(self) -> int:
        # While a crossfade is running, the *real* QStackedWidget index
        # doesn't switch over until _animation_done() (right at the end of
        # the fade) - see the comment in setCurrentIndex() below for why
        # that's deliberate for the widget swap itself. But anything that
        # asks "which page is current?" right after calling
        # setCurrentIndex() - e.g. code that switches pages and then
        # immediately populates/queries that page - means the page it just
        # asked for, not whatever was showing before the fade started.
        # Reporting the intended target here (rather than the stale old
        # value) is what that calling code actually wants.
        if self._is_animating:
            return self._new_idx
        return super().currentIndex()

    def setCurrentIndex(self, index: int):
        if self.currentIndex() == index or self._is_animating:
            return
            
        self._old_idx = self.currentIndex()
        self._new_idx = index
        self._is_animating = True
        
        old_widget = self.widget(self._old_idx)
        if old_widget:
            # Whatever just triggered this switch may have changed this
            # page's own content moments earlier (rebuilding a grid,
            # clearing a filter, etc.) without Qt necessarily having
            # re-laid it out yet - that recalculation can be deferred to
            # the next paint cycle. Forcing it now, before the fade-out
            # starts compositing this page, avoids capturing it mid-
            # transition between its old and new content (which looked
            # like leftover/ghosted content bleeding through the fade).
            if old_widget.layout() is not None:
                old_widget.layout().activate()
            self.current_eff = QGraphicsOpacityEffect(old_widget)
            old_widget.setGraphicsEffect(self.current_eff)
            self.anim_current = QPropertyAnimation(self.current_eff, b"opacity")
            self.anim_current.setDuration(self.fade_duration)
            self.anim_current.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.anim_current.setStartValue(1.0)
            self.anim_current.setEndValue(0.0)
            
        new_widget = self.widget(self._new_idx)
        if new_widget:
            # QStackedLayout only ever gives real geometry to whichever page
            # is officially the *current* widget - every other page just
            # sits at whatever (essentially top-left/default) geometry it
            # had when added, until it becomes current for the first time.
            # We deliberately delay calling the real setCurrentIndex() until
            # the crossfade finishes (see _animation_done below), so the old
            # page can keep visibly fading out underneath the new one - but
            # that means a page's very first-ever fade-in shows it at that
            # stale geometry for the whole animation, then it visibly snaps
            # into place once _animation_done() finally makes it current.
            # Force it into the right spot up front so even the first time
            # looks correct.
            new_widget.setGeometry(self.rect())
            # Same reasoning as old_widget above - this page's content may
            # have just been updated too (see e.g. handle_artist_card_clicked/
            # close_artist_detail_view), so make sure its layout has
            # actually caught up before it starts fading in.
            if new_widget.layout() is not None:
                new_widget.layout().activate()

            self.next_eff = QGraphicsOpacityEffect(new_widget)
            new_widget.setGraphicsEffect(self.next_eff)
            
            self.anim_next = QPropertyAnimation(self.next_eff, b"opacity")
            self.anim_next.setDuration(self.fade_duration)
            self.anim_next.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.anim_next.setStartValue(0.0)
            self.anim_next.setEndValue(1.0)
            
            new_widget.show()
            new_widget.raise_()
            
        if self.anim_current:
            self.anim_current.start()
        if self.anim_next:
            self.anim_next.finished.connect(self._animation_done)
            self.anim_next.start()
        else:
            self._animation_done()

    def _animation_done(self):
        super().setCurrentIndex(self._new_idx)
        
        old_widget = self.widget(self._old_idx)
        if old_widget:
            old_widget.setGraphicsEffect(None)
            
        new_widget = self.widget(self._new_idx)
        if new_widget:
            new_widget.setGraphicsEffect(None)
            
        self.current_eff = None
        self.next_eff = None
        self.anim_current = None
        self.anim_next = None
        self._is_animating = False


# --------------------------------------------------------------------------
# Album card widget
# --------------------------------------------------------------------------
class AlbumCardWidget(QWidget):
    clicked = pyqtSignal()
    doubleClicked = pyqtSignal()
    rightClicked = pyqtSignal()
    # Emitted only for a playlist card (see dropEvent below) with the raw
    # QUrl list from the drop - resolving those into actual audio file
    # paths is the main window's job (_resolve_dropped_audio_paths), same
    # division of responsibility as every other AlbumCardWidget signal:
    # this widget just reports what happened, never touches app state.
    filesDropped = pyqtSignal(list)

    def __init__(self, pixmap: QPixmap, title: str, artist: str, parent=None, card_size: QSize = CARD_SIZE, is_mix: bool = False):
        super().__init__(parent)
        self.setFixedSize(card_size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAcceptDrops(True)

        self.mode = "album"
        self.album_key: Optional[str] = None
        self.track_path: Optional[str] = None
        # Set True by refresh_home_shelves() for cards living in a Home
        # shelf - Home has no track-list panel of its own (that lives on
        # the Library page), so a single click plays immediately instead
        # of just updating an off-screen "browsing" selection. See
        # handle_card_clicked/handle_card_double_clicked.
        self.plays_immediately_on_click = False

        self._selected = False
        self._hovered = False
        self._pinned = False
        # Separate from _selected below - _selected is "you're currently
        # browsing this album" (one at a time, follows clicks), while
        # this is "this album is what's actually playing" (follows
        # active_playing_album_key, can be a totally different album
        # than whatever you're currently browsing/clicked into).
        self._now_playing = False
        self._accent = QColor("#FFFFFF")

        # Scales proportionally from the default CARD_SIZE - Home shelves
        # use a smaller card_size than Library/Pinned/search results do,
        # and everything below (cover, text width, font sizes, badge)
        # needs to shrink with it rather than staying fixed and looking
        # oversized/cramped on a smaller card.
        scale = card_size.width() / CARD_SIZE.width()
        cover_size = max(24, round(COVER_SIZE * scale))
        margin = max(4, round(7 * scale))
        title_font_px = max(9, round(11 * scale))
        artist_font_px = max(8, round(10 * scale))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(max(3, round(6 * scale)))

        self.cover_label = QLabel(self)
        self.cover_label.setFixedSize(cover_size, cover_size)
        self.cover_label.setScaledContents(True)
        self.cover_label.setPixmap(pixmap)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.cover_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        # Text that's too wide for the card used to just get silently
        # clipped by the layout (not wrapped - word wrap was never on -
        # just cut off). Text that fits (on one line, or wrapped onto two)
        # is centered and completely static. Text that's still too long
        # even wrapped onto two lines shows a truncated, static ("...")
        # form by default - the full text is only ever revealed via a
        # slow scroll while actually hovering this specific card, not as
        # an ambient animation running on every long title all the time.
        text_viewport_width = card_size.width() - margin * 2

        # setPixelSize(), not the QFont(family, pointSize, weight)
        # constructor - pointSize and CSS's font-size:Npx are different
        # units (points vs. pixels, not interchangeable), and passing a
        # pixel value in as if it were a point size was quietly rendering
        # every title/artist label larger than intended, which is why
        # Library's wrapping broke too even though nothing about its own
        # sizing was supposed to change.
        title_font = QFont(UI_FONT_FAMILIES)
        title_font.setPixelSize(title_font_px)
        title_font.setWeight(QFont.Weight.Bold)
        title_style = "color: #FFFFFF; background: transparent;"
        title_viewport, self.title_lbl = self._make_title_label(title, title_style, text_viewport_width, title_font)
        layout.addWidget(title_viewport, alignment=Qt.AlignmentFlag.AlignHCenter)

        artist_font = QFont(UI_FONT_FAMILIES)
        artist_font.setPixelSize(artist_font_px)
        artist_font.setWeight(QFont.Weight.Normal)
        subtitle_style = "color: rgba(255,255,255,0.5); background: transparent;"
        if is_mix:
            # A mix/playlist's "artist" slot holds a description, not a
            # real name - unlike an actual artist credit, which reads
            # fine squeezed onto one truncated line, a description needs
            # to actually be readable. Same wrap-then-shorten tiers the
            # title uses (1 line if it fits, up to 2 if it doesn't, only
            # truncated with an ellipsis if even that isn't enough room),
            # just styled to match the dimmer, non-bold subtitle look
            # instead of the title's bold white.
            subtitle_viewport, self.artist_lbl = self._make_title_label(
                artist, subtitle_style, text_viewport_width, artist_font,
            )
            layout.addWidget(subtitle_viewport, alignment=Qt.AlignmentFlag.AlignHCenter)
        else:
            self.artist_lbl = self._make_artist_label(artist, subtitle_style, text_viewport_width, artist_font)
            layout.addWidget(self.artist_lbl, alignment=Qt.AlignmentFlag.AlignHCenter)

        # Small "fan favorite" flame indicator, shown just below the
        # artist name - a normal layout-managed row Qt positions reliably
        # on its own, not an absolutely-positioned overlay on the cover
        # art. An overlay badge took several attempts to land correctly
        # and still didn't end up where it was actually wanted - turns
        # out the intent was "below the text entirely", not "on the
        # artwork" at all, which a real layout row sidesteps needing to
        # guess at pixel coordinates for entirely. Hidden by default and
        # takes no space unless a card actually turns out to be trending
        # (see set_trending) - only ever true for the artist detail
        # view's fan-favorite-album lookup (see
        # filter_library_by_artist), nowhere else.
        self._trending_badge = QLabel("\U0001F525", self)
        self._trending_badge.setObjectName("TrendingBadge")
        self._trending_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        trending_font = QFont(UI_FONT_FAMILIES)
        trending_badge_px = max(16, round(20 * scale))
        trending_font.setPixelSize(trending_badge_px)
        self._trending_badge.setFont(trending_font)
        self._trending_badge.setContentsMargins(0, 0, 0, 0)
        # Emoji glyphs carry a lot of extra vertical whitespace above/
        # below the visible character at their font's natural line
        # height - capping the label's own height tightly to the pixel
        # size (rather than letting it size to the font's full line
        # height) is what keeps the gap to the artist name above it
        # looking intentional instead of oversized.
        self._trending_badge.setFixedHeight(round(trending_badge_px * 1.05))
        self._trending_badge.setVisible(False)
        layout.addWidget(self._trending_badge, alignment=Qt.AlignmentFlag.AlignRight)

        layout.addStretch(1)

        # Forces the layout to actually compute real child positions right
        # now, so cover_label.geometry() below reflects exactly where the
        # cover will really render - not a stale/zero rect from before the
        # layout's had a pass. The pin badge is positioned from this
        # ground-truth geometry rather than a parallel manual
        # recalculation of margin/cover_size, which is what let it drift
        # out of sync with where the cover actually ended up.
        layout.activate()
        cover_rect = self.cover_label.geometry()

        # A real child widget, not something drawn in paintEvent() - cover_label
        # above is also a child widget occupying this exact corner, and
        # child widgets always paint on top of their parent's own
        # paintEvent drawing, so a badge painted there would just get
        # silently covered up by the cover art underneath it. Created last
        # (after cover_label) so normal Qt sibling stacking order puts it
        # on top; raise_() below is just extra insurance.
        badge_size = max(14, round(20 * scale))
        self._pin_badge = QLabel("\u2605", self)
        self._pin_badge.setFixedSize(badge_size, badge_size)
        self._pin_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pin_badge.setStyleSheet(
            f"background-color: rgba(0, 0, 0, 150); color: #FFD166; "
            f"border-radius: {badge_size // 2}px; font-size: {max(8, round(11 * scale))}pt;"
        )
        self._pin_badge.move(cover_rect.right() - badge_size - 3, cover_rect.top() + 3)
        self._pin_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._pin_badge.setVisible(False)
        self._pin_badge.raise_()

        self._pulse = 0.0
        self._pulse_anim = QPropertyAnimation(self, b"pulseValue", self)
        self._pulse_anim.setDuration(260)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _make_artist_label(self, text: str, style: str, viewport_width: int, font: QFont) -> QLabel:
        # Simple static single line, ellipsized if it's too long to fit -
        # no animation. With simplify_multi_artist_credit() already
        # trimming down overly-long multi-artist credits before this ever
        # runs, actual overflow here should be rare.
        label = QLabel(self)
        label.setFont(font)
        label.setStyleSheet(style)
        label.setWordWrap(False)
        label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, viewport_width))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFixedWidth(viewport_width)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        return label

    def _make_title_label(self, text: str, style: str, viewport_width: int, font: QFont):
        # Two tiers, in order of preference:
        #   1. Fits on one line - fully static.
        #   2. Doesn't fit on one line - wrapped onto (at most) two lines
        #      and, if even that isn't enough room, shortened word by
        #      word with an ellipsis until what's left fits. Always fully
        #      static either way - no scrolling/sliding reveal of any
        #      kind. That was tried (both as a permanent effect and as a
        #      hover-only one) and consistently caused more problems than
        #      it solved, so the full title just isn't shown in the grid
        #      for the rare title long enough to need this - it's still
        #      visible in full wherever the album is actually opened.
        #
        # Measures using the actual label that will be displayed (via its
        # own heightForWidth()), not a separate approximate probe object -
        # measuring with anything other than the exact widget that's
        # actually shown risked the two disagreeing, which is what caused
        # a few titles to wrap oddly before.
        #
        # Font set explicitly via setFont(), not embedded in the style
        # string as font-size/font-weight CSS - measuring immediately
        # afterward via fontMetrics()/heightForWidth() needs the font to
        # have unambiguously taken effect right away, and a real QFont
        # object removes any possible doubt about that the way relying on
        # Qt's stylesheet cascade to have already resolved a CSS font-size
        # by the time we measure does not. This was very likely the real
        # reason Home's much-larger font was measuring so unreliably
        # compared to Library's font size, which is close enough to
        # Qt's/the widget's own default that any such gap barely showed.
        #
        # Shared by every card size (Library, Pinned, search, and Home's
        # bigger cards) rather than each having its own copy - same
        # algorithm everywhere is what guarantees the same look
        # everywhere, rather than two implementations quietly drifting
        # apart from each other.
        label = QLabel(text)
        label.setFont(font)
        label.setStyleSheet(style)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        line_height = label.fontMetrics().height()
        # Buffer scaled proportionally to line_height rather than a flat
        # +6 - at Library's ~14px line height this computes to exactly 6
        # (identical to a flat +6, so no behavior change there at all);
        # it only grows once the font is meaningfully bigger, which is
        # what Home's cards need to avoid the fits-in-two-lines check
        # being disproportionately strict at that size.
        two_line_height = line_height * 2 + max(6, round(line_height * 0.4))

        viewport = QWidget(self)
        viewport.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        label.setParent(viewport)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        if label.heightForWidth(viewport_width) <= line_height + 1:
            # Tier 1: fits on one line.
            label.setWordWrap(False)
            label.setFixedSize(viewport_width, line_height)
            viewport.setFixedSize(viewport_width, line_height)
            label.move(0, 0)
            return viewport, label

        # Tier 2: wrap onto two lines, shortening with an ellipsis first
        # if even two lines isn't enough room (checked against this same
        # real label each time, so what's finally shown is guaranteed to
        # actually fit).
        label.setFixedWidth(viewport_width)
        display_text = text
        while label.heightForWidth(viewport_width) > two_line_height + 2 and " " in display_text.strip():
            display_text = display_text.rsplit(" ", 1)[0].rstrip(",.;:- ")
            label.setText(display_text + "\u2026")

        actual_height = label.heightForWidth(viewport_width)
        label.setFixedSize(viewport_width, actual_height)
        viewport.setFixedSize(viewport_width, actual_height)
        label.move(0, 0)

        return viewport, label

    def _get_pulse(self) -> float:
        return self._pulse

    def _set_pulse(self, value: float):
        self._pulse = value
        self.update()

    pulseValue = pyqtProperty(float, fget=_get_pulse, fset=_set_pulse)

    def set_selected(self, selected: bool, accent: Optional[QColor] = None):
        self._selected = selected
        if accent is not None:
            self._accent = accent
        self.update()

    def set_pinned(self, pinned: bool):
        self._pinned = pinned
        self._pin_badge.setVisible(pinned)

    def set_trending(self, trending: bool):
        self._trending_badge.setVisible(trending)

    def set_now_playing(self, is_playing: bool):
        if self._now_playing == is_playing:
            return
        self._now_playing = is_playing
        self.update()

    def set_accent(self, accent: QColor):
        self._accent = accent
        if self._selected or self._now_playing:
            self.update()

    def play_click_pulse(self):
        self._pulse_anim.stop()
        self._pulse = 1.0
        self._pulse_anim.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._hovered and not self._selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 18))
            painter.drawRoundedRect(self.rect(), 10, 10)
        if self._pulse > 0.0:
            alpha = int(70 * self._pulse)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, alpha))
            painter.drawRoundedRect(self.rect(), 10, 10)
        if self._selected or self._now_playing:
            # One ring, not two - _selected (you're browsing this album)
            # and _now_playing (this album is what's actually playing)
            # are tracked separately since they can point at different
            # albums, but when they're the same album there's no need to
            # actually draw the outline twice.
            pen = QPen(self._accent)
            pen.setWidth(2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            rect = self.rect().adjusted(1, 1, -1, -1)
            painter.drawRoundedRect(rect, 10, 10)
        painter.end()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_click_pulse()
            self.clicked.emit()
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        self.rightClicked.emit()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)

    # Dropping files directly onto a playlist card adds them to that
    # playlist - only playlist cards (mode == "playlist") opt in; a drag
    # that isn't accepted here bubbles up to the main window's own
    # dragEnterEvent/dropEvent instead (Qt's normal behavior for a widget
    # that ignores the event), which queues the files instead.
    def dragEnterEvent(self, event):
        if self.mode == "playlist" and event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._hovered = True
            self.update()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._hovered = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if self.mode == "playlist" and event.mimeData().hasUrls():
            self.filesDropped.emit(event.mimeData().urls())
            event.acceptProposedAction()
        else:
            event.ignore()
        self._hovered = False
        self.update()


class MorphingPlayPauseButton(QPushButton):
    # A single continuous glyph that morphs between a play triangle and a
    # pause icon (two bars), instead of just swapping unicode characters.
    # The button's own background/hover circle still comes from Qt/QSS as
    # normal (object name "PlayButton" is unchanged) - this class only
    # takes over painting the icon on top of it.
    #
    # The icon is two independently-animated quadrilaterals ("bars"). At
    # t=0 (paused - showing the play triangle) bar A's own four corners
    # already form the whole triangle, and bar B is fully collapsed to a
    # single point at the triangle's tip (so it's invisible). At t=1
    # (playing - showing pause) each bar's corners spread out into its own
    # vertical bar. Animating t smoothly "splits" the triangle's tip apart
    # into two bars, and merges them back the same way in reverse.
    _ICON_BOX = 24.0  # coordinates below are in a 24x24 virtual icon grid

    # Each bar is (top-left, top-right, bottom-right, bottom-left).
    _BAR_A_PLAY = [(7, 5), (18, 12), (18, 12), (7, 19)]
    _BAR_A_PAUSE = [(7, 5), (11, 5), (11, 19), (7, 19)]
    _BAR_B_PLAY = [(18, 12), (18, 12), (18, 12), (18, 12)]
    _BAR_B_PAUSE = [(13, 5), (17, 5), (17, 19), (13, 19)]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setText("")
        self._t = 0.0  # 0 = play icon, 1 = pause icon
        self._anim: Optional[QVariantAnimation] = None

    def set_playing(self, is_playing: bool, animate: bool = True):
        target = 1.0 if is_playing else 0.0
        if self._anim is not None and self._anim.state() == QVariantAnimation.State.Running:
            self._anim.stop()

        if not animate:
            self._t = target
            self.update()
            return

        anim = QVariantAnimation(self)
        anim.setDuration(220)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self._t)
        anim.setEndValue(target)
        anim.valueChanged.connect(self._on_anim_value)
        self._anim = anim
        anim.start()

    def _on_anim_value(self, value):
        self._t = value
        self.update()

    @staticmethod
    def _lerp(start, end, t):
        return [(sx + (ex - sx) * t, sy + (ey - sy) * t) for (sx, sy), (ex, ey) in zip(start, end)]

    def paintEvent(self, event):
        super().paintEvent(event)  # background/hover circle, drawn via QSS

        side = min(self.width(), self.height()) * 0.42
        scale = side / self._ICON_BOX
        offset_x = (self.width() - self._ICON_BOX * scale) / 2
        offset_y = (self.height() - self._ICON_BOX * scale) / 2

        bar_a = self._lerp(self._BAR_A_PLAY, self._BAR_A_PAUSE, self._t)
        bar_b = self._lerp(self._BAR_B_PLAY, self._BAR_B_PAUSE, self._t)

        path = QPainterPath()
        for bar in (bar_a, bar_b):
            points = [QPointF(offset_x + x * scale, offset_y + y * scale) for x, y in bar]
            path.moveTo(points[0])
            for pt in points[1:]:
                path.lineTo(pt)
            path.closeSubpath()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(path, QColor("#000000"))
        painter.end()


class MorphingLoopButton(QPushButton):
    # Repeat/shuffle cycles through 4 modes (off / repeat playlist / repeat
    # song / shuffle). The "repeat" modes share one glyph and the shuffle
    # mode is a totally different shape (crossing arrows) - there's no
    # sensible shared vertex topology to path-morph between those two like
    # MorphingPlayPauseButton does, so instead every visual piece (the
    # on/off background pill, the loop glyph, the small "repeat one" badge,
    # and the shuffle glyph) is its own independently-animated opacity
    # channel. Changing mode crossfades all four channels toward that
    # mode's target values at once, which reads as a smooth, continuous
    # transition between every mode rather than a set of hard snaps.
    _MODE_TARGETS = {
        # mode: (pill/"on" progress, loop-glyph opacity, repeat-one badge, shuffle-glyph opacity)
        0: (0.0, 1.0, 0.0, 0.0),
        1: (1.0, 1.0, 0.0, 0.0),
        2: (1.0, 1.0, 1.0, 0.0),
        3: (1.0, 0.0, 0.0, 1.0),
    }
    _TOOLTIPS = ["Repeat off", "Repeat playlist", "Repeat song", "Shuffle"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setText("")
        self._mode = 0
        self._current = list(self._MODE_TARGETS[0])
        self._anim: Optional[QVariantAnimation] = None
        self.setToolTip(self._TOOLTIPS[0])

    def set_mode(self, mode: int, animate: bool = True):
        self._mode = mode
        target = self._MODE_TARGETS[mode]
        self.setToolTip(self._TOOLTIPS[mode])

        if self._anim is not None and self._anim.state() == QVariantAnimation.State.Running:
            self._anim.stop()

        if not animate:
            self._current = list(target)
            self.update()
            return

        start = list(self._current)
        anim = QVariantAnimation(self)
        anim.setDuration(220)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def _apply(t, start=start, target=target):
            self._current = [s + (e - s) * t for s, e in zip(start, target)]
            self.update()

        anim.valueChanged.connect(_apply)
        self._anim = anim
        anim.start()

    def _paint_shuffle_glyph(self, painter: QPainter, color: QColor, rect: QRectF):
        size = min(rect.width(), rect.height()) * 0.75
        s = size / 24.0
        ox = rect.x() + (rect.width() - size) / 2
        oy = rect.y() + (rect.height() - size) / 2

        def pt(x, y):
            return QPointF(ox + x * s, oy + y * s)

        pen = QPen(color, max(1.3, 1.5 * s))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Two crossing diagonal arrows
        painter.drawLine(pt(5, 7), pt(19, 17))
        painter.drawLine(pt(19, 17), pt(14.5, 17))
        painter.drawLine(pt(19, 17), pt(19, 12.5))

        painter.drawLine(pt(5, 17), pt(19, 7))
        painter.drawLine(pt(19, 7), pt(14.5, 7))
        painter.drawLine(pt(19, 7), pt(19, 11.5))

    def paintEvent(self, event):
        on_p, loop_p, badge_p, shuffle_p = self._current
        rect = QRectF(self.rect())

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Background pill - always at least a faint circle so the button
        # reads as a button even at rest (matching the lyrics/mic button
        # next to it), brightening into the full "on" pill as on_p rises.
        rest_bg, on_bg = 20, 41
        rest_border, on_border = 24, 51
        bg_alpha = rest_bg + (on_bg - rest_bg) * on_p
        border_alpha = rest_border + (on_border - rest_border) * on_p

        painter.setPen(QPen(QColor(255, 255, 255, int(border_alpha)), 1))
        painter.setBrush(QColor(255, 255, 255, int(bg_alpha)))
        radius = min(rect.width(), rect.height()) / 2
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        icon_alpha = 102 + (255 - 102) * on_p  # dim gray at "off" -> full white "on"

        if loop_p > 0.003:
            font = QFont(self.font())
            # Fixed size and weight rather than animated - setPixelSize()
            # only takes whole pixels, and bold vs normal are genuinely
            # different glyph shapes with different ink bounds, so
            # animating either one meant a discrete jump partway through
            # the transition once combined with the ink-bounds centering
            # below (most noticeably right where the weight flipped).
            # Brightness (icon_alpha, animated smoothly) alone now carries
            # the on/off distinction for this glyph.
            font.setPixelSize(16)
            painter.setFont(font)
            painter.setPen(QColor(255, 255, 255, int(icon_alpha * loop_p)))
            # AlignCenter centers based on the font's line-height metrics,
            # not the glyph's actual visible ink - for an asymmetric symbol
            # like this one that reliably lands off-center. Center on its
            # real bounding box instead.
            glyph = "\u21bb"
            bounds = painter.fontMetrics().tightBoundingRect(glyph)
            draw_x = rect.center().x() - bounds.width() / 2 - bounds.left()
            draw_y = rect.center().y() - bounds.height() / 2 - bounds.top()
            painter.drawText(QPointF(draw_x, draw_y), glyph)

        if badge_p > 0.01:
            # "Repeat one" indicator - a small badge that pops in at the
            # bottom-right corner rather than the cramped superscript "1"
            # the old text glyph used.
            diameter = 14 * badge_p
            cx, cy = rect.width() * 0.74, rect.height() * 0.74
            badge_rect = QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(255 * badge_p)))
            painter.drawEllipse(badge_rect)
            if badge_p > 0.5:
                badge_font = QFont(self.font())
                badge_font.setPixelSize(9)
                badge_font.setWeight(QFont.Weight.Bold)
                painter.setFont(badge_font)
                painter.setPen(QColor(0, 0, 0, int(255 * badge_p)))
                painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "1")
            painter.setBrush(Qt.BrushStyle.NoBrush)

        if shuffle_p > 0.003:
            self._paint_shuffle_glyph(painter, QColor(255, 255, 255, int(icon_alpha * shuffle_p)), rect)

        painter.end()


# --------------------------------------------------------------------------
# MPRIS2 (Linux desktop "now playing" integration)
# --------------------------------------------------------------------------
# Lets the system show track/artist/art and respond to media keys / system
# tray "now playing" widgets, the same way Tauon, VLC, Spotify etc. do on
# Linux. Spec: https://specifications.freedesktop.org/mpris-spec/latest/
#
# Built on dbus-python + PyGObject, not PyQt6's QtDBus - see the comment
# near the import at the top of this file for why. dbus-python needs its
# own GLib main loop, which is NOT the same loop Qt runs (QApplication.exec()
# for the rest of this app) - so the whole service runs in a background
# thread with its own GLib.MainLoop(). Two consequences of that:
#   - Incoming control calls (Next/Previous/Play/Pause/...) arrive on that
#     background thread. They're relayed to the GUI thread via the
#     _MPRISBridge QObject's signals below - Qt automatically makes a
#     cross-thread signal emission a *queued* (thread-safe) delivery
#     whenever the receiving object lives on a different thread than
#     whichever thread called .emit(), which is exactly this situation.
#   - Outgoing updates (new track, volume changed, etc, happening on the
#     GUI thread) can't safely call straight into the dbus-python service's
#     methods, since those aren't thread-safe to call from outside the
#     GLib loop that owns them. GLib.idle_add() is the documented,
#     thread-safe way to schedule a callback to run *on* that loop from
#     any other thread - see _mpris_notify()/_mpris_notify_seeked() on the
#     main window.
if HAS_DBUS_PYTHON:

    class _MPRISBridge(QObject):
        nextRequested = pyqtSignal()
        previousRequested = pyqtSignal()
        pauseRequested = pyqtSignal()
        playRequested = pyqtSignal()
        playPauseRequested = pyqtSignal()
        stopRequested = pyqtSignal()
        seekRequested = pyqtSignal(int)          # microsecond offset
        setPositionRequested = pyqtSignal(int)   # absolute microseconds
        raiseRequested = pyqtSignal()
        quitRequested = pyqtSignal()
        setVolumeRequested = pyqtSignal(float)
        setLoopStatusRequested = pyqtSignal(str)
        setShuffleRequested = pyqtSignal(bool)


    class _MPRISService(dbus.service.Object):
        # Maintains its own cached property dicts (pushed to by the GUI
        # thread via apply_update(), rather than pulling live state itself)
        # - the same pattern Tauon's own t_dbus.py uses.
        def __init__(self, bus, object_path, bridge: "_MPRISBridge"):
            self.bridge = bridge
            bus_name = dbus.service.BusName("org.mpris.MediaPlayer2.roplayer", bus)
            self._bus_name = bus_name  # must be kept alive for the name registration to stick
            dbus.service.Object.__init__(self, bus, object_path, bus_name=bus_name)

            self.root_properties = {
                "CanQuit": True,
                "CanRaise": True,
                "HasTrackList": False,
                "Identity": "RoPlayer",
                "DesktopEntry": "roplayer",
                "SupportedUriSchemes": dbus.Array([dbus.String("file")], signature="s"),
                "SupportedMimeTypes": dbus.Array(
                    [dbus.String(t) for t in (
                        "audio/mpeg", "audio/flac", "audio/mp4", "audio/ogg",
                        "audio/x-wav", "audio/x-ms-wma", "audio/aac",
                    )], signature="s"
                ),
            }
            self.player_properties = {
                "PlaybackStatus": "Stopped",
                "LoopStatus": "None",
                "Rate": 1.0,
                "Shuffle": False,
                "Volume": 1.0,
                "Position": dbus.Int64(0),
                "MinimumRate": 1.0,
                "MaximumRate": 1.0,
                "CanGoNext": True,
                "CanGoPrevious": True,
                "CanPlay": True,
                "CanPause": True,
                "CanSeek": True,
                "CanControl": True,
                "Metadata": dbus.Dictionary({}, signature="sv"),
            }

        # --- org.freedesktop.DBus.Properties ---
        @dbus.service.method(dbus_interface=dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
        def Get(self, interface_name, property_name):
            if interface_name == "org.mpris.MediaPlayer2":
                return self.root_properties[property_name]
            if interface_name == "org.mpris.MediaPlayer2.Player":
                return self.player_properties[property_name]
            raise dbus.exceptions.DBusException("Unknown interface: " + interface_name)

        @dbus.service.method(dbus_interface=dbus.PROPERTIES_IFACE, in_signature="s", out_signature="a{sv}")
        def GetAll(self, interface_name):
            if interface_name == "org.mpris.MediaPlayer2":
                return self.root_properties
            if interface_name == "org.mpris.MediaPlayer2.Player":
                return self.player_properties
            raise dbus.exceptions.DBusException("Unknown interface: " + interface_name)

        @dbus.service.method(dbus_interface=dbus.PROPERTIES_IFACE, in_signature="ssv")
        def Set(self, interface_name, property_name, value):
            if interface_name != "org.mpris.MediaPlayer2.Player":
                return
            if property_name == "Volume":
                self.bridge.setVolumeRequested.emit(float(value))
            elif property_name == "LoopStatus":
                self.bridge.setLoopStatusRequested.emit(str(value))
            elif property_name == "Shuffle":
                self.bridge.setShuffleRequested.emit(bool(value))

        @dbus.service.signal(dbus_interface=dbus.PROPERTIES_IFACE, signature="sa{sv}as")
        def PropertiesChanged(self, interface_name, changed, invalidated):
            pass

        # --- org.mpris.MediaPlayer2 ---
        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2")
        def Raise(self):
            self.bridge.raiseRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2")
        def Quit(self):
            self.bridge.quitRequested.emit()

        # --- org.mpris.MediaPlayer2.Player ---
        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def Next(self):
            self.bridge.nextRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def Previous(self):
            self.bridge.previousRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def Pause(self):
            self.bridge.pauseRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def PlayPause(self):
            self.bridge.playPauseRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def Stop(self):
            self.bridge.stopRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player")
        def Play(self):
            self.bridge.playRequested.emit()

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player", in_signature="x")
        def Seek(self, offset):
            self.bridge.seekRequested.emit(int(offset))

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player", in_signature="ox")
        def SetPosition(self, track_id, position):
            self.bridge.setPositionRequested.emit(int(position))

        @dbus.service.method(dbus_interface="org.mpris.MediaPlayer2.Player", in_signature="s")
        def OpenUri(self, uri):
            pass  # RoPlayer only plays from its own scanned library

        @dbus.service.signal(dbus_interface="org.mpris.MediaPlayer2.Player", signature="x")
        def Seeked(self, position):
            pass

        # --- called via GLib.idle_add() from the GUI thread ---
        def apply_update(self, changed_root, changed_player):
            changed = {}
            for key, value in (changed_root or {}).items():
                self.root_properties[key] = value
            for key, value in (changed_player or {}).items():
                self.player_properties[key] = value
                changed[key] = value
            if changed:
                try:
                    self.PropertiesChanged("org.mpris.MediaPlayer2.Player", changed, [])
                except Exception as e:
                    print(f"[MPRIS] PropertiesChanged failed: {e}")  # Debug

        def emit_seeked(self, position_us):
            try:
                self.Seeked(dbus.Int64(int(position_us)))
            except Exception as e:
                print(f"[MPRIS] Seeked signal failed: {e}")  # Debug

        def set_position_cache(self, position_us):
            # Deliberately not sent via PropertiesChanged (see the comment
            # on _mpris_position_timer) - just keeps Get("Position") /
            # GetAll() accurate for clients that poll it directly instead
            # of calculating it locally from elapsed time.
            self.player_properties["Position"] = dbus.Int64(int(position_us))


class TwoLineHeadingLabel(QLabel):
    # Same static, no-scroll wrap-then-shorten approach used for album
    # grid card titles (see AlbumCardWidget._make_title_label): fits on
    # one line where possible, otherwise wraps onto (at most) two lines,
    # shortening word-by-word with a trailing ellipsis if even two lines
    # isn't enough room. The grid card version gets away with computing
    # this once because CARD_SIZE is a fixed width - this label lives in
    # a resizable panel, so the same measurement has to be redone on
    # every resize rather than just once at construction time.
    #
    # Also emits `clicked` on a plain left-click - unused by most callers
    # (e.g. Library's own album_heading just leaves it unconnected), but
    # lets the Playlist Tracks view wire its title up as a quick "click to
    # rename" shortcut (see _build_playlist_detail_view) without needing
    # its own bespoke label subclass just for that.
    clicked = pyqtSignal()

    def __init__(self, text: str = "", parent=None):
        super().__init__("", parent)
        self._full_text = ""
        self.setWordWrap(True)
        if text:
            self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def _relayout(self):
        width = self.width()
        if width <= 0:
            # Not laid out yet (e.g. text set before the widget has a
            # real size) - show the full text for now, resizeEvent will
            # redo this properly once real geometry is known.
            super().setText(self._full_text)
            return

        line_height = self.fontMetrics().height()
        two_line_height = line_height * 2 + 6  # small buffer, see AlbumCardWidget for why

        display_text = self._full_text
        super().setText(display_text)

        if self.heightForWidth(width) <= line_height + 1:
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            return  # fits on one line, nothing further to do

        while self.heightForWidth(width) > two_line_height + 2 and " " in display_text.strip():
            display_text = display_text.rsplit(" ", 1)[0].rstrip(",.;:- ")
            super().setText(display_text + "\u2026")

        # Pin the height so wrapping to a second line grows the label
        # downward by exactly one line - not an unbounded amount - and
        # so it doesn't jitter as text changes between tracks/albums.
        self.setFixedHeight(two_line_height)


class TopSongRow(QWidget):
    # One row in the artist detail panel's Top Songs list - rank, title,
    # a global Last.fm playcount, and (if this track is actually in the
    # person's own library, not just popular on Last.fm) a double-click
    # to play it - matching the double-click-to-play convention every
    # other track/album card in this app already uses. Deliberately a
    # plain QWidget with its own mouse event handlers rather than a
    # QPushButton - a button's built-in styling fights with wanting
    # three independently-aligned pieces of text (rank/title/count) in one
    # row rather than a single centered label.
    doubleClicked = pyqtSignal()

    def __init__(self, rank: int, title: str, playcount_text: str, playable: bool, track_path: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.playable = playable
        self.track_path = track_path
        self.setObjectName("TopSongRow")
        # A plain QWidget doesn't paint a QSS background-color at all
        # unless this is set - without it, the :hover rule below was
        # being matched correctly but its background-color was never
        # actually getting painted, no matter how the widget was told to
        # repaint.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(10)

        rank_label = QLabel(str(rank), self)
        rank_label.setFixedWidth(18)
        rank_label.setObjectName("TopSongRank")
        layout.addWidget(rank_label)

        self._title_label = QLabel(title, self)
        self._title_label.setObjectName("TopSongTitle" if playable else "TopSongTitleMuted")
        layout.addWidget(self._title_label, 1)

        count_label = QLabel(playcount_text, self)
        count_label.setObjectName("TopSongCount")
        layout.addWidget(count_label)

        if playable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_now_playing(self, is_playing: bool):
        # Styles title_label directly rather than setting a dynamic
        # property on this row and leaning on a "parent[prop] descendant"
        # QSS selector to bold it - that combination is exactly what left
        # PlaylistTrackRowWidget's own now-playing highlight stuck on the
        # previous row instead of moving to the new one (see that class
        # for the full explanation): Qt doesn't reliably re-match a
        # descendant selector just because the ancestor's property
        # changed, only the widget that was actually (un)polished is
        # guaranteed to repaint with the new match. Calling
        # setStyleSheet() straight on this label applies (or clears)
        # immediately and correctly every time instead.
        self._title_label.setStyleSheet("font-weight: 800;" if is_playing else "")

    def mouseDoubleClickEvent(self, event):
        if self.playable and event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)


class ElidingLabel(QLabel):
    # A single-line QLabel that keeps its text elided ("...") to fit
    # whatever width it's actually given, instead of either wrapping or
    # getting silently clipped mid-character. Used for QueueTrackRowWidget's
    # title/artist text below, where each row's real width isn't known
    # ahead of time - it's whatever the containing list widget's viewport
    # happens to be, which changes with the window.
    def __init__(self, text: str = "", parent=None):
        super().__init__("", parent)
        self._full_text = ""
        self.setWordWrap(False)
        if text:
            self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        width = self.width()
        if width <= 0:
            # Not laid out yet - show the full text for now, resizeEvent
            # will redo this properly once real geometry is known.
            super().setText(self._full_text)
            return
        super().setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, width))


class QueueTrackRowWidget(QWidget):
    # A single row in the Queue view's "Next in Queue"/"Next from X" lists -
    # small cover art + title + artist, the same "track row" shape the Now
    # Playing card above them (and most streaming apps' queue screens) use,
    # instead of a bare text line. Paints its own hover highlight and a
    # brief click-pulse flash, the same visual language AlbumCardWidget
    # uses for its grid cards, so these rows feel consistent with the rest
    # of the app instead of like a plain, static list.
    def __init__(self, pixmap: QPixmap, title: str, artist: str, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hovered = False

        self._pulse = 0.0
        self._pulse_anim = QPropertyAnimation(self, b"pulseValue", self)
        self._pulse_anim.setDuration(260)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 12, 6)
        layout.setSpacing(10)

        art_label = QLabel(self)
        art_label.setFixedSize(40, 40)
        art_label.setObjectName("QueueRowArt")
        # Without this, a QLabel isn't guaranteed to actually paint its
        # QSS background-color (the rgba(255,255,255,0.08) "bezel" behind
        # the rounded corners) - same fix TopSongRow needs for its own
        # QSS-driven background elsewhere in this file.
        art_label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # No setScaledContents - the pixmap handed in is already pre-
        # cropped/rounded to this exact 40x40 size (see
        # _queue_row_art_pixmap), so there's nothing left to scale;
        # leaving scaling off avoids any chance of Qt re-stretching an
        # already-correct square into a mismatched one.
        art_label.setPixmap(pixmap)
        layout.addWidget(art_label)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        title_label = ElidingLabel(title, self)
        title_label.setObjectName("QueueRowTitle")
        artist_label = ElidingLabel(artist, self)
        artist_label.setObjectName("QueueRowArtist")
        text_col.addWidget(title_label)
        text_col.addWidget(artist_label)
        layout.addLayout(text_col, stretch=1)

    def _get_pulse(self) -> float:
        return self._pulse

    def _set_pulse(self, value: float):
        self._pulse = value
        self.update()

    pulseValue = pyqtProperty(float, fget=_get_pulse, fset=_set_pulse)

    def play_click_pulse(self):
        # Called explicitly by the double-click handlers in the main
        # class (_handle_queue_item_double_clicked etc.), not from a
        # mousePressEvent override here - this widget deliberately leaves
        # mouse press/release events untouched so they keep propagating
        # up to queue_list_widget's own itemDoubleClicked/
        # customContextMenuRequested signals exactly as before. Hooking
        # the pulse in from outside gets the same visual feedback without
        # any risk of that passthrough breaking.
        self._pulse_anim.stop()
        self._pulse = 1.0
        self._pulse_anim.start()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._hovered or self._pulse > 0.0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            if self._hovered:
                painter.setBrush(QColor(255, 255, 255, 16))
                painter.drawRoundedRect(self.rect(), 8, 8)
            if self._pulse > 0.0:
                painter.setBrush(QColor(255, 255, 255, int(55 * self._pulse)))
                painter.drawRoundedRect(self.rect(), 8, 8)
            painter.end()


class PlaylistTrackRowWidget(QWidget):
    # One row in the dedicated Playlist Tracks view (see
    # _build_playlist_detail_view) - track number, cover art, title/artist,
    # and duration. This view is intentionally self-contained: it doesn't
    # reuse song_list_widget (the Library page's plain text track list) or
    # NowPlayingListWidget's animated sweep, just its own small widget here.
    # Hover/click-pulse feedback mirrors QueueTrackRowWidget; the
    # now-playing state is a direct style() call on this row's own labels
    # (see set_now_playing()) rather than a QSS "ancestor[prop] descendant"
    # selector - that combination is exactly what TopSongRow uses, but Qt
    # doesn't reliably re-match a descendant selector just because the
    # ancestor's dynamic property changed (only the widget that was
    # actually (un)polished is guaranteed to repaint with the new match),
    # so toggling nowPlaying that way left the highlight visually stuck on
    # whichever row had it last, one track behind the real current one.
    def __init__(self, rank: int, pixmap: QPixmap, title: str, artist: str, duration_text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("PlaylistTrackRow")
        # Same reason TopSongRow needs this - a plain QWidget won't paint
        # a QSS background-color (the nowPlaying highlight below) without it.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hovered = False
        self._rank_text = str(rank)
        self._now_playing = False

        self._pulse = 0.0
        self._pulse_anim = QPropertyAnimation(self, b"pulseValue", self)
        self._pulse_anim.setDuration(260)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 14, 6)
        layout.setSpacing(12)

        self._rank_label = QLabel(self._rank_text, self)
        self._rank_label.setFixedWidth(22)
        self._rank_label.setObjectName("PlaylistRowRank")
        self._rank_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._rank_label)

        art_label = QLabel(self)
        art_label.setFixedSize(40, 40)
        art_label.setObjectName("PlaylistRowArt")
        art_label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # No setScaledContents - pre-sized/rounded already, same as
        # QueueTrackRowWidget's art (see _queue_row_art_pixmap).
        art_label.setPixmap(pixmap)
        layout.addWidget(art_label)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        self._title_label = ElidingLabel(title, self)
        self._title_label.setObjectName("PlaylistRowTitle")
        self._artist_label = ElidingLabel(artist, self)
        self._artist_label.setObjectName("PlaylistRowArtist")
        text_col.addWidget(self._title_label)
        text_col.addWidget(self._artist_label)
        layout.addLayout(text_col, stretch=1)

        duration_label = QLabel(duration_text, self)
        duration_label.setObjectName("PlaylistRowDuration")
        layout.addWidget(duration_label, alignment=Qt.AlignmentFlag.AlignVCenter)

    def _get_pulse(self) -> float:
        return self._pulse

    def _set_pulse(self, value: float):
        self._pulse = value
        self.update()

    pulseValue = pyqtProperty(float, fget=_get_pulse, fset=_set_pulse)

    def play_click_pulse(self):
        self._pulse_anim.stop()
        self._pulse = 1.0
        self._pulse_anim.start()

    def set_now_playing(self, is_playing: bool):
        # Called fresh for every row on every track change (see
        # _refresh_playlist_detail_now_playing) - setStyleSheet() on
        # these specific labels applies (or clears) immediately and
        # correctly every time, with no ancestor-selector caching to go
        # stale, unlike the QSS-property approach this used to use.
        # Deliberately stays plain white/bold rather than tinting with
        # accent - the note glyph + bold weight + the background wash in
        # paintEvent below are enough to mark the row without fighting the
        # rest of the row's white/gray text for attention.
        self._now_playing = is_playing
        self._rank_label.setText("\u266A" if is_playing else self._rank_text)
        if is_playing:
            self._title_label.setStyleSheet("font-weight: 800; color: #FFFFFF;")
            self._rank_label.setStyleSheet("font-weight: 800; color: #FFFFFF;")
        else:
            self._title_label.setStyleSheet("")
            self._rank_label.setStyleSheet("")
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._hovered or self._pulse > 0.0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            if self._hovered:
                painter.setBrush(QColor(255, 255, 255, 16))
                painter.drawRoundedRect(self.rect(), 8, 8)
            if self._pulse > 0.0:
                painter.setBrush(QColor(255, 255, 255, int(55 * self._pulse)))
                painter.drawRoundedRect(self.rect(), 8, 8)
            painter.end()


class PlaylistDetailListWidget(ControlledScrollListWidget):
    # The Playlist Tracks view's track list. Gives it the exact same
    # "highlight glides smoothly to the new now-playing row, bolding each
    # row it passes over along the way" transition NowPlayingListWidget
    # already gives the Library page's own track list (see that class,
    # which this is deliberately modeled on) - just adapted for rows that
    # are full PlaylistTrackRowWidget item widgets instead of plain text
    # items. This widget owns the sliding highlight's animation/geometry;
    # whether a given row's own text renders bold/marked is delegated to
    # that row's own set_now_playing(), rather than a bare
    # QListWidgetItem font tweak the way NowPlayingListWidget does it.
    def __init__(self, parent=None):
        super().__init__(parent)
        self._now_playing_row = -1
        self._highlight_visible = False
        self._highlight_y = 0.0
        self._highlight_anim: Optional[QVariantAnimation] = None
        self._swept_rows: list[int] = []

    def clear(self):
        # Mirrors NowPlayingListWidget.clear() - about to be repopulated
        # with a different (or the same, freshly rebuilt) playlist's rows,
        # so whatever row indices/animation state were mid-flight no
        # longer mean anything.
        self._now_playing_row = -1
        self._highlight_visible = False
        self._swept_rows = []
        if self._highlight_anim is not None and self._highlight_anim.state() == QVariantAnimation.State.Running:
            self._highlight_anim.stop()
        super().clear()

    def _row_widget(self, row: int) -> Optional[PlaylistTrackRowWidget]:
        item = self.item(row) if 0 <= row < self.count() else None
        if item is None:
            return None
        widget = self.itemWidget(item)
        return widget if isinstance(widget, PlaylistTrackRowWidget) else None

    def _set_row_playing(self, row: int, is_playing: bool):
        widget = self._row_widget(row)
        if widget is not None:
            widget.set_now_playing(is_playing)

    def set_now_playing_row(self, row: int, animate: bool = True):
        previous_row = self._now_playing_row
        previous_item = self.item(previous_row) if 0 <= previous_row < self.count() else None
        # Capture where the highlight actually is on screen right now
        # (before anything changes) as the animation's start point - same
        # reasoning as NowPlayingListWidget.set_now_playing_row.
        start_y = self.visualItemRect(previous_item).y() if previous_item is not None else None

        if self._highlight_anim is not None and self._highlight_anim.state() == QVariantAnimation.State.Running:
            self._highlight_anim.stop()

        # A previous sweep might have left a row's widget marked "playing"
        # partway through it (e.g. skipping tracks quickly) - clear
        # anything left over before starting a new one.
        for r in self._swept_rows:
            if r != row:
                self._set_row_playing(r, False)
        self._swept_rows = []

        self._now_playing_row = row
        new_item = self.item(row) if 0 <= row < self.count() else None

        if new_item is None:
            self._set_row_playing(previous_row, False)
            self._highlight_visible = False
            self.viewport().update()
            return

        self.scrollToItem(new_item, QAbstractItemView.ScrollHint.EnsureVisible)
        target_y = float(self.visualItemRect(new_item).y())

        if not animate or start_y is None or previous_row == row:
            self._set_row_playing(previous_row, False)
            self._set_row_playing(row, True)
            self._highlight_y = target_y
            self._highlight_visible = True
            self.viewport().update()
            return

        # Every row between the old and new now-playing row - not just
        # those two - gets marked "playing" for its moment as the
        # highlight visually sweeps across it.
        lo, hi = (previous_row, row) if previous_row < row else (row, previous_row)
        affected_rows = [r for r in range(lo, hi + 1) if 0 <= r < self.count()]
        self._swept_rows = affected_rows

        row_height = self.visualItemRect(new_item).height() or 1
        lo_item = self.item(lo)
        lo_row_y = self.visualItemRect(lo_item).y() if lo_item is not None else start_y

        self._highlight_visible = True
        anim = QVariantAnimation(self)
        anim.setDuration(260)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def _apply(t, start_y=start_y, target_y=target_y, lo=lo, hi=hi,
                   lo_row_y=lo_row_y, row_height=row_height, affected_rows=affected_rows):
            self._highlight_y = start_y + (target_y - start_y) * t
            self.viewport().update()

            virtual_row = lo + (self._highlight_y - lo_row_y) / row_height
            current_row = max(lo, min(hi, round(virtual_row)))
            for r in affected_rows:
                self._set_row_playing(r, r == current_row)

        def _on_finished():
            for r in affected_rows:
                self._set_row_playing(r, r == row)
            self._swept_rows = []

        anim.valueChanged.connect(_apply)
        anim.finished.connect(_on_finished)
        self._highlight_anim = anim
        anim.start()

    def paintEvent(self, event):
        if self._highlight_visible and 0 <= self._now_playing_row < self.count():
            item = self.item(self._now_playing_row)
            if item is not None:
                row_rect = self.visualItemRect(item)
                is_animating = (
                    self._highlight_anim is not None
                    and self._highlight_anim.state() == QVariantAnimation.State.Running
                )
                y = self._highlight_y if is_animating else row_rect.y()

                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 22))
                highlight_rect = QRectF(row_rect.x(), y, row_rect.width(), row_rect.height())
                painter.drawRoundedRect(highlight_rect, 8, 8)
                painter.end()
        # Row content is drawn by each item's real child widget
        # (PlaylistTrackRowWidget), which always composites above
        # whatever this base paintEvent draws - so painting the
        # highlight before or after here makes no visual difference,
        # unlike NowPlayingListWidget's plain-text items.
        super().paintEvent(event)


class TopSongsHighlightOverlay(QWidget):
    # A sliding highlight pill for the Top Songs list, mirroring
    # NowPlayingListWidget's animated sweep above - same rgba(255,255,255,
    # 36) fill, same 8px radius, same 260ms OutCubic glide. That class
    # draws its highlight straight into its own paintEvent because
    # everything it's highlighting is a QListWidgetItem inside one single
    # view it already controls painting for. TopSongRow instances are
    # plain sibling QWidgets in a QVBoxLayout instead, with no single view
    # to hook a paintEvent onto - so this is a real floating child widget
    # that gets lowered behind the rows (so their text stays legible on
    # top of it) and animated via Qt's own geometry property instead.
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._anim: Optional[QPropertyAnimation] = None
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 36))
        painter.drawRoundedRect(self.rect(), 8, 8)
        painter.end()

    def move_to(self, target_rect: QRect, animate: bool = True):
        if self._anim is not None and self._anim.state() == QPropertyAnimation.State.Running:
            self._anim.stop()
        self.show()
        self.lower()
        if not animate or self.geometry().isEmpty():
            # No previous position to glide from - either the very first
            # highlight since this list was (re)built, or an explicit
            # non-animated snap (e.g. resuming a paused track rather than
            # actually advancing to it).
            self.setGeometry(target_rect)
            return
        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(260)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self.geometry())
        anim.setEndValue(target_rect)
        self._anim = anim
        anim.start()

    def hide_highlight(self):
        # Used instead of a bare hide() whenever nothing in the list
        # matches what's playing anymore (see _refresh_top_songs_now_playing) -
        # stops any slide still mid-flight first, so a queued animation
        # frame can't quietly move this back into view at some stale
        # position after the fact.
        if self._anim is not None and self._anim.state() == QPropertyAnimation.State.Running:
            self._anim.stop()
        self.hide()


class _RepeatAwareMediaController(MediaController):
    # pychromecast doesn't parse the speaker's repeat mode out of its media
    # status - catch it from the raw message instead, so "Hey Google, put
    # this song on repeat / turn off repeat" can be mirrored in RoPlayer.
    def __init__(self, on_repeat_mode=None):
        super().__init__()
        self.on_repeat_mode = on_repeat_mode

    def receive_message(self, message, data):
        try:
            if data.get("type") == "MEDIA_STATUS" and data.get("status") and self.on_repeat_mode:
                status = data["status"][0]
                if "repeatMode" in status:
                    self.on_repeat_mode(str(status["repeatMode"]))
        except Exception:
            pass
        return super().receive_message(message, data)


class AdaptiveMusicPlayer(QMainWindow):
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

    # How the Playlists grid can be ordered - see _ordered_playlists() and
    # the sort button built in _build_playlists_view(). Persisted (see
    # "playlist_sort_mode" in __init__) so the choice sticks across
    # launches instead of always resetting to alphabetical.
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
        self.scrobble_timer = QTimer(self)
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
        body_layout.addWidget(self._build_transport_panel())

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
        # next to the script itself, for running from source with icon.png
        # placed alongside player.py.
        candidates = [
            "/usr/share/pixmaps/roplayer.png",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png"),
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
        self.search_box.textChanged.connect(self.filter_library)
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
        # Artist view isn't refreshed here on every switch, unlike Home
        # above - grouping only changes when the library itself changes
        # (a scan/rescan), which already calls refresh_artist_grid()
        # directly (see on_scan_complete). That method retries itself a
        # bounded number of times on its own if the page's real width
        # isn't knowable yet, rather than depending on some later,
        # unrelated event like a tab switch to ever correct it.

    def switch_top_level_tab_instant(self, index: int):
        # Bypasses FadingStackedWidget's crossfade entirely (by calling the
        # plain QStackedWidget implementation it overrides, directly)
        # rather than animating - kept as a general-purpose option for any
        # future case that genuinely needs an instant page switch, even
        # though the artist-detail "Back" button that originally motivated
        # this ended up not needing it after all (see close_artist_detail_view -
        # the real fix there was not rebuilding Library's grid immediately
        # before the switch, not avoiding the crossfade itself).
        self.active_top_level_tab = index
        QStackedWidget.setCurrentIndex(self.view_stack, index)
        self._refresh_nav_tab_buttons()
        if index == self.TAB_HOME:
            self.refresh_home_shelves()
        elif index == self.TAB_PLAYLISTS:
            self.rebuild_playlist_grid()

    def _refresh_nav_tab_buttons(self):
        for index, btn in self.tab_buttons.items():
            btn.setProperty("active", "1" if index == self.active_top_level_tab else "0")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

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
            if not path or ts is None or not os.path.exists(path):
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
                if path not in track_paths and os.path.exists(path):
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

    def _save_mix_track_overrides(self):
        self.settings.setValue(self.MIX_OVERRIDES_SETTINGS_KEY, json.dumps(self.mix_track_overrides))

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

    def _playlist_cover_pixmap(self, playlist_id: str, record: dict) -> QPixmap:
        # A user-picked custom image (see set_playlist_cover_image()) wins
        # if one's been set; otherwise falls back to a generated gradient
        # tile in this playlist's own stable palette color.
        cover_b64 = record.get("cover_bytes")
        if cover_b64:
            try:
                return self.cover_bytes_to_pixmap(base64.b64decode(cover_b64))
            except (ValueError, binascii.Error):
                pass  # corrupt/truncated data somehow - fall through to the generated cover
        return self.generate_mix_cover_pixmap(
            style="playlist", override_colors=self._playlist_cover_colors(playlist_id)
        )

    def create_playlist(self, name: str, initial_track_paths: Optional[list] = None) -> str:
        name = name.strip() or "New Playlist"
        playlist_id = uuid.uuid4().hex[:12]
        self.user_playlists[playlist_id] = {
            "name": name,
            "track_paths": list(initial_track_paths) if initial_track_paths else [],
            "created_ts": int(time.time()),
        }
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        return playlist_id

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
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        # If this playlist happens to be open in the track panel right
        # now, its heading still shows the old name until refreshed.
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))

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
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))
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
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))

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
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))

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
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))
        self.status_label.setText(f"Updated cover for \u201c{record['name']}\u201d")
        self.status_label.setVisible(True)

    def clear_playlist_cover_image(self, playlist_id: str):
        record = self.user_playlists.get(playlist_id)
        if not record or not record.get("cover_bytes"):
            return
        del record["cover_bytes"]
        self._save_user_playlists()
        self._sync_user_playlists_into_library()
        self.rebuild_playlist_grid()
        if self.browsing_album_key == self._playlist_key(playlist_id):
            self.display_album_tracks_by_key(self.browsing_album_key)
        self._refresh_playlist_detail_if_open(self._playlist_key(playlist_id))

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
            if not path or ts is None or not os.path.exists(path):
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
            if not path or ts is None or not os.path.exists(path):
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
        cover_bytes = meta.get("cover_bytes")
        if cover_bytes:
            return self.cover_bytes_to_pixmap(cover_bytes, size=home_cover_size)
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
        rename_action = QAction("Rename...", self)
        rename_action.triggered.connect(lambda checked=False, pid=playlist_id: self.prompt_rename_playlist(pid))
        menu.addAction(rename_action)
        cover_action = QAction("Set Cover Image...", self)
        cover_action.triggered.connect(lambda checked=False, pid=playlist_id: self.set_playlist_cover_image(pid))
        menu.addAction(cover_action)
        if self.user_playlists[playlist_id].get("cover_bytes"):
            remove_cover_action = QAction("Remove Cover Image", self)
            remove_cover_action.triggered.connect(lambda checked=False, pid=playlist_id: self.clear_playlist_cover_image(pid))
            menu.addAction(remove_cover_action)
        menu.addSeparator()
        export_action = QAction("Export as M3U...", self)
        export_action.triggered.connect(lambda checked=False, pid=playlist_id: self.export_playlist_as_m3u(pid))
        menu.addAction(export_action)
        menu.addSeparator()
        delete_action = QAction("Delete", self)
        delete_action.triggered.connect(lambda checked=False, pid=playlist_id: self.prompt_delete_playlist(pid))
        menu.addAction(delete_action)

        menu.exec(QCursor.pos())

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
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not data_dir:
            data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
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
        cache_dir = os.path.join(data_dir, "artist_images_v3")
        os.makedirs(cache_dir, exist_ok=True)
        return cache_dir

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
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not data_dir:
            data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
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
            pixmap = QPixmap()
            if pixmap.loadFromData(image_bytes):
                square = pixmap.scaled(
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
            g["name"] for g in groups if self._load_cached_artist_image(g["name"]) is None
        ]
        if not names_needing_fetch:
            return
        fetcher = ArtistImageFetcher(names_needing_fetch)
        fetcher.image_fetched.connect(self._on_artist_image_fetched)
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
        self.artist_filter_banner = QWidget(self)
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
        detail_name_row.addWidget(artist_filter_back_btn, alignment=Qt.AlignmentFlag.AlignTop)
        detail_info_col.addLayout(detail_name_row)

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
        # Capped at ~4 lines worth of height - a full Last.fm bio can run
        # to several paragraphs, which would push the album grid below
        # much further down than makes sense for what's meant to be a
        # short "mini biography", not the whole thing.
        self.artist_detail_bio_label.setMaximumHeight(84)
        detail_info_col.addWidget(self.artist_detail_bio_label)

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
        # Notification banner UI removed per request. The rest of the app still
        # calls status_label.setText(...)/.setVisible(True) in various places
        # (Last.fm, library scanning, playback errors, etc.) - that logic is left
        # untouched, we just make sure the widget itself never actually shows.
        self.status_label.setVisible = lambda *args, **kwargs: None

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

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.addWidget(self.artist_filter_banner)
        scroll_layout.addWidget(self.pinned_heading)
        scroll_layout.addWidget(self.pinned_grid)
        scroll_layout.addWidget(self.status_label)
        scroll_layout.addWidget(self.scan_progress_bar)
        scroll_layout.addWidget(self.album_grid)
        scroll_layout.addWidget(self.artist_top_songs_section)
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
        self.playlist_detail_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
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
        self.playlist_detail_menu_btn.setVisible(is_playlist)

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
        path = track_paths[row]

        menu = QMenu(self)
        play_action = QAction("Play", self)
        play_action.triggered.connect(lambda checked=False, k=key, r=row: self.play_playlist(k, start_row=r))
        menu.addAction(play_action)
        menu.addSeparator()
        self._add_queue_and_playlist_actions(menu, [path])

        if key and key.startswith(self.PLAYLIST_KEY_PREFIX):
            playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
            menu.addSeparator()
            remove_action = QAction("Remove from Playlist", self)
            remove_action.triggered.connect(
                lambda checked=False, pid=playlist_id, r=row: self.remove_track_from_playlist_at(pid, r)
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

    def show_playlist_detail_menu(self):
        key = self.playlist_detail_key
        if not key or not key.startswith(self.PLAYLIST_KEY_PREFIX):
            return
        playlist_id = key[len(self.PLAYLIST_KEY_PREFIX):]
        if playlist_id not in self.user_playlists:
            return

        menu = QMenu(self)
        rename_action = QAction("Rename...", self)
        rename_action.triggered.connect(lambda checked=False, pid=playlist_id: self.prompt_rename_playlist(pid))
        menu.addAction(rename_action)
        cover_action = QAction("Set Cover Image...", self)
        cover_action.triggered.connect(lambda checked=False, pid=playlist_id: self.set_playlist_cover_image(pid))
        menu.addAction(cover_action)
        if self.user_playlists[playlist_id].get("cover_bytes"):
            remove_cover_action = QAction("Remove Cover Image", self)
            remove_cover_action.triggered.connect(lambda checked=False, pid=playlist_id: self.clear_playlist_cover_image(pid))
            menu.addAction(remove_cover_action)
        menu.addSeparator()
        export_action = QAction("Export as M3U...", self)
        export_action.triggered.connect(lambda checked=False, pid=playlist_id: self.export_playlist_as_m3u(pid))
        menu.addAction(export_action)
        menu.addSeparator()
        delete_action = QAction("Delete Playlist", self)
        delete_action.triggered.connect(lambda checked=False, pid=playlist_id: self.prompt_delete_playlist(pid))
        menu.addAction(delete_action)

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

    # ------------------------------------------------------------- Theme --
    def _crossfade_window(self, duration: int = 260):
        # Grabs what's on screen right now and shows it as a still
        # overlay covering the whole window, then lets whatever's about
        # to change happen instantly underneath - invisible for a moment
        # since the snapshot is covering it - then fades that still away
        # to reveal it. Whatever the actual change is stays exactly as
        # cheap as it already was (one setStyleSheet call, one grid
        # rebuild - not something animated frame-by-frame); only this
        # crossfade itself is animated. Used for the theme's color change
        # (see _begin_theme_fade/apply_theme) and for leaving the artist-
        # detail view back to a plain Library grid (see
        # switch_top_level_tab) - both cases where the page/view_stack
        # index isn't actually changing (so FadingStackedWidget's own
        # crossfade never kicks in) but the visible content very much is.
        #
        # Skipped whenever the window isn't visible yet (grabbing it
        # would just capture blank/garbage pixels) and while a fade's
        # already mid-flight (a rapid track skip, or clicking around
        # quickly) rather than stacking one snapshot on top of another
        # mid-transition.
        if not self.isVisible():
            return
        if self._theme_fade_anim is not None and self._theme_fade_anim.state() == QPropertyAnimation.State.Running:
            return

        self._theme_fade_overlay.setGeometry(self.rect())
        self._theme_fade_overlay.setPixmap(self.grab())
        self._theme_fade_opacity_effect.setOpacity(1.0)
        self._theme_fade_overlay.show()
        self._theme_fade_overlay.raise_()

        anim = QPropertyAnimation(self._theme_fade_opacity_effect, b"opacity", self)
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.finished.connect(self._theme_fade_overlay.hide)
        self._theme_fade_anim = anim
        anim.start()

    def _begin_theme_fade(self):
        # Skipped on the very first call (see _theme_initialized - that
        # one's just the startup default, nothing real to fade from).
        if not self._theme_initialized:
            self._theme_initialized = True
            return
        self._crossfade_window()

    def apply_theme(self, base_color: QColor):
        self._begin_theme_fade()
        bg_hex = base_color.name()
        panel_bg = "rgba(255, 255, 255, 0.04)"
        panel_hover = "rgba(255, 255, 255, 0.08)"
        accent = base_color.lighter(200).name()
        self._current_accent = QColor(accent)

        if self.selected_cards:
            for card in self.selected_cards:
                try:
                    card.set_accent(self._current_accent)
                except RuntimeError:
                    pass  # already destroyed by a grid rebuild since it was selected
        self._push_accent_to_now_playing_cards()

        self.setStyleSheet(f"""
            QMainWindow {{ background-color: {bg_hex}; }}
            /* QScrollArea (Library/Playlists/Artists page wrappers) has no
               color of its own - without this, its viewport paints an
               opaque background from the palette instead of letting this
               dynamic per-track theme color show through underneath the
               semi-transparent widgets (e.g. QListWidget#AlbumGrid) it
               contains. */
            QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}

            QWidget#CustomTitleBar {{
                background-color: rgba(255, 255, 255, 0.03);
                border-bottom: 1px solid rgba(255, 255, 255, 0.06);
            }}
            QLabel#LogoMark {{
                background-color: {accent};
                border-radius: 7px;
                font-size: 13px;
                font-weight: 700;
                color: rgba(255,255,255,0.85);
            }}
            QLabel#AppTitle {{ font-size: 13px; font-weight: 700; color: rgba(255,255,255,0.85); }}
            QLabel#FolderLabel {{ font-weight: 600; color: rgba(255,255,255,0.6); font-size: 12px; }}
            QLabel#PinnedSectionHeading {{
                font-weight: 700; font-size: 12px; color: rgba(255,255,255,0.6);
                padding: 2px 2px 8px 2px;
            }}
            QLabel#HomeShelfHeading {{
                font-weight: 800; font-size: 22px; color: rgba(255,255,255,0.95);
                padding: 2px 2px 6px 2px;
            }}
            QLabel#ArtistsHeading {{
                font-weight: 800; font-size: 24px; color: rgba(255,255,255,0.95);
                padding: 2px 2px 12px 2px;
            }}
            QLabel#ArtistDetailName {{
                font-weight: 800; font-size: 28px; color: #FFFFFF;
            }}
            QLabel#ArtistDetailStat {{
                font-weight: 600; font-size: 12px; color: rgba(255,255,255,0.65);
            }}
            QLabel#ArtistDetailBio {{
                font-weight: 400; font-size: 13px; color: rgba(255,255,255,0.75);
            }}
            QWidget#ArtistHeroBanner {{
                background-color: rgba(255,255,255,0.03);
                border: 1px solid rgba(255,255,255,0.06);
                border-radius: 16px;
            }}
            QLabel#ArtistDetailPhoto {{
                border-radius: {ARTIST_DETAIL_PHOTO_SIZE // 2}px;
                border: 3px solid rgba(255,255,255,0.2);
            }}
            QWidget#ArtistYourStatsCard {{
                background-color: rgba(0,0,0,0.24);
                border: 1px solid rgba(255,255,255,0.1);
                border-radius: 12px;
            }}
            QLabel#ArtistYourStatsHeading {{
                font-weight: 800; font-size: 10px; color: rgba(255,255,255,0.5); letter-spacing: 0.5px;
            }}
            QLabel#ArtistYourStatsValue {{
                font-weight: 800; font-size: 19px; color: #FFFFFF;
            }}
            QLabel#ArtistYourStatsCaption {{
                font-weight: 600; font-size: 10px; color: rgba(255,255,255,0.5);
            }}
            QLabel#ArtistYourStatsSince {{
                font-weight: 500; font-size: 10px; color: rgba(255,255,255,0.4);
            }}
            QLabel#TrendingBadge {{
                background: transparent;
            }}
            QPushButton#ArtistFilterClearButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 10px;
            }}
            QPushButton#PlaylistSortButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 14px;
                padding: 6px 14px;
                font-weight: 600;
                font-size: 12px;
                color: rgba(255, 255, 255, 0.75);
            }}
            QPushButton#PlaylistSortButton:hover {{
                background-color: rgba(255, 255, 255, 0.12);
                color: #FFFFFF;
            }}
            QPushButton#NewPlaylistButton {{
                background-color: rgba(255, 255, 255, 0.1);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 14px;
                padding: 6px 16px;
                font-weight: 700;
                font-size: 12px;
                color: #FFFFFF;
            }}
            QPushButton#NewPlaylistButton:hover {{
                background-color: rgba(255, 255, 255, 0.18);
            }}
            QPushButton#TopSongsModeButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 10px;
                color: rgba(255,255,255,0.7);
            }}
            QPushButton#TopSongsModeButton:hover {{
                background-color: rgba(255, 255, 255, 0.1);
            }}
            QWidget#TopSongRow:hover {{
                background-color: rgba(255, 255, 255, 0.05);
                border-radius: 6px;
            }}
            QLabel#TopSongRank {{
                font-weight: 600; font-size: 12px; color: rgba(255,255,255,0.4);
            }}
            QLabel#TopSongTitle {{
                font-weight: 600; font-size: 13px; color: rgba(255,255,255,0.9);
            }}
            QLabel#TopSongTitleMuted {{
                font-weight: 600; font-size: 13px; color: rgba(255,255,255,0.4);
            }}
            QLabel#TopSongCount {{
                font-weight: 500; font-size: 11px; color: rgba(255,255,255,0.4);
            }}

            QProgressBar#LibraryScanProgress {{
                background-color: rgba(255, 255, 255, 0.06);
                border: none;
                border-radius: 9px;
                color: rgba(255,255,255,0.85);
                font-size: 10px;
                font-weight: 600;
                text-align: center;
                margin-bottom: 6px;
            }}
            QProgressBar#LibraryScanProgress::chunk {{
                background-color: {accent};
                border-radius: 9px;
            }}

            QPushButton#OptionsButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
                padding: 5px 26px 5px 12px;
                font-size: 12px;
                font-weight: 600;
                color: rgba(255,255,255,0.85);
            }}
            QPushButton#OptionsButton:hover {{
                background-color: rgba(255, 255, 255, 0.1);
            }}
            QPushButton#OptionsButton::menu-indicator {{
                subcontrol-origin: padding;
                subcontrol-position: right center;
                right: 10px;
                width: 10px;
            }}
            QPushButton#WinControlButton {{
                background-color: transparent;
                border: none;
                border-radius: 6px;
                padding: 0px;
                font-size: 14px;
                font-weight: 600;
            }}
            QPushButton#WinControlButton:hover {{ background-color: rgba(255, 255, 255, 0.12); }}
            QPushButton#WinCloseButton {{
                background-color: transparent;
                border: none;
                border-radius: 6px;
                padding: 0px;
                font-size: 15px;
                font-weight: 600;
            }}
            QPushButton#WinCloseButton:hover {{ background-color: #E5484D; color: #FFFFFF; }}

            QMenu {{ background-color: #252830; border: 1px solid rgba(255,255,255,0.1); border-radius: 6px; padding: 4px; }}
            QMenu::item {{ color: #FFFFFF; padding: 6px 20px; border-radius: 4px; }}
            QMenu::item:selected {{ background-color: rgba(255,255,255,0.1); }}
            
            QLabel {{ color: #FFFFFF; font-family: 'SF Pro Text', 'Inter', 'Noto Sans', sans-serif; }}
            QLabel#AlbumHeading {{ font-size: 14px; font-weight: 700; padding: 2px 4px 8px 4px; color: rgba(255,255,255,0.9); }}
            QLabel#StatusLabel {{ font-size: 12px; color: rgba(255,255,255,0.6); padding: 2px 4px; }}
            QLabel#TimeLabel {{ color: rgba(255, 255, 255, 0.6); font-size: 11px; font-weight: 600; }}
            QLabel#VolumeLabel {{ color: rgba(255, 255, 255, 0.7); font-size: 11px; font-weight: 600; margin-right: 4px; }}
            
            QLabel#NowPlayingLabel {{ font-size: 14px; font-weight: 700; color: rgba(255,255,255,0.95); }}
            QLabel#NowPlayingArtistLabel {{ font-size: 12px; font-weight: normal; color: rgba(255,255,255,0.6); }}
            QLabel#NowPlayingArt {{ background-color: rgba(255,255,255,0.05); border-radius: 10px; }}

            QWidget#ShowcasePage, QWidget#LyricsPage {{ background: transparent; }}
            QPushButton#ShowcaseBackButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
            }}
            QLabel#ShowcaseArt {{ background-color: rgba(255,255,255,0.04); border-radius: 16px; }}
            QLabel#ShowcaseArtist {{ font-size: 13px; font-weight: 700; color: rgba(255,255,255,0.5); }}
            QLabel#ShowcaseTitle {{ font-size: 34px; font-weight: 800; color: #FFFFFF; }}
            
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.07);
                color: #FFFFFF;
                border: 1px solid rgba(255, 255, 255, 0.05);
                border-radius: 14px;
                padding: 6px 16px;
                font-weight: 600;
                font-size: 11px;
            }}
            QPushButton:hover {{ 
                background-color: rgba(255, 255, 255, 0.15); 
                border: 1px solid rgba(255, 255, 255, 0.15);
            }}
            
            #BottomPanel QPushButton#PrevButton, #BottomPanel QPushButton#NextButton {{
                border-radius: 20px;
                padding: 0px;
                font-size: 16px;
                color: rgba(255, 255, 255, 0.7);
            }}
            #BottomPanel QPushButton#LoopButton, #BottomPanel QPushButton#LyricsButton, #BottomPanel QPushButton#QueueButton {{
                border-radius: 18px;
                padding: 0px;
                font-size: 15px;
                color: rgba(255, 255, 255, 0.7);
            }}
            #BottomPanel QPushButton#LoopButton:hover, #BottomPanel QPushButton#LyricsButton:hover, #BottomPanel QPushButton#QueueButton:hover {{
                color: #FFFFFF;
            }}
            #BottomPanel QPushButton#PlayButton {{ 
                background-color: #FFFFFF; 
                color: #000000; 
                border: none;
                border-radius: 23px;
                padding: 0px;
                font-size: 18px;
            }}
            #BottomPanel QPushButton#PlayButton:hover {{ background-color: rgba(255, 255, 255, 0.88); }}
            
            QPushButton#LyricsButton[active="1"], QPushButton#QueueButton[active="1"] {{
                background-color: rgba(255, 255, 255, 0.16);
                border: 1px solid rgba(255, 255, 255, 0.2);
                color: #FFFFFF;
            }}

            QPushButton#NavTabButton {{
                background-color: transparent;
                border: 1px solid transparent;
                color: rgba(255, 255, 255, 0.55);
                border-radius: 14px;
                padding: 6px 16px;
                font-weight: 700;
                font-size: 13px;
            }}
            QPushButton#NavTabButton:hover {{
                background-color: rgba(255, 255, 255, 0.08);
                color: rgba(255, 255, 255, 0.85);
            }}
            QPushButton#NavTabButton[active="1"] {{
                background-color: rgba(255, 255, 255, 0.14);
                border: 1px solid rgba(255, 255, 255, 0.18);
                color: #FFFFFF;
            }}
            QWidget#HomePage, QWidget#ArtistsPage, QWidget#PlaylistsPage, QWidget#QueuePage {{ background: transparent; }}
            QWidget#QueueNowPlayingCard {{
                background-color: rgba(255, 255, 255, 0.05);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 12px;
            }}
            QLabel#QueueNowPlayingArt {{
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: 8px;
            }}
            QLabel#QueueNowPlayingTitle {{
                font-weight: 800; font-size: 15px; color: #FFFFFF;
            }}
            QLabel#QueueNowPlayingSubtitle {{
                font-weight: 500; font-size: 12px; color: rgba(255,255,255,0.55);
            }}
            QLabel#QueueRowArt {{
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: 6px;
            }}
            QLabel#QueueRowTitle {{
                font-weight: 700; font-size: 13px; color: #FFFFFF;
            }}
            QLabel#QueueRowArtist {{
                font-weight: 500; font-size: 11px; color: rgba(255,255,255,0.55);
            }}
            QPushButton#ShelfNavButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 13px;
                padding: 0px;
                font-size: 15px;
                font-weight: 700;
                color: rgba(255, 255, 255, 0.7);
            }}
            QPushButton#ShelfNavButton:hover {{
                background-color: rgba(255, 255, 255, 0.14);
                color: #FFFFFF;
            }}
            
            QListWidget {{
                background-color: {panel_bg};
                border: none;
                border-radius: 12px;
                color: #FFFFFF;
                padding: 10px;
            }}
            QListWidget::item {{ color: #FFFFFF; border: none; border-radius: 8px; padding: 6px; }}
            QListWidget::item:hover {{ background-color: {panel_hover}; }}

            /* Multi-select highlight for the Library track list - styled
               to match the app's own translucent-white language instead
               of the OS/Fusion default selection blue, and a touch
               stronger than plain :hover so a multi-selection stays
               readable against NowPlayingListWidget's own animated
               "now playing" pill (painted underneath this, in
               paintEvent()) landing on one of the same rows. */
            QListWidget#SongListWidget::item:selected {{
                background-color: rgba(255, 255, 255, 0.16);
            }}
            QListWidget#SongListWidget::item:hover {{
                background-color: rgba(255, 255, 255, 0.09);
            }}

            QListWidget#QueueListWidget::item {{
                padding: 0px;
                margin: 0px;
                border: none;
                background: transparent;
            }}
            QListWidget#QueueListWidget::item:hover {{ background-color: {panel_hover}; }}
            QListWidget#QueueListWidget::item:selected {{ background: transparent; }}

            QListWidget#PlaylistDetailList {{
                background: transparent;
                border: none;
                border-radius: 0px;
                padding: 0px;
            }}
            QListWidget#PlaylistDetailList::item {{
                padding: 0px;
                margin: 0px;
                border: none;
                background: transparent;
            }}
            QListWidget#PlaylistDetailList::item:hover {{ background: transparent; }}
            QListWidget#PlaylistDetailList::item:selected {{ background: transparent; }}

            QWidget#PlaylistDetailPage {{ background: transparent; }}
            QLabel#PlaylistDetailCover {{
                background-color: rgba(255, 255, 255, 0.05);
                border-radius: 16px;
            }}
            QLabel#PlaylistDetailTitle {{ font-size: 28px; font-weight: 800; color: #FFFFFF; }}
            QLabel#PlaylistDetailSubtitle {{ font-size: 12px; font-weight: 600; color: rgba(255,255,255,0.55); }}
            QPushButton#PlaylistDetailPlayButton {{
                background-color: #FFFFFF;
                color: #000000;
                border: 1px solid rgba(0, 0, 0, 0.18);
                border-radius: 18px;
                padding: 8px 24px;
                font-weight: 800;
                font-size: 13px;
            }}
            QPushButton#PlaylistDetailPlayButton:hover {{ background-color: rgba(255, 255, 255, 0.88); }}
            QPushButton#PlaylistDetailMenuButton {{
                background-color: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 16px;
                padding: 4px 14px;
                font-size: 16px;
                font-weight: 700;
            }}
            QPushButton#PlaylistDetailMenuButton:hover {{ background-color: rgba(255, 255, 255, 0.12); }}

            QLabel#PlaylistRowRank {{ font-weight: 600; font-size: 12px; color: rgba(255,255,255,0.4); }}
            QLabel#PlaylistRowArt {{
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: 6px;
            }}
            QLabel#PlaylistRowTitle {{ font-weight: 700; font-size: 13px; color: #FFFFFF; }}
            QLabel#PlaylistRowArtist {{ font-weight: 500; font-size: 11px; color: rgba(255,255,255,0.55); }}
            QLabel#PlaylistRowDuration {{ font-weight: 500; font-size: 11px; color: rgba(255,255,255,0.45); }}

            QListWidget#AlbumGrid::item {{
                padding: 0px;
                margin: 0px;
                border: none;
                background: transparent;
            }}
            QListWidget#AlbumGrid::item:hover {{ background: transparent; }}
            QListWidget#AlbumGrid::item:selected {{ background: transparent; }}

            QListWidget#HomeShelfGrid {{
                background: transparent;
                border: none;
                border-radius: 0px;
                padding: 0px;
            }}
            QListWidget#HomeShelfGrid::item {{
                padding: 0px;
                margin: 0px;
                border: none;
                background: transparent;
            }}
            QListWidget#HomeShelfGrid::item:hover {{ background: transparent; }}
            QListWidget#HomeShelfGrid::item:selected {{ background: transparent; }}
            
            QWidget#BottomPanel {{
                background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(40, 44, 54, 0.35), stop:1 rgba(20, 22, 28, 0.65));
                border: 1px solid rgba(255, 255, 255, 0.09);
                border-radius: 16px;
            }}
            
            QSlider#TimelineSlider {{
                background: transparent;
                height: 16px;
            }}
            QSlider#TimelineSlider::groove:horizontal {{
                border: none;
                background: rgba(255, 255, 255, 0.08);
                height: 6px;
                border-radius: 3px;
            }}
            QSlider#TimelineSlider::sub-page:horizontal {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {accent}, stop:1 #FFFFFF);
                border-radius: 3px;
            }}
            QSlider#TimelineSlider::handle:horizontal {{
                background: #FFFFFF;
                border: none;
                width: 6px;
                height: 14px;
                margin: -4px 0px;
                border-radius: 3px;
            }}
            
            QSlider#VolumeSlider::groove:horizontal {{
                border: none;
                background: rgba(255, 255, 255, 0.12);
                height: 4px;
                border-radius: 2px;
            }}
            QSlider#VolumeSlider::sub-page:horizontal {{
                background: rgba(255, 255, 255, 0.6);
                border-radius: 2px;
            }}
            QSlider#VolumeSlider::handle:horizontal {{
                background: #FFFFFF;
                width: 8px;
                height: 8px;
                margin: -2px 0px;
                border-radius: 4px;
            }}

            QLineEdit#SearchBox {{
                background-color: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 6px;
                padding: 3px 8px;
                color: #FFFFFF;
                font-size: 11px;
            }}
            QLineEdit#SearchBox:focus {{
                background-color: rgba(255, 255, 255, 0.12);
                border: 1px solid rgba(255, 255, 255, 0.25);
            }}
        """)

    # ------------------------------------------------------- Image helpers --
    def make_pixmap_rounded(self, src_pixmap: QPixmap, radius: int = 10) -> QPixmap:
        if src_pixmap.isNull():
            return src_pixmap
        size = src_pixmap.size()
        rounded_image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        rounded_image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded_image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        path = QPainterPath()
        path.addRoundedRect(0, 0, size.width(), size.height(), radius, radius)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, src_pixmap)
        painter.end()
        return QPixmap.fromImage(rounded_image)

    def cover_bytes_to_pixmap(self, cover_bytes: Optional[bytes], size: int = COVER_SIZE, radius: int = 8) -> QPixmap:
        if cover_bytes:
            pixmap = QPixmap()
            if pixmap.loadFromData(cover_bytes):
                square = pixmap.scaled(
                    size, size,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                ).copy(0, 0, size, size)
                return self.make_pixmap_rounded(square, radius=radius)
        placeholder = QPixmap(size, size)
        placeholder.fill(QColor(38, 42, 50))
        return self.make_pixmap_rounded(placeholder, radius=radius)

    # (glyph, gradient-top-left, gradient-bottom-right) per smart mix - each
    # one gets its own little "theme" so the Made For You shelf doesn't turn
    # into a wall of identical purple tiles once there's more than one
    # generated mix living on it. Picked to loosely evoke each mix's idea:
    # Replay Mix's original violet stays as the default/fallback look.
    MIX_STYLES = {
        "replay":              ("\u266B", QColor(96, 68, 158), QColor(42, 46, 96)),    # music note - violet
        "on_repeat":           ("\u21BB", QColor(190, 54, 68), QColor(70, 18, 26)),    # repeat arrow - crimson
        "forgotten_favorites": ("\u2661", QColor(150, 126, 84), QColor(58, 46, 34)),   # heart outline - faded sepia
        "night_owl":           ("\u263E", QColor(28, 32, 74), QColor(8, 9, 20)),       # crescent moon - midnight blue
        "morning_mix":         ("\u2600", QColor(255, 170, 66), QColor(255, 92, 74)),  # sun - sunrise orange
        "weekend_mix":         ("\u2726", QColor(0, 160, 150), QColor(0, 78, 110)),    # sparkle - teal
        "album_rewind":        ("\u27F2", QColor(150, 96, 56), QColor(64, 38, 28)),    # circular arrow - vinyl brown
        "month_rewind":        ("\u2605", QColor(186, 58, 186), QColor(58, 20, 88)),   # star - wrapped magenta
        "artist_top":          ("\u2605", QColor(180, 140, 40), QColor(80, 56, 12)),   # star - gold, an artist's own Top Songs mix
        "playlist":            ("\u2630", QColor(46, 125, 96), QColor(18, 54, 44)),    # list glyph - emerald, user-created playlists
    }

    def generate_mix_cover_pixmap(self, style: str = "replay", size: int = COVER_SIZE, radius: int = 8,
                                   override_colors: Optional[tuple] = None) -> QPixmap:
        # A generated cover for smart-mix "albums" that aren't real
        # scanned folders (e.g. Replay Mix) - a gradient tile with a
        # glyph, visually distinct enough to read as "this one's
        # different" from a real album cover. `style` looks up
        # MIX_STYLES so every mix gets its own glyph/gradient rather than
        # sharing one look. override_colors, if given, replaces just the
        # (color_a, color_b) pair while keeping that style's glyph - used
        # by playlists (see _playlist_cover_colors()) so every playlist
        # still reads as "a playlist" (same list glyph) while each one
        # gets its own distinct color instead of all sharing MIX_STYLES'
        # one fixed "playlist" gradient.
        glyph, color_a, color_b = self.MIX_STYLES.get(style, self.MIX_STYLES["replay"])
        if override_colors is not None:
            color_a, color_b = override_colors
        pixmap = QPixmap(size, size)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        gradient = QLinearGradient(0, 0, size, size)
        gradient.setColorAt(0.0, color_a)
        gradient.setColorAt(1.0, color_b)
        painter.fillRect(0, 0, size, size, gradient)
        painter.setPen(QColor(255, 255, 255, 210))
        font = QFont(UI_FONT_FAMILIES, int(size * 0.4), QFont.Weight.Bold)
        painter.setFont(font)
        # AlignCenter alone only centers the font's logical line-height
        # box, not this specific glyph's actual visual ink - which for a
        # symbol character like these is very often lopsided (extra
        # descender space under a music note that isn't there for a sun,
        # a crescent moon's ink sitting further to one side than a star's
        # does, ...), so every icon ended up looking slightly - and each
        # one differently - off-center depending on its own shape.
        # tightBoundingRect gives the real painted-pixel extents for this
        # exact glyph at this exact font, which then gets centered
        # against the actual tile by hand instead of trusting the font's
        # own (glyph-agnostic) metrics to already be centered.
        metrics = QFontMetrics(font)
        ink_rect = metrics.tightBoundingRect(glyph)
        x = (size - ink_rect.width()) / 2 - ink_rect.left()
        y = (size - ink_rect.height()) / 2 - ink_rect.top()
        painter.drawText(QPointF(x, y), glyph)
        painter.end()
        return self.make_pixmap_rounded(pixmap, radius=radius)

    def _is_synthetic_playback_key(self, key: Optional[str]) -> bool:
        # True for any "album" that isn't a real scanned folder - a smart
        # mix, a user playlist, or the ephemeral single-track queue
        # context (see QUEUE_KEY) - all of which can span tracks from many
        # different real albums, so (like the smart-mix-only check this
        # generalizes) a specific track's own embedded cover art makes
        # more sense to display than one generated tile pretending to
        # represent the whole thing.
        return bool(key) and (
            key.startswith("__mix__") or key.startswith(self.PLAYLIST_KEY_PREFIX) or key == self.QUEUE_KEY
        )

    def _current_display_cover_bytes(self) -> Optional[bytes]:
        # A virtual mix (Replay Mix etc.) has no single real cover of its
        # own - album_display_meta's cover_bytes for it is just None - so
        # Showcase/Lyrics need this specific track's own embedded art
        # instead (cached in play_track_at, not re-read here). Regular
        # albums just use the album's own cover_bytes as before.
        if self._is_synthetic_playback_key(self.active_playing_album_key):
            return self._current_track_cover_bytes
        meta = self.album_display_meta.get(self.active_playing_album_key)
        return meta.get("cover_bytes") if meta else None

    def compute_average_color(self, pixmap: QPixmap) -> QColor:
        if not pixmap or pixmap.isNull():
            return QColor(18, 20, 24)
        tiny = pixmap.toImage().scaled(
            1, 1, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        base = QColor(tiny.pixel(0, 0))
        return QColor(int(base.red() * 0.28), int(base.green() * 0.30), int(base.blue() * 0.34))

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
        cache_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not cache_dir:
            cache_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
        os.makedirs(cache_dir, exist_ok=True)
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
        # Pinned albums also get a shortcut copy in their own section
        # above (see rebuild_pinned_grid) - but stay right here too, in
        # their normal alphabetical spot, rather than being pulled out of
        # the library entirely. Both copies pick up the star badge
        # automatically via _add_card's set_pinned() call below.
        for key in self.sorted_album_keys:
            meta = self.album_display_meta[key]
            self._add_card(key, "album", meta["title"], meta["artist"], meta["pixmap"])
        self.album_grid.update_height()
        self._refresh_now_playing_outlines(force=True)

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
        if card.mode == "album":
            if not card.album_key or card.album_key.startswith("__mix__"):
                return  # a smart mix's tile isn't pinnable/queueable as "an album"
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

        self.album_grid.clear()
        self._clear_card_selection()
        self.grid_mode = "search"
        
        for album_key in self.sorted_album_keys:
            meta = self.album_display_meta[album_key]
            tracks = self.album_tracks[album_key]
            
            for path in tracks:
                track_title = self.get_track_title(path)
                if query in track_title.lower() or query in meta["artist"].lower():
                    card = self._add_card(album_key, "track", track_title, meta["artist"], meta["pixmap"], track_path=path)
                    # Search results keep the single-click-to-play
                    # convention they've always had - only Home's track
                    # cards (see refresh_home_shelves) need the
                    # double-click gate.
                    card.plays_immediately_on_click = True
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

    def play_track_at(self, row: int, autoplay: bool = True, resume_position_ms: int = 0):
        if not (0 <= row < len(self.active_playing_tracks)):
            return
        path = self.active_playing_tracks[row]
        if not os.path.exists(path):
            self.status_label.setText(f"File missing, skipping: {os.path.basename(path)}")
            self.status_label.setVisible(True)
            # Looked up in one pass (not by recursing once per missing
            # file - a whole unplugged drive's worth of tracks used to
            # be able to hit Python's recursion limit), and following the
            # shuffle order when shuffling rather than album order.
            next_row = self._next_existing_track_after(row)
            if next_row is None:
                self._stop_at_end_of_context()
            else:
                self.play_track_at(next_row, autoplay=autoplay, resume_position_ms=0)
            return

        self.current_track_index = row
        self._track_change_counter += 1
        self._load_lyrics_for_track(path)
        if self.playback_mode == 3 and self.active_playing_album_key != self.QUEUE_KEY:
            # Keeps shuffle_order valid for whatever's actually playing
            # now, without regenerating it on every single track (only a
            # genuinely new context - see _ensure_shuffle_order - triggers
            # a reshuffle here; normal shuffled advancement already
            # updated shuffle_position itself back in play_next()).
            self._ensure_shuffle_order()
        # The authoritative refresh call for "now playing" card outlines -
        # every path that starts a track (normal advance, a click, the
        # queue, resuming a session) ends up here, so this is the one
        # place guaranteed to see the final, correct current_track_index/
        # active_playing_tracks state. Other call sites elsewhere (e.g.
        # _start_playing_browsed_album) also call this before invoking
        # play_track_at - that's harmless, just a premature pass using
        # about-to-be-stale state that this call immediately supersedes.
        self._refresh_now_playing_outlines()

        # If nothing's been manually browsed in Library yet this session
        # (it's still sitting on the empty "Select an album" placeholder),
        # default that panel to whatever's actually playing instead of
        # leaving it blank - without this, playing something that never
        # goes through Library at all (a playlist, a Home mix, Artist Top
        # Songs...) left the panel looking like nothing was happening,
        # even mid-playback.
        #
        # Uses active_playing_album_key itself - the exact same context
        # key a smart mix's own card already browses to when you click
        # it (see _play_card) - rather than resolving each track's own
        # real album individually. That distinction matters for a
        # playlist/mix specifically: resolving per-track would show a
        # different real album for every track as playback moves through
        # them (and only the very first track would ever get a match,
        # since after that browsing_album_key is no longer None so this
        # block stops running). Browsing the playlist/mix's own key
        # instead shows its own tracklist - like _build_playlists_view's
        # dedicated view - and keeps matching correctly for every track
        # in it, not just the first.
        #
        # The one exception is QUEUE_KEY - a manually-queued track has no
        # tracklist of its own to show, so that specific case still falls
        # back to the track's real album instead.
        #
        # Only fires while browsing_album_key is still None - the moment
        # someone actually clicks into an album themselves it stops being
        # None, and this stops applying, so it never yanks anyone away
        # from a browse they started on purpose (same principle
        # play_playlist's own comment already covers for playback itself).
        if self.browsing_album_key is None:
            auto_key = self.active_playing_album_key
            if auto_key == self.QUEUE_KEY:
                auto_key = self.track_to_album_key.get(path)
            if auto_key:
                self.display_album_tracks_by_key(auto_key)

        # Keeps the Library page's track panel in sync on every track
        # change, not just while browsing exactly what's playing (see
        # _library_row_for_playing_track) - previously this only updated
        # when browsing_album_key == active_playing_album_key literally,
        # so starting playback from somewhere else entirely (a playlist,
        # a Home mix...) left whatever the panel was already showing
        # stuck highlighted on a track that wasn't playing anymore.
        # Only animate the sweep for a same-context advance (skipping
        # within the very thing being browsed) - a jump in from an
        # unrelated context has no meaningful "previous row" of its own
        # here to glide from.
        same_context = self.browsing_album_key == self.active_playing_album_key
        self.song_list_widget.set_now_playing_row(self._library_row_for_playing_track(), animate=autoplay and same_context)
        self._refresh_top_songs_now_playing(animate=autoplay)

        self.player.setSource(QUrl.fromLocalFile(path))
        if resume_position_ms > 0:
            # Best-effort immediate seek - harmless if the backend isn't
            # ready to honor it yet, since handle_media_status() re-applies
            # this once LoadedMedia actually confirms the track is ready.
            self.player.setPosition(resume_position_ms)
            self._pending_resume_position_ms = resume_position_ms
        if autoplay:
            self.player.play()
        self.play_btn.set_playing(autoplay)
        self.is_playing = autoplay
        self._mpris_notify({"Metadata": self.mpris_metadata(), "PlaybackStatus": "Playing" if autoplay else "Paused"})
        if HAS_DBUS_PYTHON:
            if autoplay:
                self._mpris_position_timer.start()
            # Extra insurance alongside _on_mpris_art_ready: some widgets
            # have proven picky about exactly when they first read a
            # property relative to their own startup/subscription timing
            # (same class of issue Volume had). A follow-up push a moment
            # later costs nothing and catches art that finished writing
            # just after the track started.
            QTimer.singleShot(1500, lambda: self._mpris_notify({"Metadata": self.mpris_metadata()}))

        # If we're connected to a Chromecast, push this track to it too -
        # casting was previously only triggered once, right after connecting,
        # so any track played afterwards never made it to the speaker.
        if autoplay and self.chromecast_device and self.cast_media_controller:
            self.cast_current_track()

        track_title = self.get_track_title(path)
        self.now_playing_label.setText(track_title)

        # Pull precise metadata
        extracted_artist, extracted_album, _, extracted_cover_bytes = read_track_tags(path)
        meta = self.album_display_meta.get(self.active_playing_album_key)
        # Cached for open_showcase_view()/open_lyrics_view() too (see
        # _current_display_cover_bytes) rather than each re-reading the
        # file separately.
        self._current_track_cover_bytes = extracted_cover_bytes

        final_artist = extracted_artist if extracted_artist != "Unknown Artist" else (meta.get("artist", "Unknown Artist") if meta else "Unknown Artist")
        final_album = extracted_album if extracted_album else (meta.get("title", "") if meta else "")

        self.now_playing_artist_label.setText(final_artist)

        # A virtual mix (e.g. Replay Mix), an opened playlist, or a
        # manually-queued track (see QUEUE_KEY) can all span tracks from
        # many different real albums, so a single generated/cached tile
        # wouldn't mean anything as "now playing" art - use this specific
        # track's actual embedded cover instead, falling back to the
        # generic tile only if this particular track has no cover of its
        # own. Regular albums just use the already-decoded, cached album
        # pixmap (same image in practice, cheaper than re-decoding it from
        # every track).
        is_synthetic = self._is_synthetic_playback_key(self.active_playing_album_key)
        display_pixmap = None
        if is_synthetic and extracted_cover_bytes:
            display_pixmap = self.cover_bytes_to_pixmap(extracted_cover_bytes)
        elif meta and meta.get("pixmap") is not None:
            display_pixmap = meta["pixmap"]

        if display_pixmap is not None:
            self.apply_theme(self.compute_average_color(display_pixmap))
            self.now_playing_art.setPixmap(
                display_pixmap.scaled(60, 60, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )

# LAST.FM INTEGRATION:
        # Reset the repeat lockout state for this play instance, then update Now Playing status
        self.current_scrobbled = False
        self._play_logged_for_current_track = False
        # Last.fm wants the time playback actually *started* - for the
        # paused resume-load at launch that's whenever Play gets pressed
        # (toggle_play fills it in then), not when the app opened.
        self.current_track_start_ts = int(time.time()) if autoplay else None
        self._pending_now_playing = None
        # Elapsed-listening-time tracking (_accumulate_listening_time)
        # starts fresh for every new track - carrying over the previous
        # track's last-known position would otherwise compute one huge
        # bogus "delta" against this track's very different starting
        # position. If the new track happens to belong to whichever
        # artist page is currently open, this also gives its live "Time
        # Listened" ticker an up-to-date baseline to start ticking from.
        self._listening_time_last_position = None
        self._listening_time_last_path = None
        # This playthrough hasn't accumulated any genuine listening yet -
        # _maybe_log_play checks this, not raw position, so a resumed or
        # skipped-to starting point doesn't get mistaken for time
        # actually spent listening.
        self._current_track_elapsed_listened_ms = 0
        if self.artist_filter_name:
            self._refresh_artist_your_stats(self.artist_filter_name, animate=False)
        session_key = self.settings.value("lfm_sk", None)

        # Don't ping Last.fm as "now playing" for a resumed-but-not-yet-
        # actually-playing track - nothing is actually playing yet.
        if session_key and final_artist != "Unknown Artist":
            if autoplay:
                self.send_now_playing_update(final_artist, track_title, final_album)
            else:
                # Sent by toggle_play once this resumed track really starts.
                self._pending_now_playing = (final_artist, track_title, final_album)

        self.refresh_views_if_active()
        if resume_position_ms <= 0:
            # Skipped for the resume-load call itself - player.position()
            # doesn't reflect the seek above yet (media hasn't finished
            # loading), so saving here would just overwrite the correct,
            # just-read-from-settings position with a stale 0.
            self._save_resume_state()

    def _save_resume_state(self):
        # Called on every track change, periodically while playing
        # (resume_save_timer), on pause, and on close - so a crash or
        # force-quit doesn't lose more than ~10s of progress, not just a
        # clean exit. Piggybacks the listening-time ledger's own save
        # onto these exact same call sites rather than wiring up a
        # second timer for it - it wants the same "don't lose more than
        # ~10s of it on a crash" guarantee anyway.
        self._save_listening_time()
        if self.current_track_index == -1 or not self.active_playing_album_key:
            return
        self.settings.setValue("resume_album_key", self.active_playing_album_key)
        self.settings.setValue("resume_track_row", self.current_track_index)
        self.settings.setValue("resume_position_ms", self.player.position())

    def _resolve_resume_target(self) -> tuple:
        # Pure lookup, no side effects - just figures out what (if
        # anything) should be resumed, so on_scan_complete can pre-set
        # browsing_album_key before the grid is built (for the selection
        # highlight) and actually load it after. Returns
        # (album_key, track_row, position_ms), or (None, -1, 0) if there's
        # nothing valid to resume (first-ever launch, or the saved album
        # isn't in the library anymore).
        album_key = self.settings.value("resume_album_key", None)
        if not album_key or album_key not in self.album_tracks:
            return None, -1, 0

        try:
            row = int(self.settings.value("resume_track_row", -1))
            position_ms = int(self.settings.value("resume_position_ms", 0))
        except (TypeError, ValueError):
            return None, -1, 0

        if not (0 <= row < len(self.album_tracks[album_key])):
            return None, -1, 0

        return album_key, row, max(0, position_ms)

    def _regenerate_shuffle_order(self):
        # A fresh shuffled visiting order for the current
        # active_playing_tracks - position 0 is always wherever's playing
        # right now (so shuffle_position can start at 0 and "what's next"
        # is simply shuffle_order[shuffle_position + 1:] from here on),
        # everything else shuffled after it.
        count = len(self.active_playing_tracks)
        self._shuffle_order_for_tracks = self.active_playing_tracks
        if count == 0:
            self.shuffle_order = []
            self.shuffle_position = -1
            return
        start = self.current_track_index if 0 <= self.current_track_index < count else 0
        others = [i for i in range(count) if i != start]
        random.shuffle(others)
        self.shuffle_order = [start] + others
        self.shuffle_position = 0

    def _ensure_shuffle_order(self):
        # Regenerates only if this is genuinely a different track list
        # than shuffle_order was last built for - compared by identity,
        # not equality/content, since every real context change (a new
        # album, mix, or playlist starting) always assigns a brand new
        # list object to active_playing_tracks, even on the rare occasion
        # its contents would happen to match the previous one exactly.
        if self._shuffle_order_for_tracks is not self.active_playing_tracks:
            self._regenerate_shuffle_order()

    def play_previous(self):
        # Standard player behaviour: a few seconds into a track, Previous
        # restarts it; only near the start does it go to the prior track.
        # Also gives Previous something to do on the first track (or the
        # first shuffled one), where it used to do nothing at all.
        if self.player.position() > 3000 or (
            self.playback_mode == 3 and self.active_playing_album_key != self.QUEUE_KEY
            and self.shuffle_position <= 0
        ) or (self.playback_mode != 3 and self.current_track_index <= 0):
            self.player.setPosition(0)
            self._mpris_notify_seeked()
            self._queue_chromecast_seek(0)
            return
        self._go_to_previous_track()

    def _go_to_previous_track(self):
        # The actual "go back one track" step of play_previous, without its
        # restart-if-past-3-seconds rule - also used when the speaker
        # itself went back ("Hey Google, previous song").
        if self.playback_mode == 3 and self.active_playing_album_key != self.QUEUE_KEY:
            # Walks shuffle_order backwards, mirroring play_next()'s
            # forward walk - using plain current_track_index - 1 here
            # instead (the sequential-previous track, ignoring shuffle
            # entirely) would leave shuffle_position pointing at
            # wherever it was, desynced from where playback actually is,
            # so the next "Next" press would jump somewhere unrelated to
            # where "Previous" just went.
            self._ensure_shuffle_order()
            if self.shuffle_position > 0:
                self.shuffle_position -= 1
                self.play_track_at(self.shuffle_order[self.shuffle_position])
            return
        if self.current_track_index > 0:
            self.play_track_at(self.current_track_index - 1)

    def play_next(self):
        # The manual queue always wins - "Play Next"/"Add to Queue" is a
        # deliberate, explicit interruption, so it takes priority over
        # shuffle/repeat and whatever album/mix/playlist would otherwise
        # play next.
        if self.play_queue:
            self._play_next_from_queue()
            return

        if self.active_playing_album_key == self.QUEUE_KEY and self._queue_return_context is not None:
            # The queue just drained on the track that finished - hand
            # playback back to wherever regular context (the album/mix/
            # playlist that was interrupted) left off, then fall straight
            # through into the exact same advance logic below, as if the
            # queue had never intervened.
            tracks, album_key, index = self._queue_return_context
            self._queue_return_context = None
            self.active_playing_tracks = tracks
            self.active_playing_album_key = album_key
            self.current_track_index = index
            self._refresh_now_playing_outlines()

        if self.playback_mode == 3 and len(self.active_playing_tracks) > 1:
            self._ensure_shuffle_order()
            if self.shuffle_position + 1 < len(self.shuffle_order):
                self.shuffle_position += 1
                self.play_track_at(self.shuffle_order[self.shuffle_position])
            else:
                # Reached the end of this shuffled lap - reshuffle and
                # keep going rather than just stopping, the same way
                # shuffle has always kept playing indefinitely without
                # needing repeat-playlist also turned on. Jumps straight
                # to position 1 (skipping the fresh order's position 0,
                # which is just a placeholder for the track that already
                # finished) so this doesn't immediately replay it.
                self._regenerate_shuffle_order()
                self.shuffle_position = 1 if len(self.shuffle_order) > 1 else 0
                self.play_track_at(self.shuffle_order[self.shuffle_position])
            return

        if self.current_track_index + 1 < len(self.active_playing_tracks):
            self.play_track_at(self.current_track_index + 1)
        else:
            if self.playback_mode == 1 and self.active_playing_tracks:
                self.play_track_at(0)
            else:
                self._stop_at_end_of_context()

    def _stop_at_end_of_context(self):
        # Also reached when a missing file is picked while another song is
        # still playing - actually silence it (and the speaker), don't just
        # flip the button, or the old song carries on uncounted.
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        if (self.is_playing and self.chromecast_device and self.cast_media_controller
                and self._cast_loaded_path is not None and not self._suppress_cast_commands):
            self._send_cast_media_command({"type": "PAUSE"})
        self.play_btn.set_playing(False)
        self.is_playing = False
        self._refresh_playlist_detail_play_button()
        self._mpris_notify({"PlaybackStatus": "Stopped"})
        if HAS_DBUS_PYTHON:
            self._mpris_position_timer.stop()

    def _next_existing_track_after(self, row: int):
        # The next track index after `row` whose file actually exists, in
        # whatever order playback is really following - or None if there
        # isn't one left.
        tracks = self.active_playing_tracks
        if self.playback_mode == 3 and self.active_playing_album_key != self.QUEUE_KEY:
            self._ensure_shuffle_order()
            if row in self.shuffle_order:
                start = self.shuffle_order.index(row) + 1
                for pos in range(start, len(self.shuffle_order)):
                    index = self.shuffle_order[pos]
                    if 0 <= index < len(tracks) and os.path.exists(tracks[index]):
                        self.shuffle_position = pos
                        return index
                return None
        candidates = list(range(row + 1, len(tracks)))
        if self.playback_mode == 1:
            candidates += list(range(0, row))  # repeat-playlist wraps around
        for index in candidates:
            if os.path.exists(tracks[index]):
                return index
        return None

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


# ------------------------------------------------------------- Last.FM Scrobble Operations --
    def open_lastfm_configuration(self):
        dialog = LastfmLoginDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.status_label.setText("Last.fm session connected and verified successfully!")
            self.status_label.setVisible(True)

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

        if not api_key or not secret or secret == "PUT_YOUR_LASTFM_API_SECRET_HERE" or not sk or not scrobble_enabled:
            return None
        return api_key, sk, secret

    def send_now_playing_update(self, artist: str, track: str, album: str):
        """Tell Last.fm a track has started playing. Does NOT count as a scrobble."""
        if hasattr(self, 'scrobble_timer') and self.scrobble_timer is not None:
            self.scrobble_timer.stop()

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

        np_worker = LastfmWorker("nowplaying", np_params, secret)
        np_worker.task_finished.connect(
            lambda success, msg: self.log_lastfm_response(
                "Last.fm: Now Playing registered!" if success else f"Last.fm NP Error: {msg}"
            )
        )
        self.lfm_async_threads.append(np_worker)
        np_worker.start()

    def submit_scrobble(self, artist: str, track: str, album: str, started_at: int = None):
        """Submit a completed listen to Last.fm as a scrobble. Call this once, after playback finishes."""
        creds = self._get_lastfm_credentials()
        if creds is None:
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
        scrobble_worker = LastfmWorker("scrobble", scrobble_params, secret)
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

    def _on_scrobble_finished(self, success: bool, msg: str, worker, entry: dict):
        getattr(self, "_inflight_scrobbles", {}).pop(id(worker), None)
        if success:
            self.log_lastfm_response("Last.fm: Track scrobbled successfully!")
            # We're evidently online again - send anything that failed earlier.
            self._flush_pending_scrobbles()
        elif worker.retryable:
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
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not data_dir:
            data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
        os.makedirs(data_dir, exist_ok=True)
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

        worker = LastfmWorker("scrobble", params, secret)

        def _done(success, msg, w=worker, sent=batch):
            self._scrobble_flush_in_flight = False
            if success or not w.retryable:
                # Sent - or rejected for good (bad data), in which case
                # retrying would just block everything queued behind it.
                remaining = [s for s in self._load_pending_scrobbles() if s not in sent]
                self._save_pending_scrobbles(remaining)
                if success:
                    self.log_lastfm_response(f"Last.fm: sent {len(sent)} saved scrobble(s)")
                else:
                    self.log_lastfm_response(f"Last.fm rejected saved scrobbles: {msg}")
                if success and remaining:
                    QTimer.singleShot(2000, self._flush_pending_scrobbles)

        worker.task_finished.connect(_done)
        self._scrobble_flush_in_flight = True
        self.lfm_async_threads.append(worker)
        worker.start()

    def dispatch_scrobble_submission(self):
        # Kept as an empty stub to ensure external hooks don't break
        pass

    def log_lastfm_response(self, msg: str):
        self.status_label.setText(msg)
        self.status_label.setVisible(True)
        # Garbage collect finished worker thread instances to keep memory consumption low
        self.lfm_async_threads = [t for t in self.lfm_async_threads if t.isRunning()]

    # ------------------------------------------------- Local play history --
    # A local, append-only log of tracks that were actually *listened to*
    # (not just skipped past) - the shared foundation Recently Played,
    # Most Played/On Repeat, and recommendations will all read from later,
    # rather than each bolting on a slightly different tracker of its own.
    # Nothing here talks to the network; it's purely local to this machine.
    def _play_history_path(self) -> str:
        # Same app-data directory convention as _library_cache_path, just
        # a different file - one JSON object per line (JSONL) rather than
        # one big JSON blob, since this grows by one small record at a
        # time for as long as the app is used, and appending a line is
        # far cheaper than rewriting a growing file from scratch on every
        # single play.
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not data_dir:
            data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
        os.makedirs(data_dir, exist_ok=True)
        return os.path.join(data_dir, "play_history.jsonl")

    def _listening_time_path(self) -> str:
        # Same app-data directory convention as _play_history_path, just
        # a compact single JSON object (path -> cumulative ms) rather
        # than an append-only log, since this repeatedly updates the
        # same handful of keys instead of growing indefinitely.
        data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if not data_dir:
            data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
        os.makedirs(data_dir, exist_ok=True)
        return os.path.join(data_dir, "listening_time.json")

    def _load_listening_time(self) -> dict:
        try:
            with open(self._listening_time_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            loaded = {k: int(v) for k, v in data.items() if isinstance(v, (int, float)) and v > 0}
        except FileNotFoundError:
            loaded = {}  # first-ever launch
        except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError):
            # Corrupt file (e.g. from a crash before saves were atomic).
            # Start empty, but set the bad file aside rather than letting
            # the next save overwrite it, so it can still be recovered.
            loaded = {}
            path = self._listening_time_path()
            try:
                os.replace(path, f"{path}.corrupt-{int(time.time())}")
                print(f"[Listening time] {path} was unreadable - moved it aside")  # Debug
            except OSError:
                pass

        # One-time migration, gated on its own settings flag rather than
        # "does listening_time.json exist" - that file can legitimately
        # already exist with a little bit of real, precisely-tracked
        # data (someone who played a few songs after this ledger shipped
        # but before this backfill did), and gating on file existence
        # would mistake that for "already migrated" and skip backfilling
        # everything from before - see _backfill_listening_time_from_play_history.
        if not self.settings.value("listening_time_backfilled_v1", False, type=bool):
            loaded = self._backfill_listening_time_from_play_history(loaded)
            self.settings.setValue("listening_time_backfilled_v1", True)

        return loaded

    def _backfill_listening_time_from_play_history(self, existing: dict) -> dict:
        # Rather than starting everyone at a jarring "0 min" the moment
        # this ledger shipped, fills in a starting estimate - duration ×
        # play count, exactly the approximation "Time Listened" relied
        # on everywhere before this feature - for anything that doesn't
        # already have a real, precisely-tracked entry in `existing`.
        # Never overwrites an entry that's already there; only adds
        # what's missing. Real, exact tracking
        # (_accumulate_listening_time) takes over for everything played
        # from here on.
        counts: dict[str, int] = {}
        for record in self.get_recent_plays():
            path = record.get("path")
            if not path or path in existing or not os.path.exists(path):
                continue
            counts[path] = counts.get(path, 0) + 1
        for path, count in counts.items():
            existing[path] = self._track_duration_ms(path) * count
        try:
            write_json_atomic(self._listening_time_path(), existing)
        except OSError:
            # Non-fatal - worst case this one-time backfill just doesn't
            # persist and quietly retries on the next launch instead.
            pass
        return existing

    def _save_listening_time(self):
        if not self._listening_time_dirty:
            return
        try:
            write_json_atomic(self._listening_time_path(), self.track_listening_ms)
            self._listening_time_dirty = False
        except OSError:
            # Non-fatal, same tolerance every other cache write in this
            # file uses - worst case whatever accumulated since the last
            # successful save doesn't persist.
            pass

    def _maybe_log_play(self):
        # Only counts once "meaningfully listened to" - past 30 seconds
        # or half the track, whichever is shorter - so instant-skipping
        # through a track doesn't pollute the data the way logging on
        # track-start would. Checked against actual accumulated
        # listening time for this playthrough
        # (_current_track_elapsed_listened_ms, built up by
        # _accumulate_listening_time) rather than raw playback position -
        # seeking straight to the 40-second mark the moment a track
        # starts shouldn't count as a play any more than fast-forwarding
        # through it would; only genuinely elapsed listening does. Gated
        # on is_playing so a resumed-but-paused session (see
        # _resolve_resume_target/play_track_at) doesn't immediately
        # re-log a play just because the saved position already happened
        # to be past the threshold - that position was already earned
        # during a previous real listen, not this one.
        if self._play_logged_for_current_track or not self.is_playing:
            return
        if self.current_track_index == -1 or not self.active_playing_tracks:
            return

        duration_ms = self.player.duration()
        if duration_ms <= 0:
            return  # duration not known yet - try again on the next tick

        threshold_ms = min(30000, duration_ms / 2)
        if self._current_track_elapsed_listened_ms < threshold_ms:
            return

        self._play_logged_for_current_track = True
        path = self.active_playing_tracks[self.current_track_index]
        # active_playing_album_key is whatever shelf/album playback was
        # started from - if that happens to be a smart mix (Replay Mix,
        # Morning Mix, On Repeat, ...), logging it as-is would mean the
        # play never counts toward Jump Back In/Recently Played/Most
        # Played, which all deliberately ignore "__mix__..." keys. Every
        # track a mix contains is still really from a real scanned album
        # though, so resolve that real album via track_to_album_key
        # first - falling back to active_playing_album_key only for a
        # path that genuinely isn't in the scanned library (shouldn't
        # normally happen, but better to log something than nothing).
        real_album_key = self.track_to_album_key.get(path, self.active_playing_album_key)
        # Separately, also records the *context* this play actually came
        # through (a Made For You mix, a playlist, or a real album/
        # QUEUE_KEY - whatever active_playing_album_key genuinely is) -
        # kept apart from real_album_key so nothing about Recently
        # Played/Most Played/Jump Back In's own album-and-track logic
        # above changes, but Jump Back In can additionally recognize
        # "you've been listening to this mix/playlist a lot itself" (see
        # get_jump_back_in_entries) - something the real-album
        # attribution alone can't ever show, since a mix's whole point is
        # drawing from many different albums at once.
        self._log_play(path, real_album_key, context_key=self.active_playing_album_key)
        self._maybe_refresh_live_artist_stats(real_album_key)
        # mark_home_shelves_dirty() otherwise only ever actually recomputes
        # anything on startup, on switching to the Home tab, or on
        # pinning/unpinning an album - nothing previously re-rendered Jump
        # Back In/Made For You/etc. just because a new play got logged, so
        # staying on the Home tab while actually playing something (or
        # playing from Home itself) meant the shelves never visibly
        # updated no matter how much qualifying history piled up
        # underneath. Cheap to call here since this whole method is
        # already gated to run at most once per track (see
        # _play_logged_for_current_track above), not on every position
        # tick - and mark_home_shelves_dirty() itself only does the actual
        # (expensive) recompute if Home happens to be the visible tab
        # right now anyway.
        self.mark_home_shelves_dirty()

    def _log_play(self, path: str, album_key: Optional[str], context_key: Optional[str] = None):
        record = {"ts": int(time.time()), "path": path, "album_key": album_key}
        if context_key and context_key != album_key:
            # Only stored when it actually adds information - a play
            # started directly from its own real album already has
            # context_key == album_key, so omitting it there keeps the
            # vast majority of records exactly as small as they always
            # were. See get_jump_back_in_entries for the one thing that
            # reads this back out.
            record["context_key"] = context_key
        try:
            with open(self._play_history_path(), "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except OSError:
            # Non-fatal - worst case this one play just doesn't get
            # counted, same tolerance _save_library_cache uses for its
            # own writes.
            pass

    def get_recent_plays(self, limit: Optional[int] = None, since_ts: Optional[int] = None, until_ts: Optional[int] = None) -> list:
        # Returns raw play records, most recent first: [{"ts", "path", "album_key"}, ...].
        # until_ts is an exclusive upper bound - pass both since_ts and
        # until_ts together to select a closed-open window (e.g. one
        # specific calendar month for Month Rewind) rather than just an
        # open-ended "since X" floor.
        # Malformed lines (a truncated write, a corrupt file, etc.) are
        # skipped individually rather than discarding the whole log.
        records = []
        try:
            with open(self._play_history_path(), "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    ts = record.get("ts", 0)
                    if since_ts is not None and ts < since_ts:
                        continue
                    if until_ts is not None and ts >= until_ts:
                        continue
                    records.append(record)
        except OSError:
            return []

        records.reverse()  # file is oldest-first (append-only); callers want newest-first
        if limit is not None:
            records = records[:limit]
        return records

    def get_recently_played_albums(self, limit: int = 10) -> list:
        # Distinct album keys, ordered by their most recent play - an
        # album played five times shows up once, at its latest play time,
        # not five separate times.
        seen = set()
        ordered_keys = []
        for record in self.get_recent_plays():
            key = record.get("album_key")
            # Virtual mixes (Replay Mix etc.) aren't real albums someone's
            # been repeatedly listening to, and their membership shifts
            # over time anyway - excluded here so one doesn't recursively
            # show up in its own kind of shelf.
            if not key or key in seen or key.startswith("__mix__"):
                continue
            seen.add(key)
            ordered_keys.append(key)
            if len(ordered_keys) >= limit:
                break
        return ordered_keys

    def get_album_play_counts(self, since_ts: Optional[int] = None) -> dict:
        # album_key -> play count. Pass since_ts for a rolling window (e.g.
        # "last 7 days", for an On Repeat-style shelf) - omit it for
        # all-time Most Played counts.
        counts: dict = {}
        for record in self.get_recent_plays(since_ts=since_ts):
            key = record.get("album_key")
            if not key or key.startswith("__mix__"):
                continue
            counts[key] = counts.get(key, 0) + 1
        return counts

    def get_track_play_counts(self, since_ts: Optional[int] = None, until_ts: Optional[int] = None) -> dict:
        # path -> play count within [since_ts, until_ts). The shared
        # counting logic behind get_top_tracks and every other
        # track-level smart mix (On Repeat, Forgotten Favorites, Night
        # Owl/Morning Mix, Weekend Mix) - keeping it in one place means
        # they all agree on what counts as "a play" of a given track.
        counts: dict = {}
        for record in self.get_recent_plays(since_ts=since_ts, until_ts=until_ts):
            path = record.get("path")
            if not path or not os.path.exists(path):
                continue
            counts[path] = counts.get(path, 0) + 1
        return counts

    def get_top_tracks(self, since_ts: Optional[int] = None, until_ts: Optional[int] = None, limit: int = 30) -> list:
        # Individual track paths ranked by play count - the track-level
        # counterpart to get_album_play_counts, and what Replay Mix is
        # built from (see refresh_replay_mix). Unlike the album-level
        # shelves, this deliberately doesn't care which album a track
        # came from - two favorite tracks from two different albums both
        # count on equal footing here.
        counts = self.get_track_play_counts(since_ts=since_ts, until_ts=until_ts)
        ranked = sorted(counts.keys(), key=lambda p: counts[p], reverse=True)
        return ranked[:limit]

    def get_fun_stats(self) -> dict:
        # Backs Settings > Statistics - a lightweight, all-time "Wrapped"-
        # style summary. Deliberately its own single pass over
        # get_recent_plays() (all-time, no since_ts) rather than composing
        # the existing get_track_play_counts()/get_album_play_counts()
        # helpers, which are built around a rolling window for the Home
        # shelves - every number here covers the whole play_history.jsonl
        # log, and there's no reason to walk it three separate times when
        # one pass already has everything each count needs.
        #
        # Returns {"total_plays", "unique_tracks", "total_listening_ms",
        # "tracking_since_ts", "avg_plays_per_day", "busiest_day":
        # (display_date, count) or None, "longest_streak_days",
        # "library_album_count", "library_artist_count",
        # "library_track_count", "top_track"/"top_album": (title, artist,
        # count) or None, "top_artist": (name, count) or None,
        # "top_tracks"/"top_albums": [(title, artist, count), ...] (up to
        # 5, ranked), "top_artists": [(name, count), ...] (up to 5)}.
        # top_track/top_album/top_artist are just each list's own first
        # entry - kept alongside the lists so a caller that only wants
        # the single favorite doesn't need to know that convention.
        stats = {
            "total_plays": 0,
            "unique_tracks": 0,
            "total_listening_ms": 0,
            "tracking_since_ts": None,
            "avg_plays_per_day": 0.0,
            "busiest_day": None,
            "longest_streak_days": 0,
            "library_album_count": len(self.sorted_album_keys),
            "library_artist_count": len(self._artist_groups()),
            "library_track_count": sum(len(self.album_tracks.get(k, [])) for k in self.sorted_album_keys),
            "top_track": None,
            "top_album": None,
            "top_artist": None,
            "top_tracks": [],
            "top_albums": [],
            "top_artists": [],
        }

        records = self.get_recent_plays()
        stats["total_plays"] = len(records)
        if not records:
            return stats

        track_counts: dict[str, int] = {}
        album_counts: dict[str, int] = {}
        # normalized artist name -> [display name, count] - a plain dict
        # keyed by the lowercased name so tag-casing variants of the same
        # artist (see primary_artist_name) merge into one count instead
        # of splitting it, the same rule _artist_groups() applies for the
        # Artists tab.
        artist_counts: dict[str, list] = {}
        # "YYYY-MM-DD" (local calendar day) -> play count, for the
        # Busiest Day and Longest Streak stats below - a play just after
        # midnight and one just before it on the same night are different
        # calendar days on purpose, the same way a person would count
        # them.
        day_counts: dict[str, int] = {}
        earliest_ts = None

        for record in records:
            ts = record.get("ts")
            if ts is not None:
                if earliest_ts is None or ts < earliest_ts:
                    earliest_ts = ts
                day_key = time.strftime("%Y-%m-%d", time.localtime(ts))
                day_counts[day_key] = day_counts.get(day_key, 0) + 1

            path = record.get("path")
            if not path or not os.path.exists(path):
                continue
            track_counts[path] = track_counts.get(path, 0) + 1

            album_key = record.get("album_key")
            if not album_key or album_key.startswith("__mix__"):
                continue
            album_counts[album_key] = album_counts.get(album_key, 0) + 1

            meta = self.album_display_meta.get(album_key)
            if meta and meta.get("artist"):
                artist_name = primary_artist_name(meta["artist"])
                norm = artist_name.lower()
                bucket = artist_counts.get(norm)
                if bucket is None:
                    artist_counts[norm] = [artist_name, 1]
                else:
                    bucket[1] += 1

        stats["unique_tracks"] = len(track_counts)
        stats["tracking_since_ts"] = earliest_ts
        # Same source as get_artist_stats() now uses - a continuous,
        # exact ledger of real elapsed playback time
        # (_accumulate_listening_time), not "duration × qualifying play
        # count". Summed across every track in the current library
        # (same sorted_album_keys enumeration library_track_count above
        # uses) rather than the whole track_listening_ms dict as-is, so
        # a track that's since been removed from the library doesn't
        # keep contributing a stale total forever.
        stats["total_listening_ms"] = sum(
            self.track_listening_ms.get(path, 0)
            for key in self.sorted_album_keys
            for path in self.album_tracks.get(key, [])
        )

        # --- Top 5 songs ---------------------------------------------
        ranked_tracks = sorted(track_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
        for path, count in ranked_tracks:
            album_key = self.track_to_album_key.get(path)
            meta = self.album_display_meta.get(album_key) if album_key else None
            artist = meta["artist"] if meta else "Unknown Artist"
            stats["top_tracks"].append((self.get_track_title(path), artist, count))
        if stats["top_tracks"]:
            stats["top_track"] = stats["top_tracks"][0]

        # --- Top 5 albums ----------------------------------------------
        ranked_albums = sorted(album_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
        for album_key, count in ranked_albums:
            meta = self.album_display_meta.get(album_key)
            if meta:
                stats["top_albums"].append((meta["title"], meta["artist"], count))
        if stats["top_albums"]:
            stats["top_album"] = stats["top_albums"][0]

        # --- Top 5 artists -----------------------------------------------
        ranked_artists = sorted(artist_counts.values(), key=lambda v: v[1], reverse=True)[:5]
        stats["top_artists"] = [(name, count) for name, count in ranked_artists]
        if stats["top_artists"]:
            stats["top_artist"] = stats["top_artists"][0]

        # --- Busiest day -----------------------------------------------
        if day_counts:
            busiest_day_key, busiest_count = max(day_counts.items(), key=lambda kv: kv[1])
            busiest_display = time.strftime("%b %d", time.strptime(busiest_day_key, "%Y-%m-%d"))
            stats["busiest_day"] = (busiest_display, busiest_count)

        # --- Longest streak (consecutive calendar days with a play) -----
        if day_counts:
            all_days = sorted(time.mktime(time.strptime(d, "%Y-%m-%d")) for d in day_counts.keys())
            longest = current = 1
            for i in range(1, len(all_days)):
                # Rounded rather than compared for an exact 86400s gap -
                # a clock-change day is a hair under or over 24 real
                # hours, which would otherwise wrongly break an actually-
                # unbroken streak right on that one day.
                gap_days = round((all_days[i] - all_days[i - 1]) / 86400)
                if gap_days == 1:
                    current += 1
                    longest = max(longest, current)
                elif gap_days > 1:
                    current = 1
            stats["longest_streak_days"] = longest

        # --- Average plays per day, since the very first logged play -----
        if earliest_ts is not None:
            days_tracking = max(1, (int(time.time()) - earliest_ts) // 86400 + 1)
            stats["avg_plays_per_day"] = stats["total_plays"] / days_tracking

        return stats

    def get_artist_stats(self, artist_name: str) -> dict:
        # Personal, all-time listening stats scoped to one artist - powers
        # the "Your Stats" card on the artist detail banner. total_plays/
        # first_played_ts/top_track come from play_history.jsonl (same as
        # get_fun_stats()); total_listening_ms comes from track_listening_ms
        # instead - a continuous, exact ledger of real elapsed playback
        # time (see _accumulate_listening_time), deliberately independent
        # of play_history's own 30-second/half-track "does this count as
        # a play at all" threshold. A song skipped after 10 seconds still
        # contributes those 10 real seconds here, even though it never
        # became a counted "play".
        #
        # Returns {"total_plays", "total_listening_ms", "first_played_ts",
        # "top_track": (title, count) or None}.
        stats = {
            "total_plays": 0,
            "total_listening_ms": 0,
            "first_played_ts": None,
            "top_track": None,
        }
        norm = primary_artist_name(artist_name).lower()
        matching_album_keys = {
            key for key in self.sorted_album_keys
            if self.album_display_meta.get(key)
            and primary_artist_name(self.album_display_meta[key]["artist"]).lower() == norm
        }
        if not matching_album_keys:
            return stats

        stats["total_listening_ms"] = sum(
            self.track_listening_ms.get(path, 0)
            for key in matching_album_keys
            for path in self.album_tracks.get(key, [])
        )

        track_counts: dict[str, int] = {}
        earliest_ts = None
        for record in self.get_recent_plays():
            if record.get("album_key") not in matching_album_keys:
                continue
            ts = record.get("ts")
            if ts is not None and (earliest_ts is None or ts < earliest_ts):
                earliest_ts = ts
            path = record.get("path")
            if not path or not os.path.exists(path):
                continue
            track_counts[path] = track_counts.get(path, 0) + 1
            stats["total_plays"] += 1

        stats["first_played_ts"] = earliest_ts
        if track_counts:
            top_path, top_count = max(track_counts.items(), key=lambda kv: kv[1])
            stats["top_track"] = (self.get_track_title(top_path), top_count)

        return stats

    def get_recently_added_albums(self, limit: int = 12) -> list:
        # Local stand-in for "new releases" - sorted by folder mtime (see
        # LibraryScanner), most recent first. Restricted to sorted_album_keys
        # (real scanned albums only) - a smart mix's added_ts is always 0
        # (so it could never qualify here anyway), but a playlist's added_ts
        # is a real, meaningful creation timestamp, and would otherwise get
        # mistaken for "a new album" the moment it's created.
        keys = [k for k in self.sorted_album_keys if self.album_display_meta.get(k, {}).get("added_ts")]
        keys.sort(key=lambda k: self.album_display_meta[k].get("added_ts", 0), reverse=True)
        return keys[:limit]

    def get_most_played_albums(self, limit: int = 12, since_ts: Optional[int] = None) -> list:
        # All-time Most Played by default; pass since_ts (e.g. 7 days ago)
        # for an On Repeat-style rolling window instead.
        counts = self.get_album_play_counts(since_ts=since_ts)
        keys = [k for k in counts if k in self.album_display_meta]
        keys.sort(key=lambda k: counts[k], reverse=True)
        return keys[:limit]




# ==================== CHROMECAST METHODS START HERE ====================
    def show_chromecast_menu(self):
        if self.chromecast_device:
            reply = QMessageBox.question(self, "Chromecast",
                                       f"Connected to {self.chromecast_device.name}.\nDisconnect?",
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply == QMessageBox.StandardButton.Yes:
                self.disconnect_chromecast()
            return

        self.status_label.setText("Scanning for Chromecast devices...")
        self.status_label.setVisible(True)

        def discover():
            # NOTE: pychromecast does its own mDNS discovery over the network.
            # This can legitimately take several seconds, and it must NOT touch
            # any Qt widgets directly since this runs on a background thread -
            # Qt widgets are only safe to create/use on the main (GUI) thread.
            # So we just gather the raw device list here and hand it back to
            # the main thread via a signal.
            try:
                devices, browser = pychromecast.get_chromecasts(timeout=10)
                # IMPORTANT: do NOT stop the discovery browser here. Connecting
                # to a cast device (cast.wait()) still needs this same Zeroconf
                # instance to resolve the device's host/port. Stopping it early
                # is what caused the "Zeroconf instance loop must be running"
                # crash when a device was clicked. We keep it alive and only
                # tear it down on disconnect / app close.
                self.chromecast_browser = browser
                self.chromecast_devices_found.emit(devices)
            except Exception as e:
                self.chromecast_scan_failed.emit(str(e))

        threading.Thread(target=discover, daemon=True).start()

    def _handle_chromecast_scan_failure(self, error_message: str):
        self.status_label.setText(f"Chromecast scan error: {error_message}")

    def _show_chromecast_device_menu(self, devices):
        self.status_label.setVisible(False)
        if not devices:
            self.status_label.setText(
                "No Chromecast devices found. Make sure your Nest Mini is on "
                "the same Wi-Fi network as this computer."
            )
            self.status_label.setVisible(True)
            return

        menu = QMenu(self)
        for cast in devices:
            act = QAction(cast.name, self)
            act.triggered.connect(lambda checked=False, c=cast: self.connect_to_chromecast(c))
            menu.addAction(act)

        menu.exec(self.options_btn.mapToGlobal(QPoint(0, self.options_btn.height())))

    def connect_to_chromecast(self, cast):
        self.status_label.setText(f"Connecting to {cast.name}...")
        self.status_label.setVisible(True)

        def connect():
            # cast.wait() blocks doing network I/O to resolve/handshake with
            # the device - this must not run on the GUI thread or the whole
            # window freezes (and, if it also raises, can hard-crash Qt).
            try:
                cast.wait()
                media_controller = _RepeatAwareMediaController(on_repeat_mode=self.chromecast_repeat_mode.emit)
                cast.register_handler(media_controller)

                # play_media() only *sends* a load request - it doesn't tell us
                # whether the device actually managed to fetch/play the file.
                # Without this listener, a failure (e.g. the Nest Mini can't
                # reach our HTTP server) happens silently on the device side
                # and we'd never know why nothing played.
                class _StatusListener:
                    def new_media_status(_self, status):
                        self.chromecast_media_status.emit(
                            f"player_state={status.player_state} "
                            f"idle_reason={status.idle_reason} "
                            f"content_id={status.content_id}"
                        )
                        self.chromecast_player_state.emit(
                            status.player_state or "", status.idle_reason or "",
                            status.content_id or "", float(status.current_time or 0.0),
                        )
                media_controller.register_status_listener(_StatusListener())

                # Which app the speaker itself is running - lets us notice
                # when something else (e.g. YouTube Music from a phone)
                # takes the speaker over, instead of carrying on muted
                # locally while nothing of ours plays anywhere.
                class _CastAppListener:
                    def new_cast_status(_self, status):
                        self.chromecast_app_changed.emit(status.app_id or "", status.display_name or "")
                        if status.volume_level is not None:
                            self.chromecast_volume_changed.emit(float(status.volume_level))
                cast.register_status_listener(_CastAppListener())

                self.chromecast_connected.emit((cast, media_controller))
            except Exception as e:
                self.chromecast_connect_failed.emit(str(e))

        threading.Thread(target=connect, daemon=True).start()

    def _handle_chromecast_connected(self, result):
        cast, media_controller = result
        self.chromecast_device = cast
        self.cast_media_controller = media_controller

        self.status_label.setText(f"✅ Connected to {cast.name}")
        print(f"[Chromecast] Successfully connected to: {cast.name}")  # Debug

        # Avoid playing through both the laptop and the cast device at once.
        self.audio_output.setMuted(True)

        # Match the speaker's volume to the current slider position, rather
        # than leaving it at whatever it happened to already be set to.
        try:
            # Counts as our own change, so the speaker's old volume (still
            # in flight in its status updates) isn't copied back onto the
            # slider - see _handle_chromecast_volume_changed.
            self._cast_last_volume_set_ts = time.monotonic()
            level = self.volume_slider.value() / 100.0
            self._run_cast_call("set_volume on connect", lambda: cast.set_volume(level))
        except Exception as e:
            print(f"[Chromecast] set_volume() on connect raised: {e}")  # Debug

        # Fresh connection, fresh delay estimate - start re-measuring the
        # lyric sync offset from scratch rather than trusting a number from
        # a previous session/device.
        self.chromecast_lyric_delay_ms = 0
        self._chromecast_delay_timer.start()

        # Try to cast current track if something is playing - start it at
        # the same position the local player is already at, not from 0,
        # otherwise the seekbar shows the middle of the song while the
        # Chromecast restarts it from the beginning.
        if hasattr(self, 'player') and self.player.source().isValid():
            # Read the position when the cast actually happens, not now -
            # local playback keeps going during this delay, so a position
            # captured here would start the speaker ~1.2s behind.
            QTimer.singleShot(1200, lambda: self.cast_current_track(self.player.position()))
        else:
            self.status_label.setText(f"✅ Connected to {cast.name} (play a song to cast)")

    def _handle_chromecast_connect_failed(self, error_message: str):
        self.status_label.setText(f"Failed to connect: {error_message}")
        print(f"[Chromecast Error] {error_message}")  # Debug
        self.chromecast_device = None
        self.cast_media_controller = None

    def _handle_chromecast_media_status(self, status_text: str):
        # The listener fires on every status tick (including things like
        # minor buffering updates), which was flooding the console with
        # repeated identical lines. Only print when the status actually
        # changed.
        if status_text == getattr(self, "_last_chromecast_status_text", None):
            return
        self._last_chromecast_status_text = status_text

        print(f"[Chromecast Status] {status_text}")  # Debug - watch for IDLE / error reasons here
        if "idle_reason=ERROR" in status_text:
            self.status_label.setText("Chromecast reported a load/playback error (see console)")
            self.status_label.setVisible(True)

    def _handle_chromecast_player_state(self, state: str, idle_reason: str, content_id: str, current_time_s: float):
        # Mirrors pauses/resumes that happen on the speaker itself - tapping
        # the Nest Mini, "Hey Google, pause", the Google Home app - so
        # RoPlayer doesn't keep "playing" (muted) while the speaker is
        # silent, or sit paused while the speaker plays.
        if not self.chromecast_device or self._cast_loaded_path is None:
            return
        now = time.monotonic()
        if (content_id and content_id != self._cast_loaded_url and content_id in self._cast_url_paths
                and state in ("PLAYING", "BUFFERING", "PAUSED")
                and now - self._cast_load_started >= 3.0):
            # The speaker moved to another song in its queue by itself -
            # "Hey Google, next/previous song", the Google Home app, or
            # just reaching the end of the current one.
            self._on_speaker_moved_to(content_id)
            return
        if not content_id or content_id != self._cast_loaded_url:
            return  # a status about some other/older media
        # The speaker echoes our own commands back, and reports
        # IDLE/BUFFERING while a load starts - only act on changes we
        # didn't just cause ourselves.
        if now - self._cast_last_command_ts < 2.0 or now - self._cast_load_started < 3.0:
            return
        speaker_position_ms = int(current_time_s * 1000)

        # Our own seek may still be on its way: it's debounced 250ms before
        # being sent, and the speaker can take a few seconds to buffer at
        # the new spot. Its old position isn't a "seek on the speaker"
        # during that window - following it would snap RoPlayer back.
        our_seek_in_flight = (self._chromecast_seek_debounce_timer.isActive()
                              or now - getattr(self, "_cast_last_seek_ts", 0.0) < 6.0)
        if (state in ("PLAYING", "PAUSED") and self.player.duration() > 0
                and not our_seek_in_flight):
            # Seeked on the speaker - "Hey Google, restart the song / play
            # from 1 minute / skip 10 seconds / rewind 10 seconds", or the
            # Home app's seek bar. RoPlayer's muted copy normally runs
            # ahead of the speaker by the measured cast delay; a gap much
            # bigger than that means the speaker jumped.
            # While paused there's no fixed lead: pausing from RoPlayer
            # leaves the speaker up to one cast delay behind, pausing from
            # the speaker lines them up - so allow for either.
            cast_delay_ms = int(self.chromecast_lyric_delay_ms)
            delay_ms = cast_delay_ms if self.is_playing else 0
            tolerance_ms = 3500 if self.is_playing else 3500 + cast_delay_ms
            expected_ms = self.player.position() - delay_ms
            if abs(speaker_position_ms - expected_ms) > tolerance_ms:
                print(f"[Chromecast] Seeked on the speaker to {format_time(speaker_position_ms)} - following")  # Debug
                self.player.setPosition(max(0, speaker_position_ms + delay_ms))
                self._mpris_notify_seeked()

        if state == "PAUSED" and self.is_playing:
            print("[Chromecast] Paused on the speaker - pausing RoPlayer")  # Debug
            self._mirror_speaker_play_state(playing=False, position_ms=speaker_position_ms)
        elif state == "PLAYING" and not self.is_playing:
            print("[Chromecast] Resumed on the speaker - resuming RoPlayer")  # Debug
            self._mirror_speaker_play_state(playing=True, position_ms=speaker_position_ms)
        elif state == "IDLE" and idle_reason == "CANCELLED" and self.is_playing:
            # Stopped on the speaker ("Hey Google, stop"). The media is
            # gone from it, so the next Play has to load it again.
            print("[Chromecast] Stopped on the speaker - pausing RoPlayer")  # Debug
            self._mirror_speaker_play_state(playing=False, position_ms=None)
            self._cast_loaded_path = None

    def _on_speaker_moved_to(self, url: str):
        try:
            direction = 1 if self._cast_queue_urls.index(url) > self._cast_queue_urls.index(self._cast_loaded_url) else -1
        except ValueError:
            direction = 1
        print(f"[Chromecast] Speaker skipped {'forward' if direction > 0 else 'back'} - following")  # Debug
        # cast_current_track sees this and, if RoPlayer lands on the same
        # song the speaker is already playing, leaves it playing instead
        # of reloading it.
        self._speaker_moved_to_url = url
        try:
            if direction > 0:
                self.play_next()
            else:
                self._go_to_previous_track()
        finally:
            self._speaker_moved_to_url = None

    @staticmethod
    def _speaker_repeat_mode_for(mode: int) -> str:
        # RoPlayer's modes: 0 off, 1 repeat all, 2 repeat one, 3 shuffle.
        return {1: "REPEAT_ALL", 2: "REPEAT_SINGLE"}.get(mode, "REPEAT_OFF")

    def _handle_chromecast_repeat_mode(self, speaker_mode: str):
        # "Hey Google, put this song on repeat / repeat / turn off repeat"
        # (or the Home app) changed the speaker's repeat mode.
        if not self.chromecast_device or self._cast_loaded_path is None:
            return
        if speaker_mode == self._cast_repeat_mode_sent:
            return  # what we already told it
        now = time.monotonic()
        if now - self._cast_last_command_ts < 2.0 or now - self._cast_load_started < 3.0:
            return  # stale status from before our own change landed
        self._cast_repeat_mode_sent = speaker_mode
        if speaker_mode == "REPEAT_SINGLE":
            new_mode = 2
        elif speaker_mode.startswith("REPEAT_ALL"):
            new_mode = 1
        elif speaker_mode == "REPEAT_OFF" and self.playback_mode in (1, 2):
            new_mode = 0
        else:
            return
        if new_mode == self.playback_mode:
            return
        print(f"[Chromecast] Repeat changed on the speaker ({speaker_mode}) - following")  # Debug
        self._suppress_cast_commands = True
        try:
            self.set_playback_mode(new_mode)
        finally:
            self._suppress_cast_commands = False

    def _handle_chromecast_volume_changed(self, level: float):
        # Volume changed on the speaker - "Hey Google, volume 50%", its
        # buttons, the Home app. Our own set_volume() calls echo back here
        # too (and, mid-drag, with older values), so skip those.
        if not self.chromecast_device:
            return
        if time.monotonic() - self._cast_last_volume_set_ts < 1.5:
            return
        value = round(level * 100)
        if value == self.volume_slider.value():
            return
        print(f"[Chromecast] Volume changed on the speaker to {value}%")  # Debug
        self._suppress_cast_volume = True
        try:
            self.volume_slider.setValue(value)
        finally:
            self._suppress_cast_volume = False

    def _cast_has_queued_next(self) -> bool:
        if not (self.chromecast_device and self._cast_loaded_path is not None):
            return False
        try:
            return self._cast_queue_urls.index(self._cast_loaded_url) + 1 < len(self._cast_queue_urls)
        except ValueError:
            return False

    def _peek_next_path(self):
        # What play_next() would play, without playing it.
        for path in list(self.play_queue[:1]) + self._compute_upcoming_context_tracks():
            if os.path.exists(path):
                return path
        return None

    def _peek_previous_path(self):
        # What _go_to_previous_track() would play, without playing it.
        tracks = self.active_playing_tracks
        if self.active_playing_album_key == self.QUEUE_KEY:
            return None
        if self.playback_mode == 3:
            self._ensure_shuffle_order()
            if self.shuffle_position > 0:
                index = self.shuffle_order[self.shuffle_position - 1]
                return tracks[index] if 0 <= index < len(tracks) else None
            return None
        if self.current_track_index > 0:
            return tracks[self.current_track_index - 1]
        return None

    def _cast_queue_item(self, path: str, autoplay: bool = True) -> tuple:
        # (url, queue item) for one song - registers it with the cast
        # server under a fresh random token.
        filename = os.path.basename(path)
        token = secrets.token_urlsafe(16)
        self._cast_served_files[token] = path
        url = f"http://{self._get_lan_ip()}:{self.local_server_port}/{token}/{urllib.parse.quote(filename)}"
        self._cast_url_paths[url] = path
        artist, album, _, _ = read_track_tags(path)
        # The real type of this file - always claiming audio/mpeg made the
        # receiver reject or choke on anything that isn't actually an MP3
        # (.m4a especially).
        content_type = mimetypes.guess_type(filename)[0] or "audio/mpeg"
        if filename.lower().endswith(".m4a"):
            content_type = "audio/mp4"
        item = {
            "media": {
                "contentId": url,
                "contentType": content_type,
                # pychromecast defaults to "LIVE" (internet radio). These
                # are finite files - "BUFFERED" lets the speaker buffer
                # less and start, seek and pause like normal media.
                "streamType": "BUFFERED",
                "metadata": {
                    "metadataType": 3,  # MetadataType.MUSIC_TRACK
                    "title": self.get_track_title(path),
                    "artist": artist,
                    "albumName": album or "",
                },
            },
            "autoplay": autoplay,
            "preloadTime": 15,  # start fetching the next song before this one ends
            "startTime": 0,
        }
        return url, item

    def _append_cast_next(self):
        # After the speaker moved on by itself, top its queue back up with
        # whatever comes after the new current song.
        if self._cast_has_queued_next():
            return
        next_path = self._peek_next_path()
        if not next_path:
            return
        url, item = self._cast_queue_item(next_path)
        self._cast_queue_urls.append(url)
        self._send_cast_media_command({"type": "QUEUE_INSERT", "items": [item]})

    def _mirror_speaker_play_state(self, playing: bool, position_ms):
        if position_ms is not None and position_ms > 0:
            # The speaker is what's actually audible - line RoPlayer's
            # position up with it.
            self.player.setPosition(position_ms)
            self._mpris_notify_seeked()
        if playing != self.is_playing:
            self._suppress_cast_commands = True
            try:
                self.toggle_play()
            finally:
                self._suppress_cast_commands = False

    def _handle_chromecast_load_failed(self, path: str, was_retry: bool, reason: str, url: str = ""):
        print(f"[Chromecast] Load failed ({'retry' if was_retry else 'first try'}): {reason}")  # Debug
        # Compared by URL, not path: every load gets a fresh URL, so a late
        # failure from an older load of the *same* song (repeat-one, a
        # re-cast after a failed seek, pressing Play again) can't kill the
        # newer one.
        if not self.chromecast_device or url != self._cast_loaded_url:
            return  # disconnected, or a newer load has been sent since
        # A queue load also reports failures for its *other* songs (e.g. the
        # next one failing to preload) - give the speaker a moment, and only
        # treat it as a real failure if our current song isn't playing.
        QTimer.singleShot(1500, lambda p=path, r=was_retry, u=url: self._confirm_chromecast_load_failed(p, r, u))

    def _speaker_is_playing_current(self) -> bool:
        status = getattr(self.cast_media_controller, "status", None) if self.cast_media_controller else None
        return bool(status and status.content_id == self._cast_loaded_url
                    and status.player_state in ("PLAYING", "BUFFERING", "PAUSED"))

    def _confirm_chromecast_load_failed(self, path: str, was_retry: bool, url: str = ""):
        if not self.chromecast_device or url != self._cast_loaded_url:
            return
        if self._speaker_is_playing_current():
            print("[Chromecast] Current song is playing fine - ignoring that failure")  # Debug
            return
        if was_retry:
            self._cast_loaded_path = None  # so Play tries again from scratch
            self.status_label.setText("The speaker wouldn't start the song - press play to try again")
            self.status_label.setVisible(True)
            return
        # Most often another app is stuck on the speaker and won't hand
        # it over - close it, then load again. Restart the grace window
        # first so the speaker going briefly idle from quit_app() isn't
        # mistaken for something else taking it over.
        self._cast_load_started = time.monotonic()
        self._run_cast_call("quit_app", self.chromecast_device.quit_app)
        QTimer.singleShot(2000, lambda: self.chromecast_device and self.cast_current_track(
            self.player.position(), is_retry=True))

    def _handle_chromecast_app_changed(self, app_id: str, display_name: str):
        if not self.chromecast_device or self._cast_loaded_path is None:
            return  # nothing of ours is on the speaker to lose
        if app_id == pychromecast.config.APP_MEDIA_RECEIVER:
            return  # still our receiver
        if time.monotonic() - self._cast_load_started < 8:
            # The speaker briefly reports the previous app (or none)
            # while our receiver is launching for a fresh load.
            return
        print(f"[Chromecast] Speaker taken over by {display_name or app_id or 'nothing (idle)'}")  # Debug
        # Forget our load first, so the pause below doesn't send a pause
        # command to whatever app now owns the speaker, and so the next
        # Play re-casts the track (which takes the speaker back).
        self._cast_loaded_path = None
        if self.is_playing:
            self.toggle_play()
        who = display_name or "Another app"
        self.status_label.setText(f"{who} took over the speaker - press play to cast to it again")
        self.status_label.setVisible(True)

    def _run_cast_call(self, label: str, fn):
        # pychromecast's stop()/set_volume()/quit_app()/disconnect() all
        # wait for the speaker to answer (up to 10s if it's dropped off
        # Wi-Fi). Run them on a throwaway thread so the window never
        # freezes. Only print here - no Qt widgets off the GUI thread.
        def _run():
            try:
                fn()
            except Exception as e:
                print(f"[Chromecast] {label} raised: {e}")  # Debug
        threading.Thread(target=_run, name=f"cast-{label}", daemon=True).start()

    def disconnect_chromecast(self):
        if self.chromecast_device:
            device, mc = self.chromecast_device, self.cast_media_controller

            def _stop_and_close():
                try:
                    if mc:
                        mc.stop(timeout=3)
                except Exception:
                    pass
                # Close the socket too, or the old connection's thread and
                # listeners keep running (and keep sending stale events)
                # after a reconnect.
                device.disconnect(timeout=3)

            self._run_cast_call("disconnect", _stop_and_close)
            self.chromecast_device = None
            self.cast_media_controller = None
            self.audio_output.setMuted(False)
            self._last_chromecast_status_text = None
            self._chromecast_delay_timer.stop()
            self.chromecast_lyric_delay_ms = 0
            self.status_label.setText("Disconnected from Chromecast")

        if self.chromecast_browser:
            try:
                pychromecast.discovery.stop_discovery(self.chromecast_browser)
            except Exception:
                pass
            self.chromecast_browser = None

        # Nothing needs the media server once disconnected - don't leave
        # it listening on the network until the app quits.
        self._stop_local_http_server()

    def _stop_local_http_server(self):
        self._cast_served_files = {}
        self._cast_url_paths = {}
        self._cast_queue_urls = []
        self._cast_loaded_path = None
        if self.local_http_server:
            server = self.local_http_server
            self.local_http_server = None
            self.local_server_thread = None
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass

    def start_local_http_server(self):
        if self.local_http_server:
            return
        player_self = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            # Only ever serves the single track currently being cast, via
            # an unguessable per-track token in the URL (see
            # cast_current_track). This server listens on the whole LAN,
            # so it must never map URLs onto the real filesystem -
            # anything else on the network could otherwise browse and
            # download any file this user can read.
            def translate_path(self, path):
                token = urllib.parse.urlsplit(path).path.lstrip('/').split('/', 1)[0]
                return player_self._cast_served_files.get(token, "/nonexistent/roplayer-cast")

            def list_directory(self, path):
                self.send_error(404, "File not found")
                return None

            def end_headers(self):
                # Add CORS + advertise Range support without touching the
                # response line - calling send_response() here AND letting
                # the base do_GET() send its own response line produces a
                # malformed, double HTTP response that some clients
                # (including Chromecast) will fail to parse.
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Accept-Ranges', 'bytes')
                super().end_headers()
            def log_message(self, format, *args):
                pass  # keep the console output clean

            @staticmethod
            def _audio_start_offset(file_path):
                # Byte offset where the actual audio begins. An MP3's ID3v2
                # tag block (title, lyrics and, above all, embedded cover
                # art) sits in front of the audio, and Google cast speakers
                # stall ~5s on files with embedded art before they start
                # playing - measured on a Nest speaker: 5.2s with the art,
                # 0.3s with the same file's tag block skipped. The speaker
                # gets title/artist/album from play_media()'s metadata
                # anyway, so serve it just the audio. The file on disk is
                # never modified.
                if not file_path.lower().endswith('.mp3'):
                    return 0
                offset = 0
                try:
                    with open(file_path, 'rb') as f:
                        while True:  # rarely, several tags back to back
                            f.seek(offset)
                            header = f.read(10)
                            if len(header) < 10 or header[:3] != b'ID3':
                                break
                            size = ((header[6] & 0x7f) << 21) | ((header[7] & 0x7f) << 14) \
                                | ((header[8] & 0x7f) << 7) | (header[9] & 0x7f)
                            offset += 10 + size + (10 if header[5] & 0x10 else 0)
                except OSError:
                    return 0
                return offset

            def do_HEAD(self):
                self._serve(send_body=False)

            def do_GET(self):
                self._serve(send_body=True)

            def _serve(self, send_body):
                # Handles every request itself (not SimpleHTTPRequestHandler's
                # own do_GET), so Range requests get real 206 responses -
                # needed for the speaker to seek/resume mid-track - and so
                # the served bytes can start after the ID3 tag (see
                # _audio_start_offset). Byte positions below are within
                # that served audio, not the file on disk.
                file_path = self.translate_path(self.path)
                if not os.path.isfile(file_path):
                    self.send_error(404, "File not found")
                    return
                try:
                    offset = self._audio_start_offset(file_path)
                    total = max(0, os.path.getsize(file_path) - offset)
                except OSError:
                    self.send_error(404, "File not found")
                    return

                range_header = self.headers.get('Range')
                start, end = 0, total - 1
                if range_header:
                    try:
                        units, _, range_spec = range_header.partition('=')
                        if units.strip() != 'bytes':
                            raise ValueError
                        start_str, _, end_str = range_spec.partition('-')
                        if start_str:
                            start = int(start_str)
                            end = min(int(end_str), total - 1) if end_str else total - 1
                        else:  # "bytes=-N": the last N bytes
                            start = max(0, total - int(end_str))
                        if start < 0 or start > end:
                            raise ValueError
                    except ValueError:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{total}')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return

                length = end - start + 1
                self.send_response(206 if range_header else 200)
                self.send_header('Content-Type', self.guess_type(file_path))
                self.send_header('Content-Length', str(length))
                if range_header:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{total}')
                self.end_headers()
                if not send_body:
                    return

                try:
                    with open(file_path, 'rb') as f:
                        f.seek(offset + start)
                        remaining = length
                        chunk_size = 64 * 1024
                        while remaining > 0:
                            chunk = f.read(min(chunk_size, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client (Chromecast) closed the connection early - not an error

        class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # A client (the Chromecast) closing a connection early is
                # normal - e.g. it opens a plain request, then abandons it
                # in favor of a Range request once it knows it wants to seek.
                # Only print a traceback for genuinely unexpected errors.
                exc_value = sys.exc_info()[1]
                if isinstance(exc_value, (BrokenPipeError, ConnectionResetError)):
                    return
                super().handle_error(request, client_address)

        try:
            # ThreadingHTTPServer (not plain HTTPServer) is required here:
            # when we tell the Chromecast to start mid-track (current_time > 0),
            # it issues a Range request to seek into the file. If that request
            # arrives while the original connection is still open, a
            # single-threaded HTTPServer can't answer it, and playback just
            # stalls silently after the first fraction of a second - exactly
            # the "plays briefly then stops" symptom seen when connecting
            # partway through a song.
            self.local_http_server = _QuietThreadingHTTPServer(('0.0.0.0', self.local_server_port), Handler)
            self.local_http_server.daemon_threads = True
            self.local_server_thread = threading.Thread(target=self.local_http_server.serve_forever, daemon=True)
            self.local_server_thread.start()
        except Exception as e:
            self.status_label.setText(f"Could not start local media server: {e}")
            self.status_label.setVisible(True)

    def _get_lan_ip(self) -> str:
        # socket.gethostbyname(socket.gethostname()) is unreliable - on many
        # setups (especially Windows, or machines with a VPN/virtual adapter)
        # it returns 127.0.0.1 or the IP of the wrong network interface,
        # which the Chromecast can never reach. Opening a UDP "connection"
        # (no packets are actually sent) to the cast device's own IP forces
        # the OS to pick the correct outbound-facing local address.
        try:
            target_ip = "8.8.8.8"
            if self.chromecast_device:
                # Attribute name differs across pychromecast versions.
                target_ip = getattr(
                    getattr(self.chromecast_device, "cast_info", None), "host", None
                ) or getattr(self.chromecast_device, "host", None) or "8.8.8.8"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target_ip, 80))
                return s.getsockname()[0]
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return "127.0.0.1"

    def cast_current_track(self, start_position_ms: int = 0, is_retry: bool = False):
        if not self.chromecast_device or self.current_track_index < 0:
            return
        self.start_local_http_server()

        # New load = fresh buffering on the receiver side, so the old delay
        # estimate may no longer be accurate. Drop it and let
        # _measure_chromecast_delay() re-learn it over the next couple of
        # seconds rather than carrying over a stale/wrong offset.
        self.chromecast_lyric_delay_ms = 0

        path = self.active_playing_tracks[self.current_track_index]
        title = self.get_track_title(path)

        # 1) The speaker already moved to this exact song itself (voice
        #    command, Home app, or reaching the end of the last one) -
        #    leave it playing, just catch up and top the queue up.
        moved_url = self._speaker_moved_to_url
        if moved_url and self._cast_url_paths.get(moved_url) == path:
            self._cast_loaded_path = path
            self._cast_loaded_url = moved_url
            self._cast_load_started = time.monotonic()
            self.status_label.setText(f"🎵 Casting: {title}")
            self._append_cast_next()
            return

        # 2) RoPlayer itself skipped to the song right before/after the
        #    current one in the speaker's queue - jump to it there, which
        #    is faster than a fresh load (the next one is preloaded).
        if start_position_ms <= 0 and not is_retry and self._cast_loaded_url in self._cast_queue_urls:
            current_pos = self._cast_queue_urls.index(self._cast_loaded_url)
            for jump in (1, -1):
                neighbour = current_pos + jump
                if 0 <= neighbour < len(self._cast_queue_urls) \
                        and self._cast_url_paths.get(self._cast_queue_urls[neighbour]) == path:
                    url = self._cast_queue_urls[neighbour]
                    self._cast_loaded_path = path
                    self._cast_loaded_url = url
                    self._cast_load_started = time.monotonic()
                    self.status_label.setText(f"🎵 Casting: {title}")
                    print(f"[Chromecast] Jumping {jump:+d} in the speaker's queue to: {title}")  # Debug
                    self._send_cast_media_command(
                        {"type": "QUEUE_UPDATE", "jump": jump},
                        on_failure=lambda p=path: self.chromecast_seek_failed.emit(p, 0),
                    )
                    if not self.is_playing:
                        self._send_cast_media_command({"type": "PAUSE"})
                    if jump > 0:
                        self._append_cast_next()
                    return

        # 3) Otherwise load a fresh queue: previous, current, next. Having
        #    a song on either side is what lets "Hey Google, next/previous
        #    song" work at all, and lets the speaker move on to the next
        #    one by itself without a gap.
        #    Songs from recent queues stay servable for a while: the speaker
        #    can still be fetching from the previous queue (e.g. preloading
        #    its next song) for a moment after we replace it, and dropping
        #    them straight away made those requests fail ("not found").
        for old_token in list(self._cast_served_files)[:-30]:
            del self._cast_served_files[old_token]
        self._cast_url_paths = {}
        items, urls = [], []
        prev_path = self._peek_previous_path()
        if prev_path and os.path.exists(prev_path):
            url, item = self._cast_queue_item(prev_path)
            items.append(item); urls.append(url)
        start_index = len(items)
        url, item = self._cast_queue_item(path, autoplay=self.is_playing)
        items.append(item); urls.append(url)
        next_path = self._peek_next_path()
        if next_path:
            next_url, next_item = self._cast_queue_item(next_path)
            items.append(next_item); urls.append(next_url)
        self._cast_queue_urls = urls
        print(f"[Chromecast] Casting URL: {url}")  # Debug - try curl'ing this from another device

        def _on_load_result(ok, response, p=path, r=is_retry, u=url):
            # Runs on pychromecast's thread. pychromecast otherwise drops
            # failures silently - e.g. a stuck app on the speaker refusing
            # to make way for our receiver, leaving us "connected" with
            # nothing playing.
            kind = (response or {}).get("type") if isinstance(response, dict) else None
            if not ok or kind in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST"):
                self.chromecast_load_failed.emit(p, r, str(response)[:300], u)

        try:
            self._cast_loaded_path = path
            self._cast_loaded_url = url
            self._cast_load_started = time.monotonic()
            # Set before sending - a failure callback can update the
            # status itself, and mustn't be overwritten by this afterwards.
            self.status_label.setText(f"🎵 Casting: {title}")
            self.cast_media_controller.send_message(
                {
                    "type": "QUEUE_LOAD",
                    "items": items,
                    "startIndex": start_index,
                    "currentTime": max(0, start_position_ms) / 1000.0,
                    "repeatMode": self._speaker_repeat_mode_for(self.playback_mode),
                },
                inc_session_id=True,
                callback_function=_on_load_result,
            )
            self._cast_repeat_mode_sent = self._speaker_repeat_mode_for(self.playback_mode)
            print(f"[Chromecast] Queue sent ({len(items)} songs), playing: {title}")  # Debug
        except Exception as e:
            self.status_label.setText(f"Cast error: {e}")
            print(f"[Chromecast] queue load raised: {e}")  # Debug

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

# ------------------------------------------------------------ Playback --
    def set_sleep_timer(self, option):
        # option is None ("Off"), an int number of minutes, or the string
        # "track_end" ("End of current track") - see the Options > Sleep
        # Timer submenu above.
        self._sleep_timer.stop()
        self._sleep_at_track_end = False
        if option is None:
            self.status_label.setText("Sleep timer turned off")
        elif option == "track_end":
            self._sleep_at_track_end = True
            self.status_label.setText("Playback will pause at the end of this track")
        else:
            self._sleep_timer.start(option * 60 * 1000)
            self.status_label.setText(f"Sleep timer set for {option} minutes")
        self.status_label.setVisible(True)

    def _reset_sleep_timer_menu_to_off(self):
        # Called once a sleep timer actually fires (or the "end of track"
        # option triggers) so the Options menu doesn't keep showing a
        # timer as active when it's already done its job.
        off_action = self._sleep_timer_actions.get(None)
        if off_action is not None:
            off_action.setChecked(True)

    def _pause_for_sleep_timer(self):
        self._reset_sleep_timer_menu_to_off()
        if self.is_playing:
            self.toggle_play()
        self.status_label.setText("Sleep timer elapsed \u2014 playback paused")
        self.status_label.setVisible(True)

    def toggle_play(self):
        if self.player.source().isEmpty():
            if self.play_queue:
                self._play_next_from_queue()
            elif self.song_list_widget.count() > 0:
                self._start_playing_browsed_album()
                self.play_track_at(0)
            return

        needs_cast_load = False
        if self.is_playing:
            self.player.pause()
            self.play_btn.set_playing(False)
            self._mpris_notify({"PlaybackStatus": "Paused"})
            if HAS_DBUS_PYTHON:
                self._mpris_position_timer.stop()
                self._mpris_push_position()  # freeze the cache at the exact pause point
            if hasattr(self, "scrobble_timer") and self.scrobble_timer is not None:
                self.scrobble_timer.stop()
            self.resume_save_timer.stop()
            self._save_resume_state()  # freeze the resume point too, exactly like MPRIS above
            if (self.chromecast_device and self.cast_media_controller and self._cast_loaded_path is not None
                    and not self._suppress_cast_commands):
                self._send_cast_media_command({"type": "PAUSE"})
        else:
            self.player.play()
            self.play_btn.set_playing(True)
            self._mpris_notify({"PlaybackStatus": "Playing"})
            if getattr(self, "current_track_start_ts", None) is None and self.current_track_index != -1:
                self.current_track_start_ts = int(time.time())
            pending_np = getattr(self, "_pending_now_playing", None)
            if pending_np:
                self._pending_now_playing = None
                self.send_now_playing_update(*pending_np)
            if HAS_DBUS_PYTHON:
                self._mpris_position_timer.start()
            if hasattr(self, "scrobble_timer") and self.scrobble_timer is not None:
                self.scrobble_timer.start(30000)
            self.resume_save_timer.start()
            if self.chromecast_device and self.cast_media_controller and not self._suppress_cast_commands:
                current_path = (
                    self.active_playing_tracks[self.current_track_index]
                    if 0 <= self.current_track_index < len(self.active_playing_tracks) else None
                )
                if current_path is not None and current_path != self._cast_loaded_path:
                    # The speaker doesn't have this track loaded (e.g. it
                    # was restored paused at launch, or picked while
                    # paused) - a bare play() would resume whatever it
                    # had before, or nothing. Load it instead, below,
                    # once is_playing is True so it autoplays.
                    needs_cast_load = True
                else:
                    self._send_cast_media_command({"type": "PLAY"})

        self.is_playing = not self.is_playing
        if needs_cast_load:
            self.cast_current_track(self.player.position())
        self._refresh_playlist_detail_play_button()

    def cycle_playback_mode(self):
        # 0 = off, 1 = repeat playlist, 2 = repeat song, 3 = shuffle
        self.set_playback_mode((self.playback_mode + 1) % 4)

    def set_playback_mode(self, mode: int):
        self.playback_mode = mode
        self.loop_btn.set_mode(self.playback_mode)
        if mode == 3 and self.active_playing_album_key != self.QUEUE_KEY:
            # Reshuffles right away rather than waiting for the next
            # track change - otherwise turning shuffle on and immediately
            # opening the Queue view would have nothing valid to preview
            # yet.
            self._regenerate_shuffle_order()
        self._mpris_notify({
            "LoopStatus": {0: "None", 1: "Playlist", 2: "Track"}.get(mode, "None"),
            "Shuffle": mode == 3,
        })
        speaker_mode = self._speaker_repeat_mode_for(mode)
        if (self.chromecast_device and self._cast_loaded_path is not None
                and not self._suppress_cast_commands and speaker_mode != self._cast_repeat_mode_sent):
            self._cast_repeat_mode_sent = speaker_mode
            self._send_cast_media_command({"type": "QUEUE_UPDATE", "repeatMode": speaker_mode})
        # Mode changes don't go through play_track_at, which is what
        # normally keeps the Queue view's "Next from X" preview live -
        # without this, switching modes while that view is open wouldn't
        # visibly update until the next track change.
        self.refresh_views_if_active()

    def handle_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._pending_resume_position_ms > 0:
            # The immediate setPosition() call in play_track_at() is only
            # best-effort - some backends ignore a seek issued before the
            # media's actually finished loading. This is the guaranteed
            # path: reapply it now that LoadedMedia confirms it's ready.
            self.player.setPosition(self._pending_resume_position_ms)
            self._pending_resume_position_ms = 0

        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            # Scrobbling no longer happens here - see _maybe_scrobble,
            # which submits as soon as the Last.fm threshold is reached
            # (so skips near the end and quitting mid-track still count).

            # Clean out terminated threads safely from memory lists
            self.lfm_async_threads = [t for t in self.lfm_async_threads if t.isRunning()]

            if self._sleep_at_track_end:
                # Sleep Timer was set to "End of current track" - stop
                # right here instead of falling into the repeat/advance
                # logic below (this track already finished normally and
                # got scrobbled above like any other, it just doesn't get
                # followed by another one).
                self._sleep_at_track_end = False
                QTimer.singleShot(0, self._pause_for_sleep_timer)
                return

            if self.playback_mode == 2 and self.chromecast_device and self._cast_loaded_path is not None:
                # Repeat-one while casting: the speaker loops the song by
                # itself (its repeat mode is REPEAT_SINGLE), gaplessly -
                # just restart the muted local copy alongside it, without
                # reloading it on the speaker.
                self._speaker_moved_to_url = self._cast_loaded_url
                try:
                    self.play_track_at(self.current_track_index)
                finally:
                    self._speaker_moved_to_url = None
                return

            if self._cast_has_queued_next():
                # Casting with the next song already queued on the speaker:
                # it moves on by itself, gaplessly, a moment after this
                # (muted) local copy ends - and RoPlayer follows when it
                # does (see _on_speaker_moved_to). Only advance here if
                # that hasn't happened within a few seconds.
                counter = self._track_change_counter
                QTimer.singleShot(5000, lambda c=counter: self._advance_after_track_end(c))
                return

            self._advance_after_track_end(self._track_change_counter)

    def _advance_after_track_end(self, counter: int):
        if counter != self._track_change_counter:
            return  # already moved on (the speaker advanced, or the user skipped)
        # Handle repeating the same track or advancing forward using QTimer single shots.
        # This yields execution back to the Qt loop to cleanly dismantle the old media stream.
        if self.playback_mode == 2:
            # Track Loop: safely reload and replay this exact item index on next tick
            QTimer.singleShot(0, lambda: self.play_track_at(self.current_track_index))
        else:
            # Safely advance forward without stepping on the media backend thread context
            QTimer.singleShot(0, self.play_next)


    def handle_player_error(self, error, error_string: str):
        if error != QMediaPlayer.Error.NoError:
            self.status_label.setText(f"Playback error: {error_string}")
            self.status_label.setVisible(True)

    # ------------------------------------------------------------ Timeline --
    def update_timeline_position(self, position: int):
        if not self.user_is_dragging_slider:
            self.timeline_slider.setValue(position)
        self.time_elapsed_lbl.setText(format_time(position))
        # Seek bar/time label always reflect true local position; only the
        # lyric view gets the Chromecast delay compensation applied.
        self.sync_lyrics_scroll(self._lyric_sync_position(position))
        # Accumulation first - _maybe_log_play now checks
        # _current_track_elapsed_listened_ms, which this tick is what
        # actually updates.
        self._accumulate_listening_time(position)
        self._maybe_log_play()
        self._maybe_scrobble()

    def _accumulate_listening_time(self, position_ms: int):
        # Tracks genuine elapsed listening time per track, live and
        # exactly - real accumulated milliseconds, second by second, the
        # same way a stopwatch would, rather than jumping in one lump
        # once some threshold is crossed. Backs the artist page's live
        # "Time Listened" ticker (_tick_live_artist_listening_time),
        # get_artist_stats()'s own sum, and - via
        # _current_track_elapsed_listened_ms - is also what
        # _maybe_log_play checks to decide whether this playthrough
        # counts as a "play" at all.
        if not self.is_playing or self.current_track_index == -1 or not self.active_playing_tracks:
            self._listening_time_last_position = None
            self._listening_time_last_path = None
            return

        path = self.active_playing_tracks[self.current_track_index]
        last_position = self._listening_time_last_position
        last_path = self._listening_time_last_path

        if last_path == path and last_position is not None:
            delta = position_ms - last_position
            # Only counts genuine forward playback progress - a seek
            # (backward, or a big forward jump from dragging the
            # timeline/skipping) doesn't mean the skipped-over span was
            # actually heard, the same way scrubbing a stopwatch forward
            # doesn't make time pass faster. 2s is generous room above
            # this signal's normal tick rate while still well under the
            # smallest seek anyone would realistically make. This is
            # exactly what keeps a skip-straight-to-40-seconds from
            # counting as a play below - jumping past the threshold this
            # way never adds a matching delta here, so
            # _current_track_elapsed_listened_ms never actually reaches
            # it.
            if 0 < delta <= 2000:
                self.track_listening_ms[path] = self.track_listening_ms.get(path, 0) + delta
                self._listening_time_dirty = True
                self._current_track_elapsed_listened_ms += delta
                self._tick_live_artist_listening_time(path, delta)

        self._listening_time_last_position = position_ms
        self._listening_time_last_path = path

    def _tick_live_artist_listening_time(self, path: str, delta_ms: int):
        # Cheap live nudge for the artist page's "Time Listened" tile -
        # adds just this tick's delta onto a baseline already computed
        # once (see _refresh_artist_your_stats), rather than re-running
        # get_artist_stats()'s full play-history/library scan on every
        # position tick, which fires many times a second during
        # playback. RollingStatLabel itself already no-ops unless the
        # displayed (whole-minute) value actually changes, so this can
        # be called on every tick without the UI actually re-animating
        # more often than the number on screen truly moves.
        if not self.artist_filter_name:
            return
        album_key = self.track_to_album_key.get(path)
        meta = self.album_display_meta.get(album_key) if album_key else None
        if not meta or primary_artist_name(meta.get("artist", "")).lower() != primary_artist_name(self.artist_filter_name).lower():
            return
        if not self.artist_detail_stats_card.isVisible():
            # First-ever listening for this artist just started - do one
            # real refresh now (cheap enough, happens at most once per
            # artist) rather than waiting for the periodic/track-change
            # refresh to eventually reveal the card.
            self._refresh_artist_your_stats(self.artist_filter_name, animate=False)
            return
        self._artist_live_listening_delta_ms += delta_ms
        total_ms = self._artist_live_listening_baseline_ms + self._artist_live_listening_delta_ms
        self.artist_detail_time_value.set_duration_ms(total_ms, animate=True)

    def update_timeline_duration(self, duration: int):
        self.timeline_slider.setRange(0, duration)
        self.time_total_lbl.setText(format_time(duration))
        # mpris:length is usually unavailable at the moment play_track_at()
        # first sends metadata (duration isn't known until the media
        # finishes loading) - resend it now that it is.
        self._mpris_notify({"Metadata": self.mpris_metadata()})

    def on_timeline_pressed(self):
        self.user_is_dragging_slider = True
        self._set_timeline_labels_adjusting(True)

    def on_timeline_released(self):
        self.user_is_dragging_slider = False
        self._set_timeline_labels_adjusting(False)
        position_ms = self.timeline_slider.value()
        self.player.setPosition(position_ms)  # local playback responds immediately, no debounce needed
        self._mpris_notify_seeked()

        # MediaController.play_media() only loads a track once - it has no
        # idea when you drag the local seek bar, since that's a purely local
        # QMediaPlayer control. We need to explicitly tell the cast device
        # to seek too, or the local UI and the Chromecast just drift apart.
        #
        # Debounced rather than sent immediately: firing one network
        # round-trip + rebuffer request to the Chromecast per seek meant
        # that seeking around quickly (clicking to a few different spots
        # in a row) could queue up requests faster than the cast device
        # could actually process and respond to them, occasionally
        # landing on an already-superseded position instead of catching
        # up to the last one. If another seek comes in before this timer
        # fires, it just gets pushed back - only the final settled
        # position actually gets sent to the cast device.
        if self.chromecast_device and self.cast_media_controller and self._cast_loaded_path is not None:
            self._pending_cast_seek_ms = position_ms
            self._chromecast_seek_debounce_timer.start(250)

    def _perform_debounced_chromecast_seek(self):
        if not (self.chromecast_device and self.cast_media_controller):
            return
        position_ms = self._pending_cast_seek_ms
        # MediaController.seek() operates within the cast device's existing
        # playback session, and turned out to be unreliable there - most
        # noticeably, seeking close to the end of a track would frequently
        # just get silently ignored (the local seekbar would move, but the
        # actual Chromecast audio wouldn't). cast_current_track() instead
        # does a fresh play_media() reload at the target position.
        #
        # That unreliability came from casting files as "LIVE" streams
        # (see cast_current_track). As BUFFERED media a real seek lands in
        # ~0.3s, even near the end, where a full reload meant ~6s of
        # silence on every seek. The reload is kept only as a fallback for
        # when the speaker rejects the seek.
        duration_ms = self.player.duration()
        if duration_ms > 0:
            position_ms = min(position_ms, max(0, duration_ms - 1500))
        path = self._cast_loaded_path
        if path is None:
            self.cast_current_track(start_position_ms=position_ms)
            return
        self._cast_last_seek_ts = time.monotonic()
        self._send_cast_media_command(
            {
                "type": "SEEK",
                "currentTime": position_ms / 1000.0,
                # Stay paused if we're paused - a plain seek resumes playback.
                "resumeState": "PLAYBACK_START" if self.is_playing else "PLAYBACK_PAUSE",
            },
            on_failure=lambda p=path, pos=position_ms: self.chromecast_seek_failed.emit(p, pos),
        )

    def _send_cast_media_command(self, command: dict, on_failure=None):
        # Fire-and-forget media command (PLAY/PAUSE/SEEK). pychromecast's
        # own play()/pause()/seek() block until the speaker answers, which
        # froze the whole window for that long on every press.
        mc = self.cast_media_controller
        if mc is None:
            return
        self._cast_last_command_ts = time.monotonic()

        def _callback(ok, response, kind=command.get("type")):
            # Runs on pychromecast's thread - only print and emit signals here.
            if not ok:
                print(f"[Chromecast] {kind} failed: {str(response)[:200]}")  # Debug
                if on_failure:
                    on_failure()

        try:
            mc._send_command(dict(command), _callback)
        except Exception as e:
            print(f"[Chromecast] {command.get('type')} raised: {e}")  # Debug
            if on_failure:
                on_failure()

    def _handle_chromecast_seek_failed(self, path: str, position_ms: int):
        if self.chromecast_device and path == self._cast_loaded_path:
            self.cast_current_track(start_position_ms=position_ms)

    def on_timeline_moved(self, position: int):
        self.time_elapsed_lbl.setText(format_time(position))
        self.player.setPosition(position)

    def _seek_by(self, delta_ms: int):
        # Backs the Left/Right keyboard shortcuts - reuses the exact same
        # commit path a mouse-dragged seek already goes through
        # (on_timeline_released), so MPRIS and any active Chromecast
        # session stay in sync the same way, instead of duplicating that
        # logic here.
        if self.timeline_slider.maximum() <= 0:
            return  # nothing loaded/seekable yet
        new_position = max(0, min(self.timeline_slider.maximum(), self.player.position() + delta_ms))
        self.timeline_slider.setValue(new_position)
        self.on_timeline_released()

    def _animate_label_emphasis(self, label: QLabel, state_key: str, adjusting: bool,
                                 rest_alpha: float = 0.6, extra_css: str = ""):
        # Shared by the volume label and the timeline's elapsed/total
        # labels: dims/normal-weight at rest, brightens to full opacity +
        # bold while adjusting=True, eased smoothly either way. state_key
        # just needs to be unique per label so each one tracks its own
        # in-flight alpha/animation independently. Driven by a per-widget
        # stylesheet rather than a QGraphicsOpacityEffect - these labels
        # get setText() called on them constantly while dragging, and that
        # combined with an active opacity-compositing effect was causing
        # the text to flicker out entirely instead of fading.
        alpha_attr = f"_{state_key}_label_alpha"
        anim_attr = f"_{state_key}_label_fade_anim"

        current_alpha = getattr(self, alpha_attr, rest_alpha)
        existing_anim = getattr(self, anim_attr, None)
        if existing_anim is not None and existing_anim.state() == QVariantAnimation.State.Running:
            existing_anim.stop()

        end_alpha = 1.0 if adjusting else rest_alpha
        weight = 700 if adjusting else 600

        anim = QVariantAnimation(self)
        anim.setDuration(180)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(current_alpha)
        anim.setEndValue(end_alpha)

        def _apply(alpha, label=label, weight=weight, alpha_attr=alpha_attr, extra_css=extra_css):
            setattr(self, alpha_attr, alpha)
            # Re-declares the same properties as the label's normal QSS
            # rule in apply_theme()'s stylesheet - a per-widget
            # setStyleSheet() takes precedence over that ancestor rule, so
            # font-size/margin need to be repeated here or they'd reset to
            # Qt defaults.
            label.setStyleSheet(
                f"color: rgba(255,255,255,{alpha:.3f}); font-size: 11px; "
                f"font-weight: {weight}; {extra_css}"
            )

        anim.valueChanged.connect(_apply)
        setattr(self, anim_attr, anim)
        anim.start()

    def _set_volume_label_adjusting(self, adjusting: bool):
        self._animate_label_emphasis(self.volume_label, "volume", adjusting,
                                      rest_alpha=0.7, extra_css="margin-right: 4px;")

    def _set_timeline_labels_adjusting(self, adjusting: bool):
        self._animate_label_emphasis(self.time_elapsed_lbl, "time_elapsed", adjusting, rest_alpha=0.6)
        self._animate_label_emphasis(self.time_total_lbl, "time_total", adjusting, rest_alpha=0.6)

    def change_volume(self, value: int):
        self.audio_output.setVolume(value / 100.0)
        self.volume_label.setText(f"Vol: {value}%")
        self._mpris_notify({"Volume": value / 100.0})
        self.settings.setValue("volume_pct", value)

        # Local volume always gets set above (keeps the slider useful when
        # not casting). If we're also connected to a Chromecast, mirror the
        # same level there - cast volume is a property of the Chromecast
        # device itself (0.0-1.0), not the media controller.
        if self.chromecast_device and not self._suppress_cast_volume:
            self._cast_last_volume_set_ts = time.monotonic()
            # Dragging the slider fires this many times a second - only
            # send the latest level, a moment after it stops changing.
            self._pending_cast_volume = value / 100.0
            if getattr(self, "_cast_volume_timer", None) is None:
                self._cast_volume_timer = QTimer(self)
                self._cast_volume_timer.setSingleShot(True)
                self._cast_volume_timer.timeout.connect(self._send_pending_cast_volume)
            self._cast_volume_timer.start(80)

    def _send_pending_cast_volume(self):
        device = self.chromecast_device
        if device is None:
            return
        level = self._pending_cast_volume
        self._cast_last_volume_set_ts = time.monotonic()
        self._run_cast_call("set_volume", lambda: device.set_volume(level))

    def _adjust_volume_by(self, delta: int):
        # Backs the Up/Down keyboard shortcuts. Just moves the slider -
        # its existing valueChanged connection to change_volume() already
        # handles the audio output, MPRIS notification, Chromecast mirror,
        # and settings persistence, so there's nothing extra to do here.
        new_value = max(0, min(100, self.volume_slider.value() + delta))
        self.volume_slider.setValue(new_value)

    def toggle_mute(self):
        # Backs the M keyboard shortcut. Remembers the volume from right
        # before muting (see _pre_mute_volume_pct) so pressing M again
        # restores exactly where it was, rather than jumping to some
        # arbitrary fixed level.
        if self.volume_slider.value() > 0:
            self._pre_mute_volume_pct = self.volume_slider.value()
            self.volume_slider.setValue(0)
        else:
            self.volume_slider.setValue(self._pre_mute_volume_pct or 30)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._update_size_grip_visibility()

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

    def _setup_mpris(self):
        self._mpris_service = None
        self._mpris_bridge = None
        self._mpris_thread = None

        if not HAS_DBUS_PYTHON:
            print("[MPRIS] dbus-python/PyGObject not available - skipping desktop integration. "
                  "Install with your system package manager, e.g. on Arch: "
                  "sudo pacman -S python-dbus python-gobject")
            return

        self._mpris_bridge = _MPRISBridge()
        self._mpris_bridge.nextRequested.connect(self.play_next)
        self._mpris_bridge.previousRequested.connect(self.play_previous)
        self._mpris_bridge.pauseRequested.connect(self._mpris_handle_pause)
        self._mpris_bridge.playRequested.connect(self._mpris_handle_play)
        self._mpris_bridge.playPauseRequested.connect(self.toggle_play)
        self._mpris_bridge.stopRequested.connect(self._mpris_handle_pause)
        self._mpris_bridge.seekRequested.connect(self._mpris_handle_seek)
        self._mpris_bridge.setPositionRequested.connect(self._mpris_handle_set_position)
        self._mpris_bridge.raiseRequested.connect(self._mpris_handle_raise)
        self._mpris_bridge.quitRequested.connect(self.close)
        self._mpris_bridge.setVolumeRequested.connect(self._mpris_handle_set_volume)
        self._mpris_bridge.setLoopStatusRequested.connect(self._mpris_handle_set_loop_status)
        self._mpris_bridge.setShuffleRequested.connect(self._mpris_handle_set_shuffle)
        self.mprisArtReady.connect(self._on_mpris_art_ready)
        self.mprisServiceReady.connect(self._on_mpris_service_ready)

        def _run_glib_loop():
            dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
            try:
                bus = dbus.SessionBus()
                self._mpris_service = _MPRISService(bus, "/org/mpris/MediaPlayer2", self._mpris_bridge)
                print("[MPRIS] Registered as org.mpris.MediaPlayer2.roplayer")
            except Exception as e:
                print(f"[MPRIS] Could not register D-Bus service - skipping desktop integration: {e}")
                self._mpris_service = None
                return
            self.mprisServiceReady.emit()
            GLib.MainLoop().run()

        self._mpris_thread = threading.Thread(target=_run_glib_loop, daemon=True)
        self._mpris_thread.start()

        # The spec deliberately discourages sending Position through
        # PropertiesChanged (it'd fire every second while playing, for
        # something clients are expected to interpolate locally) - but
        # some clients poll Get("Position") directly instead, and without
        # this they'd always get back the stale value from __init__.
        # Keeping the cache fresh (without emitting a change signal for
        # it) covers both kinds of client.
        self._mpris_position_timer = QTimer(self)
        self._mpris_position_timer.setInterval(1000)
        self._mpris_position_timer.timeout.connect(self._mpris_push_position)

    def mpris_metadata(self) -> dict:
        # Every call site does self._mpris_notify({"Metadata": self.mpris_metadata(), ...}) -
        # Python evaluates this method's return value before _mpris_notify() ever runs,
        # so _mpris_notify()'s own "if not HAS_DBUS_PYTHON: return" guard is too late to
        # help here. Without this check, the dbus.ObjectPath/String/etc calls below crash
        # with NameError on any system without dbus-python installed - which the README
        # documents as optional - the instant anyone presses play.
        if not HAS_DBUS_PYTHON:
            return {}

        if not (0 <= self.current_track_index < len(self.active_playing_tracks)):
            return {}

        path = self.active_playing_tracks[self.current_track_index]
        meta = self.album_display_meta.get(self.active_playing_album_key, {})
        # The real per-track artist (same value already shown in the
        # now-playing label), not meta.get("artist") - for a real album
        # those are almost always the same, but a virtual mix's "artist"
        # field is actually a descriptive subtitle ("Your top tracks,
        # last 2 weeks"), not a person's name, and that was what was
        # leaking out to MPRIS clients and OS media widgets as if it were
        # the artist.
        artist = self.now_playing_artist_label.text() or meta.get("artist", "Unknown Artist")
        artist_list = [artist] if artist and artist != "Unknown Artist" else []

        metadata = {
            "mpris:trackid": dbus.ObjectPath(f"/org/roplayer/track/{self.current_track_index}"),
            "mpris:length": dbus.Int64(int(self.player.duration()) * 1000),  # ms -> microseconds
            "xesam:title": dbus.String(self.get_track_title(path)),
            "xesam:album": dbus.String(meta.get("title", "")),
            "xesam:artist": dbus.Array([dbus.String(a) for a in artist_list], signature="s"),
            "xesam:url": dbus.String(QUrl.fromLocalFile(path).toString()),
        }

        # Per-track cover art, not meta.get("cover_bytes") directly - a
        # virtual mix has no single cover_bytes of its own (see
        # _current_display_cover_bytes), so this would otherwise just
        # never show any art at all while playing from one.
        art_url = self._mpris_art_url_if_cached(self._current_display_cover_bytes())
        if art_url:
            metadata["mpris:artUrl"] = dbus.String(art_url)

        return dbus.Dictionary(metadata, signature="sv")

    _MPRIS_ART_MAX_DIMENSION = 512

    def _mpris_art_cache_path(self, cover_bytes: bytes) -> str:
        cache_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
        if not cache_dir:
            cache_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
        os.makedirs(cache_dir, exist_ok=True)
        # Named by content hash AND the current max-dimension setting, so
        # if that size ever changes again (it already has once, from
        # native resolution down to this 512px cap), old files written
        # under a previous version of this logic become orphaned instead
        # of silently continuing to be served forever under the same
        # filename.
        digest = hashlib.sha1(cover_bytes).hexdigest()[:16]
        return os.path.join(cache_dir, f"mpris-art-{digest}-{self._MPRIS_ART_MAX_DIMENSION}.png")

    def _mpris_art_url_if_cached(self, cover_bytes: Optional[bytes]) -> Optional[str]:
        # Fast, main-thread-safe path: just checks whether the file already
        # exists - no image decoding here. Encoding a full-resolution PNG
        # is slow enough to visibly freeze playback if done inline on the
        # GUI thread during play_track_at(), which is what native-quality
        # art used to do. If it's not cached yet, kick off the actual
        # writing on a background thread instead and return nothing for
        # now - mpris_notify() will fire again once _on_mpris_art_ready
        # picks up the result, so the art simply appears a moment later
        # rather than blocking the track from starting.
        if not cover_bytes:
            return None
        art_path = self._mpris_art_cache_path(cover_bytes)
        if os.path.exists(art_path):
            return QUrl.fromLocalFile(art_path).toString()
        self._write_mpris_art_async(cover_bytes)
        return None

    def _write_mpris_art_async(self, cover_bytes: bytes):
        def _worker():
            try:
                art_path = self._mpris_art_cache_path(cover_bytes)
                if not os.path.exists(art_path):
                    # QImage, unlike QPixmap, is documented as safe to use
                    # off the GUI thread - no platform-native backing store
                    # to worry about, just pixel data.
                    image = QImage()
                    if not image.loadFromData(cover_bytes):
                        return
                    if (image.width() > self._MPRIS_ART_MAX_DIMENSION
                            or image.height() > self._MPRIS_ART_MAX_DIMENSION):
                        image = image.scaled(
                            self._MPRIS_ART_MAX_DIMENSION, self._MPRIS_ART_MAX_DIMENSION,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    image.save(art_path, "PNG")
                self.mprisArtReady.emit()
            except Exception as e:
                print(f"[MPRIS] Background art write failed: {e}")  # Debug

        threading.Thread(target=_worker, daemon=True).start()

    def _on_mpris_art_ready(self):
        # Previously this only pushed an update if the exact track that
        # triggered the write was still playing, and silently dropped it
        # otherwise - if you skipped tracks faster than the background
        # write finished, that update just vanished and the art never
        # showed up at all. mpris_metadata() always reflects whatever's
        # actually true *right now*, so it's safe to unconditionally
        # refresh here regardless of what originally triggered this: if
        # the currently playing track's own art still isn't ready, this
        # just omits it again and gets caught by that write's own
        # completion instead.
        self._mpris_notify({"Metadata": self.mpris_metadata()})

    def _on_mpris_service_ready(self):
        # The service constructs with a hardcoded Volume=1.0 fallback,
        # since it has no way to know the real starting volume at
        # __init__ time. The slider's own initial value gets set earlier,
        # during init_ui() - before this service even exists yet - so
        # that first (correct) notification fires into a void and is
        # silently dropped. Push the real current volume now that
        # there's actually something listening.
        #
        # busctl confirms our own service reports the correct value
        # immediately - a widget still showing the wrong number after
        # that is a client-side timing quirk, not stale data on our end
        # (the same category of issue Position had). Re-sending a couple
        # more times over the next few seconds covers the case where a
        # widget's own startup/subscription finishes after this first
        # push - cheap and harmless even if only one of them is needed.
        def _push():
            self._mpris_notify({"Volume": self.volume_slider.value() / 100.0})

        _push()
        QTimer.singleShot(1500, _push)
        QTimer.singleShot(4000, _push)

    def _mpris_notify(self, changed_props: dict):
        # The dbus-python service object lives on its own GLib loop in a
        # background thread - GLib.idle_add() is the thread-safe way to
        # schedule work to run on that loop from here (the Qt GUI thread).
        if not HAS_DBUS_PYTHON or self._mpris_service is None:
            return
        GLib.idle_add(self._mpris_service.apply_update, None, changed_props)

    def _mpris_notify_seeked(self):
        if not HAS_DBUS_PYTHON or self._mpris_service is None:
            return
        position_us = int(self.player.position()) * 1000
        GLib.idle_add(self._mpris_service.emit_seeked, position_us)
        GLib.idle_add(self._mpris_service.set_position_cache, position_us)

    def _mpris_push_position(self):
        if not HAS_DBUS_PYTHON or self._mpris_service is None:
            return
        position_us = int(self.player.position()) * 1000
        GLib.idle_add(self._mpris_service.set_position_cache, position_us)

    # --- handlers for incoming MPRIS control requests (arrive via _MPRISBridge, already on the GUI thread) ---
    def _mpris_handle_pause(self):
        if self.is_playing:
            self.toggle_play()

    def _mpris_handle_play(self):
        if not self.is_playing:
            self.toggle_play()

    def _mpris_handle_seek(self, offset_us: int):
        new_pos_ms = max(0, self.player.position() + int(offset_us / 1000))
        self.player.setPosition(new_pos_ms)
        self._mpris_notify_seeked()
        self._queue_chromecast_seek(new_pos_ms)

    def _mpris_handle_set_position(self, position_us: int):
        new_pos_ms = max(0, int(position_us / 1000))
        self.player.setPosition(new_pos_ms)
        self._mpris_notify_seeked()
        self._queue_chromecast_seek(new_pos_ms)

    def _queue_chromecast_seek(self, position_ms: int):
        # Seeks from the desktop media widget / headset buttons used to
        # only move local (muted) playback, leaving the speaker playing
        # from the old spot - same debounced path the seek bar uses.
        if self.chromecast_device and self.cast_media_controller and self._cast_loaded_path is not None:
            self._pending_cast_seek_ms = position_ms
            self._chromecast_seek_debounce_timer.start(250)

    def _mpris_handle_raise(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _mpris_handle_set_volume(self, value: float):
        self.volume_slider.setValue(int(max(0.0, min(1.0, value)) * 100))

    def _mpris_handle_set_loop_status(self, value: str):
        # RoPlayer's repeat/shuffle is one combined 4-state cycle rather
        # than independent properties like MPRIS models it - best-effort
        # mapping onto that cycle rather than a perfect one.
        if self.playback_mode == 3:
            return  # currently shuffling - leave that alone
        target_mode = {"None": 0, "Playlist": 1, "Track": 2}.get(value)
        if target_mode is not None:
            self.set_playback_mode(target_mode)

    def _mpris_handle_set_shuffle(self, value: bool):
        if value and self.playback_mode != 3:
            self.set_playback_mode(3)
        elif not value and self.playback_mode == 3:
            self.set_playback_mode(0)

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


if __name__ == "__main__":
    # Launched from the desktop, stdout goes to the journal rather than a
    # terminal, and Python would otherwise hold log lines in a buffer
    # (so [Chromecast]/[Last.fm] messages never showed up when needed).
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    app = QApplication(sys.argv)
    # Force Qt's own built-in style rather than whatever native/GTK style
    # this platform would otherwise auto-select. Some style engines (GTK
    # integration in particular, common on setups without a Qt-native
    # desktop environment) don't fully honor custom stylesheets - most
    # visibly, QMainWindow's background-color rule can be silently
    # ignored, leaving the base window white even though every other
    # widget's hardcoded colors render fine. Fusion is platform-
    # independent and guaranteed to render this stylesheet identically
    # everywhere.
    app.setStyle("Fusion")
    # Fusion controls *how* widgets render, not their colors - its own
    # default palette is light. Anything in the UI without an explicit QSS
    # background-color rule (raw QScrollArea viewports especially, used to
    # wrap the Library/Playlists/Artists grids) was falling back to that
    # light default palette, not the app's dark theme. This rendered fine
    # on systems that happen to already have a dark Qt palette configured
    # at the OS/desktop level (common on many Arch+KDE setups via qt6ct or
    # Breeze integration) purely by coincidence - and plain white on any
    # system without one, since the app itself never actually set its own
    # palette.
    #
    # This has to be *transparent*, not a solid dark color - an opaque
    # fallback here sits as an extra layer between the QMainWindow's
    # dynamic per-track theme color (set in apply_theme()) and widgets
    # like QListWidget#AlbumGrid that are deliberately semi-transparent so
    # they blend with whatever's playing. A solid color here would block
    # that blend and flatten everything to one static shade instead -
    # this is only meant to stop the OS's own default (often plain white)
    # from showing through on systems without a dark Qt palette already
    # configured, not to introduce a competing color of its own.
    transparent = QColor(0, 0, 0, 0)
    dark_palette = QPalette()
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base,
                 QPalette.ColorRole.AlternateBase, QPalette.ColorRole.Button):
        dark_palette.setColor(role, transparent)
    # Tooltips are an exception - floating popups that render over
    # whatever's on the desktop behind them, not over the rest of this
    # app's own painted layers, so they need to stay genuinely opaque to
    # be readable.
    dark_palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(18, 20, 24))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText, QPalette.ColorRole.ToolTipText):
        dark_palette.setColor(role, QColor(255, 255, 255))
    app.setPalette(dark_palette)
    # Run directly from a terminal (python player.py) rather than via an
    # installed launcher, so Qt has no automatic way to know this process
    # corresponds to roplayer.desktop. Several desktop-integration features
    # - including, notably, KDE Plasma's media controller correctly
    # associating our MPRIS player with an actual application - depend on
    # this being set explicitly.
    app.setDesktopFileName("roplayer")
    player = AdaptiveMusicPlayer()
    player.show()
    exit_code = app.exec()
    # By this point closeEvent() has already run and everything that
    # matters (Last.fm state, settings, the Chromecast connection if any)
    # is flushed/closed. os._exit() skips the rest of CPython's own
    # interpreter teardown (module cleanup, GC finalizers, atexit hooks) -
    # which is where native-extension shutdown bugs like the protobuf one
    # above actually crash - rather than continuing on and risking hitting
    # one we haven't worked around.
    os._exit(exit_code)
