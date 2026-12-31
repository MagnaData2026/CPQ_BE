import base64
import json
from decimal import Decimal

import pytest
import responses
from django.utils import timezone

from apps.ai import services, tasks
from apps.ai.models import AiDraft
from apps.catalog.models import Product
from apps.mailboxes.models import InboxMessage
from apps.mailboxes.providers.base import MessageRef
from apps.quotes.models import Quote
from apps.tenants.models import Plan
from apps.tenants.roles import Role
from tests.factories import add_member
from tests.test_mailboxes import G_API, connected, owner  # noqa: F401  (fixtures)

OR_URL = "https://openrouter.ai/api/v1/chat/completions"


@pytest.fixture
def shop(connected, settings):  # noqa: F811
    settings.OPENROUTER_API_KEY = "test-key"
    company, user, client, conn = connected
    Product.objects.create(company=company, sku="B8", name="Bolt M8", price="10.00", min_price="8.00", cost="6.00")
    Product.objects.create(company=company, sku="N8", name="Nut M8", price="2.00")
    return company, client, conn


def mail(company, conn, mid="m1", body="Please quote 100 M8 bolts", thread="t1", subject="Need bolts"):
    row = InboxMessage.objects.create(
        company=company,
        mailbox=conn,
        provider_message_id=mid,
        thread_id=thread,
        from_address="pat@buyer.test",
        from_name="Pat",
        subject=subject,
        received_at=timezone.now(),
    )
    data = base64.urlsafe_b64encode(body.encode()).decode()
    responses.get(
        f"{G_API}/messages/{mid}", json={"id": mid, "threadId": thread, "payload": {"mimeType": "text/plain", "body": {"data": data}}}
    )
    return row


def says(content):
    responses.post(OR_URL, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]})


def enquiry(**kw):
    base = {
        "is_quote_request": True,
        "customer_name": "Pat Buyer",
        "customer_company": "Buyer Ltd",
        "delivery_address": "",
        "items": [{"product_ref": "B8", "quantity": 100, "requested_unit_price": None, "other_matching_refs": []}],
        "unmatched_requests": [],
        "requested_discount_percent": None,
        "requested_total": None,
        "asks_for_lower_price": False,
        "questions": [],
        "notes_for_seller": [],
    }
    return {**base, **kw}


def ask_draft(client, row):
    return client.post(f"/api/v1/inbox/{row.pk}/draft-quote/")


def llm_bodies():
    return [c.request.body.decode() for c in responses.calls if c.request.url == OR_URL]


@pytest.mark.parametrize(
    ("asked", "expected"),
    [(None, ("10", "unchanged")), ("12", ("10", "unchanged")), ("9", ("9", "accepted")), ("8", ("8", "accepted")),
     ("1", ("8", "best_offer"))],
)  # fmt: skip
def test_price_stays_between_minimum_and_list(asked, expected):
    price, outcome = services.decide_price(Decimal("10"), Decimal("8"), None if asked is None else Decimal(asked))
    assert (price, outcome) == (Decimal(expected[0]), expected[1])


@responses.activate
def test_enquiry_becomes_a_draft_at_list_price(shop):
    company, client, conn = shop
    row = mail(company, conn)
    says(enquiry(unmatched_requests=["gold washers"]))
    res = ask_draft(client, row)
    assert res.status_code == 202 and res.json()["status"] == "drafted", res.content
    quote = Quote.objects.get()
    assert (quote.status, quote.total, quote.customer_email, quote.note) == ("draft", Decimal("1000.00"), "pat@buyer.test", "")
    assert quote.lines[0]["unit_cost"] == "6.00"
    notes = client.get(f"/api/v1/quotes/{quote.pk}/ai-notes/").json()["notes"]
    assert any("gold washers" in n for n in notes)
    sent = llm_bodies()
    assert len(sent) == 1 and "10.00" not in sent[0] and "8.00" not in sent[0] and "6.00" not in sent[0]  # no prices leave
    assert not any("messages/send" in c.request.url for c in responses.calls)
    assert ask_draft(client, row).json()["status"] == "drafted" and Quote.objects.count() == 1


