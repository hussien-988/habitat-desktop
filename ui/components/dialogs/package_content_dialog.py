# -*- coding: utf-8 -*-
"""Package Content Dialog — every record of a package and whether it was imported, with the reason."""

from typing import Any, Dict, List, Optional

from PyQt5.QtCore import Qt, QPropertyAnimation, QEasingCurve, QRect
from PyQt5.QtGui import QColor, QFontMetrics
from PyQt5.QtWidgets import (
    QAbstractItemView, QButtonGroup, QDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from services.api_worker import ApiWorker
from services.commit_error_messages import entity_label
from services.package_content import (
    ADDED, NOT_ADDED, build_package_content, needs_report,
)
from services.translation_manager import get_layout_direction, is_rtl, tr
from ui.components.dialogs.import_table_style import (
    TABLE_SCROLLBAR_QSS, center_on_window, counted_label, set_header,
)
from ui.components.dimmed_popup import POPUP_BORDER, exec_dimmed
from ui.design_system import Colors, ScreenScale
from ui.font_utils import FontManager, create_font
from utils.logger import get_logger

logger = get_logger(__name__)

# Workers outlive a dialog closed mid-load; keep them referenced until they finish
_ACTIVE_WORKERS: List[ApiWorker] = []

# Space a table cell takes around its text: the style sheet's item padding
# (8px each side, 6px top and bottom) plus the view's own text margins
_CELL_PAD_W = 16 + 12
_CELL_PAD_H = 12 + 10

# The result is told by the colour of its word only
_RESULT_COLORS = {
    "imported": "#15803D",
    "merged_existing": "#1F5FAD",
    "merged_duplicate": "#1F5FAD",
    "not_imported": "#B42318",
    "invalid": "#9A5B00",
    "not_approved": "#64748B",
    "pending": "#64748B",
}

_FILTERS = ("all", "added", "not_added")


def _release_worker(worker: ApiWorker) -> None:
    if worker in _ACTIVE_WORKERS:
        _ACTIVE_WORKERS.remove(worker)


def fetch_package_content(import_controller, package_id: str, status_code: Optional[int]) -> Dict[str, Any]:
    """Staged records, plus the commit report and the package once committed.

    Raises when the staged records cannot be read; the rest only add reasons.
    """
    staged = import_controller.get_staged_entities(package_id)
    if not staged.success:
        raise RuntimeError(staged.message or "staged records not available")
    data: Dict[str, Any] = {"staged": staged.data or {}, "report": {}, "package": {}}
    if needs_report(status_code):
        report = import_controller.get_commit_report(package_id)
        if report.success:
            data["report"] = report.data or {}
        package = import_controller.get_package(package_id)
        if package.success:
            data["package"] = package.data or {}
    return data


class PackageContentDialog(QDialog):
    """Counts, a filter and search, and one table row per record."""

    def __init__(self, package_id: str, import_controller, status_code: Optional[int],
                 package_number: str = "", parent=None):
        super().__init__(parent)
        self._package_id = package_id
        self._package_number = package_number
        self._import_controller = import_controller
        self._status_code = status_code
        self._data: Dict[str, Any] = {}
        self._content: Dict[str, Any] = {"rows": [], "counts": {}, "documents": []}
        self._groups: List[Dict[str, Any]] = []
        self._filter = "all"
        self._state = "loading"  # loading | failed | ready
        self._worker = None

        self.setWindowFlags(
            Qt.Dialog | Qt.FramelessWindowHint | Qt.CustomizeWindowHint | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(True)
        self.setLayoutDirection(get_layout_direction())

        self._setup_ui()
        self._fit_to_window()
        self._populate_values()
        self._animate_in()
        self._load()

    # -- layout ---------------------------------------------------------------

    def _setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(ScreenScale.w(24), ScreenScale.h(24), ScreenScale.w(24), ScreenScale.h(24))

        self._card = QFrame()
        self._card.setObjectName("PackageContentCard")
        self._card.setStyleSheet(
            "QFrame#PackageContentCard {"
            " background-color: #FFFFFF;"
            f" border: {POPUP_BORDER};"
            " border-radius: 12px;"
            "}"
        )
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(ScreenScale.w(24), ScreenScale.h(20), ScreenScale.w(24), ScreenScale.h(20))
        lay.setSpacing(ScreenScale.h(10))

        self._title_lbl = QLabel()
        self._title_lbl.setFont(create_font(size=14, weight=FontManager.WEIGHT_BOLD))
        self._title_lbl.setStyleSheet("color: #111827; background: transparent;")
        lay.addWidget(self._title_lbl)

        self._summary_lbl = QLabel()
        self._summary_lbl.setWordWrap(True)
        self._summary_lbl.setTextFormat(Qt.RichText)
        self._summary_lbl.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        self._summary_lbl.setStyleSheet("color: #334155; background: transparent;")
        lay.addWidget(self._summary_lbl)

        self._documents_lbl = QLabel()
        self._documents_lbl.setWordWrap(True)
        self._documents_lbl.setFont(create_font(size=9, weight=FontManager.WEIGHT_REGULAR))
        self._documents_lbl.setStyleSheet("color: #64748B; background: transparent;")
        lay.addWidget(self._documents_lbl)

        # Filter + search
        controls = QHBoxLayout()
        controls.setSpacing(ScreenScale.w(6))
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_btns: Dict[str, QPushButton] = {}
        for key in _FILTERS:
            btn = QPushButton()
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFont(create_font(size=9, weight=FontManager.WEIGHT_SEMIBOLD))
            btn.setMinimumHeight(ScreenScale.h(32))
            btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            btn.setStyleSheet(
                "QPushButton { background: #F1F5F9; color: #334155; border: 1px solid #E2E8F0;"
                " border-radius: 16px; padding: 0 14px; }"
                "QPushButton:hover { background: #E2E8F0; }"
                f"QPushButton:checked {{ background: #E8F1FC; color: {Colors.PRIMARY_BLUE};"
                f" border: 1px solid {Colors.PRIMARY_BLUE}; }}"
            )
            btn.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            self._filter_group.addButton(btn)
            self._filter_btns[key] = btn
            controls.addWidget(btn)
        self._filter_btns["all"].setChecked(True)
        controls.addStretch()

        self._search = QLineEdit()
        self._search.setClearButtonEnabled(True)
        self._search.setFont(create_font(size=9, weight=FontManager.WEIGHT_REGULAR))
        self._search.setMinimumHeight(ScreenScale.h(32))
        self._search.setMinimumWidth(ScreenScale.w(160))
        self._search.setMaximumWidth(ScreenScale.w(280))
        self._search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._search.setStyleSheet(
            "QLineEdit { background: #FFFFFF; color: #1F2937; border: 1px solid #CBD5E1;"
            " border-radius: 8px; padding: 0 10px; }"
            f"QLineEdit:focus {{ border: 1px solid {Colors.PRIMARY_BLUE}; }}"
        )
        self._search.textChanged.connect(lambda _: self._apply_filter())
        controls.addWidget(self._search)
        lay.addLayout(controls)

        self._status_lbl = QLabel()
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setAlignment(Qt.AlignCenter)
        self._status_lbl.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        self._status_lbl.setStyleSheet("color: #64748B; background: transparent; padding: 24px;")
        # Takes the table's spare height when the table is hidden (loading,
        # empty, or a filter with no rows), so the header stays compact.
        lay.addWidget(self._status_lbl, 1)

        self._table = QTableWidget(0, 4)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.NoSelection)
        self._table.setFocusPolicy(Qt.NoFocus)
        self._table.setWordWrap(True)
        self._table.setTextElideMode(Qt.ElideNone)
        self._table.setShowGrid(False)
        self._table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._table.verticalHeader().setVisible(False)
        self._table.setFont(create_font(size=10, weight=FontManager.WEIGHT_REGULAR))
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        # No item colour in the sheet: the result cell carries its own
        self._table.setStyleSheet(
            "QTableWidget { border: 1px solid #E2E8F0; border-radius: 8px; background: #FFFFFF;"
            " color: #1F2937; }"
            "QTableWidget::item { padding: 6px 8px; border-bottom: 1px solid #F1F5F9; }"
            "QHeaderView::section { background: #F8FAFC; color: #475569; border: none;"
            " border-bottom: 1px solid #E2E8F0; padding: 8px; }"
            + TABLE_SCROLLBAR_QSS
        )
        lay.addWidget(self._table, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._close_btn = QPushButton()
        self._close_btn.setCursor(Qt.PointingHandCursor)
        self._close_btn.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        self._close_btn.setMinimumHeight(ScreenScale.h(36))
        self._close_btn.setMinimumWidth(ScreenScale.w(110))
        self._close_btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._close_btn.setStyleSheet(
            "QPushButton {"
            f" background-color: {Colors.PRIMARY_BLUE}; color: white; border: none;"
            " border-radius: 8px; padding: 0 22px;"
            "}"
            "QPushButton:hover { background-color: #2D7BC9; }"
            "QPushButton:pressed { background-color: #1F66A8; }"
        )
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        lay.addLayout(btn_row)

        outer.addWidget(self._card)

    def _fit_to_window(self):
        """A fixed share of the main window: long packages scroll inside the table."""
        window = self.parent().window() if self.parent() is not None else None
        if window is not None and window.width() > 0:
            width = min(ScreenScale.w(1040), int(window.width() * 0.9))
            height = int(window.height() * 0.88)
        else:
            width, height = ScreenScale.w(1000), ScreenScale.h(720)
        # Fixed: centering adjusts a dialog to its content, which would shrink
        # this one to the first rows
        self.setFixedSize(max(width, ScreenScale.w(560)), max(height, ScreenScale.h(420)))

    # -- data -----------------------------------------------------------------

    def _load(self):
        worker = ApiWorker(fetch_package_content, self._import_controller, self._package_id, self._status_code)
        worker.finished.connect(self._on_loaded)
        worker.error.connect(self._on_load_error)
        _ACTIVE_WORKERS.append(worker)
        worker.finished.connect(lambda *_: _release_worker(worker))
        worker.error.connect(lambda *_: _release_worker(worker))
        self._worker = worker
        worker.start()

    def done(self, result):
        # Closed while loading: the reply must not reach a deleted dialog
        if self._worker is not None:
            for signal, slot in ((self._worker.finished, self._on_loaded),
                                 (self._worker.error, self._on_load_error)):
                try:
                    signal.disconnect(slot)
                except TypeError:
                    pass
        super().done(result)

    def _on_loaded(self, data):
        self._data = data or {}
        self._state = "ready"
        self._populate_values()

    def _on_load_error(self, message: str = ""):
        logger.warning(f"Content of package {self._package_id} not loaded: {message}")
        self._state = "failed"
        self._populate_values()

    # -- view -----------------------------------------------------------------

    def _populate_values(self):
        title = tr("package_content.title")
        if self._package_number:
            title = f"{title} — \u202a{self._package_number}\u202c"
        self._title_lbl.setText(title)
        self._close_btn.setText(tr("quarantine_dialog.close"))
        self._search.setPlaceholderText(tr("package_content.search_placeholder"))
        self._search.setAlignment(Qt.AlignAbsolute | (Qt.AlignRight if is_rtl() else Qt.AlignLeft))
        set_header(self._table, [
            tr("commit_errors_dialog.col_type"),
            tr("commit_errors_dialog.col_record"),
            tr("package_content.col_result"),
            tr("commit_errors_dialog.col_reason"),
        ])

        # Wording follows the current language, so it is rebuilt on every refresh
        if self._state == "ready":
            package = self._data.get("package") or {}
            self._content = build_package_content(
                self._data.get("staged"), self._data.get("report"),
                package.get("status", self._status_code), package.get("errorMessage") or "",
            )
        counts = self._content.get("counts") or {}
        has_rows = self._state == "ready" and bool(self._content["rows"])

        for key, btn in self._filter_btns.items():
            n = {"all": counts.get("total", 0), "added": counts.get("added", 0),
                 "not_added": counts.get("not_added", 0)}[key]
            btn.setText(tr(f"package_content.filter.{key}", count=n))
            btn.setVisible(has_rows)
        self._search.setVisible(has_rows)
        self._summary_lbl.setVisible(has_rows)
        self._table.setVisible(has_rows)
        self._documents_lbl.setVisible(has_rows and bool(self._content["documents"]))
        self._status_lbl.setVisible(not has_rows)

        if self._state == "loading":
            self._status_lbl.setText(tr("package_content.loading"))
        elif self._state == "failed":
            self._status_lbl.setText(tr("package_content.load_failed"))
        elif not has_rows:
            self._status_lbl.setText(tr("package_content.empty"))
        else:
            self._summary_lbl.setText(self._summary_html(counts))
            self._documents_lbl.setText("  ·  ".join(self._content["documents"]))
            self._fill_table()

    def _summary_html(self, counts: Dict[str, int]) -> str:
        mark = "&#x200F;" if is_rtl() else "&#x200E;"
        parts = [
            tr("package_content.summary.total", count=counts.get("total", 0)),
            f"<span style='color:#15803D'>{tr('package_content.summary.added', count=counts.get('added', 0))}</span>",
            f"<span style='color:#B42318'>{tr('package_content.summary.not_added', count=counts.get('not_added', 0))}</span>",
        ]
        if counts.get("pending"):
            parts.append(tr("package_content.summary.pending", count=counts["pending"]))
        return mark + " &nbsp;·&nbsp; ".join(parts)

    def _fill_table(self):
        # Records that read the same (e.g. several documents of one person) are one row
        grouped: Dict[tuple, Dict[str, Any]] = {}
        for row in self._content["rows"]:
            key = (row["entity_type"], row["record"], row["result"], row["reason"])
            if key in grouped:
                grouped[key]["count"] += 1
            else:
                grouped[key] = dict(row, count=1)
        self._groups = list(grouped.values())

        bold = create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD)
        self._table.setUpdatesEnabled(False)
        self._table.setRowCount(len(self._groups))
        for i, row in enumerate(self._groups):
            cells = (
                counted_label(entity_label(row["entity_type"]), row["count"]),
                row["record"],
                tr(f"package_content.result.{row['result']}"),
                row["reason"],
            )
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignLeading | Qt.AlignVCenter)
                if col == 2:
                    item.setForeground(QColor(_RESULT_COLORS.get(row["result"], "#1F2937")))
                    item.setFont(bold)
                self._table.setItem(i, col, item)
        self._table.setUpdatesEnabled(True)
        self._apply_filter()

    def _set_filter(self, key: str):
        self._filter = key
        self._apply_filter()

    def _apply_filter(self):
        needle = self._search.text().strip().lower()
        allowed = {"added": ADDED, "not_added": NOT_ADDED}.get(self._filter)
        visible = 0
        for i, row in enumerate(self._groups):
            show = allowed is None or row["result"] in allowed
            if show and needle:
                haystack = " ".join(self._table.item(i, c).text() for c in range(4)).lower()
                show = needle in haystack
            self._table.setRowHidden(i, not show)
            visible += show
        if self._state == "ready" and self._groups:
            self._table.setVisible(visible > 0)
            self._status_lbl.setVisible(visible == 0)
            if visible == 0:
                self._status_lbl.setText(tr("package_content.no_matches"))
        self._fit_rows()

    def _fit_rows(self):
        # Row heights from the wrapped text at the real column widths: the size
        # hint leaves out the item padding, and Qt then cuts the last line with "…"
        table = self._table
        if not table.isVisible() or table.rowCount() == 0:
            return
        metrics = QFontMetrics(table.font())
        bold_metrics = QFontMetrics(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        for i in range(table.rowCount()):
            if table.isRowHidden(i):
                continue
            height = 0
            for col in range(table.columnCount()):
                item = table.item(i, col)
                if item is None or not item.text():
                    continue
                fm = bold_metrics if col == 2 else metrics
                width = max(ScreenScale.w(40), table.columnWidth(col) - _CELL_PAD_W)
                height = max(height, fm.boundingRect(QRect(0, 0, width, 100000),
                                                     Qt.TextWordWrap, item.text()).height())
            table.setRowHeight(i, height + _CELL_PAD_H)

    def update_language(self, is_arabic: bool = True):
        self.setLayoutDirection(get_layout_direction())
        self._populate_values()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_rows()

    def showEvent(self, event):
        super().showEvent(event)
        # Column widths are final only now; wrapped cells need the row heights again
        self._fit_rows()
        center_on_window(self)

    def _animate_in(self):
        try:
            self.setWindowOpacity(0.0)
            self._anim = QPropertyAnimation(self, b"windowOpacity")
            self._anim.setDuration(160)
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.setEasingCurve(QEasingCurve.OutCubic)
            self._anim.start()
        except Exception:
            pass

    @classmethod
    def show_for(cls, package_id: str, import_controller, status_code: Optional[int],
                 package_number: str = "", parent=None) -> None:
        dlg = cls(package_id, import_controller, status_code,
                  package_number=package_number, parent=parent)
        if parent is not None:
            exec_dimmed(dlg, parent.window())
        else:
            dlg.exec_()
