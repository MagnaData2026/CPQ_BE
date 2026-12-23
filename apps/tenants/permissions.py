from rest_framework.exceptions import APIException
from rest_framework.permissions import BasePermission

from apps.core import security

from .models import Company
from .roles import Role, at_least


class TenantRequired(APIException):
    status_code = 403
    default_code = "tenant_required"
    default_detail = "Send the X-Company-ID header to choose a company."


class TenantForbidden(APIException):
    status_code = 403
    default_code = "tenant_forbidden"
    default_detail = "You do not have access to this company."


class TenantSuspended(APIException):
    status_code = 403
    default_code = "tenant_suspended"
    default_detail = "This company is suspended. Contact support."


class IsTenantMember(BasePermission):
    """Authenticated, acting inside a tenant they actively belong to, and that tenant is not suspended."""

    def has_permission(self, request, view) -> bool:
        if not (request.user and request.user.is_authenticated):
            return False
        error = getattr(request, "tenant_error", None)
        if error == "tenant_required":
            raise TenantRequired()
        if error:
            security.log_security_event(security.TENANT_FORBIDDEN, request=request, actor=request.user)
            raise TenantForbidden()
        tenant = getattr(request, "tenant", None)
        if tenant is None:
            raise TenantForbidden("You do not belong to a company.")
        if not tenant.is_active:
            raise TenantSuspended()
        return True

    def has_object_permission(self, request, view, obj) -> bool:
        """Object-level tenant check: the record must belong to the acting tenant."""
        owner_id = obj.pk if isinstance(obj, Company) else getattr(obj, "company_id", None)
        return owner_id is not None and owner_id == request.tenant.pk


def min_role(minimum: str):
    """Permission class requiring a tenant role of at least ``minimum`` (owner > admin > sales > readonly)."""

    class _MinRole(IsTenantMember):
        def has_permission(self, request, view) -> bool:
            return super().has_permission(request, view) and at_least(request.membership.role, minimum)

    _MinRole.__name__ = f"MinRole_{minimum}"
    return _MinRole


IsTenantOwner = min_role(Role.OWNER)
IsTenantAdmin = min_role(Role.ADMIN)
IsSalesOrAbove = min_role(Role.SALES)


class IsPlatformAdmin(BasePermission):
    """Platform Super Admin (Django superuser). Never granted through any tenant role."""

    def has_permission(self, request, view) -> bool:
        return bool(request.user and request.user.is_authenticated and request.user.is_superuser)


class TenantScopedViewSetMixin:
    """Fails closed: a viewset on tenant-owned data can only ever see the acting tenant's rows."""

    tenant_field = "company"

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return super().get_queryset().none()
        return super().get_queryset().filter(**{self.tenant_field: tenant})
