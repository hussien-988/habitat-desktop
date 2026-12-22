# -*- coding: utf-8 -*-
"""Shared look of the record tables in the import reason dialogs."""

from typing import List

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QTableWidget, QTableWidgetItem, QWidget

from services.translation_manager import is_rtl

# Slim scrollbar instead of the wide grey default
TABLE_SCROLLBAR_QSS = (
    "QScrollBar:vertical { background: transparent; width: 8px; margin: 4px 2px; }"
    "QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 3px; min-height: 28px; }"
    "QScrollBar::handle:vertical:hover { background: #94A3B8; }"
    "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
    "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
)


def counted_label(label: str, count: int) -> str:
    """Record type with how many identical records the row stands for."""
    return f"{label} ({count})" if count > 1 else label


def set_header(table: QTableWidget, titles: List[str]) -> None:
    """Header titles on the same side as the cells below them.

    Each title carries its own alignment, from the current language and
    marked absolute: a right-to-left application would otherwise mirror it
    a second time and put it on the far side of its column.
    """
    align = (Qt.AlignRight if is_rtl() else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter
    table.horizontalHeader().setDefaultAlignment(align)
    for col, title in enumerate(titles):
        item = QTableWidgetItem(title)
        item.setTextAlignment(int(align))
        table.setHorizontalHeaderItem(col, item)


def center_on_window(dialog: QDialog) -> None:
    """Center over the main window at the dialog's current size, kept on screen.

    Called again whenever the content changes size (e.g. once the reasons
    load), so a dialog that grew does not run off the bottom of the screen.
    """
    parent = dialog.parent()
    if not parent:
        return
    window = parent.window() if hasattr(parent, "window") else parent
    # Content just shown or hidden: let the layouts take the new size first
    if dialog.layout() is not None:
        for child in dialog.findChildren(QWidget):
            if child.layout() is not None:
                child.layout().activate()
        dialog.layout().activate()
    dialog.adjustSize()
    rect = window.geometry()
    x = rect.x() + (rect.width() - dialog.width()) // 2
    y = rect.y() + (rect.height() - dialog.height()) // 2
    screen = window.screen().availableGeometry() if hasattr(window, "screen") else None
    if screen is not None:
        x = max(screen.left(), min(x, screen.right() - dialog.width() + 1))
        y = max(screen.top(), min(y, screen.bottom() - dialog.height() + 1))
    dialog.move(x, y)


def fit_table_height(table: QTableWidget, max_height: int) -> None:
    """As tall as its rows (no empty area under a short list), up to max_height."""
    header = table.horizontalHeader()
    # Before the table is shown the header has no real height yet
    height = max(header.height(), header.sizeHint().height()) + 2 * table.frameWidth() + 2
    height += sum(table.rowHeight(i) for i in range(table.rowCount()))
    table.setFixedHeight(min(height, max_height))
