# -*- coding: utf-8 -*-
"""
Review Step - Step 6 of Office Survey Wizard.

Final review and submission step with GlowingCard grid layout,
watermark scroll area, and animated accent decorations matching
the CaseDetailsPage design language.
"""

from email.mime import text
from logging import error
from copy import error
from typing import Dict, Any
from datetime import datetime

from PyQt5.QtWidgets import (
    QVBoxLayout, QLabel, QScrollArea, QWidget, QFrame,
    QHBoxLayout, QGridLayout, QGraphicsDropShadowEffect,
    QPushButton, QMenu, QSizePolicy, QGraphicsOpacityEffect,
)
from PyQt5.QtCore import (
    Qt, pyqtSignal, pyqtProperty, QSize, QUrl,QTimer,
    QPropertyAnimation, QEasingCurve, QRectF,
)
from PyQt5.QtGui import (
    QColor, QIcon, QPainter, QLinearGradient, QPen, QPainterPath, QCursor,
    QDesktopServices,
)

from ui.wizards.framework import BaseStep, StepValidationResult
from ui.wizards.office_survey.survey_context import SurveyContext
from ui.error_handler import ErrorHandler
from ui.design_system import Colors, ScreenScale
from ui.wizards.office_survey.wizard_styles import (
    STEP_CARD_STYLE, make_step_card, make_icon_header, make_divider,
    DIVIDER_COLOR, ADDRESS_TEXT_COLOR, READONLY_BG,
    PERSON_CARD_STYLE, CONTEXT_MENU_STYLE, MENU_DOTS_STYLE,
    EVIDENCE_AVAILABLE_STYLE, EVIDENCE_WAITING_STYLE,
)
from ui.style_manager import StyleManager
from ui.font_utils import FontManager, create_font
from ui.components.evidence_file_state import make_broken_icon, make_problem_label
from ui.components.icon import Icon
from ui.components.logo import LogoWidget
from ui.components.toast import Toast
from utils.logger import get_logger
from services.api_client import get_api_client
from services.api_worker import ApiWorker
from services.evidence_files import NO_FILE, fetch_evidence_file, has_no_file
from services.translation_manager import tr, get_layout_direction
from services.error_mapper import map_exception
from services.exceptions import humanize_exception, log_exception
from ui.wizards.office_survey.steps.occupancy_claims_step import _is_owner_relation
from services.display_mappings import (
    get_relation_type_display, get_relationship_to_head_display,
    get_unit_status_display,
    get_claim_type_display, get_priority_display,
    get_business_type_display, get_source_display,
    get_claim_status_display, resolve_claim_type,
)
from utils.helpers import birth_year_of, build_hierarchical_address
from ui.components.loading_spinner import LoadingSpinnerOverlay
from ui.components.empty_property_notice import EmptyPropertyNotice, empty_property_text

logger = get_logger(__name__)


_ROLE_PALETTE = {
    'head':     ('#DBEAFE', '#1D4ED8'),
    'spouse':   ('#FAE8FF', '#7E22CE'),
    'wife':     ('#FAE8FF', '#7E22CE'),
    'husband':  ('#FAE8FF', '#7E22CE'),
    'son':      ('#DCFCE7', '#166534'),
    'daughter': ('#DCFCE7', '#166534'),
    'child':    ('#DCFCE7', '#166534'),
    'brother':  ('#FEF3C7', '#B45309'),
    'sister':   ('#FEF3C7', '#B45309'),
    'father':   ('#FFEDD5', '#C2410C'),
    'mother':   ('#FFEDD5', '#C2410C'),
    'other':    ('#E0E7FF', '#4338CA'),
}


# ---------------------------------------------------------------------------
#  _AccentLine  (animated gradient separator)
# ---------------------------------------------------------------------------

