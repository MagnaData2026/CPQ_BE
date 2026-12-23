from __future__ import annotations

from . import errors
from .base import AppCredentials, MailProvider
from .google import GmailProvider
from .microsoft import GraphProvider

PROVIDERS: dict[str, type[MailProvider]] = {"gmail": GmailProvider, "outlook": GraphProvider}


def get_provider(name: str, creds: AppCredentials | None = None) -> MailProvider:
    """Build an adapter bound to the OAuth app credentials to use (resolve them with ``credentials.resolve``)."""
    try:
        return PROVIDERS[name](creds)
    except KeyError:
        raise errors.BadRequest(f"unknown provider {name!r}") from None
