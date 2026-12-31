"""Turn a received email into a draft quote. Nothing here ever sends anything."""

from __future__ import annotations

import logging
import re
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal

from django.db import transaction
from django.utils import timezone

from apps.catalog.models import Product
from apps.mailboxes import services as mail
from apps.mailboxes.models import InboxMessage
from apps.mailboxes.providers import errors
from apps.mailboxes.text import plain_text
from apps.quotes import services as quotes
from apps.quotes.models import Quote
from apps.tenants import entitlements

from . import llm
from .models import AiDraft

logger = logging.getLogger(__name__)
MAX_EMAIL_CHARS = 30_000
MAX_QUANTITY = Decimal("9999999.99")
CENT = Decimal("0.01")


class AlreadyDrafted(Exception):
    """Another task finished this email first."""


class Skip(Exception):
    """A normal reason not to draft a quote; the text is shown to the user."""


# ------------------------------------------------------------------------------------- pricing (no AI here)
def decide_price(current: Decimal, floor: Decimal, asked: Decimal | None) -> tuple[Decimal, str]:
    """``current`` is what we would charge now; ``floor`` the lowest allowed. Never below the floor, never above current."""
    floor = min(floor, current)
    if asked is None or asked >= current:
        return current, "unchanged"
    if asked >= floor:
        return asked, "accepted"
    return floor, "best_offer"


def _asked_prices(enquiry: llm.Enquiry, lines: list[dict]) -> list[Decimal | None]:
    """The unit price the customer asked for on each line. A discount or target total applies to lines without their own."""
    percent = enquiry.requested_discount_percent
    if percent is None and enquiry.requested_total is not None:
        subtotal = sum((line["current"] * line["quantity"] for line in lines), Decimal("0"))
        if subtotal > 0:
            percent = (1 - enquiry.requested_total / subtotal) * 100
    asked = []
    for line in lines:
        price = line["asked"]
        if price is None and percent is not None and 0 < percent <= 100:
            price = line["current"] * (100 - percent) / 100
        asked.append(None if price is None or price <= 0 else price.quantize(CENT, rounding=ROUND_HALF_UP))
    return asked


def step_down(current: Decimal, floor: Decimal) -> tuple[Decimal, str]:
    """For "too expensive" with no figure: give up half of the remaining room, so later rounds still have some."""
    floor = min(floor, current)
    lower = ((current + floor) / 2).quantize(CENT, rounding=ROUND_UP)
    if lower >= current:  # at the minimum, or too close to it to move
        return current, "best_offer"
    return lower, "reduced"


# ------------------------------------------------------------------------------------- reading
def _fetch_body(row: InboxMessage) -> str:
    if not row.mailbox.is_usable:
        raise llm.AiError("Reconnect this mailbox to read its mail.")
    try:
        msg = mail.with_provider(row.mailbox, lambda p, t: p.fetch_message(access_token=t, message_id=row.provider_message_id))
    except errors.NotFound:
        raise Skip("This email no longer exists in the mailbox.") from None
    except errors.ProviderError:
        raise llm.AiError("Could not load this email. Try again shortly.", retryable=True) from None
    text = plain_text(msg)
    if not text:
        raise Skip("This email has no text to read. Attachments are not read yet.")
    if len(text) > MAX_EMAIL_CHARS:
        raise Skip("This email is too long to read automatically. Create the quote by hand.")
    return text


def _earlier_quote(row: InboxMessage) -> Quote | None:
    """The quote this email replies to: same conversation, or its number in the subject, from the same customer."""
    rows = Quote.objects.for_company(row.company).filter(customer_email__iexact=row.from_address).select_related("source_message")
    if row.thread_id:
        found = rows.filter(source_message__thread_id=row.thread_id, source_message__mailbox=row.mailbox).first()
        if found:
            return found
    code = re.search(r"\bQ-(\d{4,9})\b", row.subject)
    return rows.filter(number=int(code.group(1))).first() if code else None


def _catalogue(products: list[Product]) -> str:
    """What the model sees of the item list: no prices and no costs."""
    return "\n".join(f"{p.sku} | {p.name} | unit: {p.unit} | {p.description}" for p in products)


