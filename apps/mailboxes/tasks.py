import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from . import services
from .models import MailboxConnection
from .providers import errors

logger = logging.getLogger(__name__)
RENEW_WINDOW = timedelta(hours=24)  # Graph subscriptions live ~3 days, Gmail watches 7: renew with a day's margin


@shared_task(bind=True, autoretry_for=(errors.RateLimited, errors.TemporaryError), retry_backoff=True, retry_backoff_max=600, max_retries=5)
def sync_mailbox(self, connection_id: str) -> int:
    conn = MailboxConnection.objects.filter(pk=connection_id).first()
    if conn is None:
        return 0
    try:
        return services.sync(conn)
    except errors.AuthExpired:
        return 0  # status already set to needs_reauth


@shared_task(bind=True, autoretry_for=(errors.RateLimited, errors.TemporaryError), retry_backoff=True, max_retries=5)
def renew_mailbox_watch(self, connection_id: str) -> None:
    conn = MailboxConnection.objects.filter(pk=connection_id, status=MailboxConnection.Status.ACTIVE).first()
    if conn:
        services.renew_watch(conn)


@shared_task
def renew_expiring_watches() -> int:
    """Hourly beat. Also picks up active mailboxes whose watch is missing (registration failed earlier)."""
    from django.db.models import Q

    due = MailboxConnection.objects.filter(status=MailboxConnection.Status.ACTIVE).filter(
        Q(watch_expires_at__isnull=True) | Q(watch_expires_at__lte=timezone.now() + RENEW_WINDOW)
    )
    ids = list(due.values_list("pk", flat=True))
    for pk in ids:
        renew_mailbox_watch.delay(str(pk))
    return len(ids)


@shared_task
def poll_mailboxes() -> int:
    """Beat (every 5 min): sync mailboxes that have no working push watch (company-supplied Gmail apps, or a failed watch).
    Mailboxes with a live watch are synced by their webhook instead."""
    from django.db.models import Q

    due = MailboxConnection.objects.filter(status=MailboxConnection.Status.ACTIVE).filter(
        Q(watch_expires_at__isnull=True) | Q(watch_expires_at__lte=timezone.now())
    )
    ids = list(due.values_list("pk", flat=True))
    for pk in ids:
        sync_mailbox.delay(str(pk))
    return len(ids)
