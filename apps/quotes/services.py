import dataclasses
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.core import security
from apps.mailboxes import services as mail
from apps.mailboxes.models import MailboxConnection
from apps.mailboxes.providers import errors
from apps.mailboxes.providers.base import OutgoingAttachment, OutgoingMessage
from apps.tenants import entitlements
from apps.tenants.models import Company

from . import designs, pdf
from .models import Quote, QuoteEvent, QuoteSettings, QuoteVersion

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("999999999.99")
S = Quote.Status

# Everything that makes up the content of a quote: changing any of it creates a new version.
CONTENT = (
    "customer_name", "customer_company", "customer_email", "delivery_address", "note", "terms", "valid_days", "template",
    "currency", "lines", "discount_percent", "tax_name", "tax_percent", "subtotal", "discount_amount", "tax_amount", "total",
)  # fmt: skip


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _fail(code: str, message: str, status: int = 409):
    raise mail.MailboxApiError(code, message, status)


def settings_for(company) -> QuoteSettings:
    return QuoteSettings.objects.for_company(company).first() or QuoteSettings(company=company)


# ------------------------------------------------------------------------------------- amounts and rules
def _apply(quote: Quote, data: dict) -> None:
    """Put validated data on the quote and recompute every amount on the server."""
    data = dict(data)
    if "lines" in data:
        data["lines"] = [
            {
                "name": x["name"],
                "quantity": str(x["quantity"]),
                "unit_price": str(x["unit_price"]),
                "unit_cost": "" if x.get("unit_cost") is None else str(x["unit_cost"]),
            }
            for x in data["lines"]
        ]
    for name, value in data.items():
        setattr(quote, name, value)
    quote.subtotal = sum((line_amount(x) for x in quote.lines), Decimal("0.00"))
    quote.discount_amount = _money(quote.subtotal * Decimal(quote.discount_percent) / 100)
    taxable = quote.subtotal - quote.discount_amount
    quote.tax_amount = _money(taxable * Decimal(quote.tax_percent) / 100)
    quote.total = taxable + quote.tax_amount
    if quote.subtotal > MAX_AMOUNT:
        _fail("quote_too_large", "This quote is larger than the system supports.", 400)


def line_amount(line: dict) -> Decimal:
    return _money(Decimal(line["quantity"]) * Decimal(line["unit_price"]))


def margin_percent(quote: Quote) -> Decimal | None:
    """Margin after discount and before tax, or None when any line has no cost."""
    net = quote.subtotal - quote.discount_amount
    if net <= 0 or any(x.get("unit_cost", "") == "" for x in quote.lines):
        return None
    cost = sum((_money(Decimal(x["quantity"]) * Decimal(x["unit_cost"])) for x in quote.lines), Decimal("0.00"))
    return _money((net - cost) / net * 100)


def approval_reasons(quote: Quote, rules: QuoteSettings) -> list[str]:
    reasons = []
    if rules.require_approval_always:
        reasons.append("Every quote needs approval.")
    if rules.max_discount_percent is not None and quote.discount_percent > rules.max_discount_percent:
        reasons.append(f"Discount is above {Decimal(rules.max_discount_percent).normalize():f}%.")
    if rules.min_margin_percent is not None:
        margin = margin_percent(quote)
        if margin is None:
            reasons.append("Margin cannot be checked: enter a cost for every item.")
        elif margin < rules.min_margin_percent:
            reasons.append(f"Margin is below {Decimal(rules.min_margin_percent).normalize():f}%.")
    if rules.approval_above_total is not None and quote.total > rules.approval_above_total:
        reasons.append(f"Total is above {rules.approval_above_total:,.2f}.")
    return reasons


def can_send(quote: Quote, rules: QuoteSettings) -> bool:
    if quote.status == S.APPROVED:
        return quote.is_approved
    return quote.status == S.DRAFT and not approval_reasons(quote, rules)


# ------------------------------------------------------------------------------------- history
def _snapshot(quote: Quote) -> None:
    content = {name: getattr(quote, name) for name in CONTENT}
    content = {k: str(v) if isinstance(v, Decimal) else v for k, v in content.items()}
    QuoteVersion.objects.create(company_id=quote.company_id, quote=quote, version=quote.version, content=content)


def _event(quote: Quote, action: str, user, comment: str = "") -> None:
    name = (user.full_name or user.email) if user else ""
    QuoteEvent.objects.create(
        company_id=quote.company_id, quote=quote, action=action, version=quote.version, actor=user, actor_name=name, comment=comment[:500]
    )


def _audit(event: str, quote: Quote, user) -> None:
    security.log_security_event(event, actor=user, identifier="", company_id=str(quote.company_id), quote_id=str(quote.pk))


