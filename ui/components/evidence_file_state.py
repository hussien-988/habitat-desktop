# -*- coding: utf-8 -*-
"""Shared look for evidence documents whose file is missing or damaged."""

from typing import Callable, Iterable, List, Tuple

from PyQt5 import sip
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import QLabel, QWidget

from services.evidence_files import find_lost_files, problem_tooltip
from ui.font_utils import FontManager, create_font

BROKEN_COLOR = "#9CA3AF"

TOOLTIP_STYLE = """
    QToolTip {
        color: #FFFFFF; background-color: #1F2937;
        border: 1px solid #4B5563; padding: 6px; border-radius: 4px;
    }
"""


def broken_file_pixmap(size: int) -> QPixmap:
    """A grey picture torn in two, with the halves pulled apart."""
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.fill(Qt.transparent)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size * ratio / 24.0, size * ratio / 24.0)

    tear = [QPointF(14.5, 0), QPointF(10.5, 8), QPointF(14.5, 12.5), QPointF(10, 24)]
    left = QPolygonF([QPointF(0, 0), *tear, QPointF(0, 24)])
    right = QPolygonF([QPointF(24, 0), *tear, QPointF(24, 24)])
    for half, dx, dy in ((left, -1.1, -1.2), (right, 1.1, 1.2)):
        clip = QPainterPath()
        clip.addPolygon(half)
        clip.closeSubpath()
        p.save()
        p.translate(dx, dy)
        p.setClipPath(clip)
        _draw_picture(p)
        p.setPen(QPen(QColor(BROKEN_COLOR), 1.6))
        p.drawPolyline(QPolygonF(tear[1:3]))
        p.restore()
    p.end()

    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def _draw_picture(p: QPainter) -> None:
    """A framed landscape on a 24x24 grid."""
    color = QColor(BROKEN_COLOR)
    p.setPen(QPen(color, 1.6))
    p.setBrush(QColor("#F3F4F6"))
    p.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2, 2)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(7.5, 9), 1.6, 1.6)
    p.drawPolygon(QPolygonF([
        QPointF(4, 18.5), QPointF(9, 12.5), QPointF(12, 15.5),
        QPointF(16, 10.5), QPointF(20, 15.5), QPointF(20, 18.5),
    ]))


def make_broken_icon(size: int, problem: str) -> QLabel:
    label = QLabel()
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignCenter)
    label.setPixmap(broken_file_pixmap(int(size * 0.85)))
    label.setStyleSheet("QLabel { background: transparent; border: none; }" + TOOLTIP_STYLE)
    label.setToolTip(problem_tooltip(problem))
    return label


def make_problem_label(problem: str, point_size: int = 9) -> QLabel:
    """Small grey text naming the problem, e.g. "file not found"."""
    from services.translation_manager import tr
    label = QLabel(tr(f"evidence_file.label_{problem}"))
    label.setFont(create_font(size=point_size, weight=FontManager.WEIGHT_MEDIUM))
    label.setStyleSheet("QLabel { color: #6B7280; background: transparent; border: none; }" + TOOLTIP_STYLE)
    label.setToolTip(problem_tooltip(problem))
    return label


def check_files_in_background(
    owner: QWidget,
    items: Iterable[Tuple[str, str]],
    on_lost: Callable[[List[str]], None],
) -> None:
    """Ask the server which files are gone and report them on the UI thread.

    ``items`` are (evidence_id, file_name) pairs. Nothing is reported when the
    server cannot be reached or ``owner`` was closed in the meantime.
    """
    items = [(eid, name) for eid, name in items if eid]
    if not items:
        return

    from services.api_worker import ApiWorker

    def _done(lost):
        if lost and not sip.isdeleted(owner):
            on_lost(lost)

    worker = ApiWorker(find_lost_files, items)
    worker.finished.connect(_done)
    owner._evidence_file_check_worker = worker
    worker.start()
