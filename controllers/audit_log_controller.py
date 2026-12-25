# -*- coding: utf-8 -*-
"""System audit log (سجلات المراجعة), Administrator and Data Manager.

The same requests as the audit logs of the web dashboard, so both show the
same results:
    overview   GET /api/v1/audit?pageSize=10, /audit/security?pageSize=10,
               /audit/stats (today, top 1) and /audit/stats (7 days, top 5)
    activity   GET /api/v1/audit with the filters, paged
    security   GET /api/v1/audit/security with the filters, paged
    one entity GET /api/v1/audit/entity/{type}/{id}

Every loader is safe inside an ApiWorker. On failure `errors[0]` is one of
the ERR_* codes of the record history controller.
"""

from typing import Dict, Optional

from controllers.base_controller import BaseController, OperationResult
from controllers.record_history_controller import ERR_UNKNOWN, _error_code
from services.api_client import get_api_client
from services.audit_log_format import LOGIN, LOGIN_FAILED, day_start_utc
from utils.logger import get_logger

logger = get_logger(__name__)


def _paged(data) -> Dict:
    data = data or {}
    return {
        "items": data.get("items") or [],
        "total": int(data.get("totalCount") or 0),
        "pages": max(1, int(data.get("totalPages") or 1)),
    }


class AuditLogController(BaseController):

    def load_overview(self) -> OperationResult:
        """Figures and short lists of the overview; a part that fails stays empty
        (as the dashboard), only a failing activity list fails the whole."""
        api = get_api_client()
        try:
            recent = api.get_audit_logs({"pageSize": 10})
        except Exception as exc:
            logger.warning(f"audit overview failed: {exc}")
            return OperationResult(success=False, errors=[_error_code(exc)])

        def safe(call, *args, **kwargs):
            try:
                return call(*args, **kwargs)
            except Exception as exc:
                logger.warning(f"audit overview part failed: {exc}")
                return None

        security = safe(api.get_audit_security, {"pageSize": 10})
        today = safe(api.get_audit_stats, day_start_utc(0), None, 1)
        week = safe(api.get_audit_stats, day_start_utc(7), None, 5) or {}
        by_type = week.get("byActionType") or {}
        failed_logins = int(by_type.get(str(LOGIN_FAILED)) or 0)
        failed_all = int((week.get("byActionResult") or {}).get("Failed") or 0)
        return OperationResult(success=True, data={
            "recent": (recent or {}).get("items") or [],
            "recent_security": (security or {}).get("items") or [],
            "today_actions": int((today or {}).get("totalActions") or 0),
            "logins": int(by_type.get(str(LOGIN)) or 0),
            "failed_logins": failed_logins,
            "failed_actions": max(0, failed_all - failed_logins),
            "unique_users": int(week.get("uniqueUsers") or 0),
            "top_users": week.get("topUsers") or [],
            "by_action_type": by_type,
            "total_actions": int(week.get("totalActions") or 0),
        })

    def load_page(self, security: bool, query: Optional[Dict]) -> OperationResult:
        api = get_api_client()
        try:
            call = api.get_audit_security if security else api.get_audit_logs
            return OperationResult(success=True, data=_paged(call(query or {})))
        except Exception as exc:
            logger.warning(f"audit list failed: {exc}")
            return OperationResult(success=False, errors=[_error_code(exc)])

    def load_entity(self, entity_type: str, entity_id: str) -> OperationResult:
        try:
            items = get_api_client().get_entity_audit_log(entity_type, entity_id)
            return OperationResult(success=True, data={"items": items})
        except Exception as exc:
            logger.warning(f"entity audit log failed: {exc}")
            return OperationResult(success=False, errors=[_error_code(exc)])

    def load_package(self, package_id: str) -> OperationResult:
        """The import package a log line is about, for its current status."""
        try:
            return OperationResult(success=True, data=get_api_client().get_import_package(package_id) or {})
        except Exception as exc:
            return OperationResult(success=False, errors=[ERR_UNKNOWN])
