"""Album/artist/playlist cards and the track row widgets."""
import math
from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from typing import Optional
from roplayer_app.common import CARD_SIZE, COVER_SIZE, UI_FONT_FAMILIES
from roplayer_app.widgets import ElidingLabel, NowPlayingListWidget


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
        # Remembered so an artist photo can grow a little on hover and
        # shrink back to exactly here (see _apply_hover_zoom).
        self._cover_base_rect = QRect(cover_rect)
        self._zoom = 0.0
        self._zoom_anim = None
        # Artist cards only: a softly breathing ring around the photo
        # while one of this artist's songs is playing (see set_now_playing).
        self._ring_phase = 0.0
        self._ring_anim = None
        self._fade_anim = None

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
        if self.mode == "artist":
            if is_playing:
                if self._ring_anim is None:
                    self._ring_anim = QVariantAnimation(self)
                    self._ring_anim.setStartValue(0.0)
                    self._ring_anim.setEndValue(1.0)
                    self._ring_anim.setDuration(1800)
                    self._ring_anim.setLoopCount(-1)
                    self._ring_anim.valueChanged.connect(self._on_ring_tick)
                self._ring_anim.start()
            elif self._ring_anim is not None:
                self._ring_anim.stop()
        self.update()

    def _on_ring_tick(self, value):
        self._ring_phase = float(value)
        # Only the ring's own area needs repainting, not the whole card.
        self.update(self.cover_label.geometry().adjusted(-10, -10, 10, 10))

    def hideEvent(self, event):
        # No point animating a ring nobody can see (another tab is open).
        if self._ring_anim is not None:
            self._ring_anim.pause()
        super().hideEvent(event)

    def showEvent(self, event):
        if self._ring_anim is not None and self._now_playing:
            if self._ring_anim.state() == QVariantAnimation.State.Paused:
                self._ring_anim.resume()
            elif self._ring_anim.state() == QVariantAnimation.State.Stopped:
                self._ring_anim.start()
        super().showEvent(event)

    def set_cover_pixmap(self, pixmap: QPixmap, animate: bool = False):
        # Swaps the picture, optionally fading the new one in - used when a
        # real artist photo finishes downloading, so it appears smoothly
        # instead of popping in over the placeholder letter.
        self.cover_label.setPixmap(pixmap)
        if not animate:
            return
        effect = QGraphicsOpacityEffect(self.cover_label)
        self.cover_label.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(420)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        # Drop the effect when done - an idle opacity effect still costs
        # an extra offscreen render on every repaint.
        anim.finished.connect(lambda: self.cover_label.setGraphicsEffect(None))
        anim.start()
        self._fade_anim = anim

    def _animate_hover_zoom(self, target: float):
        if self.mode != "artist":
            return
        if self._zoom_anim is not None:
            self._zoom_anim.stop()
        anim = QVariantAnimation(self)
        anim.setStartValue(self._zoom)
        anim.setEndValue(target)
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._apply_hover_zoom)
        anim.start()
        self._zoom_anim = anim

    def _apply_hover_zoom(self, value):
        self._zoom = float(value)
        base = self._cover_base_rect
        grow = round(base.width() * 0.06 * self._zoom / 2)
        self.cover_label.setGeometry(base.adjusted(-grow, -grow, grow, grow))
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
        if self.mode == "artist":
            if self._now_playing:
                # A circle hugging the round photo, breathing slowly,
                # instead of the album cards' rounded-box outline.
                glow = 0.5 - 0.5 * math.cos(2 * math.pi * self._ring_phase)
                ring = QRectF(self.cover_label.geometry()).adjusted(-3.5, -3.5, 3.5, 3.5)
                # The accent comes from the playing song's cover, which can
                # be almost black - lift it so the ring always shows.
                ring_color = QColor(self._accent)
                hue, sat, light, _alpha = ring_color.getHsl()
                if light < 170:
                    ring_color.setHsl(hue, sat, 170)
                halo = QColor(ring_color)
                halo.setAlpha(int(35 + 70 * glow))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(halo, 3 + 4 * glow))
                spread = 1.5 + 2.5 * glow
                painter.drawEllipse(ring.adjusted(-spread, -spread, spread, spread))
                painter.setPen(QPen(ring_color, 2.5))
                painter.drawEllipse(ring)
            painter.end()
            return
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
        self._animate_hover_zoom(1.0)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._animate_hover_zoom(0.0)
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


class SimilarArtistBubble(QWidget):
    # One small round photo + name in an artist page's "Fans also like"
    # row. Artists you own are bright and open their page on click;
    # artists you don't are dimmed and just say so on hover.
    clicked = pyqtSignal()
    PHOTO = 72

    def __init__(self, pixmap: QPixmap, name: str, owned: bool, parent=None):
        super().__init__(parent)
        self.name = name
        self.owned = owned
        self._hovered = False
        self.setFixedSize(self.PHOTO + 24, self.PHOTO + 40)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(5)
        self.photo_label = QLabel(self)
        self.photo_label.setFixedSize(self.PHOTO, self.PHOTO)
        self.photo_label.setScaledContents(True)
        self.photo_label.setPixmap(pixmap)
        self.photo_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.photo_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        name_label = QLabel(self)
        font = QFont(UI_FONT_FAMILIES)
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold if owned else QFont.Weight.Normal)
        name_label.setFont(font)
        name_label.setStyleSheet(
            f"color: {'rgba(255,255,255,0.92)' if owned else 'rgba(255,255,255,0.45)'}; background: transparent;"
        )
        name_label.setText(name_label.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, self.width() - 8))
        name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(name_label)
        if owned:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"{name} — in your library")
        else:
            effect = QGraphicsOpacityEffect(self.photo_label)
            effect.setOpacity(0.4)
            self.photo_label.setGraphicsEffect(effect)
            self.setToolTip(f"{name} — not in your library")

    def set_photo(self, pixmap: QPixmap):
        self.photo_label.setPixmap(pixmap)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        if self._hovered and self.owned:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 22))
            painter.drawRoundedRect(self.rect(), 10, 10)
            painter.end()
        super().paintEvent(event)

    def mousePressEvent(self, event):
        if self.owned and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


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


class PlaylistDetailListWidget(NowPlayingListWidget):
    # The Playlist Tracks view's track list: the same gliding now-playing
    # highlight as NowPlayingListWidget, but its rows are full
    # PlaylistTrackRowWidget widgets, which draw their own "playing" look.
    HIGHLIGHT_ALPHA = 22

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
