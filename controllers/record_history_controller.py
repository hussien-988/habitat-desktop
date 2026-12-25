# -*- coding: utf-8 -*-
"""Change history (audit trail) of a building, property unit, person or claim.

Backend contract: docs/AuditTrail_Desktop_Guide.md
    GET /api/v1/{Buildings|PropertyUnits|Persons|Claims}/{id}/history

The history page loads a record's whole history once (every page of the
endpoint), then filters by period, employee and field on the desktop, so a
filter answers at once and the counts beside it stay right.

A survey has no history endpoint of its own: its history is the history of
its property unit, persons and claims, merged by time.

Both loaders are safe inside an ApiWorker. On failure `errors[0]` is one of
the ERR_* codes, so the page can show the right message.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List

from controllers.base_controller import BaseController, OperationResult
from services.api_client import get_api_client
from services.exceptions import ApiException, NetworkException
from services.record_history_format import KIND_PATH, is_noop, sort_newest_first
from utils.logger import get_logger

logger = get_logger(__name__)

_PAGE_SIZE = 100    # the endpoint allows up to 100
_MAX_PAGES = 20     # safety cap per record

ERR_FORBIDDEN = "forbidden"        # 403: the user may not see this record
ERR_NOT_FOUND = "not_found"        # 404 from the endpoint: no such record
ERR_UNSUPPORTED = "unsupported"    # 404 without a body: server has no history endpoint
ERR_NETWORK = "network"
ERR_UNKNOWN = "unknown"


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, NetworkException):
        return ERR_NETWORK
    if isinstance(exc, ApiException):
        status = exc.status_code
        if status == 403:
            return ERR_FORBIDDEN
        if status == 404:
            # A missing route answers 404 with no body; a missing record
            # answers with an error body.
            return ERR_NOT_FOUND if exc.response_data else ERR_UNSUPPORTED
    return ERR_UNKNOWN


def _unique(values) -> List[str]:
    out, seen = [], set()
    for v in values or []:
        s = str(v or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


class RecordHistoryController(BaseController):

    @staticmethod
    def _all_pages(kind: str, record_id: str) -> List[dict]:
        api = get_api_client()
        path = KIND_PATH[kind]
        out: List[dict] = []
        page = 1
        while page <= _MAX_PAGES:
            data = api.get_record_history(path, record_id, page_number=page, page_size=_PAGE_SIZE,
                                          include_related=True) or {}
            out.extend(data.get("items") or [])
            if page >= int(data.get("totalPages") or 1):
                break
            page += 1
        return out

    def load_record_history(self, kind: str, record_id: str) -> OperationResult:
        """Every entry of one record, its documents and relations included, newest first."""
        if kind not in KIND_PATH or not record_id:
            return OperationResult.fail(f"Unsupported record: {kind}/{record_id}", errors=[ERR_UNKNOWN])
        try:
            items = self._all_pages(kind, record_id)
        except Exception as exc:  # classified, never shown raw
            code = _error_code(exc)
            logger.warning(f"record history {kind}/{record_id} failed: {code} ({exc})")
            return OperationResult.fail(str(exc), errors=[code], error=exc)
        items = sort_newest_first([it for it in items if not is_noop(it)])
        logger.info(f"record history {kind}/{record_id}: {len(items)} entries")
        return OperationResult.ok({"items": items})

    def load_survey_history(self, ids: Dict[str, object]) -> OperationResult:
        """Everything changed on one survey's records: its property unit and
        households, persons and claims, newest first.

        `ids` = {"persons": [...], "claims": [...], "unit": id, "households": [...]}.
        """
        households = {str(h).lower() for h in (ids.get("households") or []) if h}
        jobs = []   # (label, callable)
        for pid in _unique(ids.get("persons")):
            jobs.append((f"Person {pid}", lambda p=pid: self._all_pages("Person", p)))
        for cid in _unique(ids.get("claims")):
            jobs.append((f"Claim {cid}", lambda c=cid: self._all_pages("Claim", c)))
        unit_id = str(ids.get("unit") or "")
        if unit_id:
            def unit_job():
                # The unit's related records include households and relations
                # of other surveys on the same unit: keep the unit itself and
                # this survey's households; relations come with the persons.
                out = []
                for it in self._all_pages("PropertyUnit", unit_id):
                    etype = it.get("entityType")
                    if etype == "PropertyUnit":
                        out.append(it)
                    elif etype == "Household" and (not households or str(it.get("entityId") or "").lower() in households):
                        out.append(it)
                return out
            jobs.append(("PropertyUnit", unit_job))
        if not jobs:
            return OperationResult.ok({"items": []})

        results: Dict[str, List[dict]] = {}
        errors: Dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
            futures = {label: pool.submit(fn) for label, fn in jobs}
            for label, fut in futures.items():
                try:
                    results[label] = fut.result()
                except Exception as exc:
                    errors[label] = _error_code(exc)
                    logger.warning(f"survey history: {label} failed ({exc})")
        if errors and not results:
            return OperationResult.fail("survey history failed", errors=[next(iter(errors.values()))])

        seen = set()
        merged: List[dict] = []
        for items in results.values():
            for it in items:
                key = str(it.get("id") or "")
                if key and key in seen:
                    continue
                seen.add(key)
                if not is_noop(it):
                    merged.append(it)
        merged = sort_newest_first(merged)
        logger.info(f"survey history: {len(merged)} entries from {len(results)} sources"
                    f"{' partial' if errors else ''}")
        return OperationResult.ok({"items": merged, "partial": bool(errors)})
