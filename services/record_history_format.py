# -*- coding: utf-8 -*-
"""Turn the backend's record-history entries into display-ready rows.

Source: GET /api/v1/{Buildings|PropertyUnits|Persons|Claims}/{id}/history
(backend docs/AuditTrail_Desktop_Guide.md).

Pure functions, no widgets, so the rules of the guide can be tested on
their own:
- value shown = display ?? value, formatted by type, "—" when empty;
- Create shows new values only, Delete old values only, DataRestored new
  values only, every other action old -> new;
- the title is built from the structured fields, never from `description`;
- entries of one user action (same correlationId) form one card;
- an unknown field or record type keeps its raw name.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from services.translation_manager import is_rtl, tr

# The four records that have a history, and their API path segment.
RECORD_KINDS = ("Building", "PropertyUnit", "Person", "Claim")
KIND_PATH = {
    "Building": "Buildings",
    "PropertyUnit": "PropertyUnits",
    "Person": "Persons",
    "Claim": "Claims",
}

ACTION_CREATE = 1
ACTION_UPDATE = 2
ACTION_DELETE = 3
ACTION_RESTORED = 81

# Fields whose value is the id of a record that has its own history.
_LINK_FIELDS = {
    "BuildingId": "Building",
    "PropertyUnitId": "PropertyUnit",
    "PersonId": "Person",
    "PrimaryClaimantId": "Person",
    "ClaimId": "Claim",
}

_GEOMETRY_FIELDS = {"BuildingGeometry"}
_SIZE_FIELDS = {"FileSizeBytes"}

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_FRACTION = re.compile(r"\.(\d+)")

EMPTY = "—"

_LRE, _RLE, _PDF = "\u202a", "\u202b", "\u202c"
_RLM, _LRM = "\u200f", "\u200e"

# Periods of the page: key -> days back from today (None = everything).
PERIOD_DAYS = {"all": None, "today": 0, "week": 6, "month": 29}


# ---------------------------------------------------------------- helpers

def _tr_or(key: str, fallback: str, **kwargs) -> str:
    """Translation, or `fallback` when the key is missing."""
    text = tr(key, **kwargs)
    return fallback if text == key else text


def ltr(text: str) -> str:
    """Keep a code, number or national id readable inside Arabic text."""
    return f"{_LRE}{text}{_PDF}" if text else text


def rtl(text: str) -> str:
    """Keep an Arabic name readable inside English text."""
    return f"{_RLE}{text}{_PDF}" if text else text


_LATIN_RUN = re.compile(r"[!-~]*[A-Za-z0-9][!-~]*")


def ident(text: str) -> str:
    """A code stays left-to-right; an Arabic name stays right-to-left inside English text."""
    if not text:
        return ""
    if text.isascii():
        return ltr(text)
    # Latin parts of a mixed name ('عقد 2026-scan.pdf') keep their own order.
    text = _LATIN_RUN.sub(lambda m: ltr(m.group(0)), text)
    return text if is_rtl() else rtl(text)


def line(text: str) -> str:
    """Start a label with the UI direction mark, so a leading code or
    name does not flip the paragraph."""
    return (_RLM if is_rtl() else _LRM) + text


def entity_name(entity_type: str) -> str:
    return _tr_or(f"record_history.entity.{entity_type}", entity_type or "")


def record_title(kind: str, identifier: str) -> str:
    """'المقسم 3', 'الشخص سامر الأحمد': a record as the application names it."""
    name = _tr_or(f"record_history.kind.{kind}", entity_name(kind))
    return f"{name} {ident(identifier)}".strip() if identifier else name


def field_name(name: str) -> str:
    return _tr_or(f"record_history.field.{name}", name or "")


def role_name(role: str) -> str:
    return _tr_or(f"record_history.role.{role}", role or "") if role else ""


def action_name(entry: dict) -> str:
    code = entry.get("actionType")
    fallback = entry.get("actionTypeNameAr") if is_rtl() else entry.get("actionTypeName")
    return _tr_or(f"record_history.action.{code}", fallback or entry.get("actionTypeName") or "")


def action_kind(code) -> str:
    """Colour family of an action: create, update, delete, restore."""
    if code == ACTION_CREATE:
        return "create"
    if code == ACTION_DELETE:
        return "delete"
    if code == ACTION_RESTORED:
        return "restore"
    return "update"


def parse_utc(value) -> Optional[datetime]:
    """Parse an API timestamp (UTC, maybe with 7 fraction digits) to an aware datetime."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    text = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def to_local(dt: Optional[datetime]) -> Optional[datetime]:
    return dt.astimezone() if dt else None


