# -*- coding: utf-8 -*-
"""
Readable reasons for the records a commit could not import (PartiallyCompleted).

The commit report lists one technical English line per rejected record. A few
of them are root failures (a national ID already taken, a building code held
by a deleted building, ...); every other line only says that the record's
parent was not imported ("Parent Building <id> not found in ID map",
"Rejected by database rule 'FK_Claims_Persons_PrimaryClaimantId'").
explain_commit_errors() follows each such line up to its root failure, groups
the records under it and words the root for the user, naming records by the
identifiers in the package's staged records. Each cause also says whether
importing again can succeed. The raw lines stay available for "copy details
for support".
"""

import json
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from services.import_error_messages import entity_label as _import_entity_label
from services.translation_manager import is_rtl, tr

_GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

_PARENT_TYPES = ("Building", "PropertyUnit", "Person", "Household", "Survey", "Claim", "Evidence")
# "Parent Building <id> not found in ID map", "Person <id> was not committed", ...
_PARENT_ID = re.compile(
    rf"(?:^|Parent )({'|'.join(_PARENT_TYPES)}) ({_GUID}) (?:not found in ID map|was not committed)", re.I,
)
_RULE = re.compile(r"database rule '([\w.]+)'")
# FK_<dependent table>_<principal table>_<column>
_FK = re.compile(r"^FK_[A-Za-z]+_([A-Za-z]+)_\w+$")
_CASE_UNIT = re.compile(rf"^Failed to link case for PropertyUnit ({_GUID})", re.I)
_NOT_NULL = re.compile(r'null value in column "(\w+)"', re.I)
_RELATION_IDENT = re.compile(rf"^({_GUID})\s*→\s*({_GUID})$")
_TECHNICAL_FILE = re.compile(r"^[0-9a-fA-F]{20,}(\.\w+)?$")
_REDACTED = re.compile(
    r"\(?Detail redacted as it may contain sensitive data\.[^)]*?information\.?\)?", re.I
)

# Root failures recognised in the raw line; the first match wins
_ROOT_PATTERNS: Tuple[Tuple["re.Pattern[str]", str], ...] = (
    (re.compile(r"National ID already exists", re.I), "nid_taken"),
    (re.compile(r"property unit's identifier already exists", re.I), "unit_taken"),
    (re.compile(r"has no PrimaryClaimantId", re.I), "claim_no_claimant"),
    (re.compile(r"^(?:Invalid unit type|Unit type is required)", re.I), "unit_type_invalid"),
    (re.compile(r"^Reference code (?:is required|cannot be empty)", re.I), "survey_code_missing"),
    (re.compile(r"^(?:Failed to link case|Case linking step failed)", re.I), "case_link_failed"),
    (_NOT_NULL, "required_missing"),
    (re.compile(r"value too long", re.I), "too_long"),
    (re.compile(r"numeric field overflow|out of range", re.I), "number_too_large"),
    (re.compile(r"invalid input syntax|violates check constraint", re.I), "invalid_value"),
)

# Unique indexes named in "Rejected by database rule '<name>'". The commit looks
# up live buildings and surveys before inserting, so a clash on these two can
# only come from a deleted record that still holds the code.
_UNIQUE_RULES = {
    "IX_Buildings_BuildingId": "building_code_deleted",
    "IX_Surveys_ReferenceCode": "survey_code_deleted",
    "IX_Claims_ClaimNumber": "claim_number_taken",
    "IX_Person_NationalId": "nid_taken",
    "IX_PropertyUnits_BuildingId_UnitIdentifier": "unit_taken",
}

# Whether importing again can succeed, per cause (hint key suffix). The
# package's own data, a record kept in the system or a merge decision cannot
# change by trying again; the rest need support to look at the server.
_HINT_KEYS = {
    "nid_taken": "nid_taken", "batch_duplicate": "merged", "merged_existing": "merged",
    "unit_taken": "unit_taken", "building_code_deleted": "building_code_deleted",
    "survey_code_deleted": "survey_code_deleted", "document_already_linked": "document_already_linked",
    "already_exists": "already_exists", "claim_no_claimant": "data", "unit_type_invalid": "data",
    "survey_code_missing": "data", "required_missing": "data", "too_long": "data",
    "number_too_large": "data", "invalid_value": "data", "claim_number_taken": "support",
    "case_link_failed": "support", "other": "support",
}

