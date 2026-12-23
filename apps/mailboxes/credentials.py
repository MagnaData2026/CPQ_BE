"""Which OAuth app does a company use? Its own (entered in the UI, encrypted in the DB) or the platform's (environment)."""

from __future__ import annotations

from django.conf import settings

from . import crypto
from .models import MailboxConnection, ProviderCredential
from .providers.base import AppCredentials


def _ctx(company_id, provider: str) -> dict:
    return {"company_id": str(company_id), "connection_id": f"provider-credential:{provider}"}


def encrypt_secret(company_id, provider: str, secret: str) -> bytes:
    return crypto.get_cipher().encrypt(secret, **_ctx(company_id, provider))


def platform_credentials(provider: str) -> AppCredentials | None:
    if provider == MailboxConnection.Provider.GMAIL and settings.GMAIL_CLIENT_ID and settings.GMAIL_CLIENT_SECRET:
        return AppCredentials(settings.GMAIL_CLIENT_ID, settings.GMAIL_CLIENT_SECRET, "platform")
    if provider == MailboxConnection.Provider.OUTLOOK and settings.MS_CLIENT_ID and settings.MS_CLIENT_SECRET:
        return AppCredentials(settings.MS_CLIENT_ID, settings.MS_CLIENT_SECRET, "platform", settings.MS_TENANT)
    return None


def resolve(company, provider: str) -> AppCredentials | None:
    """The company's own app wins; otherwise the platform fallback; otherwise None (provider not configured)."""
    row = ProviderCredential.objects.filter(company=company, provider=provider).first()
    if row is not None:
        secret = crypto.get_cipher().decrypt(bytes(row.encrypted_client_secret), **_ctx(company.pk, provider))
        return AppCredentials(row.client_id, secret, "company", row.ms_tenant or "common")
    return platform_credentials(provider)
