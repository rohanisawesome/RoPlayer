"""Local play history, listening time, and the stats built from them."""
import json
import os
import time
from typing import Optional
from roplayer_app.common import app_data_dir, primary_artist_name, write_json_atomic


class PlayHistoryMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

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
        data_dir = app_data_dir()
        return os.path.join(data_dir, "play_history.jsonl")

    def _listening_time_path(self) -> str:
        # Same app-data directory convention as _play_history_path, just
        # a compact single JSON object (path -> cumulative ms) rather
        # than an append-only log, since this repeatedly updates the
        # same handful of keys instead of growing indefinitely.
        data_dir = app_data_dir()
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
            if not path or path in existing or not self._path_exists(path):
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
            path_ = self._play_history_path()
            with open(path_, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
            # Keep the in-memory copy current instead of re-reading the file.
            cache = getattr(self, "_history_cache", None)
            if cache is not None:
                stat = os.stat(path_)
                cache["records"].append(self._normalize_play_record(record))
                cache["stamp"] = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            # Non-fatal - worst case this one play just doesn't get
            # counted, same tolerance _save_library_cache uses for its
            # own writes.
            pass

    def _normalize_play_record(self, record: dict) -> dict:
        # The album a play belongs to comes from the song itself when it's
        # in the library, so stats stay right even if an album's key
        # changed since (e.g. it's now grouped by its album artist).
        path = record.get("path")
        # (getattr: this can run during startup, before the library is loaded)
        album_key = getattr(self, "track_to_album_key", {}).get(path) if path else None
        if album_key and album_key != record.get("album_key"):
            record = dict(record, album_key=album_key)
        return record

    def _load_play_history(self) -> list:
        # The whole log, oldest first - parsed once and reused until the
        # file changes. Home alone used to re-read it ~13 times per refresh.
        path = self._play_history_path()
        try:
            stat = os.stat(path)
        except OSError:
            return []
        stamp = (stat.st_size, stat.st_mtime_ns)
        cache = getattr(self, "_history_cache", None)
        if cache is not None and cache["stamp"] == stamp:
            return cache["records"]
        records = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue  # a truncated/corrupt line - skip just that one
                    if isinstance(record, dict):
                        records.append(self._normalize_play_record(record))
        except OSError:
            return []
        self._history_cache = {"stamp": stamp, "records": records}
        return records

    def _path_exists(self, path: str) -> bool:
        # Songs in the scanned library are known to exist; only check the
        # disk for others, and remember the answer until the next scan.
        if path in getattr(self, "track_to_album_key", {}):
            return True
        cache = getattr(self, "_path_exists_cache", None)
        if cache is None:
            cache = self._path_exists_cache = {}
        if path not in cache:
            cache[path] = os.path.exists(path)
        return cache[path]

    def get_recent_plays(self, limit: Optional[int] = None, since_ts: Optional[int] = None, until_ts: Optional[int] = None) -> list:
        # Returns raw play records, most recent first: [{"ts", "path", "album_key"}, ...].
        # until_ts is an exclusive upper bound - pass both since_ts and
        # until_ts together to select a closed-open window (e.g. one
        # specific calendar month for Month Rewind) rather than just an
        # open-ended "since X" floor.
        # Malformed lines (a truncated write, a corrupt file, etc.) are
        # skipped individually rather than discarding the whole log.
        all_records = self._load_play_history()
        records = [r for r in all_records
                   if (since_ts is None or r.get("ts", 0) >= since_ts)
                   and (until_ts is None or r.get("ts", 0) < until_ts)]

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
            if not path or not self._path_exists(path):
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
            if not path or not self._path_exists(path):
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
            if not path or not self._path_exists(path):
                continue
            track_counts[path] = track_counts.get(path, 0) + 1
            stats["total_plays"] += 1

        stats["first_played_ts"] = earliest_ts
        if track_counts:
            top_path, top_count = max(track_counts.items(), key=lambda kv: kv[1])
            stats["top_track"] = (self.get_track_title(top_path), top_count)
        # Your own most-played songs by this artist, most first:
        # [(path, count), ...] - feeds the "Your Most Played" list.
        stats["top_tracks"] = sorted(track_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]

        # Plays per calendar month for the last 12 months, oldest first -
        # feeds the little bar chart on the Your Stats card.
        now = time.localtime()
        months = []
        year, month = now.tm_year, now.tm_mon
        for _ in range(12):
            months.append((year, month))
            month -= 1
            if month == 0:
                year, month = year - 1, 12
        months.reverse()
        month_index = {ym: i for i, ym in enumerate(months)}
        monthly = [0] * 12
        oldest_ts = time.mktime((months[0][0], months[0][1], 1, 0, 0, 0, 0, 0, -1))
        for record in self.get_recent_plays(since_ts=int(oldest_ts)):
            if record.get("album_key") not in matching_album_keys:
                continue
            t = time.localtime(record.get("ts", 0))
            i = month_index.get((t.tm_year, t.tm_mon))
            if i is not None:
                monthly[i] += 1
        stats["monthly"] = monthly
        stats["months"] = months

        # Where this artist sits among everyone you listen to (1 = most
        # played). None if you've never played them.
        stats["rank"] = None
        stats["artist_count"] = 0
        if stats["total_plays"]:
            summary = self.get_artist_play_summary()
            ranked = sorted(summary.values(), key=lambda e: e["plays"], reverse=True)
            ranked = [e for e in ranked if e["plays"] > 0]
            stats["artist_count"] = len(ranked)
            for i, entry in enumerate(ranked):
                if entry["norm"] == norm:
                    stats["rank"] = i + 1
                    break

        return stats

    def get_artist_play_summary(self) -> dict:
        # One pass over the whole play log, grouped by artist (same
        # primary_artist_name grouping the Artists tab uses):
        # {lowercased name: {"norm", "plays", "plays_30d", "last_ts"}}.
        # Every artist in the library is listed, even with 0 plays.
        # Cached until the play log or the library changes.
        history = self._load_play_history()
        stamp = (id(history), len(history), len(self.sorted_album_keys))
        cache = getattr(self, "_artist_summary_cache", None)
        if cache is not None and cache[0] == stamp:
            return cache[1]

        artist_of_album = {}
        summary = {}
        for key in self.sorted_album_keys:
            meta = self.album_display_meta.get(key)
            if not meta:
                continue
            norm = primary_artist_name(meta["artist"]).lower()
            artist_of_album[key] = norm
            summary.setdefault(norm, {"norm": norm, "plays": 0, "plays_30d": 0, "last_ts": 0})

        month_ago = int(time.time()) - 30 * 86400
        for record in history:
            norm = artist_of_album.get(record.get("album_key"))
            if norm is None:
                continue
            entry = summary[norm]
            ts = record.get("ts", 0) or 0
            entry["plays"] += 1
            if ts >= month_ago:
                entry["plays_30d"] += 1
            if ts > entry["last_ts"]:
                entry["last_ts"] = ts

        self._artist_summary_cache = (stamp, summary)
        return summary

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
