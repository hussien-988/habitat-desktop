# -*- coding: utf-8 -*-
"""Change history page (سجل التغييرات).

One page for every history, opened by the «سجل التغييرات» button of the
survey, property unit and claim details. Backend contract:
docs/AuditTrail_Desktop_Guide.md (GET /api/v1/{kind}/{id}/history).

Layout, top to bottom:
- header: Back, the trail (the screen it was opened from > سجل التغييرات >
  records opened since), the record's name;
- summary strip: how many changes, the latest (who, when), since when, and
  the period;
- the changes along a timeline (the only part that scrolls) beside a fixed
  column of filters: who made the changes, the fields changed most, and
  the related records (each opens its own history on this page).

The whole history of a record is loaded once; period, employee and field
filter it at once on the desktop. A person, claim or unit named anywhere on
the page opens its own history here; Back, Esc, the mouse back button or the
trail return to the previous one at the same place in the list, then to the
screen the page was opened from.

refresh(data), data = {
    "scope": "survey" | "record",
    "ids": {...}                                  (survey: persons, claims, unit, households)
    "kind", "record_id", "identifier"             (record)
    "kind", "identifier" also name a survey (kind "Survey"): the page title,
    "origin_kind", "origin_identifier": the first trail step, the screen it
        was opened from (titles are built here, so they follow the language),
    "related": [(identifier, kind, record_id), ...]   records shown beside the list,
}
"""

import html
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QCursor, QIcon, QKeySequence
from PyQt5.QtWidgets import (
    QBoxLayout, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QShortcut, QSizePolicy, QVBoxLayout, QWidget,
)

from controllers.record_history_controller import (
    ERR_FORBIDDEN, ERR_NETWORK, ERR_NOT_FOUND, ERR_UNSUPPORTED, RecordHistoryController,
)
from services.api_worker import ApiWorker
from services.record_history_format import (
    HistoryCard, build_entry, counted, day_label, entity_name, field_counts, format_date_only,
    group_by_day, group_cards, ident, in_period, line, ltr, people_counts, record_title,
    related_records, when_label,
)
from services.translation_manager import get_layout_direction, is_rtl, tr
from ui.components.icon import Icon
from ui.components.record_history_widgets import (
    BODY, BORDER, HEAD, LINK, MUTED, PAGE_BG, PAGE_TITLE, SCROLLBAR, SMALL, TEXT, TITLE, Chip, DayMark, EmptyView,
    EventCard, FlowLayout, ScrollContent, Skeleton, Timeline, label, refit_scroll, reveal_in_scroll,
)
from ui.design_system import PageDimensions, ScreenScale
from ui.font_utils import FontManager, create_font
from utils.logger import get_logger

logger = get_logger(__name__)

_PERIODS = ("all", "today", "week", "month")
_BATCH = 30               # cards drawn at once; "عرض المزيد" draws the next ones
_MAX_WIDTH = 1500         # the page stops growing on very wide screens
_NARROW = 900             # below this width the filters go above the list
_COMPACT = 1150           # below this width the filter column is narrower


@dataclass
class _View:
    """One opened history: the first one, or a record opened from it."""
    scope: str                       # survey | record
    kind: str = ""
    record_id: str = ""
    identifier: str = ""
    ids: Dict[str, object] = field(default_factory=dict)
    items: List[dict] = field(default_factory=list)
    loaded: bool = False
    error: str = ""
    partial: bool = False
    period: str = "all"
    who: str = ""
    field_name: str = ""
    limit: int = _BATCH
    opened: Set[str] = field(default_factory=set)
    scroll: int = 0


