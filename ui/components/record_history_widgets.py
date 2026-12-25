# -*- coding: utf-8 -*-
"""Pieces of the change history page (سجل التغييرات).

- `make_history_button`: the one entry button, same look on every details header;
- `Timeline`: the list with a painted rail, a ring per day and a coloured dot per action;
- `EventCard`: one user action; a one-field edit reads as one line (old ← new),
  an edit of several fields shows a small table, the values of an add or a
  delete are folded behind "عرض القيم";
- `Chip`, `FlowLayout`: the filters beside the list;
- `EmptyView`, `Skeleton`: the empty, error and loading states.
"""

import html
import re
from typing import Callable, List, Optional

from PyQt5.QtCore import QByteArray, QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from services.record_history_format import (
    EMPTY, HistoryCard, HistoryEntry, card_headline, entity_name, format_date_time, format_time,
    ident, line, ltr, record_title,
)
from services.translation_manager import is_rtl, tr
from ui.design_system import Colors, ScreenScale
from ui.font_utils import FontManager, create_font

# ---------------------------------------------------------------- palette

TEXT = "#1E293B"
MUTED = "#5B6B80"
BORDER = "#DCE7F3"
DIVIDER = "#EDF2F7"
TITLE = "#1A365D"
LINK = "#1F5FAD"
PAGE_BG = "#EEF4FB"
OLD = "#64748B"
NEW = "#15703A"
CAUSE_FG = "#5B3A9E"
CAUSE_BG = "#F5F1FD"
RAIL = "#D5E3F3"
DAY_RING = "#9DB8D8"
ACTION_COLOR = {
    "create": "#15703A",
    "update": "#1F5FAD",
    "delete": "#B42318",
    "restore": "#9A5B00",
}

# Type scale of the page: four sizes, nothing else.
#   PAGE_TITLE  the record's name
#   HEAD        card and box titles, the values of the summary, empty states
#   BODY        reading text, values, chips, buttons, the trail
#   SMALL       time, who and role, table headers, record kinds
# Weights: regular for text, semibold for what is clicked, bold for headings.
PAGE_TITLE = FontManager.SIZE_BODY + 6
HEAD = FontManager.SIZE_BODY + 3
BODY = FontManager.SIZE_BODY + 2
SMALL = FontManager.SIZE_BODY + 1

# The shared scrollbar sheet rounds the bar's track; nothing is drawn behind
# its corners, which then show as dark marks at both ends. A square track
# (the handle stays round) and no arrow parts.
SCROLLBAR = f"""
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; border-radius: 0px; }}
    QScrollBar::handle:vertical {{ background: #C3D2E3; border-radius: 3px; min-height: 36px; }}
    QScrollBar::handle:vertical:hover {{ background: {Colors.PRIMARY_BLUE}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; background: none; }}
    QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical {{ width: 0; height: 0; background: none; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
"""

_LONG_TOKEN = re.compile(r"(\S{24,})")


# ---------------------------------------------------------------- small helpers

