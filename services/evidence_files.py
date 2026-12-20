# -*- coding: utf-8 -*-
"""Tells whether an evidence document has a usable file behind it.

Field packages can register an evidence without its file, and a stored file can
be lost or damaged later. A document is only reported as unusable on clear
proof; a network problem never counts as a missing file.
"""

import os
import re
from typing import Iterable, List, Optional, Tuple

from services.translation_manager import tr
from utils.helpers import cached_evidence_path, download_evidence_file, sniff_file_extension
from utils.logger import get_logger

logger = get_logger(__name__)

NO_FILE = "no_file"      # registered without any file
LOST = "lost"            # registered, but the server no longer has the file
CORRUPTED = "corrupted"  # the file exists but its content is unreadable

# Name given to nameless evidences when broken field packages were repaired.
_PLACEHOLDER_PREFIX = "MISSING-FILE-"

# Names made by the field app or the exporter, which tell the reader nothing.
_TECHNICAL_NAME = re.compile(
    r"^([0-9a-f-]{32,}|IMAGE_[\d_]+|evidence_[0-9a-f]+)$", re.IGNORECASE)

_CHECKED_IMAGES = (".jpg", ".png", ".gif", ".bmp")
_IMAGE_NAMES = (".jpg", ".jpeg", ".png", ".gif", ".bmp")


def has_no_file(evidence: dict) -> bool:
    """True when the API says the evidence was saved without a file path."""
    for key in ("filePath", "FilePath"):
        if key in evidence:
            return not str(evidence[key] or "").strip()
    return False


def evidence_display_name(file_name: str) -> str:
    """The file name to show, hiding the technical placeholder name."""
    if (file_name or "").startswith(_PLACEHOLDER_PREFIX):
        return tr("evidence_file.unnamed")
    return file_name


def evidence_short_label(file_name: str, reference: str = "") -> str:
    """Text telling similar documents apart: a readable file name, otherwise
    the document's reference number, otherwise nothing."""
    file_name = file_name or ""
    stem = os.path.splitext(file_name)[0]
    if stem and not stem.startswith(_PLACEHOLDER_PREFIX) and not _TECHNICAL_NAME.match(stem):
        return file_name
    reference = str(reference or "").strip()
    # Field staff type zeros when the document has no number
    if reference.strip("0"):
        return tr("evidence_file.reference", ref=reference)
    return ""


def problem_tooltip(problem: str) -> str:
    return tr(f"evidence_file.tooltip_{problem}")


def find_lost_files(items: Iterable[Tuple[str, str]]) -> List[str]:
    """Return the ids whose file the server confirms it does not have.

    ``items`` are (evidence_id, file_name) pairs. Blocking: run it in a worker.
    """
    from services.api_client import get_api_client
    from services.exceptions import NetworkException

    api = get_api_client()
    lost = []
    for evidence_id, file_name in items:
        if os.path.exists(cached_evidence_path(evidence_id, file_name)):
            continue
        try:
            if api.evidence_file_exists(evidence_id) is False:
                lost.append(evidence_id)
        except NetworkException:
            break
    return lost


def is_corrupted(path: str, file_name: str = "") -> bool:
    """True when an image or PDF cannot be read. Other types are not judged."""
    kind = sniff_file_extension(path)
    if kind in _CHECKED_IMAGES:
        from PyQt5.QtGui import QImage
        return QImage(path).isNull()
    if kind:
        return False
    name_ext = os.path.splitext(file_name or path)[1].lower()
    if name_ext == ".pdf":
        with open(path, "rb") as f:
            return b"%PDF" not in f.read(1024)
    return name_ext in _IMAGE_NAMES


def fetch_evidence_file(evidence_id: str, file_name: str) -> Tuple[Optional[str], Optional[str]]:
    """Download an evidence and return (local_path, problem).

    Both are None when the download failed for an unclear reason, such as a
    dropped connection. Blocking: run it in a worker.
    """
    cached = cached_evidence_path(evidence_id, file_name)

    path = download_evidence_file(evidence_id, file_name)
    if path and is_corrupted(path, file_name):
        # The cached copy may be a download that was cut short: fetch it again.
        _remove(cached)
        path = download_evidence_file(evidence_id, file_name)
        if path and is_corrupted(path, file_name):
            return None, CORRUPTED
    if path:
        return path, None

    _remove(cached)
    from services.api_client import get_api_client
    from services.exceptions import NetworkException
    try:
        exists = get_api_client().evidence_file_exists(evidence_id)
    except NetworkException:
        return None, None
    return None, (LOST if exists is False else None)


def _remove(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as e:
        logger.warning(f"Could not remove cached evidence {path}: {e}")
