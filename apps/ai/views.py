from datetime import timedelta

from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.queue import enqueue
from apps.mailboxes import services as mail
from apps.mailboxes.models import InboxMessage, MailboxConnection
from apps.tenants.permissions import IsSalesOrAbove, IsTenantMember

from . import llm, tasks
from .models import AiDraft

STUCK_AFTER = timedelta(minutes=10)


class AiDraftSerializer(serializers.ModelSerializer):
    quote_code = serializers.CharField(source="quote.code", default=None)

    class Meta:
        model = AiDraft
        fields = ["status", "detail", "quote", "quote_code", "notes"]


class MessageDraftView(APIView):
    """Ask the AI to draft a quote from one email (POST), and see how that went (GET)."""

    def get_permissions(self):
        return [IsSalesOrAbove()] if self.request.method == "POST" else [IsTenantMember()]

    def _message(self, request, pk):
        rows = InboxMessage.objects.for_company(request.tenant).exclude(mailbox__status=MailboxConnection.Status.DISCONNECTED)
        return get_object_or_404(rows, pk=pk)

    @extend_schema(tags=["ai"], responses=AiDraftSerializer)
    def get(self, request, pk):
        record = AiDraft.objects.for_company(request.tenant).select_related("quote").filter(message=self._message(request, pk)).first()
        return Response(AiDraftSerializer(record).data if record else None)

    @extend_schema(tags=["ai"], request=None, responses={202: AiDraftSerializer})
    def post(self, request, pk):
        message = self._message(request, pk)
        if not llm.configured():
            raise mail.MailboxApiError("ai_not_configured", "AI is not set up on this server yet.", 503)
        record, created = AiDraft.objects.get_or_create(message=message, defaults={"company_id": message.company_id})
        running = record.status == AiDraft.Status.PENDING and record.updated_at > timezone.now() - STUCK_AFTER
        done = record.status == AiDraft.Status.DRAFTED and record.quote_id
        if created or not (running or done):
            record.status, record.detail, record.notes = AiDraft.Status.PENDING, "", []
            record.save()
            if not enqueue(tasks.draft_quote, str(record.pk)):
                record.status, record.detail = AiDraft.Status.FAILED, "The background worker is unavailable. Try again shortly."
                record.save()
        record.refresh_from_db()
        return Response(AiDraftSerializer(record).data, status=202)


class QuoteAiNotesView(APIView):
    """What the person approving an AI draft should check. Internal: sales and above."""

    permission_classes = [IsSalesOrAbove]

    @extend_schema(tags=["ai"], responses={200: dict})
    def get(self, request, pk):
        record = AiDraft.objects.for_company(request.tenant).filter(quote_id=pk, status=AiDraft.Status.DRAFTED).first()
        return Response({"notes": record.notes, "version": record.quote_version} if record else None)
