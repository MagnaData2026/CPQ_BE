from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.tenants.permissions import IsSalesOrAbove, IsTenantMember, TenantScopedViewSetMixin

from . import services
from .models import FollowUp

S = FollowUp.Status


class FollowUpSerializer(serializers.ModelSerializer):
    quote_code = serializers.CharField(source="quote.code")
    customer = serializers.SerializerMethodField()
    total = serializers.DecimalField(source="quote.total", max_digits=14, decimal_places=2)
    currency = serializers.CharField(source="quote.currency")

    class Meta:
        model = FollowUp
        fields = ["id", "quote", "quote_code", "customer", "total", "currency", "status", "due_at", "sent_at", "text"]

    def get_customer(self, row) -> str:
        return row.quote.customer_name or row.quote.customer_email


class SendSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=2000)


@extend_schema(tags=["followups"])
class FollowUpViewSet(TenantScopedViewSetMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    queryset = FollowUp.objects.select_related("quote__company", "quote__source_message")
    serializer_class = FollowUpSerializer
    pagination_class = None

    def get_permissions(self):
        return [IsTenantMember()] if self.action == "list" else [IsSalesOrAbove()]

    def list(self, request):
        services.refresh(request.tenant)
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    def _move(self, allowed, to):
        row = self.get_object()
        if not FollowUp.objects.filter(pk=row.pk, status__in=allowed).update(status=to):
            services._fail("not_possible", "This reminder can no longer be changed.")
        row.refresh_from_db()
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        return self._move((S.SCHEDULED, S.READY), S.PAUSED)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        return self._move((S.PAUSED,), S.SCHEDULED)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._move(services.OPEN, S.CANCELLED)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def draft(self, request, pk=None):
        """Write the reminder now, without waiting for the due date."""
        row = self.get_object()
        if row.status not in (S.SCHEDULED, S.READY) or row.quote.status != "sent":
            services._fail("not_possible", "A reminder cannot be written for this quote now.")
        return Response(self.get_serializer(services.write(row)).data)

    @extend_schema(request=SendSerializer)
    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        data = SendSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(self.get_serializer(services.send(self.get_object(), data.validated_data["text"])).data)