# Package ErrorMessage of a Failed package (prefix -> cause)
_PACKAGE_FAILURES = (
    ("An error occurred during the commit process", "commit_crashed"),
    ("Staging failed", "staging_failed"),
    ("Duplicate detection failed", "duplicates_failed"),
    ("All records failed", "all_failed"),
)
_CRASH_LINE = "An error occurred during the commit process"

# principal table of a foreign key -> entity type
_TABLE_ENTITY = {
    "Persons": "Person", "PropertyUnits": "PropertyUnit", "Buildings": "Building",
    "Surveys": "Survey", "Claims": "Claim", "Households": "Household",
    "PersonPropertyRelations": "PersonPropertyRelation", "Evidences": "Evidence",
}

# staged-entities lists -> entity type
STAGED_LISTS = {
    "buildings": "Building", "propertyUnits": "PropertyUnit", "persons": "Person",
    "households": "Household", "personPropertyRelations": "PersonPropertyRelation",
    "claims": "Claim", "surveys": "Survey", "evidences": "Evidence",
}

# Order of record types in counts and in the table (the commit order)
ENTITY_ORDER = (
    "Building", "BuildingDocument", "PropertyUnit", "Person", "Household",
    "PersonPropertyRelation", "Survey", "Claim", "Evidence",
    "IdentificationDocument", "Case",
)

# LTR embedding keeps national IDs and codes in order inside RTL text;
# RTL embedding keeps an Arabic name whole inside English text
_LTR = "\u202a{}\u202c"
_RTL = "\u202b{}\u202c"
_ARABIC = re.compile(r"[\u0600-\u06FF]")


def entity_label(entity_type: str) -> str:
    """Translated record type; also covers "Case", which only commit reports use."""
    if entity_type == "Case":
        return tr("commit_error.entity.case")
    return _import_entity_label(entity_type)


def _dir(text: str) -> str:
    """Start with a direction mark: a line opening with a name or a number
    would otherwise take its direction from that name, not from the language."""
    return ("\u200f" if is_rtl() else "\u200e") + text


def _embed(text: str) -> str:
    return (_RTL if _ARABIC.search(text) else _LTR).format(text)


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


