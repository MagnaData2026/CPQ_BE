from __future__ import annotations

import contextlib
import logging
import time

from django.conf import settings
from django.http import JsonResponse

from . import security
from .context import get_correlation_id, new_correlation_id, reset_correlation_id, sanitize, set_correlation_id

logger = logging.getLogger("apps.request")
error_logger = logging.getLogger("apps.errors")

HEADER = "X-Request-ID"
_QUIET_PATHS = {"/healthz", "/readyz"}


class CorrelationIdMiddleware:
    """Accept a well-formed X-Request-ID from the edge (ALB) or mint one; echo it back."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        cid = sanitize(request.META.get("HTTP_X_REQUEST_ID")) or new_correlation_id()
        token = set_correlation_id(cid)
        request.correlation_id = cid
        with contextlib.suppress(Exception):  # observability must never break a request
            import sentry_sdk
            from opentelemetry import trace

            sentry_sdk.set_tag("correlation_id", cid)
            trace.get_current_span().set_attribute("correlation_id", cid)
        try:
            response = self.get_response(request)
        finally:
            reset_correlation_id(token)
        response[HEADER] = cid
        return response


class RequestLoggingMiddleware:
    """One structured access line per request. Path only: query strings can carry tokens."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.perf_counter()
        response = self.get_response(request)
        if request.path not in _QUIET_PATHS:
            user = getattr(request, "user", None)
            logger.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.path,
                    "status": response.status_code,
                    "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                    "user_id": str(user.pk) if getattr(user, "is_authenticated", False) else None,
                    "company_id": str(request.tenant.pk) if getattr(request, "tenant", None) else None,
                },
            )
        return response


class SecurityHeadersMiddleware:
    """Headers Django's SecurityMiddleware does not set: CSP, Permissions-Policy, CORP, cache rules."""

    API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    # Admin and the (staff only) API docs need inline script/style from their own origin.
    UI_CSP = (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline' blob:; worker-src 'self' blob:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    PERMISSIONS = "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        is_ui = request.path.startswith(("/" + settings.ADMIN_URL, "/api/docs", "/api/redoc"))
        response.setdefault("Content-Security-Policy", self.UI_CSP if is_ui else self.API_CSP)
        response.setdefault("Permissions-Policy", self.PERMISSIONS)
        response.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if not request.path.startswith("/static/"):
            response.setdefault("Cache-Control", "no-store")
        return response


class ErrorHandlingMiddleware:
    """Last line of defence: unhandled exceptions on API routes become a JSON 500, never a stack trace."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        error_logger.exception("unhandled exception", extra={"path": request.path, "method": request.method})
        security.log_security_event(security.UNHANDLED_ERROR, request=request, exception=type(exception).__name__)
        with contextlib.suppress(Exception):
            import sentry_sdk

            sentry_sdk.capture_exception(exception)
        if settings.DEBUG and not request.path.startswith("/api/"):
            return None  # let Django's debug page render locally for the admin/HTML routes
        if request.path.startswith("/api/") or request.path in _QUIET_PATHS:
            return JsonResponse(
                {"error": {"code": "internal_error", "message": "An unexpected error occurred.", "correlation_id": get_correlation_id()}},
                status=500,
            )
        return None
