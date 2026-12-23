from rest_framework import exceptions
from rest_framework.authentication import SessionAuthentication

from apps.core import security


class ApiSessionAuthentication(SessionAuthentication):
    """Session auth that answers 401 (not 403) to anonymous callers so clients can tell them apart,
    and reports CSRF failures with the stable code ``csrf_failed`` (the same one the public views use) so a
    client can fetch a fresh token and retry. Logging in rotates the CSRF token, so a stale one is routine."""

    def enforce_csrf(self, request):
        try:
            super().enforce_csrf(request)
        except exceptions.PermissionDenied as exc:
            security.log_security_event(security.CSRF_FAILURE, request=request, reason=str(exc.detail)[:80])
            raise exceptions.PermissionDenied("CSRF verification failed.", code="csrf_failed") from exc

    def authenticate_header(self, request):
        return 'Session realm="api"'


try:
    from drf_spectacular.extensions import OpenApiAuthenticationExtension

    class ApiSessionAuthenticationScheme(OpenApiAuthenticationExtension):
        target_class = "apps.accounts.authentication.ApiSessionAuthentication"
        name = "sessionAuth"

        def get_security_definition(self, auto_schema):
            return {"type": "apiKey", "in": "cookie", "name": "sessionid"}
except ImportError:  # pragma: no cover - drf-spectacular is a hard dependency; guard only for tooling
    pass
