"""Tiny test helpers (no factory library needed)."""

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.tenants.models import Membership
from apps.tenants.roles import Role
from apps.tenants.services import create_company_with_owner

PASSWORD = "correct-horse-battery-1"
User = get_user_model()


def make_user(email="u@example.com", verified=True, **kw):
    user = User.objects.create_user(email, PASSWORD, **kw)
    if verified:
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at"])
    return user


def make_tenant(name="Acme", owner_email="owner@acme.test"):
    """A company on the Free plan with a verified owner. Returns (company, owner_user)."""
    owner = make_user(owner_email)
    return create_company_with_owner(owner, name), owner


def add_member(company, email, role=Role.SALES, plan_limit_bypass=True):
    user = make_user(email)
    return Membership.objects.create(user=user, company=company, role=role)
