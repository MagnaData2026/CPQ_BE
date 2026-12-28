"""Mailbox use-cases. Views, tasks and webhooks call this; it is the only code that touches tokens."""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.core import security
from apps.tenants import entitlements

from . import credentials, crypto
from .models import InboxMessage, MailboxConnection
from .providers import errors
from .providers.base import MailProvider, TokenSet, Watch
from .providers.registry import get_provider
from .signals import new_messages_discovered

logger = logging.getLogger(__name__)
STATE_SALT = "mailbox-oauth-state"
SESSION_KEY = "mailbox_oauth"
REFRESH_SKEW = timedelta(minutes=2)


class MailboxApiError(APIException):
    status_code = 400
    default_code = "mailbox_error"

    def __init__(self, code: str, detail: str, status_code: int = 400):
        super().__init__(detail, code)
        self.status_code = status_code


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _evt(event, conn: MailboxConnection, request=None, actor=None, **detail):
    security.log_security_event(
        event,
        request=request,
        actor=actor,
        identifier="",
        company_id=str(conn.company_id),
        mailbox_id=str(conn.pk),
        provider=conn.provider,
        **detail,
    )


def _provider(company, name: str) -> MailProvider:
    return get_provider(name, credentials.resolve(company, name))


# ------------------------------------------------------------------------------------------ OAuth
def start_oauth(request, provider_name: str) -> str:
    """Returns the provider authorization URL. State is signed, time-limited, bound to user+company, and single use."""
    provider = _provider(request.tenant, provider_name)
    try:
        entitlements.ensure_within_limit(request.tenant, entitlements.MAILBOXES)
    except entitlements.EntitlementExceeded:
        # Reconnecting an existing mailbox must stay possible at the limit; the check is repeated for new rows on completion.
        if (
            not MailboxConnection.objects.filter(company=request.tenant, provider=provider_name)
            .exclude(status=MailboxConnection.Status.DISCONNECTED)
            .exists()
        ):
            raise
    nonce = secrets.token_urlsafe(24)
    state = signing.dumps({"n": nonce, "p": provider_name, "c": str(request.tenant.pk), "u": str(request.user.pk)}, salt=STATE_SALT)
    auth = provider.build_authorization_request(redirect_uri=settings.OAUTH_REDIRECT_URI, state=state)
    request.session[SESSION_KEY] = {"nonce": nonce, "verifier": auth.code_verifier, "provider": provider_name}
    return auth.url


def _verify_state(request, state: str) -> tuple[str, str]:
    pending = request.session.pop(SESSION_KEY, None)  # single use, even on failure
    try:
        data = signing.loads(state, salt=STATE_SALT, max_age=settings.OAUTH_STATE_MAX_AGE)
    except signing.BadSignature:
        data = None
    ok = (
        data is not None
        and pending is not None
        and secrets.compare_digest(str(pending.get("nonce", "")), str(data["n"]))
        and data["p"] == pending.get("provider")
        and data["u"] == str(request.user.pk)
        and data["c"] == str(request.tenant.pk)
    )
    if not ok:
        security.log_security_event(security.MAILBOX_OAUTH_FAILED, request=request, actor=request.user, reason="invalid_state")
        raise MailboxApiError("invalid_oauth_state", "This connection attempt is invalid or has expired. Please start again.")
    return data["p"], pending["verifier"]


def fail_oauth(request, state: str, error: str) -> None:
    """The user denied consent or the provider returned an error."""
    request.session.pop(SESSION_KEY, None)
    security.log_security_event(
        security.MAILBOX_OAUTH_FAILED, request=request, actor=request.user, reason="provider_error", provider_error=error[:64]
    )
    raise MailboxApiError("oauth_denied", "The mailbox connection was cancelled or denied.")


