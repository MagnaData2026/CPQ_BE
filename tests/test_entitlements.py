from datetime import UTC, datetime

import pytest

from apps.core.models import SecurityEvent  # noqa: F401
from apps.tenants import entitlements as ent
from apps.tenants.models import Plan, UsageCounter
from tests.factories import add_member

pytestmark = pytest.mark.django_db


def test_free_plan_seeded_with_expected_limits():
    p = Plan.objects.get(code="free")
    assert (p.max_users, p.quotes_per_week, p.max_mailboxes, p.max_quote_templates, p.max_products, p.followup_reminders_per_quote) == (
        1,
        30,
        1,
        1,
        100,
        1,
    )


def test_second_user_blocked_on_free_plan(tenant_a):
    company, _ = tenant_a
    with pytest.raises(ent.EntitlementExceeded) as e:
        ent.ensure_within_limit(company, ent.USERS)
    assert e.value.get_codes() == "plan_limit_reached" and e.value.limit == 1


def test_weekly_quota_consumed_and_capped(tenant_a):
    company, _ = tenant_a
    for _ in range(30):
        ent.consume_weekly(company)
    assert ent.weekly_used(company, ent.QUOTES_WEEKLY) == 30
    with pytest.raises(ent.EntitlementExceeded):
        ent.consume_weekly(company)
    assert ent.weekly_used(company, ent.QUOTES_WEEKLY) == 30  # a refused request spends nothing


def test_quota_is_per_company(tenant_a, tenant_b):
    for _ in range(30):
        ent.consume_weekly(tenant_a[0])
    ent.consume_weekly(tenant_b[0])  # unaffected by A being at its limit
    assert ent.weekly_used(tenant_b[0], ent.QUOTES_WEEKLY) == 1


def test_week_boundary_uses_company_timezone(tenant_a):
    company, _ = tenant_a
    company.timezone = "Pacific/Auckland"  # UTC+13 in summer
    sunday_utc = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # already Monday 21 Dec in Auckland
    assert ent.week_start(company, sunday_utc).isoformat() == "2026-12-21"
    company.timezone = "UTC"
    assert ent.week_start(company, sunday_utc).isoformat() == "2026-12-14"


def test_new_week_starts_fresh(tenant_a):
    company, _ = tenant_a
    UsageCounter.objects.create(company=company, metric=ent.QUOTES_WEEKLY, period_start="2020-01-06", count=30)
    ent.consume_weekly(company)  # last year's usage does not count
    assert ent.weekly_used(company, ent.QUOTES_WEEKLY) == 1


def test_unlimited_when_limit_blank(tenant_a):
    company, _ = tenant_a
    Plan.objects.filter(pk=company.plan_id).update(quotes_per_week=None, max_users=None)
    company.plan.refresh_from_db()
    for _ in range(35):
        ent.consume_weekly(company)
    add_member(company, "second@acme.test")
    ent.ensure_within_limit(company, ent.USERS)


def test_registered_counter_enforces_static_limits(tenant_a):
    company, _ = tenant_a
    ent.register_usage_counter(ent.PRODUCTS, lambda c: 100)
    try:
        with pytest.raises(ent.EntitlementExceeded):
            ent.ensure_within_limit(company, ent.PRODUCTS)
    finally:
        ent.register_usage_counter(ent.PRODUCTS, lambda c: 0)


def test_entitlements_endpoint(api, tenant_a, login):
    company, owner = tenant_a
    ent.consume_weekly(company, amount=2)
    r = login(owner).get("/api/v1/tenant/entitlements/")
    assert r.status_code == 200
    limits = r.json()["limits"]
    assert limits["quotes_weekly"]["used"] == 2 and limits["quotes_weekly"]["remaining"] == 28 and limits["quotes_weekly"]["limit"] == 30
    assert limits["users"] == {"limit": 1, "used": 1, "remaining": 0}
    assert limits["products"]["limit"] == 100 and "resets_on" in limits["quotes_weekly"]


def test_public_plans_endpoint_lists_only_public_active_plans(api):
    Plan.objects.create(code="secret", name="Secret", is_public=False)
    Plan.objects.create(code="old", name="Old", is_active=False)
    codes = [p["code"] for p in api.get("/api/v1/plans/").json()]
    assert codes == ["free"]
