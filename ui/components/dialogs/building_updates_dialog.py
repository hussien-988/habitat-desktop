# -*- coding: utf-8 -*-
"""Shown before a package commit: its buildings that were changed in the system."""

from typing import Any, Dict, List

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from services.display_mappings import get_building_status_display, get_building_type_display
from services.translation_manager import get_language, get_layout_direction, tr
from ui.components.dialogs.import_table_style import (
    TABLE_SCROLLBAR_QSS, center_on_window, fit_table_height, set_header,
)
from ui.design_system import Colors, ScreenScale
from ui.font_utils import FontManager, create_font
from utils.helpers import parse_building_id

# LTR embedding keeps codes and coordinates in order inside RTL text
_LTR = "\u202a{}\u202c"


def _format_code(code: str) -> str:
    parts = parse_building_id(code)
    return _LTR.format(code if "error" in parts else "-".join(parts.values()))


def _format_value(field: str, value: Any) -> str:
    """A difference value as the user reads it elsewhere in the application."""
    text = str(value if value is not None else "").strip()
    if not text.strip(","):
        return "—"
    if field == "buildingCode":
        return _format_code(text)
    if field == "location":
        return _LTR.format(text.replace(",", ", "))
    if field in ("buildingType", "buildingStatus") and text.isdigit():
        display = get_building_type_display if field == "buildingType" else get_building_status_display
        return display(int(text))
    return text


def _field_label(field: str) -> str:
    key = f"building_updates_dialog.field.{field}"
    label = tr(key)
    return field if label == key else label


