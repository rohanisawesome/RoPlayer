"""Playback: playing tracks, next/previous, shuffle/repeat, timeline, volume, sleep timer."""
import json
import os
import random
import time
from PyQt6.QtCore import (
    QEasingCurve,
    QTimer,
    QUrl,
    QVariantAnimation,
    Qt,
)
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import QLabel, QStyle
from roplayer_app.common import (
    HAS_DBUS_PYTHON,
    format_time,
    primary_artist_name,
    read_track_tags,
)


class PlaybackMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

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
        self._update_love_button(final_artist, track_title)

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
        self._save_queue_state()
        if self.current_track_index == -1 or not self.active_playing_album_key:
            return
        self.settings.setValue("resume_album_key", self.active_playing_album_key)
        self.settings.setValue("resume_track_row", self.current_track_index)
        # The song itself too: a rescan can re-order an album (disc/track
        # numbers), and then the row alone would point at another song.
        if 0 <= self.current_track_index < len(self.active_playing_tracks):
            self.settings.setValue("resume_track_path", self.active_playing_tracks[self.current_track_index])
        self.settings.setValue("resume_position_ms", self.player.position())
        # Playlists, mixes and queued songs aren't folders the scanner can
        # rebuild, so remember the exact song list being played too.
        if self._is_synthetic_playback_key(self.active_playing_album_key):
            self.settings.setValue("resume_tracks", json.dumps(self.active_playing_tracks))
        else:
            self.settings.remove("resume_tracks")

    def _save_queue_state(self):
        # The Up Next queue, and (while playing from it) what to go back
        # to once it runs out - so both survive closing the app. Not until
        # the saved queue has been loaded, or startup would wipe it.
        if not getattr(self, "_queue_restored", False):
            return
        self.settings.setValue("resume_queue", json.dumps(list(self.play_queue)))
        ctx = self._queue_return_context
        if ctx is not None and self.active_playing_album_key == self.QUEUE_KEY:
            tracks, key, index = ctx
            self.settings.setValue("resume_queue_return", json.dumps([list(tracks), key, index]))
        else:
            self.settings.remove("resume_queue_return")

    def _restore_queue_state(self):
        # The flag goes on only at the end: refreshing the queue panel saves
        # the queue, and saving mid-restore would wipe the saved return point.
        self._queue_restored = False
        def load(name):
            try:
                return json.loads(self.settings.value(name, "") or "null")
            except (TypeError, ValueError):
                return None
        queue = load("resume_queue")
        if isinstance(queue, list):
            self.play_queue = [p for p in queue if isinstance(p, str) and os.path.exists(p)]
        ctx = load("resume_queue_return")
        if (isinstance(ctx, list) and len(ctx) == 3 and isinstance(ctx[0], list)
                and isinstance(ctx[1], str) and isinstance(ctx[2], int)):
            self._queue_return_context = ([p for p in ctx[0] if isinstance(p, str)], ctx[1], ctx[2])
        if self.play_queue:
            self._refresh_queue_panel()
        self._queue_restored = True

    def _resolve_resume_target(self) -> tuple:
        # Pure lookup, no side effects - just figures out what (if
        # anything) should be resumed, so on_scan_complete can pre-set
        # browsing_album_key before the grid is built (for the selection
        # highlight) and actually load it after. Returns
        # (album_key, track_row, position_ms, tracks), or (None, -1, 0, [])
        # if there's nothing valid to resume (first-ever launch, or the
        # saved album isn't in the library anymore).
        nothing = (None, -1, 0, [])
        album_key = self.settings.value("resume_album_key", None)
        if not album_key:
            return nothing
        if self._is_synthetic_playback_key(album_key):
            # A playlist, mix or queued song - use the saved song list.
            try:
                tracks = json.loads(self.settings.value("resume_tracks", "") or "[]")
            except (TypeError, ValueError):
                return nothing
            if not isinstance(tracks, list) or not all(isinstance(p, str) for p in tracks):
                return nothing
        elif album_key in self.album_tracks:
            tracks = self.album_tracks[album_key]
        elif self.track_to_album_key.get(self.settings.value("resume_track_path", "")):
            # The album's key changed since (see _migrate_pinned_albums) -
            # find it again through the saved song.
            album_key = self.track_to_album_key[self.settings.value("resume_track_path", "")]
            tracks = self.album_tracks[album_key]
        else:
            return nothing

        try:
            row = int(self.settings.value("resume_track_row", -1))
            position_ms = int(self.settings.value("resume_position_ms", 0))
        except (TypeError, ValueError):
            return nothing

        saved_path = self.settings.value("resume_track_path", "")
        if saved_path and saved_path in tracks and (not (0 <= row < len(tracks)) or tracks[row] != saved_path):
            row = tracks.index(saved_path)
        if not (0 <= row < len(tracks)) or not os.path.exists(tracks[row]):
            return nothing

        return album_key, row, max(0, position_ms), list(tracks)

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

