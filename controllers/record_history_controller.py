# -*- coding: utf-8 -*-
"""Change history (audit trail) of a building, property unit, person or claim.

Backend: GET /api/v1/{Buildings|PropertyUnits|Persons|Claims}/{id}/history
(docs/AuditTrail_Desktop_Guide.md on the backend branch feature/audit-trail).

`load_page` is safe to run inside an ApiWorker: it only calls the API and
returns an OperationResult. On failure `errors[0]` is one of the ERR_* codes
so the panel can show the right message.
"""

from typing import Optional

from controllers.base_controller import BaseController, OperationResult
from services.api_client import get_api_client
from services.exceptions import ApiException, NetworkException
from services.record_history_format import KIND_PATH
from utils.logger import get_logger

logger = get_logger(__name__)

PAGE_SIZE = 50

ERR_FORBIDDEN = "forbidden"        # 403: the user may not see this record
ERR_NOT_FOUND = "not_found"        # 404 from the endpoint: no such record
ERR_UNSUPPORTED = "unsupported"    # 404 without a body: server has no history endpoint yet
ERR_BAD_RANGE = "bad_range"        # 400: fromDate later than toDate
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
            # A missing route (backend without the audit trail) answers 404
            # with no body; a missing record answers with an error body.
            return ERR_NOT_FOUND if exc.response_data else ERR_UNSUPPORTED
        if status == 400:
            return ERR_BAD_RANGE
    return ERR_UNKNOWN


class RecordHistoryController(BaseController):
    """Loads one page of a record's history."""

    def load_page(
        self,
        kind: str,
        record_id: str,
        page_number: int = 1,
        include_related: bool = True,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> OperationResult:
        path = KIND_PATH.get(kind)
        if not path or not record_id:
            return OperationResult.fail(f"Unsupported record: {kind}/{record_id}", errors=[ERR_UNKNOWN])
        try:
            api = get_api_client()
            data = api.get_record_history(
                path, record_id,
                page_number=page_number,
                page_size=PAGE_SIZE,
                include_related=include_related,
                from_date=from_date,
                to_date=to_date,
            )
        except Exception as exc:  # classified below, never shown raw
            code = _error_code(exc)
            logger.warning(f"record history {kind}/{record_id} page {page_number} failed: {code} ({exc})")
            return OperationResult.fail(str(exc), errors=[code], error=exc)

        if not isinstance(data, dict):
            return OperationResult.fail("Unexpected history response", errors=[ERR_UNKNOWN])
        items = data.get("items") or []
        logger.info(
            f"record history {kind}/{record_id} page {page_number}: "
            f"{len(items)} of {data.get('totalCount')} (related={include_related})"
        )
        return OperationResult.ok({
            "items": items,
            "page_number": data.get("pageNumber") or page_number,
            "total_pages": data.get("totalPages") or 1,
            "total_count": data.get("totalCount") or len(items),
        })
