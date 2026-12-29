import base64
import email
from io import BytesIO

import responses
from django.utils import timezone
from PIL import Image

from apps.mailboxes.models import InboxMessage
from apps.quotes.models import Quote
from apps.tenants.models import Plan
from apps.tenants.roles import Role
from tests.factories import add_member
from tests.test_mailboxes import G_API, connected, owner  # noqa: F401  (fixtures)

BODY = {"customer_email": "pat@buyer.test", "customer_name": "Pat", "lines": [{"name": "Bolt <M8>", "quantity": "3", "unit_price": "1.25"}]}


def make(client, **extra):
    return client.post("/api/v1/quotes/", {**BODY, **extra}, format="json")


def sent_mime(call):
    import json

    return email.message_from_bytes(base64.urlsafe_b64decode(json.loads(call.request.body)["raw"]))


def test_create_computes_total_and_numbers(connected):  # noqa: F811
    _, _, client, _ = connected
    first, second = make(client).json(), make(client).json()
    assert (first["code"], first["total"], first["status"]) == ("Q-0001", "3.75", "draft")
    assert second["code"] == "Q-0002"


@responses.activate
def test_send_replies_to_the_enquiry_once(connected):  # noqa: F811
    company, _, client, conn = connected
    source = InboxMessage.objects.create(
        company=company,
        mailbox=conn,
        provider_message_id="m1",
        from_address="pat@buyer.test",
        subject="Need bolts",
        received_at=timezone.now(),
    )
    responses.get(f"{G_API}/messages/m1", json={"threadId": "t1", "payload": {"headers": [{"name": "Message-ID", "value": "<a@b>"}]}})
    responses.post(f"{G_API}/messages/send", json={"id": "s1", "threadId": "t1"})
    quote = make(client, source_message=str(source.pk)).json()
    url = f"/api/v1/quotes/{quote['id']}/"
    res = client.post(f"{url}send/")
    assert res.status_code == 200 and res.json()["status"] == "sent", res.content
    mime = sent_mime(responses.calls[-1])
    assert (mime["To"], mime["Subject"], mime["In-Reply-To"]) == ("pat@buyer.test", "Re: Need bolts", "<a@b>")
    html = next(p for p in mime.walk() if p.get_content_type() == "text/html").get_payload(decode=True).decode()
    assert "Bolt &lt;M8&gt;" in html and "3.75" in html
    assert client.post(f"{url}send/").status_code == 409
    assert client.patch(url, {"note": "x"}, format="json").status_code == 409


@responses.activate
def test_failed_send_stays_a_draft(connected):  # noqa: F811
    _, _, client, _ = connected
    responses.post(f"{G_API}/messages/send", status=503)
    quote = make(client).json()
    assert client.post(f"/api/v1/quotes/{quote['id']}/send/").status_code == 502
    assert Quote.objects.get().status == "draft"


def test_tenant_isolation_and_roles(connected, tenant_b, login):  # noqa: F811
    company, _, client, _ = connected
    quote = make(client).json()
    other = login(tenant_b[1])
    assert other.get("/api/v1/quotes/").json() == []
    assert other.get(f"/api/v1/quotes/{quote['id']}/").status_code == 404
    assert other.post(f"/api/v1/quotes/{quote['id']}/send/").status_code == 404
    reader = login(add_member(company, "reader@acme.test", Role.READONLY).user)
    assert reader.get("/api/v1/quotes/").status_code == 200
    assert make(reader).status_code == 403


def test_bad_lines_rejected(connected):  # noqa: F811
    _, _, client, _ = connected
    assert make(client, lines=[{"name": "x", "quantity": "0", "unit_price": "1"}]).status_code == 400
    assert not Quote.objects.exists()


def test_preview_renders_each_template_and_writes_nothing(connected):  # noqa: F811
    company, _, client, _ = connected
    Plan.objects.filter(pk=company.plan_id).update(max_quote_templates=None)
    seen = set()
    for template in Quote.Template.values:
        res = client.post("/api/v1/quotes/preview/", {**BODY, "template": template, "note": "<script>x</script>"}, format="json")
        assert res.status_code == 200, res.content
        html = res.json()["html"]
        assert "Bolt &lt;M8&gt;" in html and "3.75" in html and "<script>" not in html
        seen.add(html)
    assert len(seen) == 4 and not Quote.objects.exists()
    assert make(client, template="nope").status_code == 400
    assert make(client, template="bold").json()["template"] == "bold"


def test_free_plan_gets_three_templates(connected):  # noqa: F811
    _, _, client, _ = connected
    for template in ("modern", "classic", "minimal"):
        assert make(client, template=template).status_code == 201
    assert make(client, template="bold").status_code == 400
    assert client.post("/api/v1/quotes/preview/", {**BODY, "template": "bold"}, format="json").status_code == 400