@pytest.mark.parametrize(("asked", "quoted"), [(9, "9.00"), (2, "8.00")])
@responses.activate
def test_counter_offer_revises_the_sent_quote(shop, asked, quoted):
    company, client, conn = shop
    says(enquiry())
    ask_draft(client, mail(company, conn))
    Quote.objects.update(status="sent", sent_at=timezone.now())
    row = mail(company, conn, mid="m2", body=f"Too high, can you do {asked} each?", subject="Re: Need bolts")
    says(
        enquiry(
            items=[{"product_ref": "B8", "quantity": 100, "requested_unit_price": asked, "other_matching_refs": []}],
            asks_for_lower_price=True,
        )
    )
    says({"message": "Thank you for getting back to us."})
    assert ask_draft(client, row).json()["status"] == "drafted"
    quote = Quote.objects.get()
    assert (quote.status, quote.version, quote.lines[0]["unit_price"]) == ("draft", 3, quoted)  # revised, then changed
    assert quote.note == "Thank you for getting back to us." and quote.source_message_id == row.pk
    reply_request = llm_bodies()[-1]
    assert ("best_offer" if asked == 2 else "accepted") in reply_request and "8.00" not in reply_request


@responses.activate
def test_percentage_discount_cannot_break_the_minimum(shop):
    company, client, conn = shop
    says(enquiry(requested_discount_percent=90, asks_for_lower_price=True))
    says({"message": "This is our best price."})
    ask_draft(client, mail(company, conn))
    assert Quote.objects.get().lines[0]["unit_price"] == "8.00"


@responses.activate
def test_unrelated_mail_is_skipped_and_outage_is_reported(shop):
    company, client, conn = shop
    says(enquiry(is_quote_request=False, items=[]))
    assert ask_draft(client, mail(company, conn)).json()["status"] == "skipped"
    responses.post(OR_URL, status=401)
    res = ask_draft(client, mail(company, conn, mid="m2", thread="t2"))
    assert res.json()["status"] == "failed" and not Quote.objects.exists()


@responses.activate
def test_auto_draft_only_when_switched_on(shop):
    company, client, conn = shop
    row = mail(company, conn)
    refs = [MessageRef(row.provider_message_id)]
    tasks.on_new_messages(None, conn, refs)
    assert not AiDraft.objects.exists()
    assert client.patch("/api/v1/quotes/settings/", {"ai_auto_draft": True}, format="json").status_code == 200
    InboxMessage.objects.update(received_at=timezone.now())
    says(enquiry())
    tasks.on_new_messages(None, conn, refs)
    tasks.on_new_messages(None, conn, refs)
    assert Quote.objects.count() == 1


def test_products_import_limits_and_privacy(shop, login, tenant_b):
    company, client, _ = shop
    csv = "sku,name,price,min_price\nB8,Bolt M8 zinc,11,9\nW8,Washer,1,\n"
    res = client.post("/api/v1/products/import/", {"csv": csv}, format="json")
    assert res.json() == {"created": 1, "updated": 1}, res.content
    bad = client.post("/api/v1/products/import/", {"csv": "sku,name,price,min_price\nX,X,1,5\n"}, format="json")
    assert bad.status_code == 400 and not Product.objects.filter(sku="X").exists()
    Plan.objects.filter(pk=company.plan_id).update(max_products=3)
    over = client.post("/api/v1/products/", {"sku": "Z", "name": "Z", "price": "1"}, format="json")
    assert over.status_code == 403
    reader = login(add_member(company, "reader@acme.test", Role.READONLY).user)
    assert "min_price" not in reader.get("/api/v1/products/").json()[0]
    assert reader.post("/api/v1/products/", {}, format="json").status_code == 403
    assert login(tenant_b[1]).get("/api/v1/products/").json() == []


