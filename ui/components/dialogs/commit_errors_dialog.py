# -*- coding: utf-8 -*-
"""Commit Errors Dialog — why some records of a partially imported package were not imported."""

from typing import Any, Dict, List, Optional

from PyQt5.QtCore import Qt, QPropertyAnimation, QEasingCurve
from PyQt5.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton,
    QSizePolicy, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QScrollArea, QWidget,
)

from services.api_worker import ApiWorker
from services.commit_error_messages import explain_commit_errors
from services.import_error_messages import entity_label
from services.translation_manager import tr, get_layout_direction
from ui.components.dialogs.import_table_style import (
    TABLE_SCROLLBAR_QSS, counted_label, center_on_window, set_header, fit_table_height,
)
from ui.components.dimmed_popup import POPUP_BORDER, exec_dimmed
from ui.components.toast import Toast
from ui.design_system import ScreenScale, Colors
from ui.font_utils import create_font, FontManager
from utils.logger import get_logger

logger = get_logger(__name__)

# Workers outlive a dialog closed mid-load; keep them referenced until they finish
_ACTIVE_WORKERS: List[ApiWorker] = []


def _release_worker(worker: ApiWorker) -> None:
    if worker in _ACTIVE_WORKERS:
        _ACTIVE_WORKERS.remove(worker)


def fetch_commit_errors(import_controller, package_id: str) -> Dict[str, Any]:
    """Commit report + staged records (names, national IDs) of one package.

    Raises when the report cannot be read; staged records are optional and
    only make the record labels richer.
    """
    report = import_controller.get_commit_report(package_id)
    if not report.success:
        raise RuntimeError(report.message or "commit report not available")
    staged = import_controller.get_staged_entities(package_id)
    return {
        "report": report.data or {},
        "staged": (staged.data or {}) if staged.success else {},
    }


