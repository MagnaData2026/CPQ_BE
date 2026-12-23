from __future__ import annotations

import uuid

from .models import Membership


class TenantMiddleware:
    """Resolve the acting tenant for every authenticated request.

    Sets request.tenant (Company | None), request.membership and request.tenant_error. A user with one
    membership needs no header; a user with several must send X-Company-ID, and the id is only honoured if
    it is one of *their own* active memberships (a spoofed id behaves exactly like an unknown one).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.tenant = None
        request.membership = None
        request.tenant_error = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            self._resolve(request, user)
        return self.get_response(request)

    @staticmethod
    def _resolve(request, user) -> None:
        memberships = list(Membership.objects.select_related("company", "company__plan").filter(user=user, is_active=True))
        header = request.META.get("HTTP_X_COMPANY_ID", "").strip()
        chosen = None
        if header:
            try:
                wanted = uuid.UUID(header)
            except ValueError:
                request.tenant_error = "tenant_forbidden"
                return
            chosen = next((m for m in memberships if m.company_id == wanted), None)
            if chosen is None:
                request.tenant_error = "tenant_forbidden"
                return
        elif len(memberships) == 1:
            chosen = memberships[0]
        elif len(memberships) > 1:
            request.tenant_error = "tenant_required"
            return
        if chosen is not None:
            request.membership, request.tenant = chosen, chosen.company
