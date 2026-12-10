"""The Settings window."""
import time
import webbrowser
from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QSize,
    Qt,
    pyqtProperty,
)
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from typing import Optional
from roplayer_app.common import APP_REPO_URL, APP_VERSION
from roplayer_app.widgets import ControlledScrollArea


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
            /* Labels sit on cards/panels - never paint their own box. */
            QLabel {{ color: #FFFFFF; background: transparent; border: none; }}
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
        icon_lbl.setStyleSheet("font-size: 13px; color: rgba(255,255,255,0.7);")
        text_lbl = QLabel(text, row)
        text_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: rgba(255,255,255,0.85);")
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
        title_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        desc_lbl = QLabel(
            "Shows a \U0001F525 next to whichever album is each artist's most-listened-to "
            "on Last.fm, in the Artist view.", card
        )
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.5);")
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
            empty_lbl.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.6);")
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
        favorites_title.setStyleSheet("font-size: 13px; font-weight: 700;")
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
        value_lbl.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {self._ACCENT};")
        label_lbl = QLabel(label.upper(), card)
        label_lbl.setWordWrap(True)
        label_lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: rgba(255,255,255,0.45);")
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
        caption_lbl.setStyleSheet("font-size: 10px; font-weight: 800; color: rgba(255,255,255,0.4);")
        count_lbl = QLabel(f"{count}\u00d7 played", container)
        count_lbl.setStyleSheet(f"font-size: 10px; font-weight: 800; color: {self._ACCENT};")
        caption_row.addWidget(caption_lbl)
        caption_row.addStretch(1)
        caption_row.addWidget(count_lbl)
        col.addLayout(caption_row)

        text_lbl = QLabel(text, container)
        text_lbl.setWordWrap(True)
        text_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #FFFFFF;")
        col.addWidget(text_lbl)
        return col

    def _build_leaderboard_card(self, heading: str, entries: list) -> QWidget:
        # entries: [(main_text, sub_text_or_None, count), ...], already
        # ranked and capped at 5 by get_fun_stats - this just lays out
        # whatever it's handed, numbered from 1.
        card, card_layout = self._build_card_container()
        title_lbl = QLabel(heading, card)
        title_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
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
        rank_lbl.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {rank_color};")
        row.addWidget(rank_lbl, alignment=Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        main_lbl = QLabel(main_text, container)
        main_lbl.setWordWrap(True)
        main_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #FFFFFF;")
        text_col.addWidget(main_lbl)
        if sub_text:
            sub_lbl = QLabel(sub_text, container)
            sub_lbl.setWordWrap(True)
            sub_lbl.setStyleSheet("font-size: 10px; color: rgba(255,255,255,0.45);")
            text_col.addWidget(sub_lbl)
        row.addLayout(text_col, stretch=1)

        count_lbl = QLabel(f"{count}\u00d7", container)
        count_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: rgba(255,255,255,0.55);")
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
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 800;")
        version_lbl = QLabel(f"v{APP_VERSION}", card)
        version_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45);")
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
            icon_lbl.setStyleSheet("border-radius: 20px;")
            top_row.addWidget(icon_lbl)
        card_layout.addLayout(top_row)

        divider = QFrame(card)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"background-color: {self._ACCENT}; border: none; max-height: 1px;")
        card_layout.addWidget(divider)

        # Current year only, not a range starting from some guessed launch
        # date this dialog has no way to actually know.
        copyright_lbl = QLabel(f"Copyright \u00a9 {time.strftime('%Y')} Rohan", card)
        copyright_lbl.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.75);")
        card_layout.addWidget(copyright_lbl)

        disclaimer_lbl = QLabel("This program comes with absolutely no warranty.", card)
        disclaimer_lbl.setWordWrap(True)
        disclaimer_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45);")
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
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 800;")
        card_layout.addWidget(title_lbl)

        subtitle_lbl = QLabel("People and project links.", card)
        subtitle_lbl.setStyleSheet("font-size: 11px; color: rgba(255,255,255,0.45);")
        card_layout.addWidget(subtitle_lbl)

        divider = QFrame(card)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"background-color: {self._ACCENT}; border: none; max-height: 1px;")
        card_layout.addWidget(divider)

        created_row = QHBoxLayout()
        created_label = QLabel("Created by", card)
        created_label.setStyleSheet("font-size: 12px; color: rgba(255,255,255,0.55);")
        created_value = QLabel("Rohan", card)
        created_value.setStyleSheet("font-size: 12px; font-weight: 700; color: #FFFFFF;")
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
