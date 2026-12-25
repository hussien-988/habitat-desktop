# -*- coding: utf-8 -*-
"""
Utility helper functions.
"""

from datetime import datetime, date
from typing import Optional, Union
import locale


def format_date(
    value: Optional[Union[datetime, date, str]],
    format_str: str = "%d/%m/%Y"
) -> str:
    """
    Format a date value for display.

    Args:
        value: Date, datetime, or ISO string
        format_str: Output format string

    Returns:
        Formatted date string or empty string
    """
    if value is None:
        return ""

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value

    if isinstance(value, (datetime, date)):
        return value.strftime(format_str)

    return str(value)


def format_datetime(
    value: Optional[Union[datetime, str]],
    format_str: str = "%d/%m/%Y %H:%M"
) -> str:
    """
    Format a datetime value for display.

    Args:
        value: Datetime or ISO string
        format_str: Output format string

    Returns:
        Formatted datetime string or empty string
    """
    if value is None:
        return ""

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value

    if isinstance(value, datetime):
        return value.strftime(format_str)

    return str(value)


def format_number(value: Optional[Union[int, float]], decimals: int = 0) -> str:
    """
    Format a number with thousands separator.

    Args:
        value: Number to format
        decimals: Decimal places

    Returns:
        Formatted number string
    """
    if value is None:
        return ""

    try:
        if decimals == 0:
            return f"{int(value):,}"
        else:
            return f"{float(value):,.{decimals}f}"
    except (ValueError, TypeError):
        return str(value)


def format_arabic_number(value: Optional[Union[int, float]]) -> str:
    """
    Format a number using Arabic-Indic numerals.

    Args:
        value: Number to format

    Returns:
        Number string with Arabic-Indic numerals
    """
    if value is None:
        return ""

    arabic_digits = "٠١٢٣٤٥٦٧٨٩"
    latin_digits = "0123456789"

    num_str = str(value)
    result = ""

    for char in num_str:
        if char in latin_digits:
            result += arabic_digits[int(char)]
        else:
            result += char

    return result


def truncate_text(text: str, max_length: int = 50, suffix: str = "...") -> str:
    """
    Truncate text to a maximum length.

    Args:
        text: Text to truncate
        max_length: Maximum length
        suffix: Suffix to add when truncated

    Returns:
        Truncated text
    """
    if not text or len(text) <= max_length:
        return text

    return text[:max_length - len(suffix)] + suffix


def sanitize_filename(filename: str) -> str:
    """
    Sanitize a filename by removing invalid characters.

    Args:
        filename: Original filename

    Returns:
        Sanitized filename
    """
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        filename = filename.replace(char, "_")
    return filename


def file_name_from_disposition(header: str) -> str:
    """The file name in a Content-Disposition header, or an empty string."""
    from email.message import Message
    message = Message()
    message["Content-Disposition"] = header or "attachment"
    return message.get_filename() or ""


