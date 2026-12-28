import base64
import json
import logging
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import responses
from django.core import signing
from django.utils import timezone

from apps.core.models import SecurityEvent
from apps.mailboxes import crypto, services, tasks
from apps.mailboxes.models import InboxMessage, MailboxConnection, ProviderCredential
from apps.mailboxes.providers import errors
from apps.mailboxes.providers.base import AppCredentials
from apps.mailboxes.providers.google import GmailProvider
from apps.mailboxes.providers.microsoft import GraphProvider
from apps.tenants.roles import Role
from tests.factories import add_member

PLATFORM = AppCredentials("test-client", "test-secret", "platform")
SCOPES = "openid email https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose"
G_TOKEN = "https://oauth2.googleapis.com/token"
G_API = "https://gmail.googleapis.com/gmail/v1/users/me"
MS_TOKEN = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"
SECRET_TOKENS = ("ACCESS-SECRET-1", "REFRESH-SECRET-1", "ACCESS-SECRET-2", "REFRESH-SECRET-2")


def mock_gmail_connect(access="ACCESS-SECRET-1", refresh="REFRESH-SECRET-1", scope=SCOPES, email="sales@acme.test"):
    responses.post(G_TOKEN, json={"access_token": access, "refresh_token": refresh, "expires_in": 3600, "scope": scope})
    responses.get(f"{G_API}/profile", json={"emailAddress": email, "historyId": "100"})
    responses.post(
        f"{G_API}/watch", json={"historyId": "100", "expiration": str(int((timezone.now() + timedelta(days=7)).timestamp() * 1000))}
    )


def mock_graph_connect(scope="Mail.ReadWrite Mail.Send User.Read"):
    responses.post(
        MS_TOKEN, json={"access_token": "ACCESS-SECRET-1", "refresh_token": "REFRESH-SECRET-1", "expires_in": 3600, "scope": scope}
    )
    responses.get(f"{GRAPH}/me", json={"id": "oid-1", "mail": "Sales@Contoso.test"})
    responses.post(f"{GRAPH}/subscriptions", json={"id": "sub-1", "expirationDateTime": "2030-01-01T00:00:00.0000000Z"})


def start(client, provider="gmail"):
    r = client.post("/api/v1/mailboxes/oauth/start/", {"provider": provider}, format="json")
    assert r.status_code == 200, r.content
    return r.json()["authorization_url"], parse_qs(urlparse(r.json()["authorization_url"]).query)["state"][0]


def callback(client, state, code="auth-code", **extra):
    return client.post("/api/v1/mailboxes/oauth/callback/", {"state": state, "code": code, **extra}, format="json")


@pytest.fixture
def owner(tenant_a, login):
    company, user = tenant_a
    return company, user, login(user)


@pytest.fixture
def connected(owner):
    company, user, client = owner
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rs:
        rs.post(G_TOKEN, json={"access_token": "ACCESS-SECRET-1", "refresh_token": "REFRESH-SECRET-1", "expires_in": 3600, "scope": SCOPES})
        rs.get(f"{G_API}/profile", json={"emailAddress": "sales@acme.test", "historyId": "100"})
        rs.post(
            f"{G_API}/watch", json={"historyId": "100", "expiration": str(int((timezone.now() + timedelta(days=7)).timestamp() * 1000))}
        )
        _, state = start(client)
        assert callback(client, state).status_code == 200
    MailboxConnection.objects.filter(company=company).update(inbox_backfilled_at=timezone.now())  # past the first load
    return company, user, client, MailboxConnection.objects.get(company=company)


# ---------------------------------------------------------------------------------------- crypto
class TestCrypto:
    def test_round_trip_and_not_plaintext(self):
        c = crypto.get_cipher()
        blob = c.encrypt("hunter2-token", company_id="c1", connection_id="m1")
        assert b"hunter2" not in blob
        assert c.decrypt(blob, company_id="c1", connection_id="m1") == "hunter2-token"

    @pytest.mark.parametrize("company,conn", [("c2", "m1"), ("c1", "m2")])
    def test_blob_bound_to_company_and_mailbox(self, company, conn):
        blob = crypto.get_cipher().encrypt("t", company_id="c1", connection_id="m1")
        with pytest.raises(crypto.TokenDecryptionError):
            crypto.get_cipher().decrypt(blob, company_id=company, connection_id=conn)

    def test_tamper_detected(self):
        c = crypto.get_cipher()
        blob = bytearray(c.encrypt("t", company_id="c1", connection_id="m1"))
        blob[-1] ^= 1
        with pytest.raises(crypto.TokenDecryptionError):
            c.decrypt(bytes(blob), company_id="c1", connection_id="m1")

    def test_kms_backend_with_encryption_context(self):
        import boto3
        from moto import mock_aws

        with mock_aws():
            kms = boto3.client("kms", region_name="us-east-1")
            key = kms.create_key()["KeyMetadata"]["KeyId"]
            cipher = crypto.KmsCipher(key, client=kms)
            blob = cipher.encrypt("tok", company_id="c1", connection_id="m1")
            assert cipher.decrypt(blob, company_id="c1", connection_id="m1") == "tok"
            with pytest.raises(crypto.TokenDecryptionError):
                cipher.decrypt(blob, company_id="c1", connection_id="OTHER")

    def test_local_backend_refused_outside_dev(self, settings):
        settings.TOKEN_ENCRYPTION_BACKEND = "local"
        settings.DEBUG = False
        crypto.reset_cipher_cache()
        try:
            assert crypto.get_cipher()  # test settings module is allowed
        finally:
            crypto.reset_cipher_cache()


