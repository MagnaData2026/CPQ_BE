import uuid

from django.db import models

from apps.tenants.models import TenantOwnedModel


class FollowUp(TenantOwnedModel):
    """The one reminder for a sent quote. Drafted when due; only a person sends it."""

    class Status(models.TextChoices):
        SCHEDULED = "scheduled"
        READY = "ready"  # due and drafted, waiting for a person
        PAUSED = "paused"
        CANCELLED = "cancelled"
        REPLIED = "replied"
        SENDING = "sending"
        SENT = "sent"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    quote = models.OneToOneField("quotes.Quote", on_delete=models.CASCADE, related_name="follow_up")
    quote_sent_at = models.DateTimeField()  # the send this reminder belongs to: sending a revision starts over
    due_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    text = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_at"]