def complete_oauth(request, state: str, code: str) -> MailboxConnection:
    provider_name, verifier = _verify_state(request, state)
    provider = _provider(request.tenant, provider_name)
    try:
        result = provider.connect(code=code, redirect_uri=settings.OAUTH_REDIRECT_URI, code_verifier=verifier)
    except errors.InsufficientScope:
        security.log_security_event(security.MAILBOX_OAUTH_FAILED, request=request, actor=request.user, reason="insufficient_scope")
        raise MailboxApiError(
            "insufficient_scope", "Quoteline needs permission to read and send mail. Please grant all requested permissions."
        ) from None
    except errors.NotConfigured:
        raise MailboxApiError("provider_not_configured", "This provider is not available yet.", 503) from None
    except errors.ProviderError as exc:
        security.log_security_event(security.MAILBOX_OAUTH_FAILED, request=request, actor=request.user, reason=exc.code)
        status = 502 if exc.retryable else 400
        raise MailboxApiError(exc.code, "We could not complete the connection with the provider. Please try again.", status) from None

    with transaction.atomic():
        existing = (
            MailboxConnection.objects.select_for_update()
            .filter(company=request.tenant, provider=provider_name, provider_account_id=result.account_id)
            .first()
        )
        if existing is None:
            entitlements.ensure_within_limit(request.tenant, entitlements.MAILBOXES)
            conn = MailboxConnection(company=request.tenant, provider=provider_name, provider_account_id=result.account_id)
        else:
            conn = existing
        conn.connected_by = request.user
        conn.email_address = result.email_address
        conn.status = MailboxConnection.Status.ACTIVE
        conn.disconnected_at = None
        conn.last_error_code, conn.last_error_at = "", None
        conn.scopes = list(result.tokens.scopes)
        conn.history_cursor = result.cursor or conn.history_cursor
        conn.save()  # saved first so the id exists for the encryption context
        _store_tokens(conn, result.tokens)

    _register_watch(conn, result.tokens.access_token)
    security.log_security_event(
        security.MAILBOX_CONNECTED, request=request, actor=request.user, mailbox_id=str(conn.pk), provider=provider_name
    )
    return conn


# ------------------------------------------------------------------------------------------ tokens
def _store_tokens(conn: MailboxConnection, tokens: TokenSet) -> None:
    cipher = crypto.get_cipher()
    ctx = {"company_id": str(conn.company_id), "connection_id": str(conn.pk)}
    conn.encrypted_access_token = cipher.encrypt(tokens.access_token, **ctx)
    conn.access_token_expires_at = tokens.expires_at
    fields = ["encrypted_access_token", "access_token_expires_at"]
    if tokens.refresh_token:  # Graph rotates it; Google returns it once
        conn.encrypted_refresh_token = cipher.encrypt(tokens.refresh_token, **ctx)
        fields.append("encrypted_refresh_token")
    conn.save(update_fields=fields)


def _wipe_tokens(conn: MailboxConnection) -> None:
    conn.encrypted_access_token = None
    conn.encrypted_refresh_token = None
    conn.access_token_expires_at = None


def _decrypt(conn: MailboxConnection, blob) -> str | None:
    if not blob:
        return None
    return crypto.get_cipher().decrypt(bytes(blob), company_id=str(conn.company_id), connection_id=str(conn.pk))


def _mark_error(conn: MailboxConnection, code: str, status: str = MailboxConnection.Status.ERROR) -> None:
    conn.status, conn.last_error_code, conn.last_error_at = status, code, timezone.now()
    conn.save(update_fields=["status", "last_error_code", "last_error_at"])


def _needs_reauth(conn: MailboxConnection) -> None:
    _wipe_tokens(conn)
    conn.status, conn.last_error_code, conn.last_error_at = MailboxConnection.Status.NEEDS_REAUTH, errors.AuthExpired.code, timezone.now()
    conn.save(
        update_fields=[
            "encrypted_access_token",
            "encrypted_refresh_token",
            "access_token_expires_at",
            "status",
            "last_error_code",
            "last_error_at",
        ]
    )
    _evt(security.MAILBOX_REAUTH_REQUIRED, conn)