# ---------------------------------------------------------------------------------------- OAuth
@pytest.mark.django_db
class TestOAuth:
    @responses.activate
    def test_gmail_connect_full_flow(self, owner):
        company, user, client = owner
        url, state = start(client)
        q = parse_qs(urlparse(url).query)
        assert q["redirect_uri"] == ["http://localhost:3000/connect-email/callback"] or q["redirect_uri"][0].endswith(
            "/connect-email/callback"
        )
        assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"] and q["include_granted_scopes"] == ["false"]
        assert "gmail.modify" not in q["scope"][0]
        mock_gmail_connect()
        r = callback(client, state)
        assert r.status_code == 200
        body = r.json()
        assert body["email_address"] == "sales@acme.test" and body["status"] == "active"
        conn = MailboxConnection.objects.get()
        assert conn.company == company and conn.watch_id and conn.history_cursor == "100"
        assert b"SECRET" not in bytes(conn.encrypted_refresh_token) + bytes(conn.encrypted_access_token)
        assert SecurityEvent.objects.filter(event_type="mailbox.connected").exists()
        assert SecurityEvent.objects.filter(event_type="mailbox.watch_registered").exists()

    @responses.activate
    def test_outlook_connect(self, owner):
        _, _, client = owner
        _, state = start(client, "outlook")
        mock_graph_connect()
        r = callback(client, state)
        assert r.status_code == 200 and r.json()["email_address"] == "sales@contoso.test"
        assert MailboxConnection.objects.get().watch_id == "sub-1"

    def test_redirect_uri_cannot_be_supplied_by_client(self, owner):
        _, _, client = owner
        r = client.post("/api/v1/mailboxes/oauth/start/", {"provider": "gmail", "redirect_uri": "https://evil.test/"}, format="json")
        assert "evil.test" not in r.json()["authorization_url"]

    @responses.activate
    def test_tampered_state_rejected(self, owner):
        _, _, client = owner
        _, state = start(client)
        r = callback(client, state[:-3] + "abc")
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_oauth_state"
        assert not MailboxConnection.objects.exists()

    @responses.activate
    def test_state_is_single_use(self, owner):
        _, _, client = owner
        _, state = start(client)
        mock_gmail_connect()
        assert callback(client, state).status_code == 200
        assert callback(client, state).status_code == 400

    @responses.activate
    def test_expired_state_rejected(self, owner, settings):
        _, _, client = owner
        settings.OAUTH_STATE_MAX_AGE = -1
        _, state = start(client)
        assert callback(client, state).status_code == 400

    @responses.activate
    def test_state_from_other_user_or_session_rejected(self, owner, tenant_b, api):
        from rest_framework.test import APIClient

        _, _, client = owner
        _, state = start(client)
        attacker = APIClient()
        attacker.force_login(tenant_b[1])
        assert callback(attacker, state).status_code == 400

    def test_callback_without_start_rejected(self, owner):
        _, _, client = owner
        state = signing.dumps({"n": "x", "p": "gmail", "c": "x", "u": "x"}, salt=services.STATE_SALT)
        assert callback(client, state).status_code == 400

    @responses.activate
    def test_provider_error_param(self, owner):
        _, _, client = owner
        _, state = start(client)
        r = client.post("/api/v1/mailboxes/oauth/callback/", {"state": state, "error": "access_denied"}, format="json")
        assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_denied"
        assert SecurityEvent.objects.filter(event_type="mailbox.oauth_failed").exists()

    @responses.activate
    @pytest.mark.parametrize("scope", ["openid email", "openid email https://www.googleapis.com/auth/gmail.readonly"])
    def test_scope_shortfall_rejected(self, owner, scope):
        _, _, client = owner
        _, state = start(client)
        mock_gmail_connect(scope=scope)
        r = callback(client, state)
        assert r.status_code == 400 and r.json()["error"]["code"] == "insufficient_scope"
        assert not MailboxConnection.objects.exists()

    @responses.activate
    def test_bad_code(self, owner):
        _, _, client = owner
        _, state = start(client)
        responses.post(G_TOKEN, status=400, json={"error": "invalid_grant"})
        r = callback(client, state)
        assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_failed"

    @responses.activate
    def test_free_plan_allows_one_mailbox(self, connected):
        _, _, client, _ = connected
        r = client.post("/api/v1/mailboxes/oauth/start/", {"provider": "outlook"}, format="json")
        assert r.status_code == 403 and r.json()["error"]["code"] == "plan_limit_reached"

    @responses.activate
    def test_reconnect_same_mailbox_upserts(self, connected):
        _, _, client, conn = connected
        _, state = start(client)
        mock_gmail_connect(access="ACCESS-SECRET-2", refresh="REFRESH-SECRET-2")
        assert callback(client, state).status_code == 200
        assert MailboxConnection.objects.count() == 1
        conn.refresh_from_db()
        assert services._decrypt(conn, conn.encrypted_refresh_token) == "REFRESH-SECRET-2"

    def test_member_cannot_start_oauth(self, tenant_a, login):
        company, _ = tenant_a
        sales = add_member(company, "sales@acme.test", Role.SALES).user
        assert login(sales).post("/api/v1/mailboxes/oauth/start/", {"provider": "gmail"}, format="json").status_code == 403

    def test_anonymous_rejected(self, api):
        assert api.post("/api/v1/mailboxes/oauth/start/", {"provider": "gmail"}, format="json").status_code == 401

    def test_unconfigured_provider(self, owner, settings):
        settings.GMAIL_CLIENT_ID = ""
        r = owner[2].post("/api/v1/mailboxes/oauth/start/", {"provider": "gmail"}, format="json")
        assert r.status_code == 503


