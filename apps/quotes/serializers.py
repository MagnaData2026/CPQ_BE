from decimal import Decimal

from rest_framework import serializers

from apps.mailboxes.models import InboxMessage
from apps.tenants import entitlements

from .designs import ORDER
from .models import Quote


class LineSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=200)
    quantity = serializers.DecimalField(max_digits=9, decimal_places=2, min_value=Decimal("0.01"))
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))


class QuoteSerializer(serializers.ModelSerializer):
    code = serializers.CharField(read_only=True)
    lines = LineSerializer(many=True, max_length=100)
    source_message = serializers.UUIDField(source="source_message_id", required=False, allow_null=True)

    class Meta:
        model = Quote
        fields = [
            "id",
            "code",
            "status",
            "customer_name",
            "customer_company",
            "customer_email",
            "delivery_address",
            "note",
            "valid_days",
            "template",
            "currency",
            "lines",
            "total",
            "source_message",
            "sent_from",
            "sent_at",
            "created_at",
        ]
        read_only_fields = ["status", "currency", "total", "sent_from", "sent_at", "created_at"]
        extra_kwargs = {"valid_days": {"min_value": 1, "max_value": 365}, "note": {"max_length": 2000}}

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