def _locked(pk) -> Quote:
    return Quote.objects.select_for_update().get(pk=pk)


# ------------------------------------------------------------------------------------- editing
def _with_defaults(company, data: dict) -> dict:
    rules = settings_for(company)
    return {"tax_name": rules.tax_name, "tax_percent": rules.tax_percent, "terms": rules.terms, **data}


@transaction.atomic
def create(company, user, data: dict) -> Quote:
    Company.objects.select_for_update().get(pk=company.pk)  # one numbering at a time per company
    entitlements.consume_weekly(company)
    number = (Quote.objects.for_company(company).aggregate(n=Max("number"))["n"] or 0) + 1
    quote = Quote(company=company, created_by=user, number=number, currency=company.currency)
    _apply(quote, _with_defaults(company, data))
    quote.save()
    _snapshot(quote)
    _event(quote, "created", user)
    return quote


@transaction.atomic
def update(pk, user, data: dict) -> Quote:
    quote = _locked(pk)
    if quote.status in (S.SENDING, S.SENT):
        _fail("quote_already_sent", "A sent quote cannot be changed. Revise it instead.")
    before = [getattr(quote, name) for name in CONTENT]
    _apply(quote, data)
    if before == [getattr(quote, name) for name in CONTENT]:
        return quote  # saving without changes must not withdraw an approval
    withdrawn = quote.status in (S.APPROVED, S.PENDING_APPROVAL)
    quote.version += 1
    quote.status = S.DRAFT
    quote.save()
    _snapshot(quote)
    _event(quote, "edited", user, "Approval withdrawn because the quote changed." if withdrawn else "")
    return quote


@transaction.atomic
def revise(pk, user) -> Quote:
    quote = _locked(pk)
    if quote.status != S.SENT:
        _fail("quote_not_sent", "Only a sent quote can be revised.")
    quote.version += 1
    quote.status, quote.sent_at, quote.sent_from = S.DRAFT, None, ""
    quote.save()
    _snapshot(quote)
    _event(quote, "revised", user)
    return quote


# ------------------------------------------------------------------------------------- approval
@transaction.atomic
def submit(pk, user, comment: str = "") -> Quote:
    quote = _locked(pk)
    if quote.status not in (S.DRAFT, S.CHANGES_REQUESTED, S.REJECTED):
        _fail("quote_not_submittable", "This quote cannot be submitted for approval now.")
    quote.status = S.PENDING_APPROVAL
    quote.save(update_fields=["status", "updated_at"])
    _event(quote, "submitted", user, comment)
    return quote


@transaction.atomic
def decide(pk, user, decision: str, version: int, comment: str = "") -> Quote:
    """``decision`` is approved, changes_requested or rejected. ``version`` is what the approver was looking at."""
    quote = _locked(pk)
    if quote.status != S.PENDING_APPROVAL:
        _fail("quote_not_pending", "This quote is not waiting for approval.")
    if version != quote.version:
        _fail("quote_changed", "The quote changed while you were reviewing it. Reload and check it again.")
    if decision != S.APPROVED and not comment.strip():
        _fail("comment_required", "Add a comment explaining why.", 400)
    quote.status = decision
    if decision == S.APPROVED:
        quote.approved_version = quote.version
    quote.save(update_fields=["status", "approved_version", "updated_at"])
    _event(quote, decision, user, comment)
    _audit(f"quote.{decision}", quote, user)
    return quote


# ------------------------------------------------------------------------------------- email
def preview(company, data: dict, existing: Quote | None = None) -> OutgoingMessage:
    """Exactly what would be emailed for this unsaved form. Writes nothing and uses no quota."""
    last = Quote.objects.for_company(company).aggregate(n=Max("number"))["n"] or 0
    quote = Quote(company=company, number=last + 1, currency=company.currency)
    if existing:
        quote.number, quote.currency, quote.created_at = existing.number, existing.currency, existing.created_at
    _apply(quote, _with_defaults(company, data))
    return compose(quote)


def summary_rows(quote: Quote) -> list[tuple[str, str]]:
    """The lines between the items and the total (only when there is a discount or tax)."""
    rows = []
    if quote.discount_amount or quote.tax_percent:
        rows.append(("Subtotal", f"{quote.subtotal:,.2f}"))
    if quote.discount_amount:
        rows.append((f"Discount ({Decimal(quote.discount_percent).normalize():f}%)", f"-{quote.discount_amount:,.2f}"))
    if quote.tax_percent:
        rows.append((f"{quote.tax_name} ({Decimal(quote.tax_percent).normalize():f}%)", f"{quote.tax_amount:,.2f}"))
    return rows


