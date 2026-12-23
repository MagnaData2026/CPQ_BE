import pytest

from apps.core.models import SecurityEvent
from apps.tenants.models import Company, Membership, Plan
from apps.tenants.roles import Role
from tests.factories import add_member, make_user

pytestmark = pytest.mark.django_db


def test_owner_reads_and_updates_tenant_settings(tenant_a, login):
    company, owner = tenant_a
    c = login(owner)
    assert c.get("/api/v1/tenant/").json()["plan"]["code"] == "free"
    r = c.patch(
        "/api/v1/tenant/", {"name": "Acme Ltd", "currency": "EUR", "timezone": "Europe/Berlin", "industry": "Industrial"}, format="json"
    )
    assert r.status_code == 200
    company.refresh_from_db()
    assert (company.name, company.currency, company.timezone) == ("Acme Ltd", "EUR", "Europe/Berlin")
    ev = SecurityEvent.objects.get(event_type="tenant.settings_changed")
    assert ev.company_id == company.pk and "currency" in ev.detail["fields"]


@pytest.mark.parametrize("payload", [{"currency": "euro"}, {"currency": "eu"}, {"timezone": "Mars/Phobos"}, {"name": ""}])
def test_tenant_settings_validated(tenant_a, login, payload):
    assert login(tenant_a[1]).patch("/api/v1/tenant/", payload, format="json").status_code == 400


def test_plan_status_slug_are_not_writable_by_tenants(tenant_a, login):
    company, owner = tenant_a
    other_plan = Plan.objects.create(code="big", name="Big")
    login(owner).patch("/api/v1/tenant/", {"plan": other_plan.pk, "status": "suspended", "slug": "pwned", "id": "x"}, format="json")
    company.refresh_from_db()
    assert company.plan.code == "free" and company.status == "active" and company.slug != "pwned"


def test_sales_and_readonly_cannot_edit_settings(tenant_a, login):
    company, _ = tenant_a
    for i, role in enumerate([Role.SALES, Role.READONLY]):
        m = add_member(company, f"m{i}@acme.test", role)
        c = login(m.user)
        assert c.get("/api/v1/tenant/").status_code == 200
        assert c.patch("/api/v1/tenant/", {"name": "x"}, format="json").status_code == 403
        c.logout()


def test_suspended_tenant_is_locked_out(tenant_a, login):
    company, owner = tenant_a
    Company.objects.filter(pk=company.pk).update(status="suspended")
    r = login(owner).get("/api/v1/tenant/")
    assert r.status_code == 403 and r.json()["error"]["code"] == "tenant_suspended"


def test_unauthenticated_is_401(api):
    assert api.get("/api/v1/tenant/").status_code == 401
    assert api.get("/api/v1/tenant/members/").status_code == 401


def test_user_without_company_is_forbidden(api, login):
    r = login(make_user("lonely@example.com")).get("/api/v1/tenant/")
    assert r.status_code == 403 and r.json()["error"]["code"] == "tenant_forbidden"


# ---- members ------------------------------------------------------------------
def _grow_plan(company, users=5):
    Plan.objects.filter(pk=company.plan_id).update(max_users=users)
    company.plan.refresh_from_db()


