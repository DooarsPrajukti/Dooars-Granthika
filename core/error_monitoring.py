"""Centralized, sanitized error capture, classification, and critical alert throttling."""

from __future__ import annotations

import hashlib
import logging
import re
import traceback
import uuid
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger("core.error_monitoring")

SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "pwd",
    "otp",
    "token",
    "secret",
    "key_secret",
    "webhook_secret",
    "razorpay",
    "signature",
    "authorization",
    "cookie",
    "csrf",
    "api_key",
    "access_key",
    "private_key",
    "cvv",
    "card_number",
    "pin",
)

_SECRET_TEXT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:password|passwd|otp|secret|token|signature|rzp_(?:test|live)_[A-Za-z0-9]+|api_key)\s*[:=]\s*['\"]?)([^'\",\s&}]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"rzp_(?:test|live)_[A-Za-z0-9]{8,}", re.IGNORECASE), "[REDACTED_KEY]"),
]


def _is_sensitive_key(key: str) -> bool:
    lowered = str(key or "").strip().lower()
    return any(tok in lowered for tok in SENSITIVE_KEY_TOKENS)


def sanitize_text(text: Any, max_len: int = 4000) -> str:
    value = "" if text is None else str(text)
    for pattern, repl in _SECRET_TEXT_PATTERNS:
        value = pattern.sub(repl, value)
    if len(value) > max_len:
        return value[: max_len - 12] + "...[trimmed]"
    return value


def sanitize_value(value: Any, key: str = "", depth: int = 0) -> Any:
    if _is_sensitive_key(key):
        return "[REDACTED]"
    if depth >= 4:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        out = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 40:
                out["_truncated"] = True
                break
            out[str(k)] = sanitize_value(v, key=str(k), depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_value(item, key=key, depth=depth + 1) for item in value[:25]]
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return sanitize_text(value, max_len=500)


def generate_error_id() -> str:
    stamp = timezone.now().strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"ERR-{stamp}-{suffix}"


def resolve_error_module(request=None) -> str:
    if request is None:
        return "core"
    resolver = getattr(request, "resolver_match", None)
    if resolver is not None:
        ns = getattr(resolver, "namespace", "") or ""
        if ns:
            return ns.split(":")[0][:80]
        app_name = getattr(resolver, "app_name", "") or ""
        if app_name:
            return app_name.split(":")[0][:80]
    path = (getattr(request, "path", "") or "/").lstrip("/")
    first = path.split("/", 1)[0].lower()
    mapping = {
        "books": "books",
        "members": "members",
        "transactions": "transactions",
        "finance": "finance",
        "reports": "reports",
        "dashboard": "dashboards",
        "subscriptions": "subscriptions",
        "superuser": "superuser",
        "portal": "portal",
        "api": "api",
        "authentication": "accounts",
        "admin": "admin",
    }
    return mapping.get(first, "core")


def resolve_error_tenant(request):
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return None
    try:
        return user.library
    except Exception:
        pass
    try:
        member = user.member_profile
        return member.owner.library
    except Exception:
        return None


def classify_severity(status_code: int, error_type: str = "", url: str = "") -> str:
    code = int(status_code or 500)
    et = (error_type or "").lower()
    if code >= 500 or "operationalerror" in et or "databaseerror" in et or "integrityerror" in et:
        return "critical"
    if "razorpay" in (url or "").lower() or "payment" in et or code in (401, 403, 409, 429):
        return "high"
    if code == 404:
        return "low"
    if code >= 400:
        return "medium"
    return "medium"


def _extract_request_meta(request) -> dict:
    if request is None:
        return {}
    query_params = sanitize_value(dict(getattr(request, "GET", {}) or {}))
    post_keys = [
        k if not _is_sensitive_key(k) else "[REDACTED_FIELD]"
        for k in list((getattr(request, "POST", {}) or {}).keys())[:30]
    ]
    meta = {
        "query_params": query_params,
        "post_keys": post_keys,
        "content_type": str(getattr(request, "content_type", "") or "")[:120],
        "remote_addr": str(request.META.get("REMOTE_ADDR", "") or "")[:64],
        "user_agent": sanitize_text(request.META.get("HTTP_USER_AGENT", ""), max_len=200),
    }
    return meta


