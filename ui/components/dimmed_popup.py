# -*- coding: utf-8 -*-
"""Keep small frameless popups visible on top of light screens.

Drop shadows are switched off app-wide (ui/perf_quiet.py), so a white popup
needs a border and a dimmed screen behind it to stand out.
"""

from PyQt5.QtWidgets import QDialog, QWidget

POPUP_BORDER = "1px solid #8FB4DC"


def exec_dimmed(popup: QDialog, behind: QWidget, top_radius: int = 0) -> int:
    """Run the popup with the `behind` widget dimmed until it closes."""
    dim = QWidget(behind)
    dim.setObjectName("popup_dim")
    dim.setStyleSheet(
        "QWidget#popup_dim { background-color: rgba(15, 23, 42, 115); "
        f"border-top-left-radius: {top_radius}px; border-top-right-radius: {top_radius}px; }}"
    )
    dim.setGeometry(behind.rect())
    dim.show()
    dim.raise_()
    try:
        return popup.exec_()
    finally:
        dim.hide()
        dim.deleteLater()
