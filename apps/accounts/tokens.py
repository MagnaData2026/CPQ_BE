"""Email-verification and password-reset tokens (stateless, signed, expiring, never stored)."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

User = get_user_model()
_VERIFY_SALT = "accounts.email-verify"


def make_verification_token(user) -> str:
    return signing.dumps({"uid": str(user.pk), "email": user.email}, salt=_VERIFY_SALT)


def read_verification_token(token: str):
    """Return the user the token was issued for, or None. Rejects expired, tampered or stale-email tokens."""
    try:
        data = signing.loads(token, salt=_VERIFY_SALT, max_age=settings.EMAIL_VERIFICATION_MAX_AGE)
        return User.objects.filter(pk=data["uid"], email=data["email"], is_active=True).first()
    except (signing.BadSignature, KeyError, ValueError):
        return None


def make_reset_token(user) -> tuple[str, str]:
    """Django's generator: bound to the password hash and last_login, so it dies after use or a password change."""
    return urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)


def read_reset_token(uid: str, token: str):
    try:
        user = User.objects.filter(pk=force_str(urlsafe_base64_decode(uid)), is_active=True).first()
    except (ValueError, TypeError, OverflowError, UnicodeDecodeError):
        return None
    return user if user and default_token_generator.check_token(user, token) else None
