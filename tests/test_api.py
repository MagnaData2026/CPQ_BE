import pytest
from django.test import override_settings
from django.urls import path
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView


class Protected(APIView):
    def get(self, request):
        return Response({"ok": True})


class Open(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"ok": True})


urlpatterns = [path("api/_protected", Protected.as_view()), path("api/_open", Open.as_view())]


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="tests.test_api")
def test_endpoints_require_auth_by_default(client):
    r = client.get("/api/_protected")
    assert r.status_code == 401
    body = r.json()["error"]
    assert body["code"] == "not_authenticated"
    assert "WWW-Authenticate" in r
    assert body["correlation_id"] == r["X-Request-ID"]


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="tests.test_api")
def test_rate_limit_returns_429_and_records_event(client, monkeypatch):
    from apps.core.models import SecurityEvent

    monkeypatch.setattr(AnonRateThrottle, "THROTTLE_RATES", {"anon": "2/min"})
    statuses = [client.get("/api/_open").status_code for _ in range(4)]
    assert 429 in statuses
    r = client.get("/api/_open")
    assert r.status_code == 429 and "Retry-After" in r and r.json()["error"]["code"] == "throttled"
    assert SecurityEvent.objects.filter(event_type="api.rate_limited").exists()


def test_openapi_schema_requires_staff(client, settings, db):
    settings.DEBUG = False
    settings.API_DOCS_PUBLIC = False
    assert client.get("/api/schema/").status_code in (401, 403)


@pytest.mark.django_db
def test_openapi_schema_for_staff(client, staff, settings):
    settings.DEBUG = False
    client.force_login(staff)
    r = client.get("/api/schema/?format=json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    assert "/healthz" in paths and "/readyz" in paths


@pytest.mark.django_db
def test_openapi_docs_can_be_public(client, settings):
    settings.DEBUG = False
    settings.API_DOCS_PUBLIC = True
    assert client.get("/api/docs/").status_code == 200
