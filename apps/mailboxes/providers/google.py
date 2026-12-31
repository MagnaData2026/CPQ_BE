"""Gmail adapter (Gmail API + OAuth 2.0 + Pub/Sub push).

Least-privilege scopes:
  gmail.readonly  read messages/attachments and use ``users.watch``
  gmail.compose   create drafts and send (no ability to delete or modify existing mail)
plus openid/email only to read the account address. No ``gmail.modify`` and no ``mail.google.com/``.
"""

from __future__ import annotations

import base64
import binascii
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from urllib.parse import urlencode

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

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  # nosec B105 - public endpoint URL
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
REQUIRED_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose")
RESYNC_WINDOW = "newer_than:30d"


def _b64url_decode(data: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError) as exc:
        raise errors.BadRequest("malformed base64 from provider") from exc


def _header(headers: list[dict], name: str) -> str:
    return next((h["value"] for h in headers if h.get("name", "").lower() == name.lower()), "")


class GmailProvider(MailProvider):
    name = "gmail"
    scopes = ("openid", "email", *REQUIRED_SCOPES)

    def __init__(self, creds: AppCredentials | None = None, http: ProviderHttp | None = None):
        self.creds = creds
        self.http = http or ProviderHttp(self.name)

    @property
    def supports_push(self) -> bool:
        # users.watch publishes to a Pub/Sub topic that must live in the same Google Cloud project as the OAuth client.
        # Only the platform's own client can use the platform topic; company-supplied apps are polled instead.
        return bool(self.creds and self.creds.source == "platform" and settings.GMAIL_PUBSUB_TOPIC)

    # ---- helpers ----------------------------------------------------------------------
    def _require_configured(self) -> None:
        if not (self.creds and self.creds.client_id and self.creds.client_secret):
            raise errors.NotConfigured("Gmail OAuth client is not configured")

    @staticmethod
    def _auth(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def _get(self, token: str, path: str, op: str, **params):
        return self.http.request("GET", f"{API}{path}", operation=op, headers=self._auth(token), params=params or None).json()

    def _token_request(self, data: dict, op: str) -> dict:
        self._require_configured()
        data = {"client_id": self.creds.client_id, "client_secret": self.creds.client_secret, **data}
        resp = self.http.request("POST", TOKEN_URL, operation=op, data=data, ok=(200,))
        return resp.json()

    @staticmethod
    def _tokens(payload: dict, now: datetime | None = None) -> TokenSet:
        now = now or datetime.now(UTC)
        return TokenSet(
            access_token=payload["access_token"],
            expires_at=now + timedelta(seconds=int(payload.get("expires_in", 3600))),
            refresh_token=payload.get("refresh_token"),
            scopes=tuple(payload.get("scope", "").split()),
        )

    # ---- lifecycle --------------------------------------------------------------------
    def build_authorization_request(self, *, redirect_uri: str, state: str) -> AuthorizationRequest:
        self._require_configured()
        verifier = pkce.new_verifier()
        params = {
            "client_id": self.creds.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.scopes),
            "access_type": "offline",  # we need a refresh token
            "prompt": "consent",  # Google only returns a refresh token on consent
            "include_granted_scopes": "false",  # never widen access with scopes granted to other apps
            "state": state,
            "code_challenge": pkce.challenge(verifier),
            "code_challenge_method": "S256",
        }
        return AuthorizationRequest(url=f"{AUTH_URL}?{urlencode(params)}", code_verifier=verifier)

    def connect(self, *, code: str, redirect_uri: str, code_verifier: str) -> ConnectResult:
        try:
            payload = self._token_request(
                {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": code_verifier},
                "oauth_exchange",
            )
        except errors.AuthExpired as exc:  # invalid_grant here means a bad/reused/expired *code*
            raise errors.OAuthFlowError("authorization code rejected") from exc
        except errors.BadRequest as exc:
            raise errors.OAuthFlowError("authorization code rejected") from exc
        tokens = self._tokens(payload)
        missing = [s for s in REQUIRED_SCOPES if s not in tokens.scopes]
        if missing:
            raise errors.InsufficientScope("required Gmail permissions were not granted")
        if not tokens.refresh_token:
            raise errors.OAuthFlowError("Google did not return a refresh token")
        profile = self._get(tokens.access_token, "/profile", "profile")
        email = profile["emailAddress"].lower()
        return ConnectResult(account_id=email, email_address=email, tokens=tokens, cursor=str(profile.get("historyId", "")))

    def disconnect(self, *, access_token, refresh_token, watch_id: str = "") -> None:
        if access_token:
            try:
                self.http.request("POST", f"{API}/stop", operation="watch_stop", headers=self._auth(access_token), ok=(200, 204))
            except errors.ProviderError:
                pass  # the watch expires on its own within 7 days
        token = refresh_token or access_token
        if token:
            try:
                self.http.request("POST", REVOKE_URL, operation="token_revoke", data={"token": token}, ok=(200,))
            except errors.ProviderError:
                pass  # already revoked or unreachable: the caller still deletes local copies

    def refresh_token(self, *, refresh_token: str) -> TokenSet:
        return self._tokens(self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token}, "token_refresh"))

    # ---- watch ------------------------------------------------------------------------
    def register_watch(self, *, access_token: str, client_state: str = "") -> Watch:
        if not self.supports_push:
            raise errors.NotConfigured("push notifications are not available for this Gmail app")
        resp = self.http.request(
            "POST",
            f"{API}/watch",
            operation="watch_register",
            headers=self._auth(access_token),
            json={"topicName": settings.GMAIL_PUBSUB_TOPIC, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"},
        ).json()
        expires = datetime.fromtimestamp(int(resp["expiration"]) / 1000, UTC)
        return Watch(watch_id=settings.GMAIL_PUBSUB_TOPIC, expires_at=expires, cursor=str(resp["historyId"]))

    def renew_watch(self, *, access_token: str, watch_id: str = "", client_state: str = "") -> Watch:
        return self.register_watch(access_token=access_token, client_state=client_state)  # users.watch is idempotent

    # ---- reading ----------------------------------------------------------------------
    def sync_messages(self, *, access_token: str, cursor: str) -> SyncResult:
        if not cursor:
            return self._recent(access_token, full_resync=True)
        refs: dict[str, MessageRef] = {}
        page = None
        latest = cursor
        try:
            while True:
                params = {"startHistoryId": cursor, "historyTypes": "messageAdded", "labelId": "INBOX", "maxResults": 100}
                if page:
                    params["pageToken"] = page
                data = self._get(access_token, "/history", "history_list", **params)
                latest = str(data.get("historyId", latest))
                for h in data.get("history", []):
                    for added in h.get("messagesAdded", []):
                        m = added["message"]
                        if "INBOX" in m.get("labelIds", ["INBOX"]):
                            refs[m["id"]] = MessageRef(m["id"], m.get("threadId", ""))
                page = data.get("nextPageToken")
                if not page:
                    break
        except errors.NotFound:  # Gmail answers 404 when startHistoryId is too old
            return self._recent(access_token, full_resync=True)
        return SyncResult(list(refs.values()), latest)

    def _recent(self, token: str, *, full_resync: bool) -> SyncResult:
        listing = self._get(token, "/messages", "messages_list", labelIds="INBOX", q=RESYNC_WINDOW, maxResults=50)
        profile = self._get(token, "/profile", "profile")
        refs = [MessageRef(m["id"], m.get("threadId", "")) for m in listing.get("messages", [])]
        return SyncResult(refs, str(profile.get("historyId", "")), full_resync=full_resync)

    def fetch_message(self, *, access_token: str, message_id: str) -> Message:
        return self._message(self._get(access_token, f"/messages/{message_id}", "message_get", format="full"))

    def fetch_thread(self, *, access_token: str, thread_id: str) -> list[Message]:
        data = self._get(access_token, f"/threads/{thread_id}", "thread_get", format="full")
        return [self._message(m) for m in data.get("messages", []) if "DRAFT" not in m.get("labelIds", [])]

    @staticmethod
    def _message(data: dict) -> Message:
        payload = data.get("payload", {})
        headers = payload.get("headers", [])
        text, html, atts = [], [], []

        def walk(part: dict) -> None:
            mime, body = part.get("mimeType", ""), part.get("body", {})
            if part.get("filename") and body.get("attachmentId"):
                disp = _header(part.get("headers", []), "Content-Disposition").lower()
                atts.append(
                    AttachmentMeta(body["attachmentId"], part["filename"], mime, int(body.get("size", 0)), inline=disp.startswith("inline"))
                )
            elif mime == "text/plain" and body.get("data"):
                text.append(_b64url_decode(body["data"]).decode("utf-8", "replace"))
            elif mime == "text/html" and body.get("data"):
                html.append(_b64url_decode(body["data"]).decode("utf-8", "replace"))
            for child in part.get("parts", []):
                walk(child)

        walk(payload)
        name, addr = parseaddr(_header(headers, "From"))
        received = None
        if data.get("internalDate"):
            received = datetime.fromtimestamp(int(data["internalDate"]) / 1000, UTC)
        elif _header(headers, "Date"):
            try:
                received = parsedate_to_datetime(_header(headers, "Date"))
            except (TypeError, ValueError):
                received = None
        return Message(
            id=data["id"],
            thread_id=data.get("threadId", ""),
            internet_message_id=_header(headers, "Message-ID"),
            from_address=addr.lower(),
            from_name=name,
            to=[a.lower() for _, a in getaddresses([_header(headers, "To")]) if a],
            cc=[a.lower() for _, a in getaddresses([_header(headers, "Cc")]) if a],
            subject=_header(headers, "Subject"),
            received_at=received,
            body_text="\n".join(text),
            body_html="\n".join(html),
            attachments=atts,
            in_reply_to=_header(headers, "In-Reply-To"),
        )

    def fetch_attachment(self, *, access_token: str, message_id: str, attachment_id: str) -> Attachment:
        data = self._get(access_token, f"/messages/{message_id}/attachments/{attachment_id}", "attachment_get")
        meta = next(
            (a for a in self.fetch_message(access_token=access_token, message_id=message_id).attachments if a.id == attachment_id), None
        )
        return Attachment(
            meta.filename if meta else "attachment", meta.content_type if meta else "application/octet-stream", _b64url_decode(data["data"])
        )

    # ---- writing ----------------------------------------------------------------------
    @staticmethod
    def _mime(message: OutgoingMessage, *, in_reply_to: str = "", references: str = "") -> str:
        m = EmailMessage()
        m["To"] = ", ".join(message.to)
        if message.cc:
            m["Cc"] = ", ".join(message.cc)
        m["Subject"] = message.subject
        if in_reply_to:
            m["In-Reply-To"] = in_reply_to
            m["References"] = references or in_reply_to
        m.set_content(message.body_text)
        if message.body_html:
            m.add_alternative(message.body_html, subtype="html")
        for a in message.attachments:
            maintype, _, subtype = a.content_type.partition("/")
            m.add_attachment(a.content, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=a.filename)
        return base64.urlsafe_b64encode(m.as_bytes()).decode()

    def _reply_context(self, token: str, to_message_id: str) -> tuple[str, str, str]:
        orig = self._get(
            token, f"/messages/{to_message_id}", "message_get", format="metadata", metadataHeaders=["Message-ID", "References"]
        )
        headers = orig.get("payload", {}).get("headers", [])
        mid = _header(headers, "Message-ID")
        refs = f"{_header(headers, 'References')} {mid}".strip()
        return orig.get("threadId", ""), mid, refs

    def send_message(self, *, access_token: str, message: OutgoingMessage) -> SentMessage:
        r = self.http.request(
            "POST", f"{API}/messages/send", operation="message_send", headers=self._auth(access_token), json={"raw": self._mime(message)}
        ).json()
        return SentMessage(r["id"], r.get("threadId", ""))

    def send_reply(self, *, access_token: str, to_message_id: str, message: OutgoingMessage) -> SentMessage:
        thread, mid, refs = self._reply_context(access_token, to_message_id)
        body = {"raw": self._mime(message, in_reply_to=mid, references=refs), "threadId": thread}
        r = self.http.request("POST", f"{API}/messages/send", operation="message_reply", headers=self._auth(access_token), json=body).json()
        return SentMessage(r["id"], r.get("threadId", ""))

    def create_draft(self, *, access_token: str, message: OutgoingMessage, reply_to_message_id: str | None = None) -> Draft:
        msg: dict = {}
        if reply_to_message_id:
            thread, mid, refs = self._reply_context(access_token, reply_to_message_id)
            msg = {"raw": self._mime(message, in_reply_to=mid, references=refs), "threadId": thread}
        else:
            msg = {"raw": self._mime(message)}
        r = self.http.request(
            "POST", f"{API}/drafts", operation="draft_create", headers=self._auth(access_token), json={"message": msg}
        ).json()
        return Draft(r["id"], r.get("message", {}).get("id", ""), r.get("message", {}).get("threadId", ""))

    def get_delivery_status(self, *, access_token: str, message_id: str) -> DeliveryStatus:
        """Gmail has no delivery receipts. We report "sent" once the message is in SENT, and "bounced" if a
        mailer-daemon/postmaster message appears in the same thread."""
        msg = self._get(access_token, f"/messages/{message_id}", "message_get", format="minimal")
        if "SENT" not in msg.get("labelIds", []):
            return DeliveryStatus("unknown", "message is not in Sent")
        thread = self._get(
            access_token,
            f"/threads/{msg.get('threadId', message_id)}",
            "thread_get",
            format="metadata",
            metadataHeaders=["From", "Subject"],
        )
        for m in thread.get("messages", []):
            sender = _header(m.get("payload", {}).get("headers", []), "From").lower()
            if "mailer-daemon" in sender or "postmaster" in sender:
                return DeliveryStatus("bounced", "delivery failure notice received")
        return DeliveryStatus("sent")