class BuildingUpdatesDialog(QDialog):
    """One block per building: the server's message and package/system differences.

    The user must tick a box for every building whose code used to belong to
    another building, because the package may be about that other one.
    """

    def __init__(self, updates: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self._tables: List[QTableWidget] = []
        self._checks: List[QCheckBox] = []

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.CustomizeWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setLayoutDirection(get_layout_direction())
        self._setup_ui(updates)

    def _setup_ui(self, updates):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("BuildingUpdatesCard")
        card.setStyleSheet(
            "QFrame#BuildingUpdatesCard { background: #FFFFFF; border: 1px solid #CBD5E1;"
            " border-radius: 12px; }"
        )
        card.setFixedWidth(ScreenScale.w(780))
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(
            ScreenScale.w(24), ScreenScale.h(22), ScreenScale.w(24), ScreenScale.h(22))
        layout.setSpacing(ScreenScale.h(12))
        layout.addWidget(self._label(
            tr("building_updates_dialog.title"), 14, "#111827", FontManager.WEIGHT_BOLD))
        layout.addWidget(self._label(tr("building_updates_dialog.intro"), 10, "#475569"))

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }" + TABLE_SCROLLBAR_QSS)
        self._scroll.viewport().setAutoFillBackground(False)
        self._body = QWidget()
        self._body.setObjectName("BuildingUpdatesBody")
        self._body.setStyleSheet("QWidget#BuildingUpdatesBody { background: transparent; }")
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(ScreenScale.h(12))
        for update in updates:
            body_layout.addWidget(self._building_block(update))
        body_layout.addStretch()
        self._scroll.setWidget(self._body)
        layout.addWidget(self._scroll)

        layout.addWidget(self._label(tr("wizard.import.confirm_commit_body"), 10, "#475569"))

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = self._button(
            tr("building_updates_dialog.cancel"),
            "QPushButton { background: #FFFFFF; color: #334155; border: 1px solid #CBD5E1;"
            " border-radius: 8px; padding: 0 22px; }"
            "QPushButton:hover { background: #F8FAFC; }")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self._continue_btn = self._button(
            tr("building_updates_dialog.continue"),
            f"QPushButton {{ background: {Colors.PRIMARY_BLUE}; color: white; border: none;"
            " border-radius: 8px; padding: 0 22px; }"
            "QPushButton:hover { background: #2D7BC9; }"
            "QPushButton:disabled { background: #CBD5E1; color: #F8FAFC; }")
        self._continue_btn.clicked.connect(self.accept)
        buttons.addWidget(self._continue_btn)
        layout.addLayout(buttons)
        self._update_continue()

    def _building_block(self, update: Dict[str, Any]) -> QFrame:
        needs_check = bool(update.get("codePreviouslyUsedBy"))
        block = QFrame()
        block.setObjectName("BuildingBlock")
        background, border = ("#FFFBEB", "#FCD34D") if needs_check else ("#F8FAFC", "#E2E8F0")
        block.setStyleSheet(
            f"QFrame#BuildingBlock {{ background: {background}; border: 1px solid {border};"
            " border-radius: 8px; }")
        layout = QVBoxLayout(block)
        layout.setContentsMargins(
            ScreenScale.w(14), ScreenScale.h(12), ScreenScale.w(14), ScreenScale.h(12))
        layout.setSpacing(ScreenScale.h(8))

        code = _format_code(str(update.get("currentBuildingCode") or ""))
        layout.addWidget(self._label(
            tr("building_updates_dialog.building", code=code), 11, "#111827",
            FontManager.WEIGHT_SEMIBOLD))
        message = update.get("messageAr" if get_language() == "ar" else "messageEn")
        if message:
            layout.addWidget(self._label(str(message), 10, "#334155"))
        if not update.get("systemDataKept"):
            layout.addWidget(self._label(
                tr("building_updates_dialog.will_update"), 10, "#334155"))

        differences = update.get("differences") or []
        if differences:
            layout.addWidget(self._differences_table(differences))

        if needs_check:
            check = QCheckBox(tr("building_updates_dialog.confirm_same"))
            check.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
            check.setCursor(Qt.PointingHandCursor)
            check.setStyleSheet("QCheckBox { color: #92400E; background: transparent; }")
            check.toggled.connect(self._update_continue)
            self._checks.append(check)
            layout.addWidget(check)
        return block

    def _differences_table(self, differences: List[Dict[str, Any]]) -> QTableWidget:
        table = QTableWidget(len(differences), 3)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        table.setShowGrid(False)
        table.setWordWrap(True)
        table.verticalHeader().setVisible(False)
        table.setFont(create_font(size=10, weight=FontManager.WEIGHT_REGULAR))
        header = table.horizontalHeader()
        header.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        header.setSectionResizeMode(QHeaderView.Stretch)
        table.setStyleSheet(
            "QTableWidget { border: 1px solid #E2E8F0; border-radius: 8px; background: #FFFFFF; }"
            "QTableWidget::item { padding: 6px 8px; border-bottom: 1px solid #F1F5F9; color: #1F2937; }"
            "QHeaderView::section { background: #F1F5F9; color: #475569; border: none;"
            " border-bottom: 1px solid #E2E8F0; padding: 6px 8px; }"
        )
        set_header(table, [
            tr("building_updates_dialog.col_field"),
            tr("building_updates_dialog.col_package"),
            tr("building_updates_dialog.col_system"),
        ])
        for row, diff in enumerate(differences):
            field = str(diff.get("field") or "")
            cells = (
                _field_label(field),
                _format_value(field, diff.get("packageValue")),
                _format_value(field, diff.get("currentValue")),
            )
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignLeading | Qt.AlignVCenter)
                table.setItem(row, col, item)
        self._tables.append(table)
        return table

    @staticmethod
    def _label(text, size, color, weight=FontManager.WEIGHT_REGULAR) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setFont(create_font(size=size, weight=weight))
        label.setStyleSheet(f"color: {color}; background: transparent; border: none;")
        return label

    @staticmethod
    def _button(text, style) -> QPushButton:
        btn = QPushButton(text)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFont(create_font(size=10, weight=FontManager.WEIGHT_MEDIUM))
        btn.setMinimumHeight(ScreenScale.h(38))
        btn.setStyleSheet(style)
        return btn

    def _update_continue(self):
        self._continue_btn.setEnabled(all(c.isChecked() for c in self._checks))

    def _fit(self):
        """Wrapped rows get their height, the list scrolls when it is too long."""
        for table in self._tables:
            table.resizeRowsToContents()
            fit_table_height(table, 10_000)
        width = self._scroll.viewport().width()
        body_layout = self._body.layout()
        body_layout.activate()
        needed = body_layout.heightForWidth(width) if body_layout.hasHeightForWidth() \
            else body_layout.sizeHint().height()
        self._scroll.setFixedHeight(min(needed, ScreenScale.h(470)))
        center_on_window(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._fit()

    @classmethod
    def confirm(cls, updates: List[Dict[str, Any]], parent=None) -> bool:
        """Show the dialog; True when the user chose to go on with the commit."""
        dialog = cls(updates, parent)
        try:
            return dialog.exec_() == QDialog.Accepted
        finally:
            dialog.deleteLater()
