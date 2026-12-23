"""Tenant isolation: nothing one company does may read, change or reveal another company's records."""

import uuid

import pytest
from django.contrib.admin.sites import site
from django.db import models

from apps.core.models import SecurityEvent
from apps.tenants.models import Company, Membership, TenantOwnedModel
from apps.tenants.permissions import IsTenantMember
from apps.tenants.roles import Role
from tests.factories import add_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def two(tenant_a, tenant_b):
    from apps.tenants.models import Plan

    Plan.objects.filter(code="free").update(max_users=10)
    return tenant_a, tenant_b


def test_member_list_never_includes_other_tenants(two, login):
    (a, owner_a), (b, owner_b) = two
    add_member(a, "s@acme.test")
    add_member(b, "secret@globex.test")
    emails = {m["email"] for m in login(owner_a).get("/api/v1/tenant/members/").json()}
    assert emails == {"owner@acme.test", "s@acme.test"}


def test_cross_tenant_member_id_is_404_for_every_verb(two, login):
    (a, owner_a), (b, owner_b) = two
    victim = Membership.objects.get(user=owner_b)
    c = login(owner_a)
    url = f"/api/v1/tenant/members/{victim.pk}/"
    assert c.get(url).status_code == 404
    assert c.patch(url, {"role": "readonly"}, format="json").status_code == 404
    assert c.delete(url).status_code == 404
    victim.refresh_from_db()
    assert victim.role == Role.OWNER and victim.is_active
    assert c.get(f"/api/v1/tenant/members/{uuid.uuid4()}/").status_code == 404  # same answer as a real foreign id


def test_company_id_in_payloads_cannot_redirect_writes(two, login):
    (a, owner_a), (b, _) = two
    login(owner_a).patch("/api/v1/tenant/", {"id": str(b.pk), "name": "Renamed"}, format="json")
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.name == "Renamed" and b.name == "Globex"


def test_spoofed_company_header_is_rejected(two, login):
    (a, owner_a), (b, _) = two
    c = login(owner_a)
    for value in (str(b.pk), str(uuid.uuid4()), "not-a-uuid", "' OR 1=1 --"):
        r = c.get("/api/v1/tenant/", HTTP_X_COMPANY_ID=value)
        assert r.status_code == 403 and r.json()["error"]["code"] == "tenant_forbidden"
    assert SecurityEvent.objects.filter(event_type="tenant.access_denied").count() == 4


def test_spoofed_header_cannot_escalate_role_of_inactive_membership(two, login):
    (a, owner_a), (b, _) = two
    Membership.objects.create(user=owner_a, company=b, role=Role.OWNER, is_active=False)
    assert login(owner_a).get("/api/v1/tenant/", HTTP_X_COMPANY_ID=str(b.pk)).status_code == 403


def test_object_permission_rejects_foreign_objects(two, rf):
    (a, owner_a), (b, owner_b) = two

    class Req:
        tenant = a

    perm = IsTenantMember()
    assert perm.has_object_permission(Req, None, a) is True
    assert perm.has_object_permission(Req, None, b) is False
    assert perm.has_object_permission(Req, None, Membership.objects.get(user=owner_b)) is False
    assert perm.has_object_permission(Req, None, object()) is False


def test_services_refuse_cross_tenant_membership_even_if_view_scoping_failed(two):
    from rest_framework.exceptions import PermissionDenied

    from apps.tenants import services

    (a, owner_a), (b, owner_b) = two
    actor, foreign = Membership.objects.get(user=owner_a), Membership.objects.get(user=owner_b)
    with pytest.raises(PermissionDenied):
        services.update_member(actor=actor, member=foreign, role="sales", is_active=None)
    with pytest.raises(PermissionDenied):
        services.remove_member(actor=actor, member=foreign)


def test_viewset_mixin_fails_closed_without_a_tenant(two):
    from apps.tenants.permissions import TenantScopedViewSetMixin

    class Base:
        def get_queryset(self):
            return Membership.objects.all()

    class V(TenantScopedViewSetMixin, Base):
        request = type("R", (), {"tenant": None})()

    assert V().get_queryset().count() == 0


def test_tenant_owned_models_must_declare_company(two):
    assert issubclass(Membership, models.Model)
    field = TenantOwnedModel._meta.get_field("company")
    assert field.remote_field.model is Company and not field.null


