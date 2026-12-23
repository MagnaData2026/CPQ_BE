from django.conf import settings
from rest_framework.permissions import BasePermission


class CanViewApiDocs(BasePermission):
    """OpenAPI schema/docs: open in DEBUG or when explicitly public, otherwise staff only."""

    def has_permission(self, request, view) -> bool:
        if settings.DEBUG or settings.API_DOCS_PUBLIC:
            return True
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated and user.is_staff)
