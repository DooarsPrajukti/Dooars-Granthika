"""Centralized DRF exception handler with sanitized ErrorLog persistence."""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, IntegrityError, OperationalError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

from core.error_monitoring import log_system_error


def custom_exception_handler(exc, context):
    response = exception_handler(exc, context)
    request = context.get("request") if isinstance(context, dict) else None
    django_req = getattr(request, "_request", request)

    if response is not None:
        code = int(response.status_code)
        detail = response.data
        entry = log_system_error(
            request=django_req,
            exc=exc,
            status_code=code,
            module="api",
            message=str(detail)[:1000],
        )
        if isinstance(response.data, dict):
            if entry:
                response.data["error_id"] = entry.error_id
            response.data["status_code"] = code
            response.data["request_id"] = getattr(django_req, "request_id", "")
        return response

    # Unhandled Django DB / Validation exceptions inside API endpoints
    if isinstance(exc, DjangoValidationError):
        code = status.HTTP_400_BAD_REQUEST
        detail = exc.messages if hasattr(exc, "messages") else str(exc)
    elif isinstance(exc, IntegrityError):
        code = status.HTTP_409_CONFLICT
        detail = "A database integrity conflict prevented saving this record."
    elif isinstance(exc, (OperationalError, DatabaseError)):
        code = status.HTTP_503_SERVICE_UNAVAILABLE
        detail = "A temporary database error occurred. Please try again shortly."
    else:
        code = status.HTTP_500_INTERNAL_SERVER_ERROR
        detail = "An unexpected API error occurred."

    entry = log_system_error(
        request=django_req,
        exc=exc,
        status_code=code,
        module="api",
        message=str(exc) or str(detail),
    )
    return Response(
        {
            "detail": detail,
            "status_code": code,
            "error_id": entry.error_id if entry else "",
            "request_id": getattr(django_req, "request_id", ""),
        },
        status=code,
    )
