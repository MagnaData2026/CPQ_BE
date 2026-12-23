"""Tenant roles. 'Platform Super Admin' is not a tenant role: it is User.is_superuser (Django Admin only)."""

from django.db import models


class Role(models.TextChoices):
    OWNER = "owner", "Tenant Owner"
    ADMIN = "admin", "Tenant Admin"
    SALES = "sales", "Sales Representative"
    READONLY = "readonly", "Read-Only User"


RANK = {Role.READONLY: 10, Role.SALES: 20, Role.ADMIN: 30, Role.OWNER: 40}


def at_least(role: str, minimum: str) -> bool:
    return RANK.get(role, 0) >= RANK[minimum]


# Which roles each role may grant or modify. Owners are never granted through the API (ownership transfer is a separate flow).
ASSIGNABLE = {
    Role.OWNER: {Role.ADMIN, Role.SALES, Role.READONLY},
    Role.ADMIN: {Role.SALES, Role.READONLY},
}


# Roles that can be granted through the API (everything except Owner).
ASSIGNABLE_CHOICES = [(r.value, r.label) for r in (Role.ADMIN, Role.SALES, Role.READONLY)]