class CommitErrorsDialog(QDialog):
    """Summary + one line per cause + record table, with a copy-for-support action."""

    def __init__(self, package_id: str, import_controller, package_number: str = "",
                 preloaded: Optional[Dict[str, Any]] = None, parent=None):
        super().__init__(parent)
        self._package_id = package_id
        self._package_number = package_number or package_id
        self._import_controller = import_controller
        self._data: Dict[str, Any] = {}
        self._explained: Dict[str, Any] = {"causes": [], "rows": []}
        self._state = "loading"  # loading | failed | ready
        self._worker = None

        self.setWindowFlags(
            Qt.Dialog | Qt.FramelessWindowHint | Qt.CustomizeWindowHint
            | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(True)
        self.setLayoutDirection(get_layout_direction())

        self._setup_ui()
        if preloaded is not None:
            self._set_data(preloaded)
        self._populate_values()
        self._center_on_parent()
        self._animate_in()
        if preloaded is None:
            self._load()

    def _setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            ScreenScale.w(24), ScreenScale.h(24),
            ScreenScale.w(24), ScreenScale.h(24),
        )

        self._card = QFrame()
        self._card.setObjectName("CommitErrorsCard")
        self._card.setStyleSheet(
            "QFrame#CommitErrorsCard {"
            " background-color: #FFFFFF;"
            f" border: {POPUP_BORDER};"
            " border-radius: 12px;"
            "}"
        )
        self._card.setMinimumWidth(ScreenScale.w(720))
        self._card.setMaximumWidth(ScreenScale.w(980))

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(
            ScreenScale.w(24), ScreenScale.h(22),
            ScreenScale.w(24), ScreenScale.h(22),
        )
        card_layout.setSpacing(ScreenScale.h(12))

        self._title_lbl = QLabel()
        self._title_lbl.setFont(create_font(size=14, weight=FontManager.WEIGHT_BOLD))
        self._title_lbl.setStyleSheet("color: #111827; background: transparent;")
        card_layout.addWidget(self._title_lbl)

        self._summary_lbl = QLabel()
        self._summary_lbl.setWordWrap(True)
        self._summary_lbl.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        self._summary_lbl.setStyleSheet(
            "color: #92400E; background: #FFFBEB;"
            " border: 1px solid #FDE68A; border-radius: 8px; padding: 8px 12px;"
        )
        card_layout.addWidget(self._summary_lbl)

        self._status_lbl = QLabel()
        self._status_lbl.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        self._status_lbl.setWordWrap(True)
        card_layout.addWidget(self._status_lbl)

        # Causes: one block per person (or kind of problem)
        self._causes_title_lbl = QLabel()
        self._causes_title_lbl.setFont(create_font(size=11, weight=FontManager.WEIGHT_SEMIBOLD))
        self._causes_title_lbl.setStyleSheet("color: #374151; background: transparent;")
        card_layout.addWidget(self._causes_title_lbl)

        self._causes_scroll = QScrollArea()
        self._causes_scroll.setWidgetResizable(True)
        self._causes_scroll.setFrameShape(QFrame.NoFrame)
        self._causes_scroll.setMaximumHeight(ScreenScale.h(200))
        self._causes_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        causes_container = QWidget()
        causes_container.setStyleSheet("background: transparent;")
        self._causes_layout = QVBoxLayout(causes_container)
        self._causes_layout.setContentsMargins(0, 0, 0, 0)
        self._causes_layout.setSpacing(ScreenScale.h(6))
        self._causes_scroll.setWidget(causes_container)
        card_layout.addWidget(self._causes_scroll)

        self._details_title_lbl = QLabel()
        self._details_title_lbl.setFont(create_font(size=11, weight=FontManager.WEIGHT_SEMIBOLD))
        self._details_title_lbl.setStyleSheet("color: #374151; background: transparent;")
        card_layout.addWidget(self._details_title_lbl)

        self._table = QTableWidget(0, 3)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.NoSelection)
        self._table.setFocusPolicy(Qt.NoFocus)
        self._table.setWordWrap(True)
        self._table.setTextElideMode(Qt.ElideNone)
        self._table.setShowGrid(False)
        self._table.verticalHeader().setVisible(False)
        self._table.setFont(create_font(size=10, weight=FontManager.WEIGHT_REGULAR))
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        self._table.setStyleSheet(
            "QTableWidget { border: 1px solid #E2E8F0; border-radius: 8px; background: #FFFFFF; }"
            "QTableWidget::item { padding: 6px 8px; border-bottom: 1px solid #F1F5F9; color: #1F2937; }"
            "QHeaderView::section { background: #F8FAFC; color: #475569; border: none;"
            " border-bottom: 1px solid #E2E8F0; padding: 8px; }"
            + TABLE_SCROLLBAR_QSS
        )
        card_layout.addWidget(self._table)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, ScreenScale.h(4), 0, 0)
        self._copy_btn = QPushButton()
        self._copy_btn.setCursor(Qt.PointingHandCursor)
        self._copy_btn.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        self._copy_btn.setMinimumHeight(ScreenScale.h(36))
        self._copy_btn.setStyleSheet(
            "QPushButton { background: #FFFFFF; color: #334155; border: 1px solid #CBD5E1;"
            " border-radius: 8px; padding: 0 16px; }"
            "QPushButton:hover { background: #F8FAFC; }"
        )
        self._copy_btn.clicked.connect(self._copy_for_support)
        btn_row.addWidget(self._copy_btn)
        btn_row.addStretch()

        self._close_btn = QPushButton()
        self._close_btn.setCursor(Qt.PointingHandCursor)
        self._close_btn.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        self._close_btn.setMinimumHeight(ScreenScale.h(36))
        self._close_btn.setMinimumWidth(ScreenScale.w(110))
        self._close_btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._close_btn.setStyleSheet(
            "QPushButton {"
            f" background-color: {Colors.PRIMARY_BLUE};"
            " color: white;"
            " border: none;"
            " border-radius: 8px;"
            " padding: 0 22px;"
            "}"
            "QPushButton:hover { background-color: #2D7BC9; }"
            "QPushButton:pressed { background-color: #1F66A8; }"
        )
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        card_layout.addLayout(btn_row)

        outer.addWidget(self._card, alignment=Qt.AlignCenter)

    # -- data ---------------------------------------------------------------

    def _load(self):
        worker = ApiWorker(fetch_commit_errors, self._import_controller, self._package_id)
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

    def _set_data(self, data: Dict[str, Any]):
        self._data = data or {}
        self._state = "ready"

    def _on_loaded(self, data):
        self._set_data(data)
        self._populate_values()

    def _on_load_error(self, message: str = ""):
        logger.warning(f"Commit errors for package {self._package_id} not loaded: {message}")
        self._state = "failed"
        self._populate_values()

    # -- view ---------------------------------------------------------------

    def _populate_values(self):
        self._title_lbl.setText(tr("commit_errors_dialog.title"))
        self._causes_title_lbl.setText(tr("commit_errors_dialog.causes_title"))
        self._details_title_lbl.setText(tr("commit_errors_dialog.details_title"))
        self._copy_btn.setText(tr("import_errors.copy_for_support"))
        self._close_btn.setText(tr("quarantine_dialog.close"))
        set_header(self._table, [
            tr("commit_errors_dialog.col_type"),
            tr("commit_errors_dialog.col_record"),
            tr("commit_errors_dialog.col_reason"),
        ])

        # Wording follows the current language, so it is rebuilt on every refresh
        if self._state == "ready":
            self._explained = explain_commit_errors(self._data.get("report"), self._data.get("staged"))
        rows = self._explained["rows"]
        ready_with_rows = self._state == "ready" and bool(rows)
        for w in (self._summary_lbl, self._causes_title_lbl, self._causes_scroll,
                  self._details_title_lbl, self._table, self._copy_btn):
            w.setVisible(ready_with_rows)
        self._status_lbl.setVisible(not ready_with_rows)

        if self._state == "loading":
            self._set_status(tr("commit_errors_dialog.loading"), "#64748B")
        elif self._state == "failed":
            self._set_status(tr("commit_errors_dialog.load_failed"), "#991B1B")
        elif not rows:
            self._set_status(tr("commit_errors_dialog.empty"), "#64748B")
        else:
            report = self._data.get("report") or {}
            self._summary_lbl.setText(tr(
                "commit_errors_dialog.summary",
                committed=report.get("totalRecordsCommitted", 0),
                approved=report.get("totalRecordsApproved", 0),
                failed=report.get("totalRecordsFailed", len(rows)),
            ))
            self._fill_causes()
            self._fill_table()

        self._copy_btn.adjustSize()
        self._close_btn.adjustSize()
        self.adjustSize()
        self._fit_rows()
        if self.isVisible():
            self._center_on_parent()

    def _set_status(self, text: str, color: str):
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; background: transparent;")

    def _fill_causes(self):
        while self._causes_layout.count():
            item = self._causes_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for cause in self._explained["causes"]:
            box = QFrame()
            box.setObjectName("CauseBox")
            box.setStyleSheet(
                "QFrame#CauseBox { background: #FEF2F2; border: 1px solid #FECACA; border-radius: 8px; }"
                "QFrame#CauseBox QLabel { background: transparent; border: none; }"
            )
            lay = QVBoxLayout(box)
            lay.setContentsMargins(ScreenScale.w(12), ScreenScale.h(8), ScreenScale.w(12), ScreenScale.h(8))
            lay.setSpacing(ScreenScale.h(2))
            text = QLabel(cause["text"])
            text.setWordWrap(True)
            text.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
            text.setStyleSheet("color: #7F1D1D;")
            lay.addWidget(text)
            counts = QLabel(cause["counts"])
            counts.setWordWrap(True)
            counts.setFont(create_font(size=9, weight=FontManager.WEIGHT_REGULAR))
            counts.setStyleSheet("color: #991B1B;")
            lay.addWidget(counts)
            self._causes_layout.addWidget(box)

    def _fill_table(self):
        # Records that read the same (e.g. six ID documents of one person) are one row
        grouped: Dict[tuple, int] = {}
        for row in self._explained["rows"]:
            key = (row["entity_type"], row["record"], row["reason"])
            grouped[key] = grouped.get(key, 0) + 1
        self._table.setRowCount(len(grouped))
        for i, ((entity_type, record, reason), count) in enumerate(grouped.items()):
            cells = (counted_label(entity_label(entity_type), count), record, reason)
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignLeading | Qt.AlignVCenter)
                self._table.setItem(i, col, item)
        self._fit_rows()

    def _fit_rows(self):
        # The size hint leaves out the item padding of the style sheet, which
        # cuts the last line of a reason wrapped over three lines
        self._table.resizeRowsToContents()
        for i in range(self._table.rowCount()):
            self._table.setRowHeight(i, self._table.rowHeight(i) + ScreenScale.h(6))
        fit_table_height(self._table, ScreenScale.h(360))

    def _copy_for_support(self):
        """Raw (technical) details to paste to support — not shown on screen."""
        lines = [f"Package {self._package_number} — records not imported"]
        for row in self._explained["rows"]:
            lines.append(f"{row['entity_type']} | {row['raw_id']} | {row['raw']}")
        QApplication.clipboard().setText("\n".join(lines))
        Toast.show_toast(self, tr("import_errors.copied"), Toast.SUCCESS)

    def update_language(self, is_arabic: bool = True):
        self.setLayoutDirection(get_layout_direction())
        self._populate_values()

    def _center_on_parent(self):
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

    def showEvent(self, event):
        super().showEvent(event)
        # Column widths are final only now; wrapped reasons need the row heights again
        self._fit_rows()
        self._center_on_parent()

    @classmethod
    def show_for(cls, package_id: str, import_controller, package_number: str = "",
                 preloaded: Optional[Dict[str, Any]] = None, parent=None) -> None:
        dlg = cls(package_id, import_controller, package_number=package_number,
                  preloaded=preloaded, parent=parent)
        if parent is not None:
            exec_dimmed(dlg, parent.window())
        else:
            dlg.exec_()