def test_free_plan_blocks_inviting_a_second_user(tenant_a, login):
    r = login(tenant_a[1]).post("/api/v1/tenant/members/", {"email": "x@acme.test", "role": "sales"}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "plan_limit_reached"


def test_invite_member_sends_set_password_email_and_audits(tenant_a, login, django_capture_on_commit_callbacks):
    from django.core import mail

    company, owner = tenant_a
    _grow_plan(company)
    with django_capture_on_commit_callbacks(execute=True):
        r = login(owner).post("/api/v1/tenant/members/", {"email": "New@Acme.test", "role": "sales", "full_name": "Sam"}, format="json")
    assert r.status_code == 201 and r.json()["role"] == "sales" and r.json()["email"] == "new@acme.test"
    assert "reset-password?uid=" in mail.outbox[0].body and "invited" in mail.outbox[0].subject
    assert SecurityEvent.objects.filter(event_type="membership.added", company_id=company.pk).exists()


def test_invited_user_can_set_password_then_login(tenant_a, login, api, django_capture_on_commit_callbacks):
    import re

    from django.core import mail

    company, owner = tenant_a
    _grow_plan(company)
    with django_capture_on_commit_callbacks(execute=True):
        login(owner).post("/api/v1/tenant/members/", {"email": "n@acme.test", "role": "readonly"}, format="json")
    body = mail.outbox[0].body
    uid, token = (re.search(f"{k}=([^&\\s]+)", body).group(1) for k in ("uid", "token"))
    from rest_framework.test import APIClient

    anon = APIClient()
    assert (
        anon.post(
            "/api/v1/auth/password-reset/confirm/",
            {"uid": uid, "token": token, "new_password": "an-entirely-new-passphrase-9"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        anon.post("/api/v1/auth/login/", {"email": "n@acme.test", "password": "an-entirely-new-passphrase-9"}, format="json").status_code
        == 200
    )


def test_cannot_invite_existing_user_or_assign_owner(tenant_a, tenant_b, login):
    company, owner = tenant_a
    _grow_plan(company)
    c = login(owner)
    assert c.post("/api/v1/tenant/members/", {"email": "owner@globex.test", "role": "sales"}, format="json").status_code == 400
    assert c.post("/api/v1/tenant/members/", {"email": "o2@acme.test", "role": "owner"}, format="json").status_code == 400
    assert Membership.objects.filter(company=company).count() == 1


def test_admin_cannot_grant_admin_or_touch_owner(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company)
    admin = add_member(company, "admin@acme.test", Role.ADMIN)
    c = login(admin.user)
    assert c.post("/api/v1/tenant/members/", {"email": "a2@acme.test", "role": "admin"}, format="json").status_code == 403
    owner_m = Membership.objects.get(user=owner)
    assert c.patch(f"/api/v1/tenant/members/{owner_m.pk}/", {"role": "readonly"}, format="json").status_code == 403
    assert c.delete(f"/api/v1/tenant/members/{owner_m.pk}/").status_code == 403
    assert c.patch(f"/api/v1/tenant/members/{admin.pk}/", {"role": "owner"}, format="json").status_code == 400


def test_role_change_is_audited_and_effective(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company)
    sales = add_member(company, "s@acme.test", Role.SALES)
    r = login(owner).patch(f"/api/v1/tenant/members/{sales.pk}/", {"role": "admin"}, format="json")
    assert r.status_code == 200 and r.json()["role"] == "admin"
    ev = SecurityEvent.objects.get(event_type="membership.role_changed")
    assert ev.detail["old_role"] == "sales" and ev.detail["new_role"] == "admin" and ev.actor == owner and ev.severity == "warning"


def test_cannot_change_own_role_or_remove_self(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company)
    admin = add_member(company, "a@acme.test", Role.ADMIN)
    c = login(admin.user)
    assert c.patch(f"/api/v1/tenant/members/{admin.pk}/", {"role": "sales"}, format="json").status_code == 403
    assert c.delete(f"/api/v1/tenant/members/{admin.pk}/").status_code == 403


def test_remove_member_audited(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company)
    m = add_member(company, "gone@acme.test", Role.SALES)
    assert login(owner).delete(f"/api/v1/tenant/members/{m.pk}/").status_code == 204
    assert not Membership.objects.filter(pk=m.pk).exists()
    assert SecurityEvent.objects.filter(event_type="membership.removed").exists()


def test_deactivated_member_loses_access_immediately(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company)
    m = add_member(company, "s@acme.test", Role.SALES)
    c = login(m.user)
    assert c.get("/api/v1/tenant/").status_code == 200
    from rest_framework.test import APIClient

    boss = login(owner, client=APIClient())
    boss.patch(f"/api/v1/tenant/members/{m.pk}/", {"is_active": False}, format="json")
    assert c.get("/api/v1/tenant/").status_code == 403


def test_reactivating_member_respects_user_limit(tenant_a, login):
    company, owner = tenant_a
    _grow_plan(company, 2)
    m = add_member(company, "s@acme.test", Role.SALES)
    c = login(owner)
    c.patch(f"/api/v1/tenant/members/{m.pk}/", {"is_active": False}, format="json")
    add_member(company, "t@acme.test", Role.SALES)  # takes the freed seat
    r = c.patch(f"/api/v1/tenant/members/{m.pk}/", {"is_active": True}, format="json")
    assert r.status_code == 403 and r.json()["error"]["code"] == "plan_limit_reached"


def test_readonly_can_list_but_not_manage(tenant_a, login):
    company, owner = tenant_a
    ro = add_member(company, "ro@acme.test", Role.READONLY)
    c = login(ro.user)
    assert len(c.get("/api/v1/tenant/members/").json()) == 2
    assert c.post("/api/v1/tenant/members/", {"email": "z@acme.test", "role": "sales"}, format="json").status_code == 403


def test_membership_must_be_unique_per_user_company(tenant_a):
    from django.db import IntegrityError, transaction

    company, owner = tenant_a
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=owner, company=company, role=Role.SALES)


def test_multi_company_user_needs_header(tenant_a, tenant_b, login):
    (a, owner_a), (b, _) = tenant_a, tenant_b
    Membership.objects.create(user=owner_a, company=b, role=Role.READONLY)
    c = login(owner_a)
    r = c.get("/api/v1/tenant/")
    assert r.status_code == 403 and r.json()["error"]["code"] == "tenant_required"
    assert c.get("/api/v1/tenant/", HTTP_X_COMPANY_ID=str(b.pk)).json()["name"] == "Globex"
    assert c.get("/api/v1/tenant/", HTTP_X_COMPANY_ID=str(a.pk)).json()["name"] == "Acme"


@pytest.mark.django_db
def test_bad_csrf_on_authenticated_request_uses_retryable_code(csrf_api, tenant_a):
    """Clients refresh their CSRF token and retry only when they see ``csrf_failed``."""
    _, owner = tenant_a
    csrf_api.force_login(owner)
    r = csrf_api.patch("/api/v1/tenant/", {"industry": "Metals"}, format="json", HTTP_X_CSRFTOKEN="stale-token")
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
