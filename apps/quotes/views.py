from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core import security
from apps.tenants.permissions import IsSalesOrAbove, IsTenantAdmin, IsTenantMember, TenantScopedViewSetMixin

from . import services
from .models import Quote
from .serializers import DecisionSerializer, QuoteEventSerializer, QuoteSerializer, QuoteSettingsSerializer


@extend_schema(tags=["quotes"])
class QuoteViewSet(TenantScopedViewSetMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Quotes of the acting company. Members read; sales and above write and send; admins and owners decide on approval."""

    queryset = Quote.objects.select_related("company", "source_message")
    serializer_class = QuoteSerializer
    pagination_class = None
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        if self.action in {"list", "retrieve", "preview", "history", "pdf"}:
            return [IsTenantMember()]
        if self.action in {"approve", "reject", "request_changes"}:
            return [IsTenantAdmin()]
        return [IsSalesOrAbove()]

    def _out(self, quote, status=200):
        return Response(self.get_serializer(quote).data, status=status)

    def create(self, request):
        data = self.get_serializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(services.create(request.tenant, request.user, dict(data.validated_data)), 201)

    def partial_update(self, request, pk=None):
        quote = self.get_object()
        data = self.get_serializer(quote, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        return self._out(services.update(quote.pk, request.user, dict(data.validated_data)))

    @extend_schema(request=QuoteSerializer, responses={200: dict})
    @action(detail=False, methods=["post"])
    def preview(self, request):
        data = self.get_serializer(data=request.data)
        data.is_valid(raise_exception=True)
        existing = None
        if request.data.get("quote"):  # previewing a saved quote: keep its number and date
            pk = serializers.UUIDField().run_validation(request.data["quote"])
            existing = get_object_or_404(self.get_queryset(), pk=pk)
        message = services.preview(request.tenant, data.validated_data, existing)
        return Response({"subject": message.subject, "html": message.body_html})

    @extend_schema(request=None, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        return self._out(services.submit(self.get_object().pk, request.user))

    def _decide(self, request, decision):
        data = DecisionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(services.decide(self.get_object().pk, request.user, decision, **data.validated_data))

    @extend_schema(request=DecisionSerializer, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._decide(request, Quote.Status.APPROVED)

    @extend_schema(request=DecisionSerializer, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self._decide(request, Quote.Status.REJECTED)

    @extend_schema(request=DecisionSerializer, responses=QuoteSerializer)
    @action(detail=True, methods=["post"], url_path="request-changes")
    def request_changes(self, request, pk=None):
        return self._decide(request, Quote.Status.CHANGES_REQUESTED)

    @extend_schema(request=None, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def revise(self, request, pk=None):
        return self._out(services.revise(self.get_object().pk, request.user))

    @extend_schema(request=None, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        return self._out(services.send(self.get_object().pk, request.user))

    @extend_schema(responses={200: dict})
    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        quote = self.get_object()
        versions = [{"version": v.version, "total": v.content["total"], "created_at": v.created_at} for v in quote.versions.all()]
        return Response({"events": QuoteEventSerializer(quote.events.all(), many=True).data, "versions": versions})

    @extend_schema(responses={(200, "application/pdf"): bytes})
    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        quote = self.get_object()
        wanted = request.query_params.get("version", "")
        if wanted and wanted != str(quote.version):
            number = int(wanted) if wanted.isdecimal() and len(wanted) < 9 else 0
            old = get_object_or_404(quote.versions, version=number)
            past = Quote(company=quote.company, number=quote.number, version=old.version, **_restore(old.content))
            data, filename = services.render_pdf(past, "OLD VERSION"), f"{quote.code}-v{old.version}.pdf"
        else:
            rules = services.settings_for(quote.company)
            cleared = quote.status == Quote.Status.SENT or quote.is_approved or services.can_send(quote, rules)
            data, filename = services.render_pdf(quote, "" if cleared else "NOT APPROVED"), f"{quote.code}.pdf"
        response = HttpResponse(data, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


def _restore(content: dict) -> dict:
    """A stored version's content back as model values (decimals were stored as strings)."""
    return {name: Quote._meta.get_field(name).to_python(value) if name != "lines" else value for name, value in content.items()}


class QuoteSettingsView(APIView):
    """Branding, defaults and approval rules (read for members; change for admins and owners)."""

    def get_permissions(self):
        return [IsTenantMember()] if self.request.method in ("GET", "HEAD", "OPTIONS") else [IsTenantAdmin()]

    @extend_schema(tags=["quotes"], responses=QuoteSettingsSerializer)
    def get(self, request):
        return Response(QuoteSettingsSerializer(services.settings_for(request.tenant)).data)

    @extend_schema(tags=["quotes"], request=QuoteSettingsSerializer, responses=QuoteSettingsSerializer)
    def patch(self, request):
        data = QuoteSettingsSerializer(services.settings_for(request.tenant), data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        rules = data.save()
        security.log_security_event(
            "quote.settings_changed", request=request, actor=request.user, identifier="", company_id=str(request.tenant.pk)
        )
        return Response(QuoteSettingsSerializer(rules).data)
