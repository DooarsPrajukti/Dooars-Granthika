"""Centralized Django HTTP 400, 403, 404, and 500 handlers (HTML + JSON)."""

from __future__ import annotations

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render

from core.error_monitoring import log_system_error


def _wants_json(request) -> bool:
    if request is None:
        return False
    path = getattr(request, "path", "") or ""
    accept = request.headers.get("Accept", "") if hasattr(request, "headers") else ""
    xrw = request.headers.get("X-Requested-With", "") if hasattr(request, "headers") else ""
    return path.startswith("/api/") or "application/json" in accept or xrw == "XMLHttpRequest"


def _render_error(request, *, status_code: int, template_name: str, title: str, message: str, exc=None):
    error_id = getattr(request, "_dg_last_error_id", None) if request is not None else None
    if not error_id and request is not None:
        entry = log_system_error(
            request=request,
            exc=exc,
            status_code=status_code,
            message=message,
        )
        if entry:
            error_id = entry.error_id

    req_id = getattr(request, "request_id", "") if request is not None else ""
    corr_id = getattr(request, "correlation_id", "") if request is not None else ""

    if _wants_json(request):
        return JsonResponse(
            {
                "detail": message,
                "status_code": status_code,
                "error_id": error_id or "",
                "request_id": req_id,
                "correlation_id": corr_id,
            },
            status=status_code,
        )

    return render(
        request,
        template_name,
        {
            "status_code": status_code,
            "error_title": title,
            "error_message": message,
            "error_id": error_id or "",
            "request_id": req_id,
            "correlation_id": corr_id,
            "debug_mode": getattr(settings, "DEBUG", False),
        },
        status=status_code,
    )


def bad_request_view(request, exception=None):
    return _render_error(
        request,
        status_code=400,
        template_name="errors/400.html",
        title="Bad Request",
        message="The request could not be processed due to invalid parameters or formatting.",
        exc=exception,
    )


def permission_denied_view(request, exception=None):
    return _render_error(
        request,
        status_code=403,
        template_name="errors/403.html",
        title="Access Denied",
        message="You do not have permission to access or perform this action.",
        exc=exception,
    )


def page_not_found_view(request, exception=None):
    return _render_error(
        request,
        status_code=404,
        template_name="errors/404.html",
        title="Page Not Found",
        message="The page or resource you requested does not exist or may have moved.",
        exc=exception,
    )


def server_error_view(request):
    return _render_error(
        request,
        status_code=500,
        template_name="errors/500.html",
        title="Internal Server Error",
        message="An unexpected server error occurred. Our platform team has logged the incident.",
    )
