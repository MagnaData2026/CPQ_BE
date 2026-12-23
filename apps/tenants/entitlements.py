"""Plan-entitlement service: the single place that answers "is this company allowed to do X?".

Limits live on ``Plan`` (blank = unlimited). Static limits (users, mailboxes, products...) are checked
against a live count; the weekly quote limit is metered with ``UsageCounter``.
"""

from __future__ import annotations

import zoneinfo
from collections.abc import Callable
from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from .models import Company, Membership, UsageCounter

USERS, QUOTES_WEEKLY, MAILBOXES, QUOTE_TEMPLATES, PRODUCTS, FOLLOWUPS_PER_QUOTE = (
    "users",
    "quotes_weekly",
    "mailboxes",
    "quote_templates",
    "products",
    "followups_per_quote",
)
PLAN_FIELD = {
    USERS: "max_users",
    QUOTES_WEEKLY: "quotes_per_week",
    MAILBOXES: "max_mailboxes",
    QUOTE_TEMPLATES: "max_quote_templates",
    PRODUCTS: "max_products",
    FOLLOWUPS_PER_QUOTE: "followup_reminders_per_quote",
}


class EntitlementExceeded(APIException):
    status_code = 403
    default_code = "plan_limit_reached"
    default_detail = "Your plan limit has been reached."

    def __init__(self, metric: str, limit: int):
        super().__init__(f"Your plan allows {limit} for {metric.replace('_', ' ')}. Upgrade to add more.")
        self.metric, self.limit = metric, limit


def limit_for(company: Company, metric: str) -> int | None:
    return getattr(company.plan, PLAN_FIELD[metric])


# Later phases register how to count what they own (mailboxes, products...). Until then they count as zero.
_COUNTERS: dict[str, Callable[[Company], int]] = {
    USERS: lambda c: Membership.objects.filter(company=c, is_active=True).count(),
}


def register_usage_counter(metric: str, fn: Callable[[Company], int]) -> None:
    _COUNTERS[metric] = fn


def current_usage(company: Company, metric: str) -> int:
    if metric == QUOTES_WEEKLY:
        return weekly_used(company, QUOTES_WEEKLY)
    return _COUNTERS.get(metric, lambda c: 0)(company)


def ensure_within_limit(company: Company, metric: str, adding: int = 1) -> None:
    """Raise EntitlementExceeded if adding ``adding`` more would pass the plan limit."""
    limit = limit_for(company, metric)
    if limit is not None and current_usage(company, metric) + adding > limit:
        raise EntitlementExceeded(metric, limit)


def week_start(company: Company, now: datetime | None = None) -> date:
    """Monday of the current week in the company's own timezone."""
    local = (now or timezone.now()).astimezone(zoneinfo.ZoneInfo(company.timezone))
    return (local - timedelta(days=local.weekday())).date()


def weekly_used(company: Company, metric: str) -> int:
    row = UsageCounter.objects.filter(company=company, metric=metric, period_start=week_start(company)).first()
    return row.count if row else 0


@transaction.atomic
def consume_weekly(company: Company, metric: str = QUOTES_WEEKLY, amount: int = 1) -> UsageCounter:
    """Atomically spend weekly quota; raises EntitlementExceeded (and spends nothing) when over the limit."""
    start = week_start(company)
    UsageCounter.objects.get_or_create(company=company, metric=metric, period_start=start)
    row = UsageCounter.objects.select_for_update().get(company=company, metric=metric, period_start=start)
    limit = limit_for(company, metric)
    if limit is not None and row.count + amount > limit:
        raise EntitlementExceeded(metric, limit)
    row.count += amount
    row.save(update_fields=["count"])
    return row


def snapshot(company: Company) -> dict:
    out = {}
    for metric in PLAN_FIELD:
        limit, used = limit_for(company, metric), current_usage(company, metric)
        out[metric] = {"limit": limit, "used": used, "remaining": None if limit is None else max(limit - used, 0)}
    out[QUOTES_WEEKLY]["resets_on"] = (week_start(company) + timedelta(days=7)).isoformat()
    return out