def _server_text(raw: str) -> str:
    """The backend's own wording without boilerplate, for causes no rule knows."""
    text = _REDACTED.sub("", raw)
    text = re.sub(r"^Rejected:\s*", "", text.strip())
    text = re.sub(r"^\w{5}:\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:200] + ("…" if len(text) > 200 else "")


def _field_label(column: str) -> str:
    key = f"import_error.field.{column}"
    label = tr(key)
    return label if label != key else column


def _canon_type(name: str) -> str:
    for t in _PARENT_TYPES:
        if t.lower() == name.lower():
            return t
    return name


class StagedRecords:
    """Lookups over the staged-entities response, keyed by (entity type, original id)."""

    def __init__(self, staged: Optional[Dict[str, Any]]):
        staged = staged or {}
        self.records: Dict[Tuple[str, str], Dict[str, str]] = {}
        self.persons: Dict[str, Dict[str, str]] = {}
        for list_key, entity_type in STAGED_LISTS.items():
            for r in staged.get(list_key) or []:
                oid = _gid(r.get("originalEntityId"))
                ident = str(r.get("identifier") or "").strip()
                self.records[(entity_type, oid)] = {
                    "ident": "" if ident == "N/A" else ident,
                    "parent": _gid(r.get("parentOriginalEntityId")),
                }
                if entity_type == "Person":
                    skipped = ""
                    if str(r.get("validationStatus") or "").lower() == "skipped":
                        skipped = " ".join(_warnings(r.get("validationWarnings")))
                    self.persons[oid] = {
                        "name": str(r.get("displayInfo") or "").strip(),
                        "nid": "" if ident in ("", "N/A") else ident,
                        "skipped": skipped,
                    }

    def ident(self, entity_type: str, oid: str) -> str:
        return (self.records.get((entity_type, oid)) or {}).get("ident", "")

    def parent(self, entity_type: str, oid: str) -> str:
        return (self.records.get((entity_type, oid)) or {}).get("parent", "")

    def relation(self, oid: str) -> Optional[Tuple[str, str]]:
        m = _RELATION_IDENT.match(self.ident("PersonPropertyRelation", oid))
        return (_gid(m[1]), _gid(m[2])) if m else None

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
        ident = self.ident("PropertyUnit", unit_id)
        return tr("validation_errors_dialog.unit", unit=_LTR.format(ident)) if ident else ""

    def label(self, entity_type: str, oid: str) -> str:
        """What the user recognises a record by; "" when the package does not say."""
        if entity_type == "Person":
            return self.person_label(oid) if oid in self.persons else ""
        if entity_type in ("Building", "Survey"):
            ident = self.ident(entity_type, oid)
            return _LTR.format(ident) if ident else ""
        if entity_type == "PropertyUnit":
            return self.unit_label(oid)
        if entity_type in ("Household", "Claim"):
            return self.unit_label(self.parent(entity_type, oid))
        if entity_type == "PersonPropertyRelation":
            rel = self.relation(oid)
            if rel:
                unit = self.unit_label(rel[1])
                person = self.person_label(rel[0])
                return f"{person} — {unit}" if unit else person
        if entity_type == "Evidence":
            name = self.ident("Evidence", oid)
            if name and not _TECHNICAL_FILE.match(name):
                return _embed(name)
        return ""

    def label_any(self, oid: str) -> str:
        """Label of whichever staged record has this id (a parent of unknown type)."""
        for entity_type in STAGED_LISTS.values():
            if (entity_type, oid) in self.records:
                label = self.label(entity_type, oid)
                if label:
                    return label
        return ""


def _classify(raw: str) -> Dict[str, Any]:
    """What one raw line says: a root failure (with its reason code), or a
    record whose parent was not imported (the parent's type, and id when given)."""
    parent = _PARENT_ID.search(raw)
    if parent:
        return {"kind": "dep", "parent": (_canon_type(parent[1]), _gid(parent[2]))}

    rule = _RULE.search(raw)
    if rule:
        name = rule[1]
        fk = _FK.match(name)
        if fk:
            return {"kind": "dep", "principal": _TABLE_ENTITY.get(fk[1], "")}
        if name in _UNIQUE_RULES:
            return {"kind": "root", "code": _UNIQUE_RULES[name]}
        if name.startswith("IX_EvidenceRelations"):
            return {"kind": "root", "code": "document_already_linked"}
        if name.startswith(("IX_", "AK_", "PK_")):
            return {"kind": "root", "code": "already_exists"}
        if name.startswith("CK_"):
            return {"kind": "root", "code": "invalid_value"}

    for pattern, code in _ROOT_PATTERNS:
        m = pattern.search(raw)
        if m:
            root: Dict[str, Any] = {"kind": "root", "code": code}
            if code == "required_missing":
                root["field"] = m[1]
            elif code == "case_link_failed":
                unit = _CASE_UNIT.search(raw)
                root["unit"] = _gid(unit[1]) if unit else ""
            return root
    return {"kind": "root", "code": "other"}


def _reason(row: Dict[str, Any]) -> str:
    """Short wording of a root failure."""
    code = row["code"]
    if code == "required_missing":
        return tr("commit_error.reason.required_missing", field=_embed(_field_label(row.get("field", ""))))
    if code == "other":
        detail = _server_text(row["raw"])
        return (tr("commit_error.reason.other", detail=_embed(detail)) if detail
                else tr("commit_error.reason.other_plain"))
    return tr(f"commit_error.reason.{code}")


def _record_ref(entity_type: str, label: str) -> str:
    entity = entity_label(entity_type)
    return tr("commit_error.record_ref", entity=entity, label=label) if label else entity


def _person_reason(member_ids: List[str], nid_taken: bool, st: StagedRecords) -> str:
    if nid_taken:
        return "nid_taken"
    notes = " ".join(st.persons.get(pid, {}).get("skipped", "") for pid in member_ids)
    if "Within-batch duplicate" in notes:
        return "batch_duplicate"
    if "existing production record" in notes:
        return "merged_existing"
    return "not_imported"


def _hint(code: str) -> str:
    key = _HINT_KEYS.get(code)
    return _dir(tr(f"commit_error.hint.{key}")) if key else ""


def _root_text(ref: str, reason: str, linked: bool) -> str:
    text = tr("commit_error.cause.root", record=ref, reason=reason)
    return f"{text} {tr('commit_error.cause.linked_too')}" if linked else text


def explain_commit_errors(report: Optional[Dict[str, Any]],
                          staged: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Group a commit report's errors by root cause, worded for the user.

    Returns {"causes": [...], "rows": [...], "crashed": bool}:
      cause: {"text": headline, "counts": "لم يُدخل: مبنى: 1، ...",
              "hint": whether importing again can succeed ("" when it follows
              another cause), "count": records}
      row:   {"entity_type", "record", "reason", "raw", "raw_id"}
      crashed: the commit stopped on a server error and rolled back; the
               report then has no per-record reasons (see explain_package_failure)
    """
    st = StagedRecords(staged)
    errors = [e for e in (report or {}).get("errors") or [] if isinstance(e, dict)]
    crashed = any(not e.get("entityType") and str(e.get("errorMessage") or "").startswith(_CRASH_LINE)
                  for e in errors)
    errors = [e for e in errors
              if e.get("entityType") or not str(e.get("errorMessage") or "").startswith(_CRASH_LINE)]

    rows: List[Dict[str, Any]] = []
    index: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for e in errors:
        entity_type = str(e.get("entityType") or "")
        raw = str(e.get("errorMessage") or "").strip()
        row: Dict[str, Any] = {
            "entity_type": entity_type, "original_id": _gid(e.get("originalEntityId")),
            "raw": raw, "raw_id": str(e.get("originalEntityId") or ""),
            "parent": None, "principal": "", "code": "", "root": None,
        }
        row.update(_classify(raw))
        # A rule-rejected relation names no person, but the package says which one
        if (row["kind"] == "dep" and not row["parent"] and row["principal"] == "Person"
                and entity_type == "PersonPropertyRelation"):
            rel = st.relation(row["original_id"])
            if rel:
                row["parent"] = ("Person", rel[0])
        rows.append(row)
        index.setdefault((entity_type, row["original_id"]), row)

    def root_of(row: Dict[str, Any], seen: set) -> Optional[Tuple[str, str]]:
        """The record whose failure left this one out (itself for a root failure)."""
        if row["kind"] == "root":
            return (row["entity_type"], row["original_id"])
        if not row["parent"]:
            return None
        key = row["parent"]
        parent_row = index.get(key)
        if parent_row is None or key in seen:
            return key
        return root_of(parent_row, seen | {key})

    causes: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def cause_for(root: Tuple[str, str]) -> Dict[str, Any]:
        entity_type, oid = root
        ckey = ("Person", st.person_key(oid)) if entity_type == "Person" else root
        cause = causes.setdefault(ckey, {
            "type": entity_type, "ids": [], "root_row": None, "nid_taken": False, "rows": [],
        })
        if oid not in cause["ids"]:
            cause["ids"].append(oid)
        return cause

    unresolved: List[Dict[str, Any]] = []
    for row in rows:
        root = root_of(row, {(row["entity_type"], row["original_id"])})
        if root is None:
            unresolved.append(row)
            continue
        cause = cause_for(root)
        if row["kind"] == "root":
            cause["root_row"] = cause["root_row"] or row
            cause["nid_taken"] |= row["code"] == "nid_taken"
        row["root"] = root
        cause["rows"].append(row)

    # A rule-rejected record that names no parent: when only one record of the
    # rule's type was left out, the rule can only point at that record.
    leftover: Dict[str, List[Dict[str, Any]]] = {}
    for row in unresolved:
        candidates = [c for c in causes.values() if c["type"] == row["principal"]]
        if len(candidates) == 1:
            row["root"] = (candidates[0]["type"], candidates[0]["ids"][0])
            candidates[0]["rows"].append(row)
        else:
            leftover.setdefault(row["principal"], []).append(row)

    out_causes = []
    for cause in causes.values():
        entity_type, oid = cause["type"], cause["ids"][0]
        root_row = cause["root_row"]
        linked = any(r is not root_row for r in cause["rows"])
        if entity_type == "Person":
            name = st.person_name(oid)
            code = _person_reason(cause["ids"], cause["nid_taken"], st)
            if root_row is not None and code != "nid_taken":
                code = root_row["code"]
            if code in ("nid_taken", "batch_duplicate", "merged_existing", "not_imported"):
                text = tr(f"commit_error.cause.{code}", person=st.person_label(oid))
            else:
                text = _root_text(_record_ref("Person", st.person_label(oid)), _reason(root_row), linked)
            for r in cause["rows"]:
                if r is root_row:
                    r["reason"] = (tr("commit_error.row.nid_taken") if code == "nid_taken" else _reason(r))
                else:
                    r["reason"] = tr("commit_error.row.depends_on_person", person=name)
        else:
            # A unit is named by its number after its type ("وحدة عقارية «9»")
            ident = st.ident("PropertyUnit", oid) if entity_type == "PropertyUnit" else ""
            label = _LTR.format(ident) if ident else st.label(entity_type, oid)
            if not label and root_row is not None and root_row.get("unit"):
                label = st.unit_label(root_row["unit"])
            ref = _record_ref(entity_type, label)
            if root_row is not None:
                code = root_row["code"]
                text = _root_text(ref, _reason(root_row), linked)
            else:
                code = ""
                text = tr("commit_error.cause.parent_not_imported", record=ref)
            for r in cause["rows"]:
                r["reason"] = _reason(r) if r is root_row else tr("commit_error.row.depends_on", record=ref)
        out_causes.append(_cause(text, cause["rows"], _hint(code)))

    for principal, group in leftover.items():
        for row in group:
            if principal == "Person":
                row["reason"] = tr("commit_error.row.depends_on_missing_person")
            elif principal:
                row["reason"] = tr("commit_error.row.depends_on_record", entity=entity_label(principal))
            else:
                row["reason"] = tr("commit_error.row.depends_on_missing_record")
        text = tr("commit_error.cause.missing_person" if principal == "Person"
                  else "commit_error.cause.missing_record")
        out_causes.append(_cause(text, group, ""))

    order = {t: i for i, t in enumerate(ENTITY_ORDER)}
    rows.sort(key=lambda r: order.get(r["entity_type"], len(order)))
    for row in rows:
        record = st.label(row["entity_type"], row["original_id"])
        if not record and row.get("unit"):
            record = st.unit_label(row["unit"])
        if not record and row["parent"]:
            record = st.label(*row["parent"])
        if not record and row["root"]:
            record = st.label(*row["root"])
        row["record"] = record or "—"
        # The record already names the person: the reason need not repeat it
        root = row["root"]
        if (root and root[0] == "Person" and row["kind"] == "dep"
                and st.person_label(root[1]) in row["record"]):
            row["reason"] = tr("commit_error.row.linked_person_not_imported")
        row["record"], row["reason"] = _dir(row["record"]), _dir(row["reason"])
    return {"causes": out_causes, "rows": rows, "crashed": crashed}


def explain_package_failure(error_message: Optional[str], crashed: bool = False) -> Optional[Dict[str, Any]]:
    """Why a Failed package stopped, when its report has no per-record reasons.

    Returns {"code", "text", "hint", "retry"} or None when nothing is known.
    retry: only a commit that stopped on a server error may succeed again.
    """
    message = (error_message or "").strip()
    code = "commit_crashed" if crashed else ""
    for prefix, name in _PACKAGE_FAILURES:
        if not code and message.startswith(prefix):
            code = name
    if not code:
        if not message:
            return None
        code = "other"
    return {
        "code": code,
        "text": _dir(tr(f"commit_error.package.{code}")),
        "hint": _dir(tr("commit_error.hint.retry_possible" if code == "commit_crashed"
                        else "commit_error.hint.support_only")),
        "retry": code == "commit_crashed",
    }


def _cause(text: str, rows: List[Dict[str, Any]], hint: str) -> Dict[str, Any]:
    order = {t: i for i, t in enumerate(ENTITY_ORDER)}
    # A case that could not be linked is not a record left out
    counts = Counter(r["entity_type"] for r in rows if r["entity_type"] != "Case")
    parts = [f"{entity_label(t)}: {n}" for t, n in sorted(counts.items(), key=lambda kv: order.get(kv[0], 99))]
    return {
        "text": _dir(text),
        "counts": (_dir(tr("commit_error.cause.records", list=tr("commit_error.list_sep").join(parts)))
                   if parts else ""),
        "hint": hint,
        "count": len(rows),
    }
