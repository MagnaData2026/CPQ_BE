from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.mailboxes import services as mail
from apps.mailboxes.models import MailboxConnection
from apps.mailboxes.providers import errors
from apps.mailboxes.providers.base import OutgoingMessage
from apps.tenants import entitlements
from apps.tenants.models import Company

from . import designs
from .models import Quote

CENT = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _with_lines(data: dict) -> dict:
    """Turn validated line items into their stored form and compute the total on the server."""
    if "lines" in data:
        lines = data["lines"]
        data["total"] = sum((_money(x["quantity"] * x["unit_price"]) for x in lines), Decimal("0.00"))
        data["lines"] = [{"name": x["name"], "quantity": str(x["quantity"]), "unit_price": str(x["unit_price"])} for x in lines]
    return data


@transaction.atomic
def create(company, user, data: dict) -> Quote:
    Company.objects.select_for_update().get(pk=company.pk)  # one numbering at a time per company
    entitlements.consume_weekly(company)
    number = (Quote.objects.for_company(company).aggregate(n=Max("number"))["n"] or 0) + 1
    return Quote.objects.create(company=company, created_by=user, number=number, currency=company.currency, **_with_lines(data))


def update(quote: Quote, data: dict) -> Quote:
    if quote.status != Quote.Status.DRAFT:
        raise mail.MailboxApiError("quote_already_sent", "A sent quote cannot be changed.", 409)
    for name, value in _with_lines(data).items():
        setattr(quote, name, value)
    quote.save()
    return quote


def preview(company, data: dict) -> OutgoingMessage:
    """Exactly what would be sent for this unsaved form. Writes nothing and uses no quota."""
    last = Quote.objects.for_company(company).aggregate(n=Max("number"))["n"] or 0
    return compose(Quote(company=company, number=last + 1, currency=company.currency, **_with_lines(dict(data))))


def compose(quote: Quote) -> OutgoingMessage:
    code, company = quote.code, quote.company.name
    greeting = f"Hello {quote.customer_name}," if quote.customer_name else "Hello,"
    intro = f"Thank you for your enquiry. Here is our quote {code}."
    total = f"{quote.currency} {quote.total:,.2f}"
    valid = f"Valid for {quote.valid_days} days. Prices exclude tax and shipping."
    rows = []
    for x in quote.lines:
        qty, price = Decimal(x["quantity"]), Decimal(x["unit_price"])
        rows.append((x["name"], f"{qty.normalize():f}", f"{price:,.2f}", f"{_money(qty * price):,.2f}"))
    extra = [t for t in (quote.delivery_address and f"Delivery address: {quote.delivery_address}", quote.note) if t]

    text = "\n\n".join(
        [greeting, intro, "\n".join(f"- {n}: {q} x {p} = {t}" for n, q, p, t in rows), f"Total: {total}", valid, *extra, company]
    )
    html = designs.render(
        quote.template,
        {
            "company": company,
            "code": code,
            "date": f"{quote.created_at or timezone.now():%d %b %Y}",
            "greeting": greeting,
            "intro": intro,
            "customer": [t for t in (quote.customer_name, quote.customer_company, quote.customer_email) if t],
            "rows": rows,
            "total": total,
            "extras": [valid, *extra, company],
        },
    )
    subject = f"Quote {code} from {company}"
    source = quote.source_message
    if source and source.from_address == quote.customer_email.lower() and source.subject:
        subject = source.subject if source.subject.lower().startswith("re:") else f"Re: {source.subject}"
    return OutgoingMessage(to=[quote.customer_email], subject=" ".join(subject.split()), body_text=text, body_html=html)


def send(quote: Quote) -> Quote:
    """Email the quote from the mailbox that received the enquiry (as a reply), else from a connected mailbox."""
    if not quote.lines:
        raise mail.MailboxApiError("quote_empty", "Add at least one item before sending.", 400)
    source = quote.source_message
    active = MailboxConnection.objects.filter(company=quote.company, status=MailboxConnection.Status.ACTIVE)
    conn = (source and active.filter(pk=source.mailbox_id).first()) or active.order_by("connected_at").first()
    if conn is None:
        raise mail.MailboxApiError("no_mailbox", "Connect your email before sending a quote.", 409)

    stale = timezone.now() - timedelta(minutes=5)  # a send that died mid-way can be retried
    claimable = Q(status=Quote.Status.DRAFT) | Q(status=Quote.Status.SENDING, updated_at__lt=stale)
    if not Quote.objects.filter(claimable, pk=quote.pk).update(status=Quote.Status.SENDING, updated_at=timezone.now()):
        raise mail.MailboxApiError("quote_already_sent", "This quote has been sent or is being sent.", 409)

    message = compose(quote)
    reply_to = None
    if source and source.mailbox_id == conn.pk and source.from_address == quote.customer_email.lower():
        reply_to = source.provider_message_id

    def deliver(provider, token):
        if reply_to:
            try:
                return provider.send_reply(access_token=token, to_message_id=reply_to, message=message)
            except errors.NotFound:  # the original email was deleted: send as a new message
                pass
        return provider.send_message(access_token=token, message=message)

    try:
        mail.with_provider(conn, deliver)
    except Exception as exc:
        Quote.objects.filter(pk=quote.pk).update(status=Quote.Status.DRAFT)
        if isinstance(exc, errors.AuthExpired | errors.InsufficientScope):
            raise mail.MailboxApiError("mailbox_not_active", "Reconnect your mailbox, then send again.", 409) from None
        if isinstance(exc, errors.ProviderError):
            raise mail.MailboxApiError(
                "send_failed", "The email provider did not confirm the send. Check your Sent folder before trying again.", 502
            ) from None
        raise
    quote.status, quote.sent_at, quote.sent_from = Quote.Status.SENT, timezone.now(), conn.email_address
    quote.save(update_fields=["status", "sent_at", "sent_from", "updated_at"])
    return quote
