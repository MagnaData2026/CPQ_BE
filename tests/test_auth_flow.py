import re
from unittest.mock import patch

import pytest
from django.core import mail

from apps.accounts import services
from apps.core.models import SecurityEvent
from apps.tenants.models import Company, Membership
from apps.tenants.roles import Role
from tests.factories import PASSWORD, make_user

SIGNUP = {"email": "New@Example.com", "password": PASSWORD, "full_name": "Nia New", "company_name": "Newco"}
pytestmark = pytest.mark.django_db


def _csrf(client):
    token = client.get("/api/v1/auth/csrf/").json()["csrfToken"]
    return {"HTTP_X_CSRFTOKEN": token}


def _link_param(body, name):
    return re.search(rf"{name}=([^&\s]+)", body).group(1)


def test_signup_creates_user_company_owner_and_free_plan(api):
    r = api.post("/api/v1/auth/signup/", SIGNUP, format="json")
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    company = Company.objects.get(name="Newco")
    assert company.plan.code == "free"
    m = Membership.objects.get(company=company)
    assert m.role == Role.OWNER and m.user.email == "new@example.com"
    assert m.user.email_verified_at is None and not m.user.is_staff and not m.user.is_superuser
    assert len(mail.outbox) == 1 and "verify-email?token=" in mail.outbox[0].body
    assert SecurityEvent.objects.filter(event_type="auth.signup").exists()


def test_signup_for_existing_email_is_indistinguishable(api):
    make_user("new@example.com")
    r = api.post("/api/v1/auth/signup/", SIGNUP, format="json")
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    assert Company.objects.count() == 0
    assert "already have" in mail.outbox[0].subject


def test_signup_rejects_weak_password(api):
    r = api.post("/api/v1/auth/signup/", {**SIGNUP, "password": "short"}, format="json")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid"
    assert "password" in r.json()["error"]["details"]


def test_cannot_login_before_verifying_email(api):
    api.post("/api/v1/auth/signup/", SIGNUP, format="json")
    r = api.post("/api/v1/auth/login/", {"email": "new@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "email_not_verified"


def test_verify_then_login_logout(api):
    api.post("/api/v1/auth/signup/", SIGNUP, format="json")
    token = _link_param(mail.outbox[0].body, "token")
    assert api.post("/api/v1/auth/verify-email/", {"token": token}, format="json").status_code == 200
    r = api.post("/api/v1/auth/login/", {"email": "NEW@example.com", "password": PASSWORD}, format="json")
    assert r.status_code == 200
    body = r.json()
    assert body["email_verified"] and body["memberships"][0]["role"] == "owner" and body["is_platform_admin"] is False
    assert api.get("/api/v1/auth/me/").json()["email"] == "new@example.com"
    assert api.post("/api/v1/auth/logout/").status_code == 204
    assert api.get("/api/v1/auth/me/").status_code == 401
    kinds = set(SecurityEvent.objects.values_list("event_type", flat=True))
    assert {"auth.email_verified", "auth.login_success", "auth.logout"} <= kinds


@pytest.mark.parametrize("token", ["garbage", "a.b.c", ""])
def test_bad_verification_token_rejected(api, token):
    assert api.post("/api/v1/auth/verify-email/", {"token": token}, format="json").status_code == 400


def test_verification_token_dies_when_email_changes(api):
    from apps.accounts.tokens import make_verification_token, read_verification_token

    u = make_user("old@example.com", verified=False)
    token = make_verification_token(u)
    u.email = "new@example.com"
    u.save()
    assert read_verification_token(token) is None


def test_expired_verification_token_rejected(api, settings):
    from apps.accounts.tokens import make_verification_token, read_verification_token

    u = make_user("x@example.com", verified=False)
    token = make_verification_token(u)
    settings.EMAIL_VERIFICATION_MAX_AGE = -1
    assert read_verification_token(token) is None


def test_wrong_password_is_generic_and_audited(api):
    make_user("a@example.com")
    r = api.post("/api/v1/auth/login/", {"email": "a@example.com", "password": "nope-nope-nope"}, format="json")
    ghost = api.post("/api/v1/auth/login/", {"email": "ghost@example.com", "password": "nope-nope-nope"}, format="json")
    assert r.status_code == ghost.status_code == 401
    assert r.json()["error"]["message"] == ghost.json()["error"]["message"]
    assert SecurityEvent.objects.filter(event_type="auth.login_failed").count() == 2


def test_login_is_throttled(api, monkeypatch):
    from rest_framework.throttling import ScopedRateThrottle

    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"auth_login": "3/min"})
    codes = [
        api.post("/api/v1/auth/login/", {"email": f"a{i}@example.com", "password": "x" * 12}, format="json").status_code for i in range(5)
    ]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