def _align() -> Qt.Alignment:
    return (Qt.AlignRight if is_rtl() else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter


def dir_mark() -> str:
    return "\u200f" if is_rtl() else "\u200e"


def esc(text: str) -> str:
    """Escape for rich text; long unbroken values (file names, codes) may wrap."""
    text = _LONG_TOKEN.sub(lambda m: "\u200b".join(m.group(1)[i:i + 12] for i in range(0, len(m.group(1)), 12)),
                           text or "")
    return html.escape(text, quote=False)


def label(text: str = "", size=BODY, weight=FontManager.WEIGHT_REGULAR, color: str = TEXT,
          wrap: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setFont(create_font(size=size, weight=weight))
    lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
    lbl.setAlignment(_align())
    lbl.setWordWrap(wrap)
    if wrap:
        lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        lbl.setMinimumWidth(ScreenScale.w(40))
    return lbl


def rich(html_text: str, size=BODY, on_link: Optional[Callable] = None) -> QLabel:
    lbl = QLabel()
    lbl.setTextFormat(Qt.RichText)
    lbl.setWordWrap(True)
    lbl.setText(html_text)
    lbl.setFont(create_font(size=size))
    lbl.setStyleSheet("background: transparent; border: none;")
    lbl.setAlignment(_align())
    lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    lbl.setMinimumWidth(ScreenScale.w(40))
    if on_link is not None:
        lbl.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        lbl.linkActivated.connect(on_link)
    return lbl


def link_html(kind: str, rid: str, text: str, identifier: str = "", bold: bool = True) -> str:
    weight = "font-weight:600;" if bold else ""
    return (f'<a href="{kind}|{rid}|{html.escape(identifier or "", quote=True)}" '
            f'style="color:{LINK}; {weight}">{esc(text)}</a>')


def value_html(text: str, link, color: str, bold: bool = False) -> str:
    """A value; a person, unit, building or claim stays a link to its history."""
    if link and text != EMPTY:
        kind, rid = link
        plain = text.strip("\u202a\u202b\u202c\u200e\u200f")
        return link_html(kind, rid, text, plain, bold)
    weight = "font-weight:600;" if bold else ""
    return f'<span style="color:{color}; {weight}">{esc(text)}</span>'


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
    p.drawArc(QRect(int(m), int(m), int(s - 2 * m), int(s - 2 * m)), 110 * 16, 300 * 16)
    c = s / 2
    p.drawLine(int(c), int(c), int(c), int(s * 0.32))
    p.drawLine(int(c), int(c), int(s * 0.66), int(c))
    ax, ay = s * 0.30, s * 0.16
    p.drawLine(int(ax), int(ay), int(ax - s * 0.13), int(ay + s * 0.02))
    p.drawLine(int(ax), int(ay), int(ax + s * 0.01), int(ay + s * 0.14))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return QIcon(pm)


def make_history_button(parent: QWidget = None) -> QPushButton:
    """«سجل التغييرات» for a details header: the same button on every screen."""
    btn = QPushButton(tr("record_history.button"), parent)
    btn.setIcon(history_icon(ScreenScale.h(16)))
    btn.setIconSize(QSize(ScreenScale.h(16), ScreenScale.h(16)))
    btn.setToolTip(tr("record_history.button_tip"))
    btn.setFixedHeight(ScreenScale.h(38))
    btn.setMinimumWidth(ScreenScale.w(150))
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFont(create_font(size=FontManager.SIZE_BODY + 1, weight=FontManager.WEIGHT_SEMIBOLD))  # as the header buttons
    btn.setStyleSheet(f"""
        QPushButton {{
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFFFFF, stop:1 #F0F4FA);
            border: 1.5px solid rgba(56, 144, 223, 0.35); border-radius: 12px;
            padding: 0 {ScreenScale.w(16)}px; color: #2A6CB5;
        }}
        QPushButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EFF6FF, stop:1 #DBEAFE);
            border: 1.5px solid rgba(56, 144, 223, 0.55);
        }}
        QPushButton:pressed {{ background: #DBEAFE; }}
    """)
    return btn


def retranslate_history_button(btn: Optional[QPushButton]):
    if btn is not None:
        btn.setText(tr("record_history.button"))
        btn.setToolTip(tr("record_history.button_tip"))


def reveal_in_scroll(area: QScrollArea, widget: QWidget, opened: bool):
    """After a card opens, scroll just enough to show what opened, keeping its
    top in view; after it closes, bring its top back if it went above the
    screen. The list never jumps back to the start."""
    def run():
        content = area.widget()
        if content is None or widget is None or not widget.isVisible():
            return
        if content.layout() is not None:
            content.layout().activate()
        bar = area.verticalScrollBar()
        view_h = area.viewport().height()
        top = widget.mapTo(content, QPoint(0, 0)).y()
        bottom = top + widget.height()
        margin = ScreenScale.h(14)
        current = bar.value()
        target = current
        if opened and bottom > current + view_h - margin:
            target = min(bottom - view_h + margin, top - margin)
        elif not opened and top < current:
            target = top - margin
        target = max(bar.minimum(), min(bar.maximum(), target))
        if target == current:
            return
        anim = QPropertyAnimation(bar, b"value", area)
        anim.setDuration(240)
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        area._reveal_anim = anim      # keep it alive while it runs
        anim.start()
    QTimer.singleShot(0, run)


class ScrollContent(QWidget):
    """Content of a scroll area whose text wraps: measured by height-for-width
    at the real width, never by the tall minimum a wrapping label reports."""

    def minimumSizeHint(self):
        return QSize(0, 0)

    def hasHeightForWidth(self):
        return self.layout() is not None

    def heightForWidth(self, width):
        return self.layout().totalHeightForWidth(width) if self.layout() is not None else -1


def refit_scroll(area: QScrollArea):
    """Size the content of a scroll area again once new rows are laid out."""
    def fit():
        content = area.widget()
        if content is None:
            return
        width = area.viewport().width()
        need = content.heightForWidth(width)
        height = max(need, area.viewport().height())
        if need > 0 and abs(content.height() - height) > 1:
            content.resize(width, height)
    # Once now, once after the layouts settle (a busy machine may measure
    # before every row has its size).
    QTimer.singleShot(0, fit)
    QTimer.singleShot(150, fit)


# ---------------------------------------------------------------- flow layout

class FlowLayout(QLayout):
    """Lays its items in lines, wrapping when the width runs out (RTL aware)."""

    def __init__(self, parent=None, h_space: int = 8, v_space: int = 8):
        super().__init__(parent)
        self._items = []
        self._h, self._v = h_space, v_space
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
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _layout(self, rect, apply):
        rtl = is_rtl()
        x = y = line_h = 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            hint = item.sizeHint()
            width = min(hint.width(), rect.width())
            if x > 0 and x + width > rect.width():
                x, y, line_h = 0, y + line_h + self._v, 0
            if apply:
                px = rect.right() - x - width + 1 if rtl else rect.x() + x
                item.setGeometry(QRect(QPoint(px, rect.y() + y), QSize(width, hint.height())))
            x += width + self._h
            line_h = max(line_h, hint.height())
        return y + line_h


# ---------------------------------------------------------------- chip

class Chip(QPushButton):
    """A filter: a name and its count; filled blue when chosen."""

    def __init__(self, text: str, count: int, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(ScreenScale.h(36))
        h = QHBoxLayout(self)
        h.setContentsMargins(ScreenScale.w(12), 0, ScreenScale.w(12), 0)
        h.setSpacing(ScreenScale.w(6))
        self._name = QLabel(line(text))
        self._name.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_MEDIUM))
        self._count = QLabel(str(count))
        self._count.setFont(create_font(size=SMALL, weight=FontManager.WEIGHT_MEDIUM))
        for lbl in (self._name, self._count):
            lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
            h.addWidget(lbl)
        self.setToolTip(text)
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def sizeHint(self):
        fm_w = self._name.sizeHint().width() + self._count.sizeHint().width()
        return QSize(fm_w + ScreenScale.w(30), ScreenScale.h(36))

    def _restyle(self, on: bool):
        if on:
            sheet = f"QPushButton {{ background: {LINK}; border: 1px solid {LINK}; border-radius: {ScreenScale.h(18)}px; }}"
            name, count = "#FFFFFF", "#D6E6FA"
        else:
            sheet = (f"QPushButton {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: {ScreenScale.h(18)}px; }}"
                     "QPushButton:hover { border-color: #A9CBEF; }")
            name, count = "#334155", MUTED
        self.setStyleSheet(sheet)
        self._name.setStyleSheet(f"color: {name}; background: transparent; border: none;")
        self._count.setStyleSheet(f"color: {count}; background: transparent; border: none;")


# ---------------------------------------------------------------- values

def change_table(changes, on_link=None) -> QWidget:
    """Field / old value / new value, one line per changed field."""
    table = QWidget()
    table.setStyleSheet("background: transparent;")
    grid = QGridLayout(table)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(0)
    for col, share in enumerate((32, 34, 34)):
        grid.setColumnStretch(col, share)

    def cell(lbl: QLabel, css: str):
        lbl.setStyleSheet(f"QLabel {{ {css} padding: {ScreenScale.h(7)}px {ScreenScale.w(10)}px; }}")
        # The column shares decide the width, not the length of the text.
        lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)

    for col, key in enumerate(("field", "old", "new")):
        head = label(tr(f"record_history.col.{key}"), SMALL, FontManager.WEIGHT_SEMIBOLD, MUTED)
        cell(head, f"color: {MUTED}; background: #F4F8FC; border: none;")
        grid.addWidget(head, 0, col)
    for row, change in enumerate(changes, start=1):
        rule = f"background: transparent; border: none; border-top: 1px solid {DIVIDER};"
        name = label(change.label, BODY, FontManager.WEIGHT_SEMIBOLD)
        cell(name, f"color: {TEXT}; {rule}")
        grid.addWidget(name, row, 0)
        old = (change.old_text or EMPTY) if change.show_old else EMPTY
        new = (change.new_text or EMPTY) if change.show_new else EMPTY
        sides = ((old, change.old_link, OLD, False),
                 (new, change.new_link, OLD if new == EMPTY else NEW, new != EMPTY))
        for col, (text, link, color, bold) in enumerate(sides, start=1):
            value = rich(dir_mark() + value_html(text, link, color, bold), BODY, on_link)
            cell(value, rule)
            grid.addWidget(value, row, col)
    return table


