"""Test settings. CI overrides DATABASE_URL / REDIS_URL to real Postgres / Redis."""

import os

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-" + "x" * 50)  # not a real secret; tests only
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("LOG_FORMAT", "console")
os.environ.setdefault("TOKEN_ENCRYPTION_BACKEND", "local")
os.environ.setdefault("LOCAL_TOKEN_KEY", "dGVzdC1vbmx5LWtleS0zMi1ieXRlcy1sb25nLTEyMzQ=")  # test-only key, not a secret
os.environ["OPENROUTER_API_KEY"] = ""  # tests never call the real service
os.environ.setdefault("GMAIL_CLIENT_ID", "gmail-client-id")
os.environ.setdefault("GMAIL_CLIENT_SECRET", "gmail-client-secret")
os.environ.setdefault("MS_CLIENT_ID", "ms-client-id")
os.environ.setdefault("MS_CLIENT_SECRET", "ms-client-secret")
os.environ.setdefault("WEBHOOK_BASE_URL", "https://api.example.com")
os.environ.setdefault("GMAIL_PUBSUB_TOPIC", "projects/p/topics/gmail")
os.environ.setdefault("GMAIL_PUBSUB_AUDIENCE", "https://api.example.com/api/v1/webhooks/gmail/")
os.environ.setdefault("GMAIL_PUBSUB_SERVICE_ACCOUNT", "pubsub@p.iam.gserviceaccount.com")

from .base import *  # noqa: E402,F401,F403

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CELERY_TASK_ALWAYS_EAGER = True
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CELERY_BROKER_URL = "memory://"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}  # noqa: F405
LOGGING["root"]["level"] = "WARNING"  # noqa: F405
