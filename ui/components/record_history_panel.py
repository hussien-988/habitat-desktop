# -*- coding: utf-8 -*-
"""Change history side panel (سجل التغييرات) for buildings, units, persons and claims.

Opens from the end side of the window (left in Arabic, right in English)
over a dimmed screen. One panel serves the four record types; the response
shape is the same for all (docs/AuditTrail_Desktop_Guide.md on the backend
branch feature/audit-trail).

Behaviour:
- timeline grouped by day, one card per user action (same correlationId);
- a card shows who, when and what in short, and opens to old -> new values;
- a person, unit, building or claim named in a card opens its own history
  in the same panel; Back (button, Esc or the mouse back button) returns
  to the previous history with its filters, list and scroll position;
- filters sent to the server: period and "with documents and relations";
- the width follows the window, and text wraps instead of being cut.

Use `open_record_history(anchor_widget, kind, record_id, identifier)` or
`make_history_button(on_click)`.
"""

import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional, Set

from PyQt5.QtCore import (
    QDate, QEasingCurve, QEvent, QLocale, QPoint, QPropertyAnimation, QRect, QSize, Qt, QTimer,
    pyqtProperty,
)
from PyQt5.QtGui import QColor, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import (
    QButtonGroup, QCheckBox, QDateEdit, QFrame, QHBoxLayout, QLabel, QLayout,
    QPushButton, QScrollArea, QShortcut, QSizePolicy, QVBoxLayout, QWidget,
)

from controllers.record_history_controller import (
    ERR_BAD_RANGE, ERR_FORBIDDEN, ERR_NETWORK, ERR_NOT_FOUND, ERR_UNKNOWN,
    ERR_UNSUPPORTED, RecordHistoryController,
)
from services.api_worker import ApiWorker
from services.record_history_format import (
    EMPTY, HistoryCard, HistoryEntry,
    build_entry, card_summary, day_label, entity_name, format_date_time, group_by_day,
    group_cards, line, local_day_bounds_utc, ltr, merge_page, relative_time, rtl,
)
from services.translation_manager import get_layout_direction, is_rtl, tr
from ui.design_system import AnimationTimings, Colors, ScreenScale
from ui.font_utils import FontManager, create_font
from utils.logger import get_logger

logger = get_logger(__name__)

_PERIODS = ("all", "today", "week", "month", "custom")

# Colour lives in words only: the action, the cause, the old and new value.
_ACTION_FG = {
    "create": "#15803D",
    "update": "#1F5FAD",
    "delete": "#B42318",
    "restore": "#9A5B00",
}
_CAUSE_FG = "#6D28D9"
_OLD_FG = "#94A3B8"
_NEW_FG = "#15803D"
_AVATAR_BG = "#E8F1FC"
_AVATAR_FG = "#1F5FAD"
_DIVIDER = "#EEF2F6"

_LONG_TOKEN = re.compile(r"(\S{24,})")
_TEXT = "#1E293B"
_MUTED = "#64748B"
_BORDER = "#E2E8F0"


# ---------------------------------------------------------------- small helpers

def history_icon(size: int = 16, color: str = Colors.PRIMARY_BLUE) -> QIcon:
    """A clock with a counter-clockwise arrow, drawn so it stays sharp at any scale."""
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size * ratio
    pen = QPen(QColor(color), max(1.6, s * 0.09))
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    m = s * 0.14
    rect = QRect(int(m), int(m), int(s - 2 * m), int(s - 2 * m))
    p.drawArc(rect, 110 * 16, 300 * 16)
    c = s / 2
    p.drawLine(int(c), int(c), int(c), int(s * 0.32))
    p.drawLine(int(c), int(c), int(s * 0.66), int(c))
    # arrow head at the open end of the arc
    ax, ay = s * 0.30, s * 0.16
    p.drawLine(int(ax), int(ay), int(ax - s * 0.13), int(ay + s * 0.02))
    p.drawLine(int(ax), int(ay), int(ax + s * 0.01), int(ay + s * 0.14))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return QIcon(pm)


def make_history_button(on_click, parent: QWidget = None, text: str = "") -> QPushButton:
    """Small 'السجل' button for a section header (`text` overrides the label)."""
    btn = QPushButton(text or tr("record_history.button"), parent)
    btn.setIcon(history_icon(ScreenScale.h(14)))
    btn.setIconSize(QSize(ScreenScale.h(14), ScreenScale.h(14)))
    btn.setToolTip(tr("record_history.button_tip"))
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFont(create_font(size=FontManager.SIZE_CAPTION, weight=FontManager.WEIGHT_SEMIBOLD))
    btn.setFixedHeight(ScreenScale.h(28))
    btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    btn.setStyleSheet(f"""
        QPushButton {{
            color: {Colors.PRIMARY_BLUE}; background: #FFFFFF;
            border: 1px solid #CFE0F5; border-radius: 8px;
            padding: 0 {ScreenScale.w(10)}px;
        }}
        QPushButton:hover {{ background: #EBF5FF; border-color: {Colors.PRIMARY_BLUE}; }}
        QPushButton:pressed {{ background: #DCEBFB; }}
    """)
    btn.clicked.connect(lambda _checked=False: on_click())
    return btn


