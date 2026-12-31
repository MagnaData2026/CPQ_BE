"""Settings shared by every environment. Environment modules tighten or relax them.

Rules:
* No secret has a default here. Secrets come from the environment (local: .env,
  staging/production: AWS Secrets Manager via config.secrets).
* Everything is secure by default; local.py opts *out* where it needs to.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parents[2]

env = environ.Env()
if env.bool("DJANGO_READ_DOT_ENV_FILE", default=False):
    environ.Env.read_env(BASE_DIR / ".env")

ENVIRONMENT = env("APP_ENV", default="production")  # local | test | staging | production
SERVICE_NAME = env("SERVICE_NAME", default="cpq-api")
APP_VERSION = env("APP_VERSION", default="0.0.0")  # set to the git SHA in CI

# --- core -----------------------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en"
USE_I18N = True

# Admin is served from an unguessable-by-default path. Must end with "/".
ADMIN_URL = env("ADMIN_URL", default="admin/")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "corsheaders",
    "axes",
    "apps.core",
    "apps.accounts",
    "apps.tenants",
    "apps.quotes",
    "apps.mailboxes",
    "apps.catalog",
    "apps.ai",
    "apps.followups",
]

MIDDLEWARE = [
    "apps.core.middleware.CorrelationIdMiddleware",
    "apps.core.middleware.RequestLoggingMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "axes.middleware.AxesMiddleware",
    "apps.tenants.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.SecurityHeadersMiddleware",
    "apps.core.middleware.ErrorHandlingMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

# --- database --------------------------------------------------------------
DATABASES = {"default": env.db("DATABASE_URL")}
# ATOMIC_REQUESTS is deliberately off: DRF would roll back audit rows written while handling an
# error response (429/403). Use transaction.atomic explicitly where a unit of work needs it.
DATABASES["default"]["ATOMIC_REQUESTS"] = False
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# --- cache / redis -----------------------------------------------------------
REDIS_URL = env("REDIS_URL", default="")
if REDIS_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"

# --- auth ----------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",  # must be first
    "django.contrib.auth.backends.ModelBackend",
]
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Brute-force protection (login + admin). Lockouts raise a security event.
AXES_FAILURE_LIMIT = env.int("AXES_FAILURE_LIMIT", default=5)
AXES_COOLOFF_TIME = timedelta(minutes=env.int("AXES_COOLOFF_MINUTES", default=15))
AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]
AXES_RESET_ON_SUCCESS = True
AXES_USERNAME_FORM_FIELD = "username"
# Number of trusted reverse proxies (ALB = 1) in front of the app. Used for client IPs.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)
AXES_IPWARE_PROXY_COUNT = TRUSTED_PROXY_COUNT
AXES_IPWARE_META_PRECEDENCE_ORDER = ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"] if TRUSTED_PROXY_COUNT else ["REMOTE_ADDR"]

# --- cookies / CSRF / CORS --------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=60 * 60 * 8)
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_SAVE_EVERY_REQUEST = True  # sliding idle timeout: SESSION_COOKIE_AGE of inactivity logs the user out
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
CSRF_FAILURE_VIEW = "apps.core.views.csrf_failure"

CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])  # explicit allowlist only
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True
CORS_EXPOSE_HEADERS = ["X-Request-ID"]

# --- security headers ----------------------------------------------------
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = 0  # production enables this

# --- static ----------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- DRF / OpenAPI -----------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.accounts.authentication.ApiSessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],  # secure by default
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": env("THROTTLE_ANON", default="60/min"),
        "user": env("THROTTLE_USER", default="600/min"),
        # scoped limits for unauthenticated, abuse-prone endpoints (per client IP)
        "auth_login": env("THROTTLE_AUTH_LOGIN", default="10/min"),
        "auth_signup": env("THROTTLE_AUTH_SIGNUP", default="10/hour"),
        "auth_password_reset": env("THROTTLE_AUTH_PASSWORD_RESET", default="5/hour"),
        "auth_verify": env("THROTTLE_AUTH_VERIFY", default="20/hour"),
        "auth_google": env("THROTTLE_AUTH_GOOGLE", default="20/min"),
        "auth_microsoft": env("THROTTLE_AUTH_MICROSOFT", default="20/min"),
    },
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "UNAUTHENTICATED_USER": None,
}
API_DOCS_PUBLIC = env.bool("API_DOCS_PUBLIC", default=False)  # otherwise staff only (DEBUG always open)
SPECTACULAR_SETTINGS = {
    "TITLE": "Quoteline API",
    "DESCRIPTION": "AI email quote-to-order platform. Multi-tenant REST API.",
    "VERSION": APP_VERSION,
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {"RoleEnum": "apps.tenants.roles.Role.choices", "AssignableRoleEnum": "apps.tenants.roles.ASSIGNABLE_CHOICES"},
    "COMPONENT_SPLIT_REQUEST": True,
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    "SERVE_PERMISSIONS": ["apps.core.permissions.CanViewApiDocs"],
    "SERVE_AUTHENTICATION": ["apps.accounts.authentication.ApiSessionAuthentication"],
}

# --- product / tenancy -------------------------------------------------------
DEFAULT_PLAN_CODE = "free"
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3001").rstrip("/")  # links in emails point here
GOOGLE_OAUTH_CLIENT_ID = env("GOOGLE_OAUTH_CLIENT_ID", default="")
MICROSOFT_LOGIN_CLIENT_ID = env("MICROSOFT_LOGIN_CLIENT_ID", default="")  # app registration used for "Sign in with Microsoft"
EMAIL_VERIFICATION_MAX_AGE = 60 * 60 * 24 * 3
PASSWORD_RESET_TIMEOUT = 60 * 60  # reset links live one hour
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="Quoteline <no-reply@localhost>")
globals().update(env.email_url("EMAIL_URL", default="consolemail://"))
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=30)  # seconds; a hung SMTP server must not hang a worker forever

# --- mailbox integrations (Phase 2) ---------------------------------------------
# Provider app credentials come from the environment (Secrets Manager in staging/production); never from code.
GMAIL_CLIENT_ID = env("GMAIL_CLIENT_ID", default="")
GMAIL_CLIENT_SECRET = env("GMAIL_CLIENT_SECRET", default="")
MS_CLIENT_ID = env("MS_CLIENT_ID", default="")
MS_CLIENT_SECRET = env("MS_CLIENT_SECRET", default="")
MS_TENANT = env("MS_TENANT", default="common")  # "common" = work, school and personal accounts
GMAIL_PUBSUB_TOPIC = env("GMAIL_PUBSUB_TOPIC", default="")  # projects/<project>/topics/<topic>
GMAIL_PUBSUB_AUDIENCE = env("GMAIL_PUBSUB_AUDIENCE", default="")  # the push endpoint URL configured on the subscription
GMAIL_PUBSUB_SERVICE_ACCOUNT = env("GMAIL_PUBSUB_SERVICE_ACCOUNT", default="")  # identity Pub/Sub signs pushes with
WEBHOOK_BASE_URL = env("WEBHOOK_BASE_URL", default="").rstrip("/")  # public https origin of this API
# The only redirect URI we ever send to a provider. It is never taken from a request.
OAUTH_REDIRECT_URI = env("OAUTH_REDIRECT_URI", default=f"{FRONTEND_URL}/connect-email/callback")
OAUTH_STATE_MAX_AGE = 600
# Refresh/access tokens are encrypted at rest. "kms" (AWS KMS) is the default so a missing setting fails closed;
# "local" (AES-GCM with LOCAL_TOKEN_KEY) exists for development and tests and is refused in staging/production.
TOKEN_ENCRYPTION_BACKEND = env("TOKEN_ENCRYPTION_BACKEND", default="kms")
KMS_KEY_ID = env("KMS_KEY_ID", default="")
LOCAL_TOKEN_KEY = env("LOCAL_TOKEN_KEY", default="")  # base64 of 32 random bytes

# --- AI quoting (OpenRouter) ----------------------------------------------------
OPENROUTER_API_KEY = env("OPENROUTER_API_KEY", default="")
OPENROUTER_MODEL = env("OPENROUTER_MODEL", default="anthropic/claude-haiku-5.5")
OPENROUTER_BASE_URL = env("OPENROUTER_BASE_URL", default="https://openrouter.ai/api/v1").rstrip("/")

# --- Celery -----------------------------------------------------------------
# Redis in local/staging; swap CELERY_BROKER_URL for sqs:// in AWS without code changes.
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL or "memory://")
CELERY_RESULT_BACKEND = None
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = 300
CELERY_TASK_TIME_LIMIT = 360
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_BEAT_SCHEDULE = {
    "run-followups": {"task": "apps.followups.tasks.run_followups", "schedule": 900.0},
    "poll-mailboxes": {"task": "apps.mailboxes.tasks.poll_mailboxes", "schedule": 300.0},
    "renew-mailbox-watches": {"task": "apps.mailboxes.tasks.renew_expiring_watches", "schedule": timedelta(hours=1)},
    "purge-old-security-events": {"task": "apps.core.tasks.purge_old_security_events", "schedule": timedelta(days=1)},
}

# --- security event retention ---------------------------------------------
SECURITY_EVENT_RETENTION_DAYS = env.int("SECURITY_EVENT_RETENTION_DAYS", default=400)

# --- observability -----------------------------------------------------------
LOG_LEVEL = env("LOG_LEVEL", default="INFO")
LOG_FORMAT = env("LOG_FORMAT", default="json")  # json | console
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"correlation": {"()": "apps.core.logging.CorrelationIdFilter"}},
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s %(correlation_id)s",
            "rename_fields": {"asctime": "timestamp", "levelname": "level", "name": "logger"},
            "static_fields": {"service": SERVICE_NAME, "env": ENVIRONMENT, "version": APP_VERSION},
        },
        "console": {"format": "%(asctime)s %(levelname)-7s [%(correlation_id)s] %(name)s: %(message)s"},
    },
    "handlers": {
        "stdout": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout", "formatter": LOG_FORMAT, "filters": ["correlation"]},
    },
    "root": {"handlers": ["stdout"], "level": LOG_LEVEL},
    "loggers": {
        "django.request": {"level": "WARNING"},
        "django.security": {"level": "INFO"},
        # Dedicated channel for security events: route/alert on logger="security" in CloudWatch.
        "security": {"level": "INFO"},
    },
}

SENTRY_DSN = env("SENTRY_DSN", default="")
SENTRY_TRACES_SAMPLE_RATE = env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.05)
OTEL_ENABLED = env.bool("OTEL_ENABLED", default=False)
# Standard OTEL_EXPORTER_OTLP_ENDPOINT / OTEL_EXPORTER_OTLP_HEADERS variables are read by the SDK.

if SENTRY_DSN:
    from apps.core.sentry import init_sentry

    init_sentry(SENTRY_DSN, environment=ENVIRONMENT, release=APP_VERSION, traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE)
