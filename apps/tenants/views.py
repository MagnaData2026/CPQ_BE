from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core import security

from . import entitlements, services
from .models import Membership, Plan
from .permissions import IsTenantAdmin, IsTenantMember, TenantScopedViewSetMixin
from .serializers import CompanySerializer, MemberInviteSerializer, MemberSerializer, MemberUpdateSerializer, PlanSerializer


class PlanListView(ListAPIView):
    """Public price list for the marketing site."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = PlanSerializer
    pagination_class = None
    queryset = Plan.objects.filter(is_active=True, is_public=True)


class TenantView(APIView):
    """The acting company: read for any member, edit settings for admins and owners."""

    def get_permissions(self):
        return [(IsTenantAdmin if self.request.method == "PATCH" else IsTenantMember)()]

    @extend_schema(responses=CompanySerializer, tags=["tenant"])
    def get(self, request):
        return Response(CompanySerializer(request.tenant).data)

    @extend_schema(request=CompanySerializer, responses=CompanySerializer, tags=["tenant"])
    def patch(self, request):
        company = request.tenant
        serializer = CompanySerializer(company, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changed = sorted(serializer.validated_data)
        serializer.save()
        security.log_security_event(security.TENANT_SETTINGS_CHANGED, request=request, actor=request.user, fields=changed)
        return Response(serializer.data)


class EntitlementsView(APIView):
    permission_classes = [IsTenantMember]

    @extend_schema(tags=["tenant"], responses={200: dict})
    def get(self, request):
        return Response({"plan": request.tenant.plan.code, "limits": entitlements.snapshot(request.tenant)})


class MemberViewSet(
    TenantScopedViewSetMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Team members of the acting company. Cross-tenant ids return 404, never 403."""

    queryset = Membership.objects.select_related("user")
    serializer_class = MemberSerializer
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        return [(IsTenantMember if self.action in ("list", "retrieve") else IsTenantAdmin)()]

    @extend_schema(request=MemberInviteSerializer, responses={201: MemberSerializer}, tags=["members"])
    @transaction.atomic
    def create(self, request, *args, **kwargs):
        data = MemberInviteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        member = services.invite_member(actor=request.membership, request=request, **data.validated_data)
        return Response(MemberSerializer(member).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=MemberUpdateSerializer, responses=MemberSerializer, tags=["members"])
    def partial_update(self, request, *args, **kwargs):
        member = self.get_object()
        data = MemberUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        member = services.update_member(
            actor=request.membership,
            member=member,
            request=request,
            role=data.validated_data.get("role"),
            is_active=data.validated_data.get("is_active"),
        )
        return Response(MemberSerializer(member).data)

    @extend_schema(tags=["members"])
    def destroy(self, request, *args, **kwargs):
        services.remove_member(actor=request.membership, member=self.get_object(), request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)