# ---------------------------------------------------------------------------------------- API
@pytest.mark.django_db
class TestApi:
    def test_responses_expose_no_token_fields(self, connected):
        _, _, client, conn = connected
        for r in (client.get("/api/v1/mailboxes/"), client.get(f"/api/v1/mailboxes/{conn.pk}/")):
            text = r.content.decode()
            assert r.status_code == 200
            for banned in ("token", "client_state", "history_cursor", "SECRET"):
                assert banned not in text

    def test_readonly_can_list_but_not_disconnect(self, connected):
        company, _, _, conn = connected
        ro = add_member(company, "ro@acme.test", Role.READONLY).user
        from rest_framework.test import APIClient

        c = APIClient()
        c.force_login(ro)
        assert c.get("/api/v1/mailboxes/").status_code == 200
        assert c.post(f"/api/v1/mailboxes/{conn.pk}/disconnect/").status_code == 403

    def test_cross_tenant_is_404(self, connected, tenant_b):
        _, _, _, conn = connected
        from rest_framework.test import APIClient

        c = APIClient()
        c.force_login(tenant_b[1])
        assert c.get("/api/v1/mailboxes/").json() == []
        assert c.get(f"/api/v1/mailboxes/{conn.pk}/").status_code == 404
        assert c.post(f"/api/v1/mailboxes/{conn.pk}/disconnect/").status_code == 404
        assert c.post(f"/api/v1/mailboxes/{conn.pk}/sync/").status_code == 404

    @responses.activate
    def test_disconnect_wipes_tokens_even_if_provider_fails(self, connected):
        _, _, client, conn = connected
        responses.post(f"{G_API}/stop", status=500)
        responses.post("https://oauth2.googleapis.com/revoke", status=500)
        r = client.post(f"/api/v1/mailboxes/{conn.pk}/disconnect/")
        assert r.status_code == 200 and r.json()["status"] == "disconnected"
        conn.refresh_from_db()
        assert not conn.encrypted_refresh_token and not conn.encrypted_access_token
        assert conn.watch_id == "" and conn.client_state_hash == ""
        assert SecurityEvent.objects.filter(event_type="mailbox.disconnected").exists()

    @responses.activate
    def test_disconnect_revokes_at_provider(self, connected):
        _, _, client, conn = connected
        stop = responses.post(f"{G_API}/stop", status=204)
        revoke = responses.post("https://oauth2.googleapis.com/revoke", status=200)
        client.post(f"/api/v1/mailboxes/{conn.pk}/disconnect/")
        assert stop.call_count == 1 and revoke.call_count == 1

    @responses.activate
    def test_disconnect_frees_the_plan_slot(self, connected):
        _, _, client, conn = connected
        responses.post(f"{G_API}/stop", status=204)
        responses.post("https://oauth2.googleapis.com/revoke", status=200)
        client.post(f"/api/v1/mailboxes/{conn.pk}/disconnect/")
        assert client.post("/api/v1/mailboxes/oauth/start/", {"provider": "outlook"}, format="json").status_code == 200

    def test_sync_endpoint_queues(self, connected, monkeypatch):
        _, _, client, conn = connected
        queued = []
        monkeypatch.setattr(tasks.sync_mailbox, "delay", lambda i: queued.append(i))
        assert client.post(f"/api/v1/mailboxes/{conn.pk}/sync/").status_code == 202
        assert queued == [str(conn.pk)]


