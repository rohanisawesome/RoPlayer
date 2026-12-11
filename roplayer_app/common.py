"""Shared constants and small helper functions used across RoPlayer."""
import json
import os
import re
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QSize, QStandardPaths
from PyQt6.QtGui import QImage, QImageReader
from mutagen import File as MutagenFile
from typing import Optional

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
APP_VERSION = "1.2.10"
APP_REPO_URL = "https://github.com/rohanisawesome/RoPlayer"
USER_AGENT = f"RoPlayer/{APP_VERSION} (+{APP_REPO_URL})"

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

def _leading_int(value) -> int:
    # "3", "3/12", "03" -> 3; anything unreadable -> 0
    match = re.match(r"\s*(\d+)", str(value or ""))
    return int(match.group(1)) if match else 0


def read_track_info(path: str) -> dict:
    """Per-track tags the scanner needs, from one light read (no cover art):
    title (or None), track and disc numbers (0 if missing), album artist,
    artist and album."""
    info = {"title": None, "track": 0, "disc": 0, "albumartist": None, "artist": None, "album": None}
    try:
        easy_audio = MutagenFile(path, easy=True)
        tags = easy_audio.tags if easy_audio and easy_audio.tags else {}
        if "title" in tags:
            info["title"] = str(tags["title"][0]).strip() or None
        if "tracknumber" in tags:
            info["track"] = _leading_int(tags["tracknumber"][0])
        if "discnumber" in tags:
            info["disc"] = _leading_int(tags["discnumber"][0])
        if "albumartist" in tags:
            info["albumartist"] = str(tags["albumartist"][0]).strip() or None
        if "artist" in tags:
            info["artist"] = str(tags["artist"][0]).strip() or None
        if "album" in tags:
            info["album"] = str(tags["album"][0]).strip() or None
    except Exception:
        pass
    return info


def natural_sort_key(text: str):
    # "Disc 2" before "Disc 10", "track 9" before "track 10".
    # isdecimal, not isdigit: "²" is a digit but int() can't read it.
    return [int(part) if part.isdecimal() else part.lower() for part in re.split(r"(\d+)", text)]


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

def decode_image(data: bytes, fill_px: int = 0) -> QImage:
    """Decodes image bytes (a null QImage if they can't be read). With
    fill_px, a big image is decoded straight at a smaller size - its short
    side still at least 2 x fill_px, so the caller's own smooth scale down
    to fill_px stays just as sharp. Some songs carry 4000x4000 covers:
    that's 64 MB once decoded at full size, ~1 MB this way, and the JPEG
    decoder skips most of the work too."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()  # header only, no decoding yet
    if fill_px > 0 and size.isValid():
        short_side = min(size.width(), size.height())
        if short_side > 2 * fill_px:
            factor = 2 * fill_px / short_side
            reader.setScaledSize(QSize(max(1, round(size.width() * factor)),
                                       max(1, round(size.height() * factor))))
    return reader.read()


def app_data_dir() -> str:
    # Where RoPlayer keeps its own data (play history, caches, scrobble
    # queue...): ~/.local/share/RoPlayer/RoPlayer normally. Created on demand.
    data_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    if not data_dir:
        data_dir = os.path.expanduser(os.path.join("~", ".cache", APP_NAME))
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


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
