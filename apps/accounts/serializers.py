from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.tenants.models import validate_timezone


def _validate_new_password(value: str, user=None) -> str:
    try:
        validate_password(value, user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages)) from exc
    return value


class SignupSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, max_length=128, trim_whitespace=False)
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    company_name = serializers.CharField(max_length=120)
    timezone = serializers.CharField(max_length=64, required=False, default="UTC")

    def validate_timezone(self, value):
        """The browser supplies this automatically, so an unknown name must never block signup: fall back to UTC.
        (The explicit company settings form stays strict.)"""
        try:
            validate_timezone(value)
        except DjangoValidationError:
            return "UTC"
        return value

    def validate_password(self, value):
        return _validate_new_password(value)

    def validate_email(self, value):
        return value.strip().lower()


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=512)


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(max_length=128, trim_whitespace=False)


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=64)
    token = serializers.CharField(max_length=128)
    new_password = serializers.CharField(max_length=128, trim_whitespace=False)

    def validate_new_password(self, value):
        return _validate_new_password(value)


class GoogleLoginSerializer(serializers.Serializer):
    id_token = serializers.CharField(max_length=4096)
    company_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


class MicrosoftLoginSerializer(serializers.Serializer):
    id_token = serializers.CharField(max_length=8192)
    nonce = serializers.CharField(min_length=16, max_length=256)  # replay protection: must match the token's nonce claim
    company_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


def user_payload(user) -> dict:
    memberships = user.memberships.select_related("company").filter(is_active=True)
    return {
        "id": str(user.pk),
        "email": user.email,
        "full_name": user.full_name,
        "email_verified": user.email_verified_at is not None,
        "is_platform_admin": user.is_superuser,
        "memberships": [
            {"company_id": str(m.company_id), "company_name": m.company.name, "role": m.role, "company_status": m.company.status}
            for m in memberships
        ],
    }
