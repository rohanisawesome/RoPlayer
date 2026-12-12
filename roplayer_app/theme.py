"""Dynamic theming (colors from cover art) and pixmap/cover helpers."""
from PyQt6.QtCore import (
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    Qt,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from typing import Optional
from roplayer_app.common import ARTIST_DETAIL_PHOTO_SIZE, COVER_SIZE, UI_FONT_FAMILIES, decode_image


class ThemeMixin:
    # Part of AdaptiveMusicPlayer (see main_window.py) - split out by
    # feature. `self` is always the main window.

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
        # Skipped whenever the window isn't visible (not shown yet -
        # grabbing it would just capture blank/garbage pixels - or
        # minimized/hidden) and while a fade's
        # already mid-flight (a rapid track skip, or clicking around
        # quickly) rather than stacking one snapshot on top of another
        # mid-transition.
        if self.window_is_hidden():
            return  # nobody would see it - and grab() is a full-window redraw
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

        # Only these few things use the song's colors. They're set on just
        # those widgets (and the background is painted by paintEvent), so
        # the big stylesheet below never changes and is applied only once -
        # re-applying it restyled every widget in the window on each song.
        self._theme_bg_color = QColor(bg_hex)
        self.update()
        self.logo_mark.setStyleSheet(f"QLabel#LogoMark {{ background-color: {accent}; }}")
        self.scan_progress_bar.setStyleSheet(
            f"QProgressBar#LibraryScanProgress::chunk {{ background-color: {accent}; }}")
        self.timeline_slider.setStyleSheet(
            "QSlider#TimelineSlider::sub-page:horizontal { background: qlineargradient("
            f"x1:0, y1:0, x2:1, y2:0, stop:0 {accent}, stop:1 #FFFFFF); }}")
        if getattr(self, "_static_theme_applied", False):
            return
        self._static_theme_applied = True

        self.setStyleSheet(f"""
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
                background: transparent;
                border: none;
            }}
            QPushButton#ArtistPlayButton {{
                background-color: #FFFFFF;
                color: #111111;
                border: none;
                border-radius: 14px;
                padding: 6px 16px;
                font-weight: 800;
                font-size: 12px;
            }}
            QPushButton#ArtistPlayButton:hover {{
                background-color: rgba(255,255,255,0.85);
            }}
            QPushButton#ArtistShuffleButton {{
                background-color: rgba(255,255,255,0.12);
                color: #FFFFFF;
                border: 1px solid rgba(255,255,255,0.18);
                border-radius: 14px;
                padding: 6px 14px;
                font-weight: 700;
                font-size: 12px;
            }}
            QPushButton#ArtistShuffleButton:hover {{
                background-color: rgba(255,255,255,0.2);
            }}
            QPushButton#ArtistBioToggle {{
                background: transparent;
                border: none;
                padding: 0px;
                font-weight: 700;
                font-size: 12px;
                color: rgba(255,255,255,0.9);
                text-decoration: underline;
            }}
            QPushButton#ArtistBioToggle:hover {{
                color: #FFFFFF;
            }}
            QLabel#ArtistTagChip {{
                background-color: rgba(255,255,255,0.12);
                border: 1px solid rgba(255,255,255,0.14);
                border-radius: 10px;
                padding: 2px 9px;
                font-weight: 600;
                font-size: 11px;
                color: rgba(255,255,255,0.85);
            }}
            QLabel#ArtistYourStatsRank {{
                font-weight: 800; font-size: 11px; color: rgba(255,255,255,0.85);
            }}
            QLabel#ArtistMissingAlbums {{
                font-weight: 500; font-size: 12px; color: rgba(255,255,255,0.5);
                padding: 10px 2px 0px 2px;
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
            QListWidget#PlaylistDetailList::item:selected {{ background-color: rgba(255, 255, 255, 0.09); border-radius: 8px; }}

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
            image = decode_image(cover_bytes, fill_px=size)
            if not image.isNull():
                square = QPixmap.fromImage(image).scaled(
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
