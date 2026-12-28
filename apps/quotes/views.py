from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.tenants.permissions import IsSalesOrAbove, IsTenantMember, TenantScopedViewSetMixin

from . import services
from .models import Quote
from .serializers import QuoteSerializer


@extend_schema(tags=["quotes"])
class QuoteViewSet(TenantScopedViewSetMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Quotes of the acting company (read for members; write and send for sales and above)."""

    queryset = Quote.objects.select_related("company", "source_message")
    serializer_class = QuoteSerializer
    pagination_class = None
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        return [IsTenantMember()] if self.action in {"list", "retrieve", "preview"} else [IsSalesOrAbove()]

    def create(self, request):
        data = self.get_serializer(data=request.data)
        data.is_valid(raise_exception=True)
        quote = services.create(request.tenant, request.user, dict(data.validated_data))
        return Response(self.get_serializer(quote).data, status=201)

    def partial_update(self, request, pk=None):
        quote = self.get_object()
        data = self.get_serializer(quote, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        return Response(self.get_serializer(services.update(quote, dict(data.validated_data))).data)

    @extend_schema(request=QuoteSerializer, responses={200: dict})
    @action(detail=False, methods=["post"])
    def preview(self, request):
        data = self.get_serializer(data=request.data)
        data.is_valid(raise_exception=True)
        message = services.preview(request.tenant, data.validated_data)
        return Response({"subject": message.subject, "html": message.body_html})

    @extend_schema(request=None, responses=QuoteSerializer)
    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        return Response(self.get_serializer(services.send(self.get_object())).data)