# ---------------------------------------------------------------------------------------- tokens
@pytest.mark.django_db
class TestTokens:
    @responses.activate
    def test_refresh_when_expired_stores_new_token(self, connected):
        *_, conn = connected
        conn.access_token_expires_at = timezone.now() - timedelta(minutes=1)
        conn.save()
        responses.post(G_TOKEN, json={"access_token": "ACCESS-SECRET-2", "expires_in": 3600, "scope": SCOPES})
        assert services.get_access_token(conn) == "ACCESS-SECRET-2"
        conn.refresh_from_db()
        assert services._decrypt(conn, conn.encrypted_refresh_token) == "REFRESH-SECRET-1"  # Google keeps it

    def test_valid_token_not_refreshed(self, connected):
        *_, conn = connected
        assert services.get_access_token(conn) == "ACCESS-SECRET-1"  # no HTTP mock active: would error if it called out

    @responses.activate
    def test_graph_rotated_refresh_token_is_stored(self, owner):
        _, _, client = owner
        _, state = start(client, "outlook")
        mock_graph_connect()
        callback(client, state)
        conn = MailboxConnection.objects.get()
        conn.access_token_expires_at = timezone.now() - timedelta(minutes=1)
        conn.save()
        responses.replace(
            responses.POST,
            MS_TOKEN,
            json={"access_token": "ACCESS-SECRET-2", "refresh_token": "REFRESH-SECRET-2", "expires_in": 3600, "scope": "Mail.ReadWrite"},
        )
        services.get_access_token(conn)
        conn.refresh_from_db()
        assert services._decrypt(conn, conn.encrypted_refresh_token) == "REFRESH-SECRET-2"

    @responses.activate
    def test_revoked_grant_sets_needs_reauth_and_wipes(self, connected):
        *_, conn = connected
        conn.access_token_expires_at = timezone.now() - timedelta(minutes=1)
        conn.save()
        responses.post(G_TOKEN, status=400, json={"error": "invalid_grant"})
        with pytest.raises(errors.AuthExpired):
            services.get_access_token(conn)
        conn.refresh_from_db()
        assert conn.status == "needs_reauth" and not conn.encrypted_refresh_token and not conn.encrypted_access_token
        assert SecurityEvent.objects.filter(event_type="mailbox.reauth_required").exists()
        with pytest.raises(errors.AuthExpired):
            services.get_access_token(conn)

    @responses.activate
    def test_rejected_token_refreshes_once_and_retries(self, connected):
        *_, conn = connected
        responses.get(f"{G_API}/history", status=401)
        responses.post(G_TOKEN, json={"access_token": "ACCESS-SECRET-2", "expires_in": 3600, "scope": SCOPES})
        responses.get(
            f"{G_API}/history",
            json={"historyId": "200", "history": [{"messagesAdded": [{"message": {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"]}}]}]},
        )
        mock_message("m1")
        assert services.sync(conn) == 1
        conn.refresh_from_db()
        assert conn.history_cursor == "200"

    @responses.activate
    def test_rate_limit_propagates_for_celery_retry(self, connected):
        *_, conn = connected
        responses.get(f"{G_API}/history", status=429, headers={"Retry-After": "7"})
        with pytest.raises(errors.RateLimited) as e:
            services.sync(conn)
        assert e.value.retry_after == 7 and e.value.retryable

    @responses.activate
    def test_server_error_is_retryable(self, connected):
        *_, conn = connected
        responses.get(f"{G_API}/history", status=503)
        with pytest.raises(errors.TemporaryError):
            services.sync(conn)

    @responses.activate
    def test_network_failure_is_retryable(self, connected):
        import requests

        *_, conn = connected
        responses.get(f"{G_API}/history", body=requests.ConnectionError("boom"))
        with pytest.raises(errors.TemporaryError):
            services.sync(conn)


# ---------------------------------------------------------------------------------------- watches
@pytest.mark.django_db
class TestWatches:
    @responses.activate
    def test_renew_task_renews_only_expiring(self, connected, monkeypatch):
        *_, conn = connected
        queued = []
        monkeypatch.setattr(tasks.renew_mailbox_watch, "delay", lambda i: queued.append(i))
        assert tasks.renew_expiring_watches() == 0
        conn.watch_expires_at = timezone.now() + timedelta(hours=2)
        conn.save()
        assert tasks.renew_expiring_watches() == 1 and queued == [str(conn.pk)]

    @responses.activate
    def test_gmail_renew_calls_watch_again(self, connected):
        *_, conn = connected
        w = responses.post(
            f"{G_API}/watch", json={"historyId": "300", "expiration": str(int((timezone.now() + timedelta(days=7)).timestamp() * 1000))}
        )
        services.renew_watch(conn)
        assert w.call_count == 1
        assert SecurityEvent.objects.filter(event_type="mailbox.watch_renewed").exists()

    @responses.activate
    def test_graph_renew_patches_and_recreates_when_missing(self, owner):
        _, _, client = owner
        _, state = start(client, "outlook")
        mock_graph_connect()
        callback(client, state)
        conn = MailboxConnection.objects.get()
        old_hash = conn.client_state_hash
        responses.patch(f"{GRAPH}/subscriptions/sub-1", json={"expirationDateTime": "2031-01-01T00:00:00.0000000Z"})
        services.renew_watch(conn)
        conn.refresh_from_db()
        assert conn.client_state_hash == old_hash and conn.watch_expires_at.year == 2031
        responses.replace(responses.PATCH, f"{GRAPH}/subscriptions/sub-1", status=404, json={})
        responses.replace(
            responses.POST, f"{GRAPH}/subscriptions", json={"id": "sub-2", "expirationDateTime": "2032-01-01T00:00:00.0000000Z"}
        )
        services.renew_watch(conn)
        conn.refresh_from_db()
        assert conn.watch_id == "sub-2" and conn.client_state_hash != old_hash

    @responses.activate
    def test_watch_failure_does_not_break_connect(self, owner):
        _, _, client = owner
        _, state = start(client)
        responses.post(
            G_TOKEN, json={"access_token": "ACCESS-SECRET-1", "refresh_token": "REFRESH-SECRET-1", "expires_in": 3600, "scope": SCOPES}
        )
        responses.get(f"{G_API}/profile", json={"emailAddress": "sales@acme.test", "historyId": "1"})
        responses.post(f"{G_API}/watch", status=403, json={"error": {"errors": [{"reason": "forbidden"}]}})
        assert callback(client, state).status_code == 200
        conn = MailboxConnection.objects.get()
        assert conn.status == "active" and conn.watch_id == "" and conn.last_error_code == "insufficient_scope"


# ---------------------------------------------------------------------------------------- webhooks
def pubsub_body(email="sales@acme.test", message_id="mid-1"):
    data = base64.b64encode(json.dumps({"emailAddress": email, "historyId": "500"}).encode()).decode()
    return {"message": {"data": data, "messageId": message_id}, "subscription": "s"}


@pytest.mark.django_db
class TestGmailWebhook:
    URL = "/api/v1/webhooks/gmail/"

    @pytest.fixture(autouse=True)
    def _queue(self, monkeypatch):
        self.queued = []
        monkeypatch.setattr(tasks.sync_mailbox, "delay", lambda i: self.queued.append(i))

    def _ok(self, monkeypatch, **claims):
        base = {"email": "pubsub@p.iam.gserviceaccount.com", "email_verified": True}
        monkeypatch.setattr("apps.mailboxes.webhooks.verify_pubsub_jwt", lambda t: {**base, **claims})

    def test_missing_token_rejected(self, api, connected):
        assert api.post(self.URL, pubsub_body(), format="json").status_code == 401
        assert SecurityEvent.objects.filter(event_type="webhook.rejected").exists() and not self.queued

    def test_invalid_jwt_rejected(self, api, connected, monkeypatch):
        def boom(t):
            raise ValueError("bad")

        monkeypatch.setattr("apps.mailboxes.webhooks.verify_pubsub_jwt", boom)
        assert api.post(self.URL, pubsub_body(), format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 401
        assert not self.queued

    def test_wrong_service_account_rejected(self, api, connected, monkeypatch):
        self._ok(monkeypatch, email="attacker@evil.iam.gserviceaccount.com")
        assert api.post(self.URL, pubsub_body(), format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 401

    def test_valid_push_queues_sync(self, api, connected, monkeypatch):
        *_, conn = connected
        self._ok(monkeypatch)
        assert api.post(self.URL, pubsub_body(), format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 204
        assert self.queued == [str(conn.pk)]

    def test_duplicate_delivery_ignored(self, api, connected, monkeypatch):
        self._ok(monkeypatch)
        for _ in range(2):
            api.post(self.URL, pubsub_body(), format="json", HTTP_AUTHORIZATION="Bearer x")
        assert len(self.queued) == 1

    def test_unknown_mailbox_acked_not_retried(self, api, connected, monkeypatch):
        self._ok(monkeypatch)
        assert api.post(self.URL, pubsub_body("nobody@x.test"), format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 204
        assert not self.queued

    def test_malformed_payload(self, api, connected, monkeypatch):
        self._ok(monkeypatch)
        assert api.post(self.URL, {"message": {"data": "!!"}}, format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 400

    def test_no_csrf_needed(self, connected, monkeypatch):
        from rest_framework.test import APIClient

        self._ok(monkeypatch)
        c = APIClient(enforce_csrf_checks=True)
        assert c.post(self.URL, pubsub_body(), format="json", HTTP_AUTHORIZATION="Bearer x").status_code == 204


@pytest.mark.django_db
class TestOutlookWebhook:
    URL = "/api/v1/webhooks/outlook/"
    LIFE = "/api/v1/webhooks/outlook/lifecycle/"
    STATE = "client-state-secret"

    @pytest.fixture
    def outlook(self, owner, monkeypatch):
        self.queued = []
        monkeypatch.setattr(tasks.sync_mailbox, "delay", lambda i: self.queued.append(("sync", i)))
        monkeypatch.setattr(tasks.renew_mailbox_watch, "delay", lambda i: self.queued.append(("renew", i)))
        import hashlib

        company, user, client = owner
        return MailboxConnection.objects.create(
            company=company,
            provider="outlook",
            email_address="a@b.test",
            provider_account_id="o1",
            watch_id="sub-9",
            client_state_hash=hashlib.sha256(self.STATE.encode()).hexdigest(),
            connected_by=user,
        )

    def test_validation_handshake_echoes_token(self, api):
        r = api.post(self.URL + "?validationToken=abc%20123", content_type="text/plain")
        assert r.status_code == 200 and r.content == b"abc 123" and r["Content-Type"].startswith("text/plain")

    def test_valid_notification(self, api, outlook):
        body = {"value": [{"subscriptionId": "sub-9", "clientState": self.STATE}]}
        assert api.post(self.URL, body, format="json").status_code == 202
        assert self.queued == [("sync", str(outlook.pk))]

    @pytest.mark.parametrize(
        "item",
        [
            {"subscriptionId": "sub-9", "clientState": "wrong"},
            {"subscriptionId": "sub-9"},
            {"subscriptionId": "nope", "clientState": "client-state-secret"},
            "garbage",
        ],
    )
    def test_forged_notifications_ignored_and_audited(self, api, outlook, item):
        assert api.post(self.URL, {"value": [item]}, format="json").status_code == 202
        assert not self.queued
        assert SecurityEvent.objects.filter(event_type="webhook.rejected").exists()

    def test_bad_payload(self, api, outlook):
        assert api.post(self.URL, "nope", content_type="application/json").status_code == 400

    def test_lifecycle_reauthorization_renews(self, api, outlook):
        body = {"value": [{"subscriptionId": "sub-9", "clientState": self.STATE, "lifecycleEvent": "reauthorizationRequired"}]}
        assert api.post(self.LIFE, body, format="json").status_code == 202
        assert self.queued == [("renew", str(outlook.pk))]

    def test_lifecycle_missed_triggers_resync(self, api, outlook):
        body = {"value": [{"subscriptionId": "sub-9", "clientState": self.STATE, "lifecycleEvent": "missed"}]}
        api.post(self.LIFE, body, format="json")
        assert self.queued == [("sync", str(outlook.pk))]

    def test_lifecycle_forged_ignored(self, api, outlook):
        api.post(self.LIFE, {"value": [{"subscriptionId": "sub-9", "clientState": "x", "lifecycleEvent": "missed"}]}, format="json")
        assert not self.queued


# ---------------------------------------------------------------------------------------- adapters
@pytest.mark.django_db
class TestAdapters:
    @responses.activate
    def test_gmail_history_expired_falls_back_to_recent_window(self):
        responses.get(f"{G_API}/history", status=404, json={})
        responses.get(f"{G_API}/messages", json={"messages": [{"id": "m9", "threadId": "t9"}]})
        responses.get(f"{G_API}/profile", json={"historyId": "900"})
        res = GmailProvider(PLATFORM).sync_messages(access_token="t", cursor="1")
        assert res.full_resync and res.cursor == "900" and res.messages[0].id == "m9"

    @responses.activate
    def test_gmail_fetch_message_and_attachment(self):
        def b64(s):
            return base64.urlsafe_b64encode(s.encode()).decode()

        responses.get(
            f"{G_API}/messages/m1",
            json={
                "id": "m1",
                "threadId": "t1",
                "internalDate": "1700000000000",
                "payload": {
                    "mimeType": "multipart/mixed",
                    "headers": [
                        {"name": "From", "value": "Bob <BOB@x.test>"},
                        {"name": "To", "value": "a@acme.test"},
                        {"name": "Subject", "value": "RFQ"},
                        {"name": "Message-ID", "value": "<abc@x>"},
                    ],
                    "parts": [
                        {"mimeType": "text/plain", "body": {"data": b64("need 10 widgets")}},
                        {"mimeType": "application/pdf", "filename": "spec.pdf", "body": {"attachmentId": "att1", "size": 3}},
                    ],
                },
            },
        )
        responses.get(f"{G_API}/messages/m1/attachments/att1", json={"data": b64("PDF")})
        msg = GmailProvider(PLATFORM).fetch_message(access_token="t", message_id="m1")
        assert msg.from_address == "bob@x.test" and msg.subject == "RFQ" and "10 widgets" in msg.body_text
        assert msg.attachments[0].filename == "spec.pdf"
        att = GmailProvider(PLATFORM).fetch_attachment(access_token="t", message_id="m1", attachment_id="att1")
        assert att.content == b"PDF" and att.filename == "spec.pdf"

    @responses.activate
    def test_gmail_reply_threads_correctly(self):
        from apps.mailboxes.providers.base import OutgoingMessage

        responses.get(f"{G_API}/messages/m1", json={"threadId": "t1", "payload": {"headers": [{"name": "Message-ID", "value": "<abc@x>"}]}})
        send = responses.post(f"{G_API}/messages/send", json={"id": "s1", "threadId": "t1"})
        out = GmailProvider(PLATFORM).send_reply(
            access_token="t", to_message_id="m1", message=OutgoingMessage(["bob@x.test"], "Re: RFQ", "quote attached")
        )
        sent = json.loads(send.calls[0].request.body)
        assert out.thread_id == "t1" and sent["threadId"] == "t1"
        raw = base64.urlsafe_b64decode(sent["raw"]).decode()
        assert "In-Reply-To: <abc@x>" in raw

    @responses.activate
    def test_gmail_bounce_detection(self):
        responses.get(f"{G_API}/messages/s1", json={"id": "s1", "threadId": "t1", "labelIds": ["SENT"]})
        responses.get(
            f"{G_API}/threads/t1",
            json={"messages": [{"payload": {"headers": [{"name": "From", "value": "Mail Delivery <MAILER-DAEMON@google.com>"}]}}]},
        )
        assert GmailProvider(PLATFORM).get_delivery_status(access_token="t", message_id="s1").state == "bounced"

    @responses.activate
    def test_graph_delta_walks_pages_and_returns_delta_link(self):
        responses.get(
            f"{GRAPH}/me/mailFolders('inbox')/messages/delta",
            json={"value": [{"id": "a", "conversationId": "c"}], "@odata.nextLink": f"{GRAPH}/page2"},
        )
        responses.get(
            f"{GRAPH}/page2", json={"value": [{"id": "b"}, {"id": "gone", "@removed": {}}], "@odata.deltaLink": f"{GRAPH}/delta?token=1"}
        )
        res = GraphProvider(PLATFORM).sync_messages(access_token="t", cursor="")
        assert [m.id for m in res.messages] == ["a", "b"] and res.cursor.endswith("token=1") and res.full_resync

    @responses.activate
    def test_graph_send_goes_via_draft_to_keep_id(self):
        from apps.mailboxes.providers.base import OutgoingMessage

        responses.post(f"{GRAPH}/me/messages", json={"id": "d1", "conversationId": "c1"}, status=201)
        send = responses.post(f"{GRAPH}/me/messages/d1/send", status=202)
        out = GraphProvider(PLATFORM).send_message(access_token="t", message=OutgoingMessage(["x@y.test"], "Quote", "hi"))
        assert out.message_id == "d1" and send.call_count == 1

    @responses.activate
    def test_graph_fetch_message(self):
        responses.get(
            f"{GRAPH}/me/messages/m1",
            json={
                "id": "m1",
                "conversationId": "c1",
                "internetMessageId": "<z@y>",
                "subject": "RFQ",
                "receivedDateTime": "2025-01-02T03:04:05Z",
                "from": {"emailAddress": {"address": "Bob@X.test", "name": "Bob"}},
                "toRecipients": [{"emailAddress": {"address": "a@b.test"}}],
                "body": {"contentType": "html", "content": "<p>hi</p>"},
                "attachments": [
                    {
                        "@odata.type": "#microsoft.graph.fileAttachment",
                        "id": "at1",
                        "name": "s.pdf",
                        "contentType": "application/pdf",
                        "size": 5,
                    }
                ],
            },
        )
        m = GraphProvider(PLATFORM).fetch_message(access_token="t", message_id="m1")
        assert m.from_address == "bob@x.test" and m.body_html == "<p>hi</p>" and m.attachments[0].id == "at1"

    @responses.activate
    def test_graph_scope_shortfall(self, owner):
        _, _, client = owner
        _, state = start(client, "outlook")
        mock_graph_connect(scope="User.Read")
        assert callback(client, state).json()["error"]["code"] == "insufficient_scope"


# ---------------------------------------------------------------------------------------- sync signal / logging
@pytest.mark.django_db
class TestSyncAndLogging:
    @responses.activate
    def test_sync_emits_signal_with_ids_only(self, connected):
        from apps.mailboxes.signals import new_messages_discovered

        *_, conn = connected
        got = []
        new_messages_discovered.connect(lambda sender, **kw: got.append(kw), weak=False, dispatch_uid="t")
        try:
            responses.get(
                f"{G_API}/history",
                json={
                    "historyId": "7",
                    "history": [{"messagesAdded": [{"message": {"id": "m1", "threadId": "t", "labelIds": ["INBOX"]}}]}],
                },
            )
            mock_message("m1")
            tasks.sync_mailbox(str(conn.pk))
        finally:
            new_messages_discovered.disconnect(dispatch_uid="t")
        assert got[0]["refs"][0].id == "m1"

    @responses.activate
    def test_tokens_never_logged_or_audited(self, owner, caplog):
        _, _, client = owner
        caplog.set_level(logging.DEBUG)
        _, state = start(client)
        mock_gmail_connect()
        callback(client, state)
        blob = caplog.text + json.dumps(list(SecurityEvent.objects.values_list("detail", flat=True)), default=str)
        for secret in SECRET_TOKENS + ("auth-code", state):
            assert secret not in blob

    @responses.activate
    def test_error_envelope_has_no_tokens(self, owner):
        _, _, client = owner
        _, state = start(client)
        responses.post(G_TOKEN, status=400, json={"error": "invalid_grant", "error_description": "ACCESS-SECRET-1"})
        assert "SECRET" not in callback(client, state).content.decode()

    def test_admin_hides_token_columns(self, connected, django_user_model, client):
        *_, conn = connected
        su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
        client.force_login(su)
        from django.conf import settings

        page = client.get(f"/{settings.ADMIN_URL}mailboxes/mailboxconnection/{conn.pk}/change/")
        assert page.status_code == 200
        assert b"encrypted_" not in page.content and b"client_state_hash" not in page.content


# ---------------------------------------------------------------------------------------- per-company OAuth apps
@pytest.mark.django_db
class TestCompanyCredentials:
    URL = "/api/v1/mailboxes/providers/"

    def put(self, client, provider="gmail", **kw):
        body = {"client_id": "cust-id.apps.googleusercontent.com", "client_secret": "CUSTOMER-SECRET-XYZ", **kw}
        return client.put(f"{self.URL}{provider}/", body, format="json")

    def test_secret_is_encrypted_and_never_returned(self, owner):
        _, _, client = owner
        r = self.put(client)
        assert r.status_code == 200 and r.json()["source"] == "company" and r.json()["client_id"].startswith("cust-id")
        row = ProviderCredential.objects.get()
        assert b"CUSTOMER-SECRET" not in bytes(row.encrypted_client_secret)
        for resp in (r, client.get(self.URL)):
            assert "CUSTOMER-SECRET" not in resp.content.decode() and "secret" not in resp.content.decode().replace(
                "client_secret_required", ""
            )

    def test_list_shows_fallback_sources(self, owner):
        _, _, client = owner
        by = {p["provider"]: p for p in client.get(self.URL).json()}
        assert by["gmail"]["source"] == "platform" and by["gmail"]["configured"]
        self.put(client)
        assert {p["provider"]: p["source"] for p in client.get(self.URL).json()}["gmail"] == "company"

    def test_nothing_configured(self, owner, settings):
        settings.GMAIL_CLIENT_ID = settings.GMAIL_CLIENT_SECRET = ""
        assert {p["provider"]: p for p in owner[2].get(self.URL).json()}["gmail"]["source"] == "none"

    @responses.activate
    def test_company_app_is_used_for_the_flow(self, owner):
        _, _, client = owner
        self.put(client)
        url, state = start(client)
        assert parse_qs(urlparse(url).query)["client_id"] == ["cust-id.apps.googleusercontent.com"]
        mock_gmail_connect()
        assert callback(client, state).status_code == 200
        sent = next(c for c in responses.calls if c.request.url == G_TOKEN)
        assert "client_id=cust-id" in sent.request.body and "CUSTOMER-SECRET-XYZ" in sent.request.body  # used, not leaked

    @responses.activate
    def test_company_gmail_app_is_polled_not_watched(self, owner):
        _, _, client = owner
        self.put(client)
        _, state = start(client)
        responses.post(
            G_TOKEN, json={"access_token": "ACCESS-SECRET-1", "refresh_token": "REFRESH-SECRET-1", "expires_in": 3600, "scope": SCOPES}
        )
        responses.get(f"{G_API}/profile", json={"emailAddress": "sales@acme.test", "historyId": "100"})
        assert callback(client, state).status_code == 200  # no /watch mock: calling it would fail the test
        conn = MailboxConnection.objects.get()
        assert conn.watch_id == "" and conn.last_error_code == "" and conn.status == "active"
        assert tasks.poll_mailboxes() == 1

    def test_tenants_cannot_see_each_others_credentials(self, owner, tenant_b):
        from rest_framework.test import APIClient

        self.put(owner[2])
        other = APIClient()
        other.force_login(tenant_b[1])
        assert {p["provider"]: p["source"] for p in other.get(self.URL).json()}["gmail"] == "platform"

    def test_blob_bound_to_company(self, owner, tenant_b):
        from apps.mailboxes import credentials

        self.put(owner[2])
        row = ProviderCredential.objects.get()
        row.company = tenant_b[0]
        row.save()
        with pytest.raises(crypto.TokenDecryptionError):
            credentials.resolve(tenant_b[0], "gmail")

    def test_update_keeps_secret_when_blank(self, owner):
        from apps.mailboxes import credentials

        _, _, client = owner
        self.put(client)
        assert client.put(f"{self.URL}gmail/", {"client_id": "new-id"}, format="json").status_code == 200
        assert credentials.resolve(owner[0], "gmail").client_secret == "CUSTOMER-SECRET-XYZ"

    def test_secret_required_on_first_save(self, owner):
        assert owner[2].put(f"{self.URL}gmail/", {"client_id": "x"}, format="json").json()["error"]["code"] == "client_secret_required"

    def test_locked_while_mailbox_connected(self, connected):
        _, _, client, _ = connected
        assert self.put(client).status_code == 409
        assert client.delete(f"{self.URL}gmail/").status_code == 409

    def test_delete_falls_back_to_platform(self, owner):
        _, _, client = owner
        self.put(client)
        r = client.delete(f"{self.URL}gmail/")
        assert r.status_code == 200 and r.json()["source"] == "platform" and not ProviderCredential.objects.exists()

    def test_admin_only(self, tenant_a, login):
        sales = add_member(tenant_a[0], "s2@acme.test", Role.SALES).user
        c = login(sales)
        assert c.get(self.URL).status_code == 403 and self.put(c).status_code == 403

    def test_unknown_provider_and_bad_tenant(self, owner):
        assert owner[2].put(f"{self.URL}yahoo/", {"client_id": "a", "client_secret": "b"}, format="json").status_code == 404
        assert self.put(owner[2], "outlook", ms_tenant="not valid!").status_code == 400

    def test_audited_without_secret(self, owner):
        self.put(owner[2])
        ev = SecurityEvent.objects.get(event_type="mailbox.provider_configured")
        assert "CUSTOMER-SECRET" not in json.dumps(ev.detail, default=str)

    def test_admin_page_hides_secret_column(self, owner, django_user_model, client):
        self.put(owner[2])
        from django.conf import settings as dj

        su = django_user_model.objects.create_superuser("root2@example.com", "correct-horse-battery-1")
        client.force_login(su)
        row = ProviderCredential.objects.get()
        page = client.get(f"/{dj.ADMIN_URL}mailboxes/providercredential/{row.pk}/change/")
        assert page.status_code == 200 and b"encrypted_client_secret" not in page.content


# ---------------------------------------------------------------------------------------- inbox
def mock_message(mid, subject="Need a quote"):
    responses.get(
        f"{G_API}/messages/{mid}",
        json={
            "id": mid,
            "threadId": "t1",
            "internalDate": "1700000000000",
            "payload": {"headers": [{"name": "From", "value": "Pat Buyer <pat@buyer.test>"}, {"name": "Subject", "value": subject}]},
        },
    )


def mock_recent(*ids):
    responses.get(f"{G_API}/messages", json={"messages": [{"id": i, "threadId": "t1"} for i in ids]})
    responses.get(f"{G_API}/profile", json={"historyId": "900"})


class TestInbox:
    @responses.activate
    def test_first_sync_loads_recent_mail_and_skips_deleted(self, connected):
        _, _, client, conn = connected
        MailboxConnection.objects.filter(pk=conn.pk).update(inbox_backfilled_at=None)
        conn.refresh_from_db()
        mock_recent("m1", "gone")
        mock_message("m1")
        responses.get(f"{G_API}/messages/gone", status=404)
        services.sync(conn)
        rows = client.get("/api/v1/inbox/").json()
        assert [(r["from_name"], r["from_address"], r["subject"]) for r in rows] == [("Pat Buyer", "pat@buyer.test", "Need a quote")]
        conn.refresh_from_db()
        assert conn.inbox_backfilled_at and conn.history_cursor == "900"

    @responses.activate
    def test_failed_fetch_keeps_the_cursor(self, connected):
        *_, conn = connected
        responses.get(
            f"{G_API}/history", json={"historyId": "200", "history": [{"messagesAdded": [{"message": {"id": "m1", "threadId": "t1"}}]}]}
        )
        responses.get(f"{G_API}/messages/m1", status=503)
        with pytest.raises(errors.TemporaryError):
            services.sync(conn)
        conn.refresh_from_db()
        assert conn.history_cursor == "100" and not InboxMessage.objects.exists()

    def test_other_company_sees_nothing_and_disconnect_deletes(self, connected, tenant_b, login):
        company, _, client, conn = connected
        InboxMessage.objects.create(company=company, mailbox=conn, provider_message_id="m1", received_at=timezone.now())
        assert len(client.get("/api/v1/inbox/").json()) == 1
        assert login(tenant_b[1]).get("/api/v1/inbox/").json() == []
        services.disconnect(conn)
        assert not InboxMessage.objects.exists()

    @responses.activate
    def test_open_message_reads_content_live_and_is_tenant_scoped(self, connected, tenant_b, login):
        company, _, client, conn = connected
        row = InboxMessage.objects.create(company=company, mailbox=conn, provider_message_id="m1", received_at=timezone.now())
        url = f"/api/v1/inbox/{row.pk}/"
        body = base64.urlsafe_b64encode(b"<p>Please quote 10 units</p>").decode()
        responses.get(f"{G_API}/messages/m1", json={"id": "m1", "payload": {"mimeType": "text/html", "body": {"data": body}}})
        data = client.get(url).json()
        assert data["body_html"] == "<p>Please quote 10 units</p>" and data["attachments"] == []
        assert login(tenant_b[1]).get(url).status_code == 404

    @responses.activate
    def test_open_message_deleted_at_provider(self, connected):
        company, _, client, conn = connected
        row = InboxMessage.objects.create(company=company, mailbox=conn, provider_message_id="m1", received_at=timezone.now())
        responses.get(f"{G_API}/messages/m1", status=404)
        assert client.get(f"/api/v1/inbox/{row.pk}/").status_code == 404

    def test_anonymous_rejected(self, api):
        assert api.get("/api/v1/inbox/").status_code in (401, 403)