def inline_change(change, on_link=None) -> QLabel:
    """old ← new on one line (→ in English)."""
    old = (change.old_text or EMPTY) if change.show_old else EMPTY
    new = (change.new_text or EMPTY) if change.show_new else EMPTY
    mark = dir_mark()
    arrow = f'{mark}&nbsp;&nbsp;<span style="color:#94A3B8;">{"←" if is_rtl() else "→"}</span>&nbsp;&nbsp;{mark}'
    body = (value_html(old, change.old_link, OLD) + arrow
            + value_html(new, change.new_link, OLD if new == EMPTY else NEW, bold=new != EMPTY))
    return rich(mark + body, BODY, on_link)


# ---------------------------------------------------------------- card

class EventCard(QFrame):
    """One user action.

    `only_field`: the page shows the story of one field; the card then shows
    that field's change only.
    """

    def __init__(self, card: HistoryCard, on_link, opened: bool, on_toggle,
                 only_field: str = "", parent=None):
        super().__init__(parent)
        self.card = card
        self._on_link = on_link
        self._on_toggle = on_toggle
        self._only = only_field
        self.dot_color = ACTION_COLOR.get(card.main.action_kind, ACTION_COLOR["update"])
        self.setObjectName("event_card")
        self.setStyleSheet(f"QFrame#event_card {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 14px; }}")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        main = card.main

        lay = QVBoxLayout(self)
        lay.setContentsMargins(ScreenScale.w(18), ScreenScale.h(14), ScreenScale.w(18), ScreenScale.h(14))
        lay.setSpacing(ScreenScale.h(4))

        top = QHBoxLayout()
        top.setSpacing(ScreenScale.w(12))
        headline = tr("record_history.headline.one_field", field=only_field) if only_field else card_headline(card)
        top.addWidget(self._title(main, headline), 1)
        if main.when:
            when = label(ltr(format_time(main.when)), SMALL, color=MUTED, wrap=False)
            when.setToolTip(format_date_time(main.when))
            top.addWidget(when, 0, Qt.AlignTop)
        lay.addLayout(top)
        who = main.user_name + (f" · {main.user_role}" if main.user_role else "")
        lay.addWidget(label(line(who), SMALL, color=MUTED))

        self._body_box = QVBoxLayout()
        self._body_box.setContentsMargins(0, ScreenScale.h(8), 0, 0)
        self._body_box.setSpacing(ScreenScale.h(8))
        lay.addLayout(self._body_box)

        # Adds and deletes fold their values: what matters in a history is
        # what changed. Edits show theirs at once.
        values = sum(len(e.changes) for e in card.entries)
        self._foldable = not only_field and values > 0 and (
            main.action_kind in ("create", "delete", "restore") or len(card.entries) > 1)
        self._opened = opened and self._foldable
        self._toggle = QPushButton()
        self._toggle.setFlat(True)
        self._toggle.setCursor(Qt.PointingHandCursor)
        self._toggle.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        self._toggle.setStyleSheet(f"QPushButton {{ color: {LINK}; background: transparent; border: none; padding: 2px 0; }}"
                                   "QPushButton:hover { text-decoration: underline; }")
        self._toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._toggle.clicked.connect(self._flip)
        self._values = values
        row = QHBoxLayout()
        row.addWidget(self._toggle)       # parent first: a lone button would show as a window
        row.addStretch(1)
        lay.addLayout(row)
        self._toggle.setVisible(self._foldable)

        for text in (main.cause_text, main.conflict_text):
            if text:
                note = label(line(text), BODY, color=CAUSE_FG)
                note.setStyleSheet(f"color: {CAUSE_FG}; background: {CAUSE_BG}; border: none; border-radius: 8px;"
                                   f" padding: {ScreenScale.h(6)}px {ScreenScale.w(12)}px;")
                lay.addSpacing(ScreenScale.h(6))
                lay.addWidget(note)
        self._body: Optional[QWidget] = None
        self._fill()

    def _title(self, entry: HistoryEntry, headline: str, sub: bool = False) -> QLabel:
        color = ACTION_COLOR.get(entry.action_kind, ACTION_COLOR["update"])
        kind = esc(entity_name(entry.entity_type))
        if entry.identifier:
            name_text = ident(entry.identifier)
            if entry.record_link:
                target = link_html(entry.record_link[0], entry.record_link[1], name_text, entry.identifier)
            else:
                target = f'<span style="font-weight:600;">{esc(name_text)}</span>'
        else:
            target = ""
        sep = "&nbsp;·&nbsp;" if headline != entry.action_label else "&nbsp;"
        body = (f'<span style="color:{color}; font-weight:700;">{esc(headline)}</span>'
                f'<span style="color:{TEXT};">{sep}{kind}&nbsp;{target}</span>')
        lbl = rich(dir_mark() + body, BODY if sub else HEAD, self._on_link)
        if entry.record_link:
            lbl.setToolTip(tr("record_history.open_record", entity=entity_name(entry.record_link[0])))
        return lbl

    def _flip(self):
        self._opened = not self._opened
        self._fill()
        self._on_toggle(self.card.main.id, self._opened, self)

    def _fill(self):
        if self._body is not None:
            self._body_box.removeWidget(self._body)
            self._body.hide()
            self._body.deleteLater()
            self._body = None
        if self._foldable:
            self._toggle.setText(tr("record_history.values.hide") if self._opened
                                 else tr("record_history.values.show", count=self._values))
            if not self._opened:
                return
        body = self._build_body()
        if body is not None:
            self._body = body
            self._body_box.addWidget(body)

    def _build_body(self) -> Optional[QWidget]:
        card, main = self.card, self.card.main
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(ScreenScale.h(8))
        shown = 0
        entries = [main] + [e for e in card.entries if e is not main]
        for entry in entries:
            changes = [c for c in entry.changes if not self._only or c.label == self._only]
            if self._only and not changes:
                continue
            if entry is not main and len(card.entries) > 1:
                v.addWidget(self._title(entry, entry.action_label, sub=True))
            if not changes:
                continue
            single = len(changes) == 1 and changes[0].show_old and changes[0].show_new
            v.addWidget(inline_change(changes[0], self._on_link) if single else change_table(changes, self._on_link))
            shown += 1
        if not shown and len(card.entries) <= 1:
            box.deleteLater()
            return None
        return box