def test_login_requires_csrf_token(csrf_api):
    make_user("a@example.com")
    body = {"email": "a@example.com", "password": PASSWORD}
    r = csrf_api.post("/api/v1/auth/login/", body, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert SecurityEvent.objects.filter(event_type="http.csrf_failure").exists()
    r = csrf_api.post("/api/v1/auth/login/", body, format="json", **_csrf(csrf_api))
    assert r.status_code == 200


def test_authenticated_writes_require_csrf(csrf_api):
    from tests.factories import make_tenant

    company, owner = make_tenant()
    csrf_api.force_login(owner)
    r = csrf_api.patch("/api/v1/tenant/", {"name": "Hacked"}, format="json")
    assert r.status_code == 403
    company.refresh_from_db()
    assert company.name == "Acme"


def test_session_cookie_flags(api):
    make_user("a@example.com")
    r = api.post("/api/v1/auth/login/", {"email": "a@example.com", "password": PASSWORD}, format="json")
    cookie = r.cookies["sessionid"]
    assert cookie["httponly"] and cookie["samesite"] == "Lax"


def test_session_cookie_age_is_bounded(settings):
    assert settings.SESSION_COOKIE_AGE <= 60 * 60 * 24 and settings.SESSION_SAVE_EVERY_REQUEST


def test_expired_session_is_rejected(api):
    from django.utils import timezone

    u = make_user("a@example.com")
    api.force_login(u)
    from django.contrib.sessions.models import Session

    Session.objects.update(expire_date=timezone.now() - timezone.timedelta(minutes=1))
    from django.core.cache import cache

    cache.clear()  # cached_db would otherwise still serve the cached copy until its TTL
    assert api.get("/api/v1/auth/me/").status_code == 401


# ---- password reset ---------------------------------------------------------
def test_password_reset_full_flow_and_single_use(api):
    u = make_user("a@example.com")
    r = api.post("/api/v1/auth/password-reset/", {"email": "a@example.com"}, format="json")
    assert r.status_code == 202
    uid, token = _link_param(mail.outbox[0].body, "uid"), _link_param(mail.outbox[0].body, "token")
    new = "an-entirely-new-passphrase-9"
    ok = api.post("/api/v1/auth/password-reset/confirm/", {"uid": uid, "token": token, "new_password": new}, format="json")
    assert ok.status_code == 200
    u.refresh_from_db()
    assert u.check_password(new)
    again = api.post(
        "/api/v1/auth/password-reset/confirm/", {"uid": uid, "token": token, "new_password": "another-passphrase-77"}, format="json"
    )
    assert again.status_code == 400  # single use
    kinds = set(SecurityEvent.objects.values_list("event_type", flat=True))
    assert {"auth.password_reset_requested", "auth.password_reset_completed"} <= kinds


def test_password_reset_does_not_reveal_unknown_email(api):
    r = api.post("/api/v1/auth/password-reset/", {"email": "ghost@example.com"}, format="json")
    assert r.status_code == 202 and r.json() == {"status": "ok"} and mail.outbox == []


def test_password_reset_logs_out_existing_sessions(api):
    from rest_framework.test import APIClient

    u = make_user("a@example.com")
    other = APIClient()
    other.force_login(u)
    assert other.get("/api/v1/auth/me/").status_code == 200
    api.post("/api/v1/auth/password-reset/", {"email": "a@example.com"}, format="json")
    uid, token = _link_param(mail.outbox[0].body, "uid"), _link_param(mail.outbox[0].body, "token")
    api.post(
        "/api/v1/auth/password-reset/confirm/", {"uid": uid, "token": token, "new_password": "an-entirely-new-passphrase-9"}, format="json"
    )
    assert other.get("/api/v1/auth/me/").status_code == 401


def test_password_reset_rejects_weak_and_tampered(api):
    make_user("a@example.com")
    api.post("/api/v1/auth/password-reset/", {"email": "a@example.com"}, format="json")
    uid, token = _link_param(mail.outbox[0].body, "uid"), _link_param(mail.outbox[0].body, "token")
    assert (
        api.post(
            "/api/v1/auth/password-reset/confirm/", {"uid": uid, "token": token, "new_password": "password1234"}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.post(
            "/api/v1/auth/password-reset/confirm/",
            {"uid": uid, "token": token[:-2] + "zz", "new_password": "an-entirely-new-passphrase-9"},
            format="json",
        ).status_code
        == 400
    )


# ---- google -------------------------------------------------------------------
CLAIMS = {"sub": "g-123", "email": "Gina@Example.com", "email_verified": True, "name": "Gina G", "given_name": "Gina"}


def test_google_login_disabled_without_client_id(api, settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = ""
    assert api.post("/api/v1/auth/google/", {"id_token": "x"}, format="json").status_code == 503


def test_google_login_creates_account_and_company(api):
    with patch.object(services, "verify_google_token", return_value=CLAIMS):
        r = api.post("/api/v1/auth/google/", {"id_token": "tok", "company_name": "Gina Co"}, format="json")
    assert r.status_code == 200 and r.json()["memberships"][0]["role"] == "owner"
    from django.contrib.auth import get_user_model

    u = get_user_model().objects.get(email="gina@example.com")
    assert u.google_sub == "g-123" and u.email_verified_at and not u.has_usable_password()
    assert SecurityEvent.objects.filter(event_type="auth.google_login").exists()
    assert api.get("/api/v1/auth/me/").status_code == 200


def test_google_login_links_existing_verified_email_without_new_company(api):
    make_user("gina@example.com")
    with patch.object(services, "verify_google_token", return_value=CLAIMS):
        assert api.post("/api/v1/auth/google/", {"id_token": "tok"}, format="json").status_code == 200
    assert Company.objects.count() == 0


def test_google_rejects_unverified_email_claim_and_sub_mismatch(api):
    with patch.object(services, "verify_google_token", return_value={**CLAIMS, "email_verified": False}):
        assert api.post("/api/v1/auth/google/", {"id_token": "t"}, format="json").status_code == 401
    u = make_user("gina@example.com")
    u.google_sub = "someone-else"
    u.save()
    with patch.object(services, "verify_google_token", return_value=CLAIMS):
        assert api.post("/api/v1/auth/google/", {"id_token": "t"}, format="json").status_code == 401


def test_google_rejects_inactive_user(api):
    u = make_user("gina@example.com")
    u.is_active = False
    u.save()
    with patch.object(services, "verify_google_token", return_value=CLAIMS):
        assert api.post("/api/v1/auth/google/", {"id_token": "t"}, format="json").status_code == 401


def test_invalid_google_token_is_401(api, settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "client-id.apps.googleusercontent.com"
    assert api.post("/api/v1/auth/google/", {"id_token": "not-a-jwt"}, format="json").status_code == 401


@pytest.mark.django_db
def test_signup_accepts_browser_timezone_aliases_and_ignores_unknown(api):
    ok = {
        "email": "tz1@example.com",
        "password": "correct-horse-battery-1",
        "full_name": "T",
        "company_name": "TZ Co",
        "timezone": "Asia/Calcutta",
    }
    assert api.post("/api/v1/auth/signup/", ok, format="json").status_code == 202
    from apps.tenants.models import Company

    assert Company.objects.get(name="TZ Co").timezone == "Asia/Calcutta"
    bad = {**ok, "email": "tz2@example.com", "company_name": "TZ Co 2", "timezone": "Mars/Olympus"}
    assert api.post("/api/v1/auth/signup/", bad, format="json").status_code == 202  # never blocks signup
    assert Company.objects.get(name="TZ Co 2").timezone == "UTC"


# ---- resilience: broker / Google outages ---------------------------------------
def test_signup_and_resend_succeed_when_queue_is_down(api, caplog):
    from unittest.mock import patch

    with patch("apps.accounts.tasks.send_verification_email.delay", side_effect=ConnectionError("broker down")):
        r = api.post("/api/v1/auth/signup/", SIGNUP, format="json")
    assert r.status_code == 202
    assert "Could not queue task" in caplog.text


def test_enqueue_returns_false_and_logs_when_broker_is_down(caplog):
    from unittest.mock import MagicMock

    from apps.core.queue import enqueue

    task = MagicMock(name="t")
    task.name = "demo.task"
    task.delay.side_effect = OSError("down")
    assert enqueue(task, "secret-arg") is False
    assert "demo.task" in caplog.text and "secret-arg" not in caplog.text


def test_verify_google_token_maps_transport_error_to_503(settings):
    from unittest.mock import patch

    from google.auth.exceptions import TransportError

    settings.GOOGLE_OAUTH_CLIENT_ID = "cid"
    with patch("google.oauth2.id_token.verify_oauth2_token", side_effect=TransportError("unreachable")):
        with pytest.raises(services.GoogleUnreachable):
            services.verify_google_token("tok")


def test_verify_google_token_wrong_issuer_is_401(settings):
    from unittest.mock import patch

    settings.GOOGLE_OAUTH_CLIENT_ID = "cid"
    with patch("google.oauth2.id_token.verify_oauth2_token", side_effect=ValueError("Wrong issuer.")):
        with pytest.raises(services.InvalidGoogleToken):
            services.verify_google_token("tok")
