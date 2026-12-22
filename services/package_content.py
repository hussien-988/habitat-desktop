# -*- coding: utf-8 -*-
"""
What a package holds and what became of each record, worded for the user.

The staged records of a package stay on the server after the commit, each
with its validation status, whether it was approved and, once imported, the
id of the record it became. build_package_content() turns them into one row
per record: imported, added to a record already in the system, merged with a
duplicate of the same package, or not imported with the exact reason (the
same reasons as the commit-errors dialog, from commit_error_messages).
Documents (identification and building) are not staged records: the commit
report only gives their counts.
"""

from typing import Any, Dict, List, Optional

from services.commit_error_messages import (
    ENTITY_ORDER, STAGED_LISTS, StagedRecords, entity_label,
    explain_commit_errors, explain_package_failure,
)
from services.import_error_messages import parse_import_messages, translate_import_error
from services.import_status_map import PkgStatus
from services.translation_manager import is_rtl, tr

# Results, and the filter each one falls under
IMPORTED = "imported"
MERGED_EXISTING = "merged_existing"
MERGED_DUPLICATE = "merged_duplicate"
NOT_IMPORTED = "not_imported"
INVALID = "invalid"
NOT_APPROVED = "not_approved"
PENDING = "pending"

ADDED = {IMPORTED, MERGED_EXISTING, MERGED_DUPLICATE}
NOT_ADDED = {NOT_IMPORTED, INVALID, NOT_APPROVED}

# The commit has run: a record without a production id was left out
_COMMITTED_STATUSES = {PkgStatus.COMPLETED, PkgStatus.PARTIALLY_COMPLETED, PkgStatus.FAILED}

# Documents counted in the commit report only (report section, entity type)
_DOCUMENT_SECTIONS = (
    ("buildingDocuments", "BuildingDocument"),
    ("identificationDocuments", "IdentificationDocument"),
)


def _dir(text: str) -> str:
    return ("\u200f" if is_rtl() else "\u200e") + text


def _unit_of(st: StagedRecords, entity_type: str, oid: str) -> str:
    """The property unit a record belongs to ("" when none)."""
    if entity_type == "PropertyUnit":
        return oid
    if entity_type in ("Household", "Claim"):
        return st.parent(entity_type, oid)
    if entity_type == "PersonPropertyRelation":
        rel = st.relation(oid)
        return rel[1] if rel else ""
    return ""


def has_content(status_code: Optional[int]) -> bool:
    """Whether the server holds staged records for a package in this status."""
    return status_code in (
        PkgStatus.VALIDATION_FAILED, PkgStatus.REVIEWING_CONFLICTS, PkgStatus.READY_TO_COMMIT,
        PkgStatus.COMMITTING, PkgStatus.COMPLETED, PkgStatus.PARTIALLY_COMPLETED, PkgStatus.FAILED,
    )


def needs_report(status_code: Optional[int]) -> bool:
    return status_code in _COMMITTED_STATUSES


def _result(record: Dict[str, Any], status_code: Optional[int]) -> str:
    validation = str(record.get("validationStatus") or "").lower()
    if record.get("committedEntityId"):
        return MERGED_EXISTING if validation == "skipped" else IMPORTED
    if validation == "skipped":
        notes = " ".join(parse_import_messages(record.get("validationWarnings")))
        return MERGED_DUPLICATE if "Within-batch duplicate" in notes else MERGED_EXISTING
    if validation == "invalid" or parse_import_messages(record.get("validationErrors")):
        return INVALID
    if status_code in _COMMITTED_STATUSES:
        return NOT_IMPORTED if record.get("isApprovedForCommit") else NOT_APPROVED
    if status_code == PkgStatus.VALIDATION_FAILED:
        return NOT_IMPORTED
    return PENDING


def build_package_content(staged: Optional[Dict[str, Any]], report: Optional[Dict[str, Any]],
                          status_code: Optional[int], package_error: str = "") -> Dict[str, Any]:
    """One row per staged record, plus counts.

    Returns {"rows": [{"entity_type", "record", "result", "reason"}],
             "counts": {"total", "added", "not_added", "pending"},
             "documents": ["وثائق هوية: أُدخل 6، لم يُدخل 2", ...]}
    """
    staged = staged or {}
    st = StagedRecords(staged)
    # Unit numbers repeat across buildings: name the building when there are several
    several_buildings = len(staged.get("buildings") or []) > 1

    # Exact reasons of the records the commit left out
    reasons: Dict[tuple, str] = {}
    fallback = ""
    if status_code in _COMMITTED_STATUSES:
        explained = explain_commit_errors(report, staged)
        for row in explained["rows"]:
            reasons.setdefault((row["entity_type"], row["original_id"]), row["reason"])
        cause = explain_package_failure(package_error, explained["crashed"]) \
            if status_code == PkgStatus.FAILED else None
        if cause:
            fallback = cause["text"]

    rows: List[Dict[str, Any]] = []
    for list_key, entity_type in STAGED_LISTS.items():
        for record in staged.get(list_key) or []:
            oid = str(record.get("originalEntityId") or "").strip().lower()
            result = _result(record, status_code)
            reason = ""
            if result == INVALID:
                messages = parse_import_messages(record.get("validationErrors"))
                reason = tr("commit_error.list_sep").join(
                    dict.fromkeys(translate_import_error(m) for m in messages))
            elif result == NOT_IMPORTED:
                if status_code == PkgStatus.VALIDATION_FAILED:
                    reason = tr("package_content.reason.validation_stopped")
                else:
                    reason = reasons.get((entity_type, oid)) or fallback \
                        or tr("package_content.reason.not_in_report")
            label = (st.label(entity_type, oid)
                     or st.label_any(st.parent(entity_type, oid))
                     or "—")
            unit = _unit_of(st, entity_type, oid) if several_buildings else ""
            building = st.ident("Building", st.parent("PropertyUnit", unit)) if unit else ""
            if building and label != "—":
                label = tr("package_content.record_in_building", record=label,
                           building=f"\u202a{building}\u202c")
            rows.append({
                "entity_type": entity_type,
                "record": _dir(label),
                "result": result,
                "reason": _dir(reason.lstrip("\u200f\u200e")) if reason else "",
            })

    order = {t: i for i, t in enumerate(ENTITY_ORDER)}
    rows.sort(key=lambda r: order.get(r["entity_type"], len(order)))

    documents = []
    for key, entity_type in _DOCUMENT_SECTIONS:
        section = (report or {}).get(key)
        if not isinstance(section, dict):
            continue
        committed, failed = section.get("committed") or 0, section.get("failed") or 0
        if committed or failed:
            documents.append(_dir(tr("package_content.documents_line", entity=entity_label(entity_type),
                                     committed=committed, failed=failed)))

    counts = {
        "total": len(rows),
        "added": sum(r["result"] in ADDED for r in rows),
        "not_added": sum(r["result"] in NOT_ADDED for r in rows),
        "pending": sum(r["result"] == PENDING for r in rows),
    }
    return {"rows": rows, "counts": counts, "documents": documents}
