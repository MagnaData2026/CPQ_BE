"""The provider interface every mail integration implements.

Services depend only on this module: adding a third provider means writing one adapter and registering it.
All methods take a plain ``access_token`` (decrypted by the service layer, which also handles refresh and
retry), so adapters never touch the database, the cipher, or Django settings beyond their own app credentials.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class AppCredentials:
    """The OAuth app (client id/secret) used to talk to a provider. ``source`` is "company" (entered by the tenant in the UI)
    or "platform" (deployment-wide fallback from the environment)."""

    client_id: str
    client_secret: str
    source: str = "platform"
    tenant: str = "common"  # Microsoft only: "common", "organizations", or a directory id


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    expires_at: datetime
    refresh_token: str | None = None  # None on refresh when the provider does not rotate it
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConnectResult:
    account_id: str  # stable provider identity of the mailbox
    email_address: str
    tokens: TokenSet
    cursor: str = ""  # initial sync position, when known at connect time


@dataclass(frozen=True)
class AuthorizationRequest:
    url: str
    code_verifier: str  # PKCE secret: kept server-side, never sent to the browser


@dataclass(frozen=True)
class Watch:
    watch_id: str  # Gmail: the topic; Graph: the subscription id
    expires_at: datetime
    cursor: str = ""  # Gmail: starting historyId
    client_state: str = ""  # Graph: the secret we asked the provider to echo back on every notification


@dataclass(frozen=True)
class MessageRef:
    id: str
    thread_id: str = ""


@dataclass(frozen=True)
class SyncResult:
    messages: list[MessageRef]
    cursor: str  # persist this and pass it to the next sync
    full_resync: bool = False  # True when the old cursor was unusable and ``messages`` is a recent-window listing


@dataclass(frozen=True)
class AttachmentMeta:
    id: str
    filename: str
    content_type: str
    size: int
    inline: bool = False


@dataclass(frozen=True)
class Message:
    id: str
    thread_id: str
    internet_message_id: str
    from_address: str
    from_name: str
    to: list[str]
    cc: list[str]
    subject: str
    received_at: datetime | None
    body_text: str
    body_html: str
    attachments: list[AttachmentMeta] = field(default_factory=list)
    in_reply_to: str = ""


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_type: str
    content: bytes


@dataclass(frozen=True)
class OutgoingAttachment:
    filename: str
    content_type: str
    content: bytes


@dataclass(frozen=True)
class OutgoingMessage:
    to: list[str]
    subject: str
    body_text: str
    body_html: str = ""
    cc: list[str] = field(default_factory=list)
    attachments: list[OutgoingAttachment] = field(default_factory=list)


@dataclass(frozen=True)
class SentMessage:
    message_id: str
    thread_id: str = ""


@dataclass(frozen=True)
class Draft:
    draft_id: str
    message_id: str = ""
    thread_id: str = ""


@dataclass(frozen=True)
class DeliveryStatus:
    state: str  # "sent" | "bounced" | "unknown"  (neither provider exposes read/delivered receipts for ordinary mail)
    detail: str = ""


class MailProvider(ABC):
    name: str
    scopes: tuple[str, ...]
    supports_push: bool = True  # False => the service polls instead of registering a watch

    # ---- connection lifecycle -------------------------------------------------------
    @abstractmethod
    def build_authorization_request(self, *, redirect_uri: str, state: str) -> AuthorizationRequest:
        """Authorization URL with PKCE (S256) and exactly the least-privilege scopes."""

    @abstractmethod
    def connect(self, *, code: str, redirect_uri: str, code_verifier: str) -> ConnectResult:
        """Exchange the authorization code for tokens, verify the granted scopes, and identify the mailbox."""

    @abstractmethod
    def disconnect(self, *, access_token: str | None, refresh_token: str | None, watch_id: str = "") -> None:
        """Best effort at the provider: stop the watch and revoke the grant. Callers wipe local tokens regardless."""

    @abstractmethod
    def refresh_token(self, *, refresh_token: str) -> TokenSet:
        """Raises AuthExpired when the grant is gone."""

    # ---- push notifications ---------------------------------------------------------
    @abstractmethod
    def register_watch(self, *, access_token: str, client_state: str) -> Watch: ...

    @abstractmethod
    def renew_watch(self, *, access_token: str, watch_id: str, client_state: str) -> Watch: ...

    # ---- reading --------------------------------------------------------------------
    @abstractmethod
    def sync_messages(self, *, access_token: str, cursor: str) -> SyncResult: ...

    @abstractmethod
    def fetch_message(self, *, access_token: str, message_id: str) -> Message: ...

    @abstractmethod
    def fetch_thread(self, *, access_token: str, thread_id: str) -> list[Message]:
        """Every message of one conversation, received and sent, without drafts."""

    @abstractmethod
    def fetch_attachment(self, *, access_token: str, message_id: str, attachment_id: str) -> Attachment: ...

    # ---- writing --------------------------------------------------------------------
    @abstractmethod
    def send_message(self, *, access_token: str, message: OutgoingMessage) -> SentMessage: ...

    @abstractmethod
    def send_reply(self, *, access_token: str, to_message_id: str, message: OutgoingMessage) -> SentMessage: ...

    @abstractmethod
    def create_draft(self, *, access_token: str, message: OutgoingMessage, reply_to_message_id: str | None = None) -> Draft: ...

    @abstractmethod
    def get_delivery_status(self, *, access_token: str, message_id: str) -> DeliveryStatus: ...
