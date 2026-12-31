from django.db import models

from apps.tenants.models import TenantOwnedModel


class AiDraft(TenantOwnedModel):
    """What the AI did with one received email, and what the person checking the draft should know."""

    class Status(models.TextChoices):
        PENDING = "pending"
        DRAFTED = "drafted"
        SKIPPED = "skipped"  # not a request for a quote, or nothing on the item list
        FAILED = "failed"

    message = models.OneToOneField("mailboxes.InboxMessage", on_delete=models.CASCADE, related_name="ai_draft")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    quote = models.ForeignKey("quotes.Quote", null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_drafts")
    quote_version = models.PositiveIntegerField(null=True, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    notes = models.JSONField(default=list)  # internal warnings; never emailed
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
