import uuid

from django.conf import settings
from django.db import models

from apps.tenants.models import TenantOwnedModel


class Quote(TenantOwnedModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        PENDING_APPROVAL = "pending_approval"
        APPROVED = "approved"
        CHANGES_REQUESTED = "changes_requested"
        REJECTED = "rejected"
        SENDING = "sending"  # claimed by a send in progress, so it cannot be sent twice
        SENT = "sent"

    class Template(models.TextChoices):
        CLASSIC = "classic"
        MODERN = "modern"
        BOLD = "bold"
        MINIMAL = "minimal"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    number = models.PositiveIntegerField()  # per company: Q-0001, Q-0002...
    version = models.PositiveIntegerField(default=1)  # rises on every content change
    approved_version = models.PositiveIntegerField(null=True, blank=True)  # the approval holds only while this equals version
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    customer_name = models.CharField(max_length=120, blank=True)
    customer_company = models.CharField(max_length=120, blank=True)
    customer_email = models.EmailField()
    delivery_address = models.CharField(max_length=300, blank=True)
    note = models.TextField(blank=True)
    terms = models.TextField(blank=True)
    valid_days = models.PositiveSmallIntegerField(default=30)
    template = models.CharField(max_length=10, choices=Template.choices, default=Template.MODERN)
    currency = models.CharField(max_length=3)
    # [{"name", "quantity", "unit_price", "unit_cost"}], decimals as strings. unit_cost is internal and never leaves the company.
    lines = models.JSONField(default=list)
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    tax_name = models.CharField(max_length=30, default="Tax")
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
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

    @property
    def is_approved(self) -> bool:
        return self.approved_version == self.version


class QuoteSettings(TenantOwnedModel):
    """Per-company branding, defaults for new quotes, and the rules that make a quote need approval."""

    terms = models.TextField(blank=True)
    tax_name = models.CharField(max_length=30, default="Tax")
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    logo = models.BinaryField(null=True, blank=True)  # small PNG/JPEG kept in the database, so redeploys cannot lose it
    logo_type = models.CharField(max_length=20, blank=True)
    require_approval_always = models.BooleanField(default=False)
    max_discount_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, default=10)
    min_margin_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    approval_above_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    ai_auto_draft = models.BooleanField(default=False)  # draft a quote when a new email asks for one
    ai_auto_draft_since = models.DateTimeField(null=True, blank=True)  # earlier mail is left alone

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company"], name="uniq_quote_settings_per_company")]


class QuoteVersion(TenantOwnedModel):
    """The content of a quote as it was at each version."""

    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    content = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [models.UniqueConstraint(fields=["quote", "version"], name="uniq_quote_version")]


class QuoteEvent(TenantOwnedModel):
    """Append-only history of a quote: who did what, to which version, and why."""

    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name="events")
    action = models.CharField(max_length=20)
    version = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=320, blank=True)  # kept even if the account is removed
    comment = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
