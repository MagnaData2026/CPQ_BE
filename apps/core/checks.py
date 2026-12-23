"""Extra deployment checks, run by `manage.py check --deploy` in CI."""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register


@register(Tags.security, deploy=True)
def deployment_security_checks(app_configs, **kwargs):
    problems = []
    if settings.ADMIN_URL.strip("/") == "admin":
        problems.append(Warning("ADMIN_URL is the default 'admin/'.", hint="Set ADMIN_URL to a non-guessable path.", id="cpq.W001"))
    if not settings.ADMIN_URL.endswith("/"):
        problems.append(Error("ADMIN_URL must end with '/'.", id="cpq.E001"))
    if getattr(settings, "CORS_ALLOW_ALL_ORIGINS", False) or "*" in settings.CORS_ALLOWED_ORIGINS:
        problems.append(Error("CORS must use an explicit origin allowlist.", id="cpq.E002"))
    if "*" in settings.ALLOWED_HOSTS:
        problems.append(Error("ALLOWED_HOSTS must not contain '*'.", id="cpq.E003"))
    if not settings.TRUSTED_PROXY_COUNT:
        problems.append(
            Warning("TRUSTED_PROXY_COUNT is 0: client IPs for rate limits and audit logs ignore X-Forwarded-For.", id="cpq.W002")
        )
    if not settings.FRONTEND_URL.startswith("https://"):
        problems.append(Error("FRONTEND_URL must be https:// (it is used in verification and reset links).", id="cpq.E004"))
    if not settings.OAUTH_REDIRECT_URI.startswith("https://"):
        problems.append(Error("OAUTH_REDIRECT_URI must be https://.", id="cpq.E005"))
    if settings.WEBHOOK_BASE_URL and not settings.WEBHOOK_BASE_URL.startswith("https://"):
        problems.append(Error("WEBHOOK_BASE_URL must be https:// (providers refuse plain-http webhooks).", id="cpq.E006"))
    return problems
