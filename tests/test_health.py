from unittest.mock import patch

import pytest


def test_liveness(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readiness_ok(client):
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "checks": {"database": "ok", "cache": "ok"}}


@pytest.mark.django_db
def test_readiness_reports_failure_without_details(client):
    with patch("apps.core.views.ReadyView._database", return_value="fail"):
        r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == "fail"
    assert "Traceback" not in r.content.decode()


def test_probes_are_not_logged_as_access_lines(client, caplog):
    with caplog.at_level("INFO", logger="apps.request"):
        client.get("/healthz")
    assert not [r for r in caplog.records if r.name == "apps.request"]
