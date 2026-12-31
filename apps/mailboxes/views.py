from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core import security
from apps.tenants.permissions import IsTenantAdmin, IsTenantMember, TenantScopedViewSetMixin

from . import credentials, services, tasks
from .models import InboxMessage, MailboxConnection, ProviderCredential
from .providers import errors
from .serializers import (
    InboxMessageDetailSerializer,
    InboxMessageSerializer,
    MailboxSerializer,
    OAuthCallbackSerializer,
    OAuthStartSerializer,
    ProviderCredentialInputSerializer,
    ProviderStatusSerializer,
)
from .text import QUOTED, new_text, plain_text


class MailboxViewSet(TenantScopedViewSetMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Mailbox connections of the acting company (read for members; connect/disconnect for admins)."""

    queryset = MailboxConnection.objects.select_related("connected_by")
    serializer_class = MailboxSerializer
    pagination_class = None
    permission_classes = [IsTenantMember]

    def get_permissions(self):
        return [IsTenantAdmin()] if self.action in {"disconnect", "sync"} else [IsTenantMember()]

    @extend_schema(tags=["mailboxes"], request=None, responses=MailboxSerializer)
    @action(detail=True, methods=["post"])
    def disconnect(self, request, pk=None):
        conn = services.disconnect(self.get_object(), request=request, actor=request.user)
        return Response(MailboxSerializer(conn).data)

    @extend_schema(tags=["mailboxes"], request=None, responses={202: dict})
    @action(detail=True, methods=["post"])
    def sync(self, request, pk=None):
        conn = self.get_object()
        if not conn.is_usable:
            raise services.MailboxApiError("mailbox_not_active", "Reconnect this mailbox first.", 409)
        tasks.sync_mailbox.delay(str(conn.pk))
        return Response({"queued": True}, status=202)


class InboxView(APIView):
    """The newest messages of the acting company's connected mailboxes (any member)."""

    permission_classes = [IsTenantMember]
    LIMIT = 100

    @extend_schema(tags=["mailboxes"], responses=InboxMessageSerializer(many=True))
    def get(self, request):
        rows = InboxMessage.objects.for_company(request.tenant).exclude(mailbox__status=MailboxConnection.Status.DISCONNECTED)
        return Response(InboxMessageSerializer(rows.order_by("-received_at")[: self.LIMIT], many=True).data)


class InboxMessageView(APIView):
    """One message with its content, fetched live from the provider (any member of the acting company)."""

    permission_classes = [IsTenantMember]

    @extend_schema(tags=["mailboxes"], responses=InboxMessageDetailSerializer)
    def get(self, request, pk):
        rows = InboxMessage.objects.for_company(request.tenant).select_related("mailbox")
        row = get_object_or_404(rows.exclude(mailbox__status=MailboxConnection.Status.DISCONNECTED), pk=pk)
        if not row.mailbox.is_usable:
            raise services.MailboxApiError("mailbox_not_active", "Reconnect this mailbox to read its mail.", 409)
        try:
            msg = services.with_provider(row.mailbox, lambda p, t: p.fetch_message(access_token=t, message_id=row.provider_message_id))
        except errors.NotFound:
            raise services.MailboxApiError("message_gone", "This email no longer exists in the mailbox.", 404) from None
        except errors.AuthExpired:
            raise services.MailboxApiError("mailbox_not_active", "Reconnect this mailbox to read its mail.", 409) from None
        except errors.ProviderError:
            raise services.MailboxApiError("provider_unavailable", "Could not load this email. Try again shortly.", 502) from None
        for name in ("to", "cc", "body_text", "body_html"):
            setattr(row, name, getattr(msg, name))
        row.attachments = [a for a in msg.attachments if not a.inline]
        return Response(InboxMessageDetailSerializer(row).data)


class ConversationView(APIView):
    """The whole conversation an email belongs to, oldest first, fetched live from the provider."""

    permission_classes = [IsTenantMember]
    LIMIT = 30

    @extend_schema(tags=["mailboxes"], responses={200: dict})
    def get(self, request, pk):
        rows = InboxMessage.objects.for_company(request.tenant).select_related("mailbox")
        row = get_object_or_404(rows.exclude(mailbox__status=MailboxConnection.Status.DISCONNECTED), pk=pk)
        if not row.thread_id:
            return Response([])
        if not row.mailbox.is_usable:
            raise services.MailboxApiError("mailbox_not_active", "Reconnect this mailbox to read its mail.", 409)
        try:
            thread = services.with_provider(row.mailbox, lambda p, t: p.fetch_thread(access_token=t, thread_id=row.thread_id))
        except errors.NotFound:
            return Response([])
        except errors.AuthExpired:
            raise services.MailboxApiError("mailbox_not_active", "Reconnect this mailbox to read its mail.", 409) from None
        except errors.ProviderError:
            raise services.MailboxApiError("provider_unavailable", "Could not load the conversation. Try again shortly.", 502) from None
        own = row.mailbox.email_address.lower()
        thread.sort(key=lambda m: m.received_at.timestamp() if m.received_at else 0)
        return Response(
            [
                {
                    "id": m.id,
                    "from_name": m.from_name,
                    "from_address": m.from_address,
                    "sent_at": m.received_at,
                    "outgoing": m.from_address.lower() == own,
                    "current": m.id == row.provider_message_id,
                    "text": new_text(m),
                    # What we sent keeps its layout (the quotation itself). A typed reply carrying quoted mail stays text.
                    "html": m.body_html if m.from_address.lower() == own and not QUOTED.search(plain_text(m)) else "",
                }
                for m in thread[-self.LIMIT :]
            ]
        )


class OAuthStartView(APIView):
    permission_classes = [IsTenantAdmin]

    @extend_schema(tags=["mailboxes"], request=OAuthStartSerializer, responses={200: dict})
    def post(self, request):
        data = OAuthStartSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            url = services.start_oauth(request, data.validated_data["provider"])
        except errors.NotConfigured:
            raise services.MailboxApiError("provider_not_configured", "This provider is not available yet.", 503) from None
        return Response({"authorization_url": url})


class OAuthCallbackView(APIView):
    permission_classes = [IsTenantAdmin]

    @extend_schema(tags=["mailboxes"], request=OAuthCallbackSerializer, responses=MailboxSerializer)
    def post(self, request):
        data = OAuthCallbackSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        if v.get("error"):
            services.fail_oauth(request, v["state"], v["error"])
        conn = services.complete_oauth(request, v["state"], v["code"])
        return Response(MailboxSerializer(conn).data)


def _status(company, provider: str) -> dict:
    row = ProviderCredential.objects.filter(company=company, provider=provider).first()
    plat = credentials.platform_credentials(provider)
    source = "company" if row else "platform" if plat else "none"
    # Company-supplied Google apps cannot use the platform's Pub/Sub topic, so they are polled.
    push = provider == "outlook" or (source == "platform" and bool(settings.GMAIL_PUBSUB_TOPIC))
    return {
        "provider": provider,
        "configured": source != "none",
        "source": source,
        "client_id": row.client_id if row else "",
        "ms_tenant": row.ms_tenant if row else "",
        "redirect_uri": settings.OAUTH_REDIRECT_URI,
        "push_supported": push,
    }


class ProviderListView(APIView):
    """Which OAuth app each provider uses for this company. Admins only: it reveals client ids."""

    permission_classes = [IsTenantAdmin]

    @extend_schema(tags=["mailboxes"], responses=ProviderStatusSerializer(many=True))
    def get(self, request):
        return Response([_status(request.tenant, p) for p in MailboxConnection.Provider.values])


class ProviderDetailView(APIView):
    permission_classes = [IsTenantAdmin]

    def _provider(self, name: str) -> str:
        if name not in MailboxConnection.Provider.values:
            raise services.MailboxApiError("unknown_provider", "Unknown provider.", 404)
        return name

    def _in_use(self, request, provider: str) -> bool:
        return (
            MailboxConnection.objects.filter(company=request.tenant, provider=provider)
            .exclude(status=MailboxConnection.Status.DISCONNECTED)
            .exists()
        )

    @extend_schema(tags=["mailboxes"], request=ProviderCredentialInputSerializer, responses=ProviderStatusSerializer)
    def put(self, request, provider):
        provider = self._provider(provider)
        data = ProviderCredentialInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        row = ProviderCredential.objects.filter(company=request.tenant, provider=provider).first()
        if row is None and not v.get("client_secret"):
            raise services.MailboxApiError("client_secret_required", "Enter the client secret.")
        if self._in_use(request, provider):  # tokens are bound to the client that issued them
            raise services.MailboxApiError("credentials_in_use", "Disconnect the mailbox before changing its app credentials.", 409)
        row = row or ProviderCredential(company=request.tenant, provider=provider)
        row.client_id = v["client_id"]
        row.ms_tenant = v["ms_tenant"] if provider == "outlook" else ""
        if v.get("client_secret"):
            row.encrypted_client_secret = credentials.encrypt_secret(request.tenant.pk, provider, v["client_secret"])
        row.updated_by = request.user
        row.save()
        security.log_security_event(security.MAILBOX_PROVIDER_CONFIGURED, request=request, actor=request.user, provider=provider)
        return Response(_status(request.tenant, provider))

    @extend_schema(tags=["mailboxes"], request=None, responses=ProviderStatusSerializer)
    def delete(self, request, provider):
        provider = self._provider(provider)
        if self._in_use(request, provider):
            raise services.MailboxApiError("credentials_in_use", "Disconnect the mailbox before removing its app credentials.", 409)
        ProviderCredential.objects.filter(company=request.tenant, provider=provider).delete()
        security.log_security_event(security.MAILBOX_PROVIDER_REMOVED, request=request, actor=request.user, provider=provider)
        return Response(_status(request.tenant, provider))
