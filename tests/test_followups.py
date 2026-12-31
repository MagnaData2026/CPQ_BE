from datetime import timedelta

import responses
from django.utils import timezone

from apps.followups import services
from apps.followups.models import FollowUp
from apps.mailboxes.models import InboxMessage
from apps.quotes.models import Quote
from tests.test_mailboxes import G_API, connected, owner  # noqa: F401  (fixtures)

BODY = {"customer_email": "pat@buyer.test", "lines": [{"name": "Bolt", "quantity": "1", "unit_price": "5"}]}


def sent_quote(client, days_ago=4):
    client.post("/api/v1/quotes/", BODY, format="json")
    Quote.objects.update(status="sent", sent_at=timezone.now() - timedelta(days=days_ago))


@responses.activate
def test_due_reminder_is_drafted_then_sent_once_by_a_person(connected):  # noqa: F811
    _, _, client, _ = connected
    sent_quote(client)
    assert client.get("/api/v1/followups/").json()[0]["status"] == "scheduled"
    assert services.draft_due() == 1
    row = client.get("/api/v1/followups/").json()[0]
    assert row["status"] == "ready" and "Q-0001" in row["text"]
    assert not responses.calls  # drafting sends nothing
    responses.post(f"{G_API}/messages/send", json={"id": "s1", "threadId": "t1"})
    url = f"/api/v1/followups/{row['id']}/send/"
    assert client.post(url, {"text": "Any news?"}, format="json").json()["status"] == "sent"
    assert client.post(url, {"text": "Any news?"}, format="json").status_code == 409
    assert len(responses.calls) == 1


def test_a_reply_stops_it_and_a_new_quote_is_not_due(connected, tenant_b, login):  # noqa: F811
    company, _, client, conn = connected
    sent_quote(client, days_ago=1)
    row = client.get("/api/v1/followups/").json()[0]
    assert services.draft_due() == 0
    assert login(tenant_b[1]).post(f"/api/v1/followups/{row['id']}/cancel/").status_code == 404
    InboxMessage.objects.create(
        company=company, mailbox=conn, provider_message_id="r1", from_address="pat@buyer.test", received_at=timezone.now()
    )
    client = login(connected[1], HTTP_X_COMPANY_ID=str(company.pk))
    assert client.get("/api/v1/followups/").json()[0]["status"] == "replied"
    assert FollowUp.objects.count() == 1