def refresh_access_token(conn: MailboxConnection) -> str:
    """Refresh under a row lock so concurrent workers don't both spend (and, for Graph, rotate) the refresh token.

    Auth loss is recorded inside the transaction but raised only after it commits, otherwise the rollback would
    undo the needs_reauth status."""
    lost: errors.AuthExpired | None = None
    access = ""
    with transaction.atomic():
        locked = MailboxConnection.objects.select_for_update().get(pk=conn.pk)
        refresh = _decrypt(locked, locked.encrypted_refresh_token)
        if not refresh:
            _needs_reauth(locked)
            lost = errors.AuthExpired("no refresh token")
        else:
            try:
                tokens = _provider(locked.company, locked.provider).refresh_token(refresh_token=refresh)
            except errors.AuthExpired as exc:
                _needs_reauth(locked)
                lost = exc
            else:
                _store_tokens(locked, tokens)
                access = tokens.access_token
    conn.refresh_from_db()
    if lost is not None:
        raise lost
    return access


def get_access_token(conn: MailboxConnection) -> str:
    if conn.status == MailboxConnection.Status.DISCONNECTED:
        raise errors.AuthExpired("mailbox disconnected")
    if conn.status == MailboxConnection.Status.NEEDS_REAUTH:
        raise errors.AuthExpired("mailbox needs reconnect")
    expires = conn.access_token_expires_at
    if conn.encrypted_access_token and expires and expires - REFRESH_SKEW > timezone.now():
        token = _decrypt(conn, conn.encrypted_access_token)
        if token:
            return token
    return refresh_access_token(conn)


def with_provider(conn: MailboxConnection, fn):
    """Run ``fn(provider, access_token)``; on a rejected token refresh once and retry. Maps auth loss to needs_reauth."""
    provider = _provider(conn.company, conn.provider)
    token = get_access_token(conn)
    try:
        return fn(provider, token)
    except errors.TokenRejected:
        token = refresh_access_token(conn)
        return fn(provider, token)
    except errors.InsufficientScope:
        _mark_error(conn, errors.InsufficientScope.code, MailboxConnection.Status.NEEDS_REAUTH)
        _evt(security.MAILBOX_REAUTH_REQUIRED, conn, reason="insufficient_scope")
        raise


# ------------------------------------------------------------------------------------------ watch
def _apply_watch(conn: MailboxConnection, watch: Watch) -> None:
    conn.watch_id, conn.watch_expires_at = watch.watch_id, watch.expires_at
    if watch.client_state:
        conn.client_state_hash = _hash(watch.client_state)
    if watch.cursor and not conn.history_cursor:
        conn.history_cursor = watch.cursor
    conn.save(update_fields=["watch_id", "watch_expires_at", "client_state_hash", "history_cursor"])


def _register_watch(conn: MailboxConnection, access_token: str) -> None:
    provider = _provider(conn.company, conn.provider)
    if not provider.supports_push:
        return  # polled instead (see tasks.poll_mailboxes)
    client_state = secrets.token_urlsafe(32)
    try:
        watch = provider.register_watch(access_token=access_token, client_state=client_state)
    except errors.ProviderError as exc:  # the connection is still valid; renewal task will retry
        _evt(security.MAILBOX_WATCH_FAILED, conn, reason=exc.code)
        _mark_error(conn, exc.code, conn.status)
        return
    _apply_watch(conn, watch)
    _evt(security.MAILBOX_WATCH_REGISTERED, conn)


def renew_watch(conn: MailboxConnection) -> None:
    if not _provider(conn.company, conn.provider).supports_push:
        return
    client_state = secrets.token_urlsafe(32)

    def run(provider: MailProvider, token: str) -> Watch:
        if conn.watch_id:
            return provider.renew_watch(access_token=token, watch_id=conn.watch_id, client_state=client_state)
        return provider.register_watch(access_token=token, client_state=client_state)

    try:
        watch = with_provider(conn, run)
    except errors.AuthExpired:
        return
    except errors.ProviderError as exc:
        _evt(security.MAILBOX_WATCH_FAILED, conn, reason=exc.code)
        if not exc.retryable:
            _mark_error(conn, exc.code, conn.status)
        raise
    # Renewal keeps the same secret only if the provider kept the subscription; always store the one we sent last.
    if watch.client_state and conn.watch_id == watch.watch_id and conn.client_state_hash:
        watch = Watch(watch.watch_id, watch.expires_at, watch.cursor, "")  # PATCH does not change clientState
    _apply_watch(conn, watch)
    _evt(security.MAILBOX_WATCH_RENEWED, conn)


