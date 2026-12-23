"""Provider failures, normalised so the rest of the app never parses Google or Microsoft error bodies."""

from __future__ import annotations


class ProviderError(Exception):
    """Base class. ``code`` is stable and safe to store/log; ``str(exc)`` never contains tokens or message content."""

    code = "provider_error"
    retryable = False

    def __init__(self, message: str = "", *, status: int | None = None, retry_after: int | None = None):
        super().__init__(message or self.code)
        self.status, self.retry_after = status, retry_after


class AuthExpired(ProviderError):
    """The refresh token is revoked/expired (invalid_grant). Only the user can fix it: they must reconnect."""

    code = "auth_expired"


class TokenRejected(ProviderError):
    """The access token was refused (expired early or revoked). One refresh-and-retry is appropriate."""

    code = "token_rejected"


class InsufficientScope(ProviderError):
    """The user did not grant (or later removed) a permission we need."""

    code = "insufficient_scope"


class RateLimited(ProviderError):
    code = "rate_limited"
    retryable = True


class TemporaryError(ProviderError):
    """5xx, timeouts, connection resets."""

    code = "temporary_error"
    retryable = True


class NotFound(ProviderError):
    code = "not_found"


class SyncCursorExpired(ProviderError):
    """Gmail history id too old / Graph delta token invalid: a full resync is required."""

    code = "cursor_expired"


class BadRequest(ProviderError):
    code = "bad_request"


class OAuthFlowError(ProviderError):
    """The provider rejected the code exchange (bad/expired/reused code, redirect mismatch)."""

    code = "oauth_failed"


class NotConfigured(ProviderError):
    code = "provider_not_configured"
