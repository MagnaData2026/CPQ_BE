import base64
import email

import responses
from django.utils import timezone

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
