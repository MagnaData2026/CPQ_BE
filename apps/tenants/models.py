import uuid
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models

from .roles import Role


def validate_timezone(value: str) -> None:
    try:
        zoneinfo.ZoneInfo(value)
    except Exception as exc:
        raise ValidationError("Unknown timezone.") from exc


class Plan(models.Model):
    """A commercial plan. Limits are data, not code: edit them in Django Admin. Blank = unlimited."""

    code = models.SlugField(max_length=32, unique=True)
    name = models.CharField(max_length=64)
    description = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True, help_text="Inactive plans cannot be assigned to new companies.")
    is_public = models.BooleanField(default=True, help_text="Shown on the public plans endpoint.")
    sort_order = models.PositiveSmallIntegerField(default=0)

    max_users = models.PositiveIntegerField(null=True, blank=True, help_text="Active users per company")
    quotes_per_week = models.PositiveIntegerField(null=True, blank=True)
    max_mailboxes = models.PositiveIntegerField(null=True, blank=True)
    max_quote_templates = models.PositiveIntegerField(null=True, blank=True)
    max_products = models.PositiveIntegerField(null=True, blank=True)
    followup_reminders_per_quote = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return self.name


class Company(models.Model):
    """The tenant. Every tenant-owned record in later phases carries a FK to this."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=64, unique=True)
    industry = models.CharField(max_length=80, blank=True)
    currency = models.CharField(max_length=3, default="USD", validators=[RegexValidator(r"^[A-Z]{3}$", "Use a 3-letter ISO code.")])
    timezone = models.CharField(max_length=64, default="UTC", validators=[validate_timezone])
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="companies")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self) -> str:
        return self.name

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE


class Membership(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.READONLY)
    is_active = models.BooleanField(default=True)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "company"], name="uniq_membership_user_company")]
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.user} @ {self.company} ({self.role})"


class UsageCounter(models.Model):
    """Per-company, per-week consumption of a metered entitlement (e.g. quotes)."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="usage")
    metric = models.CharField(max_length=32)
    period_start = models.DateField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "metric", "period_start"], name="uniq_usage_period")]
        ordering = ["-period_start"]

    def __str__(self) -> str:
        return f"{self.company} {self.metric} {self.period_start}: {self.count}"


class TenantQuerySet(models.QuerySet):
    def for_company(self, company):
        return self.filter(company=company)


class TenantOwnedModel(models.Model):
    """Base class for every tenant-owned table (RFQs, quotes, products...).

    Query through ``Model.objects.for_company(request.tenant)``; viewsets get this for free from
    ``TenantScopedViewSetMixin``. Never fetch tenant data by bare primary key.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="+", db_index=True)
    objects = TenantQuerySet.as_manager()

    class Meta:
        abstract = True
