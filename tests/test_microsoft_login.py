import pytest

from apps.accounts import services
from apps.tenants.models import Membership

URL = "/api/v1/auth/microsoft/"
TID = "tenant-1"


def claims(**kw):
    base = {
        "tid": TID,
        "oid": "oid-1",
        "sub": "s",
        "email": "Jane@Contoso.test",
        "name": "Jane",
        "xms_edov": True,
        "nonce": "n" * 20,
        "iss": f"https://login.microsoftonline.com/{TID}/v2.0",
    }
    return {**base, **kw}


@pytest.fixture
def stub(monkeypatch, settings):
    settings.MICROSOFT_LOGIN_CLIENT_ID = "cid"

    def _set(c):
        monkeypatch.setattr(services, "verify_microsoft_token", lambda t: c)

    return _set


@pytest.mark.django_db
class TestMicrosoftLogin:
    def test_creates_user_and_company_and_session(self, api, stub):
        stub(claims())
        r = api.post(URL, {"id_token": "x", "nonce": "n" * 20, "company_name": "Contoso"}, format="json")
        assert r.status_code == 200 and r.json()["email"] == "jane@contoso.test"
        assert Membership.objects.filter(user__email="jane@contoso.test", role="owner").exists()
        assert api.get("/api/v1/auth/me/").status_code == 200

    def test_second_login_reuses_account(self, api, stub):
        stub(claims())
        api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json")
        api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json")
        assert Membership.objects.count() == 1

    def test_unverified_email_claim_cannot_create_or_take_over(self, api, stub, tenant_a):
        stub(claims(email="owner@acme.test", xms_edov=False))  # nOAuth: attacker-controlled email claim
        assert api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json").status_code == 400

    def test_verified_domain_links_existing_account(self, api, stub, tenant_a):
        stub(claims(email="owner@acme.test"))
        assert api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json").status_code == 200

    def test_subject_cannot_be_rebound_to_other_identity(self, api, stub, tenant_a):
        stub(claims(email="owner@acme.test"))
        api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json")
        api.post("/api/v1/auth/logout/")
        stub(claims(oid="oid-OTHER", email="owner@acme.test"))
        assert api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json").status_code == 400

    def test_not_configured(self, api, settings):
        settings.MICROSOFT_LOGIN_CLIENT_ID = ""
        assert api.post(URL, {"id_token": "x", "nonce": "n" * 20}, format="json").status_code == 503

    def test_garbage_token_rejected(self, api, settings):
        settings.MICROSOFT_LOGIN_CLIENT_ID = "cid"
        assert api.post(URL, {"id_token": "not.a.jwt", "nonce": "n" * 20}, format="json").status_code == 400

    def test_nonce_mismatch_rejected(self, api, stub):
        stub(claims())
        assert api.post(URL, {"id_token": "x", "nonce": "z" * 20}, format="json").status_code == 400
        assert api.post(URL, {"id_token": "x"}, format="json").status_code == 400
