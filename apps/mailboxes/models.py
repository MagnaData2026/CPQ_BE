import uuid

from django.conf import settings
from django.db import models

from apps.tenants.models import TenantOwnedModel


class MailboxConnection(TenantOwnedModel):
    """A connected Gmail/Outlook mailbox. Token columns hold ciphertext only and are never serialised."""

    class Provider(models.TextChoices):
        GMAIL = "gmail", "Gmail"
        OUTLOOK = "outlook", "Outlook"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        NEEDS_REAUTH = "needs_reauth", "Needs reconnect"
        ERROR = "error", "Error"
        DISCONNECTED = "disconnected", "Disconnected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    email_address = models.EmailField()
    provider_account_id = models.CharField(max_length=255)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    scopes = models.JSONField(default=list, blank=True)

    encrypted_refresh_token = models.BinaryField(null=True, blank=True, editable=False)
    encrypted_access_token = models.BinaryField(null=True, blank=True, editable=False)
    access_token_expires_at = models.DateTimeField(null=True, blank=True)

    watch_id = models.CharField(max_length=255, blank=True)
    watch_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    history_cursor = models.TextField(blank=True)
    client_state_hash = models.CharField(max_length=64, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)

    last_error_code = models.CharField(max_length=40, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(auto_now_add=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-connected_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "provider", "provider_account_id"], name="uniq_mailbox_per_company_account"),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.email_address}"

    @property
    def is_usable(self) -> bool:
        return self.status == self.Status.ACTIVE


class ProviderCredential(TenantOwnedModel):
    """A company's own Google / Microsoft OAuth app, entered in the UI. The secret is encrypted and write-only."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.CharField(max_length=16, choices=MailboxConnection.Provider.choices)
    client_id = models.CharField(max_length=255)
    encrypted_client_secret = models.BinaryField(editable=False)
    ms_tenant = models.CharField(max_length=64, default="common", blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "provider"], name="uniq_provider_credential_per_company")]

    def __str__(self) -> str:
        return f"{self.company_id}:{self.provider}"
