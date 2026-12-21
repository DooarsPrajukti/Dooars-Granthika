"""
core/security.py
================
Shared security helpers:
  - Cache-backed rate limiting (OTP requests, verification attempts, reminders)
  - Spreadsheet formula-injection neutralization (CSV / Excel)
  - Image & PDF magic-byte / Pillow validation
  - Safe redirect URL validation
  - Safe Content-Disposition filename sanitization
"""

from __future__ import annotations

import io
import re
from typing import Tuple

from django.core.cache import cache
from django.utils.http import url_has_allowed_host_and_scheme

# Leading characters that trigger formula execution in Excel / Calc / Sheets
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")

ALLOWED_IMAGE_FORMATS = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
}

ALLOWED_STUDY_MATERIAL_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
    ".txt", ".csv", ".md", ".rtf", ".odt", ".odp", ".ods",
    ".jpg", ".jpeg", ".png", ".webp", ".zip",
}

BLOCKED_STUDY_MATERIAL_EXTENSIONS = {
    ".html", ".htm", ".svg", ".xml", ".xhtml", ".js", ".mjs",
    ".php", ".py", ".sh", ".bat", ".cmd", ".ps1", ".exe", ".dll",
    ".msi", ".jar", ".vbs", ".scr",
}


def safe_spreadsheet_cell(value):
    """Neutralize spreadsheet formula injection for string values."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    s = str(value)
    if s and s.startswith(_FORMULA_PREFIXES):
        return "'" + s
    return s


def sanitize_filename(name: str, default: str = "download") -> str:
    """Restrict filenames used in Content-Disposition headers to safe ASCII characters."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").strip())
    cleaned = cleaned.strip("._")
    return cleaned[:120] if cleaned else default


def is_safe_redirect_url(request, url: str | None, *, allowed_prefix: str = "") -> bool:
    """Validate that a redirect target is relative / same-origin and optionally matches a prefix."""
    if not url:
        return False
    url = url.strip()
    if allowed_prefix and not (url.startswith(allowed_prefix) and not url.startswith("//")):
        return False
    return url_has_allowed_host_and_scheme(
        url=url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    )


def get_client_ip(request) -> str:
    """Return REMOTE_ADDR (do not blindly trust spoofable X-Forwarded-For)."""
    return (request.META.get("REMOTE_ADDR") or "").strip()[:64]


def check_rate_limit(key: str, *, limit: int, window_seconds: int) -> Tuple[bool, int]:
    """
    Fixed-window rate limiter backed by Django's cache.
    Returns (allowed: bool, retry_after_seconds: int).
    """
    cache_key = f"rl:{key}"
    current = cache.get(cache_key)
    if current is None:
        cache.set(cache_key, 1, timeout=window_seconds)
        return True, 0
    try:
        count = int(current)
    except (TypeError, ValueError):
        cache.set(cache_key, 1, timeout=window_seconds)
        return True, 0
    if count >= limit:
        return False, window_seconds
    try:
        cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, count + 1, timeout=window_seconds)
    return True, 0


def validate_uploaded_image(uploaded_file, *, max_bytes: int = 2 * 1024 * 1024, allowed_mimes=None):
    """
    Validate an uploaded image by actually decoding it with Pillow (never trusting
    the client Content-Type header). Returns (raw_bytes, canonical_mime) or raises ValueError.
    """
    if uploaded_file is None:
        raise ValueError("No image file provided.")
    if uploaded_file.size > max_bytes:
        mb = max_bytes / (1024 * 1024)
        raise ValueError(f"Image file must be under {mb:.0f} MB.")

    allowed = set(allowed_mimes or ("image/jpeg", "image/png", "image/webp"))
    uploaded_file.seek(0)
    raw = uploaded_file.read()
    if not raw:
        raise ValueError("Uploaded image file is empty.")

    try:
        from PIL import Image, UnidentifiedImageError

        with Image.open(io.BytesIO(raw)) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise ValueError("Uploaded file is not a valid image.") from exc
    except Exception as exc:
        # Handles PIL.Image.DecompressionBombError and other decoder errors
        raise ValueError("Uploaded image could not be verified safely.") from exc

    info = ALLOWED_IMAGE_FORMATS.get(fmt)
    if not info:
        raise ValueError("Image must be JPG, PNG, or WebP.")
    canonical_mime = info[0]
    if canonical_mime not in allowed:
        pretty = ", ".join(m.split("/")[-1].upper() for m in sorted(allowed))
        raise ValueError(f"Image must be one of: {pretty}.")

    return raw, canonical_mime


def validate_uploaded_pdf(uploaded_file, *, max_bytes: int = 5 * 1024 * 1024):
    """Validate a PDF file by magic bytes (`%PDF-`) and size. Returns (raw_bytes, 'application/pdf')."""
    if uploaded_file is None:
        raise ValueError("No PDF file provided.")
    if uploaded_file.size > max_bytes:
        mb = max_bytes / (1024 * 1024)
        raise ValueError(f"PDF file must be under {mb:.0f} MB.")
    uploaded_file.seek(0)
    raw = uploaded_file.read()
    if not raw or not raw[:5] == b"%PDF-":
        raise ValueError("Uploaded file is not a valid PDF document.")
    return raw, "application/pdf"