def format_date_only(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def format_time(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def format_date_time(dt: datetime) -> str:
    return dt.strftime("%d/%m/%Y %H:%M")


def day_label(day: date, today: Optional[date] = None) -> str:
    today = today or date.today()
    if day == today:
        return tr("record_history.day.today")
    if day == today - timedelta(days=1):
        return tr("record_history.day.yesterday")
    return ltr(format_date_only(day))


def when_label(dt: datetime, today: Optional[date] = None) -> str:
    """'اليوم 11:20', 'أمس 14:05', '22/12/2026 09:02'."""
    return f"{day_label(dt.date(), today)} {ltr(format_time(dt))}"


def counted(key: str, count: int) -> str:
    """Arabic plural forms: 1, 2, 3-10, 11+ ('_one', '_two', '_few', '_many')."""
    if count == 1:
        form = "one"
    elif count == 2:
        form = "two"
    elif 3 <= count % 100 <= 10:
        form = "few"
    else:
        form = "many"
    return _tr_or(f"{key}_{form}", tr(f"{key}_many", count=count), count=count)


# ---------------------------------------------------------------- values

def _format_date_value(raw) -> Optional[str]:
    dt = parse_utc(raw) if isinstance(raw, str) and ("T" in raw or " " in raw) else None
    if dt is None:
        try:
            d = date.fromisoformat(str(raw)[:10])
        except ValueError:
            return None
        return ltr(format_date_only(d))
    # A date without a time of day (birth date, issue date...) is stored as
    # midnight: show the day only, read in UTC so it never shifts a day.
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0:
        return ltr(format_date_only(dt.date()))
    return ltr(format_date_time(to_local(dt)))


def format_value(value, display, value_type: str, field_name_: str) -> str:
    """Text for one side of a change, following the guide: display ?? value."""
    if field_name_ in _GEOMETRY_FIELDS:
        return tr("record_history.value.geometry_set") if value not in (None, "") else EMPTY
    if field_name_ in _SIZE_FIELDS and isinstance(value, (int, float)) and not isinstance(value, bool):
        return _format_size(value)
    if display not in (None, ""):
        text = str(display)
        return ltr(text) if text.isascii() else text
    if value is None or value == "":
        return EMPTY
    if isinstance(value, bool) or value_type == "boolean":
        truthy = value if isinstance(value, bool) else str(value).lower() == "true"
        return tr("record_history.value.yes") if truthy else tr("record_history.value.no")
    if value_type == "date":
        text = _format_date_value(value)
        if text:
            return text
    if isinstance(value, (int, float)) or value_type == "number":
        return ltr(_format_number(value))
    text = str(value)
    return ltr(text) if text.isascii() else text


def _format_number(value) -> str:
    """2400.0 and 2400 read the same: the backend may send either for one field."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value
        return str(int(number)) if number.is_integer() else value
    return str(value)


def _format_size(size_bytes) -> str:
    if size_bytes >= 1024 * 1024:
        return ltr(tr("record_history.value.size_mb", size=f"{size_bytes / (1024 * 1024):.1f}"))
    return ltr(tr("record_history.value.size_kb", size=f"{max(1, round(size_bytes / 1024))}"))


def _link(field_name_: str, value) -> Optional[Tuple[str, str]]:
    kind = _LINK_FIELDS.get(field_name_)
    if kind and isinstance(value, str) and _GUID.match(value):
        return kind, value
    return None


# ---------------------------------------------------------------- model

@dataclass
class ChangeRow:
    field: str
    label: str
    old_text: str
    new_text: str
    show_old: bool
    show_new: bool
    old_link: Optional[Tuple[str, str]] = None
    new_link: Optional[Tuple[str, str]] = None


@dataclass
class HistoryEntry:
    id: str
    when: Optional[datetime]          # local time
    action: int
    action_kind: str
    action_label: str
    entity_type: str
    entity_label: str
    entity_id: str
    identifier: str
    is_related: bool
    user_name: str
    user_role: str
    cause_text: str
    conflict_text: str
    correlation_id: str
    changes: List[ChangeRow] = field(default_factory=list)
    # Link to this entry's own record when it is another record with a history.
    record_link: Optional[Tuple[str, str]] = None


@dataclass
class HistoryCard:
    """One user action: one entry, or several sharing a correlationId."""
    entries: List[HistoryEntry]

    @property
    def main(self) -> HistoryEntry:
        for e in self.entries:
            if not e.is_related:
                return e
        return self.entries[0]

    @property
    def when(self) -> Optional[datetime]:
        return self.main.when

    @property
    def change_count(self) -> int:
        return sum(len(e.changes) for e in self.entries)

    def fields(self) -> List[str]:
        """Labels of the fields an edit changed (not the values filled by a create)."""
        out: List[str] = []
        for e in self.entries:
            if e.action_kind != "update":
                continue
            for c in e.changes:
                if c.label not in out:
                    out.append(c.label)
        return out


def cause_text(entry: dict) -> str:
    cause = entry.get("cause")
    if cause == "PackageImport":
        number = entry.get("importPackageNumber") or ""
        return tr("record_history.cause.package", number=ltr(number)) if number \
            else tr("record_history.cause.package_unknown")
    if cause == "BulkImport":
        return tr("record_history.cause.bulk")
    if cause == "DuplicateMerge":
        return tr("record_history.cause.merge")
    return ""


def conflict_text(entry: dict) -> str:
    """The reviewer's decision behind a merge: number, decision and reason."""
    decision = entry.get("conflictDecision") or {}
    number = decision.get("conflictNumber") or ""
    if not number:
        return ""
    action = (decision.get("actionNameAr") if is_rtl() else decision.get("actionName")) or ""
    text = tr("record_history.conflict.head", number=ltr(number), action=action).strip()
    reason = (decision.get("reason") or "").strip()
    if reason:
        text += tr("record_history.list_sep") + tr("record_history.conflict.reason", reason=reason)
    return text


def user_display(entry: dict) -> str:
    username = entry.get("username") or ""
    if username == "System" or (not entry.get("userId") and not username):
        return tr("record_history.user.system")
    return entry.get("userFullName") or username or tr("record_history.user.unknown")


def build_changes(entry: dict) -> List[ChangeRow]:
    code = entry.get("actionType")
    show_old = code not in (ACTION_CREATE, ACTION_RESTORED)
    show_new = code != ACTION_DELETE
    rows: List[ChangeRow] = []
    for ch in entry.get("changes") or []:
        name = ch.get("field") or ""
        vtype = ch.get("type") or "string"
        old_v, new_v = ch.get("oldValue"), ch.get("newValue")
        if name in _GEOMETRY_FIELDS and show_old and show_new:
            # An edited outline: the guide asks for a sentence, not the WKT.
            rows.append(ChangeRow(
                field=name, label=field_name(name), old_text=EMPTY,
                new_text=tr("record_history.value.geometry"), show_old=True, show_new=True,
            ))
            continue
        rows.append(ChangeRow(
            field=name,
            label=field_name(name),
            old_text=format_value(old_v, ch.get("oldDisplay"), vtype, name),
            new_text=format_value(new_v, ch.get("newDisplay"), vtype, name),
            show_old=show_old,
            show_new=show_new,
            old_link=_link(name, old_v),
            new_link=_link(name, new_v),
        ))
    return rows


def build_entry(entry: dict, current: Optional[Tuple[str, str]] = None) -> HistoryEntry:
    """`current` = (kind, id) of the record whose history is open."""
    etype = entry.get("entityType") or ""
    eid = str(entry.get("entityId") or "")
    record_link = None
    if etype in RECORD_KINDS and eid and (not current or (etype, eid.lower()) != (current[0], current[1].lower())):
        record_link = (etype, eid)
    system = (entry.get("username") or "") == "System" or entry.get("userRole") == "System"
    return HistoryEntry(
        id=str(entry.get("id") or ""),
        when=to_local(parse_utc(entry.get("timestamp"))),
        action=entry.get("actionType") or 0,
        action_kind=action_kind(entry.get("actionType")),
        action_label=action_name(entry),
        entity_type=etype,
        entity_label=entity_name(etype),
        entity_id=eid,
        identifier=entry.get("entityIdentifier") or "",
        is_related=bool(entry.get("isRelatedRecord")),
        user_name=user_display(entry),
        user_role="" if system else role_name(entry.get("userRole") or ""),
        cause_text=cause_text(entry),
        conflict_text=conflict_text(entry),
        correlation_id=str(entry.get("correlationId") or ""),
        changes=build_changes(entry),
        record_link=record_link,
    )


def group_cards(entries: List[HistoryEntry]) -> List[HistoryCard]:
    """Merge entries of one user action (same correlationId) into one card,
    keeping the newest-first order."""
    cards: List[HistoryCard] = []
    by_corr: Dict[str, HistoryCard] = {}
    for e in entries:
        if e.correlation_id and e.correlation_id in by_corr:
            by_corr[e.correlation_id].entries.append(e)
            continue
        card = HistoryCard(entries=[e])
        cards.append(card)
        if e.correlation_id:
            by_corr[e.correlation_id] = card
    return cards


def group_by_day(cards: List[HistoryCard]) -> List[Tuple[Optional[date], List[HistoryCard]]]:
    """[(local day, cards)], keeping the newest-first order."""
    days: List[Tuple[Optional[date], List[HistoryCard]]] = []
    for card in cards:
        day = card.when.date() if card.when else None
        if days and days[-1][0] == day:
            days[-1][1].append(card)
        else:
            days.append((day, [card]))
    return days


def card_headline(card: HistoryCard) -> str:
    """The coloured words of a card: 'تعديل رقم الموبايل', 'تعديل 3 حقول', 'إضافة'."""
    main = card.main
    if main.action_kind == "update" and main.action == ACTION_UPDATE:
        names = card.fields()
        if len(names) == 1:
            return tr("record_history.headline.one_field", field=names[0])
        if names:
            return counted("record_history.headline.fields", len(names))
    return main.action_label


# ---------------------------------------------------------------- filters

def in_period(card: HistoryCard, period: str, today: Optional[date] = None) -> bool:
    days = PERIOD_DAYS.get(period)
    if days is None:
        return True
    if card.when is None:
        return False
    today = today or date.today()
    return today - timedelta(days=days) <= card.when.date() <= today


def people_counts(cards: List[HistoryCard]) -> List[Tuple[str, int]]:
    """Who made the changes, most active first."""
    counts = Counter(c.main.user_name for c in cards if c.main.user_name)
    return counts.most_common()


def field_counts(cards: List[HistoryCard], limit: int = 8) -> List[Tuple[str, int]]:
    """Fields changed most often by an edit."""
    counts: Counter = Counter()
    for card in cards:
        for name in card.fields():
            counts[name] += 1
    return counts.most_common(limit)


def related_records(cards: List[HistoryCard]) -> List[Tuple[str, str, str]]:
    """(identifier, kind, id) of the records named in the cards that have
    their own history, in order of first appearance."""
    out: List[Tuple[str, str, str]] = []
    seen = set()
    for card in cards:
        for e in card.entries:
            if e.record_link and e.identifier:
                kind, rid = e.record_link
                if rid.lower() not in seen:
                    seen.add(rid.lower())
                    out.append((e.identifier, kind, rid))
    return out


# ---------------------------------------------------------------- loading helpers

def is_noop(item: dict) -> bool:
    """A save that changed nothing (the backend still logs some of them)."""
    if item.get("actionType") != ACTION_UPDATE or item.get("changes"):
        return False
    if "oldValues" not in item and "newValues" not in item:
        return False
    return (item.get("oldValues") or "") == (item.get("newValues") or "")


def sort_newest_first(items: List[dict]) -> List[dict]:
    def key(it):
        dt = parse_utc(it.get("timestamp"))
        return dt or datetime.min.replace(tzinfo=timezone.utc)
    return sorted(items, key=key, reverse=True)
