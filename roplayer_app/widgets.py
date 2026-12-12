"""Reusable custom Qt widgets (lists, labels, sliders, buttons, title bar)."""
from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QTimer,
    QVariantAnimation,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QProxyStyle,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QStyle,
    QWidget,
)
from typing import Optional
from roplayer_app.common import HOME_GRID_SIZE, UI_FONT_FAMILIES


class ToastLabel(QLabel):
    # A small rounded message that pops up just above the player bar and
    # fades away by itself after a few seconds ("Added to queue", errors...).
    # Clicks pass straight through it, so it never gets in the way.
    SHOW_MS = 3500
    FADE_MS = 220
    MAX_WIDTH = 520

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setStyleSheet(
            "QLabel#Toast { background-color: rgba(22, 24, 30, 0.95); color: #FFFFFF;"
            " border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 10px;"
            " padding: 9px 18px; font-size: 13px; font-weight: 600; }"
        )
        self.bottom_widget: Optional[QWidget] = None  # sits just above this, if set
        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)
        self._fade = QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade.setDuration(self.FADE_MS)
        self._fade.finished.connect(self._on_fade_finished)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(lambda: self._fade_to(0.0))
        self.hide()
        parent.installEventFilter(self)

    def show_message(self, text: str, duration_ms: Optional[int] = None):
        text = (text or "").strip()
        if not text:
            return
        self.setText(text)
        # Size to the text on one line (only wrapping if it's really long);
        # a word-wrapped QLabel's own adjustSize() picks a cramped width.
        self.ensurePolished()
        one_line = self.fontMetrics().horizontalAdvance(text) + 2 * 18 + 4
        self.setFixedWidth(min(self.MAX_WIDTH, one_line))
        self.setFixedHeight(self.heightForWidth(self.width()))
        self._reposition()
        self.show()
        self.raise_()
        self._fade_to(1.0)
        self._hide_timer.start(duration_ms or self.SHOW_MS)

    def _fade_to(self, target: float):
        self._fade.stop()
        self._fade.setStartValue(self._opacity.opacity())
        self._fade.setEndValue(target)
        self._fade.start()

    def _on_fade_finished(self):
        if self._opacity.opacity() <= 0.01:
            self.hide()

    def _reposition(self):
        parent = self.parentWidget()
        if parent is None:
            return
        bottom = parent.height() - 24
        if self.bottom_widget is not None and self.bottom_widget.isVisible():
            bottom = self.bottom_widget.mapTo(parent, QPoint(0, 0)).y() - 14
        self.move((parent.width() - self.width()) // 2, max(0, bottom - self.height()))

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
            self._reposition()
        return False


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
    HIGHLIGHT_ALPHA = 36  # opacity of the now-playing pill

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

    def _set_row_playing(self, row: int, is_bold: bool):
        # Marks a row as the playing one while the highlight passes over it.
        # Here that's bolding the plain-text item; PlaylistDetailListWidget
        # overrides it for its widget rows.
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
                self._set_row_playing(r, r == current_row)

        def _on_finished():
            # Safety net so every swept row lands on its exact final
            # state even if a rounding quirk left one slightly off after
            # the last tweened frame.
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
                # Outside of an active transition, always draw from the
                # item's real current position (so scrolling the list keeps
                # the highlight glued to the right row) - only use the
                # animated value while actually sliding between rows.
                y = self._highlight_y if is_animating else row_rect.y()

                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, self.HIGHLIGHT_ALPHA))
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

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            window_handle = self.window().windowHandle()
            if window_handle is not None:
                window_handle.startSystemMove()
        super().mousePressEvent(event)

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
        self._queued_idx: Optional[int] = None  # a switch asked for mid-fade - done right after it
        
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
            return self._queued_idx if self._queued_idx is not None else self._new_idx
        return super().currentIndex()

    def setCurrentIndex(self, index: int):
        if self._is_animating:
            # Mid-fade (e.g. two quick tab clicks): remember the latest
            # request and go there once this fade finishes, rather than
            # silently ignoring it.
            self._queued_idx = None if index == self._new_idx else index
            return
        if self.currentIndex() == index:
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

        queued, self._queued_idx = self._queued_idx, None
        if queued is not None and queued != super().currentIndex():
            self.setCurrentIndex(queued)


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


