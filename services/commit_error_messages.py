# -*- coding: utf-8 -*-
"""
Readable reasons for the records a commit could not import (PartiallyCompleted).

The commit report lists one technical English line per rejected record
("Rejected by database rule 'FK_Claims_Persons_PrimaryClaimantId'...",
"Person <id> not found in ID map"). Almost all of them follow from one person
that was not imported: every record linked to that person is then rejected too.
explain_commit_errors() groups the lines under that person, by name and
national ID taken from the package's staged records, and words each one for
the user. The raw lines stay available for "copy details for support".
"""

import json
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from services.import_error_messages import entity_label
from services.translation_manager import is_rtl, tr

_GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_NID_TAKEN = re.compile(r"National ID already exists", re.I)
_PERSON_MISSING = re.compile(
    rf"(?:^Person|Parent Person) ({_GUID}) (?:not found in ID map|was not committed)", re.I
)
# FK_<dependent table>_<principal table>_<column>
_FK_RULE = re.compile(r"database rule 'FK_[A-Za-z]+_([A-Za-z]+)_\w+'")
_RELATION_IDENT = re.compile(rf"^({_GUID})\s*→\s*({_GUID})$")
_TECHNICAL_FILE = re.compile(r"^[0-9a-fA-F]{20,}(\.\w+)?$")

# principal table of a foreign key -> entity type
_TABLE_ENTITY = {
    "Persons": "Person", "PropertyUnits": "PropertyUnit", "Buildings": "Building",
    "Surveys": "Survey", "Claims": "Claim", "Households": "Household",
    "PersonPropertyRelations": "PersonPropertyRelation", "Evidences": "Evidence",
}

# Order of record types in counts and in the table
_ENTITY_ORDER = (
    "Person", "Survey", "Building", "PropertyUnit", "Household",
    "PersonPropertyRelation", "Claim", "IdentificationDocument", "Evidence",
    "BuildingDocument",
)

# LTR embedding keeps national IDs and codes in order inside RTL text;
# RTL embedding keeps an Arabic name whole inside English text
_LTR = "\u202a{}\u202c"
_RTL = "\u202b{}\u202c"


def _dir(text: str) -> str:
    """Start with a direction mark: a line opening with a name or a number
    would otherwise take its direction from that name, not from the language."""
    return ("\u200f" if is_rtl() else "\u200e") + text


def _gid(value: Any) -> str:
    return str(value or "").strip().lower()