class RecordHistoryPage(QWidget):
    back_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctrl = RecordHistoryController()
        self._data: Dict = {}
        self._stack: List[_View] = []
        self._seq = 0
        self._workers: List[ApiWorker] = []
        self._cards: List[HistoryCard] = []
        self._mode = ""
        self._shell: Optional[QWidget] = None
        self._root = QHBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._build()
        esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        esc.setContext(Qt.WidgetWithChildrenShortcut)
        esc.activated.connect(self.go_back)

    # ------------------------------------------------------------ build

    def _build(self):
        if self._shell is not None:
            self._root.removeWidget(self._shell)
            self._shell.hide()
            self._shell.deleteLater()
        self.setLayoutDirection(get_layout_direction())
        # The page stack paints every plain child widget with its own colour;
        # here plain containers stay transparent (cards and boxes keep theirs).
        self.setStyleSheet(f"QWidget {{ background: transparent; }}"
                           f" RecordHistoryPage {{ background: {PAGE_BG}; }}")
        self.setAttribute(Qt.WA_StyledBackground, True)

        shell = QWidget()
        shell.setMaximumWidth(_MAX_WIDTH)
        main = QVBoxLayout(shell)
        main.setContentsMargins(PageDimensions.content_padding_h(), ScreenScale.h(22),
                                PageDimensions.content_padding_h(), 0)
        main.setSpacing(ScreenScale.h(16))
        main.addWidget(self._build_header())
        main.addWidget(self._build_strip())

        # Qt mirrors a left-to-right box in Arabic: the list sits on the
        # start side, the filters on the end side, as in the mockup.
        self._body = QBoxLayout(QBoxLayout.LeftToRight)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(ScreenScale.w(22))
        self._body.addWidget(self._build_list(), 1)
        self._body.addWidget(self._build_side(), 0)
        main.addLayout(self._body, 1)

        self._root.addStretch(0)
        self._root.addWidget(shell, 1)
        self._root.addStretch(0)
        self._shell = shell
        self._mode = ""
        self._apply_mode()

    def _build_header(self) -> QWidget:
        header = QWidget()
        row = QHBoxLayout(header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(ScreenScale.w(14))
        back = QPushButton()
        # same back button as the details screens
        back.setFixedSize(ScreenScale.h(40), ScreenScale.h(40))
        back.setCursor(QCursor(Qt.PointingHandCursor))
        back.setToolTip(tr("record_history.back"))
        back.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFFFFF, stop:1 #F0F4FA);
                border: 1.5px solid rgba(56, 144, 223, 0.2); border-radius: 12px;
                color: #3890DF; font-size: 16px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EFF6FF, stop:1 #DBEAFE);
                border: 1.5px solid rgba(56, 144, 223, 0.4);
            }
            QPushButton:pressed { background: #DBEAFE; }
        """)
        pix = Icon.load_pixmap("arrow_back", 16)
        if pix and not pix.isNull():
            back.setIcon(QIcon(pix))
        else:
            back.setText("\u2190")
        back.clicked.connect(self.go_back)
        row.addWidget(back, 0, Qt.AlignTop)

        titles = QVBoxLayout()
        titles.setSpacing(ScreenScale.h(2))
        self._trail_box = QWidget()
        self._trail = FlowLayout(self._trail_box, ScreenScale.w(6), ScreenScale.h(2))
        titles.addWidget(self._trail_box)
        self._title = label("", PAGE_TITLE, FontManager.WEIGHT_BOLD, TITLE)
        titles.addWidget(self._title)
        row.addLayout(titles, 1)
        return header

    def _build_strip(self) -> QWidget:
        strip = QFrame()
        strip.setObjectName("history_strip")
        strip.setStyleSheet(f"QFrame#history_strip {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 16px; }}")
        self._strip_grid = QGridLayout(strip)
        self._strip_grid.setContentsMargins(ScreenScale.w(20), ScreenScale.h(14), ScreenScale.w(20), ScreenScale.h(14))
        self._strip_grid.setHorizontalSpacing(ScreenScale.w(24))
        self._strip_grid.setVerticalSpacing(ScreenScale.h(12))

        count_box = QWidget()
        cv = QVBoxLayout(count_box)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        self._count = label("—", 26, FontManager.WEIGHT_BOLD, TITLE, wrap=False)   # the one display number
        self._count_note = label("", BODY, color=MUTED, wrap=False)
        cv.addWidget(self._count)
        cv.addWidget(self._count_note)
        self._last = self._stat(tr("record_history.page.latest"))
        self._since = self._stat(tr("record_history.page.since"))

        self._seg = QFrame()
        self._seg.setObjectName("history_seg")
        self._seg.setStyleSheet(f"""
            QFrame#history_seg {{ background: #EEF3F9; border: none; border-radius: 12px; }}
            QFrame#history_seg QPushButton {{ color: #475569; background: transparent; border: none;
                border-radius: 9px; padding: 0 {ScreenScale.w(14)}px; }}
            QFrame#history_seg QPushButton:hover {{ color: {LINK}; }}
            QFrame#history_seg QPushButton:checked {{ color: {LINK}; background: #FFFFFF; font-weight: 600; }}
        """)
        sh = QHBoxLayout(self._seg)
        sh.setContentsMargins(4, 4, 4, 4)
        sh.setSpacing(4)
        self._period_group = QButtonGroup(self)
        self._period_buttons: Dict[str, QPushButton] = {}
        for key in _PERIODS:
            btn = QPushButton(tr(f"record_history.period.{key}"))
            btn.setCheckable(True)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setFixedHeight(ScreenScale.h(38))
            btn.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
            btn.clicked.connect(lambda _c=False, k=key: self._set_period(k))
            self._period_group.addButton(btn)
            self._period_buttons[key] = btn
            sh.addWidget(btn, 1)
        self._strip_parts = (count_box, self._last[0], self._since[0])
        self._seps = [self._sep(), self._sep()]
        return strip

    def _stat(self, caption: str):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(ScreenScale.h(2))
        v.addWidget(label(caption, BODY, color=MUTED, wrap=False))
        value = label("—", HEAD, FontManager.WEIGHT_BOLD, TEXT, wrap=False)
        v.addWidget(value)
        return box, value

    @staticmethod
    def _sep() -> QFrame:
        sep = QFrame()
        sep.setFixedWidth(1)
        sep.setStyleSheet("background: #E6EDF5; border: none;")
        return sep

    def _place_strip(self, narrow: bool):
        """One line when it fits; the period goes under the numbers when narrow."""
        grid = self._strip_grid
        for w in list(self._strip_parts) + self._seps + [self._seg]:
            grid.removeWidget(w)
        count_box, last_box, since_box = self._strip_parts
        for col in range(7):
            grid.setColumnStretch(col, 0)
        grid.addWidget(count_box, 0, 0)
        grid.addWidget(self._seps[0], 0, 1)
        grid.addWidget(last_box, 0, 2)
        grid.addWidget(self._seps[1], 0, 3)
        grid.addWidget(since_box, 0, 4)
        if narrow:
            grid.setColumnStretch(5, 1)
            grid.addWidget(self._seg, 1, 0, 1, 6)
        else:
            grid.setColumnStretch(5, 1)
            grid.addWidget(self._seg, 0, 6, Qt.AlignVCenter)

    def _build_list(self) -> QWidget:
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"QScrollArea {{ background: {PAGE_BG}; border: none; }}" + SCROLLBAR)
        content = ScrollContent()
        content.setObjectName("history_list_content")
        content.setStyleSheet(f"QWidget#history_list_content {{ background: {PAGE_BG}; }}")
        v = QVBoxLayout(content)
        side = ScreenScale.w(12)            # room for the scrollbar only
        v.setContentsMargins(side if is_rtl() else 0, 0, 0 if is_rtl() else side, ScreenScale.h(28))
        v.setSpacing(ScreenScale.h(10))

        self._notice = label("", BODY, color="#9A5B00")
        self._notice.hide()
        v.addWidget(self._notice)
        # One of the three shows at a time; hidden ones take no height
        # (a QStackedWidget would keep the height of the tallest).
        self._skeleton = Skeleton()
        self._empty = EmptyView()
        self._timeline = Timeline()
        self._current_state = None
        for w in (self._skeleton, self._empty, self._timeline):
            v.addWidget(w)
            w.hide()
        self._more = QPushButton()
        self._more.setCursor(QCursor(Qt.PointingHandCursor))
        self._more.setFixedHeight(ScreenScale.h(44))
        self._more.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        self._more.setStyleSheet(f"QPushButton {{ color: {LINK}; background: #FFFFFF; border: 1px solid #CFE0F5;"
                                 f" border-radius: 10px; padding: 0 {ScreenScale.w(22)}px; }}"
                                 "QPushButton:hover { background: #EAF3FD; }")
        self._more.clicked.connect(self._show_more)
        self._more.setFocusPolicy(Qt.NoFocus)     # hidden after the last page: no focus jump down the page
        v.addWidget(self._more, 0, Qt.AlignHCenter)
        self._more.hide()
        v.addStretch(1)
        self._scroll.setWidget(content)
        return self._scroll

    def _box(self, title: str):
        box = QFrame()
        box.setObjectName("history_box")
        box.setStyleSheet(f"QFrame#history_box {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 16px; }}")
        v = QVBoxLayout(box)
        v.setContentsMargins(ScreenScale.w(16), ScreenScale.h(14), ScreenScale.w(16), ScreenScale.h(14))
        v.setSpacing(ScreenScale.h(10))
        v.addWidget(label(title, HEAD, FontManager.WEIGHT_BOLD, TITLE))
        return box, v

    def _build_side(self) -> QWidget:
        self._side = QScrollArea()
        self._side.setWidgetResizable(True)
        self._side.setFrameShape(QFrame.NoFrame)
        self._side.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._side.setStyleSheet(f"QScrollArea {{ background: {PAGE_BG}; border: none; }}" + SCROLLBAR)
        holder = ScrollContent()
        holder.setObjectName("history_side_content")
        holder.setStyleSheet(f"QWidget#history_side_content {{ background: {PAGE_BG}; }}")
        self._side_lay = QBoxLayout(QBoxLayout.TopToBottom, holder)
        self._side_lay.setContentsMargins(0, 0, 0, ScreenScale.h(24))
        self._side_lay.setSpacing(ScreenScale.h(14))

        self._people_box, lay = self._box(tr("record_history.page.people"))
        self._people_holder = QWidget()
        self._people = FlowLayout(self._people_holder)
        lay.addWidget(self._people_holder)
        self._fields_box, lay = self._box(tr("record_history.page.fields"))
        self._fields_holder = QWidget()
        self._fields = FlowLayout(self._fields_holder)
        lay.addWidget(self._fields_holder)
        self._related_box, lay = self._box(tr("record_history.page.related"))
        self._related = QVBoxLayout()
        self._related.setSpacing(0)
        lay.addLayout(self._related)
        for box in (self._people_box, self._fields_box, self._related_box):
            self._side_lay.addWidget(box)

        self._clear = QPushButton(tr("record_history.filter.clear"))
        self._clear.setFlat(True)
        self._clear.setCursor(QCursor(Qt.PointingHandCursor))
        self._clear.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        self._clear.setStyleSheet(f"QPushButton {{ color: {LINK}; background: transparent; border: none; text-decoration: underline; }}")
        self._clear.clicked.connect(self._clear_filters)
        self._clear.setFocusPolicy(Qt.NoFocus)    # hidden once cleared: no focus jump down the page
        self._side_lay.addWidget(self._clear, 0, Qt.AlignLeft if is_rtl() else Qt.AlignRight)
        self._clear.hide()
        self._side_lay.addStretch(1)
        self._side_tail = self._side_lay.count() - 1
        self._side.setWidget(holder)
        return self._side

    # ------------------------------------------------------------ responsive

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._apply_mode()
        refit_scroll(self._scroll)
        refit_scroll(self._side)

    def showEvent(self, ev):
        super().showEvent(ev)
        refit_scroll(self._scroll)
        refit_scroll(self._side)

    def _apply_mode(self):
        width = self.width()
        mode = "narrow" if width < _NARROW else "compact" if width < _COMPACT else "wide"
        if mode == self._mode:
            return
        self._mode = mode
        self._place_strip(mode == "narrow")
        if mode == "narrow":
            # filters in one row above the list; the list keeps the height
            self._body.setDirection(QBoxLayout.TopToBottom)
            self._body.removeWidget(self._side)
            self._body.insertWidget(0, self._side, 0)
            self._side_lay.setDirection(QBoxLayout.LeftToRight)
            self._side.setMinimumWidth(0)
            self._side.setMaximumWidth(16777215)
            self._related_box.hide()
            for box in (self._people_box, self._fields_box):
                self._side_lay.setStretchFactor(box, 1)       # the boxes share the width
            self._side_lay.setStretch(self._side_tail, 0)
        else:
            self._body.setDirection(QBoxLayout.LeftToRight)
            self._body.removeWidget(self._side)
            self._body.addWidget(self._side, 0)
            self._side_lay.setDirection(QBoxLayout.TopToBottom)
            self._side.setMinimumHeight(0)
            self._side.setMaximumHeight(16777215)
            for box in (self._people_box, self._fields_box):
                self._side_lay.setStretchFactor(box, 0)
            self._side_lay.setStretch(self._side_tail, 1)
            self._side.setFixedWidth(ScreenScale.w(300) if mode == "wide" else ScreenScale.w(250))
            self._related_box.setVisible(self._related.count() > 0)
        self._fit_side()
        refit_scroll(self._scroll)

    def _fit_side(self):
        """Above the list (narrow) the filters take the height they need,
        up to a limit, so the list keeps most of the screen."""
        def fit():
            if self._mode != "narrow":
                return
            holder = self._side.widget()
            need = holder.heightForWidth(max(1, self._side.viewport().width() or self.width()))
            self._side.setFixedHeight(max(ScreenScale.h(60), min(need, ScreenScale.h(200))))
        QTimer.singleShot(0, fit)

    # ------------------------------------------------------------ data

    def refresh(self, data=None):
        """navigate_to() calls this; without data (coming back) nothing changes."""
        if not data:
            return
        self._data = dict(data)
        scope = data.get("scope") or "record"
        view = _View(scope=scope, kind=data.get("kind") or "", record_id=str(data.get("record_id") or ""),
                     identifier=data.get("identifier") or "", ids=dict(data.get("ids") or {}))
        self._stack = [view]
        self._load(view)

    @property
    def _view(self) -> Optional[_View]:
        return self._stack[-1] if self._stack else None

    def _load(self, view: _View):
        self._seq += 1
        token = self._seq
        view.loaded, view.error, view.items = False, "", []
        self._render()
        if view.scope == "survey":
            worker = ApiWorker(self._ctrl.load_survey_history, view.ids)
        else:
            worker = ApiWorker(self._ctrl.load_record_history, view.kind, view.record_id)
        worker.finished.connect(lambda result, t=token, v=view: self._on_loaded(t, v, result))
        worker.error.connect(lambda _msg, t=token, v=view: self._on_failed(t, v, "unknown"))
        self._workers = [w for w in self._workers if not w.isFinished()] + [worker]
        worker.start()

    def _on_loaded(self, token: int, view: _View, result):
        if token != self._seq or view is not self._view:
            return
        if not result.success:
            self._on_failed(token, view, (result.errors or ["unknown"])[0])
            return
        view.items = (result.data or {}).get("items") or []
        view.partial = bool((result.data or {}).get("partial"))
        view.loaded = True
        self._render()

    def _on_failed(self, token: int, view: _View, code: str):
        if token != self._seq or view is not self._view:
            return
        view.loaded, view.error = True, code
        self._render()

    # ------------------------------------------------------------ navigation

    def open_link(self, href: str):
        """href = 'Kind|id|identifier' from a card or the related records."""
        parts = href.split("|", 2)
        if len(parts) < 2 or not parts[1]:
            return
        kind, rid = parts[0], parts[1]
        current = self._view
        if current and current.scope == "record" and current.kind == kind and current.record_id.lower() == rid.lower():
            return
        if current:
            current.scroll = self._scroll.verticalScrollBar().value()
        view = _View(scope="record", kind=kind, record_id=rid,
                     identifier=html.unescape(parts[2]) if len(parts) > 2 else "")
        self._stack.append(view)
        self._load(view)

    def go_back(self):
        if len(self._stack) <= 1:
            self.back_requested.emit()
            return
        self._seq += 1                      # late answers of the left history are ignored
        self._stack.pop()
        self._render(restore_scroll=True)

    def _go_to(self, index: int):
        while len(self._stack) > index + 1:
            self._stack.pop()
        self._seq += 1
        self._render(restore_scroll=True)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.BackButton:
            self.go_back()
            return
        super().mousePressEvent(ev)

    # ------------------------------------------------------------ filters

    def _set_period(self, key: str):
        view = self._view
        if view and view.period != key:
            view.period, view.limit = key, _BATCH
            self._render()

    def _set_who(self, name: str):
        view = self._view
        if view:
            view.who = "" if view.who == name else name
            view.limit = _BATCH
            self._render()

    def _set_field(self, name: str):
        view = self._view
        if view:
            view.field_name = "" if view.field_name == name else name
            view.limit = _BATCH
            self._render()

    def _clear_filters(self):
        view = self._view
        if view:
            view.period, view.who, view.field_name, view.limit = "all", "", "", _BATCH
            self._render()

    def _show_more(self):
        view = self._view
        if view:
            scroll = self._scroll.verticalScrollBar().value()
            view.limit += _BATCH
            self._render()
            QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(scroll))

    # ------------------------------------------------------------ render

    def _show_state(self, widget: QWidget):
        for w in (self._skeleton, self._empty, self._timeline):
            if w is not widget:
                w.hide()
        widget.show()
        self._current_state = widget
        if widget is not self._timeline:
            self._clear_layout(self._timeline.lay)

    def current_state(self) -> Optional[QWidget]:
        return self._current_state

    def _origin_text(self) -> str:
        """First trail step, built in the current language."""
        data = self._data
        if data.get("origin_key"):
            return tr(data["origin_key"])
        if data.get("origin_kind"):
            return record_title(data["origin_kind"], data.get("origin_identifier") or "")
        return data.get("origin") or ""

    def _render(self, restore_scroll: bool = False):
        view = self._view
        if view is None:
            return
        self._render_header()
        current = (view.kind, view.record_id) if view.scope == "record" else None
        self._cards = group_cards([build_entry(it, current=current) for it in view.items])
        in_time = [c for c in self._cards if in_period(c, view.period)]
        shown = [c for c in in_time
                 if (not view.who or c.main.user_name == view.who)
                 and (not view.field_name or view.field_name in c.fields())]
        filtered = view.period != "all" or bool(view.who) or bool(view.field_name)

        for key, btn in self._period_buttons.items():
            btn.setChecked(key == view.period)
        self._render_strip(view, shown, filtered)
        self._render_side(view, in_time, filtered)
        self._notice.setText(line(tr("record_history.partial")))
        self._notice.setVisible(view.loaded and view.partial and not view.error)

        if not view.loaded:
            self._show_state(self._skeleton)
            self._more.hide()
        elif view.error:
            self._show_error(view.error)
        elif not self._cards:
            self._empty.show_state("none", tr("record_history.empty.none"), tr("record_history.empty.none_hint"))
            self._show_state(self._empty)
            self._more.hide()
        elif not shown:
            self._empty.show_state("period", tr("record_history.empty.filtered"),
                                   tr("record_history.empty.filtered_hint"),
                                   tr("record_history.filter.clear"), self._clear_filters)
            self._show_state(self._empty)
            self._more.hide()
        else:
            self._fill_timeline(view, shown)
            self._show_state(self._timeline)
        refit_scroll(self._scroll)
        target = view.scroll if restore_scroll else (self._scroll.verticalScrollBar().value() if view.loaded else 0)
        QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(target))

    def _render_header(self):
        self._clear_layout(self._trail)
        steps = []
        origin = self._origin_text()
        if origin:
            steps.append((origin, -1))
        steps.append((tr("record_history.page.title"), 0))
        for i, v in enumerate(self._stack[1:], start=1):
            steps.append((record_title(v.kind, v.identifier), i))
        last = len(steps) - 1
        for n, (text, index) in enumerate(steps):
            if n == last:
                lbl = label(line(text), BODY, FontManager.WEIGHT_SEMIBOLD, TEXT, wrap=False)
                self._trail.addWidget(lbl)
                break
            link = QPushButton(line(text))
            link.setFlat(True)
            link.setCursor(QCursor(Qt.PointingHandCursor))
            link.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
            link.setStyleSheet(f"QPushButton {{ color: {LINK}; background: transparent; border: none; padding: 0; }}"
                               "QPushButton:hover { text-decoration: underline; }")
            if index < 0:
                link.clicked.connect(self.back_requested.emit)
            else:
                link.clicked.connect(lambda _c=False, i=index: self._go_to(i))
            self._trail.addWidget(link)
            self._trail.addWidget(label("‹" if is_rtl() else "›", BODY, color=MUTED, wrap=False))
        self._title.setText(line(record_title(self._view.kind, self._view.identifier)))

    def _render_strip(self, view: _View, shown: List[HistoryCard], filtered: bool):
        if not view.loaded or view.error:
            self._count.setText("…" if not view.loaded else "—")
            self._count_note.setText("")
            self._last[1].setText("—")
            self._since[1].setText("—")
            return
        total = len(self._cards)
        self._count.setText(str(len(shown) if filtered else total))
        self._count_note.setText(tr("record_history.page.of_total", total=total) if filtered
                                 else counted("record_history.page.changes", total) if total else "")
        newest = next((c for c in self._cards if c.when), None)
        oldest = next((c for c in reversed(self._cards) if c.when), None)
        if newest:
            self._last[1].setText(line(f"{newest.main.user_name} · {when_label(newest.when)}"))
        else:
            self._last[1].setText("—")
        self._since[1].setText(ltr(format_date_only(oldest.when.date())) if oldest else "—")

    def _render_side(self, view: _View, cards: List[HistoryCard], filtered: bool):
        self._clear_layout(self._people)
        self._clear_layout(self._fields)
        self._clear_layout(self._related)
        ready = view.loaded and not view.error and bool(self._cards)
        for name, count in people_counts(cards) if ready else []:
            chip = Chip(name, count, self._people_holder)
            chip.setChecked(name == view.who)
            chip.clicked.connect(lambda _c=False, n=name: self._set_who(n))
            self._people.addWidget(chip)
        fields = field_counts(cards) if ready else []
        if view.field_name and view.field_name not in [f for f, _n in fields]:
            fields.append((view.field_name, 0))
        for name, count in fields:
            chip = Chip(name, count, self._fields_holder)
            chip.setChecked(name == view.field_name)
            chip.clicked.connect(lambda _c=False, n=name: self._set_field(n))
            self._fields.addWidget(chip)
        self._people_box.setVisible(self._people.count() > 0)
        self._fields_box.setVisible(self._fields.count() > 0)

        related = []
        if len(self._stack) == 1:
            related = list(self._data.get("related") or [])
        seen = {str(r[2]).lower() for r in related}
        current = view.record_id.lower() if view.scope == "record" else ""
        for r in related_records(self._cards) if ready else []:
            if r[2].lower() not in seen:
                seen.add(r[2].lower())
                related.append(r)
        related = [r for r in related if r[2] and str(r[2]).lower() != current]
        for i, (identifier, kind, rid) in enumerate(related[:12]):
            self._related.addWidget(self._related_row(identifier, kind, rid, i == 0))
        self._related_box.setVisible(bool(related) and self._mode != "narrow")
        self._clear.setVisible(filtered)
        self._side.setVisible(ready or bool(related))
        refit_scroll(self._side)
        self._fit_side()

    def _related_row(self, identifier: str, kind: str, rid: str, first: bool) -> QPushButton:
        btn = QPushButton()
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setToolTip(tr("record_history.open_record", entity=entity_name(kind)))
        btn.setMinimumHeight(ScreenScale.h(44))
        border = "none" if first else f"1px solid #EEF2F6"
        btn.setStyleSheet(f"QPushButton {{ background: transparent; border: none; border-top: {border}; }}"
                          "QPushButton:hover { background: #F4F8FD; }")
        h = QHBoxLayout(btn)
        h.setContentsMargins(ScreenScale.w(2), 0, ScreenScale.w(2), 0)
        h.addWidget(label(line(ident(identifier)), BODY, FontManager.WEIGHT_SEMIBOLD, LINK, wrap=False), 1)
        h.addWidget(label(entity_name(kind), SMALL, color=MUTED, wrap=False), 0)
        for lbl in btn.findChildren(QLabel):
            lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        btn.clicked.connect(lambda _c=False, k=kind, r=rid, n=identifier: self.open_link(f"{k}|{r}|{n}"))
        return btn

    def _fill_timeline(self, view: _View, shown: List[HistoryCard]):
        self._clear_layout(self._timeline.lay)
        part = shown[:view.limit]
        for day, day_cards in group_by_day(part):
            self._timeline.lay.addWidget(DayMark(day_label(day) if day else "—", self._timeline))
            for card in day_cards:
                key = card.main.id
                widget = EventCard(card, self.open_link, key in view.opened, self._on_card_toggled,
                                   only_field=view.field_name, parent=self._timeline)
                self._timeline.lay.addWidget(widget)
        self._timeline.lay.addStretch(1)      # spare height stays under the last card
        rest = len(shown) - len(part)
        self._more.setText(tr("record_history.more", count=min(rest, _BATCH)))
        self._more.setVisible(rest > 0)
        self._timeline.update()

    def _on_card_toggled(self, key: str, opened: bool, widget: QWidget):
        view = self._view
        if view is not None:
            (view.opened.add if opened else view.opened.discard)(key)
        reveal_in_scroll(self._scroll, widget, opened)

    def _show_error(self, code: str):
        if code == ERR_FORBIDDEN:
            self._empty.show_state("lock", tr("record_history.error.forbidden"), tr("record_history.error.forbidden_hint"))
        elif code == ERR_NETWORK:
            self._empty.show_state("network", tr("record_history.error.network"), tr("record_history.error.network_hint"),
                                   tr("record_history.retry"), lambda: self._load(self._view))
        elif code == ERR_NOT_FOUND:
            self._empty.show_state("none", tr("record_history.error.not_found"), "")
        elif code == ERR_UNSUPPORTED:
            self._empty.show_state("none", tr("record_history.error.unsupported"), "")
        else:
            self._empty.show_state("network", tr("record_history.error.unknown"), "",
                                   tr("record_history.retry"), lambda: self._load(self._view))
        self._show_state(self._empty)
        self._more.hide()

    @staticmethod
    def _clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    # ------------------------------------------------------------ app hooks

    def update_language(self, is_arabic=True):
        self._build()
        if self._stack:
            self._render()

    def reset(self):
        """Logout: nothing of the last user stays on the page."""
        self._seq += 1
        self._data, self._stack = {}, []
        self._build()
