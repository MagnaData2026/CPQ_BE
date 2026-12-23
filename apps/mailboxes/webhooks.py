"""Inbound provider webhooks. Unauthenticated by session, so every request is verified cryptographically.

Rules: bounded body, verify before parsing, acknowledge fast (work is queued), log ids only (never content).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import secrets

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.core import security

from . import tasks
from .models import MailboxConnection

logger = logging.getLogger(__name__)
MAX_BODY = 256 * 1024
DEDUPE_TTL = 600


def _reject(request, provider: str, reason: str, status: int = 401) -> HttpResponse:
    security.log_security_event(security.WEBHOOK_REJECTED, request=request, provider=provider, reason=reason)
    return HttpResponse(status=status)


def verify_pubsub_jwt(token: str) -> dict:
    """Validate the Pub/Sub push OIDC token. Isolated so tests can stub it."""
    from google.auth.transport import requests as g_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(token, g_requests.Request(), audience=settings.GMAIL_PUBSUB_AUDIENCE)


def _body(request) -> bytes | None:
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
        return None
    return request.body


class _Webhook(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes: list = []
    schema = None

    @classmethod
    def as_view(cls, **kw):
        return csrf_exempt(super().as_view(**kw))  # server-to-server: authenticity comes from the signature, not a cookie


class GmailWebhookView(_Webhook):
    def post(self, request):
        auth = request.META.get("HTTP_AUTHORIZATION", "")
        if not auth.startswith("Bearer "):
            return _reject(request, "gmail", "missing_token")
        try:
            claims = verify_pubsub_jwt(auth[7:])
        except Exception:  # noqa: BLE001 - any verification failure is a rejection
            return _reject(request, "gmail", "bad_token")
        if (
            not claims.get("email_verified")
            or claims.get("email") != settings.GMAIL_PUBSUB_SERVICE_ACCOUNT
            or not settings.GMAIL_PUBSUB_SERVICE_ACCOUNT
        ):
            return _reject(request, "gmail", "wrong_sender")
        raw = _body(request)
        if raw is None:
            return _reject(request, "gmail", "too_large", 413)
        try:
            envelope = json.loads(raw)
            message = envelope["message"]
            payload = json.loads(base64.b64decode(message["data"]))
            email = str(payload["emailAddress"]).lower()
        except (ValueError, KeyError, TypeError, binascii.Error):
            return _reject(request, "gmail", "bad_payload", 400)
        if not cache.add(f"pubsub:{message.get('messageId', '')}", 1, DEDUPE_TTL):
            return HttpResponse(status=204)  # duplicate delivery
        for conn in MailboxConnection.objects.filter(provider="gmail", email_address=email, status=MailboxConnection.Status.ACTIVE):
            tasks.sync_mailbox.delay(str(conn.pk))
        return HttpResponse(status=204)  # also for unknown mailboxes: a non-2xx would make Pub/Sub retry forever


class OutlookWebhookView(_Webhook):
    def post(self, request):
        token = request.GET.get("validationToken")
        if token:  # subscription handshake: echo within 10 seconds as text/plain
            return HttpResponse(token, content_type="text/plain")
        raw = _body(request)
        if raw is None:
            return _reject(request, "outlook", "too_large", 413)
        try:
            items = json.loads(raw)["value"]
        except (ValueError, KeyError, TypeError):
            return _reject(request, "outlook", "bad_payload", 400)
        accepted = 0
        for item in items if isinstance(items, list) else []:
            conn = _match(item)
            if conn is None:
                _reject(request, "outlook", "unknown_subscription_or_state")
                continue
            tasks.sync_mailbox.delay(str(conn.pk))
            accepted += 1
        return HttpResponse(status=202)


def _match(item: dict) -> MailboxConnection | None:
    if not isinstance(item, dict):
        return None
    sub, state = str(item.get("subscriptionId", "")), str(item.get("clientState", ""))
    if not sub or not state:
        return None
    conn = MailboxConnection.objects.filter(provider="outlook", watch_id=sub, status=MailboxConnection.Status.ACTIVE).first()
    if conn is None or not conn.client_state_hash:
        return None
    ok = secrets.compare_digest(conn.client_state_hash, hashlib.sha256(state.encode()).hexdigest())
    return conn if ok else None


class OutlookLifecycleView(_Webhook):
    def post(self, request):
        token = request.GET.get("validationToken")
        if token:
            return HttpResponse(token, content_type="text/plain")
        raw = _body(request)
        if raw is None:
            return _reject(request, "outlook", "too_large", 413)
        try:
            items = json.loads(raw)["value"]
        except (ValueError, KeyError, TypeError):
            return _reject(request, "outlook", "bad_payload", 400)
        for item in items if isinstance(items, list) else []:
            conn = _match(item)
            if conn is None:
                _reject(request, "outlook", "unknown_subscription_or_state")
                continue
            event = item.get("lifecycleEvent")
            if event in ("reauthorizationRequired", "subscriptionRemoved"):
                tasks.renew_mailbox_watch.delay(str(conn.pk))
            if event in ("missed", "subscriptionRemoved"):
                tasks.sync_mailbox.delay(str(conn.pk))
        return HttpResponse(status=202)
