import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from config.secrets import load_aws_secrets

ROOT = Path(__file__).resolve().parents[1]
PROD_ENV = {
    "PATH": os.environ["PATH"],
    "DJANGO_SETTINGS_MODULE": "config.settings.production",
    "DJANGO_SECRET_KEY": "k" * 60 + "!a1B2c3D4e5F6",
    "DATABASE_URL": "postgres://u:p@db.example.com:5432/cpq",
    "DJANGO_ALLOWED_HOSTS": "api.example.com",
    "ADMIN_URL": "ops-7f3a9c/",
    "EMAIL_URL": "smtp+tls://user:pass@smtp.example.com:587",
    "FRONTEND_URL": "https://app.example.com",
    "CORS_ALLOWED_ORIGINS": "https://app.example.com",
    "CSRF_TRUSTED_ORIGINS": "https://app.example.com",
    "TOKEN_ENCRYPTION_BACKEND": "kms",
    "KMS_KEY_ID": "alias/cpq-mailbox-tokens",
}


def _manage(*args, env=None):
    return subprocess.run([sys.executable, "manage.py", *args], cwd=ROOT, env=env or PROD_ENV, capture_output=True, text=True, timeout=120)  # noqa: S603


def test_production_passes_deploy_checks_with_no_warnings():
    r = _manage("check", "--deploy", "--fail-level", "WARNING")
    assert r.returncode == 0, r.stdout + r.stderr


def test_production_flags_default_admin_url():
    r = _manage("check", "--deploy", "--fail-level", "WARNING", env={**PROD_ENV, "ADMIN_URL": "admin/"})
    assert r.returncode != 0 and "cpq.W001" in (r.stdout + r.stderr)


def test_production_refuses_to_start_without_secret_key():
    env = {k: v for k, v in PROD_ENV.items() if k != "DJANGO_SECRET_KEY"}
    r = _manage("check", env=env)
    assert r.returncode != 0 and "DJANGO_SECRET_KEY" in r.stderr


def test_production_settings_are_locked_down():
    code = (
        "from django.conf import settings as s;"
        "assert s.DEBUG is False and s.SECURE_SSL_REDIRECT and s.SESSION_COOKIE_SECURE and s.CSRF_COOKIE_SECURE;"
        "assert s.SECURE_HSTS_SECONDS >= 31536000 and s.CORS_ALLOW_ALL_ORIGINS is False;"
        "assert s.CORS_ALLOWED_ORIGINS == ['https://app.example.com'];"
        "assert s.DATABASES['default']['OPTIONS']['sslmode'] == 'require'; print('ok')"
    )
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-c", f"import django;django.setup();{code}"], cwd=ROOT, env=PROD_ENV, capture_output=True, text=True
    )
    assert r.stdout.strip().splitlines()[-1] == "ok", r.stdout + r.stderr


class FakeSecrets:
    def __init__(self, payload):
        self.payload = payload

    def get_secret_value(self, SecretId):  # noqa: N803
        return {"SecretString": self.payload}


def test_secrets_loaded_without_overriding_explicit_env():
    env = {"AWS_SECRETS_MANAGER_SECRET_ID": "cpq/prod", "DATABASE_URL": "explicit"}
    client = FakeSecrets(json.dumps({"DATABASE_URL": "from-secret", "REDIS_URL": "rediss://x"}))
    assert load_aws_secrets(env, client) == ["REDIS_URL"]
    assert env["DATABASE_URL"] == "explicit" and env["REDIS_URL"] == "rediss://x"


def test_secrets_noop_when_not_configured():
    assert load_aws_secrets({}, FakeSecrets("{}")) == []


@pytest.mark.parametrize("payload", ["not json", "[1,2]", json.dumps({"bad-name": "x"}), json.dumps({"OK": {"nested": 1}})])
def test_secrets_reject_malformed_payload(payload):
    with pytest.raises(RuntimeError) as exc:
        load_aws_secrets({"AWS_SECRETS_MANAGER_SECRET_ID": "s"}, FakeSecrets(payload))
    assert "not json" not in str(exc.value)  # payload never echoed


def test_correlation_id_flows_into_celery_task(settings):
    from celery import shared_task

    from apps.core.context import get_correlation_id, set_correlation_id

    seen = []

    @shared_task(name="tests.capture")
    def capture():
        seen.append(get_correlation_id())

    from apps.core.context import reset_correlation_id

    token = set_correlation_id("req-corr-000042")
    try:
        capture.delay()
    finally:
        reset_correlation_id(token)
    assert seen and seen[0] != "-"


def test_production_refuses_console_email_backend():
    env = {k: v for k, v in PROD_ENV.items() if k != "EMAIL_URL"}
    r = _manage("check", env=env)
    assert r.returncode != 0 and "EMAIL_URL" in r.stderr


def test_production_rejects_insecure_frontend_url():
    r = _manage("check", "--deploy", env={**PROD_ENV, "FRONTEND_URL": "http://app.example.com"})
    assert "cpq.E004" in (r.stdout + r.stderr)


def test_production_requires_kms_for_mailbox_tokens():
    env = {k: v for k, v in PROD_ENV.items() if k != "KMS_KEY_ID"}
    assert _manage("check", env=env).returncode != 0
    assert _manage("check", env={**PROD_ENV, "TOKEN_ENCRYPTION_BACKEND": "local"}).returncode != 0


def test_production_rejects_insecure_webhook_url():
    r = _manage("check", "--deploy", env={**PROD_ENV, "WEBHOOK_BASE_URL": "http://api.example.com"})
    assert "cpq.E006" in (r.stdout + r.stderr)
