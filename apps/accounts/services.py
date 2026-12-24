from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.core import security
from apps.core.queue import enqueue
from apps.tenants.services import create_company_with_owner

from .tasks import send_account_exists_email, send_verification_email

User = get_user_model()


class GoogleLoginUnavailable(APIException):
    status_code = 503
    default_code = "google_login_disabled"
    default_detail = "Google sign-in is not configured."


class GoogleUnreachable(APIException):
    status_code = 503
    default_code = "google_unreachable"
    default_detail = "Google sign-in is temporarily unavailable. Please try again."


class InvalidGoogleToken(APIException):
    status_code = 401
    default_code = "invalid_google_token"
    default_detail = "Google sign-in failed."


def register(*, email: str, password: str, full_name: str, company_name: str, timezone_name: str, request=None) -> None:
    """Create user + company + owner membership. The caller always gets the same answer, so signup cannot be
    used to discover which emails have accounts (an existing owner gets an "already registered" email instead)."""
    if User.objects.filter(email=email).exists():
        enqueue(send_account_exists_email, email)
        return
    with transaction.atomic():
        user = User.objects.create_user(email, password, full_name=full_name)
        create_company_with_owner(user, company_name, timezone=timezone_name)
    security.log_security_event(security.SIGNUP, request=request, actor=user, identifier=email)
    enqueue(send_verification_email, str(user.pk))


def verify_email(user, request=None) -> None:
    if user.email_verified_at is None:
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at"])
        security.log_security_event(security.EMAIL_VERIFIED, request=request, actor=user, identifier=user.email)


def verify_google_token(raw_token: str) -> dict:
    """Validate a Google ID token (signature, audience, expiry, issuer). Isolated so tests can stub it."""
    if not settings.GOOGLE_OAUTH_CLIENT_ID:
        raise GoogleLoginUnavailable()
    from google.auth import exceptions as google_exceptions
    from google.auth.transport import requests as g_requests
    from google.oauth2 import id_token

    try:
        return id_token.verify_oauth2_token(raw_token, g_requests.Request(), settings.GOOGLE_OAUTH_CLIENT_ID)
    except ValueError as exc:  # bad signature, audience, expiry or issuer
        raise InvalidGoogleToken() from exc
    except google_exceptions.TransportError as exc:
        raise GoogleUnreachable() from exc


def google_user(claims: dict, company_name: str = ""):
    """Find or create the user for verified Google claims. Returns the user, or raises InvalidGoogleToken."""
    sub, email = claims.get("sub"), (claims.get("email") or "").lower()
    if not sub or not email or claims.get("email_verified") is not True:
        raise InvalidGoogleToken()
    user = User.objects.filter(google_sub=sub).first()
    if user is None:
        user = User.objects.filter(email=email).first()
        if user is not None and user.google_sub not in (None, sub):
            raise InvalidGoogleToken()
    if user is None:
        with transaction.atomic():
            user = User.objects.create_user(email, None, full_name=claims.get("name", "")[:150])
            create_company_with_owner(user, company_name.strip() or f"{claims.get('given_name') or 'My'}'s company")
    if not user.is_active:
        raise InvalidGoogleToken()
    changed = []
    if user.google_sub is None:
        user.google_sub = sub
        changed.append("google_sub")
    if user.email_verified_at is None:  # Google vouched for the address
        user.email_verified_at = timezone.now()
        changed.append("email_verified_at")
    if changed:
        user.save(update_fields=changed)
    return user


class MicrosoftLoginUnavailable(APIException):
    status_code = 503
    default_code = "microsoft_login_disabled"
    default_detail = "Microsoft sign-in is not configured."


class InvalidMicrosoftToken(APIException):
    status_code = 400
    default_code = "invalid_microsoft_token"
    default_detail = "Microsoft sign-in failed."


MS_PERSONAL_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
MS_JWKS_URL = "https://login.microsoftonline.com/common/discovery/v2.0/keys"


def verify_microsoft_token(raw_token: str) -> dict:
    """Validate a Microsoft Entra ID token: signature (JWKS), audience, expiry and tenant-specific issuer.
    Isolated so tests can stub it."""
    if not settings.MICROSOFT_LOGIN_CLIENT_ID:
        raise MicrosoftLoginUnavailable()
    import jwt

    try:
        key = jwt.PyJWKClient(MS_JWKS_URL, cache_keys=True).get_signing_key_from_jwt(raw_token).key
        claims = jwt.decode(
            raw_token,
            key,
            algorithms=["RS256"],
            audience=settings.MICROSOFT_LOGIN_CLIENT_ID,
            options={"require": ["exp", "iss", "aud", "sub"], "verify_iss": False},
        )
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidMicrosoftToken() from exc
    if claims.get("iss") != f"https://login.microsoftonline.com/{claims.get('tid')}/v2.0":
        raise InvalidMicrosoftToken()
    return claims


def microsoft_user(claims: dict, company_name: str = ""):
    """Find or create the user for verified Microsoft claims.

    The ``email`` claim in Entra ID is not guaranteed to be verified, so we only trust an address to create or link an
    account when Microsoft marks the domain as verified for the tenant (``xms_edov``) or it is a personal account.
    Otherwise we match solely on the immutable subject (tenant id + object id)."""
    tid, oid = claims.get("tid"), claims.get("oid") or claims.get("sub")
    email = (claims.get("email") or claims.get("preferred_username") or "").lower()
    if not tid or not oid:
        raise InvalidMicrosoftToken()
    sub = f"{tid}.{oid}"
    email_trusted = bool(email) and "@" in email and (claims.get("xms_edov") in (True, 1, "1", "true") or tid == MS_PERSONAL_TENANT)
    user = User.objects.filter(microsoft_sub=sub).first()
    if user is None:
        if not email_trusted:
            raise InvalidMicrosoftToken()
        user = User.objects.filter(email=email).first()
        if user is not None and user.microsoft_sub not in (None, sub):
            raise InvalidMicrosoftToken()
    if user is None:
        with transaction.atomic():
            user = User.objects.create_user(email, None, full_name=(claims.get("name") or "")[:150])
            create_company_with_owner(user, company_name.strip() or "My company")
    if not user.is_active:
        raise InvalidMicrosoftToken()
    changed = []
    if user.microsoft_sub is None:
        user.microsoft_sub = sub
        changed.append("microsoft_sub")
    if user.email_verified_at is None and email_trusted and user.email == email:
        user.email_verified_at = timezone.now()
        changed.append("email_verified_at")
    if changed:
        user.save(update_fields=changed)
    if user.email_verified_at is None:
        raise InvalidMicrosoftToken()
    return user