def open_record_history(anchor: QWidget, kind: str, record_id: str, identifier: str = ""):
    """Open the history of one record in the side panel of `anchor`'s window."""
    if not record_id or anchor is None:
        logger.warning(f"record history not opened: kind={kind} id={record_id!r}")
        return None
    win = anchor.window()
    host = getattr(win, "window_frame", None) or win
    panel = getattr(win, "_record_history_panel", None)
    if panel is None or panel.parent() is not host:
        panel = RecordHistoryPanel(host, win)
        win._record_history_panel = panel
    panel.start(kind, str(record_id), identifier or "")
    return panel


def _asset_url(name: str) -> str:
    """Absolute, forward-slash path of an image in assets/images (works in the exe too)."""
    import sys
    from pathlib import Path
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    path = base / "assets" / "images" / name
    return path.as_posix() if path.exists() else ""


def _ident(text: str) -> str:
    """A code stays left-to-right; an Arabic name stays right-to-left inside English text."""
    if text.isascii():
        return ltr(text)
    return text if is_rtl() else rtl(text)


def _soft_wrap(text: str) -> str:
    """Let long unbroken values (file names, codes) wrap instead of widening the panel."""
    return _LONG_TOKEN.sub(lambda m: "\u200b".join(m.group(1)[i:i + 12] for i in range(0, len(m.group(1)), 12)), text)


def _esc(text: str) -> str:
    return html.escape(_soft_wrap(text or ""), quote=False)


def _initials(name: str) -> str:
    letters = []
    for word in (name or "").split()[:2]:
        if word.startswith("ال") and len(word) > 3:
            word = word[2:]
        if word:
            letters.append(word[0])
    return "\u200c".join(letters) or "?"


