"""Tenant and membership business rules. Views stay thin; every rule here is covered by tests."""

from __future__ import annotations

import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.text import slugify
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.core import security
from apps.core.queue import enqueue

from . import entitlements
from .models import Company, Membership, Plan
from .roles import ASSIGNABLE, Role

User = get_user_model()


def _unique_slug(name: str) -> str:
    base = slugify(name)[:48] or "company"
    while True:
        slug = f"{base}-{secrets.token_hex(3)}"
        if not Company.objects.filter(slug=slug).exists():
            return slug


@transaction.atomic
def create_company_with_owner(user, name: str, **fields) -> Company:
    plan = Plan.objects.get(code=settings.DEFAULT_PLAN_CODE, is_active=True)
    company = Company.objects.create(name=name.strip(), slug=_unique_slug(name), plan=plan, **fields)
    Membership.objects.create(user=user, company=company, role=Role.OWNER)
    return company


def _active_owner_count(company) -> int:
    return Membership.objects.filter(company=company, role=Role.OWNER, is_active=True).count()


@transaction.atomic
def invite_member(*, actor: Membership, email: str, role: str, full_name: str = "", request=None) -> Membership:
    if role not in ASSIGNABLE.get(actor.role, set()):
        raise PermissionDenied("You cannot assign this role.", code="role_not_assignable")
    company = actor.company
    entitlements.ensure_within_limit(company, entitlements.USERS)

    email = email.strip().lower()
    user = User.objects.filter(email=email).first()
    if user is not None:
        # One company per user for now. Same generic answer whatever the reason, to limit what it reveals.
        raise ValidationError({"email": "This email cannot be added to your company."}, code="email_unavailable")
    user = User.objects.create_user(email, None, full_name=full_name)
    user.set_unusable_password()
    user.save(update_fields=["password"])
    member = Membership.objects.create(user=user, company=company, role=role, invited_by=actor.user)
    security.log_security_event(security.MEMBER_ADDED, request=request, actor=actor.user, member_id=str(member.pk), role=role)
    from apps.accounts.tasks import send_password_reset_email

    transaction.on_commit(lambda: enqueue(send_password_reset_email, str(user.pk), True))
    return member


@transaction.atomic
def update_member(*, actor: Membership, member: Membership, role: str | None, is_active: bool | None, request=None) -> Membership:
    if member.company_id != actor.company_id:  # defence in depth: callers already scope the queryset
        raise PermissionDenied("Not found.", code="not_found")
    if member.pk == actor.pk:
        raise PermissionDenied("You cannot change your own role or status.", code="self_change")
    if member.role == Role.OWNER or member.role not in ASSIGNABLE.get(actor.role, set()):
        raise PermissionDenied("You cannot modify this member.", code="member_not_modifiable")
    old_role = member.role
    if role is not None:
        if role not in ASSIGNABLE.get(actor.role, set()):
            raise PermissionDenied("You cannot assign this role.", code="role_not_assignable")
        member.role = role
    if is_active is not None:
        if is_active and not member.is_active:
            entitlements.ensure_within_limit(actor.company, entitlements.USERS)
        member.is_active = is_active
    member.save()
    if member.role != old_role:
        security.log_security_event(
            security.MEMBER_ROLE_CHANGED,
            request=request,
            actor=actor.user,
            member_id=str(member.pk),
            old_role=old_role,
            new_role=member.role,
        )
    return member


@transaction.atomic
def remove_member(*, actor: Membership, member: Membership, request=None) -> None:
    if member.company_id != actor.company_id:
        raise PermissionDenied("Not found.", code="not_found")
    if member.pk == actor.pk:
        raise PermissionDenied("You cannot remove yourself.", code="self_change")
    if member.role == Role.OWNER or member.role not in ASSIGNABLE.get(actor.role, set()):
        raise PermissionDenied("You cannot remove this member.", code="member_not_modifiable")
    security.log_security_event(security.MEMBER_REMOVED, request=request, actor=actor.user, member_id=str(member.pk), role=member.role)
    member.delete()
