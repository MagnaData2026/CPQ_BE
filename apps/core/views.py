import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.views.defaults import page_not_found
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

_LiveSerializer = inline_serializer("Live", {"status": serializers.CharField()})
_ReadySerializer = inline_serializer(
    "Ready", {"status": serializers.CharField(), "checks": serializers.DictField(child=serializers.CharField())}
)


class _ProbeView(APIView):
    # Probes are unauthenticated, unthrottled (the load balancer polls constantly) and expose no detail.
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes: list = []


class LiveView(_ProbeView):
    @extend_schema(summary="Liveness probe", responses={200: _LiveSerializer}, auth=[], tags=["health"])
    def get(self, request):
        return Response({"status": "ok"})


class ReadyView(_ProbeView):
    @extend_schema(
        summary="Readiness probe (database and cache)", responses={200: _ReadySerializer, 503: _ReadySerializer}, auth=[], tags=["health"]
    )
    def get(self, request):
        checks = {"database": self._database(), "cache": self._cache()}
        healthy = all(v == "ok" for v in checks.values())
        return Response({"status": "ok" if healthy else "unavailable", "checks": checks}, status=200 if healthy else 503)

    @staticmethod
    def _database() -> str:
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT 1")
            return "ok"
        except Exception:
            logger.exception("readiness: database check failed")
            return "fail"

    @staticmethod
    def _cache() -> str:
        try:
            cache.set("readyz", "1", 10)
            return "ok" if cache.get("readyz") == "1" else "fail"
        except Exception:
            logger.exception("readiness: cache check failed")
            return "fail"


def not_found(request, exception):
    if request.path.startswith("/api/"):
        return JsonResponse({"error": {"code": "not_found", "message": "Not found."}}, status=404)
    return page_not_found(request, exception)


def csrf_failure(request, reason=""):
    from . import security
    from .context import get_correlation_id

    security.log_security_event(security.CSRF_FAILURE, request=request, reason=reason[:80])
    return JsonResponse(
        {"error": {"code": "csrf_failed", "message": "CSRF verification failed.", "correlation_id": get_correlation_id()}}, status=403
    )
