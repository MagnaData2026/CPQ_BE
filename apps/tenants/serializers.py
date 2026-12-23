from rest_framework import serializers

from .models import Company, Membership, Plan
from .roles import ASSIGNABLE_CHOICES


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = [
            "code",
            "name",
            "description",
            "max_users",
            "quotes_per_week",
            "max_mailboxes",
            "max_quote_templates",
            "max_products",
            "followup_reminders_per_quote",
        ]
        read_only_fields = fields


class CompanySerializer(serializers.ModelSerializer):
    plan = PlanSerializer(read_only=True)

    class Meta:
        model = Company
        fields = ["id", "name", "slug", "industry", "currency", "timezone", "status", "plan", "created_at"]
        read_only_fields = ["id", "slug", "status", "plan", "created_at"]  # plan and status are platform-admin only


class MemberSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)
    full_name = serializers.CharField(source="user.full_name", read_only=True)
    email_verified = serializers.SerializerMethodField()

    class Meta:
        model = Membership
        fields = ["id", "email", "full_name", "role", "is_active", "email_verified", "created_at"]
        read_only_fields = fields

    def get_email_verified(self, obj) -> bool:
        return obj.user.email_verified_at is not None


class MemberInviteSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=ASSIGNABLE_CHOICES)


class MemberUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=ASSIGNABLE_CHOICES, required=False)
    is_active = serializers.BooleanField(required=False)
