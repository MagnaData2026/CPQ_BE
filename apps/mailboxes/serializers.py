import re

from rest_framework import serializers

from .models import InboxMessage, MailboxConnection


class MailboxSerializer(serializers.ModelSerializer):
    """Explicit allowlist. Token columns, watch secrets and cursors must never be added here."""

    class Meta:
        model = MailboxConnection
        fields = [
            "id",
            "provider",
            "email_address",
            "status",
            "last_error_code",
            "last_synced_at",
            "watch_expires_at",
            "connected_at",
            "disconnected_at",
        ]
        read_only_fields = fields


class OAuthStartSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=MailboxConnection.Provider.choices)


class OAuthCallbackSerializer(serializers.Serializer):
    state = serializers.CharField(max_length=2048)
    code = serializers.CharField(max_length=4096, required=False, allow_blank=True)
    error = serializers.CharField(max_length=256, required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs.get("code") and not attrs.get("error"):
            raise serializers.ValidationError("Provide either code or error.")
        return attrs


class ProviderCredentialInputSerializer(serializers.Serializer):
    """Write-only secret: it is accepted here and never serialised back out."""

    client_id = serializers.CharField(max_length=255, trim_whitespace=True)
    client_secret = serializers.CharField(max_length=1024, required=False, allow_blank=False, trim_whitespace=True, write_only=True)
    ms_tenant = serializers.CharField(max_length=64, required=False, default="common")

    def validate_ms_tenant(self, value):
        if not re.fullmatch(r"common|organizations|consumers|[0-9a-fA-F-]{36}|[A-Za-z0-9.-]+\.[A-Za-z]{2,}", value):
            raise serializers.ValidationError("Use common, organizations, a directory (tenant) id, or a domain name.")
        return value


class ProviderStatusSerializer(serializers.Serializer):
    provider = serializers.CharField()
    configured = serializers.BooleanField()
    source = serializers.ChoiceField(choices=["company", "platform", "none"])
    client_id = serializers.CharField(allow_blank=True)
    ms_tenant = serializers.CharField(allow_blank=True)
    redirect_uri = serializers.CharField()
    push_supported = serializers.BooleanField()


class InboxMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = InboxMessage
        fields = ["id", "mailbox", "from_address", "from_name", "subject", "received_at", "has_attachments"]
        read_only_fields = fields


class InboxAttachmentSerializer(serializers.Serializer):
    filename = serializers.CharField()
    size = serializers.IntegerField()


class InboxMessageDetailSerializer(InboxMessageSerializer):
    """The stored summary plus the content, which is read from the provider on request and never stored."""

    to = serializers.ListField(child=serializers.CharField())
    cc = serializers.ListField(child=serializers.CharField())
    body_text = serializers.CharField()
    body_html = serializers.CharField()
    attachments = InboxAttachmentSerializer(many=True)

    class Meta(InboxMessageSerializer.Meta):
        fields = [*InboxMessageSerializer.Meta.fields, "to", "cc", "body_text", "body_html", "attachments"]
        read_only_fields = InboxMessageSerializer.Meta.fields