def sniff_file_extension(path: str) -> Optional[str]:
    """Detect a file's extension from its magic bytes.

    The building-documents server reports an unreliable mimeType (often
    application/octet-stream → a useless ".bin"), so the real type is read from
    the file content. Covers the formats expected here, mostly phone images.
    Returns an extension like ".jpg" or None if unrecognized.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError:
        return None
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"%PDF":
        return ".pdf"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:2] == b"BM":
        return ".bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tiff"
    if head[4:8] == b"ftyp" and head[8:12] in (
        b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1",
    ):
        return ".heic"
    return None


def parse_building_id(building_id: str) -> dict:
    """
    Parse a 17-digit building ID into components.

    Accepts both formats:
    - Dashed: "02-00-00-001-001-00001"
    - Continuous (server format): "02000000100100001"

    Returns:
        Dictionary with parsed components, or {"error": ...} on invalid input.
    """
    if not building_id:
        return {"error": "Empty building ID"}

    # Strip dashes — server stores 17 contiguous digits
    bid = building_id.replace("-", "")

    if len(bid) != 17 or not bid.isdigit():
        return {"error": "Invalid building ID format"}

    return {
        "governorate_code": bid[0:2],
        "district_code":    bid[2:4],
        "subdistrict_code": bid[4:6],
        "community_code":   bid[6:9],
        "neighborhood_code": bid[9:12],
        "building_number":  bid[12:17],
    }


def generate_building_id(
    governorate: str,
    district: str,
    subdistrict: str,
    community: str,
    neighborhood: str,
    building: str,
) -> str:
    """
    Generate a dashed building ID from raw admin codes.

    All arguments are required — no Aleppo-specific defaults.
    For the contiguous 17-digit form used by the API, drop the dashes.

    Returns:
        Dashed string: "02-00-00-001-001-00001"
    """
    return f"{governorate}-{district}-{subdistrict}-{community}-{neighborhood}-{building}"


def _is_absolute_local_path(path: str) -> bool:
    """Return True if path is an absolute local filesystem path (Windows or Unix)."""
    import os
    p = path.replace("\\", "/")
    return os.path.isabs(path) or (len(p) > 1 and p[1] == ":")


def _get_server_root(base_url: str) -> str:
    """Strip /api suffix from base_url to get the static-files server root."""
    b = base_url.rstrip("/")
    if b.endswith("/api"):
        return b[:-4]
    idx = b.find("/api/")
    if idx != -1:
        return b[:idx]
    return b


def build_static_url(file_path_val: str, base_url: str) -> str:
    """Build {serverRoot}/{filePath} where serverRoot = base_url minus /api.
    Returns empty string for absolute local paths."""
    if not file_path_val:
        return ""
    if file_path_val.startswith(("http://", "https://")):
        return file_path_val
    if _is_absolute_local_path(file_path_val):
        return ""
    fp = file_path_val.replace("\\", "/").lstrip("/")
    return f"{_get_server_root(base_url)}/{fp}"


def download_static_file(file_path_val: str, file_name: str) -> Optional[str]:
    """Download a file via {serverRoot}/{filePath}. Returns local cache path or None.
    If filePath is an absolute local path that exists on disk, returns it directly."""
    import os, tempfile, logging
    import requests as _requests
    _logger = logging.getLogger(__name__)
    if not file_path_val:
        return None
    if _is_absolute_local_path(file_path_val):
        if os.path.exists(file_path_val):
            return file_path_val
        _logger.warning(f"Local filePath not found on disk: {file_path_val}")
        return None
    from services.api_client import get_api_client
    api = get_api_client()
    api._ensure_valid_token()
    url = build_static_url(file_path_val, api.base_url)
    if not url:
        return None
    cache_dir = os.path.join(tempfile.gettempdir(), "trrcms_evidence")
    os.makedirs(cache_dir, exist_ok=True)
    safe_name = sanitize_filename(file_name) if file_name else file_path_val.replace("/", "_")
    save_path = os.path.join(cache_dir, safe_name)
    if os.path.exists(save_path) and os.path.getsize(save_path) > 0:
        return save_path
    headers = {"Authorization": f"Bearer {api.access_token}", "Accept": "*/*"}
    from app.config import should_verify_ssl
    try:
        resp = _requests.get(url, headers=headers, timeout=30, verify=should_verify_ssl(url))
        resp.raise_for_status()
        with open(save_path, "wb") as f:
            f.write(resp.content)
        if os.path.getsize(save_path) > 0:
            return save_path
    except Exception as e:
        _logger.warning(f"Static file download failed {url}: {e}")
    return None


def cached_evidence_path(evidence_id: str, file_name: str) -> str:
    """Where download_evidence_file keeps its local copy of an evidence."""
    import os, tempfile
    safe_name = sanitize_filename(file_name) if file_name else evidence_id
    return os.path.join(
        tempfile.gettempdir(), "trrcms_evidence", f"{evidence_id}_{safe_name}"
    )


def download_evidence_file(evidence_id: str, file_name: str) -> Optional[str]:
    """Download evidence file to temp dir using multiple strategies. Returns local path or None."""
    if not evidence_id:
        return None
    import os, logging
    _logger = logging.getLogger(__name__)

    save_path = cached_evidence_path(evidence_id, file_name)
    os.makedirs(os.path.dirname(save_path), exist_ok=True)

    if os.path.exists(save_path) and os.path.getsize(save_path) > 0:
        return save_path

    from services.api_client import get_api_client
    api = get_api_client()
    api._ensure_valid_token()

    try:
        api.download_evidence(evidence_id, save_path)
        if os.path.exists(save_path) and os.path.getsize(save_path) > 0:
            return save_path
    except Exception as e:
        _logger.warning(f"Direct download failed for {evidence_id}: {e}")

    try:
        meta = api.get_evidence_by_id(evidence_id)
        if meta:
            file_url = (meta.get("fileUrl") or meta.get("blobUrl")
                        or meta.get("url") or meta.get("downloadUrl"))
            file_path_val = meta.get("filePath")

            import requests as _requests
            auth_headers = {
                "Authorization": f"Bearer {api.access_token}",
                "Accept": "*/*"
            }

            if file_url and file_url.startswith("http"):
                try:
                    from app.config import should_verify_ssl
                    resp = _requests.get(file_url, headers=auth_headers, timeout=(api._CONNECT_TIMEOUT, api._DOWNLOAD_READ_TIMEOUT), verify=should_verify_ssl(file_url))
                    resp.raise_for_status()
                    with open(save_path, 'wb') as f:
                        f.write(resp.content)
                    if os.path.getsize(save_path) > 0:
                        return save_path
                except Exception:
                    pass

            if file_path_val:
                if _is_absolute_local_path(file_path_val):
                    if os.path.exists(file_path_val):
                        return file_path_val
                else:
                    static_url = build_static_url(file_path_val, api.base_url)
                    if static_url:
                        try:
                            from app.config import should_verify_ssl
                            resp = _requests.get(static_url, headers=auth_headers, timeout=(api._CONNECT_TIMEOUT, api._DOWNLOAD_READ_TIMEOUT), verify=should_verify_ssl(static_url))
                            resp.raise_for_status()
                            with open(save_path, 'wb') as f:
                                f.write(resp.content)
                            if os.path.getsize(save_path) > 0:
                                return save_path
                        except Exception as exc:
                            _logger.warning(f"Static filePath download failed {static_url}: {exc}")
    except Exception as e:
        _logger.warning(f"Metadata download failed for {evidence_id}: {e}")

    _logger.warning(f"All download strategies failed for evidence {evidence_id}")
    return None


def download_identification_document_file(
    person_id: str, document_id: str, file_name: str
) -> Optional[str]:
    """Cached download of an identification document via the new endpoint.

    Uses GET /v1/persons/{personId}/identification-documents/{documentId}/download.
    Mirrors download_evidence_file's caching: writes to TEMP/trrcms_iddocs and
    short-circuits on subsequent calls when the cached file is present.
    Returns the local path on success, or None on failure.
    """
    if not person_id or not document_id:
        return None
    import os, tempfile, logging
    _logger = logging.getLogger(__name__)

    cache_dir = os.path.join(tempfile.gettempdir(), "trrcms_iddocs")
    os.makedirs(cache_dir, exist_ok=True)
    safe_name = sanitize_filename(file_name) if file_name else document_id
    save_path = os.path.join(cache_dir, f"{document_id}_{safe_name}")

    if os.path.exists(save_path) and os.path.getsize(save_path) > 0:
        return save_path

    from services.api_client import get_api_client
    api = get_api_client()
    try:
        if api.download_identification_document(person_id, document_id, save_path):
            return save_path
    except Exception as e:
        _logger.warning(
            f"download_identification_document_file failed "
            f"(person={person_id}, doc={document_id}): {e}"
        )
    return None


def download_building_document_file(document_id: str, file_name: str = "") -> Optional[str]:
    """Download a building document to a temp cache and return an openable path.

    Uses GET /v1/building-documents/{id}/download. The server's mimeType is
    unreliable (often application/octet-stream), so the real type is detected
    from the downloaded bytes and the cached file is given the matching
    extension — guaranteeing the OS opens it with the right app. Cached by
    document_id to avoid re-downloading. The server's file name, then
    ``file_name``, give the extension when the content can't be sniffed (Office
    files, for example). Returns the path or None.
    """
    if not document_id:
        return None
    import os, glob, tempfile, logging
    _logger = logging.getLogger(__name__)

    cache_dir = os.path.join(tempfile.gettempdir(), "trrcms_building_docs")
    os.makedirs(cache_dir, exist_ok=True)

    # Cache hit: a previously downloaded "{id}.{ext}" with content.
    for cached in glob.glob(os.path.join(cache_dir, f"{document_id}.*")):
        if cached.endswith(".part"):
            continue
        try:
            if os.path.getsize(cached) > 0:
                return cached
        except OSError:
            pass

    raw_path = os.path.join(cache_dir, f"{document_id}.part")
    from services.api_client import get_api_client
    api = get_api_client()
    response_info = {}
    try:
        if not api.download_building_document(document_id, raw_path, response_info):
            return None
    except Exception as e:
        _logger.warning(
            f"download_building_document_file failed (doc={document_id}): {e}"
        )
        return None

    if not (os.path.exists(raw_path) and os.path.getsize(raw_path) > 0):
        return None

    ext = (
        sniff_file_extension(raw_path)
        or os.path.splitext(sanitize_filename(response_info.get("file_name") or ""))[1]
        or os.path.splitext(sanitize_filename(file_name or ""))[1]
        or ".bin"
    )
    final_path = os.path.join(cache_dir, f"{document_id}{ext}")
    try:
        os.replace(raw_path, final_path)
    except OSError:
        final_path = raw_path
    return final_path


def validate_coordinates(lat: float, lon: float) -> bool:
    """
    Validate latitude and longitude values.

    Args:
        lat: Latitude
        lon: Longitude

    Returns:
        True if valid
    """
    return -90 <= lat <= 90 and -180 <= lon <= 180


def format_gps_coordinates(lat, lon) -> str:
    """
    Format coordinates for display/printing as "lat, lon" with 6 decimals.

    Args:
        lat: Latitude (number or numeric string)
        lon: Longitude (number or numeric string)

    Returns:
        "36.202400, 37.133300", or "" when either value is missing/invalid
    """
    try:
        return f"{float(lat):.6f}, {float(lon):.6f}"
    except (TypeError, ValueError):
        return ""


def birth_year_of(value) -> Optional[int]:
    """
    Year of a stored date of birth.

    The desktop shows and edits only the year of birth: mobile packages
    carry the year alone, which the server stores as January 1st.

    Args:
        value: "1990-05-12", "1990-05-12T00:00:00Z", "1990" or 1990

    Returns:
        1990, or None when missing/invalid (including the 0001-01-01 placeholder)
    """
    head = str(value or "").strip()[:4]
    if len(head) != 4 or not head.isdigit():
        return None
    year = int(head)
    return year if year > 1 else None


def birth_date_for_year(year: Optional[int], original=None) -> str:
    """
    Date of birth to save from a year-only input.

    Keeps the original date when its year is unchanged, so a full date
    entered earlier isn't reset to January 1st.

    Args:
        year: Year picked in the form
        original: Date of birth the form was loaded with

    Returns:
        "YYYY-MM-DD", or "" when no year
    """
    if not year:
        return ""
    original_date = str(original or "").strip()[:10]
    if (birth_year_of(original_date) == year and len(original_date) == 10
            and original_date[4] == "-" and original_date[7] == "-"):
        return original_date
    return f"{int(year):04d}-01-01"


def is_aleppo_region(lat: float, lon: float) -> bool:
    """
    Check if coordinates are within Aleppo region bounds.

    Args:
        lat: Latitude
        lon: Longitude

    Returns:
        True if within Aleppo bounds
    """
    from app.config import Config
    return (Config.MAP_BOUNDS_MIN_LAT <= lat <= Config.MAP_BOUNDS_MAX_LAT and
            Config.MAP_BOUNDS_MIN_LNG <= lon <= Config.MAP_BOUNDS_MAX_LNG)


def build_hierarchical_address(
    building_obj=None,
    unit_obj=None,
    separator: str = " - ",
    include_unit: bool = True
) -> str:
    """
    Build hierarchical address from building and unit objects.

    Single source of truth for address formatting.
    Reusable across all components (cards, steps, forms).
    Format: "حلب - المنطقة - الناحية - الحي - رقم البناء - رقم الوحدة"

    Args:
        building_obj: Building model object with location attributes
        unit_obj: Optional unit model object for unit number
        separator: Separator between address parts (default: " - ")
        include_unit: Whether to include unit number (default: True)

    Returns:
        Formatted hierarchical address string

    Example:
        >>> build_hierarchical_address(building, unit)
        "حلب - مدينة حلب - حلب المركز - الجميلية - 01-01-01-001-001-00001 - 12"
    """
    address_parts = []

    if building_obj:
        # Add governorate (حلب) - code 01
        if hasattr(building_obj, 'governorate_name_ar') and building_obj.governorate_name_ar:
            address_parts.append(building_obj.governorate_name_ar)

        # Add district (المنطقة) - code 01
        if hasattr(building_obj, 'district_name_ar') and building_obj.district_name_ar:
            address_parts.append(building_obj.district_name_ar)

        # Add subdistrict (الناحية) - code 01
        if hasattr(building_obj, 'subdistrict_name_ar') and building_obj.subdistrict_name_ar:
            address_parts.append(building_obj.subdistrict_name_ar)

        # Add neighborhood (الحي) - code 001
        if hasattr(building_obj, 'neighborhood_name_ar') and building_obj.neighborhood_name_ar:
            address_parts.append(building_obj.neighborhood_name_ar)

        # Add building NUMBER only (last 5 digits: 00001) - NOT full building_id
        # Because we converted codes to names, only show the unique building number
        if hasattr(building_obj, 'building_number') and building_obj.building_number:
            address_parts.append(building_obj.building_number)
        elif hasattr(building_obj, 'building_id') and building_obj.building_id:
            # Fallback: extract last 5 digits from building_id
            # building_id format: 17 digits without dashes (01010100200302518)
            bid = building_obj.building_id.replace("-", "")
            building_number = bid[-5:] if len(bid) >= 5 else bid
            address_parts.append(building_number)

    # Add unit number if requested and available (رقم الوحدة)
    if include_unit and unit_obj:
        unit_number = None
        if hasattr(unit_obj, 'unit_number') and unit_obj.unit_number:
            unit_number = unit_obj.unit_number
        elif hasattr(unit_obj, 'apartment_number') and unit_obj.apartment_number:
            unit_number = unit_obj.apartment_number

        if unit_number:
            address_parts.append(str(unit_number))

    # Join with separator or return fallback
    return separator.join(address_parts) if address_parts else "عنوان البناء"
