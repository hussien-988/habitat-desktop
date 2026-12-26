# -*- coding: utf-8 -*-
"""Display rules of the system audit log page (سجلات المراجعة).

The page gives the same results as the audit logs of the web dashboard
(TRRMCS_Dashboard, features/audit-logs): the same requests, filters, names
and values. Names are the dashboard's, kept in the translation files under
audit_log.* (Arabic word for word; English from the backend names).

Backend contract: GET /api/v1/audit, /audit/security, /audit/stats,
/audit/entity/{type}/{id} (Administrator and Data Manager).
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from services.record_history_format import ltr, parse_utc, to_local
from services.translation_manager import is_rtl, tr

# Record types of the "نوع الكيان" filter, in the dashboard's order.
ENTITY_TYPES = (
    "Building", "BuildingDocument", "PropertyUnit", "Person", "PersonPropertyRelation",
    "Household", "Claim", "Case", "Survey", "Evidence", "EvidenceRelation",
    "IdentificationDocument", "Vocabulary", "User", "Report", "ImportPackage",
    "BuildingAssignment", "SyncSession", "ConflictResolution", "SecurityPolicy",
)

# Action types of the "نوع الإجراء" filter, in the dashboard's order.
ACTION_TYPES = (1, 2, 3, 10, 12, 13, 20, 21, 22, 23, 24, 40, 41, 42, 43, 44, 45, 46, 47, 48,
                50, 52, 53, 54, 81, 96, 97, 99)

LOGIN = 40
LOGIN_FAILED = 42
PERMISSION_CHANGES = (44, 45, 54)       # granted, revoked, role assigned

# Colour per action, as the dashboard.
_ACTION_COLORS = {
    1: "#27AE60", 2: "#3890DF", 3: "#E74C3C", 12: "#27AE60", 13: "#E74C3C", 20: "#8E44AD",
    21: "#8E44AD", 23: "#3890DF", 40: "#27AE60", 41: "#7F8C9B", 42: "#E74C3C", 43: "#F39C12",
    44: "#27AE60", 45: "#E74C3C", 46: "#E74C3C", 47: "#F39C12", 48: "#3890DF", 50: "#F39C12",
    52: "#27AE60", 53: "#7F8C9B", 54: "#8E44AD", 81: "#27AE60", 96: "#8E44AD", 97: "#3890DF",
}
DEFAULT_COLOR = "#3890DF"
MIX_PALETTE = ("#3890DF", "#27AE60", "#F39C12", "#E74C3C", "#8E44AD", "#00B2E3")

# Import package status code -> backend name (as the dashboard's dialog).
_PACKAGE_STATUS = {
    1: "Pending", 2: "Validating", 3: "Staging", 4: "ValidationFailed", 5: "Quarantined",
    6: "ReviewingConflicts", 7: "ReadyToCommit", 8: "Committing", 9: "Completed", 10: "Failed",
    11: "PartiallyCompleted", 12: "Cancelled",
}
PACKAGE_STATUS_COLORS = {
    "Pending": "blue", "Validating": "blue", "Staging": "yellow", "ValidationFailed": "red",
    "Quarantined": "orange", "ReviewingConflicts": "orange", "ReadyToCommit": "purple",
    "Committing": "blue", "Completed": "green", "Failed": "red",
    "PartiallyCompleted": "orange", "Cancelled": "gray",
}

# Survey status values in changes[] (enum name or code).
_SURVEY_STATUS = {"Draft": 1, "Finalized": 3, "Obstructed": 4, "Cancelled": 8, "Archived": 99}

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$")
_GEOMETRY = ("BuildingGeometry", "BuildingGeometryWkt")
_NAMED_VALUES = ("outcome", "surveytype", "transferstatus")   # audit_log.value.<field>.<value>
_PERCENT_FIELDS = ("successrate",)
EMPTY = "—"


def _tr_or(key: str, fallback: str, **kwargs) -> str:
    text = tr(key, **kwargs)
    return fallback if text == key else text


# ---------------------------------------------------------------- names

def action_label(log: dict) -> str:
    """Arabic: the backend's actionTypeNameAr first, as the dashboard."""
    code = log.get("actionType")
    name = log.get("actionTypeName") or ""
    if is_rtl() and log.get("actionTypeNameAr"):
        return log["actionTypeNameAr"]
    return _tr_or(f"audit_log.action.{code}", name)


def action_code_label(code: int) -> str:
    return _tr_or(f"audit_log.action.{code}", f"Action {code}")


def entity_label(entity_type: str) -> str:
    return _tr_or(f"audit_log.entity.{entity_type}", entity_type or "") if entity_type else ""


def humanize(field: str) -> str:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", field or "")
    spaced = re.sub(r"[_-]+", " ", spaced).strip()
    return spaced[:1].upper() + spaced[1:]


def field_label(field: str) -> str:
    """Any casing; unknown fields read as spaced words, never blank."""
    return _tr_or(f"audit_log.field.{(field or '').lower()}", humanize(field))


def display_identifier(identifier: Optional[str]) -> str:
    """Raw GUIDs (sync sessions, internal records) are not shown."""
    if not identifier or _GUID.match(str(identifier)):
        return ""
    return str(identifier)


def action_color(code) -> str:
    return _ACTION_COLORS.get(code, DEFAULT_COLOR)


