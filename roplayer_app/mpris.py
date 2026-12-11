"""MPRIS2 over D-Bus: media keys and desktop 'now playing' integration."""
import hashlib
import os
import threading
from PyQt6.QtCore import (
    QObject,
    QStandardPaths,
    QTimer,
    QUrl,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QImage
from typing import Optional
from roplayer_app.common import APP_NAME, HAS_DBUS_PYTHON, decode_image

try:
    import dbus
    import dbus.service
    import dbus.mainloop.glib
    from gi.repository import GLib
    HAS_DBUS_PYTHON = True
except ImportError:
    HAS_DBUS_PYTHON = False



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


class MprisMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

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
                    image = decode_image(cover_bytes, fill_px=self._MPRIS_ART_MAX_DIMENSION)
                    if image.isNull():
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

    def _mpris_clear(self):
        # Nothing loaded anymore - clear the desktop widget's title/art too.
        if not HAS_DBUS_PYTHON or self._mpris_service is None:
            return
        self._mpris_notify({"PlaybackStatus": "Stopped", "Metadata": dbus.Dictionary({}, signature="sv")})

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