def test_tenant_owned_queryset_helper_scopes(two):
    (a, _), (b, _) = two
    qs = Membership.objects.all()
    assert {m.company_id for m in qs} == {a.pk, b.pk}
    assert {m.company_id for m in Membership.objects.filter(company=a)} == {a.pk}


def test_audit_events_carry_acting_tenant(two, login):
    (a, owner_a), _ = two
    login(owner_a).patch("/api/v1/tenant/", {"name": "N"}, format="json")
    assert SecurityEvent.objects.get(event_type="tenant.settings_changed").company_id == a.pk


# ---- Django Admin ------------------------------------------------------------
def test_tenant_users_cannot_enter_admin(two, client):
    (a, owner_a), _ = two
    client.force_login(owner_a)
    r = client.get("/admin/tenants/company/")
    assert r.status_code == 302 and "login" in r["Location"]


def test_signup_never_grants_staff_or_superuser(api):
    api.post("/api/v1/auth/signup/", {"email": "n@x.com", "password": "correct-horse-battery-1", "company_name": "N"}, format="json")
    from django.contrib.auth import get_user_model

    u = get_user_model().objects.get(email="n@x.com")
    assert not u.is_staff and not u.is_superuser


def test_staff_without_superuser_sees_no_tenant_data_in_admin(two, client, django_user_model):
    staff = django_user_model.objects.create_user("support@example.com", "correct-horse-battery-1", is_staff=True)
    client.force_login(staff)
    for name in ("company", "membership", "plan", "usagecounter"):
        assert client.get(f"/admin/tenants/{name}/").status_code == 403, name


def test_even_staff_with_model_permissions_cannot_see_tenant_data(two, client, django_user_model):
    from django.contrib.auth.models import Permission

    staff = django_user_model.objects.create_user("support@example.com", "correct-horse-battery-1", is_staff=True)
    staff.user_permissions.set(Permission.objects.filter(content_type__app_label="tenants"))
    client.force_login(staff)
    assert client.get("/admin/tenants/company/").status_code == 403


def test_superuser_admin_screens_render_and_actions_audit(two, client, django_user_model):
    (a, _), (b, _) = two
    su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
    client.force_login(su)
    for name in ("company", "membership", "plan", "usagecounter"):
        assert client.get(f"/admin/tenants/{name}/").status_code == 200, name
    assert client.get(f"/admin/tenants/company/{a.pk}/change/").status_code == 200
    client.post("/admin/tenants/company/", {"action": "suspend", "_selected_action": [str(a.pk)]})
    a.refresh_from_db()
    assert (
        a.status == "suspended"
        and SecurityEvent.objects.filter(event_type="tenant.status_changed", company_id=a.pk, severity="critical").exists()
    )
    client.post("/admin/tenants/company/", {"action": "reactivate", "_selected_action": [str(a.pk)]})
    a.refresh_from_db()
    assert a.status == "active"


def test_admin_role_change_is_audited(two, client, django_user_model):
    (a, owner_a), _ = two
    m = add_member(a, "s@acme.test", Role.SALES)
    su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
    client.force_login(su)
    r = client.post(f"/admin/tenants/membership/{m.pk}/change/", {"user": m.user_id, "company": a.pk, "role": "admin", "is_active": "on"})
    assert r.status_code == 302
    ev = SecurityEvent.objects.get(event_type="membership.role_changed")
    assert ev.actor == su and ev.detail["new_role"] == "admin"


def test_admin_reset_weekly_quota_action(two, client, django_user_model):
    from apps.tenants import entitlements as ent

    (a, _), _ = two
    ent.consume_weekly(a, amount=5)
    su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
    client.force_login(su)
    client.post("/admin/tenants/company/", {"action": "reset_weekly_quota", "_selected_action": [str(a.pk)]})
    assert ent.weekly_used(a, ent.QUOTES_WEEKLY) == 0


def test_plan_in_use_cannot_be_deleted_from_admin(two, client, django_user_model):
    from apps.tenants.models import Plan

    su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
    client.force_login(su)
    plan = Plan.objects.get(code="free")
    assert client.get(f"/admin/tenants/plan/{plan.pk}/delete/").status_code == 403


def test_every_tenant_model_is_registered_platform_only():
    from apps.tenants.admin import PlatformAdminOnly

    for model in (Company, Membership):
        assert isinstance(site._registry[model], PlatformAdminOnly)