def item_rows(quote: Quote) -> list[tuple[str, str, str, str]]:
    return [
        (x["name"], f"{Decimal(x['quantity']).normalize():f}", f"{Decimal(x['unit_price']):,.2f}", f"{line_amount(x):,.2f}")
        for x in quote.lines
    ]


def validity(quote: Quote) -> str:
    tax = "" if quote.tax_percent else " Prices exclude tax and shipping."
    return f"Valid for {quote.valid_days} days.{tax}"


def compose(quote: Quote) -> OutgoingMessage:
    code, company = quote.code, quote.company.name
    greeting = f"Hello {quote.customer_name}," if quote.customer_name else "Hello,"
    intro = f"Thank you for your enquiry. Here is our quote {code}."
    total = f"{quote.currency} {quote.total:,.2f}"
    rows, summary = item_rows(quote), summary_rows(quote)
    extra = [
        t
        for t in (
            quote.delivery_address and f"Delivery address: {quote.delivery_address}",
            quote.note,
            quote.terms and f"Terms:\n{quote.terms}",
        )
        if t
    ]
    text = "\n\n".join(
        [
            greeting,
            intro,
            "\n".join(f"- {n}: {q} x {p} = {t}" for n, q, p, t in rows),
            "\n".join([*(f"{label}: {value}" for label, value in summary), f"Total: {total}"]),
            validity(quote),
            *extra,
            company,
        ]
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
            "summary": summary,
            "total": total,
            "extras": [validity(quote), *extra, company],
        },
    )
    subject = f"Quote {code} from {company}"
    source = quote.source_message
    if source and source.from_address == quote.customer_email.lower() and source.subject:
        subject = source.subject if source.subject.lower().startswith("re:") else f"Re: {source.subject}"
    return OutgoingMessage(to=[quote.customer_email], subject=" ".join(subject.split()), body_text=text, body_html=html)


def render_pdf(quote: Quote, stamp: str = "") -> bytes:
    return pdf.render(quote, settings_for(quote.company), item_rows(quote), summary_rows(quote), validity(quote), stamp)


@transaction.atomic
def _claim(pk) -> tuple[Quote, str, MailboxConnection]:
    """Check that the quote may be sent and mark it as sending, atomically, so edits and approvals cannot race the send."""
    quote = _locked(pk)
    stale = quote.status == S.SENDING and quote.updated_at < timezone.now() - timedelta(minutes=5)  # a send that died
    if quote.status in (S.SENT, S.SENDING) and not stale:
        _fail("quote_already_sent", "This quote has been sent or is being sent.")
    if quote.status == S.PENDING_APPROVAL:
        _fail("approval_required", "This quote is waiting for approval.", 403)
    if quote.status in (S.CHANGES_REQUESTED, S.REJECTED):
        _fail("approval_required", "Edit this quote and get it approved before sending.", 403)
    if not quote.is_approved and approval_reasons(quote, settings_for(quote.company)):
        _fail("approval_required", "This quote needs approval before it can be sent.", 403)
    if not quote.lines:
        _fail("quote_empty", "Add at least one item before sending.", 400)
    source = quote.source_message
    active = MailboxConnection.objects.filter(company=quote.company, status=MailboxConnection.Status.ACTIVE)
    conn = (source and active.filter(pk=source.mailbox_id).first()) or active.order_by("connected_at").first()
    if conn is None:
        _fail("no_mailbox", "Connect your email before sending a quote.")
    previous = S.APPROVED if quote.is_approved else S.DRAFT
    quote.status = S.SENDING
    quote.save(update_fields=["status", "updated_at"])
    return quote, previous, conn


def send(pk, user) -> Quote:
    """Email the quote with its PDF, from the mailbox that received the enquiry (as a reply) or else a connected one."""
    quote, previous, conn = _claim(pk)
    try:
        message = dataclasses.replace(
            compose(quote), attachments=[OutgoingAttachment(f"{quote.code}.pdf", "application/pdf", render_pdf(quote))]
        )
        source = quote.source_message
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

        mail.with_provider(conn, deliver)
    except Exception as exc:
        Quote.objects.filter(pk=quote.pk).update(status=previous)
        _event(quote, "send_failed", user)
        if isinstance(exc, errors.AuthExpired | errors.InsufficientScope):
            _fail("mailbox_not_active", "Reconnect your mailbox, then send again.")
        if isinstance(exc, errors.ProviderError):
            _fail("send_failed", "The email provider did not confirm the send. Check your Sent folder before trying again.", 502)
        raise
    quote.status, quote.sent_at, quote.sent_from = S.SENT, timezone.now(), conn.email_address
    quote.save(update_fields=["status", "sent_at", "sent_from", "updated_at"])
    _event(quote, "sent", user, f"To {quote.customer_email}")
    _audit("quote.sent", quote, user)
    return quote