def _label(text: str = "", size=FontManager.SIZE_BODY, weight=FontManager.WEIGHT_REGULAR,
           color: str = _TEXT, wrap: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setFont(create_font(size=size, weight=weight))
    lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
    lbl.setWordWrap(wrap)
    lbl.setAlignment((Qt.AlignRight if is_rtl() else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter)
    if wrap:
        _let_wrap(lbl)
    return lbl


def _let_wrap(lbl: QLabel):
    """A word-wrapped QLabel asks for a wide minimum; give it a small one so
    it wraps inside the panel instead of pushing the panel wider."""
    lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    lbl.setMinimumWidth(ScreenScale.w(60))


def _dir_mark() -> str:
    return "\u200f" if is_rtl() else "\u200e"


def _rich_label(html_text: str, size=FontManager.SIZE_BODY) -> QLabel:
    lbl = QLabel()
    lbl.setTextFormat(Qt.RichText)
    lbl.setWordWrap(True)
    lbl.setText(html_text)
    lbl.setFont(create_font(size=size))
    lbl.setStyleSheet("background: transparent; border: none;")
    lbl.setAlignment((Qt.AlignRight if is_rtl() else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter)
    lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
    _let_wrap(lbl)
    return lbl


class _FlowLayout(QLayout):
    """Wraps its items onto new lines when the width runs out (RTL aware)."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._space = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _do_layout(self, rect, apply):
        rtl = (self.parentWidget().layoutDirection() == Qt.RightToLeft) if self.parentWidget() else is_rtl()
        x, y, line_h = 0, 0, 0
        placed = []          # (item, x, line index, hint)
        line_heights = []
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            if x > 0 and x + hint.width() > rect.width():
                line_heights.append(line_h)
                x, y, line_h = 0, y + line_h + self._space, 0
            placed.append((item, x, y, len(line_heights), hint))
            x += hint.width() + self._space
            line_h = max(line_h, hint.height())
        line_heights.append(line_h)
        if apply:
            for item, ix, iy, li, hint in placed:
                px = rect.right() - ix - hint.width() + 1 if rtl else rect.x() + ix
                dy = (line_heights[li] - hint.height()) // 2   # centre each item on its line
                item.setGeometry(QRect(QPoint(px, rect.y() + iy + dy), hint))
        return y + line_h


class _Dim(QWidget):
    """Dimmed backdrop; a click outside the panel closes it."""

    def __init__(self, parent, on_click):
        super().__init__(parent)
        self._on_click = on_click
        self._opacity = 0.0
        self.radius = 0

    def get_opacity(self):
        return self._opacity

    def set_opacity(self, value):
        self._opacity = value
        self.update()

    opacity_val = pyqtProperty(float, get_opacity, set_opacity)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = QColor(15, 23, 42)
        color.setAlphaF(0.45 * self._opacity)
        path = QPainterPath()
        path.addRoundedRect(0, 0, self.width(), self.height(), self.radius, self.radius)
        p.fillPath(path, color)
        p.end()

    def mousePressEvent(self, _event):
        self._on_click()


# ---------------------------------------------------------------- card

class _HistoryCardWidget(QFrame):
    """One user action: who, when, what; opens to the old and new values.

    Calm on purpose: colour is carried by words only (action, cause, values),
    no badges and no struck-through text.
    """

    def __init__(self, card: HistoryCard, on_link, expanded: bool, on_toggle, parent=None):
        super().__init__(parent)
        self._card = card
        self._on_link = on_link
        self._on_toggle = on_toggle
        self._details: Optional[QWidget] = None
        self.setObjectName("history_card")
        self.setStyleSheet(
            f"QFrame#history_card {{ background: #FFFFFF; border: 1px solid {_BORDER}; border-radius: 10px; }}"
        )
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        main = card.main

        lay = QVBoxLayout(self)
        lay.setContentsMargins(ScreenScale.w(12), ScreenScale.h(10), ScreenScale.w(12), ScreenScale.h(8))
        lay.setSpacing(ScreenScale.h(5))

        # who and when
        top = QHBoxLayout()
        top.setSpacing(ScreenScale.w(8))
        avatar = QLabel(_initials(main.user_name))
        side = ScreenScale.h(30)
        avatar.setFixedSize(side, side)
        avatar.setAlignment(Qt.AlignCenter)
        avatar.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_BOLD))
        avatar.setStyleSheet(f"color: {_AVATAR_FG}; background: {_AVATAR_BG}; border-radius: {side // 2}px;")
        top.addWidget(avatar, 0, Qt.AlignTop)

        who = QVBoxLayout()
        who.setSpacing(0)
        who.addWidget(_label(line(main.user_name), FontManager.SIZE_BODY, FontManager.WEIGHT_SEMIBOLD))
        if main.user_role:
            who.addWidget(_label(main.user_role, FontManager.SIZE_SMALL, color=_MUTED))
        top.addLayout(who, 1)

        if main.when:
            when = _label(relative_time(main.when), FontManager.SIZE_SMALL, color=_MUTED, wrap=False)
            when.setToolTip(format_date_time(main.when))
            top.addWidget(when, 0, Qt.AlignTop)
        lay.addLayout(top)

        # what: "<action> <record>" in one wrapping line, then the cause
        lay.addWidget(self._what_label(main))
        if main.cause_text:
            lay.addWidget(_label(line(main.cause_text), FontManager.SIZE_SMALL, FontManager.WEIGHT_MEDIUM, color=_CAUSE_FG))

        summary = card_summary(card)
        if summary:
            lay.addWidget(_label(line(summary), FontManager.SIZE_SMALL, color=_MUTED))

        # details toggle
        self._toggle = QPushButton()
        self._toggle.setCursor(Qt.PointingHandCursor)
        self._toggle.setFlat(True)
        self._toggle.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
        self._toggle.setStyleSheet(
            f"QPushButton {{ color: {Colors.PRIMARY_BLUE}; background: transparent; border: none; padding: 2px 0; }}"
            "QPushButton:hover { text-decoration: underline; }"
        )
        self._toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._toggle.clicked.connect(self._flip)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self._toggle)
        row.addStretch(1)
        lay.addLayout(row)

        self._lay = lay
        self._set_expanded(expanded)

    def _what_label(self, entry: HistoryEntry) -> QLabel:
        """Coloured action word, then the record name (a link when it has its own history)."""
        color = _ACTION_FG.get(entry.action_kind, _ACTION_FG["update"])
        name = entry.entity_label
        if entry.identifier:
            ident = _ident(entry.identifier)
            name = tr("record_history.panel.subtitle", entity=entry.entity_label, identifier=ident)
        if entry.record_link:
            kind, rid = entry.record_link
            record = (f'<a href="{kind}|{rid}|{html.escape(entry.identifier, quote=True)}" '
                      f'style="color:{Colors.PRIMARY_BLUE}; text-decoration:none;">{_esc(name)}</a>')
        else:
            record = f'<span style="color:{_TEXT};">{_esc(name)}</span>'
        lbl = _rich_label(
            f'{_dir_mark()}<span style="color:{color}; font-weight:600;">{html.escape(entry.action_label)}</span>'
            f'&nbsp;&nbsp;{record}',
            FontManager.SIZE_BODY,
        )
        if entry.record_link:
            lbl.setToolTip(tr("record_history.open_record", entity=entity_name(entry.record_link[0])))
            lbl.linkActivated.connect(self._on_link)
        return lbl

    def _flip(self):
        self._set_expanded(self._details is None or not self._details.isVisible())
        self._on_toggle(self._card.main.id, self._details is not None and self._details.isVisible())

    def _set_expanded(self, expanded: bool):
        if expanded and self._details is None:
            self._details = self._build_details()
            self._lay.addWidget(self._details)
        if self._details is not None:
            self._details.setVisible(expanded)
        self._toggle.setText(("▴ " if expanded else "▾ ") +
                             tr("record_history.details.hide" if expanded else "record_history.details.show"))

    def _build_details(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, ScreenScale.h(2), 0, 0)
        v.setSpacing(ScreenScale.h(6))
        main = self._card.main
        first_row = True
        for entry in self._card.entries:
            if entry is not main:
                v.addSpacing(ScreenScale.h(4))
                v.addWidget(self._what_label(entry))
                first_row = True
            if not entry.changes:
                v.addWidget(_label(tr("record_history.no_details"), FontManager.SIZE_SMALL, color=_MUTED))
                continue
            for change in entry.changes:
                v.addWidget(self._change_row(change, first_row))
                first_row = False
        return box

    def _value_html(self, text: str, link, color: str, bold: bool = False) -> str:
        """A value; a person/unit/building/claim stays a link in the value's own colour."""
        body = _esc(text)
        weight = "font-weight:600;" if bold else ""
        if link and text != EMPTY:
            kind, rid = link
            plain = text.strip("\u202a\u202b\u202c\u200e\u200f")
            link_color = Colors.PRIMARY_BLUE if color != _OLD_FG else _OLD_FG
            return (f'<a href="{kind}|{rid}|{html.escape(plain, quote=True)}" '
                    f'style="color:{link_color}; {weight}">{body}</a>')
        return f'<span style="color:{color}; {weight}">{body}</span>'

    def _change_row(self, change, first: bool) -> QWidget:
        row = QFrame()
        row.setObjectName("change_row")
        border = "" if first else f"border-top: 1px solid {_DIVIDER};"
        row.setStyleSheet(f"QFrame#change_row {{ background: transparent; border: none; {border} }}")
        v = QVBoxLayout(row)
        v.setContentsMargins(0, ScreenScale.h(5), 0, 0)
        v.setSpacing(ScreenScale.h(2))
        v.addWidget(_label(change.label, FontManager.SIZE_SMALL, FontManager.WEIGHT_MEDIUM, color=_MUTED))

        if not change.show_new:          # deleted: the last known value
            body = self._value_html(change.old_text, change.old_link, _TEXT)
        elif not change.show_old:        # created or restored: the value set
            body = self._value_html(change.new_text, change.new_link, _TEXT)
        elif change.old_text == EMPTY:   # filled in where there was nothing
            body = self._value_html(change.new_text, change.new_link, _NEW_FG, bold=True)
        else:                            # edited: old (muted) -> new (coloured)
            mark = _dir_mark()
            arrow = f'{mark}&nbsp;<span style="color:{_MUTED};">{"←" if is_rtl() else "→"}</span>&nbsp;{mark}'
            body = (self._value_html(change.old_text, change.old_link, _OLD_FG)
                    + arrow + self._value_html(change.new_text, change.new_link, _NEW_FG, bold=True))
        values = _rich_label(_dir_mark() + body, FontManager.SIZE_BODY)
        values.linkActivated.connect(self._on_link)
        v.addWidget(values)
        return row


# ---------------------------------------------------------------- panel

@dataclass
class _View:
    kind: str
    record_id: str
    identifier: str
    period: str = "all"
    custom_from: Optional[date] = None
    custom_to: Optional[date] = None
    related: bool = True
    items: List[dict] = field(default_factory=list)
    page: int = 0
    total_pages: int = 0
    total_count: int = 0
    error: str = ""
    expanded: Set[str] = field(default_factory=set)
    scroll: int = 0


class RecordHistoryPanel(QWidget):
    """Side panel showing the change history of one record, with in-panel navigation."""

    def __init__(self, host: QWidget, window: QWidget):
        super().__init__(host)
        self._win = window
        self._ctrl = RecordHistoryController()
        self._stack: List[_View] = []
        self._seq = 0
        self._workers: List[ApiWorker] = []
        self._loading = False
        self._anim = None
        self._anim_dim = None

        self.setFocusPolicy(Qt.StrongFocus)
        self._dim = _Dim(self, self.close_panel)
        self._panel = QFrame(self)
        self._panel.setObjectName("history_panel")
        self._build()
        self.hide()

        host.installEventFilter(self)
        sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(self._on_escape)

        # Leaving the page, logging out or switching language closes the panel.
        stack = getattr(window, "stack", None)
        if stack is not None and hasattr(stack, "currentChanged"):
            stack.currentChanged.connect(lambda _i: self.close_panel(animated=False))
        if hasattr(window, "language_changed"):
            window.language_changed.connect(lambda _a: self.close_panel(animated=False))

    # ------------------------------------------------------------ build

    def _build(self):
        p = self._panel
        lay = QVBoxLayout(p)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # header
        header = QFrame()
        header.setObjectName("history_header")
        header.setStyleSheet(f"QFrame#history_header {{ background: #FFFFFF; border: none; border-bottom: 1px solid {_BORDER}; }}")
        hl = QVBoxLayout(header)
        hl.setContentsMargins(ScreenScale.w(16), ScreenScale.h(14), ScreenScale.w(16), ScreenScale.h(10))
        hl.setSpacing(ScreenScale.h(10))

        top = QHBoxLayout()
        top.setSpacing(ScreenScale.w(8))
        self._back_btn = self._icon_button("", tr("record_history.back"))
        self._back_btn.clicked.connect(self.go_back)
        top.addWidget(self._back_btn, 0, Qt.AlignTop)

        titles = QVBoxLayout()
        titles.setSpacing(ScreenScale.h(2))
        title_row = QHBoxLayout()
        title_row.setSpacing(ScreenScale.w(6))
        icon = QLabel()
        icon.setPixmap(history_icon(ScreenScale.h(18)).pixmap(ScreenScale.h(18), ScreenScale.h(18)))
        icon.setStyleSheet("background: transparent;")
        title_row.addWidget(icon, 0, Qt.AlignVCenter)
        self._title = _label(tr("record_history.panel.title"), FontManager.SIZE_SUBHEADING,
                             FontManager.WEIGHT_BOLD, color="#1A365D", wrap=False)
        title_row.addWidget(self._title, 1)
        titles.addLayout(title_row)
        self._subtitle = _label("", FontManager.SIZE_BODY, color=_MUTED)
        titles.addWidget(self._subtitle)
        top.addLayout(titles, 1)

        close_btn = self._icon_button("✕", tr("record_history.close"))
        close_btn.clicked.connect(lambda: self.close_panel())
        top.addWidget(close_btn, 0, Qt.AlignTop)
        hl.addLayout(top)

        # filters
        filters = QWidget()
        filters.setStyleSheet("background: transparent;")
        self._filters_flow = _FlowLayout(filters, spacing=ScreenScale.w(6))
        self._period_group = QButtonGroup(self)
        self._period_group.setExclusive(True)
        self._period_buttons: Dict[str, QPushButton] = {}
        for key in _PERIODS:
            btn = QPushButton(tr(f"record_history.filter.{'all' if key == 'all' else key}"))
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
            btn.setFixedHeight(ScreenScale.h(28))
            btn.setStyleSheet(f"""
                QPushButton {{ color: #334155; background: #F1F5F9; border: 1px solid {_BORDER};
                               border-radius: 14px; padding: 0 {ScreenScale.w(12)}px; }}
                QPushButton:hover {{ border-color: {Colors.PRIMARY_BLUE}; }}
                QPushButton:checked {{ color: #1F5FAD; background: #E8F1FC; border-color: #9CC3EE; }}
            """)
            btn.clicked.connect(lambda _c=False, k=key: self._on_period(k))
            self._period_group.addButton(btn)
            self._period_buttons[key] = btn
            self._filters_flow.addWidget(btn)

        self._related = QCheckBox(tr("record_history.filter.related"))
        self._related.setToolTip(tr("record_history.filter.related_tip"))
        self._related.setCursor(Qt.PointingHandCursor)
        self._related.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_MEDIUM))
        self._related.setStyleSheet(f"QCheckBox {{ color: #334155; background: transparent; padding: {ScreenScale.h(4)}px 0; }}")
        self._related.toggled.connect(self._on_related)
        self._filters_flow.addWidget(self._related)

        self._clear_btn = QPushButton(tr("record_history.filter.clear"))
        self._clear_btn.setFlat(True)
        self._clear_btn.setCursor(Qt.PointingHandCursor)
        self._clear_btn.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
        self._clear_btn.setStyleSheet(
            f"QPushButton {{ color: {Colors.PRIMARY_BLUE}; background: transparent; border: none; padding: {ScreenScale.h(4)}px 2px; }}"
            "QPushButton:hover { text-decoration: underline; }"
        )
        self._clear_btn.clicked.connect(self._on_clear)
        self._filters_flow.addWidget(self._clear_btn)
        hl.addWidget(filters)

        # custom period
        self._range_row = QWidget()
        self._range_row.setStyleSheet("background: transparent;")
        rf = _FlowLayout(self._range_row, spacing=ScreenScale.w(6))
        self._from_edit = self._date_edit()
        self._to_edit = self._date_edit()
        self._from_edit.dateChanged.connect(lambda d: self._to_edit.setMinimumDate(d))
        self._to_edit.dateChanged.connect(lambda d: self._from_edit.setMaximumDate(d))
        apply_btn = QPushButton(tr("record_history.filter.apply"))
        apply_btn.setCursor(Qt.PointingHandCursor)
        apply_btn.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
        apply_btn.setFixedHeight(ScreenScale.h(30))
        apply_btn.setStyleSheet(f"""
            QPushButton {{ color: #FFFFFF; background: {Colors.PRIMARY_BLUE}; border: none;
                           border-radius: 8px; padding: 0 {ScreenScale.w(14)}px; }}
            QPushButton:hover {{ background: #2A7BC9; }}
        """)
        apply_btn.clicked.connect(self._on_apply_range)
        for w in (_label(tr("record_history.filter.from"), FontManager.SIZE_SMALL, color=_MUTED, wrap=False),
                  self._from_edit,
                  _label(tr("record_history.filter.to"), FontManager.SIZE_SMALL, color=_MUTED, wrap=False),
                  self._to_edit, apply_btn):
            rf.addWidget(w)
        hl.addWidget(self._range_row)

        self._count = _label("", FontManager.SIZE_SMALL, color=_MUTED)
        hl.addWidget(self._count)
        lay.addWidget(header)

        # timeline
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
            QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 4px; min-height: 30px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        """)
        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._content_lay = QVBoxLayout(self._content)
        self._content_lay.setContentsMargins(ScreenScale.w(14), ScreenScale.h(12), ScreenScale.w(14), ScreenScale.h(16))
        self._content_lay.setSpacing(ScreenScale.h(8))

        self._timeline = QWidget()
        self._timeline.setStyleSheet("background: transparent;")
        self._timeline_lay = QVBoxLayout(self._timeline)
        self._timeline_lay.setContentsMargins(0, 0, 0, 0)
        self._timeline_lay.setSpacing(ScreenScale.h(8))
        self._content_lay.addWidget(self._timeline)

        self._state = _label("", FontManager.SIZE_BODY, color=_MUTED)
        self._state.setAlignment(Qt.AlignCenter)
        self._state.setContentsMargins(0, ScreenScale.h(24), 0, ScreenScale.h(8))
        self._content_lay.addWidget(self._state)

        self._retry_btn = QPushButton(tr("record_history.retry"))
        self._retry_btn.setCursor(Qt.PointingHandCursor)
        self._retry_btn.setFixedHeight(ScreenScale.h(32))
        self._retry_btn.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
        self._retry_btn.setStyleSheet(f"""
            QPushButton {{ color: {Colors.PRIMARY_BLUE}; background: #FFFFFF; border: 1px solid #CFE0F5;
                           border-radius: 8px; padding: 0 {ScreenScale.w(16)}px; }}
            QPushButton:hover {{ background: #EBF5FF; }}
        """)
        self._retry_btn.clicked.connect(self._retry)
        self._content_lay.addWidget(self._retry_btn, 0, Qt.AlignHCenter)

        self._more_btn = QPushButton()
        self._more_btn.setCursor(Qt.PointingHandCursor)
        self._more_btn.setFixedHeight(ScreenScale.h(34))
        self._more_btn.setFont(create_font(size=FontManager.SIZE_SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
        self._more_btn.setStyleSheet(f"""
            QPushButton {{ color: {Colors.PRIMARY_BLUE}; background: #FFFFFF; border: 1px solid #CFE0F5; border-radius: 8px; }}
            QPushButton:hover {{ background: #EBF5FF; }}
            QPushButton:disabled {{ color: {_MUTED}; }}
        """)
        self._more_btn.clicked.connect(lambda: self._load(reset=False))
        self._content_lay.addWidget(self._more_btn)
        self._content_lay.addStretch(1)

        self._scroll.setWidget(self._content)
        lay.addWidget(self._scroll, 1)

    def _icon_button(self, text: str, tip: str) -> QPushButton:
        btn = QPushButton(text)
        side = ScreenScale.h(32)
        btn.setFixedSize(side, side)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip(tip)
        btn.setFont(create_font(size=FontManager.SIZE_SUBHEADING, weight=FontManager.WEIGHT_SEMIBOLD))
        btn.setStyleSheet(f"""
            QPushButton {{ color: #334155; background: #F1F5F9; border: none; border-radius: {side // 2}px; }}
            QPushButton:hover {{ background: #E2E8F0; }}
        """)
        return btn

    def _date_edit(self) -> QDateEdit:
        """dd/MM/yyyy with Latin digits in both languages, like the rest of the app."""
        edit = QDateEdit()
        edit.setCalendarPopup(True)
        edit.setLocale(QLocale(QLocale.English, QLocale.UnitedStates))
        edit.calendarWidget().setLocale(QLocale(QLocale.English, QLocale.UnitedStates))
        edit.setDisplayFormat("dd/MM/yyyy")
        edit.setLayoutDirection(Qt.LeftToRight)
        edit.setMaximumDate(QDate.currentDate())
        edit.setFixedHeight(ScreenScale.h(30))
        edit.setMinimumWidth(ScreenScale.w(120))
        edit.setFont(create_font(size=FontManager.SIZE_SMALL))
        icon = _asset_url("calender.png")
        edit.setStyleSheet(f"""
            QDateEdit {{ background: #FFFFFF; border: 1px solid {_BORDER}; border-radius: 8px;
                         padding: 0 6px; color: {_TEXT}; }}
            QDateEdit:focus {{ border-color: {Colors.PRIMARY_BLUE}; }}
            QDateEdit::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
                                    width: 22px; border: none; {f'image: url({icon});' if icon else ''} }}
            QDateEdit::down-arrow {{ image: none; width: 0; height: 0; }}
        """)
        return edit

    # ------------------------------------------------------------ geometry

    def _panel_width(self) -> int:
        w = self.width()
        if w < 760:
            return max(280, w - 16)
        return int(min(680, max(400, w * 0.42)))

    def _layout_children(self):
        host = self.parentWidget()
        if host is None:
            return
        self.setGeometry(host.rect())
        self._dim.setGeometry(self.rect())
        maximized = self._win.isMaximized() or self._win.isFullScreen()
        radius = 0 if maximized else int(getattr(self._win, "WINDOW_RADIUS", 0) or 0)
        self._dim.radius = radius
        pw = self._panel_width()
        self._panel.setFixedSize(pw, self.height())
        self._style_panel(radius)
        if self._anim is None or self._anim.state() != QPropertyAnimation.Running:
            self._panel.move(self._open_x(), 0)

    def _open_x(self) -> int:
        return 0 if is_rtl() else self.width() - self._panel.width()

    def _closed_x(self) -> int:
        return -self._panel.width() if is_rtl() else self.width()

    def _style_panel(self, radius: int):
        inner = 14
        if is_rtl():  # panel on the left: outer corners left, inner corners right
            corners = (f"border-top-left-radius: {radius}px; border-bottom-left-radius: {radius}px; "
                       f"border-top-right-radius: {inner}px; border-bottom-right-radius: {inner}px; "
                       f"border-right: 1px solid #CFE0F5;")
        else:
            corners = (f"border-top-right-radius: {radius}px; border-bottom-right-radius: {radius}px; "
                       f"border-top-left-radius: {inner}px; border-bottom-left-radius: {inner}px; "
                       f"border-left: 1px solid #CFE0F5;")
        self._panel.setStyleSheet(f"QFrame#history_panel {{ background: #F5F8FC; {corners} }}")

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Resize and self.isVisible():
            self._layout_children()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------ open / close

    def start(self, kind: str, record_id: str, identifier: str = ""):
        self._stack = [_View(kind=kind, record_id=record_id, identifier=identifier)]
        self.setLayoutDirection(get_layout_direction())
        self._panel.setLayoutDirection(get_layout_direction())
        was_visible = self.isVisible()
        self._layout_children()
        self._show_view()
        self._load(reset=True)
        if not was_visible:
            self._animate_open()
        self.setFocus()

    def _animate_open(self):
        self._panel.move(self._closed_x(), 0)
        self._dim.set_opacity(0.0)
        self.show()
        self.raise_()
        self._anim_dim = QPropertyAnimation(self._dim, b"opacity_val", self)
        self._anim_dim.setDuration(AnimationTimings.SLIDE_UP)
        self._anim_dim.setStartValue(0.0)
        self._anim_dim.setEndValue(1.0)
        self._anim = QPropertyAnimation(self._panel, b"pos", self)
        self._anim.setDuration(AnimationTimings.SLIDE_UP)
        self._anim.setStartValue(QPoint(self._closed_x(), 0))
        self._anim.setEndValue(QPoint(self._open_x(), 0))
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_dim.start()
        self._anim.start()

    def close_panel(self, animated: bool = True):
        if not self.isVisible():
            return
        self._seq += 1  # late answers are ignored
        self._stack = []
        if not animated:
            self.hide()
            return
        self._anim_dim = QPropertyAnimation(self._dim, b"opacity_val", self)
        self._anim_dim.setDuration(AnimationTimings.FADE_OUT)
        self._anim_dim.setStartValue(self._dim.get_opacity())
        self._anim_dim.setEndValue(0.0)
        self._anim = QPropertyAnimation(self._panel, b"pos", self)
        self._anim.setDuration(AnimationTimings.FADE_OUT + 50)
        self._anim.setStartValue(self._panel.pos())
        self._anim.setEndValue(QPoint(self._closed_x(), 0))
        self._anim.setEasingCurve(QEasingCurve.InCubic)
        self._anim.finished.connect(self.hide)
        self._anim_dim.start()
        self._anim.start()

    def _on_escape(self):
        if len(self._stack) > 1:
            self.go_back()
        else:
            self.close_panel()

    def mousePressEvent(self, event):
        if event.button() == Qt.BackButton:
            self._on_escape()
            return
        super().mousePressEvent(event)

    # ------------------------------------------------------------ navigation

    @property
    def _view(self) -> Optional[_View]:
        return self._stack[-1] if self._stack else None

    def open_link(self, href: str):
        """href = 'Kind|id|identifier' from a card."""
        parts = href.split("|", 2)
        if len(parts) < 2 or not parts[1]:
            return
        kind, rid = parts[0], parts[1]
        ident = parts[2] if len(parts) > 2 else ""
        view = self._view
        if view and view.kind == kind and view.record_id.lower() == rid.lower():
            return
        if view:
            view.scroll = self._scroll.verticalScrollBar().value()
        self._stack.append(_View(kind=kind, record_id=rid, identifier=html.unescape(ident)))
        self._show_view()
        self._load(reset=True)

    def go_back(self):
        if len(self._stack) <= 1:
            self.close_panel()
            return
        self._seq += 1
        self._loading = False
        self._stack.pop()
        self._show_view()
        view = self._view
        if view.error:
            self._show_error(view.error)
        elif not view.items and view.page == 0:
            self._load(reset=True)
        else:
            self._render()
            scroll_to = view.scroll
            QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(scroll_to))

    def _show_view(self):
        """Header and filters of the current view."""
        view = self._view
        if view is None:
            return
        self._back_btn.setText("→" if is_rtl() else "←")
        self._back_btn.setVisible(len(self._stack) > 1)
        kind_name = entity_name(view.kind)
        if view.identifier:
            ident = _ident(view.identifier)
            self._subtitle.setText(line(tr("record_history.panel.subtitle", entity=kind_name, identifier=ident)))
        else:
            self._subtitle.setText(line(kind_name))
        self._period_buttons[view.period].setChecked(True)
        self._related.blockSignals(True)
        self._related.setChecked(view.related)
        self._related.blockSignals(False)
        self._range_row.setVisible(view.period == "custom")
        if view.period == "custom":
            today = QDate.currentDate()
            start = view.custom_from or date.today() - timedelta(days=6)
            end = view.custom_to or date.today()
            self._from_edit.setMaximumDate(today)
            self._to_edit.setMaximumDate(today)
            self._to_edit.setMinimumDate(QDate(2000, 1, 1))
            self._from_edit.setDate(QDate(start.year, start.month, start.day))
            self._to_edit.setDate(QDate(end.year, end.month, end.day))
        self._clear_btn.setVisible(self._filtered(view))

    @staticmethod
    def _filtered(view: _View) -> bool:
        return view.period != "all" or not view.related

    # ------------------------------------------------------------ filters

    def _on_period(self, key: str):
        view = self._view
        if view is None:
            return
        if key == "custom":
            view.period = "custom"
            self._show_view()  # shows the date row; the user applies it
            return
        if view.period == key:
            return
        view.period = key
        self._show_view()
        self._load(reset=True)

    def _on_apply_range(self):
        view = self._view
        if view is None:
            return
        start, end = self._from_edit.date().toPyDate(), self._to_edit.date().toPyDate()
        if start > end:
            self._show_error(ERR_BAD_RANGE)
            return
        view.period, view.custom_from, view.custom_to = "custom", start, end
        self._show_view()
        self._load(reset=True)

    def _on_related(self, checked: bool):
        view = self._view
        if view is None or view.related == checked:
            return
        view.related = checked
        self._show_view()
        self._load(reset=True)

    def _on_clear(self):
        view = self._view
        if view is None:
            return
        view.period, view.related = "all", True
        view.custom_from = view.custom_to = None
        self._show_view()
        self._load(reset=True)

    def _date_range(self, view: _View):
        today = date.today()
        if view.period == "today":
            return local_day_bounds_utc(today, today)
        if view.period == "week":
            return local_day_bounds_utc(today - timedelta(days=6), today)
        if view.period == "month":
            return local_day_bounds_utc(today - timedelta(days=29), today)
        if view.period == "custom" and view.custom_from and view.custom_to:
            return local_day_bounds_utc(view.custom_from, view.custom_to)
        return None, None

    # ------------------------------------------------------------ loading

    def _retry(self):
        view = self._view
        if view is not None:
            self._load(reset=not view.items)

    def _load(self, reset: bool):
        view = self._view
        if view is None:
            return
        if reset:
            view.items, view.page, view.total_pages, view.total_count = [], 0, 0, 0
            view.expanded.clear()
            view.scroll = 0
        view.error = ""
        self._seq += 1
        token = self._seq
        self._loading = True
        if reset:
            self._clear_timeline()
            self._count.setText("")
            self._state.setText(tr("record_history.loading"))
            self._state.show()
            self._more_btn.hide()
        else:
            self._more_btn.setEnabled(False)
            self._more_btn.setText(tr("record_history.loading"))
        self._retry_btn.hide()

        from_date, to_date = self._date_range(view)
        self._workers = [w for w in self._workers if not w.isFinished()]
        worker = ApiWorker(self._ctrl.load_page, view.kind, view.record_id, view.page + 1,
                           view.related, from_date, to_date)
        worker.finished.connect(lambda result, t=token, v=view: self._on_loaded(t, v, result))
        worker.error.connect(lambda _msg, t=token, v=view: self._on_failed(t, v, ERR_UNKNOWN))
        self._workers.append(worker)
        worker.start()

    def _on_loaded(self, token: int, view: _View, result):
        if token != self._seq or view is not self._view:
            return
        self._loading = False
        if not result.success:
            code = (result.errors or [ERR_UNKNOWN])[0]
            self._on_failed(token, view, code)
            return
        data = result.data or {}
        view.items = merge_page(view.items, data.get("items") or [])
        view.page = data.get("page_number") or (view.page + 1)
        view.total_pages = data.get("total_pages") or 0
        view.total_count = data.get("total_count") or len(view.items)
        scroll = self._scroll.verticalScrollBar().value()
        self._render()
        if view.page > 1:
            QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(scroll))

    def _on_failed(self, token: int, view: _View, code: str):
        if token != self._seq or view is not self._view:
            return
        self._loading = False
        view.error = code if not view.items else ""
        if view.items:
            # a later page failed: keep what is shown, offer the button again
            self._render()
            self._more_btn.setText(tr("record_history.error.unknown") + " — " + tr("record_history.retry"))
            return
        self._show_error(code)

    def _show_error(self, code: str):
        self._clear_timeline()
        self._count.setText("")
        self._more_btn.hide()
        key = {
            ERR_FORBIDDEN: "record_history.error.forbidden",
            ERR_NOT_FOUND: "record_history.error.not_found",
            ERR_UNSUPPORTED: "record_history.error.unsupported",
            ERR_BAD_RANGE: "record_history.error.bad_range",
            ERR_NETWORK: "record_history.error.network",
        }.get(code, "record_history.error.unknown")
        self._state.setText(tr(key))
        self._state.show()
        self._retry_btn.setVisible(code in (ERR_NETWORK, ERR_UNKNOWN))

    # ------------------------------------------------------------ render

    def _clear_timeline(self):
        while self._timeline_lay.count():
            item = self._timeline_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    def _render(self):
        view = self._view
        if view is None:
            return
        self._clear_timeline()
        self._retry_btn.hide()
        current = (view.kind, view.record_id)
        entries = [build_entry(item, current=current) for item in view.items]
        cards = group_cards(entries)

        if not cards:
            self._count.setText("")
            self._state.setText(tr("record_history.empty_filtered" if self._filtered(view) else "record_history.empty"))
            self._state.show()
            self._more_btn.hide()
            return

        self._state.hide()
        self._count.setText(line(tr("record_history.count", count=view.total_count)))
        for day, day_cards in group_by_day(cards):
            head = _label(day_label(day) if day else EMPTY, FontManager.SIZE_SMALL,
                          FontManager.WEIGHT_BOLD, color="#475569")
            head.setContentsMargins(ScreenScale.w(2), ScreenScale.h(6), ScreenScale.w(2), 0)
            self._timeline_lay.addWidget(head)
            for card in day_cards:
                key = card.main.id
                widget = _HistoryCardWidget(
                    card, self.open_link, key in view.expanded,
                    lambda k, opened, v=view: (v.expanded.add(k) if opened else v.expanded.discard(k)),
                )
                self._timeline_lay.addWidget(widget)

        more = view.page < view.total_pages
        self._more_btn.setVisible(more)
        self._more_btn.setEnabled(True)
        if more:
            self._more_btn.setText(tr("record_history.load_more", shown=len(view.items), total=view.total_count))
