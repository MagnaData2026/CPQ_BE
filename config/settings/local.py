"""Local development. Reads .env; relaxes transport security only."""

import os

from django.core.management.utils import get_random_secret_key

os.environ.setdefault("DJANGO_READ_DOT_ENV_FILE", "true")
os.environ.setdefault("APP_ENV", "local")
# No hardcoded secret: a throwaway key per process unless DJANGO_SECRET_KEY is set.
os.environ.setdefault("DJANGO_SECRET_KEY", get_random_secret_key())
os.environ.setdefault("LOG_FORMAT", "console")
os.environ.setdefault("TOKEN_ENCRYPTION_BACKEND", "local")

from .base import *  # noqa: E402,F401,F403

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=["http://localhost:3000", "http://localhost:3001"])  # noqa: F405
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=["http://localhost:3000", "http://localhost:3001"])  # noqa: F405
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}  # noqa: F405