# ------------------------------------------------------------ Playback --
    def set_sleep_timer(self, option):
        # option is None ("Off"), an int number of minutes, or the string
        # "track_end" ("End of current track") - see the Options > Sleep
        # Timer submenu above.
        self._sleep_timer.stop()
        self._stop_sleep_countdown()
        self._sleep_at_track_end = False
        if option is None:
            self.status_label.setText("Sleep timer turned off")
        elif option == "track_end":
            self._sleep_at_track_end = True
            self.status_label.setText("Playback will pause at the end of this track")
            self.sleep_timer_btn.setText("\U0001F319 End of song")
            self.sleep_timer_btn.setVisible(True)
        else:
            self._sleep_timer.start(option * 60 * 1000)
            self._sleep_deadline = time.monotonic() + option * 60
            self._sleep_tick.start()
            self._on_sleep_tick()
            self.sleep_timer_btn.setVisible(True)
            self.status_label.setText(f"Sleep timer set for {option} minutes")
        self.status_label.setVisible(True)

    SLEEP_FADE_SECONDS = 30  # music fades out over the timer's last 30 seconds

    def _on_sleep_tick(self):
        remaining = max(0, int(round(self._sleep_deadline - time.monotonic())))
        self.sleep_timer_btn.setText(f"\U0001F319 {remaining // 60}:{remaining % 60:02d}")
        factor = min(1.0, remaining / self.SLEEP_FADE_SECONDS)
        if factor < 1.0 and self.is_playing:
            self._apply_sleep_fade(factor)

    def _apply_sleep_fade(self, factor: float):
        # Lowers the actual output (not the volume slider) so the slider
        # still shows your normal level and it can be put back afterwards.
        self._sleep_fade_factor = factor
        level = self.volume_slider.value() / 100.0 * factor
        self.audio_output.setVolume(level)
        device = self.chromecast_device
        if device is not None and int(factor * self.SLEEP_FADE_SECONDS) % 2 == 0:
            self._cast_last_volume_set_ts = time.monotonic()  # don't copy this back onto the slider
            self._run_cast_call("sleep fade", lambda: device.set_volume(level))

    def _stop_sleep_countdown(self):
        self._sleep_tick.stop()
        if hasattr(self, "sleep_timer_btn"):
            self.sleep_timer_btn.setVisible(False)
        if self._sleep_fade_factor < 1.0:
            # Put the volume back to where the slider says.
            self._sleep_fade_factor = 1.0
            level = self.volume_slider.value() / 100.0
            self.audio_output.setVolume(level)
            device = self.chromecast_device
            if device is not None:
                # A moment later, so the speaker has paused first - otherwise
                # it can blast back to full volume for a second.
                def _restore_speaker(d=device, lvl=level):
                    if self.chromecast_device is d:
                        self._cast_last_volume_set_ts = time.monotonic()
                        self._run_cast_call("sleep fade restore", lambda: d.set_volume(lvl))
                QTimer.singleShot(1500, _restore_speaker)

    def _cancel_sleep_timer_from_button(self):
        self._reset_sleep_timer_menu_to_off()
        self.set_sleep_timer(None)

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
        self._stop_sleep_countdown()  # after pausing, so the volume comes back silently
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
        # Fires ~20 times a second while playing. The on-screen parts are
        # skipped while the window is hidden (see _refresh_timeline_ui and
        # window_is_hidden) - the listening-time/play-log/scrobble work
        # below must keep running either way.
        if not self.window_is_hidden():
            self._refresh_timeline_ui(position)
        # Accumulation first - _maybe_log_play now checks
        # _current_track_elapsed_listened_ms, which this tick is what
        # actually updates.
        self._accumulate_listening_time(position)
        self._maybe_log_play()
        self._maybe_scrobble()

    def _refresh_timeline_ui(self, position: int, force: bool = False):
        # Moving the slider repaints the whole player bar (its background
        # is see-through, so everything behind and beside it is redrawn
        # too), so it's only moved when its handle would land on a
        # different pixel - on a wide window a 4-minute song moves the
        # handle one pixel every ~140ms, not every 50ms tick. Looks
        # identical, roughly a third of the redraws. setText already
        # ignores an unchanged string (the label only changes once a
        # second).
        slider = self.timeline_slider
        if not self.user_is_dragging_slider:
            span = max(1, slider.width())
            low, high = slider.minimum(), slider.maximum()
            if force or high <= low or (
                    QStyle.sliderPositionFromValue(low, high, position, span)
                    != QStyle.sliderPositionFromValue(low, high, slider.value(), span)):
                slider.setValue(position)
        self.time_elapsed_lbl.setText(format_time(position))
        # Seek bar/time label always reflect true local position; only the
        # lyric view gets the Chromecast delay compensation applied.
        self.sync_lyrics_scroll(self._lyric_sync_position(position))

    def window_is_hidden(self) -> bool:
        # True while nobody can see the window: minimized, hidden, or (on
        # Wayland, where Qt often can't tell it's minimized) not exposed -
        # KDE/GNOME also report this for a window on another virtual
        # desktop. Drawing work is skipped then; the music keeps playing.
        if not self.isVisible() or self.isMinimized():
            return True
        handle = self.windowHandle()
        return handle is not None and not handle.isExposed()

    def _on_window_unhidden(self):
        # Catch the on-screen parts up the moment the window is seen again
        # - otherwise a song that was paused (or changed) while hidden
        # would show a stale timeline until the next position tick, which
        # never comes while paused.
        if self.window_is_hidden():
            return
        self._refresh_timeline_ui(self.player.position(), force=True)
        if self.artist_filter_name and self.artist_detail_stats_card.isVisible():
            self.artist_detail_time_value.set_duration_ms(
                self._artist_live_listening_baseline_ms + self._artist_live_listening_delta_ms, animate=False)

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
        if self.window_is_hidden():
            return  # counted above; shown when the window comes back (_on_window_unhidden)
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
        # During a sleep-timer fade the actual output stays faded down.
        fade = self._sleep_fade_factor
        self.audio_output.setVolume(value / 100.0 * fade)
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
            self._pending_cast_volume = value / 100.0 * fade
            if getattr(self, "_cast_volume_timer", None) is None:
                self._cast_volume_timer = QTimer(self)
                self._cast_volume_timer.setSingleShot(True)
                self._cast_volume_timer.timeout.connect(self._send_pending_cast_volume)
            self._cast_volume_timer.start(80)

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
