#!/usr/bin/env python3
"""RoPlayer entry point - the app itself lives in the roplayer_app/ package."""
import os
import sys
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication
from roplayer_app.main_window import AdaptiveMusicPlayer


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
