"""Single entry point for security events: structured log line + durable DB row."""

from __future__ import annotations

import logging

from .context import get_correlation_id
from .net import get_client_ip

logger = logging.getLogger("security")

# Event types (stable strings: alert rules key on these).
LOGIN_SUCCESS = "auth.login_success"
LOGIN_FAILED = "auth.login_failed"
LOGOUT = "auth.logout"
ACCOUNT_LOCKED = "auth.account_locked"
RATE_LIMITED = "api.rate_limited"
PERMISSION_DENIED = "api.permission_denied"
CSRF_FAILURE = "http.csrf_failure"
SUSPICIOUS_HOST = "http.disallowed_host"
UNHANDLED_ERROR = "app.unhandled_error"
SIGNUP = "auth.signup"
EMAIL_VERIFIED = "auth.email_verified"
PASSWORD_RESET_REQUESTED = "auth.password_reset_requested"  # nosec B105
PASSWORD_RESET_COMPLETED = "auth.password_reset_completed"  # nosec B105
GOOGLE_LOGIN = "auth.google_login"
MEMBER_ADDED = "membership.added"
MEMBER_ROLE_CHANGED = "membership.role_changed"
MEMBER_REMOVED = "membership.removed"
TENANT_SETTINGS_CHANGED = "tenant.settings_changed"
TENANT_STATUS_CHANGED = "tenant.status_changed"
TENANT_FORBIDDEN = "tenant.access_denied"
MAILBOX_CONNECTED = "mailbox.connected"
MAILBOX_DISCONNECTED = "mailbox.disconnected"
MAILBOX_REAUTH_REQUIRED = "mailbox.reauth_required"
MAILBOX_OAUTH_FAILED = "mailbox.oauth_failed"
MAILBOX_WATCH_REGISTERED = "mailbox.watch_registered"
MAILBOX_WATCH_RENEWED = "mailbox.watch_renewed"
MAILBOX_WATCH_FAILED = "mailbox.watch_failed"
WEBHOOK_REJECTED = "webhook.rejected"
MAILBOX_PROVIDER_CONFIGURED = "mailbox.provider_configured"
MAILBOX_PROVIDER_REMOVED = "mailbox.provider_removed"
MICROSOFT_LOGIN = "auth.microsoft_login"

_SEVERITY = {
    LOGIN_SUCCESS: "info",
    LOGOUT: "info",
    LOGIN_FAILED: "warning",
    RATE_LIMITED: "warning",
    PERMISSION_DENIED: "warning",
    CSRF_FAILURE: "warning",
    SUSPICIOUS_HOST: "warning",
    ACCOUNT_LOCKED: "critical",
    UNHANDLED_ERROR: "critical",
    SIGNUP: "info",
    EMAIL_VERIFIED: "info",
    PASSWORD_RESET_REQUESTED: "warning",
    PASSWORD_RESET_COMPLETED: "warning",
    GOOGLE_LOGIN: "info",
    MEMBER_ADDED: "info",
    MEMBER_ROLE_CHANGED: "warning",
    MEMBER_REMOVED: "warning",
    TENANT_SETTINGS_CHANGED: "info",
    TENANT_STATUS_CHANGED: "critical",
    TENANT_FORBIDDEN: "warning",
    MAILBOX_CONNECTED: "info",
    MAILBOX_DISCONNECTED: "warning",
    MAILBOX_REAUTH_REQUIRED: "warning",
    MAILBOX_OAUTH_FAILED: "warning",
    MAILBOX_WATCH_REGISTERED: "info",
    MAILBOX_WATCH_RENEWED: "info",
    MAILBOX_WATCH_FAILED: "warning",
    WEBHOOK_REJECTED: "warning",
    MAILBOX_PROVIDER_CONFIGURED: "warning",
    MAILBOX_PROVIDER_REMOVED: "warning",
    MICROSOFT_LOGIN: "info",
}


def log_security_event(event_type: str, request=None, actor=None, identifier: str = "", **detail) -> None:
    """Never raises: a failure to record an event must not break the request."""
    severity = _SEVERITY.get(event_type, "info")
    ip = get_client_ip(request) if request is not None else None
    path = request.path[:256] if request is not None else ""
    method = getattr(request, "method", "") or ""
    tenant = getattr(request, "tenant", None) if request is not None else None
    company_id = str(tenant.pk) if tenant is not None else detail.pop("company_id", None)
    ua = (request.META.get("HTTP_USER_AGENT", "")[:256]) if request is not None else ""

    level = {"info": logging.INFO, "warning": logging.WARNING, "critical": logging.ERROR}[severity]
    logger.log(
        level,
        event_type,
        extra={
            "event_type": event_type,
            "severity": severity,
            "ip": ip,
            "path": path,
            "method": method,
            "actor_id": getattr(actor, "pk", None),
            "company_id": company_id,
            **{f"detail_{k}": v for k, v in detail.items()},
        },
    )
    try:
        from .models import SecurityEvent

        SecurityEvent.objects.create(
            event_type=event_type,
            severity=severity,
            actor=actor if getattr(actor, "pk", None) else None,
            actor_identifier=identifier[:254],
            ip_address=ip,
            user_agent=ua,
            method=method[:8],
            path=path,
            company_id=company_id,
            correlation_id=get_correlation_id() if get_correlation_id() != "-" else "",
            detail={k: (v if isinstance(v, (str, int, float, bool, list, dict, type(None))) else str(v)) for k, v in detail.items()},
        )
    except Exception:
        logger.exception("failed to persist security event", extra={"event_type": event_type})