def notify_critical_error_throttled(log_entry) -> None:
    """Send throttled critical error alert emails to active superusers."""
    if log_entry.severity != "critical":
        return
    try:
        fingerprint = hashlib.sha256(
            f"{log_entry.status_code}:{log_entry.error_type}:{log_entry.module}:{log_entry.url}".encode("utf-8")
        ).hexdigest()[:24]
        throttle_key = f"dg_crit_err_alert_{fingerprint}"
        # Skip duplicate notifications for 5 minutes per error fingerprint
        if not cache.add(throttle_key, 1, timeout=300):
            return

        from django.contrib.auth import get_user_model
        User = get_user_model()
        recipients = list(
            User.objects.filter(is_superuser=True, is_active=True)
            .exclude(email="")
            .values_list("email", flat=True)[:10]
        )
        if not recipients:
            return
        subject = f"[Dooars Granthika][{log_entry.severity.upper()}] {log_entry.error_id} ({log_entry.status_code} {log_entry.error_type})"
        body = (
            f"Critical Error Detected\n"
            f"Error ID: {log_entry.error_id}\n"
            f"Status: {log_entry.status_code}\n"
            f"Type: {log_entry.error_type}\n"
            f"Module: {log_entry.module}\n"
            f"URL: {log_entry.request_method} {log_entry.url}\n"
            f"Environment: {log_entry.environment}\n"
            f"Request ID: {log_entry.request_id}\n"
            f"Message: {sanitize_text(log_entry.message, max_len=500)}\n"
        )
        send_mail(
            subject,
            body,
            getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@dooarsgranthika.local"),
            recipients,
            fail_silently=True,
        )
    except Exception:
        logger.exception("Critical error notification dispatch failed for %s", getattr(log_entry, "error_id", ""))


def log_system_error(
    request=None,
    exc: BaseException | None = None,
    *,
    status_code: int = 500,
    module: str = "",
    message: str = "",
    severity: str | None = None,
    extra_meta: dict | None = None,
):
    """Persist a sanitized SystemErrorLog entry safely without masking caller exceptions."""
    try:
        from core.models import SystemErrorLog

        error_id = generate_error_id()
        error_type = type(exc).__name__ if exc is not None else f"HTTP{status_code}"
        raw_message = message or (str(exc) if exc is not None else f"HTTP {status_code} error")
        safe_message = sanitize_text(raw_message, max_len=2000)

        trace = ""
        if exc is not None:
            trace = sanitize_text(
                "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
                max_len=8000,
            )

        mod = (module or resolve_error_module(request))[:80]
        url = sanitize_text(getattr(request, "get_full_path", lambda: "")() if request else "", max_len=500)
        method = str(getattr(request, "method", "") or "")[:16]
        req_id = str(getattr(request, "request_id", "") or "")[:64]
        corr_id = str(getattr(request, "correlation_id", "") or "")[:64]
        tenant = resolve_error_tenant(request)
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            user = None

        env = "development" if getattr(settings, "DEBUG", False) else "production"
        sev = severity or classify_severity(status_code, error_type, url)

        meta = _extract_request_meta(request)
        if extra_meta:
            meta["extra"] = sanitize_value(extra_meta)

        entry = SystemErrorLog.objects.create(
            error_id=error_id,
            status_code=int(status_code),
            error_type=error_type[:160],
            message=safe_message,
            module=mod,
            request_method=method,
            url=url,
            request_id=req_id,
            correlation_id=corr_id,
            library=tenant,
            user=user,
            stack_trace=trace,
            request_meta=meta,
            environment=env,
            severity=sev,
        )
        if request is not None:
            request._dg_error_logged = entry.error_id
            request._dg_last_error_id = entry.error_id
        if sev == SystemErrorLog.SEVERITY_CRITICAL:
            notify_critical_error_throttled(entry)
        return entry
    except Exception:
        logger.exception("Failed to persist SystemErrorLog (status=%s)", status_code)
        return None