class DayMark(QLabel):
    """A day of the list ('اليوم', 'أمس', '22/12/2026'); the rail draws its ring."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        self.setStyleSheet("color: #475569; background: transparent; border: none;")
        self.setAlignment(_align())
        self.setContentsMargins(0, ScreenScale.h(8), 0, ScreenScale.h(2))


class Timeline(QWidget):
    """Days and cards along a vertical rail on the start side."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rail_w = max(26, ScreenScale.w(34))
        self.lay = QVBoxLayout(self)
        self.lay.setSpacing(ScreenScale.h(10))
        self.apply_direction()

    def apply_direction(self):
        side = self.rail_w
        left, right = (0, side) if is_rtl() else (side, 0)
        self.lay.setContentsMargins(left, 0, right, 0)

    def event(self, ev):
        if ev.type() == QEvent.LayoutRequest:
            self.update()
        return super().event(ev)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.update()

    def paintEvent(self, _ev):
        widgets = [self.lay.itemAt(i).widget() for i in range(self.lay.count())]
        widgets = [w for w in widgets if w is not None and w.isVisible() and isinstance(w, (DayMark, EventCard))]
        if not widgets:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x = self.width() - self.rail_w / 2 if is_rtl() else self.rail_w / 2
        top = widgets[0].y() + ScreenScale.h(14)
        bottom = widgets[-1].y() + min(widgets[-1].height(), ScreenScale.h(30))
        p.setPen(QPen(QColor(RAIL), 2))
        p.drawLine(int(x), int(top), int(x), int(bottom))
        for w in widgets:
            if isinstance(w, DayMark):
                cy = w.y() + w.height() / 2 + ScreenScale.h(3)
                p.setPen(QPen(QColor(DAY_RING), 2))
                p.setBrush(QColor(PAGE_BG))
                r = 6
            else:
                cy = w.y() + ScreenScale.h(25)
                p.setPen(QPen(QColor(PAGE_BG), 4))
                p.setBrush(QColor(w.dot_color))
                r = 6
            p.drawEllipse(QRectF(x - r, cy - r, 2 * r, 2 * r))
        p.end()


