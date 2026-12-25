# -*- coding: utf-8 -*-
"""
    TRRCMS API Client - للاتصال بالـ Backend API
    ==================================================

    يوفر وصولاً كاملاً لجميع endpoints الخاصة بالخريطة والمباني.
"""

import base64
import hashlib
import json as _json
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import urllib3
import threading
import time
import uuid
from typing import Optional, Dict, List, Any
from dataclasses import dataclass
from datetime import datetime, timedelta,timezone
from utils.logger import get_logger
from services.exceptions import ApiException, NetworkException, PasswordChangeRequiredException

logger = get_logger(__name__)

# Keys whose values must never reach log files. Match is case-insensitive on
# the dict key only; values are not inspected, so a token stored under an
# unexpected key (e.g. ``Authorization`` header copied into a body field)
# may still leak — pair this with header-level redaction at the request site.
_SENSITIVE_LOG_KEYS = {
    "password", "currentpassword", "newpassword", "confirmpassword",
    "token", "accesstoken", "refreshtoken", "id_token", "idtoken",
    "authorization", "apikey", "api_key", "secret", "clientsecret",
}


def _redact_for_log(obj):
    """Return a copy of obj with sensitive keys masked, safe for logging.

    Walks dicts and lists recursively. The original object is untouched so
    callers can still pass it to the network layer. Values that are not the
    expected str/int/float/bool/None are stringified to avoid leaking
    repr() output of custom objects (which sometimes include credentials).
    """
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in _SENSITIVE_LOG_KEYS:
                out[k] = "***"
            else:
                out[k] = _redact_for_log(v)
        return out
    if isinstance(obj, list):
        return [_redact_for_log(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(_redact_for_log(x) for x in obj)
    return obj


# Service identifier used as the keyring "service name". All credentials
# scoped to this app live under this string so we can clear them at logout.
_KEYRING_SERVICE = "TRRCMS"
# Legacy unscoped key — read once for migration cleanup, never written to.
_LEGACY_KEYRING_REFRESH_KEY = "refresh_token"


def _resolve_base_url(base_url: Optional[str]) -> str:
    if base_url:
        return base_url.rstrip('/').lower()
    try:
        from app.config import get_api_base_url
        return get_api_base_url().rstrip('/').lower()
    except Exception:
        return ""


def _keyring_refresh_key(base_url: Optional[str] = None) -> str:
    """Scope the refresh_token entry per backend so an ngrok token never gets
    handed to Docker (or vice-versa). 12 hex chars of SHA-1 is short enough
    for keyring backends with key-length limits and collision-safe for the
    handful of URLs an app will ever talk to.
    """
    url = _resolve_base_url(base_url)
    digest = hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:12]
    return f"refresh_token::{digest}"


def _decode_jwt_claims_unsafe(token: Optional[str]) -> Dict[str, Any]:
    """Decode the JWT payload **without signature verification** — diagnostics
    only. Returns an empty dict on any failure. NEVER use for auth decisions.
    """
    if not token or token.count(".") < 2:
        return {}
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(padded.encode())
        claims = _json.loads(raw)
        return claims if isinstance(claims, dict) else {}
    except Exception:
        return {}
def _parse_utc_datetime(value: Any) -> Optional[datetime]:
    """Parse an API ISO-8601 timestamp and normalize it to UTC."""
    if not value:
        return None

    try:
        if isinstance(value, datetime):
            dt = value
        else:
            text = str(value).strip()

            if text.endswith("Z"):
                text = text[:-1] + "+00:00"

            dt = datetime.fromisoformat(text)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except (TypeError, ValueError):
        logger.warning("Could not parse token expiry timestamp")
        return None


def _resolve_access_token_expiry(
    token: Optional[str],
    explicit_expiry: Any = None,
    expires_in: Optional[int] = None,
    server_expires_in: Optional[int] = None,
) -> Optional[datetime]:
    """
    Resolve token expiry in order of reliability:

    1. accessTokenExpiresInSeconds returned by backend (a duration measured
       on the server, so it is right even when the PC clock is off)
    2. accessTokenExpiry returned by backend
    3. exp claim inside JWT
    4. legacy expiresIn value
    """

    if server_expires_in is not None:
        try:
            return datetime.now(timezone.utc) + timedelta(seconds=int(server_expires_in))
        except (TypeError, ValueError):
            pass

    expiry = _parse_utc_datetime(explicit_expiry)
    if expiry:
        return expiry

    claims = _decode_jwt_claims_unsafe(token)
    exp = claims.get("exp")

    if exp is not None:
        try:
            return datetime.fromtimestamp(float(exp), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass

    if expires_in is not None:
        try:
            return datetime.now(timezone.utc) + timedelta(
                seconds=int(expires_in)
            )
        except (TypeError, ValueError):
            pass

    return None


def _token_user_id(token: Optional[str]) -> Optional[str]:
    """User id carried by an access token (NameIdentifier claim), if any."""
    claims = _decode_jwt_claims_unsafe(token)
    for key in (
        "nameid",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier",
        "sub",
    ):
        if claims.get(key):
            return str(claims[key])
    return None


def _token_diag(token: Optional[str]) -> str:
    """Short diagnostic string for a token. Never logs the token body."""
    if not token:
        return "none"
    claims = _decode_jwt_claims_unsafe(token)
    digest = hashlib.sha1(token.encode(), usedforsecurity=False).hexdigest()[:8]
    sub = claims.get("sub") or claims.get("userId") or claims.get("nameid") or "?"
    iss = claims.get("iss") or "?"
    exp = claims.get("exp") or "?"
    return f"sub={sub} iss={iss} exp={exp} hash={digest}"


def _save_refresh_token(token: str, base_url: Optional[str] = None) -> bool:
    """Persist refresh_token in the OS credential store; never to plain disk.

    Returns True on success. On platforms without a keyring backend (some
    headless Linux setups, locked-down enterprise images) this returns False
    and the caller falls back to memory-only storage — the user simply has
    to log in again next launch.
    """
    if not token:
        return False
    try:
        import keyring
        keyring.set_password(_KEYRING_SERVICE, _keyring_refresh_key(base_url), token)
        return True
    except Exception as e:
        logger.warning(f"Could not persist refresh token to keyring: {e}")
        return False


def _load_refresh_token(base_url: Optional[str] = None) -> Optional[str]:
    """Load the previously saved refresh_token for this base_url, or None."""
    try:
        import keyring
        scoped = keyring.get_password(_KEYRING_SERVICE, _keyring_refresh_key(base_url))
        if scoped:
            return scoped
        # One-time migration: if the unscoped legacy key exists, drop it. It
        # cannot be safely attributed to any server, so we discard rather
        # than guess. User logs in once after upgrade.
        try:
            legacy = keyring.get_password(_KEYRING_SERVICE, _LEGACY_KEYRING_REFRESH_KEY)
            if legacy:
                try:
                    keyring.delete_password(_KEYRING_SERVICE, _LEGACY_KEYRING_REFRESH_KEY)
                    logger.info("[SRV-DIAG] dropped legacy unscoped keyring refresh_token entry")
                except Exception:
                    pass
        except Exception:
            pass
        return None
    except Exception as e:
        logger.debug(f"No keyring entry available: {e}")
        return None


def _clear_refresh_token(base_url: Optional[str] = None) -> None:
    """Remove the saved refresh_token for this base_url; called at logout."""
    try:
        import keyring
        try:
            keyring.delete_password(_KEYRING_SERVICE, _keyring_refresh_key(base_url))
        except Exception:
            pass
    except Exception:
        pass


@dataclass
class ApiConfig:
    """API connection configuration."""
    base_url: str = None  # Will be loaded from Config
    username: str = None  # Will be loaded from Config
    password: str = None  # Will be loaded from Config
    timeout: int = 30

    def __post_init__(self):
        """Load from Config if not provided."""
        # Load from Config (which reads from .env)
        if self.base_url is None or self.username is None or self.password is None:
            from app.config import Config

            if self.base_url is None:
                from app.config import get_api_base_url
                self.base_url = get_api_base_url()
            if self.username is None:
                self.username = Config.API_USERNAME
            if self.password is None:
                self.password = Config.API_PASSWORD
            if self.timeout == 30:  # if default
                self.timeout = Config.API_TIMEOUT


class TRRCMSApiClient:      
    """API client for TRRCMS Backend."""

    def __init__(self, config: ApiConfig):
        self.config = config
        self.base_url = config.base_url.rstrip('/')
        self._is_ngrok = "ngrok" in self.base_url.lower()
        self.access_token: Optional[str] = None
        # access_token stays in memory only (short-lived). refresh_token is
        # restored from the OS keyring so the user does not have to re-login
        # every time the desktop app starts; access_token will be re-issued
        # on first request via the existing _ensure_valid_token path.
        self.refresh_token: Optional[str] = _load_refresh_token(self.base_url)
        self.token_expires_at: Optional[datetime] = None
        self.refresh_token_expires_at: Optional[datetime] = None
        # Seconds before expiry to warn the user, as sent by the server
        self.session_warning_seconds: Optional[int] = None
        self._refresh_lock = threading.Lock()
        self._login_failures: int = 0
        self._login_cooldown_until: Optional[datetime] = None
        self._on_session_expired = None
        self._on_password_change_required = None
        self._on_network_error = None
        self._on_token_refreshed = None
        self._last_network_error_time: Optional[datetime] = None
        self._session_expired_flag = False
        self._neighborhoods_cache = None
        # In-flight request tracking (instrumentation): maps endpoint -> set
        # of req_ids currently executing. Used to detect concurrent duplicates.
        self._in_flight: Dict[str, set] = {}
        self._in_flight_lock = threading.Lock()
        # Single Session for all requests. urllib3 Retry covers stale
        # keep-alive sockets (RemoteDisconnected "without response" is in
        # the "other" bucket and safe to retry for any method since the
        # server never saw the request).
        self._session = requests.Session()
        _retry = Retry(
            total=2, connect=1, read=0, status=0, other=2,
            backoff_factor=0.5, allowed_methods=None, raise_on_status=False,
        )
        _adapter = HTTPAdapter(max_retries=_retry, pool_connections=10, pool_maxsize=10)
        self._session.mount("http://", _adapter)
        self._session.mount("https://", _adapter)
        # Suppress urllib3 InsecureRequestWarning only when we are intentionally
        # skipping verification for a local dev backend; never suppress globally.
        if not self._verify_ssl():
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        logger.info(
            f"API client initialized for {self.base_url} "
            f"(verify_ssl={self._verify_ssl()}, restored_session={bool(self.refresh_token)})"
        )
        logger.info(
            f"[SRV-DIAG] api_client __init__ singleton_id={id(self)} base_url={self.base_url} "
            f"keyring_rt_present={bool(self.refresh_token)} rt_hash="
            f"{hashlib.sha1(self.refresh_token.encode(), usedforsecurity=False).hexdigest()[:8] if self.refresh_token else 'none'}"
        )

    def _verify_ssl(self) -> bool:
        """Return verify flag for the configured base URL.

        Localhost may opt out via VERIFY_SSL=false; remote hosts always verify.
        """
        from app.config import should_verify_ssl
        return should_verify_ssl(self.base_url)

    def set_session_expired_callback(self, callback):
        """Set callback to invoke when the session expires (token refresh failed or 401)."""
        self._on_session_expired = callback
    def set_token_refreshed_callback(self, callback):
        """Set callback invoked after access/refresh tokens are rotated."""
        self._on_token_refreshed = callback

    def set_password_change_required_callback(self, callback):
        """Set callback to invoke when password change is required (403 PasswordChangeRequired)."""
        self._on_password_change_required = callback

    def set_network_error_callback(self, callback):
        """Set callback to invoke on network/server errors (debounced — at most once per 10s)."""
        self._on_network_error = callback

    def _fire_network_error(self, error_type: str):
        """Fire network error callback with debounce (10s cooldown between notifications)."""
        if not self._on_network_error:
            return
        now = datetime.now()
        if self._last_network_error_time and (now - self._last_network_error_time).total_seconds() < 10:
            return
        self._last_network_error_time = now
        self._on_network_error(error_type)

    def login(self, username: str, password: str) -> Dict[str, Any]:
        """Authenticate and obtain access token."""
        try:
            response = self._session.post(
                f"{self.base_url}/v1/Auth/login",
                json={"username": username, "password": password},
                headers=self._anon_headers(),
                timeout=(self._CONNECT_TIMEOUT, self._endpoint_timeout("POST", "/v1/Auth/login", 0)),
                verify=self._verify_ssl()
            )
            response.raise_for_status()

            data = response.json()
            self.access_token = data["accessToken"]
            self.refresh_token = data.get("refreshToken")
            if self.refresh_token:
                _save_refresh_token(self.refresh_token, self.base_url)

            self.token_expires_at = _resolve_access_token_expiry(
                self.access_token,
                explicit_expiry=data.get("accessTokenExpiry"),
                expires_in=data.get("expiresIn"),
            )

            self.refresh_token_expires_at = _parse_utc_datetime(
                data.get("refreshTokenExpiry")
            )

            self._login_failures = 0
            self._login_cooldown_until = None
            self._session_expired_flag = False
            logger.info(f"Logged in as {username}")
            logger.info(
                f"[SRV-DIAG] login OK singleton_id={id(self)} base_url={self.base_url} "
                f"access_token=({_token_diag(self.access_token)})"
            )
            return data

        except requests.exceptions.RequestException as e:
            logger.error(f"Login failed: {e}")
            raise

    def set_access_token(
        self,
        token: str,
        expires_in: Optional[int] = None,
        expires_at: Any = None,
        server_expires_in: Optional[int] = None,
    ):
        """Set an externally obtained access token using its real expiry."""

        same_token = token == self.access_token
        previous_expiry = self.token_expires_at if same_token else None

        self.access_token = token

        resolved_expiry = _resolve_access_token_expiry(
            token,
            explicit_expiry=expires_at,
            expires_in=expires_in,
            server_expires_in=server_expires_in,
        )

        if resolved_expiry:
            self.token_expires_at = resolved_expiry
        elif previous_expiry:
            # Do not destroy a known expiry just because another component
            # synchronized the same token without expiry metadata.
            self.token_expires_at = previous_expiry
        else:
            self.token_expires_at = None

        self._session_expired_flag = False

        logger.debug(
            "Access token updated externally (expires_at=%s)",
            self.token_expires_at.isoformat()
            if self.token_expires_at
            else "unknown",
        )

        logger.info(
            f"[SRV-DIAG] set_access_token singleton_id={id(self)} "
            f"base_url={self.base_url} "
            f"token=({_token_diag(token)})"
        )

    def refresh_access_token(self) -> Optional[bool]:
        """
        Refresh the access token.

        Returns:
            True  -> refresh succeeded
            False -> refresh token was rejected; session is no longer valid
            None  -> temporary network/server problem; do not logout the user
        """

        refresh_token_before = self.refresh_token

        if not refresh_token_before:
            logger.warning("No refresh token available")
            return False

        # Only one thread may rotate the refresh token at a time.
        with self._refresh_lock:

            # Another thread may already have refreshed while we were waiting.
            if self.refresh_token != refresh_token_before:
                if self.access_token:
                    logger.debug(
                        "Token refresh already completed by another request"
                    )
                    return True

                return False

            try:
                response = self._session.post(
                    f"{self.base_url}/v1/Auth/refresh",
                    json={"refreshToken": self.refresh_token},
                    headers=self._anon_headers(),
                    timeout=(
                        self._CONNECT_TIMEOUT,
                        self._endpoint_timeout(
                            "POST",
                            "/v1/Auth/refresh",
                            0
                        )
                    ),
                    verify=self._verify_ssl()
                )

                response.raise_for_status()

                self._apply_token_response(response.json())
                return True

            except requests.exceptions.HTTPError as e:
                status_code = (
                    e.response.status_code
                    if e.response is not None
                    else 0
                )

                # These mean the refresh credentials themselves are rejected.
                if status_code in (400, 401, 403):
                    logger.warning(
                        "Token refresh rejected by server (HTTP %s)",
                        status_code,
                    )
                    return False

                # 429 / 5xx / gateway errors etc. are NOT session expiry.
                logger.warning(
                    "Token refresh temporarily unavailable (HTTP %s)",
                    status_code,
                )

                self._fire_network_error("server")
                return None

            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout
            ) as e:
                logger.warning(
                    "Token refresh failed because of network error: %s",
                    e,
                )

                self._fire_network_error("network")
                return None

            except requests.exceptions.RequestException as e:
                logger.warning(
                    "Token refresh temporarily failed: %s",
                    e,
                )

                self._fire_network_error("network")
                return None

    def _apply_token_response(self, data: Dict[str, Any]) -> None:
        """Store the token pair returned by /Auth/refresh or change-password.

        Callers hold `_refresh_lock`. Refresh tokens are single-use, so the
        new one replaces the old in memory and in the keyring, and the UI is
        told through the token-refreshed callback.
        """
        new_access_token = data["accessToken"]
        new_refresh_token = (
            data.get("refreshToken")
            or self.refresh_token
        )

        if (
            new_refresh_token
            and new_refresh_token != self.refresh_token
        ):
            _save_refresh_token(
                new_refresh_token,
                self.base_url
            )

        self.access_token = new_access_token
        self.refresh_token = new_refresh_token

        self.token_expires_at = _resolve_access_token_expiry(
            self.access_token,
            explicit_expiry=data.get("accessTokenExpiry"),
            expires_in=data.get("expiresIn"),
            server_expires_in=data.get("accessTokenExpiresInSeconds"),
        )

        self.refresh_token_expires_at = _parse_utc_datetime(
            data.get("refreshTokenExpiry")
        )
        if data.get("sessionExpiryWarningSeconds"):
            self.session_warning_seconds = int(data["sessionExpiryWarningSeconds"])

        self._session_expired_flag = False

        logger.info(
            "Token refreshed successfully; expires_at=%s",
            self.token_expires_at.isoformat()
            if self.token_expires_at
            else "unknown",
        )
        if self._on_token_refreshed:
            try:
                self._on_token_refreshed(
                    self.access_token,
                    self.refresh_token,
                )
            except Exception as e:
                logger.warning(
                    "Token refreshed callback failed: %s",
                    e
                )

    def logout(self) -> Dict[str, Any]:
        """POST /v1/Auth/logout — invalidate refresh token server-side.

        Local teardown runs in a finally so that a network failure, 4xx, or
        5xx on the remote call still wipes in-memory tokens and the keyring
        entry. Without that, a logout that failed once could revive the
        previous session on the next launch.
        """
        body = {"refreshToken": self.refresh_token} if self.refresh_token else {}
        remote_ok = False
        result: Dict[str, Any] = {}
        try:
            result = self._request("POST", "/v1/Auth/logout", body) or {}
            remote_ok = True
        except Exception as e:
            logger.warning(f"Remote logout failed; proceeding with local teardown: {e}")
        finally:
            self.clear_tokens()
            logger.info(
                f"[SRV-DIAG] logout teardown remote_ok={remote_ok} "
                f"singleton_id={id(self)} base_url={self.base_url}"
            )
        return result

    def clear_tokens(self) -> None:
        """Forget the session locally (memory and keyring), without a request."""
        self.access_token = None
        self.refresh_token = None
        self.token_expires_at = None
        self.refresh_token_expires_at = None
        self.session_warning_seconds = None
        _clear_refresh_token(self.base_url)

    def get_session(self) -> Dict[str, Any]:
        """GET /v1/auth/session — timing of the current token (does not extend it).

        Used when the app comes back after a long absence (e.g. PC sleep) to
        re-sync the token expiry with the server.
        """
        result = self._request("GET", "/v1/auth/session") or {}
        if result.get("accessTokenExpiresInSeconds") is not None:
            self.token_expires_at = _resolve_access_token_expiry(
                self.access_token,
                server_expires_in=result["accessTokenExpiresInSeconds"],
            )
        if result.get("sessionExpiryWarningSeconds"):
            self.session_warning_seconds = int(result["sessionExpiryWarningSeconds"])
        return result

    def forgot_password(self, username: str, note: str = "") -> Dict[str, Any]:
        """POST /v1/auth/forgot-password (no token): ask an administrator to reset.

        The server always answers 202 with the same localized message, whether
        or not the user exists, and 429 after 3 requests per 10 minutes.
        Returns {"accepted": bool, "message": server message or ""}.
        """
        response = self._session.post(
            f"{self.base_url}/v1/auth/forgot-password",
            json={"username": username, "note": note},
            headers=self._anon_headers(),
            timeout=(self._CONNECT_TIMEOUT, self._endpoint_timeout("POST", "/v1/auth/forgot-password", 0)),
            verify=self._verify_ssl(),
        )
        try:
            data = response.json()
        except ValueError:
            data = None
        message = (data.get("message") or "") if isinstance(data, dict) else ""
        if response.status_code in (200, 202):
            return {"accepted": True, "message": message}
        if response.status_code == 429:
            return {"accepted": False, "message": message}
        response.raise_for_status()
        return {"accepted": False, "message": message}

    def get_security_settings(self) -> Dict[str, Any]:
        """Return the currently active backend security policy."""
        try:
            response = self._session.get(
                f"{self.base_url}/v1/security-settings/current",
                headers=self._anon_headers(),
                timeout=(
                    self._CONNECT_TIMEOUT,
                    self._endpoint_timeout(
                        "GET",
                        "/v1/security-settings/current",
                        0,
                    )
                ),
                verify=self._verify_ssl(),
            )

            response.raise_for_status()
            return response.json() or {}

        except Exception as e:
            logger.warning(
                "get_security_settings failed: %s",
                e,
            )
            raise


    def get_password_policy(self) -> Dict[str, Any]:
        """Backward-compatible alias used by PasswordPolicyService."""
        return self.get_security_settings()

    def change_password(self, current_password: str, new_password: str, user_id: str = None) -> Dict[str, Any]:
        """POST /v1/auth/change-password."""
        body = {
            "currentPassword": current_password,
            "newPassword": new_password,
            "confirmPassword": new_password,
        }
        if user_id:
            body["userId"] = user_id
        result = self._request("POST", "/v1/auth/change-password", body) or {}
        # A password change ends the user's other sessions; the response
        # carries a fresh token pair for this one, which must replace the
        # now-revoked tokens (older servers return no tokens).
        if result.get("accessToken"):
            with self._refresh_lock:
                self._apply_token_response(result)
        return result

    def lock_building(self, building_id: str, is_locked: bool) -> Dict[str, Any]:
        """PUT /v1/Buildings/{id}/lock — toggle building lock state."""
        return self._request("PUT", f"/v1/Buildings/{building_id}/lock", {"isLocked": is_locked}) or {}

    def _ensure_valid_token(self):
        """التأكد من صلاحية الـ Token قبل الطلب."""
        if not self.access_token:
            if not self._session_expired_flag:
                self._session_expired_flag = True
                logger.warning("Not authenticated — suppressing further warnings")
            raise RuntimeError("Not authenticated")

        if self.token_expires_at:
            time_until_expiry = (
                self.token_expires_at
                - datetime.now(timezone.utc)
            ).total_seconds()

            if time_until_expiry <= 60:
                logger.info(
                    "Token expires in %.0fs, refreshing...",
                    time_until_expiry
                )

                refresh_result = self.refresh_access_token()

                if refresh_result is None:
                    # Temporary network/server problem.
                    # Do not destroy the session.
                    logger.warning(
                        "Proactive token refresh temporarily failed; "
                        "keeping current session"
                    )

                elif refresh_result is False:
                    logger.warning(
                        "Token refresh rejected; session expired"
                    )

                    self.access_token = None
                    self.refresh_token = None
                    self.token_expires_at = None
                    self.refresh_token_expires_at = None

                    _clear_refresh_token(self.base_url)

                    self._session_expired_flag = True

                    if self._on_session_expired:
                        self._on_session_expired()

                    raise RuntimeError("Session expired")

    @staticmethod
    def _get_accept_language() -> str:
        """Get Accept-Language value from current app language."""
        from services.translation_manager import get_language
        return get_language()

    def _anon_headers(self) -> Dict[str, str]:
        """Headers for endpoints that don't require Authorization (login/refresh)."""
        h = {
            "Accept-Language": self._get_accept_language(),
            "User-Agent": "TRRCMS-Desktop/1.0",
        }
        if self._is_ngrok:
            h["ngrok-skip-browser-warning"] = "true"
        return h

    def _headers(self) -> Dict[str, str]:
        """الحصول على Headers مع Authorization."""
        self._ensure_valid_token()
        h = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Language": self._get_accept_language(),
            "User-Agent": "TRRCMS-Desktop/1.0",
        }
        if self._is_ngrok:
            h["ngrok-skip-browser-warning"] = "true"
        return h

    _MAX_RETRIES = 1
    # One value set serves both local and internet/cloud deployments: a generous
    # timeout is a safe superset — on a fast LAN the operation finishes well
    # before the limit so it is never reached, while a tight value fails over the
    # internet. What works against a remote server works against a local one.
    _CONNECT_TIMEOUT = 10
    _READ_TIMEOUT = 30
    _UPLOAD_READ_TIMEOUT = 60
    # urllib3 2.x sends the request body while the socket timeout is still the
    # connect timeout (read timeout is only applied right before reading the
    # response). So uploads write under the connect value, not _UPLOAD_READ_TIMEOUT.
    # A large package over a slow uplink needs more than _CONNECT_TIMEOUT to push.
    _UPLOAD_WRITE_TIMEOUT = 180
    # Large file downloads stream the body under the read timeout.
    _DOWNLOAD_READ_TIMEOUT = 120

    _UPLOAD_PATTERNS = (
        "/identification-document",
        "/upload",
        "/evidence",
    )

    def _is_upload_endpoint(self, endpoint: str) -> bool:
        return any(p in endpoint for p in self._UPLOAD_PATTERNS)

    def _endpoint_timeout(self, method: str, endpoint: str, override: int) -> int:
        if override and override > 0:
            return override
        if self._is_upload_endpoint(endpoint):
            return self._UPLOAD_READ_TIMEOUT
        return self._READ_TIMEOUT

    def _timeout(self, method: str, endpoint: str, read_override: int):
        """Return (connect, read) timeout tuple — separates handshake from read."""
        return (self._CONNECT_TIMEOUT, self._endpoint_timeout(method, endpoint, read_override))

    def _upload_timeout(self):
        """Multipart file upload: the first element governs writing the body.

        urllib3 2.x keeps the socket timeout at the connect value while the
        request body is sent, so a file upload must use _UPLOAD_WRITE_TIMEOUT
        (not _CONNECT_TIMEOUT) as the first element or large files fail to push.
        """
        return (self._UPLOAD_WRITE_TIMEOUT, self._UPLOAD_READ_TIMEOUT)

    def _download_timeout(self):
        """Large file download: extended read timeout for streaming the body."""
        return (self._CONNECT_TIMEOUT, self._DOWNLOAD_READ_TIMEOUT)

    def _request(
        self,
        method: str,
        endpoint: str,
        json_data: Optional[Dict] = None,
        params: Optional[Dict] = None,
        headers_override: Optional[Dict] = None,
        skip_accept_language: bool = False,
        disable_retry: bool = False,
        timeout_override: int = 0,
        disable_transport_retry: bool = False,
    ) -> Any:
        """Execute HTTP request with error handling and automatic retry."""
        url = f"{self.base_url}{endpoint}"

        import json as _json

        req_id = uuid.uuid4().hex[:8]
        tid = threading.get_ident()
        t_enter = time.monotonic()

        effective_timeout = self._endpoint_timeout(method, endpoint, timeout_override)
        max_retries = 0 if disable_retry else self._MAX_RETRIES

        logger.info(
            f"[REQ {req_id}] {method} {endpoint} | tid={tid} "
            f"| timeout=({self._CONNECT_TIMEOUT},{effective_timeout}) "
            f"| retries={max_retries} | ngrok={self._is_ngrok}"
        )
        logger.info(
            f"[SRV-DIAG] [REQ {req_id}] singleton_id={id(self)} base_url={self.base_url} "
            f"token=({_token_diag(self.access_token)})"
        )
        if params:
            logger.info(f"[REQ {req_id}] Params: {_redact_for_log(params)}")
        if json_data:
            try:
                logger.info(f"[REQ {req_id}] Body: {_json.dumps(_redact_for_log(json_data), indent=2, ensure_ascii=False, default=str)}")
            except Exception:
                logger.info(f"[REQ {req_id}] Body: {_redact_for_log(json_data)}")

        # Concurrent-duplicate detection: warn if another request to the
        # same endpoint is already in flight when this one starts.
        with self._in_flight_lock:
            bucket = self._in_flight.setdefault(endpoint, set())
            if bucket:
                logger.warning(
                    f"[REQ {req_id}] CONCURRENT! Same endpoint already in-flight: {sorted(bucket)} (this is suspicious)"
                )
            bucket.add(req_id)

        last_error = None
        attempt = 0
        # A 401 is retried at most once with a new token; that retry does not
        # use up the network retries (so it also happens with disable_retry).
        auth_retried = False
        try:
            while True:
                try:
                    token_used = self.access_token
                    headers = self._headers()
                    if skip_accept_language:
                        headers.pop("Accept-Language", None)
                    if headers_override:
                        headers.update(headers_override)
                    t_sent = time.monotonic()
                    logger.info(
                        f"[REQ {req_id}] sending (prep={int((t_sent-t_enter)*1000)}ms, attempt={attempt+1}/{max_retries+1})"
                    )
                    request_kwargs = dict(
                        method=method,
                        url=url,
                        json=json_data,
                        params=params,
                        headers=headers,
                        timeout=(self._CONNECT_TIMEOUT, effective_timeout),
                        verify=self._verify_ssl(),
                    )
                    if disable_transport_retry:
                        # Isolated default Session has no adapter-level retries.
                        # Never replay a non-idempotent assignment POST after
                        # an ambiguous connection failure.
                        with requests.Session() as single_attempt_session:
                            response = single_attempt_session.request(**request_kwargs)
                    else:
                        response = self._session.request(**request_kwargs)
                    t_recv = time.monotonic()
                    logger.info(
                        f"[REQ {req_id}] status={response.status_code} "
                        f"wire={int((t_recv-t_sent)*1000)}ms total={int((t_recv-t_enter)*1000)}ms"
                    )
                    response.raise_for_status()

                    result = None
                    if response.text:
                        result = response.json()

                    logger.info(f"[API RES] {response.status_code} {endpoint}")
                    if result:
                        try:
                            res_str = _json.dumps(_redact_for_log(result), indent=2, ensure_ascii=False, default=str)
                            if len(res_str) > 5000:
                                logger.info(f"[API RES] Body (truncated): {res_str[:5000]}...")
                            else:
                                logger.info(f"[API RES] Body: {res_str}")
                        except Exception:
                            logger.info(f"[API RES] Body: {_redact_for_log(result)}")

                    return result

                except requests.exceptions.HTTPError as e:
                    status_code = e.response.status_code if e.response is not None else 0
                    response_data = {}
                    try:
                        response_data = e.response.json() if e.response is not None else {}
                    except (ValueError, AttributeError):
                        pass
                    response_text = ''
                    try:
                        response_text = e.response.text[:500] if e.response is not None else ''
                    except Exception:
                        pass
                    api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
                    if response_data and response_data.get("detail"):
                        logger.debug(f"[API ERR] dev detail: {response_data['detail']}")
                    if status_code == 401:
                        if self._session_expired_flag or "/auth/change-password" in endpoint.lower():
                            raise ApiException(
                                message=api_msg, status_code=401, response_data=response_data,
                                endpoint=endpoint, method=method,
                            )
                        # The server says why: only an expired token (or no
                        # reason, from older servers) is worth a refresh; a
                        # revoked, invalid or missing session goes to login.
                        session_ended = str(response_data.get("errorCode") or "") in (
                            "SESSION_REVOKED", "TOKEN_INVALID", "AUTHENTICATION_REQUIRED",
                        )
                        # Only handle if the token hasn't changed since this request started.
                        if self.access_token and self.access_token == token_used:
                            if self.refresh_token and not session_ended and not auth_retried:
                                refresh_result = self.refresh_access_token()

                                if refresh_result is True:
                                    auth_retried = True
                                    continue

                                if refresh_result is None:
                                    # The session itself was not rejected.
                                    # Refresh could not complete because of a temporary
                                    # network/server problem.
                                    logger.warning(
                                        f"[REQ {req_id}] 401 {method} {endpoint} — "
                                        "refresh temporarily unavailable"
                                    )

                                    raise NetworkException(
                                        message="Session refresh temporarily unavailable",
                                        original_error=e,
                                    )

                            # At this point either:
                            #   1. no refresh token exists, or
                            #   2. refresh_access_token() returned False because the
                            #      refresh credentials were rejected.
                            #
                            # The authenticated session can no longer continue.
                            logger.warning(
                                f"[REQ {req_id}] 401 {method} {endpoint} — session expired"
                            )

                            self.access_token = None
                            self.refresh_token = None
                            self.token_expires_at = None
                            self.refresh_token_expires_at = None

                            _clear_refresh_token(self.base_url)

                            self._session_expired_flag = True

                            if self._on_session_expired:
                                self._on_session_expired()

                        elif (
                            self.access_token and not auth_retried
                            and _token_user_id(token_used) is not None
                            and _token_user_id(token_used) == _token_user_id(self.access_token)
                        ):
                            # Another request rotated this user's token
                            # meanwhile (never retry as a different user)
                            logger.info(
                                f"[REQ {req_id}] 401 on {endpoint} — "
                                "token changed meanwhile, retrying with the new one"
                            )
                            auth_retried = True
                            continue
                        elif self.access_token != token_used:
                            logger.info(
                                f"[REQ {req_id}] 401 on {endpoint} ignored — "
                                "token changed by new session"
                            )
                    if status_code == 403:
                        error_code = str(response_data.get("code", "") or response_data.get("errorCode", "") or response_data.get("error", ""))
                        if "PasswordChangeRequired" in error_code or "PasswordChangeRequired" in str(response_data):
                            logger.warning(f"[REQ {req_id}] 403 PasswordChangeRequired on {endpoint}")
                            if self._on_password_change_required:
                                self._on_password_change_required()
                            raise PasswordChangeRequiredException(
                                message=f"Password change required on {endpoint}",
                                response_data=response_data
                            )
                    log_fn = logger.warning if status_code in (401, 403, 404) else logger.error
                    log_fn(f"[REQ {req_id}] ERR {status_code} {method} {endpoint} | Response: {response_data or response_text}")
                    if status_code >= 500:
                        self._fire_network_error("server")
                    raise ApiException(
                        message=api_msg,
                        status_code=status_code,
                        response_data=response_data,
                        endpoint=endpoint,
                        method=method,
                        localized_response=not skip_accept_language,
                    )
                except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                    last_error = e
                    elapsed = int((time.monotonic() - t_sent) * 1000)
                    logger.error(
                        f"[REQ {req_id}] NETWORK-ERR after {elapsed}ms (attempt {attempt+1}/{max_retries+1}): "
                        f"{type(e).__name__}: {e}"
                    )
                    if attempt < max_retries:
                        wait = attempt + 1
                        logger.warning(
                            f"[REQ {req_id}] retrying in {wait}s: {endpoint}"
                        )
                        time.sleep(wait)
                        attempt += 1
                        continue
                    self._fire_network_error("network")
                    raise NetworkException(
                        message=str(e),
                        original_error=e
                    )
                except requests.exceptions.RequestException as e:
                    elapsed = int((time.monotonic() - t_sent) * 1000) if 't_sent' in dir() else 0
                    logger.error(f"[REQ {req_id}] REQ-FAIL after {elapsed}ms: {endpoint} - {e}")
                    self._fire_network_error("network")
                    raise NetworkException(
                        message=str(e),
                        original_error=e
                    )
        finally:
            with self._in_flight_lock:
                bucket = self._in_flight.get(endpoint)
                if bucket is not None:
                    bucket.discard(req_id)
                    if not bucket:
                        self._in_flight.pop(endpoint, None)
            logger.info(
                f"[REQ {req_id}] done | total={int((time.monotonic()-t_enter)*1000)}ms"
            )

    def get_buildings_for_map(
        self,
        north_east_lat: float,
        north_east_lng: float,
        south_west_lat: float,
        south_west_lng: float,
        status: Optional[str] = None,
        include_geometry: bool = True,
        max_results: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Get buildings within bounding box for map display."""
        payload = {
            "northEastLat": north_east_lat,
            "northEastLng": north_east_lng,
            "southWestLat": south_west_lat,
            "southWestLng": south_west_lng
        }

        if status:
            payload["status"] = status
        if not include_geometry:
            payload["includeGeometry"] = False
        if max_results:
            payload["maxResults"] = max_results

        logger.debug(f"Fetching buildings for map: bbox={payload}")
        result = self._request(
            "POST", "/v2/buildings/map",
            json_data=payload,
            skip_accept_language=True,
        )
        buildings = result.get("items", []) if isinstance(result, dict) else result
        logger.info(f"Fetched {len(buildings)} buildings from API")

        return buildings

    def get_building_map_grid(
        self,
        north_east_lat: float,
        north_east_lng: float,
        south_west_lat: float,
        south_west_lng: float,
        cell_size_degrees: float
    ) -> List[Dict[str, Any]]:
        """Get building counts per grid cell for low-zoom map display."""
        result = self._request(
            "POST", "/v2/buildings/map/grid",
            json_data={
                "northEastLat": north_east_lat,
                "northEastLng": north_east_lng,
                "southWestLat": south_west_lat,
                "southWestLng": south_west_lng,
                "cellSizeDegrees": cell_size_degrees,
            },
            skip_accept_language=True,
        )
        return result.get("items", []) if isinstance(result, dict) else result

    def get_landmarks_for_map(
        self,
        north_east_lat: float,
        north_east_lng: float,
        south_west_lat: float,
        south_west_lng: float,
        landmark_type: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Fetch landmarks within bounding box for map display."""
        params = {
            "southWestLat": south_west_lat,
            "southWestLng": south_west_lng,
            "northEastLat": north_east_lat,
            "northEastLng": north_east_lng
        }
        if landmark_type is not None:
            params["type"] = landmark_type

        try:
            result = self._request(
                "GET", "/v2/landmarks/map",
                params=params,
                skip_accept_language=True,
            )
            landmarks = result.get("items", []) if isinstance(result, dict) else result
            logger.info(f"Fetched {len(landmarks)} landmarks for map")
            return landmarks
        except Exception as e:
            logger.error(f"Failed to fetch landmarks for map: {e}", exc_info=True)
            return []

    def search_landmarks(
        self,
        query: str,
        landmark_type: Optional[int] = None,
        max_results: int = 20
    ) -> List[Dict[str, Any]]:
        """
        Search landmarks by name/description.

        Args:
            query: Search text
            landmark_type: Optional type filter (int)
            max_results: Max results to return

        Returns:
            List of LandmarkDto
        """
        params = {"query": query, "maxResults": max_results}
        if landmark_type is not None:
            params["type"] = landmark_type

        try:
            result = self._request("GET", "/v2/landmarks/search", params=params)
            return result.get("items", []) if isinstance(result, dict) else result
        except Exception as e:
            logger.warning(f"Failed to search landmarks: {e}")
            return []

    def get_landmark_types(self) -> List[Dict[str, Any]]:
        """Fetch all landmark types with their SVG icons."""
        try:
            result = self._request("GET", "/v1/landmarks/types")
            items = result.get("items", []) if isinstance(result, dict) else result
            logger.info(f"Fetched {len(items)} landmark types")
            return items
        except Exception as e:
            logger.warning(f"Failed to fetch landmark types: {e}")
            return []

    def get_streets_for_map(
        self,
        north_east_lat: float,
        north_east_lng: float,
        south_west_lat: float,
        south_west_lng: float
    ) -> List[Dict[str, Any]]:
        """
        Fetch streets within bounding box for map display.

        Args:
            north_east_lat: NE corner latitude
            north_east_lng: NE corner longitude
            south_west_lat: SW corner latitude
            south_west_lng: SW corner longitude

        Returns:
            List of StreetMapDto with geometryWkt
        """
        params = {
            "southWestLat": south_west_lat,
            "southWestLng": south_west_lng,
            "northEastLat": north_east_lat,
            "northEastLng": north_east_lng
        }

        try:
            result = self._request(
                "GET", "/v2/streets/map",
                params=params,
                skip_accept_language=True,
            )
            streets = result.get("items", []) if isinstance(result, dict) else result
            logger.info(f"Fetched {len(streets)} streets for map")
            return streets
        except Exception as e:
            logger.error(f"Failed to fetch streets for map: {e}", exc_info=True)
            return []

    def get_buildings_in_polygon(
        self,
        polygon_wkt: str,
        status: Optional[str] = None,
        building_type: Optional[int] = None,
        damage_level: Optional[int] = None,
        page: int = 1,
        page_size: int = 100
    ) -> List[Dict[str, Any]]:
        """Get buildings within a polygon area."""
        payload = {
            "polygonWkt": polygon_wkt,
            "page": page,
            "pageSize": page_size
        }

        if status:
            payload["status"] = status
        if building_type is not None:
            payload["buildingType"] = building_type
        if damage_level is not None:
            payload["damageLevel"] = damage_level

        logger.debug(f"Fetching buildings in polygon: page={page}, pageSize={page_size}")
        response = self._request(
            "POST", "/v1/Buildings/polygon",
            json_data=payload,
            skip_accept_language=True,
        )

        buildings = response.get("buildings", [])
        total_count = response.get("totalCount", 0)
        logger.info(f"Fetched {len(buildings)} buildings in polygon (totalCount={total_count})")

        return buildings

    def search_buildings_for_assignment(
        self,
        polygon_wkt: str,
        has_active_assignment: Optional[bool] = None,
        survey_status: Optional[str] = None,
        governorate_code: Optional[str] = None,
        subdistrict_code: Optional[str] = None,
        governorate_pcode: Optional[str] = None,
        subdistrict_pcode: Optional[str] = None,
        page: int = 1,
        page_size: int = 100
    ) -> Dict[str, Any]:

        # Parse WKT to coordinates array [[lng, lat], ...]
        # WKT format: "POLYGON((lon1 lat1, lon2 lat2, ...))"
        try:
            # Extract coordinates from WKT
            coords_str = polygon_wkt.replace("POLYGON((", "").replace("))", "")
            coord_pairs = coords_str.split(", ")
            coordinates = []
            for pair in coord_pairs:
                lon, lat = pair.split(" ")
                coordinates.append([float(lon), float(lat)])

            logger.debug(f"Parsed {len(coordinates)} coordinates from WKT")
        except Exception as e:
            logger.error(f"Failed to parse polygon WKT: {e}")
            raise ValueError(f"Invalid polygon WKT format: {polygon_wkt}")

        payload: Dict[str, Any] = {
            "coordinates": coordinates,
            "page": page,
            "pageSize": page_size,
        }
        if governorate_pcode:
            payload["governoratePCode"] = governorate_pcode
        elif governorate_code:
            payload["governorateCode"] = governorate_code

        # Add optional filters
        if has_active_assignment is not None:
            payload["hasActiveAssignment"] = has_active_assignment

        if survey_status:
            payload["surveyStatus"] = survey_status

        if subdistrict_pcode:
            payload["subDistrictPCode"] = subdistrict_pcode
        elif subdistrict_code:
            payload["subdistrictCode"] = subdistrict_code

        logger.debug(
            f"Searching buildings for assignment: gov={governorate_pcode or governorate_code}, "
            f"page={page}, pageSize={page_size}, hasActiveAssignment={has_active_assignment}"
        )
        response = self._request(
            "POST", "/v1/BuildingAssignments/buildings/search",
            json_data=payload,
            skip_accept_language=True,
        )

        # API returns paginated response
        items = response.get("items", [])
        total_count = response.get("totalCount", 0)

        logger.info(f"Found {len(items)} buildings for assignment (total: {total_count}) using BuildingAssignments API")

        return response

    def get_buildings_for_assignment(
        self,
        governorate_code=None,
        district_code=None,
        sub_district_code=None,
        community_code=None,
        neighborhood_code=None,
        governorate_pcode=None,
        district_pcode=None,
        sub_district_pcode=None,
        community_pcode=None,
        neighborhood_pcode=None,
        building_code=None,
        building_type=None,
        building_status=None,
        survey_status=None,
        has_active_assignment=None,
        latitude=None,
        longitude=None,
        radius_meters=None,
        polygon_wkt=None,
        page=1,
        page_size=100,
        sort_by=None,
        sort_descending=None
    ) -> Dict[str, Any]:
        """
        GET /api/v1/BuildingAssignments/buildings — all Swagger parameters.
        Accepts raw codes or OCHA pCodes; pCodes take precedence per level when both are given.
        """
        params = {"page": page, "pageSize": page_size}

        if governorate_pcode:
            params["governoratePCode"] = governorate_pcode
        elif governorate_code:
            params["governorateCode"] = governorate_code
        if district_pcode:
            params["districtPCode"] = district_pcode
        elif district_code:
            params["districtCode"] = district_code
        if sub_district_pcode:
            params["subDistrictPCode"] = sub_district_pcode
        elif sub_district_code:
            params["subDistrictCode"] = sub_district_code
        if community_pcode:
            params["communityPCode"] = community_pcode
        elif community_code:
            params["communityCode"] = community_code
        if neighborhood_pcode:
            params["neighborhoodPCode"] = neighborhood_pcode
        elif neighborhood_code:
            params["neighborhoodCode"] = neighborhood_code
        if building_code:
            params["buildingCode"] = building_code
        if building_type is not None:
            params["buildingType"] = building_type
        if building_status is not None:
            params["buildingStatus"] = building_status
        if survey_status is not None:
            params["surveyStatus"] = survey_status
        if has_active_assignment is not None:
            params["hasActiveAssignment"] = str(has_active_assignment).lower()
        if latitude is not None:
            params["latitude"] = latitude
        if longitude is not None:
            params["longitude"] = longitude
        if radius_meters is not None:
            params["radiusMeters"] = radius_meters
        if polygon_wkt:
            params["polygonWkt"] = polygon_wkt
        if sort_by:
            params["sortBy"] = sort_by
        if sort_descending is not None:
            params["sortDescending"] = str(sort_descending).lower()

        logger.debug(f"Fetching buildings for assignment with filters: {params}")
        response = self._request("GET", "/v1/BuildingAssignments/buildings", params=params)

        items = response.get("items", [])
        total_count = response.get("totalCount", 0)
        logger.info(f"Found {len(items)} buildings for assignment (total: {total_count})")

        return response

    @staticmethod
    def _safe_coord(v) -> float:
        """Ensure coordinate uses ASCII decimal point regardless of system locale."""
        if isinstance(v, str):
            v = v.replace('\u066b', '.').replace(',', '.')
        return float(v)

    def search_buildings_in_bbox(
        self,
        north_east_lat: float,
        north_east_lng: float,
        south_west_lat: float,
        south_west_lng: float,
        page: int = 1,
        page_size: int = 500
    ) -> Dict[str, Any]:
        """Search buildings in bounding box via BuildingAssignments API (live hasActiveAssignment)."""
        ne_lat = self._safe_coord(north_east_lat)
        ne_lng = self._safe_coord(north_east_lng)
        sw_lat = self._safe_coord(south_west_lat)
        sw_lng = self._safe_coord(south_west_lng)
        coordinates = [
            [sw_lng, sw_lat],
            [ne_lng, sw_lat],
            [ne_lng, ne_lat],
            [sw_lng, ne_lat],
            [sw_lng, sw_lat],
        ]
        payload = {"coordinates": coordinates, "page": page, "pageSize": page_size}
        return self._request(
            "POST", "/v1/BuildingAssignments/buildings/search",
            json_data=payload,
            skip_accept_language=True,
        )

    def get_building_by_id(self, building_id: str) -> Dict[str, Any]:
        """Get building details by ID."""
        return self._request("GET", f"/v1/Buildings/{building_id}")

    def update_building_geometry(
        self,
        building_id: str,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        building_geometry_wkt: Optional[str] = None
    ) -> Dict[str, Any]:
        """Update building location (point or polygon)."""
        payload = {}

        if latitude is not None:
            payload["latitude"] = latitude
        if longitude is not None:
            payload["longitude"] = longitude
        if building_geometry_wkt is not None:
            payload["geometryWkt"] = building_geometry_wkt

        if not payload:
            raise ValueError("At least one geometry field must be provided")

        logger.info(f"Updating geometry for building {building_id}")
        result = self._request(
            "PUT",
            f"/v1/Buildings/{building_id}/geometry",
            json_data=payload
        )
        logger.info(f"Geometry updated for building {building_id}")

        return result

    def search_buildings(
        self,
        building_id: Optional[str] = None,
        neighborhood_code: Optional[str] = None,
        building_status: Optional[str] = None,
        page: int = 1,
        page_size: int = 50
    ) -> Dict[str, Any]:
        """Search buildings with multiple criteria."""
        payload = {
            "page": page,
            "pageSize": min(page_size, 100)
        }

        if building_id:
            payload["buildingId"] = building_id
        if neighborhood_code:
            payload["neighborhoodCode"] = neighborhood_code
        if building_status:
            payload["buildingStatus"] = building_status

        return self._request("POST", "/v1/Buildings/search", json_data=payload)

    def create_building(self, building_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new building."""
        api_data = self._convert_building_to_api_format(building_data)
        logger.info(f"Creating building: {api_data.get('buildingId', 'N/A')}")
        result = self._request("POST", "/v1/Buildings", json_data=api_data)
        logger.info(f"Created building: {result.get('buildingId')}")
        return result

    def update_building(self, building_id: str, building_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update an existing building."""
        result = None

        # Update general building data
        update_data = self._build_update_command(building_data)
        if update_data:
            try:
                logger.info(f"Updating building data: {building_id}")
                logger.info(f"  Payload: {update_data}")
                result = self._request("PUT", f"/v1/Buildings/{building_id}", json_data=update_data)
                logger.info(f"Building data updated")
            except Exception as e:
                logger.warning(f"Building data update failed: {e}")

        # Update geometry separately
        geo_wkt = building_data.get('geo_location') or building_data.get('buildingGeometryWkt')
        lat = building_data.get('latitude')
        lng = building_data.get('longitude')

        if geo_wkt or (lat is not None and lng is not None):
            try:
                logger.info(f"Updating geometry: lat={lat}, lng={lng}, wkt={'YES' if geo_wkt else 'NO'}")
                result = self.update_building_geometry(
                    building_id=building_id,
                    latitude=lat,
                    longitude=lng,
                    building_geometry_wkt=geo_wkt
                )
                logger.info(f"Geometry updated")
            except Exception as e:
                logger.warning(f"Geometry update failed: {e}")

        if result is None:
            raise Exception(f"Both update steps failed for building {building_id}")

        return result

    def _build_update_command(self, building_data: Dict[str, Any]) -> Dict[str, Any]:
        """Build UpdateBuildingCommand payload matching API schema."""
        def get_value(snake_key: str, camel_key: str, default=None):
            return building_data.get(snake_key) or building_data.get(camel_key) or default

        api_data = {
            "buildingType": get_value('building_type', 'buildingType'),
            "buildingStatus": get_value('building_status', 'buildingStatus'),
            "numberOfPropertyUnits": get_value('number_of_units', 'numberOfPropertyUnits'),
            "numberOfUnits": get_value('number_of_units', 'numberOfUnits'),
            "numberOfApartments": get_value('number_of_apartments', 'numberOfApartments'),
            "numberOfShops": get_value('number_of_shops', 'numberOfShops'),
            "numberOfFloors": get_value('number_of_floors', 'numberOfFloors'),
            "latitude": get_value('latitude', 'latitude'),
            "longitude": get_value('longitude', 'longitude'),
            "locationDescription": get_value('location_description', 'locationDescription', ''),
            "generalDescription": get_value('general_description', 'generalDescription', ''),
            "notes": get_value('notes', 'notes', ''),
        }
        return {k: v for k, v in api_data.items() if v is not None}

    def _convert_building_to_api_format(self, building_data: Dict[str, Any]) -> Dict[str, Any]:
        """Convert building data to API format (camelCase) - used for CREATE."""
        def get_value(snake_key: str, camel_key: str, default=None):
            return building_data.get(snake_key) or building_data.get(camel_key) or default

        api_data = {
            "buildingId": get_value('building_id', 'buildingId', ''),
            "governorateCode": get_value('governorate_code', 'governorateCode', ''),
            "governorateName": get_value('governorate_name', 'governorateName', ''),
            "governorateNameAr": get_value('governorate_name_ar', 'governorateNameAr', ''),
            "districtCode": get_value('district_code', 'districtCode', ''),
            "districtName": get_value('district_name', 'districtName', ''),
            "districtNameAr": get_value('district_name_ar', 'districtNameAr', ''),
            "subDistrictCode": get_value('subdistrict_code', 'subDistrictCode', ''),
            "subDistrictName": get_value('subdistrict_name', 'subDistrictName', ''),
            "subDistrictNameAr": get_value('subdistrict_name_ar', 'subDistrictNameAr', ''),
            "communityCode": get_value('community_code', 'communityCode', ''),
            "communityName": get_value('community_name', 'communityName', ''),
            "communityNameAr": get_value('community_name_ar', 'communityNameAr', ''),
            "neighborhoodCode": get_value('neighborhood_code', 'neighborhoodCode', ''),
            "neighborhoodName": get_value('neighborhood_name', 'neighborhoodName', ''),
            "neighborhoodNameAr": get_value('neighborhood_name_ar', 'neighborhoodNameAr', ''),
            # OCHA P-Codes (preferred — server resolves either raw or pCode)
            "governoratePCode":  get_value('governorate_pcode', 'governoratePCode'),
            "districtPCode":     get_value('district_pcode', 'districtPCode'),
            "subDistrictPCode":  get_value('subdistrict_pcode', 'subDistrictPCode'),
            "communityPCode":    get_value('community_pcode', 'communityPCode'),
            "neighborhoodPCode": get_value('neighborhood_pcode', 'neighborhoodPCode'),
            "buildingNumber": get_value('building_number', 'buildingNumber', ''),
            "buildingType": get_value('building_type', 'buildingType'),
            "buildingStatus": get_value('building_status', 'buildingStatus'),
            "numberOfFloors": get_value('number_of_floors', 'numberOfFloors'),
            "numberOfApartments": get_value('number_of_apartments', 'numberOfApartments'),
            "numberOfShops": get_value('number_of_shops', 'numberOfShops'),
            "numberOfUnits": get_value('number_of_units', 'numberOfUnits'),
            "latitude": get_value('latitude', 'latitude'),
            "longitude": get_value('longitude', 'longitude'),
            "buildingGeometryWkt": get_value('geo_location', 'buildingGeometryWkt'),
            "generalDescription": get_value('general_description', 'generalDescription', ''),
            "locationDescription": get_value('location_description', 'locationDescription', ''),
            "notes": get_value('notes', 'notes', '')
        }
        # Remove None values
        return {k: v for k, v in api_data.items() if v is not None}

    def delete_building(self, building_id: str) -> bool:
        """Delete a building."""
        logger.info(f"Deleting building: {building_id}")
        self._request("DELETE", f"/v1/Buildings/{building_id}")
        logger.info(f"Building deleted: {building_id}")
        return True

    def get_property_units_by_building(self, building_id: str) -> List[Dict[str, Any]]:
        """Get property units for a building."""
        return self._request("GET", f"/v1/PropertyUnits/building/{building_id}")

    def get_building_documents(self, building_id: str) -> List[Dict[str, Any]]:
        """Get documents attached to a building."""
        try:
            return self._request("GET", f"/v1/building-documents/by-building/{building_id}") or []
        except Exception as e:
            logger.warning(f"Failed to fetch building documents for {building_id}: {e}")
            return []

    def get_building_document(self, document_id: str) -> Optional[Dict[str, Any]]:
        """Get a single building document's metadata by its id.

        Endpoint: GET /v1/building-documents/{id}. Returns the dto or None.
        """
        if not document_id:
            return None
        try:
            return self._request("GET", f"/v1/building-documents/{document_id}")
        except Exception as e:
            logger.warning(f"Failed to fetch building document {document_id}: {e}")
            return None

    def download_building_document(
        self, document_id: str, save_path: str, response_info: Optional[Dict[str, str]] = None
    ) -> bool:
        """Download a building document binary to save_path.

        ``response_info`` receives the server's name for the file as "file_name".

        Endpoint: GET /v1/building-documents/{id}/download
        Returns True on success, False on failure (including 404 when the file
        is missing on the server, e.g. metadata-only imports).
        """
        import os as _os
        from utils.helpers import file_name_from_disposition
        if not document_id:
            raise ValueError("document_id is required")
        endpoint = f"/v1/building-documents/{document_id}/download"
        url = f"{self.base_url}{endpoint}"
        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "*/*",
        }
        logger.info(f"[BLDG-DOCS DOWNLOAD] GET {url}")
        try:
            with self._session.get(
                url, headers=headers, stream=True,
                timeout=self._download_timeout(), verify=self._verify_ssl(),
            ) as resp:
                if resp.status_code >= 400:
                    body_preview = ""
                    try:
                        body_preview = resp.text[:1000]
                    except Exception:
                        pass
                    logger.warning(
                        f"[BLDG-DOCS DOWNLOAD] HTTP {resp.status_code} "
                        f"headers={dict(resp.headers)!r} body={body_preview!r}"
                    )
                resp.raise_for_status()
                parent = _os.path.dirname(save_path)
                if parent:
                    _os.makedirs(parent, exist_ok=True)
                if response_info is not None:
                    response_info["file_name"] = file_name_from_disposition(
                        resp.headers.get("Content-Disposition", ""))
                with open(save_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
            return _os.path.exists(save_path) and _os.path.getsize(save_path) > 0
        except Exception as e:
            logger.warning(f"Building document download failed (doc={document_id}): {e}")
            return False

    def health_check(self) -> bool:
        """Check API connectivity."""
        try:
            # Try to get current user info as health check
            self._request("GET", "/v1/Auth/me")
            logger.info("API health check passed")
            return True
        except Exception as e:
            logger.error(f"API health check failed: {e}")
            return False

    def get_current_user(self) -> Dict[str, Any]:
        """الحصول على معلومات المستخدم الحالي."""
        return self._request("GET", "/v1/Auth/me")

    def create_assignment(
        self,
        buildings: List[Dict[str, Any]],
        field_collector_id: str,
        assignment_notes: Optional[str] = None,
        priority: Optional[str] = None,
        target_completion_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """Create building assignments for a field researcher."""
        payload = {
            "fieldCollectorId": field_collector_id,
            "buildings": buildings,
        }
        if assignment_notes:
            payload["assignmentNotes"] = assignment_notes
        if priority:
            payload["priority"] = priority
        if target_completion_date:
            payload["targetCompletionDate"] = target_completion_date

        logger.info(f"Creating assignment for {len(buildings)} buildings → researcher: {field_collector_id}")
        return self._request(
            "POST", "/v1/BuildingAssignments/assign", json_data=payload,
            disable_retry=True, disable_transport_retry=True,
            timeout_override=120,
        )

    def get_all_assignments(
        self,
        page: int = 1,
        page_size: int = 100,
        field_collector_id: Optional[str] = None,
        transfer_status: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Get one page of building assignments, newest first (the server caps page_size at 100)."""
        params = {"pageNumber": page, "pageSize": page_size}
        if field_collector_id:
            params["fieldCollectorId"] = field_collector_id
        if transfer_status is not None:
            params["transferStatus"] = transfer_status
        return self._request("GET", "/v1/BuildingAssignments", params=params)

    def get_assignment(self, assignment_id: str) -> Dict[str, Any]:
        """Get assignment details by ID."""
        return self._request("GET", f"/v1/BuildingAssignments/{assignment_id}")

    def get_pending_assignments(
        self,
        researcher_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 50
    ) -> Dict[str, Any]:
        """Get pending assignments ready for transfer."""
        params = {
            "page": page,
            "pageSize": page_size
        }
        if researcher_id:
            params["researcherId"] = researcher_id

        return self._request("GET", "/v1/BuildingAssignments/pending", params=params)

    def update_assignment_transfer_status(
        self,
        assignment_id: str,
        transfer_status: str,
        device_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Update assignment transfer status."""
        payload = {
            "transferStatus": transfer_status,
            "deviceId": device_id
        }

        logger.info(f"Updating assignment {assignment_id} transfer status → {transfer_status}")
        return self._request(
            "POST",
            f"/v1/BuildingAssignments/{assignment_id}/transfer-status",
            json_data=payload
        )

    def unassign_building(
        self,
        assignment_id: str,
        cancellation_reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Unassign a field assignment."""
        if not assignment_id:
            raise ValueError("assignment_id is required")
        payload = {}
        if cancellation_reason:
            payload["cancellationReason"] = cancellation_reason
        result = self._request(
            "POST", f"/v1/BuildingAssignments/{assignment_id}/unassign",
            json_data=payload if payload else None
        )
        logger.info(f"Assignment {assignment_id} unassigned")
        return result

    def reset_assignment_to_pending(
        self,
        assignment_id: str,
        reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Force an assignment back to Pending regardless of its current status."""
        if not assignment_id:
            raise ValueError("assignment_id is required")
        # Backend requires a non-empty body; always send the reason field.
        payload = {"reason": reason or ""}
        result = self._request(
            "POST",
            f"/v1/BuildingAssignments/{assignment_id}/reset-to-pending",
            json_data=payload,
        )
        logger.info(
            "Assignment %s reset to Pending (previous=%s)",
            assignment_id,
            result.get("previousStatus") if isinstance(result, dict) else None,
        )
        return result

    def get_assignment_statistics(self) -> Dict[str, Any]:
        """Get assignment statistics."""
        return self._request("GET", "/v1/BuildingAssignments/statistics")

    def get_field_collectors(self) -> List[Dict[str, Any]]:
        """Get available field collectors."""
        return self._request("GET", "/v1/BuildingAssignments/field-collectors")

    def get_field_collectors_page(
        self,
        page: int = 1,
        page_size: int = 20,
        search: str = "",
        is_available: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Get one page of field collectors; search and filter cover all pages."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if search:
            params["searchTerm"] = search
        if is_available is not None:
            params["isAvailable"] = "true" if is_available else "false"
        return self._request(
            "GET", "/v2/buildingassignments/field-collectors", params=params
        )

    def get_field_collector_assignments(
        self, collector_id: str
    ) -> List[Dict[str, Any]]:
        """Get assignments for a specific field collector."""
        return self._request(
            "GET",
            f"/v1/BuildingAssignments/field-collectors/{collector_id}/assignments"
        )

    def get_assignment_property_units(
        self, building_id: str
    ) -> List[Dict[str, Any]]:
        """Get property units for an assigned building."""
        return self._request(
            "GET",
            f"/v1/BuildingAssignments/buildings/{building_id}/property-units"
        )

    def initiate_transfer(
        self,
        assignment_ids: List[str],
        field_collector_id: str
    ) -> Dict[str, Any]:
        """Initiate transfer of assignments to tablets."""
        payload = {
            "fieldCollectorId": field_collector_id,
            "assignmentIds": assignment_ids
        }
        logger.info(f"Initiating transfer for {len(assignment_ids)} assignments")
        return self._request(
            "POST", "/v1/BuildingAssignments/initiate-transfer", json_data=payload
        )

    def check_transfer_timeout(
        self,
        timeout_minutes: int = 30,
        field_collector_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Check for timed-out assignments."""
        payload = {"timeoutMinutes": timeout_minutes}
        if field_collector_id:
            payload["fieldCollectorId"] = field_collector_id
        return self._request(
            "POST", "/v1/BuildingAssignments/check-transfer-timeout",
            json_data=payload
        )

    def retry_transfer(self, assignment_ids: List[str]) -> Dict[str, Any]:
        """Retry failed assignment transfers."""
        payload = {"assignmentIds": assignment_ids}
        logger.info(f"Retrying transfer for {len(assignment_ids)} assignments")
        return self._request(
            "POST", "/v1/BuildingAssignments/retry-transfer", json_data=payload
        )

    def create_property_unit(self, unit_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new property unit."""
        api_data = self._convert_property_unit_to_api_format(unit_data)
        logger.info(f"Creating property unit: {api_data.get('unitNumber', 'N/A')}")
        result = self._request("POST", "/v1/PropertyUnits", json_data=api_data)
        logger.info(f"Property unit created: {result.get('id', 'N/A')}")
        return result

    def update_property_unit(self, unit_id: str, unit_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update an existing property unit."""
        api_data = self._convert_property_unit_to_api_format(unit_data)
        api_data["id"] = unit_id
        result = self._request("PUT", f"/v1/PropertyUnits/{unit_id}", json_data=api_data)
        logger.info(f"Property unit updated: {unit_id}")
        return result

    def update_survey_property_unit(
        self, survey_id: str, unit_id: str, unit_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Update a property unit scoped to a survey."""
        if not survey_id or not unit_id:
            raise ValueError("survey_id and unit_id are required")
        api_data = self._convert_property_unit_to_api_format(unit_data)
        api_data["id"] = unit_id
        result = self._request(
            "PUT",
            f"/v1/Surveys/{survey_id}/property-units/{unit_id}",
            json_data=api_data,
        )
        logger.info(f"Property unit {unit_id} updated for survey {survey_id}")
        return result

    def _convert_property_unit_to_api_format(self, unit_data: Dict[str, Any]) -> Dict[str, Any]:
        """Convert property unit data to API format (camelCase)."""
        def get_value(snake_key: str, camel_key: str, default=None):
            return unit_data.get(snake_key) or unit_data.get(camel_key) or default

        # buildingId must be UUID - try multiple field names
        building_id = get_value('building_uuid', 'buildingId', None)
        if not building_id:
            logger.warning("No building UUID found in unit data - buildingId will be missing")

        api_data = {
            "buildingId": building_id,
            # unitIdentifier: unique within building (was unitNumber)
            "unitIdentifier": get_value('unit_number', 'unitIdentifier') or get_value('apartment_number', 'unitNumber', ''),
            "unitType": get_value('unit_type', 'unitType'),
            "status": get_value('status', 'status') or get_value('apartment_status', 'apartmentStatus', 1),
            "floorNumber": get_value('floor_number', 'floorNumber'),
            "areaSquareMeters": get_value('area_sqm', 'areaSquareMeters') or get_value('area_square_meters', 'areaSquareMeters'),
            "numberOfRooms": get_value('number_of_rooms', 'numberOfRooms'),
            "description": get_value('property_description', 'description') or get_value('notes', 'notes'),
        }
        # Filter None and empty strings - don't send invalid values to API
        return {k: v for k, v in api_data.items() if v is not None and v != ''}

    def get_survey_property_units(self, survey_id: str) -> List[Dict[str, Any]]:
        """Get property units for a building via survey-scoped endpoint."""
        if not survey_id:
            raise ValueError("survey_id is required")
        result = self._request("GET", f"/v2/surveys/{survey_id}/property-units")
        return result.get("items", []) if isinstance(result, dict) else result

    def update_contact_person(self, survey_id: str, person_id: str, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update contact person via survey-scoped endpoint."""
        if not survey_id or not person_id:
            raise ValueError("survey_id and person_id are required")

        api_data: Dict[str, Any] = {}

        field_map = {
            'first_name_ar': 'firstNameArabic',
            'father_name_ar': 'fatherNameArabic',
            'last_name_ar': 'familyNameArabic',
            'mother_name_ar': 'motherNameArabic',
            'first_name': 'firstNameArabic',
            'father_name': 'fatherNameArabic',
            'last_name': 'familyNameArabic',
            'mother_name': 'motherNameArabic',
            'national_id': 'nationalId',
            'email': 'email',
            'phone': 'mobileNumber',
            'landline': 'phoneNumber',
        }
        for local_key, api_key in field_map.items():
            val = person_data.get(local_key)
            if val is not None:
                str_val = str(val).strip() if isinstance(val, str) else val
                if str_val:  # skip empty strings to avoid API validation errors
                    api_data[api_key] = str_val

        for int_field in ('gender', 'nationality'):
            val = person_data.get(int_field)
            if val is not None:
                try:
                    api_data[int_field] = int(val)
                except (ValueError, TypeError):
                    pass

        birth_date = person_data.get('birth_date')
        if birth_date:
            api_data['dateOfBirth'] = f"{birth_date}T00:00:00Z" if "T" not in str(birth_date) else str(birth_date)

        logger.info(f"Updating contact person {person_id} for survey {survey_id}")
        result = self._request("PUT", f"/v1/Surveys/{survey_id}/contact-person/{person_id}", json_data=api_data, timeout_override=60)
        logger.info(f"Contact person {person_id} updated successfully")
        return result

    def link_unit_to_survey(self, survey_id: str, unit_id: str) -> Dict[str, Any]:
        """Link a property unit to a survey."""
        if not survey_id or not unit_id:
            raise ValueError("survey_id and unit_id are required")

        logger.info(f"Linking unit {unit_id} to survey {survey_id}")
        result = self._request("POST", f"/v1/Surveys/{survey_id}/property-units/{unit_id}/link")
        logger.info(f"Unit linked successfully")
        return result

    def get_all_property_units(
        self,
        building_id: Optional[str] = None,
        unit_type: Optional[int] = None,
        status: Optional[int] = None,
        group_by_building: bool = False,
        limit: int = 1000
    ) -> List[Dict[str, Any]]:
        """Get property units as a flat list."""
        params: Dict[str, Any] = {"groupByBuilding": "false"}
        if building_id:
            params["buildingId"] = building_id
        if unit_type is not None:
            params["unitType"] = unit_type
        if status is not None:
            params["status"] = status
        if group_by_building:
            params["groupByBuilding"] = "true"

        logger.info(f"Fetching property units (groupByBuilding={group_by_building})")
        result = self._request("GET", "/v1/PropertyUnits", params=params)

        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            # GroupedPropertyUnitsResponseDto — flatten if grouped
            grouped = result.get("groupedByBuilding", [])
            if grouped:
                units: List[Dict[str, Any]] = []
                for g in grouped:
                    units.extend(g.get("propertyUnits", []))
                logger.info(f"Fetched {len(units)} units (flattened from {len(grouped)} buildings)")
                return units
            return result.get("data") or result.get("units") or result.get("items") or []
        logger.warning(f"Unexpected response format: {type(result)}")
        return []

    def get_units_grouped(
        self,
        building_id: Optional[str] = None,
        unit_type: Optional[int] = None,
        status: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Get property units grouped by building.
        """
        params: Dict[str, Any] = {"groupByBuilding": "true"}
        if building_id:
            params["buildingId"] = building_id
        if unit_type is not None:
            params["unitType"] = unit_type
        if status is not None:
            params["status"] = status

        logger.info("Fetching grouped property units")
        result = self._request("GET", "/v1/PropertyUnits", params=params)
        if isinstance(result, dict):
            return result
        return {"groupedByBuilding": [], "totalUnits": 0, "totalBuildings": 0}

    def get_property_unit_by_id(self, unit_id: str) -> Optional[Dict[str, Any]]:
        """Get a single property unit by UUID."""
        if not unit_id:
            return None
        logger.info(f"Fetching property unit: {unit_id}")
        return self._request("GET", f"/v1/PropertyUnits/{unit_id}")

    def delete_property_unit(self, unit_id: str) -> bool:
        """Soft-delete a property unit."""
        if not unit_id:
            return False
        try:
            logger.info(f"Deleting property unit: {unit_id}")
            self._request("DELETE", f"/v1/PropertyUnits/{unit_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to delete property unit {unit_id}: {e}")
            return False

    def get_units_for_building(self, building_id: str) -> List[Dict[str, Any]]:
        """Get all property units for a building."""
        if not building_id:
            logger.warning("No building_id provided")
            return []

        logger.info(f"Fetching units for building: {building_id}")
        result = self._request("GET", f"/v1/PropertyUnits/building/{building_id}")

        if isinstance(result, dict):
            units = result.get("items", [])
        elif isinstance(result, list):
            units = result
        else:
            logger.warning(f"Unexpected response format: {type(result)}")
            return []

        logger.info(f"Fetched {len(units)} units for building {building_id}")
        return units if isinstance(units, list) else []

    def create_household(self, household_data: Dict[str, Any], survey_id: Optional[str] = None) -> Dict[str, Any]:
        """Create a new household."""
        api_data = self._convert_household_to_api_format(household_data, survey_id)
        endpoint = f"/v1/Surveys/{survey_id}/households" if survey_id else "/v1/Households"

        logger.info(f"Creating household via {endpoint}: propertyUnitId={api_data.get('propertyUnitId')}, size={api_data.get('householdSize')}")
        result = self._request("POST", endpoint, json_data=api_data)
        logger.info(f"Household created: {result.get('id', 'N/A')}")
        return result

    def update_household(self, household_id: str, household_data: Dict[str, Any], survey_id: str) -> Dict[str, Any]:
        """Update an existing household via API."""
        api_data = self._convert_household_to_api_format(household_data, survey_id)
        api_data["surveyId"] = survey_id
        api_data["householdId"] = household_id

        endpoint = f"/v1/Surveys/{survey_id}/households/{household_id}"
        logger.info(f"Updating household {household_id} via {endpoint}")
        result = self._request("PUT", endpoint, json_data=api_data)
        logger.info(f"Household {household_id} updated successfully")
        return result

    def delete_household(self, household_id: str, survey_id: str) -> bool:
        """Delete a household."""
        if not household_id or not survey_id:
            raise ValueError("household_id and survey_id are required")
        endpoint = f"/v1/Surveys/{survey_id}/households/{household_id}"
        self._request("DELETE", endpoint)
        logger.info(f"Household {household_id} deleted from API")
        return True

    def get_households_for_survey(self, survey_id: str) -> List[Dict[str, Any]]:
        """Get all households linked to a survey."""
        if not survey_id:
            logger.warning("No survey_id provided")
            return []

        try:
            result = self._request("GET", f"/v1/Surveys/{survey_id}/households")

            if isinstance(result, list):
                households = result
            elif isinstance(result, dict):
                households = result.get("data") or result.get("households") or result.get("items") or []
            else:
                logger.warning(f"Unexpected response format: {type(result)}")
                return []

            logger.info(f"Found {len(households)} households for survey {survey_id}")
            return households if isinstance(households, list) else []

        except Exception as e:
            logger.error(f"Failed to fetch households for survey {survey_id}: {e}")
            return []

    def get_household_for_survey(self, survey_id: str, household_id: str) -> Optional[Dict[str, Any]]:
        """Get a single household linked to a survey."""
        if not survey_id or not household_id:
            logger.warning("survey_id and household_id are required")
            return None

        try:
            return self._request("GET", f"/v1/Surveys/{survey_id}/households/{household_id}")
        except Exception as e:
            logger.error(f"Failed to fetch household {household_id} for survey {survey_id}: {e}")
            return None

    def _convert_household_to_api_format(self, household_data: Dict[str, Any], survey_id: Optional[str] = None) -> Dict[str, Any]:
        """Convert household data to API format (camelCase)."""
        def get_value(snake_key: str, camel_key: str, default=None):
            return household_data.get(snake_key) or household_data.get(camel_key) or default

        # propertyUnitId: UUID field - must be null (not empty string) when no value
        property_unit_id = get_value('property_unit_id', 'propertyUnitId', None)
        if property_unit_id == '':
            property_unit_id = None

        occupancy_nature = get_value('occupancy_nature', 'occupancyNature', 0)

        # occupancyStartDate: ensure ISO-8601 UTC format for PostgreSQL timestamptz
        start_date = get_value('occupancy_start_date', 'occupancyStartDate', None)
        if start_date:
            if not isinstance(start_date, str):
                start_date = start_date.isoformat() + "T00:00:00Z" if hasattr(start_date, 'isoformat') else str(start_date)
            elif "T" not in start_date:
                start_date = start_date + "T00:00:00Z"

        api_data = {
            "propertyUnitId": property_unit_id,
            "householdSize": int(get_value('size', 'householdSize', 0)),
            "occupancyNature": int(occupancy_nature) if occupancy_nature else None,
            "maleCount": int(get_value('male_count', 'maleCount', 0)),
            "femaleCount": int(get_value('female_count', 'femaleCount', 0)),
            "adultCount": int(get_value('adult_count', 'adultCount', 0)),
            "childCount": int(get_value('child_count', 'childCount', 0)),
            "elderlyCount": int(get_value('elderly_count', 'elderlyCount', 0)),
            "disabledCount": int(get_value('disabled_count', 'disabledCount', 0)),
            "occupancyStartDate": start_date,
            "notes": get_value('notes', 'notes', '') or None,
            # A household size of 0 is accepted only for an empty unit
            "isEmptyProperty": bool(household_data.get('is_empty_property')),
            "emptyPropertyJustification": household_data.get('empty_property_justification') or None,
        }
        if survey_id:
            api_data["surveyId"] = survey_id

        logger.info(f"Household API payload: {api_data}")
        return api_data

    def create_person(self, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new person."""
        api_data = self._convert_person_to_api_format(person_data)
        logger.info(f"Creating person: {api_data.get('fullName', 'N/A')}")
        result = self._request("POST", "/v1/Persons", json_data=api_data)
        logger.info(f"Person created: {result.get('id', 'N/A')}")
        return result

    def create_person_in_household(self, person_data: Dict[str, Any], survey_id: str, household_id: str,
                                   is_contact_person: bool = False) -> Dict[str, Any]:
        """Create a new person in a household."""
        if not survey_id or not household_id:
            raise ValueError("survey_id and household_id are required")

        api_data = self._convert_person_to_api_format_with_household(person_data, survey_id, household_id)
        if is_contact_person:
            api_data["isContactPerson"] = True
        endpoint = f"/v1/Surveys/{survey_id}/households/{household_id}/persons"

        logger.info(f"Creating person in household via {endpoint} (isContactPerson={is_contact_person})")
        result = self._request("POST", endpoint, json_data=api_data)
        logger.info(f"Person created in household: {result.get('id', 'N/A')}")
        return result

    def get_persons_for_household(self, survey_id: str, household_id: str) -> List[Dict[str, Any]]:
        """Get all persons in a household."""
        if not survey_id or not household_id:
            logger.warning(f"Missing survey_id or household_id")
            return []

        endpoint = f"/v2/surveys/{survey_id}/households/{household_id}/persons"
        logger.info(f"Fetching persons for household: {household_id}")

        try:
            result = self._request("GET", endpoint)

            if isinstance(result, dict):
                persons = result.get("items", [])
            elif isinstance(result, list):
                persons = result
            else:
                logger.warning(f"Unexpected response format: {type(result)}")
                return []

            logger.info(f"Fetched {len(persons)} persons for household {household_id}")
            return persons if isinstance(persons, list) else []

        except Exception as e:
            logger.error(f"Failed to fetch persons: {e}")
            return []

    def link_person_to_unit(self, survey_id: str, unit_id: str, relation_data: Dict[str, Any]) -> Dict[str, Any]:
        """Link a person to a property unit with relation type."""
        if not survey_id or not unit_id:
            raise ValueError("survey_id and unit_id are required")

        person_id = relation_data.get('person_id')
        if not person_id:
            raise ValueError("person_id is required in relation_data")

        api_data = self._convert_relation_to_api_format(relation_data, survey_id, unit_id)
        endpoint = f"/v1/Surveys/{survey_id}/property-units/{unit_id}/relations"

        logger.info(f"Linking person {person_id} to unit {unit_id}, api_data={api_data}")
        result = self._request("POST", endpoint, json_data=api_data)
        logger.info(f"Person linked to unit successfully")
        return result

    def update_person(self, person_id: str, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update an existing person via PUT /api/v1/Persons/{id}."""
        if not person_id:
            raise ValueError("person_id is required")

        api_data = {
            "id": person_id,
            "familyNameArabic": person_data.get("last_name"),
            "firstNameArabic": person_data.get("first_name"),
            "fatherNameArabic": person_data.get("father_name"),
            "motherNameArabic": person_data.get("mother_name"),
            "nationalId": person_data.get("national_id"),
            "gender": int(person_data["gender"]) if person_data.get("gender") else None,
            "nationality": int(person_data["nationality"]) if person_data.get("nationality") else None,
            "email": person_data.get("email"),
            "mobileNumber": person_data.get("phone"),
            "phoneNumber": person_data.get("landline"),
        }

        birth_date = person_data.get("birth_date")
        if birth_date:
            api_data["dateOfBirth"] = f"{birth_date}T00:00:00Z" if "T" not in str(birth_date) else str(birth_date)

        api_data = {k: v for k, v in api_data.items() if v is not None}
        api_data["id"] = person_id

        logger.info(f"Updating person {person_id}")
        result = self._request("PUT", f"/v1/Persons/{person_id}", json_data=api_data)
        logger.info(f"Person {person_id} updated successfully")
        return result

    def update_person_in_survey(self, survey_id: str, household_id: str,
                               person_id: str, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update person within survey context."""
        if not all([survey_id, household_id, person_id]):
            raise ValueError("survey_id, household_id, and person_id are all required")

        api_data = {
            "surveyId": survey_id,
            "householdId": household_id,
            "personId": person_id,
            "familyNameArabic": person_data.get("last_name"),
            "firstNameArabic": person_data.get("first_name"),
            "fatherNameArabic": person_data.get("father_name"),
            "motherNameArabic": person_data.get("mother_name"),
            "nationalId": person_data.get("national_id"),
            "gender": int(person_data["gender"]) if person_data.get("gender") else None,
            "nationality": int(person_data["nationality"]) if person_data.get("nationality") else None,
            "email": person_data.get("email"),
            "mobileNumber": person_data.get("phone"),
            "phoneNumber": person_data.get("landline"),
        }

        birth_date = person_data.get("birth_date")
        if birth_date:
            api_data["dateOfBirth"] = f"{birth_date}T00:00:00Z" if "T" not in str(birth_date) else str(birth_date)

        api_data = {k: v for k, v in api_data.items() if v is not None}
        api_data["surveyId"] = survey_id
        api_data["householdId"] = household_id
        api_data["personId"] = person_id

        endpoint = f"/v1/Surveys/{survey_id}/households/{household_id}/persons/{person_id}"
        logger.info(f"Updating person {person_id} in survey context")
        result = self._request("PUT", endpoint, json_data=api_data)
        logger.info(f"Person {person_id} updated in survey {survey_id}")
        return result

    def get_persons(self, page: int = 1, page_size: int = 100) -> Dict[str, Any]:
        """
        Get paginated list of all persons.

        Endpoint: GET /api/v1/Persons
        """
        params = {"page": page, "pageSize": page_size}
        return self._request("GET", "/v1/Persons", params=params)

    def delete_person(self, person_id: str) -> None:
        """Soft delete a person via DELETE /api/v1/Persons/{id}."""
        if not person_id:
            raise ValueError("person_id is required")

        logger.info(f"Deleting person {person_id}")
        self._request("DELETE", f"/v1/Persons/{person_id}")
        logger.info(f"Person {person_id} deleted successfully")

    def delete_relation(self, survey_id: str, relation_id: str) -> bool:
        """Delete a person-property relation."""
        if not survey_id or not relation_id:
            raise ValueError("survey_id and relation_id are required")

        logger.info(f"Deleting relation {relation_id} from survey {survey_id}")
        self._request("DELETE", f"/v1/Surveys/{survey_id}/relations/{relation_id}")
        logger.info(f"Relation {relation_id} deleted successfully")
        return True

    def update_relation(self, survey_id: str, relation_id: str, relation_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update a person-property relation."""
        if not survey_id or not relation_id:
            raise ValueError("survey_id and relation_id are required")

        # Callers may pass a full person dict (get_person_data output) whose
        # relation fields live under a nested 'relation_data' key. Flatten so
        # the fields below are found regardless of the shape passed in.
        nested = relation_data.get('relation_data')
        if isinstance(nested, dict):
            relation_data = {**relation_data, **nested}

        api_data = {}
        if relation_data.get('propertyUnitId'):
            api_data["propertyUnitId"] = relation_data['propertyUnitId']
        # rel_type is the property RelationType (Owner/Tenant/Heir/...). Do NOT
        # fall back to relationship_type: that is RelationshipToHead and the
        # enum codes collide (head=1 == Owner=1), which would silently change
        # the claim to Owner.
        claim_type_val = relation_data.get('claim_type')

        if claim_type_val is not None:
            api_data["claimType"] = int(claim_type_val)
        else:
            rel_type_val = relation_data.get('rel_type')
            if rel_type_val is not None:
                api_data["relationType"] = int(rel_type_val)
        occ_val = relation_data.get('contract_type') or relation_data.get('occupancy_type')
        if occ_val:
            api_data["occupancyType"] = int(occ_val)
        # Backend rejects ownershipShare <= 0, so only send it when positive
        # (a zero/empty share simply means "not an ownership claim").
        if relation_data.get('ownership_share'):
            api_data["ownershipShare"] = relation_data['ownership_share']
        if 'has_documents' in relation_data:
            api_data["hasEvidence"] = bool(relation_data['has_documents'])
        # Forward the remaining editable relation fields so edits aren't lost
        # (the dialog round-trips these via relation_data).
        if 'evidence_desc' in relation_data or 'contract_details' in relation_data:
            api_data["contractDetails"] = (
                relation_data.get('evidence_desc') or relation_data.get('contract_details')
            )
        if 'notes' in relation_data:
            api_data["notes"] = relation_data.get('notes')

        logger.info(f"Updating relation {relation_id}: {api_data}")
        result = self._request("PATCH", f"/v1/Surveys/{survey_id}/relations/{relation_id}", json_data=api_data)
        logger.info(f"Relation {relation_id} updated successfully")
        return result

    def get_unit_relations(self, survey_id: str, unit_id: str) -> List[Dict[str, Any]]:
        """Get person-property relations for a unit within a survey."""
        if not survey_id or not unit_id:
            raise ValueError("survey_id and unit_id are required")
        result = self._request(
            "GET", f"/v2/surveys/{survey_id}/property-units/{unit_id}/relations"
        )
        return result.get("items", []) if isinstance(result, dict) else result

    def upload_relation_document(
        self,
        survey_id: str,
        relation_id: str,
        file_path: str,
        issue_date: str = "",
        file_hash: str = "",
        evidence_type: int = 2,
        description: str = "",
        document_reference_number: str = "",
    ) -> Dict[str, Any]:
        """Upload a tenure evidence document."""
        import os
        import json as _json
        import mimetypes

        if not survey_id or not relation_id:
            raise ValueError("survey_id and relation_id are required")
        if not file_path or not os.path.exists(file_path):
            raise ValueError(f"File not found: {file_path}")

        endpoint = f"/v1/Surveys/{survey_id}/evidence/tenure"
        url = f"{self.base_url}{endpoint}"

        file_name = os.path.basename(file_path)
        mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"

        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Accept-Language": self._get_accept_language(),
        }

        form_fields = {
            "PersonPropertyRelationId": (None, relation_id),
            "EvidenceType": (None, str(evidence_type)),
            "Description": (None, description or file_name),
        }
        if issue_date:
            date_val = f"{issue_date}T00:00:00Z" if 'T' not in issue_date else issue_date
            form_fields["DocumentIssuedDate"] = (None, date_val)
        if document_reference_number:
            form_fields["DocumentReferenceNumber"] = (None, document_reference_number)

        logger.info(f"[API REQ] POST {endpoint} File: {file_name} ({mime_type})")

        try:
            with open(file_path, "rb") as f:
                files = {"File": (file_name, f, mime_type)}
                files.update(form_fields)
                response = self._session.post(
                    url,
                    files=files,
                    headers=headers,
                    timeout=self._upload_timeout(),
                    verify=self._verify_ssl()
                )

            response.raise_for_status()

            result = None
            if response.text:
                result = response.json()

            logger.info(f"[API RES] {response.status_code} {endpoint}")
            logger.info(f"Document uploaded: {file_name} for relation {relation_id}")
            return result or {}

        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else 0
            response_data = {}
            try:
                response_data = e.response.json() if e.response is not None else {}
            except (ValueError, AttributeError):
                pass
            logger.error(f"[API ERR] {status_code} POST {endpoint}: {response_data}")
            upload_api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
            raise ApiException(
                message=upload_api_msg,
                status_code=status_code,
                response_data=response_data
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            logger.error(f"Network error during upload: {e}")
            raise NetworkException(message=str(e), original_error=e)

    def upload_identification_document(
        self,
        survey_id: str,
        person_id: str,
        file_path: str,
        description: str = "",
        document_type: Optional[int] = None,
        document_issued_date: str = "",
        document_expiry_date: str = "",
        issuing_authority: str = "",
        document_reference_number: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        """Upload an identification document for a person.

        Returns: EvidenceDto
        """
        import os
        import mimetypes

        if not survey_id or not person_id:
            raise ValueError("survey_id and person_id are required")
        if not file_path or not os.path.exists(file_path):
            raise ValueError(f"File not found: {file_path}")

        endpoint = f"/v1/surveys/{survey_id}/evidence/identification"
        url = f"{self.base_url}{endpoint}"

        file_name = os.path.basename(file_path)
        mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"

        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Accept-Language": self._get_accept_language(),
        }

        form_fields = {
            "SurveyId": (None, survey_id),
            "PersonId": (None, person_id),
            "Description": (None, description or file_name),
        }
        if document_issued_date:
            dt = f"{document_issued_date}T00:00:00Z" if "T" not in document_issued_date else document_issued_date
            form_fields["DocumentIssuedDate"] = (None, dt)
        if document_expiry_date:
            dt = f"{document_expiry_date}T00:00:00Z" if "T" not in document_expiry_date else document_expiry_date
            form_fields["DocumentExpiryDate"] = (None, dt)
        if issuing_authority:
            form_fields["IssuingAuthority"] = (None, issuing_authority)
        if document_reference_number:
            form_fields["DocumentReferenceNumber"] = (None, document_reference_number)
        if notes:
            form_fields["Notes"] = (None, notes)
        if document_type is not None:
            form_fields["DocumentType"] = (None, str(document_type))

        logger.warning(f"[ID-DOCS UPLOAD] POST {endpoint} file={file_name} person={person_id} survey={survey_id}")

        try:
            with open(file_path, "rb") as f:
                files = {"File": (file_name, f, mime_type)}
                files.update(form_fields)
                response = self._session.post(
                    url,
                    files=files,
                    headers=headers,
                    timeout=self._upload_timeout(),
                    verify=self._verify_ssl()
                )

            response.raise_for_status()
            result = response.json() if response.text else {}
            doc_id = result.get("id") or result.get("Id") or "?"
            returned_person = result.get("personId") or result.get("PersonId") or "?"
            logger.warning(
                f"[ID-DOCS UPLOAD] OK status={response.status_code} "
                f"docId={doc_id} returnedPersonId={returned_person} "
                f"raw={result!r}"
            )
            return result

        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else 0
            response_data = {}
            try:
                response_data = e.response.json() if e.response is not None else {}
            except (ValueError, AttributeError):
                pass
            logger.warning(f"[ID-DOCS UPLOAD] FAILED status={status_code} response={response_data!r}")
            logger.error(f"[API ERR] {status_code} POST {endpoint}: {response_data}")
            upload_api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
            raise ApiException(
                message=upload_api_msg,
                status_code=status_code,
                response_data=response_data
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            logger.error(f"Network error during upload: {e}")
            raise NetworkException(message=str(e), original_error=e)

    def update_identification_document(
        self,
        survey_id: str,
        document_id: str,
        person_id: str = "",
        file_path: str = None,
        description: str = "",
        notes: str = "",
        document_type: Optional[int] = None,
        document_issued_date: str = "",
        document_expiry_date: str = "",
        issuing_authority: str = "",
        document_reference_number: str = "",
    ) -> Dict[str, Any]:
        """Update an existing identification document.

        Endpoint per alignment.md (Apr 10): /evidence/identification/{evidenceId}
        Returns: IdentificationDocumentDto
        """
        import os
        import mimetypes

        if not survey_id or not document_id:
            raise ValueError("survey_id and document_id are required")

        endpoint = f"/v1/surveys/{survey_id}/evidence/identification/{document_id}"
        url = f"{self.base_url}{endpoint}"

        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Accept-Language": self._get_accept_language(),
        }

        form_fields = {}
        if person_id:
            form_fields["PersonId"] = (None, person_id)
        if description:
            form_fields["Description"] = (None, description)
        if notes:
            form_fields["Notes"] = (None, notes)
        if document_type is not None:
            form_fields["DocumentType"] = (None, str(document_type))
        if document_issued_date:
            dt = f"{document_issued_date}T00:00:00Z" if "T" not in document_issued_date else document_issued_date
            form_fields["DocumentIssuedDate"] = (None, dt)
        if document_expiry_date:
            dt = f"{document_expiry_date}T00:00:00Z" if "T" not in document_expiry_date else document_expiry_date
            form_fields["DocumentExpiryDate"] = (None, dt)
        if issuing_authority:
            form_fields["IssuingAuthority"] = (None, issuing_authority)
        if document_reference_number:
            form_fields["DocumentReferenceNumber"] = (None, document_reference_number)

        has_file = bool(file_path and os.path.exists(file_path))
        logger.warning(
            f"[ID-DOCS PUT] endpoint={endpoint} document_id={document_id} "
            f"person_id={person_id or '-'} has_file={has_file} "
            f"file={os.path.basename(file_path) if has_file else '-'} "
            f"fields={list(form_fields.keys())}"
        )

        try:
            if has_file:
                file_name = os.path.basename(file_path)
                mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
                with open(file_path, "rb") as f:
                    files = {"File": (file_name, f, mime_type)}
                    files.update(form_fields)
                    response = self._session.put(url, files=files, headers=headers,
                                                timeout=self._upload_timeout(), verify=self._verify_ssl())
            else:
                response = self._session.put(url, files=form_fields, headers=headers,
                                             timeout=(self._CONNECT_TIMEOUT, self._endpoint_timeout("PUT", endpoint, 0)), verify=self._verify_ssl())

            response.raise_for_status()
            result = response.json() if response.text else {}
            response_id = result.get("id") or result.get("Id") if isinstance(result, dict) else None
            same_id = (str(response_id) == str(document_id)) if response_id else None
            logger.warning(
                f"[ID-DOCS PUT] response status={response.status_code} "
                f"returned_id={response_id} same_as_sent={same_id}"
            )
            return result

        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else 0
            response_data = {}
            try:
                response_data = e.response.json() if e.response is not None else {}
            except (ValueError, AttributeError):
                pass
            logger.error(f"[API ERR] {status_code} PUT {endpoint}: {response_data}")
            upload_api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
            raise ApiException(message=upload_api_msg, status_code=status_code, response_data=response_data)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            logger.error(f"Network error during identification document update: {e}")
            raise NetworkException(message=str(e), original_error=e)

    def get_person_identification_documents(
        self, person_id: str
    ) -> List[Dict[str, Any]]:
        """Get all identification documents for a person.

        Endpoint: GET /v1/persons/{personId}/identification-documents
        Returns: List[IdentificationDocumentDto]
        """
        if not person_id:
            raise ValueError("person_id is required")
        endpoint = f"/v1/persons/{person_id}/identification-documents"
        result = self._request("GET", endpoint)
        logger.warning(f"[ID-DOCS] RAW response from {endpoint}: type={type(result).__name__} value={result!r}")
        if isinstance(result, dict):
            return result.get("items", result.get("$values", result.get("data", [])))
        return result if isinstance(result, list) else []

    def get_person_identification_documents_for_survey(
        self, person_id: str
    ) -> List[Dict[str, Any]]:
        """Get identification documents for a person via the Surveys-scoped endpoint.

        Endpoint: GET /v1/Surveys/persons/{personId}/identification-documents
        Returns: List[IdentificationDocumentDto]
        """
        if not person_id:
            raise ValueError("person_id is required")
        endpoint = f"/v1/Surveys/persons/{person_id}/identification-documents"
        result = self._request("GET", endpoint)
        if isinstance(result, dict):
            return result.get("items", result.get("$values", result.get("data", [])))
        return result if isinstance(result, list) else []

    def download_identification_document(
        self, person_id: str, document_id: str, save_path: str
    ) -> bool:
        """Download an identification document binary to save_path.

        Endpoint: GET /v1/persons/{personId}/identification-documents/{documentId}/download
        Returns True on success, False on failure.
        """
        import os as _os
        if not person_id or not document_id:
            raise ValueError("person_id and document_id are required")
        endpoint = (
            f"/v1/persons/{person_id}/identification-documents/"
            f"{document_id}/download"
        )
        url = f"{self.base_url}{endpoint}"
        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "*/*",
        }
        logger.warning(f"[ID-DOCS DOWNLOAD] GET {url}")
        try:
            with self._session.get(
                url, headers=headers, stream=True,
                timeout=self._download_timeout(), verify=self._verify_ssl(),
            ) as resp:
                if resp.status_code >= 400:
                    body_preview = ""
                    try:
                        body_preview = resp.text[:1000]
                    except Exception:
                        pass
                    logger.warning(
                        f"[ID-DOCS DOWNLOAD] HTTP {resp.status_code} "
                        f"headers={dict(resp.headers)!r} body={body_preview!r}"
                    )
                resp.raise_for_status()
                parent = _os.path.dirname(save_path)
                if parent:
                    _os.makedirs(parent, exist_ok=True)
                with open(save_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
            return _os.path.exists(save_path) and _os.path.getsize(save_path) > 0
        except Exception as e:
            logger.warning(
                f"ID document download failed (person={person_id}, doc={document_id}): {e}"
            )
            return False

    def update_tenure_evidence(
        self,
        survey_id: str,
        evidence_id: str,
        relation_id: str,
        file_path: str = None,
        issue_date: str = "",
        evidence_type: int = 2,
        description: str = "",
        notes: str = "",
        document_reference_number: str = "",
    ) -> Dict[str, Any]:
        """Update an existing tenure document."""
        import os
        import mimetypes

        if not survey_id or not evidence_id:
            raise ValueError("survey_id and evidence_id are required")

        endpoint = f"/v1/Surveys/{survey_id}/evidence/tenure/{evidence_id}"
        url = f"{self.base_url}{endpoint}"

        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Accept-Language": self._get_accept_language(),
        }

        form_fields = {
            "EvidenceId": (None, evidence_id),
            "PersonPropertyRelationId": (None, relation_id),
            "EvidenceType": (None, str(evidence_type)),
        }
        if description:
            form_fields["Description"] = (None, description)
        if notes:
            form_fields["Notes"] = (None, notes)
        if issue_date:
            date_val = f"{issue_date}T00:00:00Z" if 'T' not in issue_date else issue_date
            form_fields["DocumentIssuedDate"] = (None, date_val)
        if document_reference_number:
            form_fields["DocumentReferenceNumber"] = (None, document_reference_number)

        logger.info(f"[API REQ] PUT {endpoint}")

        try:
            if file_path and os.path.exists(file_path):
                file_name = os.path.basename(file_path)
                mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
                with open(file_path, "rb") as f:
                    files = {"File": (file_name, f, mime_type)}
                    files.update(form_fields)
                    response = self._session.put(url, files=files, headers=headers,
                                                timeout=self._upload_timeout(), verify=self._verify_ssl())
            else:
                response = self._session.put(url, files=form_fields, headers=headers,
                                             timeout=(self._CONNECT_TIMEOUT, self._endpoint_timeout("PUT", endpoint, 0)), verify=self._verify_ssl())

            response.raise_for_status()
            result = response.json() if response.text else {}
            logger.info(f"Tenure evidence {evidence_id} updated")
            return result

        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else 0
            response_data = {}
            try:
                response_data = e.response.json() if e.response is not None else {}
            except (ValueError, AttributeError):
                pass
            logger.error(f"[API ERR] {status_code} PUT {endpoint}: {response_data}")
            upload_api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
            raise ApiException(message=upload_api_msg, status_code=status_code, response_data=response_data)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            logger.error(f"Network error during evidence update: {e}")
            raise NetworkException(message=str(e), original_error=e)

    def link_evidence_to_relation(
        self, survey_id: str, evidence_id: str, relation_id: str
    ) -> Dict[str, Any]:
        """
        Link an existing evidence record to a person-property relation.

        Endpoint: POST /api/v1/Surveys/{surveyId}/evidence/{evidenceId}/link-to-relation
        """
        if not survey_id or not evidence_id or not relation_id:
            raise ValueError("survey_id, evidence_id, and relation_id are required")
        endpoint = f"/v1/Surveys/{survey_id}/evidence/{evidence_id}/link-to-relation"
        body = {"personPropertyRelationId": relation_id}
        logger.info(f"Linking evidence {evidence_id} to relation {relation_id}")
        try:
            result = self._request("POST", endpoint, json_data=body)
        except Exception as e:
            # Idempotent: the backend returns 400 when the evidence is already
            # linked to this relation. That is the desired end state, so treat
            # it as success rather than surfacing an error to the user.
            rd = getattr(e, "response_data", None) or {}
            detail = str(rd.get("detail") or "").lower()
            if getattr(e, "status_code", None) == 400 and "already linked" in detail:
                logger.info(
                    f"Evidence {evidence_id} already linked to relation "
                    f"{relation_id}; treating as success"
                )
                return {"id": evidence_id, "alreadyLinked": True}
            raise
        logger.info(f"Evidence linked: {result.get('id', 'N/A')}")
        return result

    def unlink_evidence_from_relation(
        self, survey_id: str, evidence_id: str, relation_id: str, reason: str = None
    ) -> Dict[str, Any]:
        """Detach an evidence from one person-property relation, keeping the evidence.

        Endpoint: DELETE /api/v1/Surveys/{surveyId}/evidence/{evidenceId}/unlink-from-relation/{relationId}
        Exact inverse of link_evidence_to_relation. Survey must be in Draft. The
        evidence and its links to other relations are untouched; if this was the
        relation's last evidence the backend clears its hasEvidence flag.
        """
        if not survey_id or not evidence_id or not relation_id:
            raise ValueError("survey_id, evidence_id, and relation_id are required")
        endpoint = f"/v1/Surveys/{survey_id}/evidence/{evidence_id}/unlink-from-relation/{relation_id}"
        params = {"reason": reason} if reason else None
        logger.info(f"Unlinking evidence {evidence_id} from relation {relation_id}")
        try:
            result = self._request("DELETE", endpoint, params=params)
        except Exception as e:
            # Idempotent: the backend returns 404 when no active link exists
            # between this evidence and relation. That is the desired end state,
            # so treat it as success rather than surfacing an error.
            if getattr(e, "status_code", None) == 404:
                logger.info(
                    f"Evidence {evidence_id} has no active link to relation "
                    f"{relation_id}; treating as success"
                )
                return {"id": evidence_id, "alreadyUnlinked": True}
            raise
        logger.info(f"Evidence unlinked from relation {relation_id}")
        return result if isinstance(result, dict) else {"id": evidence_id}

    def get_survey_evidences(self, survey_id: str, evidence_type: str = None) -> List[Dict[str, Any]]:
        """Get all evidence records for a survey."""
        params = {}
        if evidence_type:
            params["evidenceType"] = evidence_type
        result = self._request("GET", f"/v2/surveys/{survey_id}/evidence", params=params)
        if isinstance(result, dict):
            items = result.get("items", [])
        else:
            items = result if isinstance(result, list) else []
        return items

    def get_relation_evidences(
        self,
        survey_id: str,
        relation_id: str,
        evidence_type: str = None,
        only_current: bool = True
    ) -> List[Dict[str, Any]]:
        """Get evidence records for a person-property relation."""
        params = {"onlyCurrentVersions": str(only_current).lower()}
        if evidence_type:
            params["evidenceType"] = evidence_type
        result = self._request(
            "GET", f"/v2/surveys/{survey_id}/relations/{relation_id}/evidences", params=params
        )
        if isinstance(result, dict):
            return result.get("items", [])
        return result if isinstance(result, list) else []

    def get_evidence_by_id(self, evidence_id: str) -> Dict[str, Any]:
        """Get evidence metadata by ID."""
        return self._request("GET", f"/v1/Surveys/evidence/{evidence_id}")

    def delete_evidence(self, survey_id: str, evidence_id: str) -> bool:
        """Soft delete a tenure evidence record."""
        self._request("DELETE", f"/v1/Surveys/{survey_id}/evidence/{evidence_id}")
        return True

    def delete_identification_document(self, survey_id: str, document_id: str) -> bool:
        """Soft delete an identification document.

        Endpoint: DELETE /api/v1/surveys/{surveyId}/evidence/identification/{documentId}
        Survey must be in Draft status; the doc's owning person must belong to a
        household whose unit is in this survey's building. 204 on success.
        """
        if not survey_id or not document_id:
            raise ValueError("survey_id and document_id are required")
        self._request(
            "DELETE",
            f"/v1/surveys/{survey_id}/evidence/identification/{document_id}",
        )
        return True

    def download_evidence(self, evidence_id: str, save_path: str) -> str:
        """Download an evidence file to disk. Tries v1 then v2 endpoints."""
        import os
        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "*/*",
            "Accept-Language": self._get_accept_language(),
        }

        # Only the v1 endpoint is supported by the backend. The v2 path
        # always returns 404 in this environment — keeping it caused noisy
        # log spam and slow fallbacks. utils.helpers.download_evidence_file
        # already retries via metadata (fileUrl / filePath) when v1 fails.
        urls = [
            f"{self.base_url}/v1/Surveys/evidence/{evidence_id}/download",
        ]

        last_error = None
        for url in urls:
            try:
                logger.info(f"[API REQ] GET {url.replace(self.base_url, '')}")
                with self._session.get(url, headers=headers, stream=True, timeout=self._download_timeout(), verify=self._verify_ssl()) as response:
                    response.raise_for_status()
                    os.makedirs(os.path.dirname(save_path), exist_ok=True)
                    with open(save_path, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                f.write(chunk)
                if os.path.getsize(save_path) > 0:
                    logger.info(f"Evidence downloaded: {evidence_id} -> {save_path}")
                    return save_path
            except requests.exceptions.HTTPError as e:
                status_code = e.response.status_code if e.response is not None else 0
                body = ""
                try:
                    body = e.response.text[:200] if e.response is not None else ""
                except Exception:
                    pass
                logger.warning(f"Download failed {status_code} {url.replace(self.base_url, '')} — {body}")
                last_error = e
                continue
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                logger.error(f"Network error during download: {e}")
                raise NetworkException(message=str(e), original_error=e)

        if last_error:
            status_code = last_error.response.status_code if last_error.response is not None else 0
            raise ApiException(message=str(last_error), status_code=status_code)
        raise ApiException(message=f"No download URL succeeded for {evidence_id}", status_code=404)

    def evidence_file_exists(self, evidence_id: str) -> Optional[bool]:
        """Ask whether the server still has an evidence's file, without downloading it.

        Returns False only when the API itself answers that the file is gone (or
        empty), and None when the answer is unclear. Raises NetworkException
        when the server cannot be reached.
        """
        self._ensure_valid_token()
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "*/*",
            "Accept-Language": self._get_accept_language(),
        }
        url = f"{self.base_url}/v1/Surveys/evidence/{evidence_id}/download"
        try:
            # stream=True: only the headers are read, the body is never fetched
            with self._session.get(
                url, headers=headers, stream=True,
                timeout=(self._CONNECT_TIMEOUT, self._READ_TIMEOUT),
                verify=self._verify_ssl(),
            ) as response:
                if response.status_code == 200:
                    return response.headers.get("Content-Length") != "0"
                if response.status_code == 404 and "json" in response.headers.get("Content-Type", ""):
                    return False
                logger.warning(f"Evidence file check for {evidence_id}: HTTP {response.status_code}")
                return None
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            raise NetworkException(message=str(e), original_error=e)

    def _convert_person_to_api_format_with_household(self, person_data: Dict[str, Any], survey_id: str, household_id: str) -> Dict[str, Any]:
        """Convert person data to API format for household-scoped endpoint."""
        import re
        from datetime import datetime

        def get_value(snake_key: str, camel_key: str, default=None):
            return person_data.get(snake_key) or person_data.get(camel_key) or default

        birth_date = get_value('birth_date', 'dateOfBirth', '')
        date_of_birth = None
        if birth_date:
            if 'T' not in str(birth_date):
                date_of_birth = f"{birth_date}T00:00:00Z"
            else:
                date_of_birth = str(birth_date)

        father_name = get_value('father_name', 'fatherNameArabic', '')
        if not father_name.strip():
            father_name = '-'

        mother_name = get_value('mother_name', 'motherNameArabic', '')
        if not mother_name.strip():
            mother_name = '-'

        email = get_value('email', 'email', '')
        if email and not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            email = ''

        gender = get_value('gender', 'gender', None)
        nationality = get_value('nationality', 'nationality', None)
        # Note: person_role (owner/tenant) is RelationType, NOT RelationshipToHead.
        # RelationshipToHead is household role (head/spouse/child) - different enum.
        # Don't send relationship_type as relationshipToHead to avoid enum mismatch.

        api_data = {
            "surveyId": survey_id,
            "householdId": household_id,
            "familyNameArabic": get_value('last_name', 'familyNameArabic', ''),
            "firstNameArabic": get_value('first_name', 'firstNameArabic', ''),
            "fatherNameArabic": father_name,
            "motherNameArabic": mother_name,
            "nationalId": get_value('national_id', 'nationalId', ''),
            "gender": int(gender) if gender else None,
            "nationality": int(nationality) if nationality else None,
            "dateOfBirth": date_of_birth,
            "email": email,
            "mobileNumber": get_value('phone', 'mobileNumber', ''),
            "phoneNumber": get_value('landline', 'phoneNumber', ''),
        }
        return {k: v for k, v in api_data.items() if v is not None}

    def _convert_relation_to_api_format(
        self,
        relation_data: Dict[str, Any],
        survey_id: str,
        unit_id: str
    ) -> Dict[str, Any]:
        """Convert relation data to API format (LinkPersonToPropertyUnitCommand).

        New claim flows should provide claim_type. Legacy callers may still
        provide rel_type for backward compatibility.
        """
        claim_type = relation_data.get('claim_type')
        rel_type = relation_data.get('rel_type')

        claim_type_int = None
        relation_type_int = None

        if isinstance(claim_type, int):
            claim_type_int = claim_type
        elif isinstance(rel_type, int):
            relation_type_int = rel_type
        else:
            raise ValueError(
                "link_person_to_unit requires claim_type or rel_type"
            )

        occupancy_type = (
            relation_data.get('contract_type')
            or relation_data.get('occupancy_type', None)
        )

        if isinstance(occupancy_type, int) and occupancy_type > 0:
            occupancy_type_int = occupancy_type
        else:
            occupancy_type_int = None

        ownership_share_raw = relation_data.get('ownership_share', None)

        if ownership_share_raw is not None and ownership_share_raw > 0:
            ownership_share_value = ownership_share_raw
        else:
            ownership_share_value = None

        has_evidence = relation_data.get('has_documents', False)

        api_data = {
            "surveyId": survey_id,
            "personId": relation_data.get('person_id', ''),
            "propertyUnitId": unit_id,
            "hasEvidence": has_evidence,
        }

        if claim_type_int is not None:
            api_data["claimType"] = claim_type_int
        else:
            api_data["relationType"] = relation_type_int

        if occupancy_type_int:
            api_data["occupancyType"] = occupancy_type_int

        if ownership_share_value is not None:
            api_data["ownershipShare"] = ownership_share_value

        contract_details = (
            relation_data.get('evidence_desc', '')
            or relation_data.get('contract_details', '')
        )

        if contract_details:
            api_data["contractDetails"] = contract_details

        notes = relation_data.get('notes', '')

        if notes:
            api_data["notes"] = notes

        if relation_data.get('is_contact'):
            api_data["isContact"] = True

        return api_data
    def _convert_person_to_api_format(self, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Convert person data to API format matching CreatePersonCommand schema."""
        def get_value(snake_key: str, camel_key: str, default=None):
            return person_data.get(snake_key) or person_data.get(camel_key) or default

        gender = get_value('gender', 'gender', None)
        nationality = get_value('nationality', 'nationality', None)

        birth_date = get_value('birth_date', 'dateOfBirth', '')
        date_of_birth = None
        if birth_date:
            if 'T' not in str(birth_date):
                date_of_birth = f"{birth_date}T00:00:00Z"
            else:
                date_of_birth = str(birth_date)

        api_data = {
            "familyNameArabic": get_value('last_name', 'familyNameArabic', ''),
            "firstNameArabic": get_value('first_name', 'firstNameArabic', ''),
            "fatherNameArabic": get_value('father_name', 'fatherNameArabic', '-'),
            "motherNameArabic": get_value('mother_name', 'motherNameArabic', '-'),
            "nationalId": get_value('national_id', 'nationalId', ''),
            "gender": int(gender) if gender else None,
            "nationality": int(nationality) if nationality else None,
            "dateOfBirth": date_of_birth,
            "email": get_value('email', 'email', ''),
            "mobileNumber": get_value('phone', 'mobileNumber', ''),
            "phoneNumber": get_value('landline', 'phoneNumber', ''),
        }
        return {k: v for k, v in api_data.items() if v is not None}

    def create_survey(self, survey_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new survey."""
        api_data = self._convert_survey_to_api_format(survey_data)
        logger.info(f"Creating survey for building: {api_data.get('buildingId', 'N/A')}")
        result = self._request("POST", "/v1/Surveys", json_data=api_data)
        logger.info(f"Survey created: {result.get('id', 'N/A')}")
        return result

    def create_office_survey(self, survey_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new office survey."""
        api_data = self._convert_survey_to_api_format(survey_data)
        logger.info(f"Creating office survey for building: {api_data.get('buildingId', 'N/A')}")
        result = self._request("POST", "/v1/Surveys/office", json_data=api_data)
        logger.info(f"Office survey created: {result.get('id', 'N/A')}")
        return result

    def create_contact_person(self, survey_id: str, person_data: Dict[str, Any]) -> Dict[str, Any]:
        """Set the contact person for an office survey."""
        if not survey_id:
            raise ValueError("survey_id is required")

        import re as _re

        father_name = person_data.get("father_name_ar", "").strip()
        if not father_name:
            father_name = "-"

        mother_name = person_data.get("mother_name_ar", "").strip()
        if not mother_name:
            mother_name = "-"

        api_data: Dict[str, Any] = {
            "command": "CreateContactPerson",
            "firstNameArabic":  person_data.get("first_name_ar", "").strip(),
            "fatherNameArabic": father_name,
            "familyNameArabic": person_data.get("last_name_ar", "").strip(),
            "motherNameArabic": mother_name,
        }

        if person_data.get("national_id"):
            api_data["nationalId"] = person_data["national_id"].strip()

        gender = person_data.get("gender")
        if gender is not None:
            try:
                api_data["gender"] = int(gender)
            except (ValueError, TypeError):
                pass

        nationality = person_data.get("nationality")
        if nationality is not None:
            try:
                api_data["nationality"] = int(nationality)
            except (ValueError, TypeError):
                pass

        birth_date = (person_data.get("birth_date") or "").strip()
        if birth_date:
            api_data["dateOfBirth"] = f"{birth_date}T00:00:00Z" if "T" not in birth_date else birth_date
        elif person_data.get("birth_year"):
            api_data["dateOfBirth"] = f"{person_data['birth_year']}-01-01T00:00:00Z"

        email = person_data.get("email", "").strip()
        if email and _re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            api_data["email"] = email

        if person_data.get("phone"):
            api_data["mobileNumber"] = person_data["phone"].strip()
        if person_data.get("landline"):
            api_data["phoneNumber"] = person_data["landline"].strip()

        endpoint = f"/v1/Surveys/{survey_id}/contact-person"
        logger.info(f"Setting contact person for survey {survey_id}")
        result = self._request("POST", endpoint, json_data=api_data, timeout_override=60)
        logger.info(f"Contact person set: {result.get('id', 'N/A')}")
        return result

    def get_contact_person(self, survey_id: str) -> Optional[Dict[str, Any]]:
        """Fetch the contact person for a survey."""
        if not survey_id:
            return None
        endpoint = f"/v1/Surveys/{survey_id}/contact-person"
        return self._request("GET", endpoint)

    def set_contact_point(self, survey_id: str, person_id: str) -> Dict[str, Any]:
        """Make an existing person of the survey its contact point (draft only).

        POST /v1/Surveys/{id}/contact-point {personId}; the previous contact
        point stays in the survey as a normal person.
        """
        if not survey_id or not person_id:
            raise ValueError("survey_id and person_id are required")
        endpoint = f"/v1/Surveys/{survey_id}/contact-point"
        return self._request("POST", endpoint, {"personId": person_id})

    def get_office_surveys(
        self,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        building_id: Optional[str] = None,
        clerk_id: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        reference_code: Optional[str] = None,
        contact_person_name: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_direction: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get paginated list of office surveys."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if status:
            params["status"] = status
        if building_id:
            params["buildingId"] = building_id
        if clerk_id:
            params["clerkId"] = clerk_id
        if from_date:
            params["fromDate"] = from_date
        if to_date:
            params["toDate"] = to_date
        if reference_code:
            params["referenceCode"] = reference_code
        if contact_person_name:
            params["contactPersonName"] = contact_person_name
        if sort_by:
            params["sortBy"] = sort_by
        if sort_direction:
            params["sortDirection"] = sort_direction
        return self._request("GET", "/v1/Surveys/office", params=params)

    def get_office_survey_detail(self, survey_id: str) -> Dict[str, Any]:
        """Get full office survey detail."""
        if not survey_id:
            raise ValueError("survey_id is required")
        return self._request("GET", f"/v1/Surveys/office/{survey_id}")

    def delete_survey(self, survey_id: str) -> bool:
        """Delete a survey."""
        if not survey_id:
            raise ValueError("survey_id is required")
        self._request("DELETE", f"/v1/Surveys/office/{survey_id}")
        logger.info(f"Survey {survey_id} deleted")
        return True

    def finalize_office_survey(self, survey_id: str, finalize_options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Process claims for an office survey."""
        if not survey_id:
            raise ValueError("survey_id is required")

        api_data = {
            "surveyId": survey_id,
            "finalNotes": "",
            "durationMinutes": 10,
            "autoCreateClaim": True,
            "caseStatus": 1
        }

        if finalize_options:
            if 'finalNotes' in finalize_options:
                api_data['finalNotes'] = finalize_options['finalNotes'] or ""
            if 'durationMinutes' in finalize_options:
                api_data['durationMinutes'] = finalize_options['durationMinutes'] or 10
            if 'autoCreateClaim' in finalize_options:
                api_data['autoCreateClaim'] = finalize_options['autoCreateClaim']
            if 'caseStatus' in finalize_options:
                api_data['caseStatus'] = finalize_options['caseStatus']
        logger.info(f"Processing claims for office survey {survey_id}")
        result = self._request("POST", f"/v1/Surveys/office/{survey_id}/process-claims", json_data=api_data)
        logger.info(f"Office survey claims processed successfully")
        return result

    def finalize_survey_status(self, survey_id: str) -> Dict[str, Any]:
        """Finalize an office survey."""
        if not survey_id:
            raise ValueError("survey_id is required")

        logger.info(f"Finalizing office survey {survey_id}")
        result = self._request("POST", f"/v1/Surveys/office/{survey_id}/finalize")
        logger.info(f"Office survey finalized successfully")
        return result

    def cancel_survey(self, survey_id: str, reason: str) -> Dict[str, Any]:
        """Cancel a draft survey."""
        if not survey_id:
            raise ValueError("survey_id is required")
        payload = {"surveyId": survey_id, "reason": reason}
        logger.info(f"Cancelling survey {survey_id}")
        result = self._request("POST", f"/v1/Surveys/{survey_id}/cancel", json_data=payload)
        logger.info(f"Survey {survey_id} cancelled")
        return result

    def revert_survey_to_draft(self, survey_id: str, reason: str) -> Dict[str, Any]:
        """Revert a Finalized survey back to Draft. Admin/DataManager only.

        Endpoint: POST /v1/Surveys/{id}/revert-to-draft
        Permission: Surveys_EditAll
        """
        if not survey_id:
            raise ValueError("survey_id is required")
        payload = {"reason": reason}
        logger.info(f"Reverting survey {survey_id} to draft")
        result = self._request("POST", f"/v1/Surveys/{survey_id}/revert-to-draft", json_data=payload)
        logger.info(f"Survey {survey_id} reverted to draft")
        return result

    def mark_survey_obstructed(self, survey_id: str) -> Dict[str, Any]:
        """Mark a Draft survey as Obstructed.

        Endpoint: POST /v1/Surveys/{id}/mark-as-obstructed
        """
        if not survey_id:
            raise ValueError("survey_id is required")
        logger.info(f"Marking survey {survey_id} as obstructed")
        result = self._request("POST", f"/v1/Surveys/{survey_id}/mark-as-obstructed")
        logger.info(f"Survey {survey_id} marked as obstructed")
        return result

    def resume_obstructed_survey(self, survey_id: str) -> Dict[str, Any]:
        """Resume an Obstructed survey back to Draft.

        Endpoint: POST /v1/Surveys/{id}/resume
        """
        if not survey_id:
            raise ValueError("survey_id is required")
        logger.info(f"Resuming obstructed survey {survey_id}")
        result = self._request("POST", f"/v1/Surveys/{survey_id}/resume")
        logger.info(f"Survey {survey_id} resumed")
        return result

    # ── Case endpoints ──────────────────────────────────────────────

    def get_cases(
        self,
        building_code: str = "",
        unit_identifier: str = "",
        building_id: str = "",
        status: int = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        """List cases with filtering.

        Endpoint: GET /v1/Cases
        Permission: Claims_ViewAll (1000)
        """
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if building_code:
            params["buildingCode"] = building_code
        if unit_identifier:
            params["unitIdentifier"] = unit_identifier
        if building_id:
            params["buildingId"] = building_id
        if status is not None:
            params["status"] = status
        return self._request("GET", "/v1/Cases", params=params)

    def get_case_by_id(self, case_id: str) -> Dict[str, Any]:
        """Get full case details by ID.

        Endpoint: GET /v1/Cases/{id}
        Returns: Full CaseDto with surveyIds, claimIds, personPropertyRelationCount
        """
        if not case_id:
            raise ValueError("case_id is required")
        return self._request("GET", f"/v1/Cases/{case_id}")

    def get_case_by_property_unit(self, property_unit_id: str) -> Optional[Dict[str, Any]]:
        """Get case for a specific property unit.

        Endpoint: GET /v1/Cases/by-property-unit/{propertyUnitId}
        Returns: CaseDto or None (204 = no case exists yet)
        """
        if not property_unit_id:
            raise ValueError("property_unit_id is required")
        try:
            return self._request("GET", f"/v1/Cases/by-property-unit/{property_unit_id}")
        except ApiException as e:
            if e.status_code == 204:
                return None
            raise

    def set_case_editable(self, case_id: str, is_editable: bool) -> None:
        """Toggle the editable flag on a case. Admin/DataManager only.

        Endpoint: PUT /v1/Cases/{id}/editable
        Permission: Claims_Transition (1011)
        """
        if not case_id:
            raise ValueError("case_id is required")
        self._request("PUT", f"/v1/Cases/{case_id}/editable", json_data={"isEditable": is_editable})
        logger.info(f"Case {case_id} editable set to {is_editable}")

    # ── End Case endpoints ────────────────────────────────────────

    def save_draft_to_backend(self, survey_id: str, draft_data: Dict[str, Any] = None) -> Dict[str, Any]:
        """Save survey progress as draft on backend."""
        if not survey_id:
            raise ValueError("survey_id is required")

        api_data = {"surveyId": survey_id}
        if draft_data:
            field_map = {
                "property_unit_id": "propertyUnitId",
                "gps_coordinates": "gpsCoordinates",
                "interviewee_name": "intervieweeName",
                "interviewee_relationship": "intervieweeRelationship",
                "notes": "notes",
                "duration_minutes": "durationMinutes",
            }
            for snake_key, camel_key in field_map.items():
                val = draft_data.get(snake_key) or draft_data.get(camel_key)
                if val is not None:
                    api_data[camel_key] = val

        logger.info(f"Saving draft to backend for survey {survey_id}")
        result = self._request("PUT", f"/v1/Surveys/{survey_id}/draft", json_data=api_data)
        logger.info(f"Draft saved to backend for survey {survey_id}")
        return result

    def _convert_survey_to_api_format(self, survey_data: Dict[str, Any]) -> Dict[str, Any]:
        """Convert survey data to API format (camelCase).

        API Schema (CreateOfficeSurveyCommand):
            buildingId: uuid (REQUIRED)
            surveyDate: datetime ISO 8601 (REQUIRED)
            inPersonVisit: boolean (REQUIRED)
            propertyUnitId: uuid (optional)
            intervieweeName, intervieweeRelationship, notes,
            officeLocation, registrationNumber, appointmentReference,
            contactPhone, contactEmail: string (optional)
        """
        def get_value(snake_key: str, camel_key: str, default=None):
            return survey_data.get(snake_key) or survey_data.get(camel_key) or default

        api_data = {
            "buildingId": get_value('building_uuid', 'buildingId', None),
            "surveyDate": get_value('survey_date', 'surveyDate'),
            "inPersonVisit": survey_data.get('inPersonVisit', True),
            "propertyUnitId": get_value('property_unit_id', 'propertyUnitId'),
            "intervieweeName": get_value('interviewee_name', 'intervieweeName'),
            "intervieweeRelationship": get_value('interviewee_relationship', 'intervieweeRelationship'),
            "notes": get_value('notes', 'notes'),
            "officeLocation": get_value('office_location', 'officeLocation'),
            "registrationNumber": get_value('registration_number', 'registrationNumber'),
            "contactPhone": get_value('contact_phone', 'contactPhone'),
            "contactEmail": get_value('contact_email', 'contactEmail'),
        }
        return {k: v for k, v in api_data.items() if v is not None and v != ''}

    def get_governorates(self) -> List[Dict[str, Any]]:
        """Get all governorates."""
        return self._request("GET", "/v1/administrative-divisions/governorates")

    def get_districts(
        self,
        governorate_code: Optional[str] = None,
        governorate_pcode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get districts. Filters by raw code or OCHA pCode (e.g. "SY02")."""
        params = {}
        if governorate_pcode:
            params["governoratePCode"] = governorate_pcode
        elif governorate_code:
            params["governorateCode"] = governorate_code
        return self._request("GET", "/v1/administrative-divisions/districts", params=params)

    def get_sub_districts(
        self,
        governorate_code: Optional[str] = None,
        district_code: Optional[str] = None,
        governorate_pcode: Optional[str] = None,
        district_pcode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get sub-districts. Filters by raw codes or OCHA pCodes."""
        params = {}
        if district_pcode:
            params["districtPCode"] = district_pcode
        elif governorate_pcode:
            params["governoratePCode"] = governorate_pcode
        else:
            if governorate_code:
                params["governorateCode"] = governorate_code
            if district_code:
                params["districtCode"] = district_code
        return self._request("GET", "/v1/administrative-divisions/sub-districts", params=params)

    def get_communities(
        self,
        governorate_code: Optional[str] = None,
        district_code: Optional[str] = None,
        sub_district_code: Optional[str] = None,
        governorate_pcode: Optional[str] = None,
        district_pcode: Optional[str] = None,
        sub_district_pcode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get communities. Filters by raw codes or OCHA pCodes."""
        params = {}
        if sub_district_pcode:
            params["subDistrictPCode"] = sub_district_pcode
        elif district_pcode:
            params["districtPCode"] = district_pcode
        elif governorate_pcode:
            params["governoratePCode"] = governorate_pcode
        else:
            if governorate_code:
                params["governorateCode"] = governorate_code
            if district_code:
                params["districtCode"] = district_code
            if sub_district_code:
                params["subDistrictCode"] = sub_district_code
        return self._request("GET", "/v1/administrative-divisions/communities", params=params)

    def get_neighborhoods_by_bounds(self, sw_lat: float, sw_lng: float, ne_lat: float, ne_lng: float) -> List[Dict[str, Any]]:
        """
        Get neighborhoods visible in map viewport.

        Args:
            sw_lat: Southwest corner latitude
            sw_lng: Southwest corner longitude
            ne_lat: Northeast corner latitude
            ne_lng: Northeast corner longitude

        Returns:
            List of neighborhoods with boundaries (WKT format)
        """
        params = {"swLat": sw_lat, "swLng": sw_lng, "neLat": ne_lat, "neLng": ne_lng}
        logger.info(f"Fetching neighborhoods in viewport: [{sw_lat:.4f},{sw_lng:.4f} - {ne_lat:.4f},{ne_lng:.4f}]")
        result = self._request("GET", "/v2/neighborhoods/by-bounds", params=params)
        neighborhoods = result.get("items", []) if isinstance(result, dict) else result
        logger.info(f"Fetched {len(neighborhoods)} neighborhoods")
        return neighborhoods

    def get_neighborhood_by_point(self, latitude: float, longitude: float) -> Optional[Dict[str, Any]]:
        """
        Get neighborhood containing a given point (reverse geocoding).

        Args:
            latitude: Point latitude
            longitude: Point longitude

        Returns:
            Neighborhood data or None if point is outside all neighborhoods
        """
        params = {"latitude": latitude, "longitude": longitude}
        logger.debug(f"Finding neighborhood at ({latitude:.6f}, {longitude:.6f})")

        try:
            neighborhood = self._request("GET", "/v1/Neighborhoods/by-point", params=params)
            if neighborhood:
                logger.info(f"Found neighborhood: {neighborhood.get('nameArabic', 'N/A')}")
            return neighborhood
        except Exception as e:
            logger.warning(f"No neighborhood found at ({latitude}, {longitude}): {e}")
            return None

    def get_neighborhoods(
        self,
        governorate_code: Optional[str] = None,
        district_code: Optional[str] = None,
        subdistrict_code: Optional[str] = None,
        community_code: Optional[str] = None,
        governorate_pcode: Optional[str] = None,
        district_pcode: Optional[str] = None,
        sub_district_pcode: Optional[str] = None,
        community_pcode: Optional[str] = None,
        neighborhood_pcode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Get neighborhoods with optional hierarchy filters.

        Filters accept raw codes OR OCHA pCodes (server resolves either).
        The deepest pCode supplied is sufficient.
        """
        params = {}
        # Prefer the deepest pCode available
        if neighborhood_pcode:
            params["neighborhoodPCode"] = neighborhood_pcode
        elif community_pcode:
            params["communityPCode"] = community_pcode
        elif sub_district_pcode:
            params["subDistrictPCode"] = sub_district_pcode
        elif district_pcode:
            params["districtPCode"] = district_pcode
        elif governorate_pcode:
            params["governoratePCode"] = governorate_pcode
        else:
            if governorate_code:
                params["governorateCode"] = governorate_code
            if district_code:
                params["districtCode"] = district_code
            if subdistrict_code:
                params["subDistrictCode"] = subdistrict_code
            if community_code:
                params["communityCode"] = community_code

        # Cache only the unfiltered full list (common hot path from _resolve_address_names)
        if not params and self._neighborhoods_cache is not None:
            return self._neighborhoods_cache

        logger.info(f"Fetching neighborhoods with filters: {params or 'none'}")
        result = self._request("GET", "/v2/neighborhoods", params=params)
        neighborhoods = result.get("items", []) if isinstance(result, dict) else result
        logger.info(f"Fetched {len(neighborhoods)} neighborhoods")

        if not params:
            self._neighborhoods_cache = neighborhoods

        return neighborhoods

    def get_neighborhood_by_code(self, full_code: str) -> Optional[Dict[str, Any]]:
        """
        Get neighborhood by full 12-digit composite code.

        Args:
            full_code: 12-digit composite code (GGDDSSCCCCNNN)

        Returns:
            Neighborhood data or None if not found
        """
        try:
            neighborhood = self._request("GET", f"/v1/Neighborhoods/{full_code}")
            if neighborhood:
                logger.info(f"Found neighborhood: {neighborhood.get('nameArabic', 'N/A')}")
            return neighborhood
        except Exception as e:
            logger.warning(f"Neighborhood not found: {full_code}")
            return None

    def get_persons(
        self,
        search: Optional[str] = None,
        national_id: Optional[str] = None,
        household_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 50
    ) -> Dict[str, Any]:
        """
        Get persons list with optional filters.

        Endpoint: GET /v1/Persons
        """
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if search:
            params["search"] = search
        if national_id:
            params["nationalId"] = national_id
        if household_id:
            params["householdId"] = household_id
        logger.info(f"Fetching persons with filters: {params}")
        return self._request("GET", "/v1/Persons", params=params) or {}

    def get_person_by_id(self, person_id: str) -> Optional[Dict[str, Any]]:
        """Get a single person by UUID."""
        from services.exceptions import ApiException
        try:
            return self._request("GET", f"/v1/Persons/{person_id}")
        except ApiException as e:
            if e.status_code == 404:
                logger.warning(f"Person {person_id} not found (404)")
                return None
            raise

    def get_households(
        self,
        unit_id: Optional[str] = None,
        building_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 50
    ) -> Dict[str, Any]:
        """Get households list with optional filters."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if unit_id:
            params["propertyUnitId"] = unit_id
        if building_id:
            params["buildingId"] = building_id
        logger.info(f"Fetching households with filters: {params}")
        return self._request("GET", "/v1/Households", params=params) or {}

    def get_claims_summaries(
        self,
        claim_status: Optional[int] = None,
        claim_source: Optional[int] = None,
        created_by_user_id: Optional[str] = None,
        survey_visit_id: Optional[str] = None,
        building_code: Optional[str] = None,
        page: int = 1,
        page_size: int = 30,
    ) -> List[Dict[str, Any]]:
        """Get claim summaries for list pages."""
        params = {
            "page": page,
            "pageSize": page_size,
        }
        if claim_status is not None:
            params["caseStatus"] = claim_status
        if claim_source is not None:
            params["claimSource"] = claim_source
        if created_by_user_id:
            params["createdByUserId"] = created_by_user_id
        if survey_visit_id:
            params["surveyVisitId"] = survey_visit_id
        if building_code:
            params["buildingCode"] = building_code

        logger.info(f"Fetching claims summaries with filters: {params or 'none'}")
        result = self._request("GET", "/v2/claims/summaries", params=params)

        if isinstance(result, dict):
            summaries = result.get("items", [])
        elif isinstance(result, list):
            summaries = result
        else:
            summaries = []

        # Fallback: if backend ignores pagination, slice locally
        if len(summaries) > page_size:
            start = (page - 1) * page_size
            summaries = summaries[start:start + page_size]

        logger.info(f"Fetched {len(summaries)} claim summaries")
        return summaries

    def get_claims(
        self,
        status: Optional[int] = None,
        priority: Optional[int] = None,
        property_unit_id: Optional[str] = None,
        primary_claimant_id: Optional[str] = None,
        has_conflicts: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """Get all claims with filters."""
        params = {}
        if status is not None:
            params["CaseStatus"] = status
        if priority is not None:
            params["Priority"] = priority
        if property_unit_id:
            params["PropertyUnitId"] = property_unit_id
        if primary_claimant_id:
            params["PrimaryClaimantId"] = primary_claimant_id
        if has_conflicts is not None:
            params["HasConflicts"] = str(has_conflicts).lower()

        logger.info(f"Fetching claims with filters: {params or 'none'}")
        result = self._request("GET", "/v1/Claims", params=params)
        if isinstance(result, list):
            claims = result
        elif isinstance(result, dict):
            claims = result.get("items", result.get("data", []))
        else:
            claims = []
        logger.info(f"Fetched {len(claims)} claims")
        return claims

    def get_claim_by_id(self, claim_id: str) -> Dict[str, Any]:
        """Get full claim details by ID."""
        if not claim_id:
            raise ValueError("claim_id is required")

        logger.info(f"Fetching claim details: {claim_id}")
        result = self._request("GET", f"/v1/Claims/{claim_id}")
        logger.info(f"Fetched claim: {result.get('claimNumber', 'N/A')}")
        return result

    def get_claim_by_number(self, claim_number: str) -> Dict[str, Any]:
        """Get claim by claim number."""
        if not claim_number:
            raise ValueError("claim_number is required")
        return self._request("GET", f"/v1/Claims/by-number/{claim_number}")

    def delete_claim(self, claim_id: str) -> bool:
        """Delete a claim."""
        if not claim_id:
            raise ValueError("claim_id is required")
        self._request("DELETE", f"/v1/Claims/{claim_id}")
        logger.info(f"Claim {claim_id} deleted")
        return True

    def update_claim(self, claim_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """Update an existing claim."""
        if not claim_id:
            raise ValueError("claim_id is required")
        payload = {"claimId": claim_id, **update_data}
        logger.info(f"Updating claim: {claim_id}")
        return self._request("PUT", f"/v1/Claims/{claim_id}", json_data=payload)

    def submit_claim(self, claim_id: str, user_id: str) -> Dict[str, Any]:
        """Submit claim for processing."""
        return self._request("PUT", f"/v1/Claims/{claim_id}/submit",
                             json_data={"claimId": claim_id, "submittedByUserId": user_id})

    def verify_claim(self, claim_id: str, user_id: str, notes: str = "") -> Dict[str, Any]:
        """Verify claim."""
        return self._request("PUT", f"/v1/Claims/{claim_id}/verify",
                             json_data={"claimId": claim_id, "verifiedByUserId": user_id,
                                        "verificationNotes": notes})

    def assign_claim(self, claim_id: str, user_id: str,
                     target_date: Optional[str] = None) -> Dict[str, Any]:
        """Assign claim to case officer."""
        payload = {"claimId": claim_id, "assignToUserId": user_id}
        if target_date:
            payload["targetCompletionDate"] = target_date
        return self._request("PUT", f"/v1/Claims/{claim_id}/assign", json_data=payload)

    def get_all_users(
        self,
        page: int = 1,
        page_size: int = 100,
        role: Optional[str] = None,
        is_active: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Get all users with optional filters."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if role:
            params["role"] = role
        if is_active is not None:
            params["isActive"] = is_active
        return self._request("GET", "/v1/Users", params=params) or {}

    def get_user(self, user_id: str) -> Dict[str, Any]:
        """Get user by ID."""
        return self._request("GET", f"/v1/Users/{user_id}") or {}

    def create_user(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new user."""
        return self._request("POST", "/v1/Users", data) or {}

    def update_user(self, user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Update a user."""
        return self._request("PUT", f"/v1/Users/{user_id}", data) or {}

    def delete_user(self, user_id: str) -> None:
        """Delete a user."""
        self._request("DELETE", f"/v1/Users/{user_id}")

    def activate_user(self, user_id: str) -> Dict[str, Any]:
        """Activate a user."""
        return self._request("PUT", f"/v1/Users/{user_id}/activate") or {}

    def deactivate_user(self, user_id: str) -> Dict[str, Any]:
        """Deactivate a user."""
        return self._request("PUT", f"/v1/Users/{user_id}/deactivate") or {}

    def unlock_user(self, user_id: str) -> Dict[str, Any]:
        """Unlock a user account."""
        return self._request("PUT", f"/v1/Users/{user_id}/unlock") or {}

    def admin_change_user_password(self, user_id: str, new_password: str) -> Dict[str, Any]:
        """Change a user's password (admin)."""
        return self._request("POST", "/v1/Auth/change-password", {
            "userId": user_id,
            "newPassword": new_password,
            "confirmPassword": new_password,
        }) or {}

    def grant_user_permissions(self, user_id: str, permissions: Dict[str, Any]) -> Dict[str, Any]:
        """Grant permissions to a user."""
        return self._request("POST", f"/v1/Users/{user_id}/permissions", permissions) or {}

    def revoke_user_permission(self, user_id: str, permission: str) -> None:
        """DELETE /v1/Users/{id}/permissions/{permission}"""
        self._request("DELETE", f"/v1/Users/{user_id}/permissions/{permission}")

    def get_vocabulary_terms(self, vocab_name: str) -> Dict[str, Any]:
        """GET /v1/Vocabularies/{name}"""
        return self._request("GET", f"/v1/Vocabularies/{vocab_name}") or {}

    def create_vocabulary(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """POST /v1/Vocabularies"""
        return self._request("POST", "/v1/Vocabularies", data) or {}

    def create_vocabulary_term(self, vocab_name: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """POST /v1/Vocabularies/{name}/terms"""
        return self._request("POST", f"/v1/Vocabularies/{vocab_name}/terms", data) or {}

    def update_vocabulary_term(self, vocab_name: str, code: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """PUT /v1/Vocabularies/{name}/terms/{code}"""
        return self._request("PUT", f"/v1/Vocabularies/{vocab_name}/terms/{code}", data) or {}

    def activate_vocabulary_term(self, vocab_name: str, code: str) -> Dict[str, Any]:
        """PATCH /v1/Vocabularies/{name}/terms/{code}/activate"""
        return self._request("PATCH", f"/v1/Vocabularies/{vocab_name}/terms/{code}/activate") or {}

    def deactivate_vocabulary_term(self, vocab_name: str, code: str) -> Dict[str, Any]:
        """PATCH /v1/Vocabularies/{name}/terms/{code}/deactivate"""
        return self._request("PATCH", f"/v1/Vocabularies/{vocab_name}/terms/{code}/deactivate") or {}

    def export_vocabularies(self) -> Any:
        """GET /v1/Vocabularies/export"""
        return self._request("GET", "/v1/Vocabularies/export")

    def import_vocabularies(self, data: Any) -> Dict[str, Any]:
        """POST /v1/Vocabularies/import"""
        return self._request("POST", "/v1/Vocabularies/import", data) or {}

    def import_upload(self, file_path: str) -> Dict[str, Any]:
        """
        Upload a .uhc package for import.
        Performs integrity checks (checksum, signature, vocabulary compatibility).

        Args:
            file_path: Path to the .uhc file

        Returns:
            Package metadata with ID

        Endpoint: POST /api/v1/import/upload
        """
        import os
        import mimetypes
        import requests

        file_name = os.path.basename(file_path)
        mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        # Use self.base_url, not self.config.base_url: reset_api_client() updates
        # self.base_url on a server switch but never touches the original config,
        # so config.base_url goes stale. Targeting it sent the current server's
        # token to the previous server → JWT signature failure (IDX10503) → 401.
        url = f"{self.base_url}/v1/import/upload"
        headers = self._headers()
        headers.pop("Content-Type", None)

        req_id = uuid.uuid4().hex[:8]
        logger.info(f"Uploading import package: {file_name}")
        # import_upload bypasses _request, so emit the same SRV-DIAG line here.
        logger.info(
            f"[SRV-DIAG] [UPLOAD {req_id}] singleton_id={id(self)} base_url={self.base_url} "
            f"token=({_token_diag(self.access_token)})"
        )
        try:
            with open(file_path, "rb") as f:
                files = {"file": (file_name, f, mime_type)}
                response = self._session.post(
                    url, files=files, headers=headers,
                    timeout=self._upload_timeout(), verify=self._verify_ssl()
                )
            response.raise_for_status()
            result = response.json() if response.text else {}
            logger.info(f"Import package uploaded: {result}")
            return result
        except requests.exceptions.HTTPError as e:
            response_data = None
            # NOTE: ``requests.Response.__bool__`` is False for any 4xx/5xx
            # status, so ``if e.response`` collapses a real error response to
            # the ``else 0`` branch and we lose the HTTP status (the very
            # thing the caller switches on). Always compare with ``is not
            # None`` here.
            resp = e.response
            if resp is not None:
                try:
                    response_data = resp.json()
                except Exception:
                    pass
            upload_status = resp.status_code if resp is not None else 0
            logger.warning(
                f"[SRV-DIAG] [UPLOAD {req_id}] ERR {upload_status} base_url={self.base_url} "
                f"token=({_token_diag(self.access_token)}) | Response: {response_data}"
            )
            upload_api_msg = (response_data.get("message") or response_data.get("title") or str(e)) if response_data else str(e)
            raise ApiException(
                status_code=resp.status_code if resp is not None else 0,
                message=upload_api_msg,
                response_data=response_data
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            raise NetworkException(message=str(e), original_error=e)

    def get_import_packages(
        self,
        page: int = 1,
        page_size: int = 20,
        status_filter: Optional[str] = None
    ) -> Dict[str, Any]:
        """List all import packages with optional filtering."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if status_filter:
            params["status"] = status_filter
        return self._request("GET", "/v1/import/packages", params=params)

    def get_import_package(self, package_id: str) -> Dict[str, Any]:
        """Get import package details by ID."""
        return self._request("GET", f"/v1/import/packages/{package_id}")

    def stage_import_package(self, package_id: str) -> Dict[str, Any]:
        """Trigger staging and row-level validation. Long blocking call; no client-side retry."""
        logger.info(f"Staging import package: {package_id}")
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/stage",
            disable_retry=True,
            timeout_override=300,
        )

    def get_validation_report(self, package_id: str) -> Dict[str, Any]:
        """Get the current validation report for a package."""
        return self._request("GET", f"/v1/import/packages/{package_id}/validation-report")

    def get_staged_entities(self, package_id: str) -> List[Dict[str, Any]]:
        """Get all staged entities for a package."""
        return self._request("GET", f"/v1/import/packages/{package_id}/staged-entities")

    def detect_duplicates(self, package_id: str) -> Dict[str, Any]:
        """Trigger duplicate detection. State-changing; no client-side retry."""
        logger.info(f"Detecting duplicates for package: {package_id}")
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/detect-duplicates",
            disable_retry=True,
        )

    def approve_import_package(self, package_id: str) -> Dict[str, Any]:
        """Approve staging records for commit. State-changing; no client-side retry."""
        logger.info(f"Approving import package: {package_id}")
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/approve",
            json_data={"packageId": package_id},
            disable_retry=True,
        )

    def commit_import_package(self, package_id: str) -> Dict[str, Any]:
        """Commit approved staging records to production tables.

        State-changing and slow; client-side retry is disabled to avoid sending
        a second commit if the backend succeeded but the response was delayed
        (which the server then rejects with 409 Conflict because the package
        is already in 'Completed' state).
        """
        logger.info(f"Committing import package: {package_id}")
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/commit",
            json_data={"packageId": package_id},
            disable_retry=True,
            timeout_override=300,
        )

    def get_commit_report(self, package_id: str) -> Dict[str, Any]:
        """Get the commit report for an import package."""
        return self._request("GET", f"/v1/import/packages/{package_id}/commit-report")

    def reset_commit(self, package_id: str, reason: str = "") -> Dict[str, Any]:
        """Reset a package back to ReadyToCommit status.

        Backend requires both packageId and a non-empty Reason (used for
        the audit trail); missing either returns 400 with a field-level
        validation error.
        """
        logger.info(f"Resetting commit for package: {package_id}")
        body = {
            "packageId": package_id,
            "Reason": reason or "",
        }
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/reset-commit",
            json_data=body,
            disable_retry=True,
        )

    def cancel_import_package(self, package_id: str, reason: str = "Cancelled by user") -> Dict[str, Any]:
        """Cancel an active import package. State-changing; no client-side retry."""
        logger.info(f"Cancelling import package: {package_id}")
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/cancel",
            json_data={"packageId": package_id, "reason": reason},
            disable_retry=True,
        )

    def quarantine_import_package(self, package_id: str, reason: str = "") -> Dict[str, Any]:
        """Quarantine a suspicious import package. State-changing; no client-side retry."""
        logger.info(f"Quarantining import package: {package_id}")
        body = {
            "importPackageId": package_id,
            "reason": reason,
        }
        return self._request(
            "POST",
            f"/v1/import/packages/{package_id}/quarantine",
            json_data=body,
            disable_retry=True,
        )

    def uncancel_import_package(
        self, package_id: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Restore a Cancelled import package to its pre-cancellation status.

        Returns the full ImportPackageDto; caller should route the user based
        on the `status` field (backend decides where to resume).
        """
        if not package_id:
            raise ValueError("package_id is required")
        # Backend uses [FromBody] — always send a body even when reason is empty.
        payload = {"reason": (reason or "")[:1000]}
        logger.info(f"Uncancelling import package: {package_id}")
        return self._request(
            "POST", f"/v1/import/packages/{package_id}/uncancel",
            json_data=payload,
        )

    def get_quarantine_report(self, package_id: str) -> Dict[str, Any]:
        """Get a structured report explaining why a package is quarantined."""
        if not package_id:
            raise ValueError("package_id is required")
        return self._request(
            "GET", f"/v1/import/packages/{package_id}/quarantine-report"
        )

    def get_reconciliation_queue(
        self,
        entity_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        """List records committed via Keep-Separate that need later reconciliation.

        Persons whose National ID was cleared and property units whose
        identifier was suffixed. Read-only; pageSize applies per entity type.
        """
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if entity_type:
            params["entityType"] = entity_type
        return self._request(
            "GET", "/v1/import/reconciliation-queue", params=params
        )

    def get_conflicts(
        self,
        page: int = 1,
        page_size: int = 20,
        conflict_type: Optional[str] = None,
        status: Optional[str] = None,
        priority: Optional[str] = None,
        import_package_id: Optional[str] = None,
        assigned_to_user_id: Optional[str] = None,
        is_escalated: Optional[bool] = None,
        is_overdue: Optional[bool] = None,
        sort_by: Optional[str] = None,
        sort_descending: bool = True,
    ) -> Dict[str, Any]:
        """List conflict resolution queue with filtering."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if conflict_type:
            params["conflictType"] = conflict_type
        if status:
            params["status"] = status
        if priority:
            params["priority"] = priority
        if import_package_id:
            params["importPackageId"] = import_package_id
        if assigned_to_user_id:
            params["assignedToUserId"] = assigned_to_user_id
        if is_escalated is not None:
            params["isEscalated"] = is_escalated
        if is_overdue is not None:
            params["isOverdue"] = is_overdue
        if sort_by:
            params["sortBy"] = sort_by
        params["sortDescending"] = sort_descending
        return self._request("GET", "/v1/conflicts", params=params)

    def get_conflicts_summary(self) -> Dict[str, Any]:
        """Get aggregate conflict counts for dashboard."""
        return self._request("GET", "/v1/conflicts/summary")

    def get_property_duplicates(
        self, page: int = 1, page_size: int = 20
    ) -> Dict[str, Any]:
        """Get property duplicate conflicts."""
        params = {"page": page, "pageSize": page_size}
        return self._request("GET", "/v1/conflicts/property-duplicates", params=params)

    def get_person_duplicates(
        self, page: int = 1, page_size: int = 20
    ) -> Dict[str, Any]:
        """Get person duplicate conflicts."""
        params = {"page": page, "pageSize": page_size}
        return self._request("GET", "/v1/conflicts/person-duplicates", params=params)

    def get_escalated_conflicts(
        self, page: int = 1, page_size: int = 20
    ) -> Dict[str, Any]:
        """Get escalated conflicts awaiting senior review."""
        params = {"page": page, "pageSize": page_size}
        return self._request("GET", "/v1/conflicts/escalated", params=params)

    def get_conflict_details(self, conflict_id: str) -> Dict[str, Any]:
        """
        Get side-by-side comparison details for a conflict.

        Endpoint: GET /api/v1/conflicts/{id}/details
        """
        return self._request("GET", f"/v1/conflicts/{conflict_id}/details")

    def get_conflict_document_comparison(self, conflict_id: str) -> Dict[str, Any]:
        """
        Get document comparison for a conflict.

        Endpoint: GET /api/v1/conflicts/{id}/document-comparison
        """
        return self._request("GET", f"/v1/conflicts/{conflict_id}/document-comparison")

    def merge_conflict(
        self, conflict_id: str, master_record_id: str, justification: str = ""
    ) -> Dict[str, Any]:
        """
        Merge duplicate records (choose master record).

        Endpoint: POST /api/v1/conflicts/{id}/merge
        """
        body = {"masterRecordId": master_record_id, "reason": justification}
        return self._request("POST", f"/v1/conflicts/{conflict_id}/merge", json_data=body)

    def keep_separate_conflict(
        self, conflict_id: str, justification: str = ""
    ) -> Dict[str, Any]:
        """
        Mark conflict records as intentionally separate.

        Endpoint: POST /api/v1/conflicts/{id}/keep-separate
        """
        body = {"reason": justification}
        return self._request("POST", f"/v1/conflicts/{conflict_id}/keep-separate", json_data=body)

    def resolve_conflict(
        self, conflict_id: str, resolution_type: str = "", justification: str = ""
    ) -> Dict[str, Any]:
        """
        General conflict resolution.

        Endpoint: POST /api/v1/conflicts/{id}/resolve
        """
        body = {"resolutionType": resolution_type, "reason": justification}
        return self._request("POST", f"/v1/conflicts/{conflict_id}/resolve", json_data=body)

    def escalate_conflict(
        self, conflict_id: str, justification: str = ""
    ) -> Dict[str, Any]:
        """
        Escalate conflict to supervisor for review.

        Endpoint: POST /api/v1/conflicts/{id}/escalate
        """
        body = {"reason": justification}
        return self._request("POST", f"/v1/conflicts/{conflict_id}/escalate", json_data=body)

    # ==================== Record history (audit trail) ====================

    def get_record_history(
        self,
        path_segment: str,
        record_id: str,
        page_number: int = 1,
        page_size: int = 50,
        include_related: bool = True,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Change history of a building, property unit, person or claim, newest first.

        Endpoint: GET /api/v1/{Buildings|PropertyUnits|Persons|Claims}/{id}/history
        `from_date` / `to_date` are UTC ISO strings.
        """
        params: Dict[str, Any] = {
            "pageNumber": page_number,
            "pageSize": page_size,
            "includeRelated": "true" if include_related else "false",
        }
        if from_date:
            params["fromDate"] = from_date
        if to_date:
            params["toDate"] = to_date
        return self._request("GET", f"/v1/{path_segment}/{record_id}/history", params=params)

    # -- System audit log (Administrator / Data Manager: CanViewAuditLogs) --

    def get_audit_logs(self, query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        System log, newest first, paged.

        Endpoint: GET /api/v1/audit
        `query`: fromDate, toDate, usernameContains, entityType, actionType
        (one code or a list, sent as repeated parameters), actionResult,
        pageNumber, pageSize. Empty values are left out.
        """
        return self._request("GET", "/v1/audit", params=self._audit_params(query))

    def get_audit_security(self, query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Security events only, paged (the server keeps isSecuritySensitive=true).

        Endpoint: GET /api/v1/audit/security
        """
        return self._request("GET", "/v1/audit/security", params=self._audit_params(query))

    def get_audit_stats(self, from_date: Optional[str] = None, to_date: Optional[str] = None,
                        top_users_limit: int = 5) -> Dict[str, Any]:
        """
        Totals over a window: by action type, by result, unique users, top users.

        Endpoint: GET /api/v1/audit/stats
        """
        params: Dict[str, Any] = {"topUsersLimit": top_users_limit}
        if from_date:
            params["fromDate"] = from_date
        if to_date:
            params["toDate"] = to_date
        return self._request("GET", "/v1/audit/stats", params=params)

    def get_entity_audit_log(self, entity_type: str, entity_id: str) -> List[Dict[str, Any]]:
        """
        Every system-log entry of one record, no paging.

        Endpoint: GET /api/v1/audit/entity/{type}/{id}
        """
        data = self._request("GET", f"/v1/audit/entity/{entity_type}/{entity_id}")
        return data if isinstance(data, list) else []

    @staticmethod
    def _audit_params(query: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        for key, value in (query or {}).items():
            if value is None or value == "" or value == []:
                continue
            params[key] = [str(v) for v in value] if isinstance(value, (list, tuple)) else value
        return params

_api_client_instance: Optional[TRRCMSApiClient] = None


def get_api_client(config: Optional[ApiConfig] = None) -> Optional[TRRCMSApiClient]:
    """
    الحصول على instance واحد من ApiClient (Singleton).

    The cached client is rebuilt if the configured API base URL has changed
    since it was created (e.g. user updated `data/settings.json` via the
    in-app settings panel after login was first invoked). Without this,
    URL changes only take effect after a full app restart, which causes
    confusing "wrong credentials" failures when the cached client is still
    pointing at a stale URL.

    Args:
        config: تكوين API (يُستخدم فقط في المرة الأولى)

    Returns:
        TRRCMSApiClient instance
    """
    global _api_client_instance

    rebuilt = False
    if _api_client_instance is not None and config is None:
        try:
            from app.config import get_api_base_url
            current_url = get_api_base_url().rstrip('/')
            if _api_client_instance.base_url != current_url:
                logger.info(
                    f"API base URL changed ({_api_client_instance.base_url} "
                    f"-> {current_url}); rebuilding api client"
                )
                _api_client_instance = None
        except Exception as e:
            logger.debug(f"Could not check api base url drift: {e}")

    if _api_client_instance is None:
        if config is None:
            config = ApiConfig()
        _api_client_instance = TRRCMSApiClient(config)
        rebuilt = True

    if rebuilt:
        logger.info(
            f"[SRV-DIAG] get_api_client rebuilt singleton_id={id(_api_client_instance)} "
            f"base_url={_api_client_instance.base_url}"
        )

    return _api_client_instance


def reset_api_client():
    """إعادة تعيين الـ API client بعد تبديل سيرفر.

    يُحدِّث الـ instance الموجودة مكانياً (URL جديد + مسح tokens وsession وcaches)
    بدل تصفير المؤشّر العامّ. هذا متعمَّد: صفحات وdialogs الـ wizard تُمسك مراجع
    `self._api_service = get_api_client()` المخزَّنة عند `__init__`؛ لو صفّرنا
    المؤشّر، تلك المراجع تظلّ تُشير لـ instance قديمة بـ base_url قديم وtokens
    قديمة → 403/خلط بين السيرفرين. الحلّ: نُبقي نفس الـ instance، نقلب محتواها
    على السيرفر الجديد.
    """
    global _api_client_instance
    if _api_client_instance is None:
        return
    try:
        from app.config import get_api_base_url
        new_url = get_api_base_url().rstrip('/')
        old_url = _api_client_instance.base_url
        old_id = id(_api_client_instance)
        # Drop the previous server's keyring entry so a future rebuild for that
        # URL cannot silently revive a logged-out session. The new server's
        # entry (if any) is independently scoped.
        try:
            _clear_refresh_token(old_url)
        except Exception:
            pass
        try:
            _api_client_instance._session.close()
        except Exception:
            pass
        _api_client_instance.base_url = new_url
        # Keep the embedded config in sync so anything reading config.base_url
        # cannot target the previous server after an in-place switch.
        try:
            _api_client_instance.config.base_url = new_url
        except Exception:
            pass
        _api_client_instance._is_ngrok = "ngrok" in new_url.lower()
        _api_client_instance.access_token = None
        _api_client_instance.refresh_token = None
        _api_client_instance.token_expires_at = None
        _api_client_instance.refresh_token_expires_at = None
        _api_client_instance._neighborhoods_cache = None
        _api_client_instance._login_failures = 0
        _api_client_instance._login_cooldown_until = None
        _api_client_instance._session_expired_flag = False
        _api_client_instance._last_network_error_time = None
        _api_client_instance._session = requests.Session()
        logger.info(
            f"[SRV-DIAG] reset_api_client {old_url} -> {new_url} singleton_id={old_id} "
            f"(in-place; old keyring entry cleared)"
        )
        _retry = Retry(
            total=2, connect=1, read=0, status=0, other=2,
            backoff_factor=0.5, allowed_methods=None, raise_on_status=False,
        )
        _adapter = HTTPAdapter(max_retries=_retry, pool_connections=10, pool_maxsize=10)
        _api_client_instance._session.mount("http://", _adapter)
        _api_client_instance._session.mount("https://", _adapter)
        if not _api_client_instance._verify_ssl():
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        logger.info(
            f"API client reset in-place for {new_url} "
            f"(verify_ssl={_api_client_instance._verify_ssl()}, all tokens cleared)"
        )
    except Exception as e:
        logger.error(f"reset_api_client failed: {e}")
        _api_client_instance = None
