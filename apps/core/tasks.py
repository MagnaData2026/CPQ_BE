from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone


@shared_task
def heartbeat() -> str:
    """Cheap task for verifying the broker + worker path end to end."""
    return "ok"


@shared_task
def purge_old_security_events() -> int:
    from .models import SecurityEvent

    cutoff = timezone.now() - timedelta(days=settings.SECURITY_EVENT_RETENTION_DAYS)
    deleted, _ = SecurityEvent.objects.filter(created_at__lt=cutoff).delete()
    return deleted