def test_import_accepts_the_customers_own_column_names(shop):
    company, client, _ = shop
    header = "Product ID,Product Name,Category,Price,Currency,Country,Tax Percentage,Minimum Selling Price,Maximum Selling Price\n"
    row = 'ELE001,5G Smartphone,Mobile,"$1,699.99",{},United States,8%,629.99,1839.99\n'
    res = client.post("/api/v1/products/import/", {"csv": header + row.format(company.currency)}, format="json")
    assert res.json() == {"created": 1, "updated": 0}, res.content
    item = Product.objects.get(sku="ELE001")
    assert (item.name, item.description, item.price, item.min_price) == ("5G Smartphone", "Mobile", Decimal("1699.99"), Decimal("629.99"))
    wrong = client.post("/api/v1/products/import/", {"csv": header + row.format("XYZ")}, format="json")
    assert wrong.status_code == 400 and "XYZ" in wrong.content.decode()


@responses.activate
def test_general_request_offers_other_models_and_answers_questions(shop):
    company, client, conn = shop
    item = {"product_ref": "B8", "quantity": 5, "requested_unit_price": None, "other_matching_refs": ["N8"]}
    says(enquiry(items=[item], questions=["warranty"]))
    says({"message": "We will confirm the warranty shortly."})
    ask_draft(client, mail(company, conn))
    quote = Quote.objects.get()
    assert [x["name"] for x in quote.lines] == ["Bolt M8"] and quote.total == Decimal("50.00")
    assert quote.note == f"We will confirm the warranty shortly.\n\nOther options:\n- Nut M8: {company.currency} 2.00 per pcs"


@responses.activate
def test_too_expensive_without_a_figure_lowers_the_price_in_steps(shop):
    company, client, conn = shop
    says(enquiry(asks_for_lower_price=True))  # "any bulk discount?" on a first enquiry
    says({"message": "We will confirm."})
    ask_draft(client, mail(company, conn))
    assert Quote.objects.get().lines[0]["unit_price"] == "10.00"
    for number, expected in enumerate(["9.00", "8.50"], start=2):
        Quote.objects.update(status="sent", sent_at=timezone.now())
        says(enquiry(asks_for_lower_price=True))
        says({"message": "We have lowered our price."})
        ask_draft(client, mail(company, conn, mid=f"m{number}", body="Too high, cheaper please?"))
        assert Quote.objects.get().lines[0]["unit_price"] == expected
    assert "reduced" in llm_bodies()[-1] and "8.00" not in llm_bodies()[-1]


def test_step_down_stops_at_the_minimum():
    assert services.step_down(Decimal("8"), Decimal("8")) == (Decimal("8"), "best_offer")
    assert services.step_down(Decimal("8.01"), Decimal("8")) == (Decimal("8.01"), "best_offer")


@responses.activate
def test_conversation_shows_both_sides_without_quoted_copies(shop, login, tenant_b):
    company, client, conn = shop
    row = mail(company, conn)

    def message(mid, sender, text, at, labels=()):
        data = base64.urlsafe_b64encode(text.encode()).decode()
        headers = [{"name": "From", "value": sender}]
        payload = {"mimeType": "text/plain", "headers": headers, "body": {"data": data}}
        return {"id": mid, "threadId": "t1", "internalDate": str(at), "labelIds": list(labels), "payload": payload}

    reply = "Too high.\r\n\r\nOn Thu, 31 Dec 2026 at 12:53 PM Shop <\r\nshop@x.test> wrote:\r\n> old quote"
    thread = [
        message("m3", "pat@buyer.test", reply, 3000),
        message("m2", conn.email_address, "Here is our quote.", 2000),
        message("m1", "pat@buyer.test", "Please quote bolts", 1000),
        message("d1", conn.email_address, "unsent", 4000, ["DRAFT"]),
    ]
    responses.get(f"{G_API}/threads/t1", json={"messages": thread})
    url = f"/api/v1/inbox/{row.pk}/conversation/"
    got = client.get(url).json()
    assert [(m["text"], m["outgoing"]) for m in got] == [
        ("Please quote bolts", False),
        ("Here is our quote.", True),
        ("Too high.", False),
    ]
    assert [m["current"] for m in got] == [True, False, False]
    assert [m["html"] for m in got] == ["", "", ""]  # plain emails have no layout to show
    assert login(tenant_b[1]).get(url).status_code == 404