# ---------------------------------------------------------------- states

_ICONS = {
    "none": '<svg viewBox="0 0 72 72" fill="none" stroke="#3890DF" stroke-width="2.5" stroke-linecap="round">'
            '<circle cx="36" cy="36" r="26" stroke="#CFE0F5"/><path d="M36 22v14l9 6"/></svg>',
    "period": '<svg viewBox="0 0 72 72" fill="none" stroke="#3890DF" stroke-width="2.5" stroke-linecap="round">'
              '<rect x="14" y="18" width="44" height="38" rx="6" stroke="#CFE0F5"/>'
              '<path d="M14 30h44M26 12v10M46 12v10M30 44h12"/></svg>',
    "lock": '<svg viewBox="0 0 72 72" fill="none" stroke="#9A5B00" stroke-width="2.5" stroke-linecap="round">'
            '<rect x="18" y="32" width="36" height="26" rx="6" stroke="#F0D9AE"/>'
            '<path d="M26 32v-7a10 10 0 0 1 20 0v7M36 42v6"/></svg>',
    "network": '<svg viewBox="0 0 72 72" fill="none" stroke="#B42318" stroke-width="2.5" stroke-linecap="round">'
               '<path d="M14 30a32 32 0 0 1 44 0" stroke="#F5C9C4"/>'
               '<path d="M22 39a20 20 0 0 1 28 0M30 48a8 8 0 0 1 12 0M20 20l32 32"/></svg>',
}


