import uuid

from django.conf import settings
from django.db import models


class SecurityEvent(models.Model):
    """Append-only audit trail of security-relevant events (also emitted to the 'security' logger)."""

    class Severity(models.TextChoices):
        INFO = "info", "Info"
        WARNING = "warning", "Warning"
        CRITICAL = "critical", "Critical"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    event_type = models.CharField(max_length=64, db_index=True)
    severity = models.CharField(max_length=16, choices=Severity.choices, default=Severity.INFO, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor_identifier = models.CharField(max_length=254, blank=True)  # attempted username/email, if no user
    company_id = models.UUIDField(null=True, blank=True, db_index=True)  # tenant context; no FK so history survives deletion
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=256, blank=True)
    method = models.CharField(max_length=8, blank=True)
    path = models.CharField(max_length=256, blank=True)
    correlation_id = models.CharField(max_length=64, blank=True, db_index=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["event_type", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.event_type} ({self.severity})"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionError("SecurityEvent rows are append-only")
        super().save(*args, **kwargs)