# ---------------------------------------------------------------------------------------- phase 4: amounts, approval, PDF
def png_data_url():
    out = BytesIO()
    Image.new("RGB", (40, 20), "navy").save(out, "PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


LINE = {"name": "Pump", "quantity": "2", "unit_price": "100", "unit_cost": "60"}


def post(client, quote, action, **body):
    return client.post(f"/api/v1/quotes/{quote['id']}/{action}/", body, format="json")


def test_discount_tax_margin_and_reasons(connected):  # noqa: F811
    _, _, client, _ = connected
    q = make(client, lines=[LINE], discount_percent="20", tax_percent="18", tax_name="GST").json()
    assert (q["subtotal"], q["discount_amount"], q["tax_amount"], q["total"]) == ("200.00", "40.00", "28.80", "188.80")
    assert q["margin_percent"] == "25.00" and q["approval"]["required"] and not q["can_send"]
    assert client.patch("/api/v1/quotes/settings/", {"min_margin_percent": "30"}, format="json").status_code == 200
    q = client.get(f"/api/v1/quotes/{q['id']}/").json()
    assert len(q["approval"]["reasons"]) == 2


@responses.activate
def test_approval_is_required_and_withdrawn_by_edits(connected):  # noqa: F811
    _, _, client, _ = connected
    responses.post(f"{G_API}/messages/send", json={"id": "s1", "threadId": "t1"})
    quote = make(client, lines=[LINE], discount_percent="15").json()
    res = post(client, quote, "send")
    assert res.status_code == 403 and res.json()["error"]["code"] == "approval_required"
    assert post(client, quote, "approve", version=1).status_code == 409  # not submitted yet
    assert post(client, quote, "submit").json()["status"] == "pending_approval"
    assert post(client, quote, "send").status_code == 403
    assert post(client, quote, "reject", version=1).status_code == 400  # a reason is required
    assert post(client, quote, "request-changes", version=1, comment="Less discount").json()["status"] == "changes_requested"
    assert post(client, quote, "send").status_code == 403
    post(client, quote, "submit")
    assert post(client, quote, "approve", version=1).json()["can_send"]
    url = f"/api/v1/quotes/{quote['id']}/"
    assert client.patch(url, {"discount_percent": "15"}, format="json").json()["status"] == "approved"  # nothing changed
    changed = client.patch(url, {"discount_percent": "50"}, format="json").json()
    assert (changed["status"], changed["version"], changed["approval"]["approved"]) == ("draft", 2, False)
    assert post(client, quote, "send").status_code == 403
    post(client, quote, "submit")
    assert post(client, quote, "approve", version=1).status_code == 409  # stale version
    post(client, quote, "approve", version=2)
    assert post(client, quote, "send").json()["status"] == "sent"
    mime = sent_mime(responses.calls[-1])
    pdf = next(p for p in mime.walk() if p.get_content_type() == "application/pdf")
    assert pdf.get_filename() == "Q-0001.pdf" and pdf.get_payload(decode=True).startswith(b"%PDF")
    history = client.get(f"{url}history/").json()
    assert [v["version"] for v in history["versions"]] == [2, 1]
    assert {e["action"] for e in history["events"]} >= {"created", "submitted", "changes_requested", "approved", "edited", "sent"}
    revised = post(client, quote, "revise").json()
    assert (revised["status"], revised["version"]) == ("draft", 3)


def test_only_admins_decide_and_costs_are_hidden_from_readers(connected, login):  # noqa: F811
    company, _, client, _ = connected
    quote = make(client, lines=[LINE]).json()
    post(client, quote, "submit")
    sales = login(add_member(company, "sales@acme.test", Role.SALES).user)
    assert post(sales, quote, "approve", version=1).status_code == 403
    assert sales.patch("/api/v1/quotes/settings/", {"max_discount_percent": "99"}, format="json").status_code == 403
    reader = login(add_member(company, "reader2@acme.test", Role.READONLY).user)
    data = reader.get(f"/api/v1/quotes/{quote['id']}/").json()
    assert data["lines"][0]["unit_cost"] == "" and data["margin_percent"] is None


def test_logo_terms_defaults_and_pdf(connected, tenant_b, login):  # noqa: F811
    _, _, client, _ = connected
    bad = "data:image/png;base64," + base64.b64encode(b"<svg/>").decode()
    assert client.patch("/api/v1/quotes/settings/", {"logo": bad}, format="json").status_code == 400
    res = client.patch("/api/v1/quotes/settings/", {"logo": png_data_url(), "terms": "Net 30", "tax_percent": "10"}, format="json")
    assert res.status_code == 200 and res.json()["logo"].startswith("data:image/png")
    quote = make(client, lines=[LINE]).json()
    assert (quote["terms"], quote["total"]) == ("Net 30", "220.00")
    pdf = client.get(f"/api/v1/quotes/{quote['id']}/pdf/")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    client.patch(f"/api/v1/quotes/{quote['id']}/", {"note": "new"}, format="json")
    assert client.get(f"/api/v1/quotes/{quote['id']}/pdf/?version=1").content.startswith(b"%PDF")
    assert client.get(f"/api/v1/quotes/{quote['id']}/pdf/?version=9").status_code == 404
    other = login(tenant_b[1])
    assert other.get(f"/api/v1/quotes/{quote['id']}/pdf/").status_code == 404
    assert other.get("/api/v1/quotes/settings/").json()["logo"] == ""


def test_preview_of_a_saved_quote_keeps_its_number(connected, tenant_b, login):  # noqa: F811
    _, _, client, _ = connected
    quote = make(client).json()
    res = client.post("/api/v1/quotes/preview/", {**BODY, "quote": quote["id"]}, format="json").json()
    assert "Q-0001" in res["subject"] and "Q-0002" not in res["html"]
    other = login(tenant_b[1])
    assert other.post("/api/v1/quotes/preview/", {**BODY, "quote": quote["id"]}, format="json").status_code == 404
