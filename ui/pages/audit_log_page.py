# -*- coding: utf-8 -*-
"""System audit log page (سجلات المراجعة), Administrator and Data Manager.

Gives the same results as the audit logs of the web dashboard: the same
three sections, requests, filters, names and details; drawn in the style of
the change history page (cards, the same type scale, responsive).

- نظرة عامة: four figures, the last activity and security events, the most
  active users and the mix of actions over 7 days;
- سجل النشاط: every action, filtered by date, entity type, action type,
  result and user name, 50 a page;
- الأحداث الأمنية: the same without entity and action type, with quick
  filters (today, 7 days, failed logins, permission changes).

A line opens in place on its details (the dashboard's dialog content). The
full log of a building, unit, person or claim opens the change history
page; of any other entity, its log list on this page.
"""

from typing import Callable, Dict, List, Optional

from PyQt5.QtCore import QDate, QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QCursor, QIcon, QPainter, QKeySequence
from PyQt5.QtWidgets import (
    QCalendarWidget, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
    QShortcut, QSizePolicy, QVBoxLayout, QWidget,
)

from controllers.audit_log_controller import AuditLogController
from controllers.record_history_controller import ERR_FORBIDDEN, ERR_NETWORK
from services.api_worker import ApiWorker
from services.audit_log_format import (
    ACTION_TYPES, ENTITY_TYPES, LOGIN_FAILED, MIX_PALETTE, PACKAGE_STATUS_COLORS, PERMISSION_CHANGES,
    action_code_label, action_color, action_label, change_lines, change_reason, date_bound_utc,
    day_start_utc, display_identifier, entity_label, local_text, package_status_label,
    package_status_name, role_text, summary, user_text,
)
from services.record_history_format import RECORD_KINDS, line, ltr
from services.translation_manager import get_layout_direction, is_rtl, tr
from ui.components.icon import Icon
from ui.components.record_history_widgets import (
    BODY, BORDER, HEAD, LINK, MUTED, PAGE_BG, PAGE_TITLE, SCROLLBAR, SMALL, TEXT, TITLE, EmptyView,
    FlowLayout, ScrollContent, Skeleton, esc, label, refit_scroll, reveal_in_scroll, rich,
)
from ui.components.rtl_combo import RtlCombo
from ui.design_system import PageDimensions, ScreenScale
from ui.font_utils import FontManager, create_font
from utils.logger import get_logger

logger = get_logger(__name__)

_SECTIONS = ("overview", "activity", "security")
_PAGE_SIZES = (10, 20, 50, 100)
_MAX_WIDTH = 1500
_TWO_COLUMNS = 1100       # the dashboard's breakpoint for its two-column grids

_BADGE = {
    "green": ("#E8F7EE", "#15803D"), "blue": ("#EAF3FD", "#1F5FAD"), "yellow": ("#FEF9E7", "#A16207"),
    "orange": ("#FFF3E6", "#C2410C"), "red": ("#FDECEC", "#B42318"), "gray": ("#F1F5F9", "#475569"),
    "purple": ("#F3EEFC", "#6D28D9"),
}

_FIELD_SHEET = f"""
    QLineEdit, QComboBox {{
        background: #FFFFFF; border: 1px solid #CFDCEB; border-radius: 10px;
        padding: 0 {ScreenScale.w(10)}px; color: {TEXT};
    }}
    QLineEdit:focus, QComboBox:focus {{ border-color: #3890DF; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox QAbstractItemView {{
        background: #FFFFFF; border: 1px solid #C9DAEE; outline: none;
        selection-background-color: #EAF3FD; selection-color: {TEXT};
    }}
"""


def _card(name: str = "audit_card", radius: int = 16) -> QFrame:
    frame = QFrame()
    frame.setObjectName(name)
    frame.setStyleSheet(f"QFrame#{name} {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: {radius}px; }}")
    return frame


def _badge(text: str, color: str) -> QLabel:
    bg, fg = _BADGE.get(color, _BADGE["gray"])
    lbl = QLabel(text)
    lbl.setFont(create_font(size=SMALL, weight=FontManager.WEIGHT_SEMIBOLD))
    lbl.setStyleSheet(f"QLabel {{ background: {bg}; color: {fg}; border: none; border-radius: 10px;"
                      f" padding: 2px {ScreenScale.w(10)}px; }}")
    lbl.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return lbl


def _link_button(text: str, on_click: Callable) -> QPushButton:
    btn = QPushButton(text)
    btn.setFlat(True)
    btn.setCursor(QCursor(Qt.PointingHandCursor))
    btn.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
    btn.setStyleSheet(f"QPushButton {{ color: {LINK}; background: transparent; border: none; padding: 2px 0; }}"
                      "QPushButton:hover { text-decoration: underline; }")
    btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    btn.clicked.connect(on_click)
    return btn


def _button(text: str, primary: bool, on_click: Callable) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(QCursor(Qt.PointingHandCursor))
    btn.setFixedHeight(ScreenScale.h(40))
    btn.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
    if primary:
        sheet = (f"QPushButton {{ color: #FFFFFF; background: #3890DF; border: none; border-radius: 10px;"
                 f" padding: 0 {ScreenScale.w(20)}px; }} QPushButton:hover {{ background: #2A7BC9; }}")
    else:
        sheet = (f"QPushButton {{ color: {LINK}; background: #FFFFFF; border: 1px solid #CFDCEB; border-radius: 10px;"
                 f" padding: 0 {ScreenScale.w(18)}px; }} QPushButton:hover {{ background: #EAF3FD; }}"
                 f" QPushButton:disabled {{ color: #A0AEC0; border-color: #E2E8F0; }}")
    btn.setStyleSheet(sheet)
    btn.clicked.connect(on_click)
    return btn


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def _scroll_area() -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setStyleSheet(f"QScrollArea {{ background: {PAGE_BG}; border: none; }}" + SCROLLBAR)
    return area


# ---------------------------------------------------------------- inputs

