import uuid

from django.conf import settings
from django.db import models

from apps.tenants.models import TenantOwnedModel


class Quote(TenantOwnedModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        SENDING = "sending"  # claimed by a send in progress, so it cannot be sent twice
        SENT = "sent"

    class Template(models.TextChoices):
        CLASSIC = "classic"
        MODERN = "modern"
        BOLD = "bold"
        MINIMAL = "minimal"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    number = models.PositiveIntegerField()  # per company: Q-0001, Q-0002...
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    customer_name = models.CharField(max_length=120, blank=True)
    customer_company = models.CharField(max_length=120, blank=True)
    customer_email = models.EmailField()
    delivery_address = models.CharField(max_length=300, blank=True)
    note = models.TextField(blank=True)
    valid_days = models.PositiveSmallIntegerField(default=30)
    currency = models.CharField(max_length=3)
    template = models.CharField(max_length=10, choices=Template.choices, default=Template.MODERN)
    lines = models.JSONField(default=list)  # [{"name", "quantity", "unit_price"}], decimals as strings
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    source_message = models.ForeignKey("mailboxes.InboxMessage", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    sent_from = models.CharField(max_length=320, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_quote_number_per_company")]

    @property
    def code(self) -> str:
        return f"Q-{self.number:04d}"
