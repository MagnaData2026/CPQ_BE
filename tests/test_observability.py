from apps.core.sentry import _scrub
from apps.core.telemetry import setup_telemetry


def test_sentry_scrubs_sensitive_request_data():
    event = {
        "request": {
            "headers": {"Authorization": "Bearer abc", "Cookie": "s=1", "Accept": "x"},
            "cookies": {"s": "1"},
            "data": {"email": "a@b.c"},
        }
    }
    out = _scrub(event, {})["request"]
    assert out["headers"] == {"Authorization": "[Filtered]", "Cookie": "[Filtered]", "Accept": "x"}
    assert "cookies" not in out and "data" not in out


def test_telemetry_is_noop_when_disabled(settings):
    settings.OTEL_ENABLED = False
    assert setup_telemetry() is False


def test_deploy_checks_flag_bad_config(settings):
    from apps.core.checks import deployment_security_checks

    settings.ADMIN_URL = "admin"
    settings.CORS_ALLOWED_ORIGINS = ["*"]
    settings.ALLOWED_HOSTS = ["*"]
    ids = {p.id for p in deployment_security_checks(None)}
    assert {"cpq.E001", "cpq.E002", "cpq.E003", "cpq.W001", "cpq.W002"} <= ids
