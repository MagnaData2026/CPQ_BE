"""Request-scoped correlation id, shared by logs, Sentry, tracing and Celery tasks."""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="-")

# Only accept well-formed upstream ids so they cannot be used for log injection.
_VALID = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def sanitize(value: str | None) -> str | None:
    return value if value and _VALID.match(value) else None


def get_correlation_id() -> str:
    return _correlation_id.get()


def set_correlation_id(value: str):
    return _correlation_id.set(value)


def reset_correlation_id(token) -> None:
    _correlation_id.reset(token)
