"""Production (and the base for staging). HTTPS only, secrets from AWS Secrets Manager."""

import json
import os
import urllib.request

from config.secrets import load_aws_secrets

os.environ.setdefault("APP_ENV", "production")
load_aws_secrets()

from .base import *  # noqa: E402,F401,F403

DEBUG = False

if not os.environ.get("EMAIL_URL"):
    # The console backend would write verification and reset links (live credentials) to the logs.
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured("EMAIL_URL must be set in staging/production (e.g. smtp+tls://user:pass@host:587)")

if os.environ.get("TOKEN_ENCRYPTION_BACKEND", "kms") != "kms" or not os.environ.get("KMS_KEY_ID"):
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured("Staging/production must use TOKEN_ENCRYPTION_BACKEND=kms with KMS_KEY_ID set.")

# TLS terminates at the ALB; trust only its forwarded proto header.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)  # noqa: F405
SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$"]  # ALB probes use plain HTTP inside the VPC
SECURE_HSTS_SECONDS = 60 * 60 * 24 * 365
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

SESSION_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "__Secure-sessionid"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_NAME = "__Secure-csrftoken"
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=1)  # noqa: F405
AXES_IPWARE_PROXY_COUNT = TRUSTED_PROXY_COUNT
AXES_IPWARE_META_PRECEDENCE_ORDER = ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"]

# Encrypted connections to the database are mandatory (RDS).
if DATABASES["default"]["ENGINE"].endswith("postgresql"):  # noqa: F405
    DATABASES["default"].setdefault("OPTIONS", {}).setdefault("sslmode", env("DATABASE_SSLMODE", default="require"))  # noqa: F405


def _task_private_ip() -> str | None:
    """ECS/Fargate: ALB health checks call the task by IP, so that IP must be an allowed host."""
    uri = os.environ.get("ECS_CONTAINER_METADATA_URI_V4")
    if not uri or not uri.startswith("http://169.254.170."):  # only the link-local ECS metadata endpoint
        return None
    try:
        with urllib.request.urlopen(f"{uri}/task", timeout=2) as resp:  # noqa: S310  # nosec B310 - scheme/host validated above
            data = json.load(resp)
        return data["Containers"][0]["Networks"][0]["IPv4Addresses"][0]
    except Exception:  # metadata is best effort; never block startup
        return None


_ip = _task_private_ip()
if _ip:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, _ip]  # noqa: F405