class DateField(QFrame):
    """A date that may stay empty; the calendar opens in a bordered popup."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._date: Optional[QDate] = None
        self.setObjectName("date_field")
        self.setFixedHeight(ScreenScale.h(40))
        self.setStyleSheet(f"QFrame#date_field {{ background: #FFFFFF; border: 1px solid #CFDCEB; border-radius: 10px; }}")
        h = QHBoxLayout(self)
        h.setContentsMargins(ScreenScale.w(10), 0, ScreenScale.w(6), 0)
        h.setSpacing(ScreenScale.w(4))
        self._text = QPushButton()
        self._text.setFlat(True)
        self._text.setCursor(QCursor(Qt.PointingHandCursor))
        self._text.setFont(create_font(size=BODY))
        self._text.setStyleSheet(f"QPushButton {{ color: {TEXT}; background: transparent; border: none; text-align: right; }}")
        self._text.clicked.connect(self._open)
        h.addWidget(self._text, 1)
        self._x = QPushButton("×")
        self._x.setFlat(True)
        self._x.setCursor(QCursor(Qt.PointingHandCursor))
        self._x.setFixedSize(ScreenScale.h(24), ScreenScale.h(24))
        self._x.setStyleSheet(f"QPushButton {{ color: {MUTED}; background: transparent; border: none; font-size: 16px; }}"
                              "QPushButton:hover { color: #B42318; }")
        self._x.clicked.connect(lambda: self.set_date(None))
        h.addWidget(self._x)
        self._popup = None
        self.set_date(None)

    def date(self) -> Optional[QDate]:
        return self._date

    def set_date(self, value: Optional[QDate]):
        self._date = value if value is not None and value.isValid() else None
        self._text.setText(ltr(self._date.toString("dd/MM/yyyy")) if self._date else "dd/mm/yyyy")
        self._text.setStyleSheet(f"QPushButton {{ color: {TEXT if self._date else '#94A3B8'}; background: transparent;"
                                 f" border: none; text-align: {'right' if is_rtl() else 'left'}; }}")
        self._x.setVisible(self._date is not None)

    def _open(self):
        popup = QFrame(self, Qt.Popup)
        popup.setObjectName("date_popup")
        popup.setStyleSheet("QFrame#date_popup { background: #FFFFFF; border: 1px solid #C9DAEE; border-radius: 0px; }")
        v = QVBoxLayout(popup)
        v.setContentsMargins(4, 4, 4, 4)
        cal = QCalendarWidget()
        cal.setGridVisible(False)
        cal.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        cal.setLayoutDirection(get_layout_direction())
        cal.setSelectedDate(self._date or QDate.currentDate())
        cal.setMaximumDate(QDate.currentDate().addYears(1))

        def chosen(d):
            self.set_date(d)
            popup.close()
        cal.clicked.connect(chosen)
        cal.activated.connect(chosen)
        v.addWidget(cal)
        popup.adjustSize()
        x = self.width() - popup.width() if is_rtl() else 0
        popup.move(self.mapToGlobal(QPoint(x, self.height() + 4)))
        self._popup = popup
        popup.show()


class Field(QWidget):
    """A caption above a control (the dashboard's outlined fields)."""

    def __init__(self, caption: str, control: QWidget, width: int, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(ScreenScale.h(4))
        v.addWidget(label(caption, SMALL, FontManager.WEIGHT_SEMIBOLD, MUTED, wrap=False))
        v.addWidget(control)
        self._w = width
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(self._w, super().sizeHint().height())


def _combo(items) -> RtlCombo:
    combo = RtlCombo()
    combo.setFixedHeight(ScreenScale.h(40))
    combo.setFont(create_font(size=BODY))
    combo.setStyleSheet(_FIELD_SHEET)
    combo.addItem(tr("audit_log.filter.all"), None)
    for text, value in items:
        combo.addItem(text, value)
    return combo


class FilterBar(QFrame):
    """Dates, entity type, action type, result and user name; Apply / Reset."""

    def __init__(self, with_types: bool, on_apply: Callable, parent=None):
        super().__init__(parent)
        self.setObjectName("audit_filters")
        self.setStyleSheet(f"QFrame#audit_filters {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 14px; }}")
        self._on_apply = on_apply
        flow = FlowLayout(self, ScreenScale.w(12), ScreenScale.h(10))
        flow.setContentsMargins(ScreenScale.w(16), ScreenScale.h(12), ScreenScale.w(16), ScreenScale.h(12))
        self.from_date = DateField()
        self.to_date = DateField()
        flow.addWidget(Field(tr("audit_log.filter.from"), self.from_date, ScreenScale.w(170)))
        flow.addWidget(Field(tr("audit_log.filter.to"), self.to_date, ScreenScale.w(170)))
        self.entity = self.action = None
        if with_types:
            self.entity = _combo([(entity_label(t), t) for t in ENTITY_TYPES])
            self.action = _combo([(action_code_label(c), c) for c in ACTION_TYPES])
            flow.addWidget(Field(tr("audit_log.filter.entity"), self.entity, ScreenScale.w(190)))
            flow.addWidget(Field(tr("audit_log.filter.action"), self.action, ScreenScale.w(190)))
        self.result = _combo([(tr(f"audit_log.result.{r}"), r) for r in ("Success", "Failed", "Partial")])
        flow.addWidget(Field(tr("audit_log.filter.result"), self.result, ScreenScale.w(160)))
        self.user = QLineEdit()
        self.user.setPlaceholderText(tr("audit_log.filter.user_ph"))
        self.user.setFixedHeight(ScreenScale.h(40))
        self.user.setFont(create_font(size=BODY))
        self.user.setStyleSheet(_FIELD_SHEET)
        self.user.returnPressed.connect(self._apply)
        flow.addWidget(Field(tr("audit_log.filter.user"), self.user, ScreenScale.w(230)))
        buttons = QWidget()
        bh = QHBoxLayout(buttons)
        bh.setContentsMargins(0, ScreenScale.h(20), 0, 0)
        bh.setSpacing(ScreenScale.w(8))
        bh.addWidget(_button(tr("audit_log.filter.apply"), True, self._apply))
        self._reset = _button(tr("audit_log.filter.reset"), False, self._reset_clicked)
        bh.addWidget(self._reset)
        buttons.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        flow.addWidget(buttons)
        for w in (self.from_date, self.to_date):
            w._x.clicked.connect(self._sync_reset)
        for combo in (self.entity, self.action, self.result):
            if combo is not None:
                combo.currentIndexChanged.connect(self._sync_reset)
        self.user.textChanged.connect(self._sync_reset)
        self._sync_reset()

    def value(self) -> Dict:
        q: Dict = {}
        if self.from_date.date():
            q["fromDate"] = date_bound_utc(self.from_date.date(), False)
        if self.to_date.date():
            q["toDate"] = date_bound_utc(self.to_date.date(), True)
        if self.entity is not None and self.entity.currentData():
            q["entityType"] = self.entity.currentData()
        if self.action is not None and self.action.currentData() is not None:
            q["actionType"] = self.action.currentData()
        if self.result.currentData():
            q["actionResult"] = self.result.currentData()
        if self.user.text().strip():
            q["usernameContains"] = self.user.text().strip()
        return q

    def _sync_reset(self, *_):
        self._reset.setEnabled(bool(self.value()))

    def _apply(self):
        self._sync_reset()
        self._on_apply(self.value())

    def _reset_clicked(self):
        had = bool(self.value())
        self.from_date.set_date(None)
        self.to_date.set_date(None)
        for combo in (self.entity, self.action, self.result):
            if combo is not None:
                combo.setCurrentIndex(0)
        self.user.clear()
        self._sync_reset()
        if had:                      # Reset on an empty form changes nothing
            self._on_apply({})

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_reset()


# ---------------------------------------------------------------- one log line

class _MetaCell(QFrame):
    """A caption and a value of the details; a fixed width in the flow."""

    def __init__(self, width: int, parent=None):
        super().__init__(parent)
        self._w = width
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(self._w, super().sizeHint().height())


class LogCard(QFrame):
    """A log line; opens in place on the content of the dashboard's dialog."""

    def __init__(self, log: dict, page: "AuditLogPage", parent=None):
        super().__init__(parent)
        self.log = log
        self._page = page
        self._opened = False
        self._details: Optional[QWidget] = None
        failed = log.get("actionResult") == "Failed"
        self.setObjectName("log_card")
        border = "#F5C2C0" if failed else BORDER
        self.setStyleSheet(f"QFrame#log_card {{ background: #FFFFFF; border: 1px solid {border}; border-radius: 14px; }}")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        v = QVBoxLayout(self)
        v.setContentsMargins(ScreenScale.w(16), ScreenScale.h(12), ScreenScale.w(16), ScreenScale.h(12))
        v.setSpacing(ScreenScale.h(4))

        self._head = QWidget()
        self._head.setCursor(QCursor(Qt.PointingHandCursor))
        head = QHBoxLayout(self._head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(ScreenScale.w(12))
        dot = QLabel()
        size = ScreenScale.h(12)
        dot.setFixedSize(size, size)
        dot.setStyleSheet(f"background: {action_color(log.get('actionType'))}; border: none; border-radius: {size // 2}px;")
        head.addWidget(dot, 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(ScreenScale.h(3))
        first = FlowLayout(None, ScreenScale.w(8), ScreenScale.h(4))
        first_box = QWidget()
        first_box.setLayout(first)
        first.addWidget(label(action_label(log) or "—", HEAD, FontManager.WEIGHT_BOLD, TITLE, wrap=False))
        etype = log.get("entityType") or ""
        if etype:
            pill = entity_label(etype)
            ident = display_identifier(log.get("entityIdentifier"))
            if ident:
                pill += " · " + ltr(ident)
            first.addWidget(_badge(line(pill), "blue"))
        if failed:
            first.addWidget(_badge(tr("audit_log.badge.failed"), "red"))
        if log.get("isSecuritySensitive"):
            first.addWidget(_badge(tr("audit_log.badge.sensitive"), "orange"))
        texts.addWidget(first_box)
        who = user_text(log)
        role = role_text(log)
        meta = " · ".join(p for p in (who, role) if p)
        if meta:
            texts.addWidget(label(line(meta), SMALL, color=MUTED))
        head.addLayout(texts, 1)
        when = label(local_text(log.get("timestamp")), SMALL, color=MUTED, wrap=False)
        head.addWidget(when, 0, Qt.AlignTop)
        self._chev = label(self._arrow(False), BODY, FontManager.WEIGHT_BOLD, "#94A3B8", wrap=False)
        head.addWidget(self._chev, 0, Qt.AlignTop)
        v.addWidget(self._head)
        self._body = QVBoxLayout()
        self._body.setContentsMargins(0, 0, 0, 0)
        v.addLayout(self._body)
        self._head.mouseReleaseEvent = self._clicked

    @staticmethod
    def _arrow(opened: bool) -> str:
        return "▾" if opened else ("◂" if is_rtl() else "▸")

    def _clicked(self, ev):
        if ev.button() == Qt.LeftButton:
            self.toggle()

    def toggle(self):
        self._opened = not self._opened
        self._chev.setText(self._arrow(self._opened))
        if self._opened:
            self._details = self._build_details()
            self._body.addWidget(self._details)
        elif self._details is not None:
            self._body.removeWidget(self._details)
            self._details.hide()
            self._details.deleteLater()
            self._details = None
        self._page.card_toggled(self, self._opened)

    # -- details (the dashboard's dialog) --

    def _build_details(self) -> QWidget:
        log = self.log
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, ScreenScale.h(10), 0, ScreenScale.h(2))
        v.setSpacing(ScreenScale.h(12))
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet("background: #EDF2F7; border: none;")
        v.addWidget(rule)
        text = summary(log)
        if text:
            v.addWidget(label(line(text), BODY, color="#475569"))

        cells = QWidget()
        grid = FlowLayout(cells, ScreenScale.w(12), ScreenScale.h(10))
        number = log.get("auditLogNumber")
        if number is not None:
            grid.addWidget(self._cell(tr("audit_log.detail.number"), ltr(f"#{number}")))
        grid.addWidget(self._cell(tr("audit_log.detail.time"), local_text(log.get("timestamp"), seconds=True)))
        success = log.get("actionResult") == "Success"
        grid.addWidget(self._cell(tr("audit_log.detail.result"), None,
                                  _badge(tr("audit_log.result.Success") if success else tr("audit_log.result.Failed"),
                                         "green" if success else "red")))
        if log.get("entityType"):
            grid.addWidget(self._cell(tr("audit_log.detail.entity"), entity_label(log["entityType"])))
        ident = display_identifier(log.get("entityIdentifier"))
        if ident:
            grid.addWidget(self._cell(tr("audit_log.detail.identifier"), ltr(ident)))
        if log.get("sourceApplication"):
            grid.addWidget(self._cell(tr("audit_log.detail.source"), log["sourceApplication"]))
        if log.get("correlationId"):
            grid.addWidget(self._cell(tr("audit_log.detail.correlation"), ltr(str(log["correlationId"])), wide=True))
        v.addWidget(cells)

        tags = [t for t, on in ((_badge(tr("audit_log.detail.sensitive"), "red"), log.get("isSecuritySensitive")),
                                (_badge(tr("audit_log.detail.legal"), "purple"), log.get("requiresLegalRetention"))) if on]
        if tags:
            row = QHBoxLayout()
            row.setSpacing(ScreenScale.w(8))
            for t in tags:
                row.addWidget(t)
            row.addStretch(1)
            v.addLayout(row)

        if log.get("entityType") == "ImportPackage" and log.get("entityId"):
            self._package_row = QHBoxLayout()
            self._package_row.setSpacing(ScreenScale.w(10))
            self._package_row.addWidget(label(tr("audit_log.detail.package_status"), SMALL,
                                              FontManager.WEIGHT_SEMIBOLD, MUTED, wrap=False))
            self._package_row.addStretch(1)
            v.addLayout(self._package_row)
            self._page.load_package(str(log["entityId"]), self)

        decision = log.get("conflictDecision") or {}
        if decision:
            v.addWidget(self._decision(decision))

        lines = change_lines(log)
        if lines:
            v.addWidget(label(tr("audit_log.detail.changes"), BODY, FontManager.WEIGHT_BOLD, TITLE))
            v.addWidget(self._changes(lines))

        reason = change_reason(log)
        if reason:
            v.addWidget(label(tr("audit_log.detail.reason"), BODY, FontManager.WEIGHT_BOLD, TITLE))
            r = label(reason, BODY, color=TEXT)
            r.setStyleSheet(f"color: {TEXT}; background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px;"
                            f" padding: {ScreenScale.h(8)}px {ScreenScale.w(12)}px;")
            v.addWidget(r)

        if log.get("errorMessage"):
            err = QFrame()
            err.setObjectName("err_box")
            err.setStyleSheet("QFrame#err_box { background: #FEF2F2; border: 1px solid #FBD5D5; border-radius: 10px; }")
            ev = QVBoxLayout(err)
            ev.setContentsMargins(ScreenScale.w(12), ScreenScale.h(8), ScreenScale.w(12), ScreenScale.h(8))
            ev.addWidget(label(tr("audit_log.detail.error"), BODY, FontManager.WEIGHT_BOLD, "#B42318"))
            msg = label(str(log["errorMessage"]), SMALL, color="#7F1D1D")
            msg.setAlignment(Qt.AlignLeft | Qt.AlignAbsolute)
            msg.setLayoutDirection(Qt.LeftToRight)
            msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
            ev.addWidget(msg)
            v.addWidget(err)

        actions = QHBoxLayout()
        actions.setSpacing(ScreenScale.w(10))
        self._package_btn = None
        if log.get("entityType") == "ImportPackage" and log.get("entityId"):
            self._package_btn = _button(tr("audit_log.detail.package_details"), False,
                                        lambda: self._page.package_requested.emit(str(log["entityId"])))
            self._package_btn.hide()
            actions.addWidget(self._package_btn)
        if log.get("entityType") and log.get("entityId"):
            actions.addWidget(_button(tr("audit_log.detail.entity_history"), False,
                                      lambda: self._page.open_entity(log)))
        actions.addStretch(1)
        v.addLayout(actions)
        return box

    def show_package(self, package: dict):
        """Current status of the package (its log line always reads 'success')."""
        if self._details is None:
            return
        name = package_status_name(package)
        if not name:
            return
        self._package_row.insertWidget(1, _badge(package_status_label(name), PACKAGE_STATUS_COLORS.get(name, "gray")))
        if self._package_btn is not None:
            key = {"ValidationFailed": "package_errors", "Quarantined": "package_quarantine"}.get(name, "package_details")
            self._package_btn.setText(tr(f"audit_log.detail.{key}"))
            self._package_btn.show()

    @staticmethod
    def _cell(caption: str, value: Optional[str], widget: QWidget = None, wide: bool = False) -> QWidget:
        cell = _MetaCell(ScreenScale.w(420 if wide else 200))
        cell.setObjectName("meta_cell")
        cell.setStyleSheet("QFrame#meta_cell { background: #F8FAFC; border: 1px solid #EDF2F7; border-radius: 10px; }")
        c = QVBoxLayout(cell)
        c.setContentsMargins(ScreenScale.w(12), ScreenScale.h(8), ScreenScale.w(12), ScreenScale.h(8))
        c.setSpacing(ScreenScale.h(3))
        c.addWidget(label(caption, SMALL, FontManager.WEIGHT_SEMIBOLD, MUTED, wrap=False))
        if widget is not None:
            c.addWidget(widget)
        else:
            c.addWidget(label(value or "—", BODY, FontManager.WEIGHT_SEMIBOLD, TEXT, wrap=False))
        return cell

    @staticmethod
    def _decision(d: dict) -> QWidget:
        frame = QFrame()
        frame.setObjectName("decision_box")
        frame.setStyleSheet("QFrame#decision_box { background: #F5F1FD; border: 1px solid #E4DAFA; border-radius: 10px; }")
        g = QGridLayout(frame)
        g.setContentsMargins(ScreenScale.w(12), ScreenScale.h(8), ScreenScale.w(12), ScreenScale.h(8))
        g.setHorizontalSpacing(ScreenScale.w(14))
        g.setVerticalSpacing(ScreenScale.h(6))
        g.setColumnStretch(1, 1)
        action = (d.get("actionNameAr") if is_rtl() else d.get("actionName")) or d.get("actionName") or "—"
        rows = [("action", action, True), ("reason", (d.get("reason") or "").strip() or "—", False)]
        if (d.get("notes") or "").strip():
            rows.append(("notes", d["notes"].strip(), False))
        if d.get("firstEntityIdentifier"):
            rows.append(("first", d["firstEntityIdentifier"], False))
        if d.get("secondEntityIdentifier"):
            rows.append(("second", d["secondEntityIdentifier"], False))
        for i, (key, value, strong) in enumerate(rows):
            g.addWidget(label(tr(f"audit_log.decision.{key}"), SMALL, FontManager.WEIGHT_SEMIBOLD, "#5B3A9E", wrap=False), i, 0, Qt.AlignTop)
            g.addWidget(label(line(str(value)), BODY, FontManager.WEIGHT_BOLD if strong else FontManager.WEIGHT_MEDIUM, TEXT), i, 1)
        return frame

    @staticmethod
    def _changes(lines) -> QWidget:
        table = QFrame()
        table.setObjectName("changes_table")
        table.setStyleSheet(f"QFrame#changes_table {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; }}")
        g = QGridLayout(table)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(0)
        for col, share in enumerate((32, 34, 34)):
            g.setColumnStretch(col, share)

        def cell(lbl, css):
            lbl.setStyleSheet(f"QLabel {{ {css} padding: {ScreenScale.h(7)}px {ScreenScale.w(10)}px; }}")
            lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
            return lbl

        for col, key in enumerate(("field", "old", "new")):
            g.addWidget(cell(label(tr(f"audit_log.col.{key}"), SMALL, FontManager.WEIGHT_SEMIBOLD, MUTED),
                             f"color: {MUTED}; background: #F4F8FC; border: none;"), 0, col)
        for row, ch in enumerate(lines, start=1):
            rule = "background: transparent; border: none; border-top: 1px solid #EDF2F7;"
            g.addWidget(cell(label(ch.label, BODY, FontManager.WEIGHT_SEMIBOLD, TITLE), f"color: {TITLE}; {rule}"), row, 0)
            if ch.location_edit:
                g.addWidget(cell(label(ch.new, BODY, FontManager.WEIGHT_SEMIBOLD, "#15803D"), f"color: #15803D; {rule}"),
                            row, 1, 1, 2)
                continue
            mark = "\u200f" if is_rtl() else "\u200e"
            g.addWidget(cell(rich(mark + f'<span style="color:#B45309;">{esc(ch.old)}</span>', BODY), rule), row, 1)
            g.addWidget(cell(rich(mark + f'<span style="color:#15803D; font-weight:600;">{esc(ch.new)}</span>', BODY), rule), row, 2)
        return table


# ---------------------------------------------------------------- pager

class Pager(QWidget):
    """'عرض 1–50 من 1,234 سجل' · rows · first / previous / numbers / next / last."""

    def __init__(self, on_page: Callable, on_size: Callable, parent=None):
        super().__init__(parent)
        self._on_page, self._on_size = on_page, on_size
        self._flow = FlowLayout(self, ScreenScale.w(16), ScreenScale.h(8))

    def set_state(self, page: int, size: int, total: int, pages: int):
        _clear(self._flow)
        start = 0 if total == 0 else (page - 1) * size + 1
        end = min(page * size, total)
        info = label(tr("audit_log.pager.info", start=f"{start:,}", end=f"{end:,}", total=f"{total:,}"),
                     BODY, color="#475569", wrap=False)
        self._flow.addWidget(info)
        sizes = QWidget()
        sh = QHBoxLayout(sizes)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(ScreenScale.w(6))
        sh.addWidget(label(tr("audit_log.pager.rows"), BODY, color="#475569", wrap=False))
        combo = RtlCombo()
        combo.setFixedSize(ScreenScale.w(76), ScreenScale.h(36))
        combo.setFont(create_font(size=BODY))
        combo.setStyleSheet(_FIELD_SHEET)
        for s in _PAGE_SIZES:
            combo.addItem(str(s), s)
        combo.setCurrentIndex(_PAGE_SIZES.index(size) if size in _PAGE_SIZES else 2)
        combo.currentIndexChanged.connect(lambda _i, c=combo: self._on_size(c.currentData()))
        sh.addWidget(combo)
        sizes.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._flow.addWidget(sizes)

        nav = QWidget()
        nh = QHBoxLayout(nav)
        nh.setContentsMargins(0, 0, 0, 0)
        nh.setSpacing(ScreenScale.w(4))
        rtl = is_rtl()
        arrows = (("»" if rtl else "«", 1, "first"), ("›" if rtl else "‹", page - 1, "prev"))
        for text, target, key in arrows:
            nh.addWidget(self._nav(text, target, page > 1, tr(f"audit_log.pager.{key}")))
        for p in self._visible(page, pages):
            if p < 0:
                nh.addWidget(label("…", BODY, color=MUTED, wrap=False))
            else:
                nh.addWidget(self._nav(str(p), p, p != page, "", active=p == page))
        for text, target, key in (("‹" if rtl else "›", page + 1, "next"), ("«" if rtl else "»", pages, "last")):
            nh.addWidget(self._nav(text, target, page < pages, tr(f"audit_log.pager.{key}")))
        nav.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._flow.addWidget(nav)

    @staticmethod
    def _visible(page: int, pages: int) -> List[int]:
        if pages <= 7:
            return list(range(1, pages + 1))
        out = [1]
        lo, hi = max(2, page - 1), min(pages - 1, page + 1)
        if lo > 2:
            out.append(-1)
        out.extend(range(lo, hi + 1))
        if hi < pages - 1:
            out.append(-1)
        out.append(pages)
        return out

    def _nav(self, text: str, target: int, enabled: bool, tip: str, active: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setFixedSize(ScreenScale.h(36), ScreenScale.h(36))
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
        btn.setToolTip(tip)
        if active:
            sheet = "QPushButton { color: #FFFFFF; background: #3890DF; border: none; border-radius: 9px; }"
        else:
            sheet = (f"QPushButton {{ color: {TEXT}; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 9px; }}"
                     "QPushButton:hover { background: #EAF3FD; } QPushButton:disabled { color: #CBD5E1; }")
        btn.setStyleSheet(sheet)
        btn.setEnabled(enabled or active)
        if enabled:
            btn.clicked.connect(lambda _c=False, t=target: self._on_page(t))
        return btn


# ---------------------------------------------------------------- sections

class ListSection(QWidget):
    """سجل النشاط or الأحداث الأمنية."""

    _QUICK = (("all", {}), ("today", None), ("week", None), ("failed", {"actionType": LOGIN_FAILED}),
              ("perms", {"actionType": list(PERMISSION_CHANGES)}))

    def __init__(self, page: "AuditLogPage", security: bool, parent=None):
        super().__init__(parent)
        self._page = page
        self.security = security
        self.filters: Dict = {}
        self.quick: Optional[str] = None
        self.page_number, self.page_size = 1, 50
        self.loaded = False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(ScreenScale.h(14))
        self._chips: Dict[str, QPushButton] = {}
        if security:
            holder = QWidget()
            flow = FlowLayout(holder, ScreenScale.w(8), ScreenScale.h(8))
            for key, _ in self._QUICK:
                chip = QPushButton(tr(f"audit_log.quick.{key}"))
                chip.setCheckable(True)
                chip.setCursor(QCursor(Qt.PointingHandCursor))
                chip.setFixedHeight(ScreenScale.h(36))
                chip.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
                chip.setStyleSheet(f"QPushButton {{ color: #334155; background: #FFFFFF; border: 1px solid {BORDER};"
                                   f" border-radius: {ScreenScale.h(18)}px; padding: 0 {ScreenScale.w(14)}px; }}"
                                   "QPushButton:hover { border-color: #A9CBEF; }"
                                   f"QPushButton:checked {{ color: #FFFFFF; background: {LINK}; border-color: {LINK}; }}")
                chip.clicked.connect(lambda _c=False, k=key: self.set_quick(k))
                flow.addWidget(chip)
                self._chips[key] = chip
            v.addWidget(holder)
        self.bar = FilterBar(not security, self.apply_filters)
        v.addWidget(self.bar)
        self.skeleton = Skeleton()
        self.empty = EmptyView()
        self.rows = QWidget()
        self.rows_lay = QVBoxLayout(self.rows)
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(ScreenScale.h(8))
        self.pager = Pager(self.go_page, self.set_size)
        for w in (self.skeleton, self.empty, self.rows, self.pager):
            v.addWidget(w)
            w.hide()
        v.addStretch(1)

    def query(self) -> Dict:
        q = dict(self.filters)
        if self.security:
            q = {k: v for k, v in q.items() if k in ("fromDate", "toDate", "usernameContains", "actionResult")}
            if self.quick == "today":
                q["fromDate"] = day_start_utc(0)
            elif self.quick == "week":
                q["fromDate"] = day_start_utc(7)
            elif self.quick:
                q.update(dict(self._QUICK)[self.quick])
        q["pageNumber"], q["pageSize"] = self.page_number, self.page_size
        return q

    def apply_filters(self, value: Dict):
        self.filters = value
        self.quick = None
        self.page_number = 1
        self.reload()

    def set_quick(self, key: str):
        self.quick = None if key == self.quick else key
        self.page_number = 1
        self.reload()

    def go_page(self, number: int):
        self.page_number = number
        self.reload(to_top=True)

    def set_size(self, size: int):
        self.page_size, self.page_number = size, 1
        self.reload(to_top=True)

    def reload(self, to_top: bool = False):
        for key, chip in self._chips.items():
            chip.setChecked(key == self.quick)
        if not self.rows_lay.count():
            self._show(self.skeleton)
        self._page.load_list(self, to_top)

    def _show(self, *widgets):
        for w in (self.skeleton, self.empty, self.rows, self.pager):
            w.setVisible(w in widgets)

    def show_result(self, data: Dict):
        self.loaded = True
        _clear(self.rows_lay)
        items = data.get("items") or []
        for log in items:
            self.rows_lay.addWidget(LogCard(log, self._page, self.rows))
        if not items:
            key = "security_list" if self.security else "list"
            self.empty.show_state("none", tr(f"audit_log.empty.{key}"), tr(f"audit_log.empty.{key}_msg"))
            self._show(self.empty)
            return
        self.pager.set_state(self.page_number, self.page_size, data.get("total") or 0, data.get("pages") or 1)
        self._show(self.rows, self.pager)

    def show_error(self, code: str):
        self.loaded = False
        _clear(self.rows_lay)
        self._page.error_state(self.empty, code, self.reload)
        self._show(self.empty)


class StatTile(QFrame):
    def __init__(self, caption: str, value: int, sub: str, color: str, flag: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("stat_tile")
        self.setStyleSheet(f"QFrame#stat_tile {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 16px; }}")
        h = QHBoxLayout(self)
        h.setContentsMargins(ScreenScale.w(16), ScreenScale.h(14), ScreenScale.w(16), ScreenScale.h(14))
        h.setSpacing(ScreenScale.w(14))
        bar = QFrame()
        bar.setFixedWidth(ScreenScale.w(5))
        bar.setStyleSheet(f"background: {color}; border: none; border-radius: 2px;")
        h.addWidget(bar)
        v = QVBoxLayout()
        v.setSpacing(ScreenScale.h(2))
        v.addWidget(label(caption, BODY, FontManager.WEIGHT_SEMIBOLD, "#475569"))
        row = QHBoxLayout()
        row.setSpacing(ScreenScale.w(8))
        row.addWidget(label(f"{value:,}", 24, FontManager.WEIGHT_BOLD, TITLE, wrap=False))
        if flag:
            row.addWidget(_badge(flag, "red"), 0, Qt.AlignVCenter)
        row.addStretch(1)
        v.addLayout(row)
        if sub:
            v.addWidget(label(sub, SMALL, color=MUTED))
        h.addLayout(v, 1)


class OverviewSection(QWidget):
    def __init__(self, page: "AuditLogPage", parent=None):
        super().__init__(parent)
        self._page = page
        self.loaded = False
        self.data: Dict = {}
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(ScreenScale.h(18))
        self.skeleton = Skeleton()
        self.empty = EmptyView()
        self.body = QWidget()
        self.grid = QGridLayout(self.body)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(ScreenScale.w(16))
        self.grid.setVerticalSpacing(ScreenScale.h(16))
        for w in (self.skeleton, self.empty, self.body):
            self.v.addWidget(w)
            w.hide()
        self.v.addStretch(1)
        self._columns = 0

    def show_loading(self):
        if not self.loaded:
            self.skeleton.show()
            self.empty.hide()
            self.body.hide()

    def show_error(self, code: str):
        self.skeleton.hide()
        self.body.hide()
        self._page.error_state(self.empty, code, self._page.reload_current)
        self.empty.show()

    def show_data(self, data: Dict):
        self.loaded = True
        self.data = data
        self.skeleton.hide()
        self.empty.hide()
        self._columns = 0
        self.relayout(force=True)
        self.body.show()

    def relayout(self, force: bool = False):
        if not self.data:
            return
        width = self.width() or self._page.width()
        tiles = 4 if width >= _TWO_COLUMNS else 2 if width >= 640 else 1
        cols = 2 if width >= _TWO_COLUMNS else 1
        key = tiles * 10 + cols
        if key == self._columns and not force:
            return
        self._columns = key
        _clear(self.grid)
        d = self.data
        stats = (
            StatTile(tr("audit_log.stat.today"), d["today_actions"], tr("audit_log.stat.today_sub"), "#3890DF"),
            StatTile(tr("audit_log.stat.logins"), d["logins"], tr("audit_log.stat.users", count=d["unique_users"]), "#27AE60"),
            StatTile(tr("audit_log.stat.failed_logins"), d["failed_logins"], "", "#E74C3C",
                     tr("audit_log.stat.high") if d["failed_logins"] > 10 else ""),
            StatTile(tr("audit_log.stat.failed_actions"), d["failed_actions"], tr("audit_log.stat.failed_actions_sub"), "#F39C12"),
        )
        row = 0
        for i, tile in enumerate(stats):
            r, c = divmod(i, tiles)
            self.grid.addWidget(tile, r, c * (4 // tiles), 1, 4 // tiles)
            row = r
        row += 1
        boxes = (
            self._list_box(tr("audit_log.recent"), d["recent"], "activity", "recent"),
            self._list_box(tr("audit_log.recent_security"), d["recent_security"], "security", "security"),
            self._top_users(d["top_users"]),
            self._mix(d["by_action_type"], d["total_actions"]),
        )
        for i, box in enumerate(boxes):
            # top of the cell: a short box keeps its own height beside a tall one
            if cols == 2:
                self.grid.addWidget(box, row + i // 2, (i % 2) * 2, 1, 2, Qt.AlignTop)
            else:
                self.grid.addWidget(box, row + i, 0, 1, 4, Qt.AlignTop)
        for c in range(4):
            self.grid.setColumnStretch(c, 1)

    def _box(self, title: str, action: Optional[QWidget] = None):
        box = _card("ov_box")
        v = QVBoxLayout(box)
        v.setContentsMargins(ScreenScale.w(16), ScreenScale.h(14), ScreenScale.w(16), ScreenScale.h(14))
        v.setSpacing(ScreenScale.h(10))
        head = QHBoxLayout()
        head.addWidget(label(title, HEAD, FontManager.WEIGHT_BOLD, TITLE), 1)
        if action is not None:
            head.addWidget(action)
        v.addLayout(head)
        box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        return box, v

    def _empty_small(self, title: str, msg: str) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, ScreenScale.h(14), 0, ScreenScale.h(14))
        t = label(title, BODY, FontManager.WEIGHT_BOLD, TITLE)
        t.setAlignment(Qt.AlignCenter)
        m = label(msg, SMALL, color=MUTED)
        m.setAlignment(Qt.AlignCenter)
        v.addWidget(t)
        v.addWidget(m)
        return w

    def _list_box(self, title: str, logs: List[dict], section: str, empty_key: str) -> QWidget:
        box, v = self._box(title, _link_button(tr("audit_log.view_all"), lambda: self._page.set_section(section)))
        if not logs:
            v.addWidget(self._empty_small(tr(f"audit_log.empty.{empty_key}"), tr(f"audit_log.empty.{empty_key}_msg")))
        for log in logs:
            v.addWidget(LogCard(log, self._page, box))
        return box

    def _top_users(self, users: List[dict]) -> QWidget:
        box, v = self._box(tr("audit_log.top_users"))
        if not users:
            v.addWidget(self._empty_small(tr("audit_log.empty.data"), tr("audit_log.empty.data_msg")))
        for i, u in enumerate(users, start=1):
            row = QFrame()
            row.setObjectName("top_user")
            row.setStyleSheet("QFrame#top_user { background: #F8FAFC; border: none; border-radius: 10px; }")
            h = QHBoxLayout(row)
            h.setContentsMargins(ScreenScale.w(12), ScreenScale.h(8), ScreenScale.w(12), ScreenScale.h(8))
            h.setSpacing(ScreenScale.w(12))
            h.addWidget(label(f"#{i}", BODY, FontManager.WEIGHT_BOLD, "#94A3B8", wrap=False))
            names = QVBoxLayout()
            names.setSpacing(0)
            names.addWidget(label(u.get("userFullName") or u.get("username") or "", BODY, FontManager.WEIGHT_SEMIBOLD, TITLE))
            if u.get("username"):
                names.addWidget(label(ltr("@" + u["username"]), SMALL, color=MUTED))
            h.addLayout(names, 1)
            h.addWidget(label(f"{int(u.get('actionCount') or 0):,}", BODY, FontManager.WEIGHT_BOLD, "#3890DF", wrap=False))
            v.addWidget(row)
        return box

    def _mix(self, by_type: Dict, total: int) -> QWidget:
        box, v = self._box(tr("audit_log.mix"))
        rows = sorted(((int(k), int(n or 0)) for k, n in (by_type or {}).items()), key=lambda r: -r[1])[:6]
        if not rows:
            v.addWidget(self._empty_small(tr("audit_log.empty.data"), tr("audit_log.empty.data_msg")))
        total = total or 1
        for i, (code, count) in enumerate(rows):
            w = QWidget()
            wv = QVBoxLayout(w)
            wv.setContentsMargins(0, 0, 0, 0)
            wv.setSpacing(ScreenScale.h(4))
            head = QHBoxLayout()
            head.addWidget(label(action_code_label(code), BODY, FontManager.WEIGHT_SEMIBOLD, TITLE), 1)
            head.addWidget(label(f"{count:,}", BODY, color=MUTED, wrap=False))
            wv.addLayout(head)
            wv.addWidget(_Bar(round(count * 100 / total), MIX_PALETTE[i % len(MIX_PALETTE)]))
            v.addWidget(w)
        return box


class _Bar(QWidget):
    def __init__(self, pct: int, color: str, parent=None):
        super().__init__(parent)
        self._pct, self._color = max(0, min(100, pct)), color
        self.setFixedHeight(ScreenScale.h(6))

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = self.height() / 2
        p.setBrush(QColor(18, 44, 73, 15))
        p.drawRoundedRect(self.rect(), r, r)
        w = self.width() * self._pct / 100
        if w > 0:
            x = self.width() - w if is_rtl() else 0
            p.setBrush(QColor(self._color))
            p.drawRoundedRect(int(x), 0, int(w), self.height(), r, r)
        p.end()


class EntitySection(QWidget):
    """The whole log of one entity (types without a change history page)."""

    def __init__(self, page: "AuditLogPage", parent=None):
        super().__init__(parent)
        self._page = page
        self.log: Dict = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(ScreenScale.h(10))
        self.skeleton = Skeleton()
        self.empty = EmptyView()
        self.rows = QWidget()
        self.rows_lay = QVBoxLayout(self.rows)
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(ScreenScale.h(8))
        self.footer = label("", SMALL, color=MUTED)
        self.footer.setAlignment(Qt.AlignCenter)
        for w in (self.skeleton, self.empty, self.rows, self.footer):
            v.addWidget(w)
            w.hide()
        v.addStretch(1)

    def start(self, log: Dict):
        self.log = log
        _clear(self.rows_lay)
        for w in (self.empty, self.rows, self.footer):
            w.hide()
        self.skeleton.show()

    def show_result(self, items: List[dict]):
        self.skeleton.hide()
        _clear(self.rows_lay)
        if not items:
            self.empty.show_state("none", tr("audit_log.empty.entity"), tr("audit_log.empty.entity_msg"))
            self.empty.show()
            return
        for log in items:
            self.rows_lay.addWidget(LogCard(log, self._page, self.rows))
        self.footer.setText(tr("audit_log.entity_page.count", count=len(items)))
        self.rows.show()
        self.footer.show()

    def show_error(self, code: str):
        self.skeleton.hide()
        self._page.error_state(self.empty, code, lambda: self._page.open_entity(self.log))
        self.empty.show()


# ---------------------------------------------------------------- page

class AuditLogPage(QWidget):
    record_history_requested = pyqtSignal(dict)   # payload of RecordHistoryPage.refresh
    package_requested = pyqtSignal(str)           # import package id

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctrl = AuditLogController()
        self._workers: List[ApiWorker] = []
        self._tokens: Dict[str, int] = {}
        self._section = "overview"
        self._entity_from: Optional[str] = None
        self._shell: Optional[QWidget] = None
        self._root = QHBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._build()
        esc_key = QShortcut(QKeySequence(Qt.Key_Escape), self)
        esc_key.setContext(Qt.WidgetWithChildrenShortcut)
        esc_key.activated.connect(self._leave_entity)

    # -- build --

    def _build(self):
        if self._shell is not None:
            self._root.removeWidget(self._shell)
            self._shell.hide()
            self._shell.deleteLater()
        self.setLayoutDirection(get_layout_direction())
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget {{ background: transparent; }} AuditLogPage {{ background: {PAGE_BG}; }}")
        shell = QWidget()
        shell.setMaximumWidth(_MAX_WIDTH)
        v = QVBoxLayout(shell)
        v.setContentsMargins(PageDimensions.content_padding_h(), ScreenScale.h(22), PageDimensions.content_padding_h(), 0)
        v.setSpacing(ScreenScale.h(14))

        head = QHBoxLayout()
        head.setSpacing(ScreenScale.w(14))
        self._back = QPushButton()
        self._back.setFixedSize(ScreenScale.h(40), ScreenScale.h(40))
        self._back.setCursor(QCursor(Qt.PointingHandCursor))
        self._back.setToolTip(tr("audit_log.back"))
        self._back.setStyleSheet("""
            QPushButton { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFFFFF, stop:1 #F0F4FA);
                border: 1.5px solid rgba(56, 144, 223, 0.2); border-radius: 12px; color: #3890DF; font-size: 16px; }
            QPushButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EFF6FF, stop:1 #DBEAFE);
                border: 1.5px solid rgba(56, 144, 223, 0.4); }
        """)
        pix = Icon.load_pixmap("arrow_back", 16)
        if pix and not pix.isNull():
            self._back.setIcon(QIcon(pix))
        else:
            self._back.setText("\u2190")
        self._back.clicked.connect(self._leave_entity)
        head.addWidget(self._back, 0, Qt.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(ScreenScale.h(2))
        self._title = label("", PAGE_TITLE, FontManager.WEIGHT_BOLD, TITLE)
        self._subtitle = label("", BODY, color=MUTED)
        titles.addWidget(self._title)
        titles.addWidget(self._subtitle)
        head.addLayout(titles, 1)
        v.addLayout(head)

        self._seg = QFrame()
        self._seg.setObjectName("audit_seg")
        self._seg.setStyleSheet(f"""
            QFrame#audit_seg {{ background: #FFFFFF; border: 1px solid {BORDER}; border-radius: 14px; }}
            QFrame#audit_seg QPushButton {{ color: #475569; background: transparent; border: none;
                border-radius: 10px; padding: 0 {ScreenScale.w(18)}px; }}
            QFrame#audit_seg QPushButton:hover {{ color: {LINK}; }}
            QFrame#audit_seg QPushButton:checked {{ color: {LINK}; background: #EAF3FD; }}
        """)
        sh = QHBoxLayout(self._seg)
        sh.setContentsMargins(4, 4, 4, 4)
        sh.setSpacing(4)
        self._seg_buttons: Dict[str, QPushButton] = {}
        for key in _SECTIONS:
            btn = QPushButton(tr(f"audit_log.tab.{key}"))
            btn.setCheckable(True)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setFixedHeight(ScreenScale.h(40))
            btn.setFont(create_font(size=BODY, weight=FontManager.WEIGHT_SEMIBOLD))
            btn.clicked.connect(lambda _c=False, k=key: self.set_section(k))
            sh.addWidget(btn, 1)
            self._seg_buttons[key] = btn
        v.addWidget(self._seg)

        self._scroll = _scroll_area()
        content = ScrollContent()
        content.setObjectName("audit_content")
        content.setStyleSheet(f"QWidget#audit_content {{ background: {PAGE_BG}; }}")
        cv = QVBoxLayout(content)
        side = ScreenScale.w(12)
        cv.setContentsMargins(side if is_rtl() else 0, 0, 0 if is_rtl() else side, ScreenScale.h(28))
        self.overview = OverviewSection(self)
        self.activity = ListSection(self, security=False)
        self.security = ListSection(self, security=True)
        self.entity = EntitySection(self)
        for w in (self.overview, self.activity, self.security, self.entity):
            cv.addWidget(w)
            w.hide()
        self._scroll.setWidget(content)
        v.addWidget(self._scroll, 1)

        self._root.addWidget(shell, 1)
        self._shell = shell
        self._show_section(self._section)

    # -- sections --

    def _show_section(self, key: str):
        widgets = {"overview": self.overview, "activity": self.activity, "security": self.security,
                   "entity": self.entity}
        for k, w in widgets.items():
            w.setVisible(k == key)
        in_entity = key == "entity"
        self._back.setVisible(in_entity)
        self._seg.setVisible(not in_entity)
        for k, btn in self._seg_buttons.items():
            btn.setChecked(k == key)
        if in_entity:
            log = self.entity.log
            self._title.setText(line(tr("audit_log.entity_page.title", entity=entity_label(log.get("entityType") or ""))))
            ident = display_identifier(log.get("entityIdentifier")) or str(log.get("entityId") or "")
            self._subtitle.setText(ltr(ident))
        else:
            self._title.setText(tr("audit_log.title"))
            self._subtitle.setText(tr(f"audit_log.subtitle.{key}"))
        refit_scroll(self._scroll)

    def set_section(self, key: str):
        self._section = key
        self._show_section(key)
        self._scroll.verticalScrollBar().setValue(0)
        self.reload_current()

    def reload_current(self):
        if self._section == "overview":
            self.overview.show_loading()
            self._run("overview", self._ctrl.load_overview, on_ok=self.overview.show_data,
                      on_err=self.overview.show_error)
        elif self._section == "activity":
            self.activity.reload()
        elif self._section == "security":
            self.security.reload()

    def refresh(self, data=None):
        """Opened from the tab: the section reloads, its filters stay."""
        if self._section == "entity":
            self._section = self._entity_from or "overview"
            self._show_section(self._section)
        self.reload_current()

    # -- loading --

    def _run(self, key: str, fn, *args, on_ok, on_err):
        token = self._tokens.get(key, 0) + 1
        self._tokens[key] = token
        worker = ApiWorker(fn, *args)

        def done(result, t=token):
            if t != self._tokens.get(key):
                return
            if result.success:
                on_ok(result.data)
            else:
                on_err((result.errors or ["unknown"])[0])
            refit_scroll(self._scroll)

        worker.finished.connect(done)
        worker.error.connect(lambda _m, t=token: t == self._tokens.get(key) and on_err("unknown"))
        self._workers = [w for w in self._workers if not w.isFinished()] + [worker]
        worker.start()

    def load_list(self, section: ListSection, to_top: bool):
        key = "security" if section.security else "activity"

        def ok(data):
            section.show_result(data)
            if to_top:
                QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(0))
        self._run(key, self._ctrl.load_page, section.security, section.query(), on_ok=ok, on_err=section.show_error)

    def load_package(self, package_id: str, card: LogCard):
        worker = ApiWorker(self._ctrl.load_package, package_id)
        def done(result, c=card):
            try:
                if result.success and not c.isHidden():
                    c.show_package(result.data)
            except RuntimeError:
                pass                      # the card was closed meanwhile
        worker.finished.connect(done)
        self._workers = [w for w in self._workers if not w.isFinished()] + [worker]
        worker.start()

    def error_state(self, view: EmptyView, code: str, retry: Callable):
        if code == ERR_FORBIDDEN:
            view.show_state("lock", tr("audit_log.error.forbidden"), "")
        elif code == ERR_NETWORK:
            view.show_state("network", tr("record_history.error.network"), tr("record_history.error.network_hint"),
                            tr("audit_log.retry"), retry)
        else:
            view.show_state("network", tr("audit_log.error.load"), "", tr("audit_log.retry"), retry)

    # -- details --

    def card_toggled(self, card: LogCard, opened: bool):
        refit_scroll(self._scroll)
        reveal_in_scroll(self._scroll, card, opened)

    def open_entity(self, log: dict):
        etype, eid = log.get("entityType") or "", str(log.get("entityId") or "")
        if not etype or not eid:
            return
        if etype in RECORD_KINDS:
            self.record_history_requested.emit({
                "scope": "record", "kind": etype, "record_id": eid,
                "identifier": display_identifier(log.get("entityIdentifier")),
                "origin_key": "audit_log.title",
            })
            return
        if self._section != "entity":
            self._entity_from = self._section
            self._entity_scroll = self._scroll.verticalScrollBar().value()
        self._section = "entity"
        self.entity.start(log)
        self._show_section("entity")
        self._scroll.verticalScrollBar().setValue(0)
        self._run("entity", self._ctrl.load_entity, etype, eid,
                  on_ok=lambda d: self.entity.show_result(d.get("items") or []), on_err=self.entity.show_error)

    def _leave_entity(self):
        if self._section != "entity":
            return
        self._section = self._entity_from or "overview"
        self._show_section(self._section)
        keep = getattr(self, "_entity_scroll", 0)
        QTimer.singleShot(0, lambda: self._scroll.verticalScrollBar().setValue(keep))

    # -- app hooks --

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.overview.relayout()
        refit_scroll(self._scroll)

    def showEvent(self, ev):
        super().showEvent(ev)
        refit_scroll(self._scroll)

    def update_language(self, is_arabic=True):
        """Rebuilt in the new language; the filters start empty, as the form shows."""
        if self._section == "entity":
            self._section = self._entity_from or "overview"
        self._build()
        if self.isVisible():
            self.reload_current()

    def reset(self):
        """Logout: nothing of the last user stays."""
        self._tokens = {k: v + 1 for k, v in self._tokens.items()}
        self._section, self._entity_from = "overview", None
        self._build()