class _AccentLine(QWidget):
    """Thin gradient line with animated glow pulse."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(2)
        self._glow_opacity = 0.0
        self._glow_anim = QPropertyAnimation(self, b"glowOpacity")
        self._glow_anim.setDuration(600)
        self._glow_anim.setEasingCurve(QEasingCurve.OutQuad)

    @pyqtProperty(float)
    def glowOpacity(self):
        return self._glow_opacity

    @glowOpacity.setter
    def glowOpacity(self, val: float):
        self._glow_opacity = val
        self.update()

    def pulse(self):
        self._glow_anim.stop()
        self._glow_anim.setStartValue(0.7)
        self._glow_anim.setEndValue(0.0)
        self._glow_anim.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        h = self.height()

        grad = QLinearGradient(0, 0, w, 0)
        grad.setColorAt(0.0, QColor(56, 144, 223, 0))
        grad.setColorAt(0.2, QColor(56, 144, 223, 80))
        grad.setColorAt(0.5, QColor(120, 190, 255, 140))
        grad.setColorAt(0.8, QColor(56, 144, 223, 80))
        grad.setColorAt(1.0, QColor(56, 144, 223, 0))

        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawRect(0, 0, w, h)

        if self._glow_opacity > 0.01:
            glow_alpha = int(self._glow_opacity * 180)
            glow_grad = QLinearGradient(0, 0, w, 0)
            glow_grad.setColorAt(0.0, QColor(56, 144, 223, 0))
            glow_grad.setColorAt(0.3, QColor(91, 168, 240, glow_alpha))
            glow_grad.setColorAt(0.5, QColor(120, 190, 255, min(255, int(glow_alpha * 1.3))))
            glow_grad.setColorAt(0.7, QColor(91, 168, 240, glow_alpha))
            glow_grad.setColorAt(1.0, QColor(56, 144, 223, 0))
            painter.setBrush(glow_grad)
            painter.drawRect(0, 0, w, h)

        painter.end()


# ---------------------------------------------------------------------------
#  _GlowingCard  (card with animated orbiting blue border light)
# ---------------------------------------------------------------------------

class _GlowingCard(QFrame):
    """Card with animated orbiting blue border light."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._glow_phase = 0.0
        self._glow_enabled = True

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 25))
        self.setGraphicsEffect(shadow)

        self.setStyleSheet(
            f"_GlowingCard {{ background-color: {Colors.SURFACE}; border: none; border-radius: 12px; }}"
        )

        self._phase_anim = QPropertyAnimation(self, b"glowPhase")
        self._phase_anim.setDuration(3000)
        self._phase_anim.setStartValue(0.0)
        self._phase_anim.setEndValue(1.0)
        self._phase_anim.setLoopCount(-1)
        self._phase_anim.setEasingCurve(QEasingCurve.Linear)
        self._phase_anim.start()

    @pyqtProperty(float)
    def glowPhase(self):
        return self._glow_phase

    @glowPhase.setter
    def glowPhase(self, val):
        self._glow_phase = val
        self.update()

    def set_glow_enabled(self, enabled):
        self._glow_enabled = enabled
        if enabled and self._phase_anim.state() != QPropertyAnimation.Running:
            self._phase_anim.start()
        elif not enabled:
            self._phase_anim.stop()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        h = self.height()
        r = 12

        bg_path = QPainterPath()
        bg_path.addRoundedRect(QRectF(1, 1, w - 2, h - 2), r, r)
        painter.fillPath(bg_path, QColor(Colors.SURFACE))

        if self._glow_enabled:
            perimeter = 2 * (w + h)
            light_pos = self._glow_phase * perimeter
            border_path = QPainterPath()
            border_path.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), r, r)

            painter.setPen(QPen(QColor(56, 144, 223, 25), 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(border_path)

            for offset in range(-3, 4):
                pos = (light_pos + offset * (perimeter * 0.15 / 6)) % perimeter
                alpha = int(60 * (1 - abs(offset) / 3.5))
                px, py = self._pos_on_rect(pos, w, h)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(56, 144, 223, alpha))
                painter.drawEllipse(int(px) - 3, int(py) - 3, 6, 6)

        painter.end()

    def _pos_on_rect(self, pos, w, h):
        if pos < w:
            return pos, 0
        pos -= w
        if pos < h:
            return w, pos
        pos -= h
        if pos < w:
            return w - pos, h
        pos -= w
        return 0, h - pos


# ---------------------------------------------------------------------------
#  _WatermarkScrollArea  (scroll area with pulsing logo watermark)
# ---------------------------------------------------------------------------

class _WatermarkScrollArea(QScrollArea):
    """Plain scroll area (watermark removed)."""

    def __init__(self, parent=None):
        super().__init__(parent)


# ---------------------------------------------------------------------------
#  ReviewStep
# ---------------------------------------------------------------------------

class ReviewStep(BaseStep):
    """Step 6: Review & Submit — GlowingCard grid layout."""

    edit_requested = pyqtSignal(int)  # Emits step index to edit

    def __init__(self, context: SurveyContext, parent=None, read_only=False):
        self._read_only = read_only
        super().__init__(context, parent)

        self._api_service = get_api_client()

    # ── UI Setup ─────────────────────────────────────────────────────────

    def setup_ui(self):
        """Build the GlowingCard grid inside a watermark scroll area."""
        widget = self
        widget.setLayoutDirection(get_layout_direction())
        widget.setStyleSheet(f"QWidget {{ background-color: {Colors.BACKGROUND}; }}")

        layout = self.main_layout
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Accent line at the top
        self._accent_line = _AccentLine()
        layout.addWidget(self._accent_line)

        # Print the application as a draft (no reference number before finalize)
        print_row = QHBoxLayout()
        print_row.setContentsMargins(ScreenScale.w(16), ScreenScale.h(10), ScreenScale.w(16), 0)
        print_row.addStretch()
        self._print_btn = QPushButton(tr("print.button_draft"))
        self._print_btn.setFixedHeight(ScreenScale.h(36))
        self._print_btn.setCursor(Qt.PointingHandCursor)
        self._print_btn.setFont(create_font(size=11, weight=FontManager.WEIGHT_SEMIBOLD))
        self._print_btn.setStyleSheet("""
            QPushButton {
                background-color: #FFFFFF; color: #2A6CB5;
                border: 1.5px solid rgba(56, 144, 223, 0.35);
                border-radius: 10px; padding: 0 18px;
            }
            QPushButton:hover { background-color: #EFF6FF; border-color: rgba(56, 144, 223, 0.55); }
            QPushButton:pressed { background-color: #DBEAFE; }
        """)
        self._print_btn.clicked.connect(self._on_print_draft)
        print_row.addWidget(self._print_btn)
        layout.addLayout(print_row)

        # Watermark scroll area
        self._scroll = _WatermarkScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(
            f"QScrollArea {{ background-color: {Colors.BACKGROUND}; border: none; }}"
            + StyleManager.scrollbar()
        )

        scroll_content = QWidget()
        scroll_content.setLayoutDirection(get_layout_direction())
        scroll_content.setStyleSheet("background: transparent;")
        scroll_content.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)

        root_grid = QGridLayout(scroll_content)
        root_grid.setContentsMargins(
            ScreenScale.w(16), ScreenScale.h(14),
            ScreenScale.w(16), ScreenScale.h(16),
        )
        root_grid.setHorizontalSpacing(ScreenScale.w(12))
        root_grid.setVerticalSpacing(ScreenScale.h(12))
        for c in range(3):
            root_grid.setColumnStretch(c, 1)
        self._root_grid = root_grid
        self._scroll_layout = root_grid  # backwards-compat attribute

        def _make_summary_card() -> _GlowingCard:
            card = _GlowingCard()
            card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            outer = QVBoxLayout(card)
            outer.setContentsMargins(
                ScreenScale.w(16), ScreenScale.h(12),
                ScreenScale.w(16), ScreenScale.h(12),
            )
            outer.setSpacing(ScreenScale.h(8))
            content = QVBoxLayout()
            content.setSpacing(ScreenScale.h(8))
            outer.addLayout(content)
            return card, content

        # Case status banner (shown only in read-only/case-details mode)
        self.case_status_banner = self._create_case_status_banner()
        self.case_status_banner.hide()
        root_grid.addWidget(self.case_status_banner, 0, 0, 1, 3)

        # Build five summary cards
        self._building_card, self._building_content = _make_summary_card()
        self._applicant_card_widget, self._applicant_content = _make_summary_card()
        self._unit_card, self._unit_content = _make_summary_card()
        self._household_card, self._household_content = _make_summary_card()
        self._persons_card, self._persons_content = _make_summary_card()

        # backwards-compat aliases
        self._building_card_layout = self._building_card.layout()
        self._applicant_card_layout = self._applicant_card_widget.layout()
        self._persons_card_layout = self._persons_card.layout()

        # ── Layout: 3-column responsive grid ────────────────────────
        # Wizard mode (applicant visible):
        #   Row 1:  Building  |  Applicant  |  Unit
        #   Row 2:  Household |  Persons (span 2)
        # Read-only mode (no applicant):
        #   Row 1:  Building  |  Unit  |  Household
        #   Row 2:  Persons (span 3)
        if self._read_only:
            self._applicant_card_widget.hide()
            root_grid.addWidget(self._building_card,  1, 0)
            root_grid.addWidget(self._unit_card,      1, 1)
            root_grid.addWidget(self._household_card, 1, 2)
            root_grid.addWidget(self._persons_card,   2, 0, 1, 3)
        else:
            root_grid.addWidget(self._building_card,          1, 0)
            root_grid.addWidget(self._applicant_card_widget,  1, 1)
            root_grid.addWidget(self._unit_card,              1, 2)
            root_grid.addWidget(self._household_card,         2, 0)
            root_grid.addWidget(self._persons_card,           2, 1, 1, 2)

        root_grid.setRowStretch(3, 1)

        self._scroll.setWidget(scroll_content)
        layout.addWidget(self._scroll, 1)

        # Loading spinner overlay
        self._spinner = LoadingSpinnerOverlay(self)

    # ── Section header helper (matches case_details_page style) ──────

    def _add_section_header(self, layout, icon_name, title, subtitle="", edit_callback=None):
        """Build an icon + title + subtitle header row with optional edit button."""
        header = QWidget()
        header.setStyleSheet("background: transparent; border: none;")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(ScreenScale.w(8))
        header.setLayoutDirection(get_layout_direction())

        icon_label = QLabel()
        icon_label.setFixedSize(ScreenScale.w(28), ScreenScale.h(28))
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setStyleSheet(
            "QLabel { background-color: #EBF5FF; border: 1px solid #DBEAFE; border-radius: 6px; }"
        )
        icon_pixmap = Icon.load_pixmap(icon_name, size=14)
        if icon_pixmap and not icon_pixmap.isNull():
            icon_label.setPixmap(icon_pixmap)

        direction = get_layout_direction()
        is_rtl = direction == Qt.RightToLeft
        header_text_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title_lbl = QLabel(title)
        title_lbl.setLayoutDirection(direction)
        title_lbl.setAlignment(header_text_align)
        title_lbl.setFont(create_font(size=FontManager.WIZARD_STEP_TITLE, weight=FontManager.WEIGHT_SEMIBOLD))
        title_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
        title_box.addWidget(title_lbl)
        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setLayoutDirection(direction)
            sub_lbl.setAlignment(header_text_align)
            sub_lbl.setFont(create_font(size=FontManager.WIZARD_STEP_SUBTITLE, weight=FontManager.WEIGHT_REGULAR))
            sub_lbl.setStyleSheet(f"color: {Colors.WIZARD_SUBTITLE}; background: transparent; border: none;")
            title_box.addWidget(sub_lbl)

        h_layout.addWidget(icon_label)
        h_layout.addLayout(title_box)
        h_layout.addStretch()

        if edit_callback and not self._read_only:
            edit_btn = self._create_edit_icon_button(edit_callback)
            h_layout.addWidget(edit_btn)

        layout.addWidget(header)

    # ── Field helpers ────────────────────────────────────────────────

    def _create_field_pair(self, label_text, value_text):
        """Create a label + value widget pair in a subtle card container."""
        container = QFrame()
        container.setStyleSheet("""
            QFrame {
                background-color: #F8FAFF;
                border: 1px solid #E8EFF6;
                border-radius: 10px;
            }
        """)
        direction = get_layout_direction()
        container.setLayoutDirection(direction)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(
            ScreenScale.w(10), ScreenScale.h(6),
            ScreenScale.w(10), ScreenScale.h(6),
        )
        layout.setSpacing(2)

        is_rtl = direction == Qt.RightToLeft
        text_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        lbl = QLabel(label_text)
        lbl.setLayoutDirection(direction)
        lbl.setFont(create_font(size=FontManager.WIZARD_FIELD_LABEL, weight=FontManager.WEIGHT_SEMIBOLD))
        lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
        lbl.setAlignment(text_align)

        val = QLabel(str(value_text) if value_text else "-")
        val.setLayoutDirection(direction)
        val.setFont(create_font(size=FontManager.WIZARD_CARD_VALUE, weight=FontManager.WEIGHT_REGULAR))
        val.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none;")
        val.setAlignment(text_align)
        val.setWordWrap(True)

        layout.addWidget(lbl)
        layout.addWidget(val)
        return container

    def _create_section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setFont(create_font(size=FontManager.WIZARD_CARD_LABEL, weight=FontManager.WEIGHT_SEMIBOLD))
        lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
        return lbl

    def _create_badge(self, text, bg_color, text_color):
        badge = QLabel(str(text))
        badge.setFont(create_font(size=9, weight=FontManager.WEIGHT_SEMIBOLD))
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedHeight(ScreenScale.h(24))
        badge.setStyleSheet(
            f"QLabel {{ background-color: {bg_color}; color: {text_color}; "
            f"border: none; border-radius: 12px; padding: 2px 12px; }}"
        )
        return badge

    def _create_divider(self):
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {Colors.BORDER_DEFAULT}; border: none;")
        return line

    def _create_empty_state(self, message):
        lbl = QLabel(message)
        lbl.setFont(create_font(size=FontManager.SIZE_BODY, weight=FontManager.WEIGHT_REGULAR))
        lbl.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none;")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setMinimumHeight(ScreenScale.h(40))
        return lbl

    # ── Edit buttons ─────────────────────────────────────────────────

    def _request_edit(self, step_index: int):
        """Emit signal requesting wizard to enter edit mode for a step."""
        self.edit_requested.emit(step_index)

    def _edit_unit_info(self):
        """Open the unit dialog in edit mode to modify the selected unit's info."""
        from ui.wizards.office_survey.dialogs.unit_dialog import UnitDialog
        from PyQt5.QtWidgets import QDialog

        unit = self.context.unit
        if not unit or not self.context.building:
            return

        survey_id = self.context.get_data("survey_id")
        if not survey_id:
            Toast.show_toast(self.window() or self, tr("wizard.unit.no_survey_error"), Toast.WARNING)
            return

        main_window = self.window()
        auth_token = getattr(main_window, '_api_token', None) if main_window else None

        unit_data = {
            'unit_uuid': unit.unit_uuid,
            'building_uuid': self.context.building.building_uuid,
            'unit_type': unit.unit_type,
            'apartment_status': getattr(unit, 'apartment_status', None),
            'floor_number': getattr(unit, 'floor_number', None),
            'unit_number': unit.unit_number or getattr(unit, 'apartment_number', None),
            'apartment_number': unit.unit_number or getattr(unit, 'apartment_number', None),
            'number_of_rooms': getattr(unit, 'number_of_rooms', 0),
            'area_sqm': getattr(unit, 'area_sqm', None),
            'property_description': getattr(unit, 'property_description', None),
        }

        dialog = UnitDialog(
            building=self.context.building,
            db=self.context.db,
            unit_data=unit_data,
            parent=main_window,
            auth_token=auth_token,
            survey_id=survey_id,
        )

        if dialog.exec_() == QDialog.Accepted:
            updated = getattr(dialog, '_updated_unit_data', None) or {}
            new_form_data = dialog.get_unit_data()
            for attr in ('unit_type', 'apartment_status', 'floor_number',
                         'unit_number', 'apartment_number', 'number_of_rooms',
                         'area_sqm', 'property_description'):
                value = new_form_data.get(attr)
                if value is not None:
                    try:
                        setattr(unit, attr, value)
                    except Exception:
                        pass
            self._populate_unit_card()

    def _create_edit_icon_button(self, callback) -> QPushButton:
        """Create a small edit icon button for card headers."""
        btn = QPushButton()
        btn.setFixedSize(ScreenScale.w(32), ScreenScale.h(32))
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:0, y2:1,
                    stop:0 #FFFFFF, stop:1 #F0F4FA
                );
                border: 1.5px solid rgba(56, 144, 223, 0.2);
                border-radius: 8px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:0, y2:1,
                    stop:0 #EFF6FF, stop:1 #DBEAFE
                );
                border: 1.5px solid rgba(56, 144, 223, 0.4);
            }
            QPushButton:pressed { background: #DBEAFE; }
        """)
        icon_pixmap = Icon.load_pixmap("edit-02", 14)
        if icon_pixmap and not icon_pixmap.isNull():
            btn.setIcon(QIcon(icon_pixmap))
            btn.setIconSize(QSize(14, 14))
        else:
            btn.setText("\u270E")
            btn.setStyleSheet(btn.styleSheet() + "QPushButton { color: #3890DF; font-size: 14px; }")
        btn.clicked.connect(callback)
        return btn

    def _create_edit_menu_button(self, callback) -> QPushButton:
        """Create a menu button with a single edit action (legacy support)."""
        menu_btn = QPushButton("\u22EE")
        menu_btn.setFixedSize(ScreenScale.w(36), ScreenScale.h(36))
        menu_btn.setStyleSheet(MENU_DOTS_STYLE)
        menu_btn.setCursor(Qt.PointingHandCursor)

        menu = QMenu(menu_btn)
        menu.setLayoutDirection(get_layout_direction())
        menu.setStyleSheet(CONTEXT_MENU_STYLE)

        edit_action = menu.addAction(tr("wizard.review.edit"))
        edit_action.triggered.connect(callback)

        menu_btn.clicked.connect(
            lambda: menu.exec_(menu_btn.mapToGlobal(menu_btn.rect().bottomRight()))
        )
        return menu_btn

    # ── Case status banner ───────────────────────────────────────────

    def _create_case_status_banner(self) -> QFrame:
        banner = QFrame()
        banner.setObjectName("caseStatusBanner")
        banner.setFixedHeight(ScreenScale.h(48))
        banner.setLayoutDirection(get_layout_direction())
        banner.setStyleSheet("""
            QFrame#caseStatusBanner {
                background-color: #FFF7ED;
                border: 1px solid #FED7AA;
                border-radius: 8px;
            }
        """)
        b_layout = QHBoxLayout(banner)
        b_layout.setContentsMargins(16, 0, 16, 0)

        is_rtl = get_layout_direction() == Qt.RightToLeft
        banner_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        self._case_status_label = QLabel(tr("review.case.open"))
        self._case_status_label.setFont(create_font(size=10, weight=FontManager.WEIGHT_SEMIBOLD))
        self._case_status_label.setStyleSheet("color: #C2410C; background: transparent; border: none;")
        self._case_status_label.setAlignment(banner_align)
        b_layout.addWidget(self._case_status_label)
        return banner

    # ── Layout helpers ───────────────────────────────────────────────

    def _add_shadow(self, widget: QWidget):
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(24)
        shadow.setXOffset(0)
        shadow.setYOffset(4)
        shadow.setColor(QColor(0, 0, 0, 18))
        widget.setGraphicsEffect(shadow)

    def _clear_layout(self, layout):
        if not layout:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    # ── Person row ───────────────────────────────────────────────────
    def _get_person_designations(self, person: dict):
        designations = []

        person_id = str(person.get("person_id") or "").strip()
        contact_person_id = str(
            self.context.get_data("contact_person_id") or ""
        ).strip()

        if contact_person_id:
            is_contact_person = person_id == contact_person_id
        else:
            is_contact_person = bool(
                person.get("_is_applicant")
                or person.get("_is_contact_person")
            )

        claimant_person_ids = {
            relation.get("person_id")
            for relation in (self.context.relations or [])
            if relation.get("person_id")
        }

        is_right_claimant = person_id in claimant_person_ids

        if is_contact_person:
            designations.append("contact_person")

        if is_right_claimant:
            designations.append("right_claimant")

        return designations
    def _create_designation_badge(self, text: str, background: str, color: str):
        badge = QLabel(text)

        badge.setFont(
            create_font(
                size=11,
                weight=FontManager.WEIGHT_SEMIBOLD,
            )
        )

        badge.setStyleSheet(f"""
            QLabel {{
                background-color: {background};
                color: {color};
                border: none;
                border-radius: 8px;
                padding: 4px 8px;
            }}
        """)

        badge.setSizePolicy(
            QSizePolicy.Fixed,
            QSizePolicy.Fixed,
        )

        return badge

    def _create_person_row(self, person: dict, alt_bg: bool = False) -> QWidget:
        """Compact person card with a link to view full review details in a dialog."""
        is_rtl = get_layout_direction() == Qt.RightToLeft

        card = QFrame()
        card.setObjectName("ReviewPersonCard")
        card.setLayoutDirection(get_layout_direction())
        card.setMinimumWidth(ScreenScale.w(260))
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        bg = "#F8FAFF" if alt_bg else "#FFFFFF"
        card.setStyleSheet(f"""
            QFrame#ReviewPersonCard {{
                background-color: {bg};
                border: 1px solid #E2EAF2;
                border-radius: {ScreenScale.w(12)}px;
            }}
            QFrame#ReviewPersonCard:hover {{
                border-color: #3890DF;
                background-color: #F0F7FF;
            }}
        """)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(16)
        shadow.setXOffset(0)
        shadow.setYOffset(3)
        shadow.setColor(QColor(15, 23, 42, 20))
        card.setGraphicsEffect(shadow)

        v = QVBoxLayout(card)
        v.setContentsMargins(
            ScreenScale.w(14), ScreenScale.h(12),
            ScreenScale.w(14), ScreenScale.h(10),
        )
        v.setSpacing(ScreenScale.h(8))

        top = QHBoxLayout()
        top.setSpacing(ScreenScale.w(8))
        top.setContentsMargins(0, 0, 0, 0)

        full_name = f"{person.get('first_name', '')} {person.get('father_name', '')} {person.get('last_name', '')}".strip()
        if not full_name:
            full_name = person.get('full_name', person.get('name', '-'))

        direction = get_layout_direction()
        name_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        name_lbl = QLabel(full_name or '-')
        name_lbl.setLayoutDirection(direction)
        name_lbl.setFont(create_font(size=13, weight=FontManager.WEIGHT_BOLD))
        name_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
        name_lbl.setAlignment(name_align)
        name_lbl.setWordWrap(True)
        top.addWidget(name_lbl, 1)
        v.addLayout(top)
        designations = self._get_person_designations(person)
        if designations:
            designation_row = QHBoxLayout()
            designation_row.setContentsMargins(0, 0, 0, 0)
            designation_row.setSpacing(ScreenScale.w(6))

            if "contact_person" in designations:
                designation_row.addWidget(
                    self._create_designation_badge(
                        tr("wizard.review.designation_contact_person"),
                        "#E0F2FE",
                        "#0369A1",
                    )
                )

            if "right_claimant" in designations:
                designation_row.addWidget(
                    self._create_designation_badge(
                        tr("wizard.review.designation_right_claimant"),
                        "#DCFCE7",
                        "#166534",
                    )
                )

            designation_row.addStretch(1)

            v.addLayout(designation_row)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        view_btn = QPushButton(tr("wizard.review.view_personal_info"))
        view_btn.setCursor(Qt.PointingHandCursor)
        view_btn.setFont(create_font(size=FontManager.WIZARD_FIELD_LABEL, weight=FontManager.WEIGHT_SEMIBOLD))
        view_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #3890DF;
                border: none;
                padding: 4px 0;
            }
            QPushButton:hover { color: #1D4ED8; }
        """)
        view_btn.clicked.connect(lambda _=False, p=person: self._show_person_review_dialog(p))
        if is_rtl:
            btn_row.addWidget(view_btn)
            btn_row.addStretch(1)
        else:
            btn_row.addStretch(1)
            btn_row.addWidget(view_btn)
        v.addLayout(btn_row)

        return card

    def _ensure_person_documents(self, person: dict):
        """Lazily fetch this person's ID photos and relation evidences from the
        server so they show in the review popup after a reopen.

        Persons loaded from the API (`_normalize_api_person`) carry no document
        keys; this populates `_uploaded_files` (ID photos) and
        `_relation_uploaded_files` (relation evidences) in place. Cached helpers
        make repeat opens instant; relation evidences are flagged
        `_server_existing` so they are never re-linked on save.
        """
        if not isinstance(person, dict):
            return
        from services.api_client import get_api_client
        api = get_api_client()
        if not api:
            return
        person_id = person.get('person_id')

        if person_id and not person.get('_uploaded_files'):
            try:
                from utils.helpers import download_identification_document_file
                docs = api.get_person_identification_documents_for_survey(person_id) or []
                paths = []
                for d in docs:
                    ev_id = d.get('id') or d.get('evidenceId') or d.get('Id') or ''
                    if not ev_id:
                        continue
                    fn = d.get('originalFileName') or d.get('fileName') or f"{ev_id}.jpg"
                    local = download_identification_document_file(person_id, ev_id, fn)
                    if local:
                        paths.append(local)
                if paths:
                    person['_uploaded_files'] = paths
            except Exception as e:
                logger.warning(f"Review: could not load ID photos for {person_id}: {e}")

        survey_id = self.context.get_data('survey_id')
        if survey_id and not person.get('_relation_uploaded_files'):
            rel_id = person.get('_relation_id')
            # Persons loaded from the API carry no _relation_id; resolve it from
            # the unit's relations by matching person_id so this works even when
            # the claims-step enrichment hasn't run yet.
            if not rel_id and person_id:
                unit_id = None
                if self.context.unit:
                    unit_id = getattr(self.context.unit, 'unit_uuid', None)
                elif getattr(self.context, 'new_unit_data', None):
                    unit_id = self.context.new_unit_data.get('unit_uuid')
                if unit_id:
                    try:
                        for r in (api.get_unit_relations(survey_id, unit_id) or []):
                            if (r.get('personId') or r.get('PersonId')) == person_id:
                                rel_id = r.get('id') or r.get('Id') or r.get('relationId')
                                person['_relation_id'] = rel_id
                                break
                    except Exception as e:
                        logger.warning(f"Review: could not resolve relation id for {person_id}: {e}")
            if rel_id:
                try:
                    evs = api.get_relation_evidences(survey_id, rel_id) or []
                    entries = []
                    for ev in evs:
                        ev_id = ev.get('id') or ev.get('evidenceId') or ev.get('Id') or ''
                        if not ev_id:
                            continue
                        entries.append({
                            'path': '',
                            'evidence_id': ev_id,
                            'evidence_type': ev.get('evidenceType') or ev.get('EvidenceType') or ev.get('type'),
                            'reference_number': (ev.get('documentReferenceNumber')
                                                 or ev.get('DocumentReferenceNumber')
                                                 or ev.get('referenceNumber') or ''),
                            'issue_date': ev.get('documentIssuedDate') or ev.get('DocumentIssuedDate') or '',
                            '_selected_existing': True,
                            '_server_existing': True,
                            '_display_name': ev.get('originalFileName') or ev.get('OriginalFileName') or ev_id,
                            '_no_file': has_no_file(ev),
                        })
                    if entries:
                        person['_relation_uploaded_files'] = entries
                        logger.info(f"Review: loaded {len(entries)} relation evidence(s) for {person_id}")
                except Exception as e:
                    logger.warning(f"Review: could not load relation evidences for {rel_id}: {e}")

    def _show_person_review_dialog(self, person: dict):
        """Open a separate dialog with the expanded person review (mobile-like)."""
        from PyQt5.QtWidgets import QDialog, QScrollArea, QApplication
        from services.display_mappings import (
            get_evidence_type_display, get_relation_type_display, get_claim_type_display,
        )

        self._ensure_person_documents(person)

        dlg = QDialog(self)
        dlg.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        dlg.setAttribute(Qt.WA_TranslucentBackground)
        dlg.setLayoutDirection(get_layout_direction())

        screen = QApplication.primaryScreen().availableGeometry()
        target_w = min(ScreenScale.w(520), int(screen.width() * 0.45))
        target_h = max(ScreenScale.h(620), int(screen.height() * 0.82))
        dlg.setMinimumWidth(ScreenScale.w(440))
        dlg.setMaximumWidth(ScreenScale.w(600))
        dlg.setMinimumHeight(ScreenScale.h(560))
        dlg.setMaximumHeight(int(screen.height() * 0.92))
        dlg.resize(target_w, target_h)

        container = QFrame(dlg)
        container.setObjectName("PersonReviewContainer")
        container.setStyleSheet(f"""
            QFrame#PersonReviewContainer {{
                background-color: #FFFFFF;
                border-radius: {ScreenScale.w(12)}px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(30)
        shadow.setColor(QColor(0, 0, 0, 60))
        shadow.setOffset(0, 6)
        container.setGraphicsEffect(shadow)

        container.setLayoutDirection(get_layout_direction())

        c_layout = QVBoxLayout(container)
        c_layout.setContentsMargins(
            ScreenScale.w(20), ScreenScale.h(18),
            ScreenScale.w(20), ScreenScale.h(16),
        )
        c_layout.setSpacing(ScreenScale.h(10))

        full_name = f"{person.get('first_name', '')} {person.get('father_name', '')} {person.get('last_name', '')}".strip()
        if not full_name:
            full_name = person.get('full_name', person.get('name', '-'))

        is_rtl_dlg = get_layout_direction() == Qt.RightToLeft
        absolute_align = (Qt.AlignRight if is_rtl_dlg else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(ScreenScale.w(8))

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(ScreenScale.w(30), ScreenScale.h(30))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: #64748B;
                border: none;
                font-size: {ScreenScale.w(15)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{ background-color: #F1F5F9; border-radius: {ScreenScale.w(6)}px; }}
        """)
        close_btn.clicked.connect(dlg.reject)

        title_lbl = QLabel(full_name or '-')
        title_lbl.setFont(create_font(size=FontManager.SIZE_HEADING, weight=FontManager.WEIGHT_BOLD))
        title_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent;")
        title_lbl.setLayoutDirection(get_layout_direction())
        title_lbl.setAlignment(absolute_align)

        person_icon = QLabel()
        person_icon.setFixedSize(ScreenScale.w(28), ScreenScale.h(28))
        person_icon.setAlignment(Qt.AlignCenter)
        person_icon.setStyleSheet(
            f"QLabel {{ background-color: #EBF5FF; border: 1px solid #DBEAFE; "
            f"border-radius: {ScreenScale.w(6)}px; }}"
        )
        _pm = Icon.load_pixmap("user-account", size=ScreenScale.w(16))
        if _pm and not _pm.isNull():
            person_icon.setPixmap(_pm)

        header_row.addWidget(person_icon)
        header_row.addWidget(title_lbl)
        header_row.addStretch(1)
        header_row.addWidget(close_btn)
        c_layout.addLayout(header_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"QScrollArea {{ background: transparent; border: none; }} {StyleManager.scrollbar()}")
        scroll_content = QWidget()
        scroll_content.setStyleSheet("background: transparent;")
        sv = QVBoxLayout(scroll_content)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(ScreenScale.h(8))

        sv.addWidget(self._build_review_personal_section(person))

        #sv.addWidget(self._build_review_claims_section(
            #person, get_evidence_type_display, get_relation_type_display, get_claim_type_display,
        #))

        sv.addStretch(1)
        scroll.setWidget(scroll_content)
        c_layout.addWidget(scroll, 1)

        main_layout = QVBoxLayout(dlg)
        m = ScreenScale.w(12)
        main_layout.setContentsMargins(m, m, m, m)
        main_layout.addWidget(container)
        dlg.exec_()

    def _review_section_header(self, icon_name: str, text: str,
                               title_size: int = None) -> QWidget:
        """Build an icon-badge + title row that stays right-aligned in RTL."""
        is_rtl = get_layout_direction() == Qt.RightToLeft
        if title_size is None:
            title_size = FontManager.SIZE_SUBHEADING
        wrap = QWidget()
        wrap.setLayoutDirection(get_layout_direction())
        wrap.setStyleSheet("background: transparent; border: none;")
        h = QHBoxLayout(wrap)
        h.setContentsMargins(0, ScreenScale.h(2), 0, ScreenScale.h(2))
        h.setSpacing(ScreenScale.w(8))

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(ScreenScale.w(26), ScreenScale.h(26))
        icon_lbl.setAlignment(Qt.AlignCenter)
        icon_lbl.setStyleSheet(
            f"QLabel {{ background-color: #EBF5FF; border: 1px solid #DBEAFE; "
            f"border-radius: {ScreenScale.w(6)}px; }}"
        )
        pm = Icon.load_pixmap(icon_name, size=ScreenScale.w(14))
        if pm and not pm.isNull():
            icon_lbl.setPixmap(pm)

        title_lbl = QLabel(text)
        title_lbl.setFont(create_font(size=title_size, weight=FontManager.WEIGHT_BOLD))
        title_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent;")
        title_lbl.setLayoutDirection(get_layout_direction())
        title_lbl.setAlignment(
            (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter
        )

        h.addWidget(icon_lbl)
        h.addWidget(title_lbl)
        h.addStretch(1)
        return wrap

    def _build_review_personal_section(self, person: dict) -> QWidget:
        is_rtl = get_layout_direction() == Qt.RightToLeft
        align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter
        wrap = QFrame()
        wrap.setLayoutDirection(get_layout_direction())
        wrap.setStyleSheet("background: transparent; border: none;")
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, ScreenScale.h(4), 0, ScreenScale.h(4))
        v.setSpacing(ScreenScale.h(8))

        v.addWidget(self._review_section_header(
            "user-account", tr("wizard.review.personal_info"),
        ))

        gender_val = person.get("gender")
        if isinstance(gender_val, str):
            gender_text = tr(f"mapping.gender.{gender_val.lower()}") if gender_val.lower() in ("male", "female") else gender_val
        elif gender_val == 1:
            gender_text = tr("mapping.gender.male")
        elif gender_val == 2:
            gender_text = tr("mapping.gender.female")
        else:
            gender_text = "N/A"

        def _val(v):
            return str(v) if v not in (None, "", "None") else "N/A"

        rows = [
            (tr("wizard.person_dialog.national_id"), _val(person.get("national_id"))),
            (tr("wizard.person_dialog.phone"), _val(person.get("landline"))),
            (tr("wizard.person_dialog.mobile"), _val(person.get("phone"))),
            (tr("wizard.person_dialog.gender"), gender_text),
            (tr("wizard.person_dialog.father_name"), _val(person.get("father_name"))),
            (tr("wizard.person_dialog.mother_name"), _val(person.get("mother_name"))),
            (tr("wizard.person_dialog.birth_date"), _val(birth_year_of(person.get("birth_date")))),
        ]
        for label, value in rows:
            v.addWidget(self._review_kv_row(label, value))

        id_files = person.get("_uploaded_files") or []
        if id_files:
            v.addSpacing(ScreenScale.h(4))
            photos_lbl = QLabel(tr("wizard.review.personal_photos"))
            photos_lbl.setFont(create_font(size=FontManager.SIZE_SUBHEADING, weight=FontManager.WEIGHT_BOLD))
            photos_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent;")
            photos_lbl.setLayoutDirection(get_layout_direction())
            photos_lbl.setAlignment(align)
            v.addWidget(photos_lbl)

            thumbs_row = QHBoxLayout()
            thumbs_row.setContentsMargins(0, 0, 0, 0)
            thumbs_row.setSpacing(ScreenScale.w(8))
            for path in id_files[:6]:
                thumbs_row.addWidget(self._review_photo_thumb(path))
            thumbs_row.addStretch(1)
            v.addLayout(thumbs_row)

        return wrap

    def _review_kv_row(self, label: str, value: str) -> QWidget:
        is_rtl = get_layout_direction() == Qt.RightToLeft
        row_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter
        row = QFrame()
        row.setLayoutDirection(get_layout_direction())
        row.setStyleSheet("background: transparent; border: none;")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, ScreenScale.h(3), 0, ScreenScale.h(3))
        h.setSpacing(ScreenScale.w(6))
        lbl = QLabel(f"{label}:")
        lbl.setFont(create_font(size=FontManager.SIZE_SUBHEADING, weight=FontManager.WEIGHT_SEMIBOLD))
        lbl.setStyleSheet("color: #1F2937; background: transparent;")
        lbl.setLayoutDirection(get_layout_direction())
        lbl.setAlignment(row_align)
        val = QLabel(value)
        val.setFont(create_font(size=FontManager.SIZE_SUBHEADING, weight=FontManager.WEIGHT_REGULAR))
        val.setStyleSheet("color: #1F2937; background: transparent;")
        val.setWordWrap(True)
        val.setLayoutDirection(get_layout_direction())
        val.setAlignment(row_align)
        h.addWidget(lbl, 0)
        h.addWidget(val, 0)
        h.addStretch(1)
        return row

    def _review_photo_thumb(self, path: str) -> QWidget:
        import os as _os
        thumb = QLabel()
        thumb.setFixedSize(ScreenScale.w(56), ScreenScale.h(56))
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setStyleSheet(f"""
            QLabel {{
                border: 1px solid #DBEAFE;
                border-radius: {ScreenScale.w(8)}px;
                background-color: #F0F7FF;
            }}
        """)
        thumb.setCursor(Qt.PointingHandCursor)
        if path and _os.path.exists(path):
            from PyQt5.QtGui import QPixmap
            pm = QPixmap(path)
            if not pm.isNull():
                thumb.setPixmap(pm.scaled(
                    ScreenScale.w(50), ScreenScale.h(50),
                    Qt.KeepAspectRatio, Qt.SmoothTransformation
                ))
            else:
                thumb.setText("")
        else:
            thumb.setText("📄")

        def _open(e, fp=path):
            import os as __os
            if fp and __os.path.exists(fp):
                from PyQt5.QtGui import QDesktopServices
                QDesktopServices.openUrl(QUrl.fromLocalFile(fp))
        thumb.mousePressEvent = _open
        return thumb

    def _build_review_claims_section(self, person: dict,
                                     ev_type_display, rel_type_display, claim_type_display):
        rel = person.get("relation_data") or {}
        claim_type = resolve_claim_type(rel.get("claim_type"), rel.get("rel_type"))
        docs = person.get("_relation_uploaded_files") or []

        wrap = QFrame()
        wrap.setLayoutDirection(get_layout_direction())
        wrap.setStyleSheet("background: transparent; border: none;")
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, ScreenScale.h(8), 0, 0)
        v.setSpacing(ScreenScale.h(8))

        v.addWidget(self._review_section_header(
            "list", tr("wizard.review.claims_details"),
        ))
        v.addWidget(self._review_section_header(
            "user-account", tr("wizard.review.claim_type"),
            title_size=FontManager.SIZE_BODY,
        ))

        if claim_type is not None:
            v.addWidget(self._review_kv_row(
                tr("wizard.review.claim_type_label"),
                get_claim_type_display(claim_type),
            ))
        share = rel.get("ownership_share")
        if share and claim_type == 1:
            v.addWidget(self._review_kv_row(
                tr("wizard.review.ownership_share"),
                f"{share} {tr('wizard.review.shares')}",
            ))
        if rel.get("evidence_desc"):
            v.addWidget(self._review_kv_row(
                tr("wizard.review.description"),
                str(rel.get("evidence_desc")),
            ))
        if rel.get("notes"):
            v.addWidget(self._review_kv_row(
                tr("wizard.review.notes"),
                str(rel.get("notes")),
            ))

        if docs:
            v.addSpacing(ScreenScale.h(6))
            v.addWidget(self._review_section_header(
                "user-account", tr("wizard.review.personal_claims"),
                title_size=FontManager.SIZE_BODY,
            ))
            for entry in docs:
                v.addWidget(self._review_doc_card(entry, ev_type_display))

        return wrap

    def _review_doc_card(self, entry: dict, ev_type_display) -> QWidget:
        import os as _os
        is_rtl = get_layout_direction() == Qt.RightToLeft
        align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter
        wrap = QFrame()
        wrap.setLayoutDirection(get_layout_direction())
        wrap.setStyleSheet(f"""
            QFrame {{
                background-color: #F8FAFF;
                border: 1px solid #DBEAFE;
                border-radius: {ScreenScale.w(8)}px;
            }}
        """)
        v = QVBoxLayout(wrap)
        v.setContentsMargins(
            ScreenScale.w(12), ScreenScale.h(10),
            ScreenScale.w(12), ScreenScale.h(10),
        )
        v.setSpacing(ScreenScale.h(4))

        ev_type = entry.get("evidence_type")
        if ev_type is not None and ev_type_display:
            v.addWidget(self._review_kv_row(
                tr("wizard.person_dialog.supporting_documents"),
                ev_type_display(ev_type),
            ))
        ref_num = entry.get("reference_number")
        if ref_num:
            v.addWidget(self._review_kv_row(
                tr("wizard.person_dialog.document_reference_number"),
                str(ref_num),
            ))
        issue_date = entry.get("issue_date")
        if issue_date:
            v.addWidget(self._review_kv_row(
                tr("wizard.person_dialog.document_issue_date"),
                str(issue_date)[:10],
            ))

        # Resolve a local file: in-session uploads carry a path; server
        # evidences are downloaded (cached) so they preview inline too.
        path = entry.get("path") or ""
        problem = None
        if (not path or not _os.path.exists(path)) and entry.get("_no_file"):
            path, problem = "", NO_FILE
        elif (not path or not _os.path.exists(path)) and entry.get("evidence_id"):
            try:
                path, problem = fetch_evidence_file(
                    entry["evidence_id"],
                    entry.get("_display_name") or entry["evidence_id"],
                )
            except Exception as e:
                logger.warning(
                    f"Review: could not download evidence {entry.get('evidence_id')}: {e}"
                )
                path = ""

        if path and _os.path.exists(path):
            v.addWidget(self._review_doc_preview(path))
        elif problem:
            broken = QHBoxLayout()
            broken.setSpacing(ScreenScale.w(8))
            broken.addWidget(make_broken_icon(ScreenScale.h(44), problem))
            broken.addWidget(make_problem_label(problem, FontManager.SIZE_BODY))
            broken.addStretch(1)
            v.addLayout(broken)

        return wrap

    def _review_doc_preview(self, path: str) -> QWidget:
        """Inline, clickable document preview: an image thumbnail for images, a
        file tile otherwise. Clicking opens it full-size with the system app —
        no separate button."""
        import os as _os
        from PyQt5.QtGui import QPixmap, QDesktopServices

        preview = QLabel()
        preview.setCursor(Qt.PointingHandCursor)
        preview.setAlignment(Qt.AlignCenter)
        preview.setStyleSheet(f"""
            QLabel {{
                border: 1px solid #DBEAFE;
                border-radius: {ScreenScale.w(8)}px;
                background-color: #F0F7FF;
            }}
        """)
        preview.setToolTip(_os.path.basename(path))

        ext = _os.path.splitext(path)[1].lower()
        pm = QPixmap(path) if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp") else QPixmap()
        if not pm.isNull():
            preview.setFixedSize(ScreenScale.w(190), ScreenScale.h(190))
            preview.setPixmap(pm.scaled(
                ScreenScale.w(184), ScreenScale.h(184),
                Qt.KeepAspectRatio, Qt.SmoothTransformation,
            ))
        else:
            preview.setFixedSize(ScreenScale.w(190), ScreenScale.h(74))
            preview.setText("📄  " + tr("wizard.review.document"))
            preview.setFont(create_font(size=FontManager.SIZE_SUBHEADING, weight=FontManager.WEIGHT_SEMIBOLD))

        def _open(e, fp=path):
            import os as __os
            if fp and __os.path.exists(fp):
                QDesktopServices.openUrl(QUrl.fromLocalFile(fp))
        preview.mousePressEvent = _open
        return preview

    # ── Map dialog ───────────────────────────────────────────────────

    def _open_map_dialog(self):
        from ui.components.building_map_dialog_v2 import show_building_map_dialog

        auth_token = None
        try:
            main_window = self
            while main_window and not hasattr(main_window, 'current_user'):
                main_window = main_window.parent()
            if main_window and hasattr(main_window, 'current_user') and main_window.current_user:
                auth_token = getattr(main_window.current_user, '_api_token', None)
        except Exception as e:
            logger.warning(f"Could not get auth token: {e}")

        building = self.context.building
        if building:
            show_building_map_dialog(
                db=self.context.db,
                selected_building_id=building.building_uuid or building.building_id,
                auth_token=auth_token,
                read_only=True,
                selected_building=building,
                parent=self
            )

    # ══════════════════════════════════════════════════════════════════
    #  POPULATE ALL CARDS
    # ══════════════════════════════════════════════════════════════════

    def _populate_review(self):
        """Populate all summary cards with data from context."""
        self._populate_case_status_banner()
        self._populate_building_card()
        self._populate_applicant_card()
        self._populate_unit_card()
        self._populate_household_card()
        self._populate_persons_card()
        self._accent_line.pulse()

    # ── Case Status Banner ───────────────────────────────────────────

    def _populate_case_status_banner(self):
        has_owner = False
        owner_has_evidence = False

        for p in (self.context.persons or []):
            role = p.get('person_role') or p.get('relationship_type')
            if _is_owner_relation(role):
                has_owner = True
                rel_files = p.get('_relation_uploaded_files') or []
                has_docs_flag = p.get('relation_data', {}).get('has_documents', False)
                if rel_files or has_docs_flag:
                    owner_has_evidence = True
                break

        if has_owner and owner_has_evidence:
            text = tr("review.case.closed")
            text_color = "#15803D"
            bg_color, border_color = "#F0FDF4", "#BBF7D0"
        elif has_owner:
            text = tr("review.case.pending_evidence")
            text_color = "#92400E"
            bg_color, border_color = "#FFFBEB", "#FDE68A"
        else:
            text = tr("review.case.open")
            text_color = "#C2410C"
            bg_color, border_color = "#FFF7ED", "#FED7AA"

        self._case_status_label.setText(text)
        self._case_status_label.setStyleSheet(
            f"color: {text_color}; background: transparent; border: none;"
        )
        self.case_status_banner.setStyleSheet(f"""
            QFrame#caseStatusBanner {{
                background-color: {bg_color};
                border: 1px solid {border_color};
                border-radius: 8px;
            }}
        """)

    # ── Survey Info Card ─────────────────────────────────────────────

    def _populate_survey_card(self):
        self._clear_layout(self._survey_content)

        self._add_section_header(
            self._survey_content, "data",
            tr("wizard.review.step_title"),
            tr("wizard.review.step_description"),
        )

        grid = QGridLayout()
        grid.setSpacing(16)

        ctx = self.context
        ref = ctx.get_data("survey_id") or "-"
        created = ""
        if ctx.created_at:
            try:
                created = ctx.created_at.strftime("%Y-%m-%d")
            except Exception:
                created = str(ctx.created_at)

        status = getattr(ctx, 'status', '') or ctx.get_data("status") or ""
        is_draft = str(status).lower() in ("draft", "1", "")
        status_display = tr("page.case_details.status_draft") if is_draft else tr("page.case_details.status_completed")

        source = getattr(ctx, 'source', '') or ctx.get_data("source") or ""
        source_display = get_source_display(source) if source else "-"

        grid.addWidget(self._create_field_pair(tr("page.case_details.ref_number"), ref), 0, 0)
        grid.addWidget(self._create_field_pair(tr("wizard.review.survey_date"), created or "-"), 0, 1)
        grid.addWidget(self._create_field_pair(tr("wizard.review.case_status"), status_display), 0, 2)
        grid.addWidget(self._create_field_pair(tr("wizard.review.source"), source_display), 0, 3)

        self._survey_content.addLayout(grid)

    # ── Building Card (half width) ───────────────────────────────────

    def _populate_building_card(self):
        self._clear_layout(self._building_content)

        self._add_section_header(
            self._building_content, "blue",
            tr("wizard.review.building_card_title"),
            tr("wizard.review.building_card_subtitle"),
        )

        if not self.context.building:
            self._building_content.addWidget(
                self._create_empty_state(tr("wizard.building.not_selected"))
            )
            return

        building = self.context.building
        building_code = str(building.building_id) if hasattr(building, 'building_id') else "-"

        direction = get_layout_direction()
        is_rtl = direction == Qt.RightToLeft
        text_align = (Qt.AlignRight if is_rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter

        code_lbl = QLabel(building_code)
        code_lbl.setLayoutDirection(direction)
        code_lbl.setFont(create_font(size=FontManager.WIZARD_CARD_VALUE, weight=FontManager.WEIGHT_SEMIBOLD))
        code_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
        code_lbl.setAlignment(text_align)
        self._building_content.addWidget(code_lbl)

        address = build_hierarchical_address(building_obj=building, unit_obj=None, include_unit=False)
        addr_bar = QFrame()
        addr_bar.setLayoutDirection(get_layout_direction())
        addr_bar.setStyleSheet(
            "QFrame { background-color: #F0F4FA; border: 1px solid #DBEAFE; border-radius: 10px; }"
        )
        addr_row = QHBoxLayout(addr_bar)
        addr_row.setContentsMargins(
            ScreenScale.w(12), ScreenScale.h(6),
            ScreenScale.w(12), ScreenScale.h(6),
        )
        addr_row.setSpacing(8)
        addr_icon = QLabel()
        addr_icon.setStyleSheet("background: transparent; border: none;")
        addr_icon_pixmap = Icon.load_pixmap("dec", size=14)
        if addr_icon_pixmap and not addr_icon_pixmap.isNull():
            addr_icon.setPixmap(addr_icon_pixmap)
        addr_text = QLabel(address if address else "-")
        addr_text.setLayoutDirection(direction)
        addr_text.setAlignment(text_align)
        addr_text.setWordWrap(True)
        addr_text.setFont(create_font(size=FontManager.WIZARD_FIELD_VALUE, weight=FontManager.WEIGHT_REGULAR))
        addr_text.setStyleSheet(f"color: {ADDRESS_TEXT_COLOR}; background: transparent; border: none;")
        addr_row.addWidget(addr_icon, 0, Qt.AlignVCenter)
        addr_row.addWidget(addr_text, 1)
        self._building_content.addWidget(addr_bar)

        building_type = building.building_type_display if hasattr(building, 'building_type_display') else "-"
        status = building.building_status_display if hasattr(building, 'building_status_display') else "-"
        raw_units_count = getattr(building, 'number_of_units', None)
        units_count = str(raw_units_count) if raw_units_count else "-"

        stats_grid = QGridLayout()
        stats_grid.setHorizontalSpacing(ScreenScale.w(10))
        stats_grid.setVerticalSpacing(ScreenScale.h(8))
        stats_grid.addWidget(self._create_field_pair(tr("wizard.building.type"),   building_type), 0, 0)
        stats_grid.addWidget(self._create_field_pair(tr("wizard.building.status"), status),        0, 1)
        stats_grid.addWidget(self._create_field_pair(tr("wizard.building.units_count"), units_count), 1, 0, 1, 2)
        self._building_content.addLayout(stats_grid)

    # ── Applicant Card (half width) ──────────────────────────────────

    def _populate_applicant_card(self):
        self._clear_layout(self._applicant_content)

        self._add_section_header(
            self._applicant_content, "user",
            tr("review.applicant.title"),
            "",
            edit_callback=lambda: self._request_edit(1),
        )

        applicant = getattr(self.context, 'applicant', None)
        if not applicant:
            self._applicant_content.addWidget(
                self._create_empty_state("-")
            )
            return

        full_name_display = " ".join(filter(None, [
            applicant.get("first_name_ar"),
            applicant.get("father_name_ar"),
            applicant.get("last_name_ar"),
        ])) or applicant.get("full_name", "-")

        fields = [
            (tr("wizard.applicant.full_name"), full_name_display),
            (tr("wizard.applicant.national_id"), applicant.get("national_id", "")),
            (tr("wizard.applicant.phone"), applicant.get("phone", "")),
            (tr("wizard.applicant.email"), applicant.get("email", "")),
        ]

        grid = QGridLayout()
        grid.setSpacing(12)
        idx = 0
        for label_text, value_text in fields:
            if not value_text or value_text == "-":
                continue
            grid.addWidget(self._create_field_pair(label_text, value_text), idx // 2, idx % 2)
            idx += 1

        self._applicant_content.addLayout(grid)

    # ── Unit Card (inside Unit & Household GlowingCard) ──────────────

    def _populate_unit_card(self):
        self._clear_layout(self._unit_content)

        self._add_section_header(
            self._unit_content, "move",
            tr("wizard.review.unit_card_title"),
            tr("wizard.review.unit_card_subtitle"),
            edit_callback=self._edit_unit_info,
        )

        unit = self.context.unit
        new_unit_data = self.context.new_unit_data if self.context.is_new_unit else None

        if unit or new_unit_data:
            if unit:
                unit_num = str(unit.unit_number or unit.apartment_number or "-")
                floor = str(unit.floor_number) if unit.floor_number is not None else "-"
                if unit.area_sqm:
                    try:
                        area = tr("wizard.unit.area_format", value=f"{float(unit.area_sqm):.2f}")
                    except (ValueError, TypeError):
                        area = "-"
                else:
                    area = "-"
                unit_type = unit.unit_type_display_ar if hasattr(unit, 'unit_type_display_ar') else "-"
                status_raw = getattr(unit, 'apartment_status', None)
                status = get_unit_status_display(status_raw) if status_raw is not None else "-"
            else:
                unit_num = str(new_unit_data.get('unit_number', tr("wizard.review.new_unit")))
                floor = str(new_unit_data.get('floor_number', '-'))
                area_raw = new_unit_data.get('area_sqm')
                area = tr("wizard.unit.area_format", value=f"{float(area_raw):.2f}") if area_raw else "-"
                unit_type = new_unit_data.get('unit_type', '-')
                status = tr("wizard.review.new_unit")

            stats_grid = QGridLayout()
            stats_grid.setHorizontalSpacing(ScreenScale.w(10))
            stats_grid.setVerticalSpacing(ScreenScale.h(8))
            stats_grid.addWidget(self._create_field_pair(tr("wizard.unit.number"),       unit_num),  0, 0)
            stats_grid.addWidget(self._create_field_pair(tr("wizard.unit.floor_number"), floor),     0, 1)
            stats_grid.addWidget(self._create_field_pair(tr("wizard.unit.type"),         unit_type), 1, 0)
            stats_grid.addWidget(self._create_field_pair(tr("wizard.unit.status"),       status),    1, 1)
            stats_grid.addWidget(self._create_field_pair(tr("wizard.unit.area"),         area),      2, 0, 1, 2)
            self._unit_content.addLayout(stats_grid)
        else:
            self._unit_content.addWidget(
                self._create_empty_state(tr("wizard.unit.not_selected"))
            )

    def _create_unit_stat_section(self, label_text: str, value_text: str = "-"):
        section = QWidget()
        section.setStyleSheet("background: transparent;")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(8, 0, 8, 0)
        section_layout.setSpacing(4)
        section_layout.setAlignment(Qt.AlignCenter)

        label = QLabel(label_text)
        label.setAlignment(Qt.AlignCenter)
        label.setFont(create_font(size=FontManager.WIZARD_FIELD_LABEL, weight=FontManager.WEIGHT_SEMIBOLD))
        label.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")

        value = QLabel(value_text)
        value.setAlignment(Qt.AlignCenter)
        value.setFont(create_font(size=FontManager.WIZARD_FIELD_VALUE, weight=FontManager.WEIGHT_SEMIBOLD))
        value.setStyleSheet(f"color: {Colors.WIZARD_SUBTITLE}; background: transparent; border: none;")

        section_layout.addWidget(label)
        section_layout.addWidget(value)
        return section, value

    # ── Household Card (inside Unit & Household GlowingCard) ─────────

    def _populate_household_card(self):
        self._clear_layout(self._household_content)

        hh = self.context.households[0] if self.context.households else {}
        empty_property = empty_property_text(hh)
        self._add_section_header(
            self._household_content, "user-group",
            tr("wizard.review.household_card_title"),
            tr("wizard.review.household_card_subtitle"),
            edit_callback=lambda: self._request_edit(3),
        )

        if not self.context.households:
            self._household_content.addWidget(
                self._create_empty_state(tr("wizard.household.no_data"))
            )
            return

        if empty_property:
            self._household_content.addWidget(EmptyPropertyNotice(empty_property))

        total_size = hh.get('size', 0)

        main_occupant_name = "-"
        if self.context.persons:
            p = self.context.persons[0]
            main_occupant_name = f"{p.get('first_name', '')} {p.get('father_name', '')} {p.get('last_name', '')}".strip()
            if not main_occupant_name:
                main_occupant_name = p.get('full_name', p.get('name', '-'))

        stats_grid = QGridLayout()
        stats_grid.setHorizontalSpacing(ScreenScale.w(10))
        stats_grid.setVerticalSpacing(ScreenScale.h(8))
        stats_grid.addWidget(
            self._create_field_pair(
                tr("wizard.review.main_occupant_info"), main_occupant_name,
            ),
            0, 0, 1, 2,
        )
        stats_grid.addWidget(
            self._create_field_pair(tr("wizard.household.family_size"), str(total_size)),
            1, 0,
        )
        stats_grid.addWidget(
            self._create_field_pair(
                tr("wizard.review.persons_card_title"),
                str(len(self.context.persons or [])),
            ),
            1, 1,
        )
        self._household_content.addLayout(stats_grid)

    def _create_demographic_card(self, items: list) -> QFrame:
        frame = QFrame()
        frame.setLayoutDirection(get_layout_direction())
        frame.setStyleSheet("""
            QFrame {
                background-color: #FFFFFF;
                border: 1px solid #E2EAF2;
                border-radius: 12px;
            }
        """)
        card_layout = QVBoxLayout(frame)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(18)

        ALIGN_ABS_RIGHT = Qt.AlignRight | Qt.AlignAbsolute

        for i, (text, value) in enumerate(items):
            item_block = QVBoxLayout()
            item_block.setSpacing(4)

            txt_lbl = QLabel(text)
            txt_lbl.setFont(create_font(size=FontManager.WIZARD_CARD_LABEL, weight=FontManager.WEIGHT_SEMIBOLD))
            txt_lbl.setStyleSheet(f"color: {Colors.WIZARD_TITLE}; background: transparent; border: none;")
            txt_lbl.setAlignment(ALIGN_ABS_RIGHT)

            val_lbl = QLabel(str(value))
            val_lbl.setFont(create_font(size=FontManager.WIZARD_CARD_VALUE, weight=FontManager.WEIGHT_REGULAR))
            val_lbl.setStyleSheet(f"color: {Colors.WIZARD_SUBTITLE}; background: transparent; border: none;")
            val_lbl.setAlignment(ALIGN_ABS_RIGHT)

            item_block.addWidget(txt_lbl)
            item_block.addWidget(val_lbl)
            card_layout.addLayout(item_block)

            if i < len(items) - 1:
                separator = QFrame()
                separator.setFrameShape(QFrame.HLine)
                separator.setFixedHeight(1)
                separator.setStyleSheet("background-color: #f1f5f9; border: none;")
                card_layout.addWidget(separator)

        return frame

    # ── Persons Card ─────────────────────────────────────────────────

    def _populate_persons_card(self):
        self._clear_layout(self._persons_content)

        self._add_section_header(
            self._persons_content, "user-account",
            tr("wizard.review.persons_card_title"),
            tr("wizard.review.persons_card_subtitle"),
            edit_callback=lambda: self._request_edit(4),
        )

        if not self.context.persons:
            self._persons_content.addWidget(
                self._create_empty_state(tr("wizard.person.no_persons"))
            )
            return

        viewport_w = self._persons_card.width() or ScreenScale.w(800)
        if viewport_w < ScreenScale.w(560):
            cols = 1
        elif viewport_w < ScreenScale.w(900):
            cols = 2
        else:
            cols = 3

        grid = QGridLayout()
        grid.setHorizontalSpacing(ScreenScale.w(12))
        grid.setVerticalSpacing(ScreenScale.h(12))
        grid.setContentsMargins(0, ScreenScale.h(8), 0, 0)
        for c in range(cols):
            grid.setColumnStretch(c, 1)

        for i, person in enumerate(self.context.persons):
            r, c = divmod(i, cols)
            card = self._create_person_row(person, alt_bg=(i % 2 == 1))
            grid.addWidget(card, r, c)

        self._persons_content.addLayout(grid)

    # ── View/Edit Person Dialog ──────────────────────────────────────

    def _view_person_editable(self, person: dict):
        """Open PersonDialog in editable mode to view/edit person details from review."""
        from ui.wizards.office_survey.dialogs.person_dialog import PersonDialog
        from PyQt5.QtWidgets import QDialog

        auth_token = None
        main_window = self.window()
        if main_window and hasattr(main_window, '_api_token'):
            auth_token = main_window._api_token

        survey_id = self.context.get_data("survey_id")
        household_id = self.context.get_data("household_id")
        unit_id = None
        if self.context.unit:
            unit_id = getattr(self.context.unit, 'unit_uuid', None)
        elif self.context.new_unit_data:
            unit_id = self.context.new_unit_data.get('unit_uuid')

        is_finalized = self._read_only or self.context.status == "finalized"

        dialog = PersonDialog(
            person_data=person,
            existing_persons=self.context.persons,
            parent=self,
            auth_token=auth_token,
            survey_id=survey_id,
            household_id=household_id,
            unit_id=unit_id,
            read_only=is_finalized
        )

        if dialog.exec_() == QDialog.Accepted and not is_finalized:
            updated_data = dialog.get_person_data()
            person_id = person.get('person_id')
            updated_data['person_id'] = person_id

            is_applicant = person.get('_is_applicant', False) or person.get('_is_contact_person', False)
            if not is_applicant:
                contact_person_id = self.context.get_data('contact_person_id')
                if contact_person_id and person_id == contact_person_id:
                    is_applicant = True

            if person_id:
                try:
                    self._set_auth_token()
                    if is_applicant and survey_id:
                        self._api_service.update_contact_person(
                            survey_id, person_id, updated_data)
                    elif survey_id and household_id:
                        self._api_service.update_person_in_survey(
                            survey_id, household_id, person_id, updated_data)
                    else:
                        logger.warning(f"Missing survey_id or household_id for person {person_id}")
                        Toast.show_toast(self, tr("wizard.review.load_failed"), Toast.ERROR)
                    logger.info(f"Person {person_id} updated via API from review step")

                    relation_id = updated_data.get('_relation_id') or person.get('_relation_id')
                    if relation_id and survey_id:
                        try:
                            self._api_service.update_relation(survey_id, relation_id, updated_data)
                            logger.info(f"Relation {relation_id} updated via API")
                        except Exception as e:
                            log_exception(e, logger, context="relation.update")
                            Toast.show_toast(self, humanize_exception(e, context="relation.update"), Toast.ERROR)
                except Exception as e:
                    from services.error_mapper import is_duplicate_nid_error, build_duplicate_person_message
                    if is_duplicate_nid_error(e):
                        ErrorHandler.show_warning(self, build_duplicate_person_message(getattr(e, 'response_data', {})), tr("common.warning"))
                    else:
                        logger.error(f"Failed to update person via API: {e}")
                        from services.error_mapper import map_exception
                        ErrorHandler.show_error(self, map_exception(e), tr("common.error"))
                    return

            for i, p in enumerate(self.context.persons):
                if p.get('person_id') == person_id:
                    self.context.persons[i] = updated_data
                    break

            self._populate_persons_card()
            logger.info(f"Person updated from review: {updated_data.get('first_name', '')} {updated_data.get('last_name', '')}")

    # ── Claim Card ───────────────────────────────────────────────────

    def _create_claim_data_card(self, claim_data: dict) -> QFrame:
        """Create a single read-only claim card."""
        card = QFrame()
        card.setLayoutDirection(get_layout_direction())
        card.setStyleSheet("""
            QFrame {
                background-color: #F8FAFF;
                border: 1px solid #E2EAF2;
                border-radius: 10px;
            }
            QLabel {
                border: none;
                background: transparent;
            }
        """)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 15, 20, 15)
        card_layout.setSpacing(12)

        ro_field_style = f"""
            QLabel {{
                background-color: {READONLY_BG};
                border: 1px solid #D0D7E2;
                border-radius: 8px;
                padding: 10px;
                color: #2C3E50;
                font-size: 14px;
                min-height: 23px;
                max-height: 23px;
            }}
        """

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for i in range(3):
            grid.setColumnStretch(i, 1)

        def add_field(label_text, value_text, row, col):
            v = QVBoxLayout()
            v.setSpacing(4)
            lbl = self._create_section_label(label_text)
            v.addWidget(lbl)
            val = QLabel(str(value_text) if value_text else "-")
            val.setStyleSheet(ro_field_style)
            v.addWidget(val)
            grid.addLayout(v, row, col)

        # Claimant name
        claimant_name = claim_data.get('person_name', '').strip()
        if not claimant_name:
            claimant_ids = claim_data.get('claimant_person_ids', [])
            if claimant_ids and self.context.persons:
                for p in self.context.persons:
                    if p.get('person_id') in claimant_ids:
                        claimant_name = f"{p.get('first_name', '')} {p.get('father_name', '')} {p.get('last_name', '')}".strip()
                        break
            if not claimant_name and self.context.persons:
                p = self.context.persons[0]
                claimant_name = f"{p.get('first_name', '')} {p.get('father_name', '')} {p.get('last_name', '')}".strip()
        if not claimant_name:
            claimant_name = "-"

        unit_display = claim_data.get('unit_display_id', '').strip()
        if not unit_display:
            unit_display = claim_data.get('unit_id', '-') or "-"

        add_field(tr("wizard.review.claimant_id"), claimant_name, 0, 0)
        add_field(tr("wizard.review.unit_claim_id"), unit_display, 0, 1)
        add_field(tr("wizard.review.claim_type"), get_claim_type_display(claim_data.get('claim_type', '')), 0, 2)

        # Case-status field removed from review card — backend owns it and
        # we don't have a real value yet during creation.
        add_field(tr("wizard.review.source"), get_source_display(claim_data.get('source', '')), 1, 0)
        add_field(tr("wizard.review.survey_date"), str(claim_data.get('survey_date', '-') or '-'), 1, 1)

        card_layout.addLayout(grid)
        card_layout.addSpacing(4)

        # Notes
        notes_text = claim_data.get('notes', '')
        notes_title = self._create_section_label(tr("wizard.review.review_notes"))
        card_layout.addWidget(notes_title)

        notes_val = QLabel(notes_text if notes_text else tr("wizard.review.review_notes_placeholder"))
        notes_val.setAlignment(Qt.AlignTop)
        notes_val.setWordWrap(True)
        notes_val.setMinimumHeight(ScreenScale.h(80))
        notes_val.setMaximumHeight(ScreenScale.h(100))
        notes_val.setStyleSheet(f"""
            QLabel {{
                background-color: {READONLY_BG};
                border: 1px solid #D0D7E2;
                border-radius: 8px;
                padding: 8px;
                color: {Colors.TEXT_SECONDARY if not notes_text else '#2C3E50'};
                font-size: 13px;
            }}
        """)
        card_layout.addWidget(notes_val)
        card_layout.addSpacing(4)

        # Evidence status
        evidence_count = claim_data.get('evidence_count', 0)
        if not evidence_count:
            evidence_ids = claim_data.get('evidence_ids', [])
            evidence_count = len(evidence_ids) if evidence_ids else 0

        eval_label = QLabel()
        eval_label.setAlignment(Qt.AlignCenter)
        eval_label.setFixedHeight(ScreenScale.h(36))
        eval_label.setFont(create_font(size=FontManager.WIZARD_BADGE, weight=FontManager.WEIGHT_SEMIBOLD))

        if evidence_count > 0:
            self._set_evidence_label(eval_label, evidence_count)
        else:
            eval_label.setText(tr("wizard.review.waiting_documents"))
            eval_label.setStyleSheet(EVIDENCE_WAITING_STYLE)
            survey_id = self.context.get_data("survey_id")
            if survey_id:
                self._fetch_evidence_count_async(survey_id, eval_label)

        card_layout.addWidget(eval_label)

        return card

    def _set_evidence_label(self, label, count):
        count_text = f" ({count})" if count else ""
        label.setText(f"\u2713  {tr('wizard.review.evidence_available')}{count_text}")
        label.setStyleSheet(EVIDENCE_AVAILABLE_STYLE)

    def _fetch_evidence_count_async(self, survey_id, label):
        api = get_api_client()

        def _do_fetch():
            return api.get_survey_evidences(survey_id)

        def _on_fetched(evidences):
            self._spinner.hide_loading()
            count = len(evidences) if evidences else 0
            if count > 0:
                self._set_evidence_label(label, count)

        self._spinner.show_loading(tr("component.loading.default"))
        self._review_evidence_worker = ApiWorker(_do_fetch)
        self._review_evidence_worker.finished.connect(_on_fetched)
        self._review_evidence_worker.error.connect(
            lambda msg: (self._spinner.hide_loading(),
                         logger.warning(f"Failed to fetch evidence count: {msg}"),
                         Toast.show_toast(self, tr("wizard.review.load_failed"), Toast.ERROR))
        )
        self._review_evidence_worker.start()

    def _populate_claim_card(self):
        """Populate claim information (used by claim_step and case_details)."""
        # This is called externally; claims are shown via _create_claim_data_card
        pass

    # ══════════════════════════════════════════════════════════════════
    #  LIFECYCLE / VALIDATION / SUBMISSION
    # ══════════════════════════════════════════════════════════════════

    def update_language(self, is_arabic: bool):
        _dir = get_layout_direction()
        self.setLayoutDirection(_dir)
        scroll_widget = self._scroll.widget()
        if scroll_widget is not None:
            scroll_widget.setLayoutDirection(_dir)
        for card in (
            self._building_card,
            self._applicant_card_widget,
            self._unit_card,
            self._household_card,
            self._persons_card,
        ):
            card.setLayoutDirection(_dir)
        self._populate_review()

    def validate(self) -> StepValidationResult:
        result = self.create_validation_result()

        if not self.context.building:
            result.add_error(tr("wizard.review.no_building"))
        if not self.context.unit and not self.context.is_new_unit:
            result.add_error(tr("wizard.review.no_unit"))
        if len(self.context.persons) == 0:
            result.add_error(tr("wizard.review.no_persons"))

        return result

    def collect_data(self) -> Dict[str, Any]:
        return self.context.get_summary()

    def on_next(self):
        """Called when user clicks Next from review.

        Process claims and finalize through the existing office survey flow.
        If the backend rejects this survey type, show a clear message and leave safely.
        """
        if getattr(self, "_finalizing_in_progress", False):
            logger.debug("review_step: ignoring duplicate on_next while finalize in progress")
            return False

        self._set_auth_token()

        survey_id = self.context.get_data("survey_id")
        if not survey_id:
            logger.error("No survey_id found in context. Cannot continue.")
            ErrorHandler.show_error(self, tr("wizard.review.no_survey_id"), tr("common.error"))
            return False

        self._finalizing_in_progress = True

        spinner = getattr(self, "_spinner", None)
        if spinner:
            spinner.show_loading(tr("component.loading.default"))

        try:
            # Save intervieweeName before finalizing
            try:
                a = self.context.applicant or {}
                parts = [
                    a.get("first_name_ar", ""),
                    a.get("father_name_ar", ""),
                    a.get("last_name_ar", ""),
                ]
                name = " ".join(p for p in parts if p) or a.get("full_name")
                if name:
                    self._api_service.save_draft_to_backend(
                        survey_id,
                        {"interviewee_name": name},
                    )
            except Exception as e:
                log_exception(e, logger, context="survey.save_draft")
                Toast.show_toast(self, humanize_exception(e, context="survey.save_draft"), Toast.ERROR)

            # Step 1: process claims if not already done
            if not (hasattr(self.context, "finalize_response") and self.context.finalize_response):
                if self._finalize_survey_via_api(survey_id) is False:
                    return False

                if not (hasattr(self.context, "finalize_response") and self.context.finalize_response):
                    return False

            # Step 2: finalize survey status
            if self._call_finalize_endpoint(survey_id) is False:
                return False

            return True

        finally:
            if spinner:
                spinner.hide_loading()
            self._finalizing_in_progress = False
    def _is_office_scope_backend_error(self, error) -> bool:
        """Detect backend limitation for imported/non-office survey processing."""
        response_data = getattr(error, "response_data", {}) or {}
        text = " ".join([
            str(getattr(error, "message", "") or ""),
            str(response_data.get("message") or ""),
            str(response_data.get("detail") or ""),
            str(error or ""),
        ])
        return "This endpoint is only for office surveys" in text


    def _handle_office_scope_backend_error(self, survey_id: str, error) -> None:
        """Show a clear message and leave the wizard safely as draft."""
        logger.warning(
            f"Backend rejected office processing/finalize for survey {survey_id}: {error}"
        )

        self.context.status = "draft"
        self.context.update_data("_server_processing_blocked", True)

        ErrorHandler.show_warning(
            self,
            tr("wizard.review.office_scope_backend_error"),
            tr("common.warning")
        )

        wizard = self.parent()
        if wizard is not None:
            if hasattr(wizard, "_finalization_complete"):
                wizard._finalization_complete = True

            if hasattr(wizard, "survey_saved_draft"):
                QTimer.singleShot(1200, lambda: wizard.survey_saved_draft.emit(survey_id))
    def _finalize_survey_via_api(self, survey_id: str):
        finalize_options = {
            "finalNotes": "Survey completed successfully",
            "durationMinutes": 10,
            "autoCreateClaim": True
        }
        try:
            from services.api_worker import run_blocking_async
            response = run_blocking_async(
                self._api_service.finalize_office_survey, survey_id, finalize_options,
            )
            logger.info(f"Survey {survey_id} process-claims succeeded")
            self.context.finalize_response = response
            return True
        except Exception as e:
            logger.error(f"Failed to process claims for survey {survey_id}: {e}")

            if self._is_office_scope_backend_error(e):
                self._handle_office_scope_backend_error(survey_id, e)
                return False

            from services.error_mapper import map_exception
            ErrorHandler.show_error(self, map_exception(e), tr("common.error"))
            return False
    def _call_finalize_endpoint(self, survey_id: str):
        try:
            from services.api_worker import run_blocking_async
            run_blocking_async(self._api_service.finalize_survey_status, survey_id)
            logger.info(f"Survey {survey_id} finalized successfully")
            self.context.status = "finalized"

            # Fetch updated survey to get the proper referenceCode
            try:
                updated = self._api_service.get_office_survey(survey_id)
                ref_code = updated.get("referenceCode", "")
                if ref_code:
                    self.context.reference_number = ref_code
                    if hasattr(self.context, 'finalize_response') and self.context.finalize_response:
                        if "survey" not in self.context.finalize_response:
                            self.context.finalize_response["survey"] = {}
                        self.context.finalize_response["survey"]["referenceCode"] = ref_code
            except Exception as e:
                logger.debug(f"Could not refresh reference code: {e}")

            return True

        except Exception as e:
            logger.error(f"Failed to finalize survey status {survey_id}: {e}")

            if self._is_office_scope_backend_error(e):
                self._handle_office_scope_backend_error(survey_id, e)
                return False

            from services.error_mapper import map_exception
            ErrorHandler.show_error(self, map_exception(e), tr("common.error"))
            return False
    def on_show(self):
        super().on_show()
        self._print_btn.setText(tr("print.button_draft"))
        self._populate_review()

    def _on_print_draft(self):
        from ui.components.print_dialog import open_print_dialog
        open_print_dialog(self.context, self)

    def get_step_title(self) -> str:
        return tr("wizard.review.step_title")

    def get_step_description(self) -> str:
        return tr("wizard.review.step_description")
