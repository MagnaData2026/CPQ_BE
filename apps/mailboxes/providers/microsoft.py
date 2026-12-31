"""Microsoft Graph adapter (Outlook / Microsoft 365 mail, delegated OAuth, change-notification subscriptions).

Least-privilege delegated scopes: Mail.ReadWrite (needed to create drafts), Mail.Send, User.Read (identity),
offline_access (refresh token). No Mail.Read.All / MailboxSettings / application permissions.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

from django.conf import settings

from . import errors, pkce
from .base import (
    AppCredentials,
    Attachment,
    AttachmentMeta,
    AuthorizationRequest,
    ConnectResult,
    DeliveryStatus,
    Draft,
    MailProvider,
    Message,
    MessageRef,
    OutgoingMessage,
    SentMessage,
    SyncResult,
    TokenSet,
    Watch,
)
from .http import ProviderHttp

GRAPH = "https://graph.microsoft.com/v1.0"
REQUIRED_SCOPES = ("mail.readwrite", "mail.send", "user.read")  # compared lower-cased
SUBSCRIPTION_MINUTES = 4200  # Graph maximum for mail is 4230
INBOX = "me/mailFolders('inbox')/messages"
BOUNCE_SENDERS = ("microsoftexchange", "postmaster", "mailer-daemon")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    v = value.rstrip("Z")
    if "." in v:
        head, frac = v.split(".", 1)
        v = f"{head}.{frac[:6]}"
    return datetime.fromisoformat(v).replace(tzinfo=UTC)


def _addr(entry: dict | None) -> str:
    return ((entry or {}).get("emailAddress", {}) or {}).get("address", "").lower()


class GraphProvider(MailProvider):
    name = "outlook"
    scopes = ("offline_access", "User.Read", "Mail.ReadWrite", "Mail.Send")

    def __init__(self, creds: AppCredentials | None = None, http: ProviderHttp | None = None):
        self.creds = creds
        self.http = http or ProviderHttp(self.name)

    # ---- helpers ----------------------------------------------------------------------
    @property
    def _authority(self) -> str:
        return f"https://login.microsoftonline.com/{self.creds.tenant if self.creds else 'common'}/oauth2/v2.0"

    def _require_configured(self) -> None:
        if not (self.creds and self.creds.client_id and self.creds.client_secret):
            raise errors.NotConfigured("Microsoft OAuth client is not configured")

    @staticmethod
    def _auth(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def _call(self, method: str, token: str, path_or_url: str, op: str, *, ok=(200,), **kw):
        url = path_or_url if path_or_url.startswith("https://") else f"{GRAPH}/{path_or_url}"
        return self.http.request(method, url, operation=op, headers=self._auth(token), ok=ok, **kw)

    def _token_request(self, data: dict, op: str) -> dict:
        self._require_configured()
        data = {"client_id": self.creds.client_id, "client_secret": self.creds.client_secret, **data}
        return self.http.request("POST", f"{self._authority}/token", operation=op, data=data).json()

    @staticmethod
    def _tokens(p: dict) -> TokenSet:
        return TokenSet(
            access_token=p["access_token"],
            expires_at=datetime.now(UTC) + timedelta(seconds=int(p.get("expires_in", 3600))),
            refresh_token=p.get("refresh_token"),
            scopes=tuple(p.get("scope", "").split()),
        )

    # ---- lifecycle --------------------------------------------------------------------
    def build_authorization_request(self, *, redirect_uri: str, state: str) -> AuthorizationRequest:
        self._require_configured()
        verifier = pkce.new_verifier()
        params = {
            "client_id": self.creds.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": " ".join(self.scopes),
            "state": state,
            "prompt": "select_account",
            "code_challenge": pkce.challenge(verifier),
            "code_challenge_method": "S256",
        }
        return AuthorizationRequest(url=f"{self._authority}/authorize?{urlencode(params)}", code_verifier=verifier)

    def connect(self, *, code: str, redirect_uri: str, code_verifier: str) -> ConnectResult:
        try:
            p = self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                    "scope": " ".join(self.scopes),
                },
                "oauth_exchange",
            )
        except (errors.AuthExpired, errors.BadRequest) as exc:
            raise errors.OAuthFlowError("authorization code rejected") from exc
        tokens = self._tokens(p)
        granted = {s.lower().rsplit("/", 1)[-1] for s in tokens.scopes}
        if any(s not in granted for s in REQUIRED_SCOPES):
            raise errors.InsufficientScope("required Outlook permissions were not granted")
        if not tokens.refresh_token:
            raise errors.OAuthFlowError("Microsoft did not return a refresh token")
        me = self._call("GET", tokens.access_token, "me?$select=id,mail,userPrincipalName", "profile").json()
        email = (me.get("mail") or me.get("userPrincipalName") or "").lower()
        return ConnectResult(account_id=me["id"], email_address=email, tokens=tokens)

    def disconnect(self, *, access_token, refresh_token, watch_id: str = "") -> None:
        # Graph has no per-app token revocation endpoint for delegated tokens; the refresh token is dropped locally
        # and the user can remove the app at myaccount.microsoft.com. We do delete the subscription.
        if access_token and watch_id:
            try:
                self._call("DELETE", access_token, f"subscriptions/{watch_id}", "watch_stop", ok=(200, 204, 404))
            except errors.ProviderError:
                pass

    def refresh_token(self, *, refresh_token: str) -> TokenSet:
        return self._tokens(
            self._token_request(
                {"grant_type": "refresh_token", "refresh_token": refresh_token, "scope": " ".join(self.scopes)}, "token_refresh"
            )
        )

    # ---- subscription -----------------------------------------------------------------
    @staticmethod
    def _expiry() -> datetime:
        return datetime.now(UTC) + timedelta(minutes=SUBSCRIPTION_MINUTES)

    def register_watch(self, *, access_token: str, client_state: str) -> Watch:
        if not settings.WEBHOOK_BASE_URL:
            raise errors.NotConfigured("WEBHOOK_BASE_URL is not configured")
        base = settings.WEBHOOK_BASE_URL.rstrip("/")
        expires = self._expiry()
        body = {
            "changeType": "created",
            "resource": INBOX,
            "notificationUrl": f"{base}/api/v1/webhooks/outlook/",
            "lifecycleNotificationUrl": f"{base}/api/v1/webhooks/outlook/lifecycle/",
            "expirationDateTime": expires.strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
            "clientState": client_state,
        }
        r = self._call("POST", access_token, "subscriptions", "watch_register", ok=(200, 201), json=body).json()
        return Watch(watch_id=r["id"], expires_at=_parse_dt(r.get("expirationDateTime")) or expires, client_state=client_state)

    def renew_watch(self, *, access_token: str, watch_id: str, client_state: str) -> Watch:
        expires = self._expiry()
        try:
            r = self._call(
                "PATCH",
                access_token,
                f"subscriptions/{watch_id}",
                "watch_renew",
                json={"expirationDateTime": expires.strftime("%Y-%m-%dT%H:%M:%S.0000000Z")},
            ).json()
        except errors.NotFound:  # subscription already gone: create a fresh one
            return self.register_watch(access_token=access_token, client_state=client_state)
        return Watch(watch_id=watch_id, expires_at=_parse_dt(r.get("expirationDateTime")) or expires, client_state=client_state)

    # ---- reading ----------------------------------------------------------------------
    def sync_messages(self, *, access_token: str, cursor: str) -> SyncResult:
        full = not cursor
        url = cursor or f"{GRAPH}/{INBOX}/delta?$select=id,conversationId&$top=50"
        refs: dict[str, MessageRef] = {}
        delta = ""
        try:
            while url:
                data = self._call("GET", access_token, url, "delta").json()
                for m in data.get("value", []):
                    if "@removed" not in m:
                        refs[m["id"]] = MessageRef(m["id"], m.get("conversationId", ""))
                delta = data.get("@odata.deltaLink", delta)
                url = data.get("@odata.nextLink", "")
        except (errors.SyncCursorExpired, errors.NotFound):
            result = self.sync_messages(access_token=access_token, cursor="")
            return SyncResult(result.messages, result.cursor, full_resync=True)
        if full:  # first sync: don't flood downstream with the whole mailbox, keep a recent window only
            refs = dict(list(refs.items())[-50:])
        return SyncResult(list(refs.values()), delta, full_resync=full)

    @staticmethod
    def _message(d: dict) -> Message:
        body = d.get("body", {}) or {}
        is_html = body.get("contentType") == "html"
        atts = [
            AttachmentMeta(a["id"], a.get("name", ""), a.get("contentType", ""), int(a.get("size", 0)), bool(a.get("isInline")))
            for a in d.get("attachments", [])
            if a.get("@odata.type", "").endswith("fileAttachment")
        ]
        headers = {h["name"].lower(): h["value"] for h in d.get("internetMessageHeaders", []) or []}
        return Message(
            id=d["id"],
            thread_id=d.get("conversationId", ""),
            internet_message_id=d.get("internetMessageId", ""),
            from_address=_addr(d.get("from")),
            from_name=((d.get("from") or {}).get("emailAddress") or {}).get("name", ""),
            to=[_addr(r) for r in d.get("toRecipients", [])],
            cc=[_addr(r) for r in d.get("ccRecipients", [])],
            subject=d.get("subject", ""),
            received_at=_parse_dt(d.get("receivedDateTime")),
            body_text="" if is_html else body.get("content", ""),
            body_html=body.get("content", "") if is_html else "",
            attachments=atts,
            in_reply_to=headers.get("in-reply-to", ""),
        )

    def fetch_message(self, *, access_token: str, message_id: str) -> Message:
        d = self._call(
            "GET",
            access_token,
            f"me/messages/{quote(message_id, safe='')}?$expand=attachments($select=id,name,contentType,size,isInline)"
            "&$select=id,conversationId,internetMessageId,from,toRecipients,ccRecipients,subject,receivedDateTime,body,internetMessageHeaders,attachments",
            "message_get",
        ).json()
        return self._message(d)

    def fetch_thread(self, *, access_token: str, thread_id: str) -> list[Message]:
        value = thread_id.replace("'", "''")
        query = (
            f"$filter=conversationId eq '{quote(value, safe='')}'&$top=50"
            "&$select=id,conversationId,internetMessageId,from,toRecipients,ccRecipients,subject,receivedDateTime,body,isDraft"
        )
        rows = self._call("GET", access_token, f"me/messages?{query}", "thread_get").json().get("value", [])
        return [self._message(d) for d in rows if not d.get("isDraft")]

    def fetch_attachment(self, *, access_token: str, message_id: str, attachment_id: str) -> Attachment:
        d = self._call(
            "GET", access_token, f"me/messages/{quote(message_id, safe='')}/attachments/{quote(attachment_id, safe='')}", "attachment_get"
        ).json()
        return Attachment(
            d.get("name", "attachment"), d.get("contentType", "application/octet-stream"), base64.b64decode(d.get("contentBytes", ""))
        )

    # ---- writing ----------------------------------------------------------------------
    @staticmethod
    def _payload(m: OutgoingMessage) -> dict:
        p = {
            "subject": m.subject,
            "body": {"contentType": "html" if m.body_html else "text", "content": m.body_html or m.body_text},
            "toRecipients": [{"emailAddress": {"address": a}} for a in m.to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in m.cc],
        }
        if m.attachments:
            p["attachments"] = [
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": a.filename,
                    "contentType": a.content_type,
                    "contentBytes": base64.b64encode(a.content).decode(),
                }
                for a in m.attachments
            ]
        return p

    def _create(self, token: str, m: OutgoingMessage, reply_to: str | None) -> dict:
        if reply_to:
            draft = self._call("POST", token, f"me/messages/{quote(reply_to, safe='')}/createReply", "draft_create", ok=(200, 201)).json()
            patch = self._payload(m)
            attachments = patch.pop("attachments", [])  # Graph ignores attachments in a PATCH: they are added one by one
            self._call("PATCH", token, f"me/messages/{quote(draft['id'], safe='')}", "draft_update", json=patch)
            for item in attachments:
                url = f"me/messages/{quote(draft['id'], safe='')}/attachments"
                self._call("POST", token, url, "attachment_add", ok=(200, 201), json=item)
            return draft
        return self._call("POST", token, "me/messages", "draft_create", ok=(200, 201), json=self._payload(m)).json()

    def create_draft(self, *, access_token: str, message: OutgoingMessage, reply_to_message_id: str | None = None) -> Draft:
        d = self._create(access_token, message, reply_to_message_id)
        return Draft(d["id"], d["id"], d.get("conversationId", ""))

    def _send(self, token: str, m: OutgoingMessage, reply_to: str | None) -> SentMessage:
        # Graph's /sendMail returns no id, so send via a draft to keep the message id for delivery tracking.
        d = self._create(token, m, reply_to)
        self._call("POST", token, f"me/messages/{quote(d['id'], safe='')}/send", "message_send", ok=(200, 202))
        return SentMessage(d["id"], d.get("conversationId", ""))

    def send_message(self, *, access_token: str, message: OutgoingMessage) -> SentMessage:
        return self._send(access_token, message, None)

    def send_reply(self, *, access_token: str, to_message_id: str, message: OutgoingMessage) -> SentMessage:
        return self._send(access_token, message, to_message_id)

    def get_delivery_status(self, *, access_token: str, message_id: str) -> DeliveryStatus:
        """No receipts for ordinary mail: "sent" once it left Drafts, "bounced" if an NDR landed in the conversation."""
        try:
            m = self._call(
                "GET", access_token, f"me/messages/{quote(message_id, safe='')}?$select=id,conversationId,isDraft", "message_get"
            ).json()
        except errors.NotFound:
            return DeliveryStatus("unknown", "message not found")  # sent items are moved; id may differ after send
        if m.get("isDraft"):
            return DeliveryStatus("unknown", "message is still a draft")
        conv = m.get("conversationId", "")
        if conv:
            flt = quote(f"conversationId eq '{conv}'", safe="'= ")
            found = self._call("GET", access_token, f"me/messages?$filter={flt}&$select=from,subject&$top=25", "thread_get").json()
            for x in found.get("value", []):
                if any(b in _addr(x.get("from")) for b in BOUNCE_SENDERS):
                    return DeliveryStatus("bounced", "delivery failure notice received")
        return DeliveryStatus("sent")