def _system(text: str) -> str:
    """The backend writes "System" as the user and role of its own events."""
    return tr("audit_log.user.system") if text == "System" else text


def user_text(log: dict) -> str:
    return _system(log.get("userFullName") or log.get("username") or "")


def role_text(log: dict) -> str:
    role = log.get("userRole") or ""
    if not role:
        return ""
    if role == "System":
        # "النظام · النظام" says it twice: the user already reads System.
        return "" if user_text(log) == _system(role) else _system(role)
    return _tr_or(f"record_history.role.{role}", role)


def summary(log: dict) -> str:
    """'تم {verb} {entity} «{identifier}» بواسطة {user}', from the fields (guide §4)."""
    parts = []
    verb = action_label(log)
    if verb:
        parts.append(tr("audit_log.summary.done", verb=verb))
    entity = entity_label(log.get("entityType") or "")
    if entity:
        parts.append(entity)
        ident = display_identifier(log.get("entityIdentifier"))
        if ident:
            parts.append(f"«{ident}»")
    actor = user_text(log)
    if actor:
        parts.append(tr("audit_log.summary.by", user=actor))
    return " ".join(parts).strip()


def change_reason(log: dict) -> str:
    """The reason typed with a status change: kept by the backend in newValues."""
    raw = log.get("newValues")
    if not raw:
        return ""
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return ""
    reason = values.get("Reason") if isinstance(values, dict) else None
    return reason.strip() if isinstance(reason, str) else ""


def package_status_name(package: dict) -> str:
    status = (package or {}).get("status")
    if isinstance(status, str) and not status.isdigit():
        return status
    try:
        return _PACKAGE_STATUS.get(int(status), "")
    except (TypeError, ValueError):
        return ""


def package_status_label(name: str) -> str:
    return _tr_or(f"audit_log.package_status.{name}", name)


# ---------------------------------------------------------------- time

def local_text(value, seconds: bool = False) -> str:
    dt = to_local(parse_utc(value))
    if not dt:
        return ""
    return ltr(dt.strftime("%d/%m/%Y %H:%M:%S" if seconds else "%d/%m/%Y %H:%M"))


def day_start_utc(days_ago: int = 0) -> str:
    """Local midnight `days_ago` days back, as UTC ISO 8601 (the dashboard's daysAgo)."""
    local = datetime.now().astimezone()
    start = (local - timedelta(days=days_ago)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def date_bound_utc(qdate, end_of_day: bool) -> str:
    """A date of the filter -> UTC ISO 8601 at local 00:00 or 23:59:59.999."""
    local = datetime(qdate.year(), qdate.month(), qdate.day()).astimezone()
    if end_of_day:
        local = local.replace(hour=23, minute=59, second=59, microsecond=999000)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------- values

@dataclass
class ChangeLine:
    label: str
    old: str
    new: str
    location_edit: bool = False      # one cell: "تم تعديل الموقع على الخريطة"


def _survey_status(entity_type: str, field: str, value) -> str:
    if entity_type != "Survey" or (field or "").lower() != "status":
        return ""
    code = value
    if isinstance(value, str):
        code = int(value) if value.isdigit() else _SURVEY_STATUS.get(value)
    return _tr_or(f"audit_log.survey_status.{code}", "") if isinstance(code, int) else ""


def _named_value(field: str, value) -> str:
    """Words the backend writes in English or as an enum code."""
    key = (field or "").lower()
    if key not in _NAMED_VALUES or isinstance(value, (bool, dict, list)):
        return ""
    return _tr_or(f"audit_log.value.{key}.{value}", "")


def format_value(value, value_type: str, field: str) -> str:
    if value is None or value == "":
        return EMPTY
    if field in _GEOMETRY:
        return tr("audit_log.value.location_set")
    if value_type == "boolean":
        return tr("audit_log.value.yes") if value else tr("audit_log.value.no")
    named = _named_value(field, value)
    if named:
        return named
    if (field or "").lower() in _PERCENT_FIELDS and isinstance(value, (int, float)) and not isinstance(value, bool):
        return ltr(f"{value:g}%")
    if value_type == "date":
        text = str(value)
        if _ISO_DATE.match(text):
            dt = parse_utc(text)
            if dt:
                # A calendar date (birth, issue...) is kept as UTC midnight:
                # its day only, never shifted to a local hour.
                if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
                    return ltr(dt.strftime("%d/%m/%Y"))
                return ltr(to_local(dt).strftime("%d/%m/%Y %H:%M"))
        return text
    if value_type in ("object", "array"):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def change_lines(log: dict) -> List[ChangeLine]:
    changes = log.get("changes") or []
    if any(c.get("field") == "BuildingGeometry" for c in changes):
        changes = [c for c in changes if c.get("field") != "BuildingGeometryWkt"]
    etype = log.get("entityType") or ""
    lines = []
    for c in changes:
        field = c.get("field") or ""
        old_v, new_v = c.get("oldValue"), c.get("newValue")
        if field in _GEOMETRY and old_v and new_v:
            lines.append(ChangeLine(field_label(field), "", tr("audit_log.value.location_edit"), True))
            continue

        def side(value, display):
            if display is not None:
                return str(display) if display != "" else EMPTY
            return _survey_status(etype, field, value) or format_value(value, c.get("type") or "string", field)

        lines.append(ChangeLine(field_label(field), side(old_v, c.get("oldDisplay")),
                                side(new_v, c.get("newDisplay"))))
    return lines
