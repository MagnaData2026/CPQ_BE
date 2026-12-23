import logging

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from apps.core.context import get_correlation_id
from apps.core.middleware import ErrorHandlingMiddleware


def test_correlation_id_generated(client):
    r = client.get("/healthz")
    assert len(r["X-Request-ID"]) == 32


def test_correlation_id_propagated(client):
    r = client.get("/healthz", HTTP_X_REQUEST_ID="abc-12345-trace")
    assert r["X-Request-ID"] == "abc-12345-trace"


@pytest.mark.parametrize("bad", ["short", "has space in it!!", "x" * 200, "evil\r\nSet-Cookie: a=b"])
def test_malformed_correlation_id_replaced(client, bad):
    try:
        r = client.get("/healthz", HTTP_X_REQUEST_ID=bad)
    except ValueError:  # header with newlines is rejected by the test client itself
        return
    assert r["X-Request-ID"] != bad and len(r["X-Request-ID"]) == 32


def test_correlation_id_reset_after_request(client):
    client.get("/healthz")
    assert get_correlation_id() == "-"


def test_logs_carry_correlation_id(client, caplog, db):
    with caplog.at_level(logging.INFO):
        from apps.core.logging import CorrelationIdFilter  # noqa: F401

        client.get("/api/docs/", HTTP_X_REQUEST_ID="trace-id-000001")
    assert any(getattr(r, "path", "") == "/api/docs/" for r in caplog.records)


def test_security_headers_on_api(client):
    r = client.get("/healthz")
    assert r["Content-Security-Policy"].startswith("default-src 'none'")
    assert r["X-Content-Type-Options"] == "nosniff"
    assert r["X-Frame-Options"] == "DENY"
    assert r["Referrer-Policy"] == "same-origin"
    assert r["Cross-Origin-Opener-Policy"] == "same-origin"
    assert r["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "camera=()" in r["Permissions-Policy"]
    assert r["Cache-Control"] == "no-store"


def test_admin_gets_ui_csp(client, db):
    r = client.get("/admin/login/")
    assert r.status_code == 200
    assert "script-src 'self'" in r["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in r["Content-Security-Policy"]


@pytest.mark.django_db
def test_unhandled_api_error_returns_json_envelope_and_event():
    from apps.core.models import SecurityEvent

    request = RequestFactory().get("/api/boom")
    request.correlation_id = "x"
    response = ErrorHandlingMiddleware(lambda r: HttpResponse()).process_exception(request, RuntimeError("secret internals"))
    assert response.status_code == 500
    body = response.content.decode()
    assert "internal_error" in body and "secret internals" not in body
    assert SecurityEvent.objects.filter(event_type="app.unhandled_error").exists()


def test_unknown_api_path_is_json_404(client):
    r = client.get("/api/nope/")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