class ArtistHeroBanner(QWidget):
    # The big header box at the top of an artist page. Paints a blurred,
    # darkened, zoomed-in copy of the artist's photo behind everything
    # (set_backdrop) - or a plain two-color gradient when there's no real
    # photo yet (set_gradient). Painted by hand, not through a stylesheet
    # background, since a stylesheet can't blur or scale an image.
    RADIUS = 16
    resized = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._blur_source = None  # small, pre-blurred QImage
        self._scaled_cache = None  # (size, QPixmap) - rescaled only on resize
        self._colors = (QColor(40, 40, 48), QColor(28, 28, 34))

    def set_backdrop(self, image):
        # image: a QImage of the artist photo, or None. Blurred here once:
        # shrinking it to a tiny size and letting the smooth upscale in
        # paintEvent stretch it back out is a cheap, good-looking blur.
        if image is None or image.isNull():
            self._blur_source = None
        else:
            tiny = image.scaled(
                28, 28, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            # Twice through a small size softens the leftover blockiness.
            self._blur_source = tiny.scaled(
                12, 12, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            ).scaled(
                56, 56, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
        self._scaled_cache = None
        self.update()

    def set_gradient(self, edge: QColor, base: QColor):
        self._colors = (edge, base)
        self._blur_source = None
        self._scaled_cache = None
        self.update()

    def resizeEvent(self, event):
        self._scaled_cache = None
        super().resizeEvent(event)
        self.resized.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        painter.setClipPath(path)

        if self._blur_source is not None:
            size = self.size()
            if self._scaled_cache is None or self._scaled_cache[0] != size:
                scaled = QPixmap.fromImage(self._blur_source).scaled(
                    size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._scaled_cache = (size, scaled)
            pixmap = self._scaled_cache[1]
            # Centered crop
            x = (pixmap.width() - self.width()) // 2
            y = (pixmap.height() - self.height()) // 2
            painter.drawPixmap(0, 0, pixmap, x, y, self.width(), self.height())
            # Dark wash so white text stays readable on any photo - a bit
            # darker on the left, where the name and bio sit.
            wash = QLinearGradient(0, 0, self.width(), 0)
            wash.setColorAt(0.0, QColor(0, 0, 0, 150))
            wash.setColorAt(1.0, QColor(0, 0, 0, 95))
            painter.fillRect(self.rect(), wash)
        else:
            grad = QLinearGradient(0, 0, self.width(), self.height() * 0.6)
            grad.setColorAt(0.0, self._colors[0])
            grad.setColorAt(1.0, self._colors[1])
            painter.fillRect(self.rect(), grad)

        painter.setClipping(False)
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()


class MonthlyBarsWidget(QWidget):
    # A tiny 12-bar chart: your plays of one artist per month, oldest on
    # the left. Hover a bar to see the month and count.
    def __init__(self, parent=None):
        super().__init__(parent)
        self._values = [0] * 12
        self._labels = [""] * 12
        self._accent = QColor(255, 255, 255, 200)
        self._hover = -1
        self.setMouseTracking(True)
        self.setFixedHeight(46)

    def set_data(self, values: list, labels: list):
        self._values = list(values) or [0] * 12
        self._labels = list(labels) or [""] * len(self._values)
        self.update()

    def set_accent(self, color: QColor):
        self._accent = QColor(color)
        self.update()

    def _bar_at(self, x: float) -> int:
        n = len(self._values)
        if n == 0 or self.width() <= 0:
            return -1
        i = int(x / (self.width() / n))
        return i if 0 <= i < n else -1

    def mouseMoveEvent(self, event):
        i = self._bar_at(event.position().x())
        if i != self._hover:
            self._hover = i
            if i >= 0:
                count = self._values[i]
                self.setToolTip(f"{self._labels[i]}: {count} play{'s' if count != 1 else ''}")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        n = len(self._values)
        if n == 0:
            return
        top_value = max(self._values) or 1
        slot = self.width() / n
        bar_w = max(3.0, slot * 0.62)
        chart_h = self.height() - 2
        for i, v in enumerate(self._values):
            h = max(2.0, chart_h * (v / top_value)) if v else 2.0
            x = i * slot + (slot - bar_w) / 2
            color = QColor(self._accent)
            if not v:
                color = QColor(255, 255, 255, 28)
            elif i != self._hover:
                color.setAlpha(170 if i == n - 1 else 120)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, self.height() - h, bar_w, h), 1.5, 1.5)
        painter.end()


class LetterJumpBar(QWidget):
    # A thin column of letters down the side of the Artists grid -
    # clicking one jumps to the first artist starting with it. Letters
    # with nobody behind them are dimmed and do nothing.
    letterClicked = pyqtSignal(str)
    LETTERS = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._available = set()
        self._hover = -1
        self.setMouseTracking(True)
        self.setFixedWidth(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_available(self, letters: set):
        self._available = set(letters)
        self.update()

    def _row_height(self) -> float:
        return self.height() / len(self.LETTERS)

    def _index_at(self, y: float) -> int:
        i = int(y / max(1.0, self._row_height()))
        return i if 0 <= i < len(self.LETTERS) else -1

    def mouseMoveEvent(self, event):
        i = self._index_at(event.position().y())
        if i != self._hover:
            self._hover = i
            self.update()
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._emit(i)  # drag down the bar to scrub through letters
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._emit(self._index_at(event.position().y()))
        super().mousePressEvent(event)

    def _emit(self, i: int):
        if i >= 0 and self.LETTERS[i] in self._available:
            self.letterClicked.emit(self.LETTERS[i])

    def leaveEvent(self, event):
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont(UI_FONT_FAMILIES)
        row_h = self._row_height()
        font.setPixelSize(max(8, min(12, int(row_h * 0.7))))
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        for i, letter in enumerate(self.LETTERS):
            rect = QRectF(0, i * row_h, self.width(), row_h)
            if letter not in self._available:
                painter.setPen(QColor(255, 255, 255, 45))
            elif i == self._hover:
                painter.setPen(QColor(255, 255, 255, 255))
                painter.setBrush(QColor(255, 255, 255, 30))
                painter.save()
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(rect.adjusted(2, 0, -2, 0), 4, 4)
                painter.restore()
                painter.setPen(QColor(255, 255, 255, 255))
            else:
                painter.setPen(QColor(255, 255, 255, 150))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter)
        painter.end()