def svg_pixmap(svg: str, size: int) -> QPixmap:
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.fill(Qt.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    p = QPainter(pm)
    renderer.render(p)
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


class EmptyView(QFrame):
    """Icon, a sentence, a hint and, when it helps, one action."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("history_empty")
        self.setStyleSheet(f"QFrame#history_empty {{ background: #FFFFFF; border: 1px dashed #C9DAEE; border-radius: 18px; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(ScreenScale.w(24), ScreenScale.h(44), ScreenScale.w(24), ScreenScale.h(44))
        v.setSpacing(ScreenScale.h(8))
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setStyleSheet("background: transparent; border: none;")
        v.addWidget(self._icon)
        self._title = label("", HEAD, FontManager.WEIGHT_BOLD, TITLE)
        self._title.setAlignment(Qt.AlignCenter)
        v.addWidget(self._title)
        self._text = label("", BODY, color=MUTED)
        self._text.setAlignment(Qt.AlignCenter)
        v.addWidget(self._text)
        self._button = QPushButton()
        self._button.setCursor(Qt.PointingHandCursor)
        self._button.setFixedHeight(ScreenScale.h(42))
        self._button.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        self._button.setStyleSheet(f"QPushButton {{ color: {LINK}; background: #FFFFFF; border: 1px solid {Colors.PRIMARY_BLUE};"
                                   f" border-radius: 10px; padding: 0 {ScreenScale.w(20)}px; }}"
                                   "QPushButton:hover { background: #EAF3FD; }")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._button)       # parent first
        row.addStretch(1)
        v.addSpacing(ScreenScale.h(8))
        v.addLayout(row)
        self._button.hide()
        self._action = None
        self._button.clicked.connect(lambda: self._action and self._action())

    def show_state(self, icon: str, title: str, text: str, action_text: str = "", action=None):
        self._icon.setPixmap(svg_pixmap(_ICONS.get(icon, _ICONS["none"]), ScreenScale.h(72)))
        self._title.setText(title)
        self._text.setText(text)
        self._action = action
        self._button.setText(action_text)
        self._button.setVisible(bool(action_text and action))


class Skeleton(QWidget):
    """Three grey cards while the history loads: the page keeps its shape."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(ScreenScale.h(380))
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, ev):
        self._timer.start()
        super().showEvent(ev)

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def _tick(self):
        self._phase = (self._phase + 0.04) % 2.0
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pulse = 0.55 + 0.45 * abs(1.0 - self._phase)
        bar = QColor("#E3EBF5")
        bar.setAlphaF(pulse)
        card_h = ScreenScale.h(110)
        gap = ScreenScale.h(12)
        w = self.width()
        for i in range(3):
            y = i * (card_h + gap)
            path = QPainterPath()
            path.addRoundedRect(QRectF(0.5, y + 0.5, w - 1, card_h), 14, 14)
            p.setPen(QPen(QColor(BORDER), 1))
            p.setBrush(QColor("#FFFFFF"))
            p.drawPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(bar)
            pad = ScreenScale.w(18)
            for j, (frac, bh) in enumerate(((0.45, 14), (0.25, 10), (0.7, 12))):
                bw = (w - 2 * pad) * frac
                bx = w - pad - bw if is_rtl() else pad
                by = y + ScreenScale.h(18) + j * ScreenScale.h(28)
                p.drawRoundedRect(QRectF(bx, by, bw, ScreenScale.h(bh)), 5, 5)
        p.end()
