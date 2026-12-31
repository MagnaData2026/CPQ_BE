import base64
import binascii
from decimal import Decimal
from io import BytesIO

from django.utils import timezone
from PIL import Image
from rest_framework import serializers

from apps.mailboxes.models import InboxMessage
from apps.tenants import entitlements
from apps.tenants.roles import Role, at_least

from . import services
from .designs import ORDER
from .models import Quote, QuoteEvent, QuoteSettings

PERCENT = {"max_digits": 5, "decimal_places": 2, "min_value": Decimal("0"), "max_value": Decimal("100")}
MAX_LOGO_BYTES = 200_000


class LineSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=200)
    quantity = serializers.DecimalField(max_digits=9, decimal_places=2, min_value=Decimal("0.01"))
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    unit_cost = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), required=False, allow_null=True)

    def to_internal_value(self, data):
        if isinstance(data, dict) and data.get("unit_cost") == "":
            data = {**data, "unit_cost": None}
        return super().to_internal_value(data)

    def to_representation(self, line):
        return {key: line.get(key, "") for key in ("name", "quantity", "unit_price", "unit_cost")}


class QuoteSerializer(serializers.ModelSerializer):
    code = serializers.CharField(read_only=True)
    lines = LineSerializer(many=True, max_length=100)
    source_message = serializers.UUIDField(source="source_message_id", required=False, allow_null=True)
    discount_percent = serializers.DecimalField(required=False, **PERCENT)
    tax_percent = serializers.DecimalField(required=False, **PERCENT)

    class Meta:
        model = Quote
        fields = [
            "id", "code", "version", "status", "customer_name", "customer_company", "customer_email", "delivery_address",
            "note", "terms", "valid_days", "template", "currency", "lines", "discount_percent", "tax_name", "tax_percent",
            "subtotal", "discount_amount", "tax_amount", "total", "source_message", "sent_from", "sent_at", "created_at",
        ]  # fmt: skip
        read_only_fields = [
            "version", "status", "currency", "subtotal", "discount_amount", "tax_amount", "total", "sent_from", "sent_at",
            "created_at",
        ]  # fmt: skip
        extra_kwargs = {
            "valid_days": {"min_value": 1, "max_value": 365},
            "note": {"max_length": 2000},
            "terms": {"max_length": 4000},
        }

    def to_representation(self, quote):
        data = super().to_representation(quote)
        rules = services.settings_for(quote.company)
        reasons = services.approval_reasons(quote, rules)
        data["approval"] = {"required": bool(reasons), "reasons": reasons, "approved": quote.is_approved}
        data["can_send"] = services.can_send(quote, rules)
        membership = getattr(self.context.get("request"), "membership", None)
        margin = services.margin_percent(quote)
        data["margin_percent"] = None if margin is None else str(margin)
        if not (membership and at_least(membership.role, Role.SALES)):  # costs are internal
            data["margin_percent"] = None
            data["lines"] = [{**line, "unit_cost": ""} for line in data["lines"]]
        return data

    def validate_template(self, value):
        company = self.context["request"].tenant
        limit = entitlements.limit_for(company, entitlements.QUOTE_TEMPLATES)
        if limit is not None and value not in ORDER[:limit]:
            raise serializers.ValidationError("This template is not included in your plan.")
        return value

    def validate_source_message(self, value):
        company = self.context["request"].tenant
        if value and not InboxMessage.objects.for_company(company).filter(pk=value).exists():
            raise serializers.ValidationError("This email is no longer in your inbox.")
        return value


class DecisionSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    comment = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")


class QuoteEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuoteEvent
        fields = ["id", "action", "version", "actor_name", "comment", "created_at"]


class QuoteSettingsSerializer(serializers.ModelSerializer):
    """``logo`` is a data URL both ways; an empty string removes it."""

    logo = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=300_000)
    tax_percent = serializers.DecimalField(required=False, **PERCENT)
    max_discount_percent = serializers.DecimalField(required=False, allow_null=True, **PERCENT)
    min_margin_percent = serializers.DecimalField(required=False, allow_null=True, **PERCENT)

    class Meta:
        model = QuoteSettings
        fields = [
            "terms", "tax_name", "tax_percent", "logo", "require_approval_always", "max_discount_percent",
            "min_margin_percent", "approval_above_total", "ai_auto_draft",
        ]  # fmt: skip
        extra_kwargs = {"terms": {"max_length": 4000}, "approval_above_total": {"min_value": Decimal("0")}}

    def validate_logo(self, value):
        if not value:
            return None
        try:
            data = base64.b64decode(value.split(",", 1)[1], validate=True)
        except (IndexError, binascii.Error):
            raise serializers.ValidationError("Upload a PNG or JPEG image.") from None
        if len(data) > MAX_LOGO_BYTES:
            raise serializers.ValidationError("The logo must be 200 KB or smaller.")
        try:  # trust the file's content, not the type the browser claimed
            with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
                if max(image.size) > 2000:
                    raise serializers.ValidationError("The logo must be at most 2000 pixels wide and high.")
                kind = image.format.lower()
                image.load()
        except serializers.ValidationError:
            raise
        except Exception:
            raise serializers.ValidationError("Upload a PNG or JPEG image.") from None
        return data, f"image/{kind}"

    def update(self, instance, validated_data):
        if "ai_auto_draft" in validated_data and validated_data["ai_auto_draft"] != instance.ai_auto_draft:
            instance.ai_auto_draft_since = timezone.now() if validated_data["ai_auto_draft"] else None
        if "logo" in validated_data:
            instance.logo, instance.logo_type = validated_data.pop("logo") or (None, "")
        for name, value in validated_data.items():
            setattr(instance, name, value)
        instance.save()
        return instance

    def to_representation(self, rules):
        data = super().to_representation(rules)
        data["logo"] = f"data:{rules.logo_type};base64,{base64.b64encode(bytes(rules.logo)).decode()}" if rules.logo else ""
        return data
