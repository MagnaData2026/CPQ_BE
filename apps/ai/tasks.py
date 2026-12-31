from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.core.queue import enqueue
from apps.mailboxes.models import InboxMessage
from apps.quotes.models import QuoteSettings

from . import llm, services
from .models import AiDraft

AUTO_MAX_AGE = timedelta(days=1)  # connecting a mailbox loads a month of mail: only draft for recent messages
NO_REPLY = ("no-reply@", "noreply@", "donotreply@", "do-not-reply@", "mailer-daemon@", "postmaster@")


@shared_task(bind=True, max_retries=3)
def draft_quote(self, draft_id: str) -> None:
    if not AiDraft.objects.filter(pk=draft_id).exists():
        return  # the mailbox was disconnected meanwhile
    try:
        services.draft(draft_id)
    except llm.AiError as exc:  # only retryable ones are raised
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=30 * 2**self.request.retries) from exc


def on_new_messages(sender, connection, refs, **kwargs) -> None:
    """Draft quotes for new mail, when the company switched that on."""
    rules = QuoteSettings.objects.for_company(connection.company).first()
    if not (llm.configured() and rules and rules.ai_auto_draft and rules.ai_auto_draft_since):
        return
    since = max(rules.ai_auto_draft_since, timezone.now() - AUTO_MAX_AGE)
    rows = InboxMessage.objects.filter(mailbox=connection, provider_message_id__in=[r.id for r in refs], received_at__gte=since)
    for row in rows.order_by("received_at"):
        sender_address = row.from_address.lower()
        if not sender_address or sender_address == connection.email_address.lower() or sender_address.startswith(NO_REPLY):
            continue
        record, created = AiDraft.objects.get_or_create(message=row, defaults={"company_id": row.company_id})
        if created:
            enqueue(draft_quote, str(record.pk))
