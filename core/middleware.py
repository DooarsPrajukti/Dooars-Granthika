import re
import uuid

from django.conf import settings


_CORR_RE = re.compile(r"^[A-Za-z0-9\-_]{8,64}$")


class AuthenticatedPagesNoStoreMiddleware:
    """Keep authenticated HTML out of browser history and shared caches."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        static_url = "/" + str(getattr(settings, "STATIC_URL", "/static/")).strip("/") + "/"
        if user is not None and user.is_authenticated and not request.path.startswith(static_url):
            response["Cache-Control"] = "private, no-store, no-cache, max-age=0, must-revalidate"
            response["Pragma"] = "no-cache"
            response["Expires"] = "0"
        return response


class ErrorMonitoringMiddleware:
    """
    Attach Request-ID & Correlation-ID headers and centrally log unhandled
    exceptions as well as 4xx/5xx error responses with sensitive-data scrubbing.
    Never suppresses or hides errors.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        req_id = uuid.uuid4().hex
        incoming_corr = (request.headers.get("X-Correlation-ID") or "").strip()
        corr_id = incoming_corr if _CORR_RE.match(incoming_corr) else req_id
        request.request_id = req_id
        request.correlation_id = corr_id

        response = self.get_response(request)

        status_code = getattr(response, "status_code", 200)
        static_url = "/" + str(getattr(settings, "STATIC_URL", "/static/")).strip("/") + "/"
        if (
            status_code >= 400
            and not getattr(request, "_dg_error_logged", None)
            and not (status_code == 404 and (request.path.startswith(static_url) or request.path == "/favicon.ico"))
        ):
            from core.error_monitoring import log_system_error
            log_system_error(
                request=request,
                status_code=status_code,
                message=f"HTTP {status_code} response on {request.path}",
            )

        response["X-Request-ID"] = req_id
        response["X-Correlation-ID"] = corr_id
        if getattr(request, "_dg_last_error_id", None):
            response["X-Error-ID"] = request._dg_last_error_id
        return response

    def process_exception(self, request, exception):
        from core.error_monitoring import log_system_error
        from django.core.exceptions import PermissionDenied, SuspiciousOperation
        from django.http import Http404

        if isinstance(exception, Http404):
            status_code = 404
        elif isinstance(exception, PermissionDenied):
            status_code = 403
        elif isinstance(exception, SuspiciousOperation):
            status_code = 400
        else:
            status_code = 500

        if not getattr(request, "_dg_error_logged", None):
            log_system_error(request=request, exc=exception, status_code=status_code)
        return None
