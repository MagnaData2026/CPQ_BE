"""One error envelope for the whole API:

{"error": {"code": "...", "message": "...", "details": ..., "correlation_id": "..."}}
"""

from rest_framework import exceptions as drf
from rest_framework.response import Response
from rest_framework.views import exception_handler

from . import security
from .context import get_correlation_id


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    request = context.get("request")

    if response is None:
        return None  # real bug: let ErrorHandlingMiddleware log it and return the 500 envelope

    if isinstance(exc, drf.Throttled):
        security.log_security_event(security.RATE_LIMITED, request=getattr(request, "_request", request), throttle_wait=exc.wait)
    elif isinstance(exc, drf.PermissionDenied):
        security.log_security_event(
            security.PERMISSION_DENIED, request=getattr(request, "_request", request), actor=getattr(request, "user", None)
        )

    codes = exc.get_codes() if hasattr(exc, "get_codes") else None
    code = codes if isinstance(codes, str) else getattr(exc, "default_code", "error")
    if isinstance(exc, (drf.NotAuthenticated, drf.AuthenticationFailed)):
        response.status_code = 401  # even when the view has no authenticate header to advertise
    if isinstance(exc, drf.ValidationError):
        message, details = "The request was invalid.", response.data
    else:
        message, details = str(getattr(exc, "detail", exc)), None

    body = {"error": {"code": code, "message": message, "correlation_id": get_correlation_id()}}
    if details is not None:
        body["error"]["details"] = details
    headers = {k: v for k, v in response.items() if k in ("Retry-After", "WWW-Authenticate", "Allow")}
    return Response(body, status=response.status_code, headers=headers)