def _warnings(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return [str(raw)]
    return [str(x) for x in parsed] if isinstance(parsed, list) else [str(raw)]


class _Staged:
    """Lookups over the staged-entities response, keyed by original entity id."""

    def __init__(self, staged: Optional[Dict[str, Any]]):
        staged = staged or {}
        self.persons: Dict[str, Dict[str, str]] = {}
        for p in staged.get("persons") or []:
            nid = str(p.get("identifier") or "").strip()
            skipped = ""
            if str(p.get("validationStatus") or "").lower() == "skipped":
                skipped = " ".join(_warnings(p.get("validationWarnings")))
            self.persons[_gid(p.get("originalEntityId"))] = {
                "name": str(p.get("displayInfo") or "").strip(),
                "nid": "" if nid in ("", "N/A") else nid,
                "skipped": skipped,
            }
        self.units = {
            _gid(u.get("originalEntityId")): str(u.get("identifier") or "").strip()
            for u in staged.get("propertyUnits") or []
        }
        self.relations: Dict[str, tuple] = {}
        for r in staged.get("personPropertyRelations") or []:
            m = _RELATION_IDENT.match(str(r.get("identifier") or "").strip())
            if m:
                self.relations[_gid(r.get("originalEntityId"))] = (_gid(m[1]), _gid(m[2]))
        self.claim_units = {
            _gid(c.get("originalEntityId")): _gid(c.get("parentOriginalEntityId"))
            for c in staged.get("claims") or []
        }
        self.surveys = {
            _gid(s.get("originalEntityId")): str(s.get("identifier") or "").strip()
            for s in staged.get("surveys") or []
        }
        self.evidences = {
            _gid(e.get("originalEntityId")): str(e.get("identifier") or "").strip()
            for e in staged.get("evidences") or []
        }

    def person_label(self, person_id: str) -> str:
        p = self.persons.get(person_id) or {}
        parts = [_RTL.format(p["name"])] if p.get("name") else []
        if p.get("nid"):
            parts.append(_LTR.format(p["nid"]))
        return " · ".join(parts) or tr("commit_error.unnamed_person")

    def person_name(self, person_id: str) -> str:
        """Name only (national ID when there is no name), for the table reasons."""
        p = self.persons.get(person_id) or {}
        if p.get("name"):
            return _RTL.format(p["name"])
        return _LTR.format(p["nid"]) if p.get("nid") else tr("commit_error.unnamed_person")

    def person_key(self, person_id: str) -> str:
        """Copies of one person (same national ID) count as one cause."""
        p = self.persons.get(person_id) or {}
        return f"nid:{p['nid']}" if p.get("nid") else f"id:{person_id}"

    def unit_label(self, unit_id: str) -> str:
        ident = self.units.get(unit_id, "")
        return tr("validation_errors_dialog.unit", unit=_LTR.format(ident)) if ident else ""


def _record_label(entity_type: str, original_id: str, person_id: Optional[str], st: _Staged) -> str:
    """What the user recognises the rejected record by."""
    if entity_type == "Person":
        return st.person_label(original_id)
    if entity_type == "Survey":
        ref = st.surveys.get(original_id, "")
        return _LTR.format(ref) if ref and ref != "N/A" else "—"
    if entity_type == "PersonPropertyRelation":
        rel = st.relations.get(original_id)
        if rel:
            unit = st.unit_label(rel[1])
            person = st.person_label(rel[0])
            return f"{person} — {unit}" if unit else person
    if entity_type == "Claim":
        unit = st.unit_label(st.claim_units.get(original_id, ""))
        if unit:
            return unit
    if entity_type == "Evidence":
        name = st.evidences.get(original_id, "")
        if name and not _TECHNICAL_FILE.match(name):
            return name
    if person_id and person_id in st.persons:
        return st.person_label(person_id)
    return "—"


def _cause_reason(member_ids: List[str], nid_taken: bool, st: _Staged) -> str:
    if nid_taken:
        return "nid_taken"
    notes = " ".join(st.persons.get(pid, {}).get("skipped", "") for pid in member_ids)
    if "Within-batch duplicate" in notes:
        return "batch_duplicate"
    if "existing production record" in notes:
        return "merged_existing"
    return "not_imported"


def explain_commit_errors(report: Optional[Dict[str, Any]],
                          staged: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Group a commit report's errors by cause, worded for the user.

    Returns {"causes": [...], "rows": [...]}:
      cause: {"text": headline, "counts": "مطالبة: 1، ...", "count": rejected records}
      row:   {"entity_type", "record", "reason", "raw", "raw_id"}
    """
    st = _Staged(staged)
    errors = [e for e in (report or {}).get("errors") or [] if isinstance(e, dict)]

    rows: List[Dict[str, Any]] = []
    for e in errors:
        entity_type = str(e.get("entityType") or "")
        original_id = _gid(e.get("originalEntityId"))
        raw = str(e.get("errorMessage") or "").strip()
        kind, person_id, principal = "unknown", None, ""

        fk = _FK_RULE.search(raw)
        missing = _PERSON_MISSING.search(raw)
        if entity_type == "Person" and _NID_TAKEN.search(raw):
            kind, person_id = "nid_taken", original_id
        elif missing:
            kind, person_id = "person", _gid(missing[1])
        elif fk and fk[1] == "Persons":
            kind = "person"
            rel = st.relations.get(original_id) if entity_type == "PersonPropertyRelation" else None
            person_id = rel[0] if rel else None
        elif fk:
            kind, principal = "parent", _TABLE_ENTITY.get(fk[1], "")

        rows.append({
            "entity_type": entity_type, "original_id": original_id, "kind": kind,
            "person_id": person_id, "principal": principal, "raw": raw,
            "raw_id": str(e.get("originalEntityId") or ""),
        })

    # One cause per person that was not imported (copies of one person merged)
    causes: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if row["person_id"]:
            key = st.person_key(row["person_id"])
            cause = causes.setdefault(key, {"ids": [], "nid_taken": False, "rows": []})
            if row["person_id"] not in cause["ids"]:
                cause["ids"].append(row["person_id"])
            cause["nid_taken"] |= row["kind"] == "nid_taken"
            cause["rows"].append(row)

    # A rule-rejected record that names no person: when only one person of the
    # package was left out, the record can only point at that person.
    unresolved = [r for r in rows if r["kind"] == "person" and not r["person_id"]]
    if unresolved and len(causes) == 1:
        only = next(iter(causes.values()))
        for row in unresolved:
            row["person_id"] = only["ids"][0]
            only["rows"].append(row)
        unresolved = []

    out_causes = []
    for cause in causes.values():
        label = st.person_label(cause["ids"][0])
        name = st.person_name(cause["ids"][0])
        reason = _cause_reason(cause["ids"], cause["nid_taken"], st)
        for row in cause["rows"]:
            row["reason"] = (tr("commit_error.row.nid_taken") if row["kind"] == "nid_taken"
                             else tr("commit_error.row.depends_on_person", person=name))
        out_causes.append(_cause(tr(f"commit_error.cause.{reason}", person=label), cause["rows"]))

    for row in unresolved:
        row["reason"] = tr("commit_error.row.depends_on_missing_person")
    if unresolved:
        out_causes.append(_cause(tr("commit_error.cause.missing_person"), unresolved))

    parents = [r for r in rows if r["kind"] == "parent"]
    for row in parents:
        row["reason"] = (tr("commit_error.row.depends_on_record", entity=entity_label(row["principal"]))
                         if row["principal"] else tr("commit_error.row.depends_on_missing_record"))
    if parents:
        out_causes.append(_cause(tr("commit_error.cause.missing_record"), parents))

    others = [r for r in rows if r["kind"] == "unknown"]
    for row in others:
        row["reason"] = tr("commit_error.row.unknown")
    if others:
        out_causes.append(_cause(tr("commit_error.cause.unknown"), others))

    order = {t: i for i, t in enumerate(_ENTITY_ORDER)}
    rows.sort(key=lambda r: order.get(r["entity_type"], len(order)))
    for row in rows:
        row["record"] = _record_label(row["entity_type"], row["original_id"], row["person_id"], st)
        # The record already names the person: the reason need not repeat it
        if (row["kind"] == "person" and row["person_id"]
                and st.person_label(row["person_id"]) in row["record"]):
            row["reason"] = tr("commit_error.row.linked_person_not_imported")
        row["record"], row["reason"] = _dir(row["record"]), _dir(row["reason"])
    return {"causes": out_causes, "rows": rows}


def _cause(text: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    order = {t: i for i, t in enumerate(_ENTITY_ORDER)}
    counts = Counter(r["entity_type"] for r in rows)
    parts = [f"{entity_label(t)}: {n}" for t, n in sorted(counts.items(), key=lambda kv: order.get(kv[0], 99))]
    return {
        "text": _dir(text),
        "counts": _dir(tr("commit_error.cause.records", list=tr("commit_error.list_sep").join(parts))),
        "count": len(rows),
    }