def _quote_block(quote: Quote | None, products: list[Product]) -> str:
    if quote is None:
        return "None."
    refs = {p.name: p.sku for p in products}
    return "\n".join(f"{refs.get(x['name'], 'not in catalogue')} | {x['name']} | quantity {x['quantity']}" for x in quote.lines)


# ------------------------------------------------------------------------------------- drafting
def _build(record: AiDraft) -> None:
    row = record.message
    company = row.company
    products = list(Product.objects.for_company(company).order_by("sku"))
    if not products:
        raise Skip("Add your items under Products first.")
    body = _fetch_body(row)
    earlier = _earlier_quote(row)
    if earlier is None:
        limit = entitlements.limit_for(company, entitlements.QUOTES_WEEKLY)
        if limit is not None and entitlements.weekly_used(company, entitlements.QUOTES_WEEKLY) >= limit:
            raise Skip("Your weekly quote limit is used up.")  # before paying for a model call
    elif earlier.status == Quote.Status.SENDING:
        raise Skip("The earlier quote is being sent. Try again in a minute.")

    email = f"<email>\nFrom: {row.from_name} <{row.from_address}>\nSubject: {row.subject}\n\n{body}\n</email>"
    enquiry = llm.ask(
        llm.EXTRACT,
        f"<catalogue>\n{_catalogue(products)}\n</catalogue>\n\n<current_quote>\n{_quote_block(earlier, products)}\n</current_quote>"
        f"\n\n{email}",
        llm.Enquiry,
    )
    if not enquiry.is_quote_request:
        raise Skip("This does not look like a request for a quote.")

    notes = [n[:300] for n in enquiry.notes_for_seller]
    notes += [f"Not on your item list, so not quoted: {x[:200]}" for x in enquiry.unmatched_requests]
    previous = {x["name"]: x for x in earlier.lines} if earlier else {}
    by_ref = {p.sku: p for p in products}
    lines: dict[str, dict] = {}
    for item in enquiry.items:
        product = by_ref.get(item.product_ref)
        if product is None or not 0 < item.quantity <= MAX_QUANTITY:
            notes.append("One requested item could not be read reliably. Compare the draft with the email.")
            continue
        quantity = item.quantity.quantize(CENT, rounding=ROUND_UP)
        if product.name in lines:
            lines[product.name]["quantity"] += quantity
            continue
        old = previous.get(product.name)
        current = min(Decimal(old["unit_price"]), product.price) if old else product.price
        lines[product.name] = {"product": product, "quantity": quantity, "current": current, "asked": item.requested_unit_price}
    if not lines:
        raise Skip("None of the requested items are on your item list. " + "; ".join(enquiry.unmatched_requests)[:200])
    # Lines typed by hand on the earlier quote are not in the catalogue, so the AI cannot carry them over.
    catalogue_names = {p.name for p in products}
    notes += [f"Check: '{n}' was on the earlier quote but is not on your item list." for n in previous if n not in catalogue_names]

    rows, outcomes = list(lines.values()), []
    options: dict[str, Product] = {}  # other models that fit a general request: offered in the note, not totalled
    if earlier is None:
        for item in enquiry.items:
            for ref in item.other_matching_refs[:5]:
                other = by_ref.get(ref)
                if other and other.name not in lines:
                    options[other.name] = other
    if options:
        notes.append("Several products fit the request. Check that the right one is quoted.")
    if enquiry.questions:
        notes.append(f"The customer asked about: {', '.join(enquiry.questions)[:200]}. Check that the reply answers this.")
    quoted = []
    asked_prices = _asked_prices(enquiry, rows)
    # Only on a reply to a quote: a first enquiry that mentions bulk discounts must not lower the opening price.
    unnamed = (
        earlier is not None
        and enquiry.asks_for_lower_price
        and all(a is None or a >= x["current"] for x, a in zip(rows, asked_prices, strict=True))
    )
    for line, asked in zip(rows, asked_prices, strict=True):
        product = line["product"]
        price, outcome = decide_price(line["current"], product.floor_price, asked)
        if unnamed:
            price, outcome = step_down(line["current"], product.floor_price)
            outcomes.append(f"{product.name}: {outcome}")
            change = f"reduced from {line['current']:,.2f} to {price:,.2f}" if price < line["current"] else "already at your minimum"
            notes.append(f"{product.name}: customer wants a lower price. Price {change}.")
        elif asked is not None and outcome != "unchanged":
            outcomes.append(f"{product.name}: {outcome}")
            if outcome == "best_offer":
                notes.append(f"{product.name}: customer asked {asked:,.2f}, below your minimum. Quoted {price:,.2f}.")
            else:
                notes.append(f"{product.name}: accepted the customer's price of {price:,.2f}.")
        quoted.append({"name": product.name, "quantity": line["quantity"], "unit_price": price, "unit_cost": product.cost})

    reply = ""
    if outcomes or enquiry.asks_for_lower_price or enquiry.questions or options:
        if enquiry.asks_for_lower_price and not outcomes:
            notes.append("The customer asked about a lower price or discount without a figure. Prices are unchanged.")
        items = "\n".join(f"{x['product'].name} | {x['product'].description}" for x in rows)
        terms = earlier.terms if earlier else quotes.settings_for(company).terms
        context = (
            f"<items>\n{items}\n</items>\n<terms>\n{terms}\n</terms>\n<outcomes>\n"
            + "\n".join(outcomes)
            + f"\n</outcomes>\n<other_options>{'yes' if options else 'no'}</other_options>\n\n{email}"
        )
        reply = llm.ask(llm.REPLY, context, llm.Reply).message.strip()[:1500]
    if options:  # prices are written by code, from the item list
        listed = "\n".join(f"- {p.name}: {company.currency} {p.price:,.2f} per {p.unit or 'unit'}" for p in options.values())
        reply = f"{reply}\n\nOther options:\n{listed}"[:2000]

    data = {"lines": quoted, "note": reply, "source_message": row}
    with transaction.atomic():  # the quote and the record of it are saved together, once
        if AiDraft.objects.select_for_update().get(pk=record.pk).status == AiDraft.Status.DRAFTED:
            raise AlreadyDrafted
        if earlier is None:
            data |= {
                "customer_email": row.from_address,
                "customer_name": (enquiry.customer_name or row.from_name)[:120],
                "customer_company": enquiry.customer_company[:120],
                "delivery_address": enquiry.delivery_address[:300],
            }
            quote = quotes.create(company, None, data)
        else:
            current = Quote.objects.select_for_update().get(pk=earlier.pk)
            if current.status == Quote.Status.SENT:
                quotes.revise(current.pk, None)
            if enquiry.delivery_address:
                data["delivery_address"] = enquiry.delivery_address[:300]
            quote = quotes.update(current.pk, None, data)
        record.status, record.detail = AiDraft.Status.DRAFTED, ""
        record.quote, record.quote_version, record.notes = quote, quote.version, notes
        record.save()


