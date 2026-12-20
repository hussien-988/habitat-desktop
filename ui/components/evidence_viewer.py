# -*- coding: utf-8 -*-
"""Shared helper to download and open an evidence document.

Centralises the download-then-open behavior used by claim details, the
evidence picker dialog and the person dialog so they share the same UX:
"downloading" toast → background download → open with system app, or an
error toast if the download/open fails.
"""

import os
import threading
from typing import Callable, Optional

from PyQt5.QtCore import QObject, Qt, pyqtSignal, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QWidget

from ui.components.toast import Toast
from services.translation_manager import tr
from services.evidence_files import fetch_evidence_file
from utils.logger import get_logger

logger = get_logger(__name__)


class _EvidenceOpener(QObject):
    """Per-call helper. Downloads on a worker thread, opens on the UI thread."""

    _completed = pyqtSignal(object, object)  # local path, file problem

    def __init__(self, parent: QWidget, on_problem: Optional[Callable[[str], None]] = None):
        super().__init__(parent)
        self._parent_widget = parent
        self._on_problem = on_problem
        self._completed.connect(self._on_completed, Qt.QueuedConnection)

    def start(self, evidence_id: str, file_name: str) -> None:
        Toast.show_toast(
            self._parent_widget, tr("page.claim_details.downloading"), Toast.INFO
        )

        def _worker():
            try:
                local, problem = fetch_evidence_file(evidence_id, file_name or evidence_id)
            except Exception as exc:
                logger.error(f"Evidence download error for {evidence_id}: {exc}")
                local, problem = None, None
            self._completed.emit(local, problem)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_completed(self, local_path: Optional[str], problem: Optional[str]) -> None:
        try:
            if problem:
                self._show_error(tr(f"evidence_file.tooltip_{problem}"))
                if self._on_problem:
                    self._on_problem(problem)
                return
            if not local_path or not os.path.exists(local_path):
                self._show_error()
                return
            try:
                os.startfile(local_path)
            except Exception as exc:
                logger.warning(f"os.startfile failed for {local_path}: {exc}")
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(local_path)):
                    self._show_error()
        finally:
            self.deleteLater()

    def _show_error(self, message: str = "") -> None:
        try:
            Toast.show_toast(
                self._parent_widget,
                message or tr("page.claim_details.cannot_download"),
                Toast.ERROR,
                duration=6000,
            )
        except Exception:
            pass


def download_and_open_evidence(
    parent: QWidget, evidence_id: str, file_name: str,
    on_problem: Optional[Callable[[str], None]] = None,
) -> None:
    """Download an evidence file in the background and open it on success.

    Shows a "downloading" toast immediately and an error toast if the file
    cannot be downloaded or opened. ``on_problem`` is called with the problem
    (see services.evidence_files) when the file itself is gone or damaged, so
    the caller can mark the document. Safe to call from the UI thread.
    """
    if not evidence_id:
        Toast.show_toast(
            parent, tr("page.claim_details.cannot_download"),
            Toast.ERROR, duration=6000,
        )
        return
    _EvidenceOpener(parent, on_problem).start(evidence_id, file_name)