# ------------------------------------------------------------------------------------------ sync
def _store_messages(conn: MailboxConnection, refs) -> None:
    """Save header summaries of messages not stored yet. A message deleted at the provider meanwhile is skipped."""
    ids = [r.id for r in refs]
    known = set(InboxMessage.objects.filter(mailbox=conn, provider_message_id__in=ids).values_list("provider_message_id", flat=True))
    rows = []
    for ref in refs:
        if ref.id in known:
            continue
        try:
            msg = with_provider(conn, lambda p, t, mid=ref.id: p.fetch_message(access_token=t, message_id=mid))
        except errors.NotFound:
            continue
        rows.append(
            InboxMessage(
                company_id=conn.company_id,
                mailbox=conn,
                provider_message_id=ref.id,
                thread_id=msg.thread_id,
                from_address=msg.from_address[:320],
                from_name=msg.from_name[:255],
                subject=msg.subject[:998],
                received_at=msg.received_at or timezone.now(),
                has_attachments=any(not a.inline for a in msg.attachments),
            )
        )
    InboxMessage.objects.bulk_create(rows, ignore_conflicts=True)


def sync(conn: MailboxConnection) -> int:
    if conn.status != MailboxConnection.Status.ACTIVE:
        return 0
    cursor = conn.history_cursor if conn.inbox_backfilled_at else ""  # "" = list recent mail
    result = with_provider(conn, lambda p, t: p.sync_messages(access_token=t, cursor=cursor))
    _store_messages(conn, result.messages)  # before the cursor moves, so a failed fetch is retried, not skipped
    conn.inbox_backfilled_at = conn.inbox_backfilled_at or timezone.now()
    conn.history_cursor = result.cursor or conn.history_cursor
    conn.last_synced_at = timezone.now()
    conn.last_error_code, conn.last_error_at = "", None
    conn.save(update_fields=["history_cursor", "inbox_backfilled_at", "last_synced_at", "last_error_code", "last_error_at"])
    if result.messages:
        new_messages_discovered.send(sender=MailboxConnection, connection=conn, refs=result.messages, full_resync=result.full_resync)
    return len(result.messages)


# ------------------------------------------------------------------------------------------ disconnect
def disconnect(conn: MailboxConnection, request=None, actor=None) -> MailboxConnection:
    """Provider cleanup is best effort. Local token deletion is unconditional and immediate."""
    access = refresh = None
    try:
        access = _decrypt(conn, conn.encrypted_access_token)
        refresh = _decrypt(conn, conn.encrypted_refresh_token)
    except crypto.TokenDecryptionError:
        pass
    watch_id = conn.watch_id
    _wipe_tokens(conn)
    conn.messages.all().delete()  # disconnecting removes the stored mail summaries
    conn.inbox_backfilled_at = None
    conn.status, conn.disconnected_at = MailboxConnection.Status.DISCONNECTED, timezone.now()
    conn.watch_id, conn.watch_expires_at, conn.client_state_hash = "", None, ""
    conn.save(
        update_fields=[
            "encrypted_access_token",
            "encrypted_refresh_token",
            "access_token_expires_at",
            "status",
            "disconnected_at",
            "watch_id",
            "watch_expires_at",
            "client_state_hash",
            "inbox_backfilled_at",
        ]
    )
    try:
        _provider(conn.company, conn.provider).disconnect(access_token=access, refresh_token=refresh, watch_id=watch_id)
    except Exception:  # noqa: BLE001 - never let a provider failure leave the mailbox looking connected
        logger.warning("provider disconnect failed", extra={"mailbox_id": str(conn.pk), "provider": conn.provider})
    security.log_security_event(
        security.MAILBOX_DISCONNECTED,
        request=request,
        actor=actor,
        company_id=str(conn.company_id),
        mailbox_id=str(conn.pk),
        provider=conn.provider,
    )
    return conn