def _close(record: AiDraft, status: str, detail: str) -> AiDraft:
    """Record why there is no draft, unless one was made meanwhile."""
    AiDraft.objects.filter(pk=record.pk).exclude(status=AiDraft.Status.DRAFTED).update(
        status=status, detail=detail[:300], updated_at=timezone.now()
    )
    record.refresh_from_db()
    return record


def draft(pk) -> AiDraft:
    """Process one ``AiDraft``. Retryable errors are re-raised for the task to retry."""
    record = AiDraft.objects.select_related("message__mailbox", "message__company__plan").get(pk=pk)
    if record.status == AiDraft.Status.DRAFTED:
        return record
    failed, skipped = AiDraft.Status.FAILED, AiDraft.Status.SKIPPED
    try:
        _build(record)
    except AlreadyDrafted:
        record.refresh_from_db()
    except Skip as exc:
        return _close(record, skipped, str(exc))
    except llm.AiError as exc:
        _close(record, failed, str(exc))
        if exc.retryable:
            raise
    except errors.AuthExpired:
        return _close(record, failed, "Reconnect your mailbox, then try again.")
    except entitlements.EntitlementExceeded as exc:
        return _close(record, skipped, str(exc.detail))
    except Exception:
        _close(record, failed, "Something went wrong while drafting this quote.")
        raise
    return record
