from rest_framework.authentication import SessionAuthentication


class ApiSessionAuthentication(SessionAuthentication):
    """Session auth that answers 401 (not 403) to anonymous callers so clients can tell them apart."""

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
