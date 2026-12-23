"""One HTTP gateway for every provider call.

* Logs method, host, path (no query string), status and duration: never headers, bodies or tokens.
* Applies timeouts, and turns transport failures into TemporaryError.
* Maps HTTP statuses to the normalised errors in ``errors``.
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit

import requests

from . import errors

logger = logging.getLogger("mailboxes.provider")
TIMEOUT = (5, 30)  # connect, read


def _retry_after(resp: requests.Response) -> int | None:
    try:
        return int(resp.headers.get("Retry-After", ""))
    except ValueError:
        return None


class ProviderHttp:
    def __init__(self, provider: str, session: requests.Session | None = None):
        self.provider = provider
        self.session = session or requests.Session()

    def request(self, method: str, url: str, *, operation: str, ok: tuple[int, ...] = (200,), **kw) -> requests.Response:
        parts = urlsplit(url)
        start = time.perf_counter()
        try:
            resp = self.session.request(method, url, timeout=TIMEOUT, **kw)
        except (requests.Timeout, requests.ConnectionError) as exc:
            self._log(operation, parts, "network_error", start)
            raise errors.TemporaryError("network error talking to provider") from exc
        self._log(operation, parts, resp.status_code, start)
        if resp.status_code in ok:
            return resp
        raise self.map_error(resp, operation)

    def _log(self, operation, parts, status, start) -> None:
        logger.info(
            "provider_call",
            extra={
                "provider": self.provider,
                "operation": operation,
                "host": parts.netloc,
                "path": parts.path,
                "status": status,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )

    @staticmethod
    def map_error(resp: requests.Response, operation: str) -> errors.ProviderError:
        s = resp.status_code
        try:
            body = resp.json()
        except ValueError:
            body = {}
        err = body.get("error") if isinstance(body, dict) else None
        reason = err if isinstance(err, str) else (err or {}).get("status", "") if isinstance(err, dict) else ""
        details = " ".join(e.get("reason", "") for e in (err.get("errors", []) if isinstance(err, dict) else []) if isinstance(e, dict))
        if s == 429 or (s == 403 and "ratelimit" in details.lower().replace("_", "")):
            return errors.RateLimited("rate limited by provider", status=s, retry_after=_retry_after(resp))
        if s >= 500:
            return errors.TemporaryError(f"provider returned {s}", status=s, retry_after=_retry_after(resp))
        if s == 401:
            return errors.TokenRejected("access token rejected", status=s)
        if s == 403:
            return errors.InsufficientScope("permission denied by provider", status=s)
        if s == 404:
            return errors.NotFound("resource not found", status=s)
        if s == 410:
            return errors.SyncCursorExpired("sync cursor expired", status=s)
        if s == 400 and (reason == "invalid_grant" or "AADSTS70008" in str(body) or "AADSTS700082" in str(body)):
            return errors.AuthExpired("refresh token no longer valid", status=s)
        return errors.BadRequest(f"provider rejected {operation} ({s})", status=s)
