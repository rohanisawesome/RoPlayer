"""Chromecast casting, including the small HTTP server that feeds the speaker."""
import mimetypes
import os
import pychromecast
import secrets
import socket
import sys
import threading
import time
import http.server
import ipaddress
import urllib.error
import urllib.parse
import urllib.request
from PyQt6.QtCore import QPoint, QTimer
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QMessageBox
from pychromecast.controllers.media import MediaController
from roplayer_app.common import format_time, read_track_tags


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


class CastMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.




# ==================== CHROMECAST METHODS START HERE ====================
    def show_chromecast_menu(self):
        if self.chromecast_device:
            reply = QMessageBox.question(self, "Chromecast",
                                       f"Connected to {self.chromecast_device.name}.\nDisconnect?",
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply == QMessageBox.StandardButton.Yes:
                self.settings.remove("last_cast_device")  # you chose to stop - don't reconnect next time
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

    def _auto_reconnect_chromecast(self):
        name = self.settings.value("last_cast_device", "")
        if not name or self.chromecast_device or self.chromecast_browser:
            return
        print(f"[Chromecast] Looking for last speaker: {name}")  # Debug

        def find():
            # Background thread: only network work and a signal here.
            try:
                casts, browser = pychromecast.get_listed_chromecasts(friendly_names=[name], discovery_timeout=8)
            except Exception as e:
                print(f"[Chromecast] Reconnect lookup failed: {e}")  # Debug
                return
            if casts:
                self.chromecast_reconnect_found.emit(casts[0], browser)
            else:
                print(f"[Chromecast] {name} not found - not reconnecting")  # Debug
                try:
                    pychromecast.discovery.stop_discovery(browser)
                except Exception:
                    pass

        threading.Thread(target=find, name="cast-reconnect", daemon=True).start()

    def _handle_chromecast_reconnect_found(self, cast, browser):
        if self.chromecast_device or self.chromecast_browser:
            # You connected to something yourself in the meantime.
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:
                pass
            return
        self.chromecast_browser = browser  # kept alive for the connection, like a manual scan
        self.connect_to_chromecast(cast, auto=True)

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

    def connect_to_chromecast(self, cast, auto: bool = False):
        # auto=True: the quiet reconnect at launch - it must not disturb a
        # speaker that's busy, or change its volume / load a song while
        # nothing is playing here.
        self._cast_connect_auto = auto
        if not auto:
            self.status_label.setText(f"Connecting to {cast.name}...")
            self.status_label.setVisible(True)

        def connect():
            # cast.wait() blocks doing network I/O to resolve/handshake with
            # the device - this must not run on the GUI thread or the whole
            # window freezes (and, if it also raises, can hard-crash Qt).
            try:
                cast.wait()
                if auto and not cast.is_idle:
                    # Someone's using the speaker (e.g. Spotify from a phone) - leave it be.
                    try:
                        cast.disconnect(timeout=0)
                    except Exception:
                        pass
                    self.chromecast_connect_failed.emit(f"{cast.name} is busy - not reconnecting")
                    return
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
        self.show_toast(f"Connected to {cast.name}")
        print(f"[Chromecast] Successfully connected to: {cast.name}")  # Debug
        # Remembered so the next launch reconnects by itself (see
        # _auto_reconnect_chromecast); forgotten if you disconnect.
        self.settings.setValue("last_cast_device", cast.name)

        # Avoid playing through both the laptop and the cast device at once.
        self.audio_output.setMuted(True)

        auto = getattr(self, "_cast_connect_auto", False)
        self._cast_connect_auto = False
        if auto and not self.is_playing:
            # Reconnected by itself at launch with nothing playing: don't
            # touch the speaker until you press Play (the speaker's own
            # volume shows on the slider via its status updates).
            self.status_label.setText(f"✅ Connected to {cast.name} (play a song to cast)")
            self.chromecast_lyric_delay_ms = 0
            self._chromecast_delay_timer.start()
            return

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
        if getattr(self, "_cast_connect_auto", False) and self.chromecast_browser:
            # The launch-time reconnect gave up - stop its discovery too.
            try:
                pychromecast.discovery.stop_discovery(self.chromecast_browser)
            except Exception:
                pass
            self.chromecast_browser = None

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
        if self._sleep_fade_factor < 1.0:
            return  # that's the sleep timer fading the speaker - not a real volume change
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
            bound_ip = self.local_http_server.server_address[0]
            if bound_ip == "0.0.0.0" or bound_ip == self._get_lan_ip():
                return
            # This computer's address changed (Wi-Fi reconnect, VPN on/off...)
            # since the server started - song URLs use the new one, so move
            # the server there too.
            print(f"[Chromecast] Network address changed from {bound_ip} - restarting media server")  # Debug
            self._stop_local_http_server()
        player_self = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            # Only serves songs from the cast queue (current, next, previous
            # and the last ~30 queued), each via an unguessable per-song
            # token in the URL (see cast_current_track). This server listens on the whole LAN,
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

            def _client_allowed(self) -> bool:
                # Speakers are on your home network: refuse anything coming
                # from a public internet address. (Not limited to the one
                # speaker's IP - speaker groups fetch from several devices.)
                try:
                    client = ipaddress.ip_address(self.client_address[0])
                except ValueError:
                    return False
                if getattr(client, "ipv4_mapped", None):
                    client = client.ipv4_mapped
                return client.is_private or client.is_link_local or client.is_loopback

            def do_HEAD(self):
                if not self._client_allowed():
                    self.send_error(403, "Forbidden")
                    return
                self._serve(send_body=False)

            def do_GET(self):
                if not self._client_allowed():
                    self.send_error(403, "Forbidden")
                    return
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
            # Listen only on the network address that faces the speaker
            # (your Wi-Fi/LAN), not on every network this computer is on
            # (VPN, Docker...). Falls back to all of them if that fails.
            bind_ip = self._get_lan_ip()
            if bind_ip.startswith("127."):
                bind_ip = "0.0.0.0"
            self.local_http_server = None
            for host, port in ((bind_ip, self.local_server_port), (bind_ip, 0),
                               ("0.0.0.0", self.local_server_port), ("0.0.0.0", 0)):
                try:
                    self.local_http_server = _QuietThreadingHTTPServer((host, port), Handler)
                    break
                except OSError as e:
                    # Port taken (another RoPlayer, some other app) or the
                    # address isn't usable - try the next option. The speaker
                    # is told the port in every song URL, so any port works.
                    print(f"[Chromecast] Can't listen on {host}:{port} ({e}) - trying another")  # Debug
            if self.local_http_server is None:
                raise OSError("no address/port available for the media server")
            self.local_server_port = self.local_http_server.server_address[1]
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

    def _send_pending_cast_volume(self):
        device = self.chromecast_device
        if device is None:
            return
        level = self._pending_cast_volume
        self._cast_last_volume_set_ts = time.monotonic()
        self._run_cast_call("set_volume", lambda: device.set_volume(level))

    def _queue_chromecast_seek(self, position_ms: int):
        # Seeks from the desktop media widget / headset buttons used to
        # only move local (muted) playback, leaving the speaker playing
        # from the old spot - same debounced path the seek bar uses.
        if self.chromecast_device and self.cast_media_controller and self._cast_loaded_path is not None:
            self._pending_cast_seek_ms = position_ms
            self._chromecast_seek_debounce_timer.start(250)
