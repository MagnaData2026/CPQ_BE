import secrets

from django.contrib.auth import authenticate, login, logout
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core import security
from apps.core.queue import enqueue

from . import services, tokens
from .serializers import (
    EmailSerializer,
    GoogleLoginSerializer,
    LoginSerializer,
    MicrosoftLoginSerializer,
    PasswordResetConfirmSerializer,
    SignupSerializer,
    TokenSerializer,
    _validate_new_password,
    user_payload,
)
from .tasks import send_password_reset_email, send_verification_email

GENERIC_OK = {"status": "ok"}


@method_decorator(csrf_protect, name="dispatch")
class PublicAuthView(APIView):
    """Anonymous auth endpoint: CSRF-protected (prevents login CSRF), throttled per IP, no session auth."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_classes = [ScopedRateThrottle]


class CsrfView(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    @method_decorator(ensure_csrf_cookie)
    @extend_schema(tags=["auth"], responses={200: dict}, summary="Set the CSRF cookie; send it back in X-CSRFToken")
    def get(self, request):
        return Response({"csrfToken": get_token(request)})


class SignupView(PublicAuthView):
    throttle_scope = "auth_signup"

    @extend_schema(tags=["auth"], request=SignupSerializer, responses={202: dict})
    def post(self, request):
        data = SignupSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        d = data.validated_data
        services.register(
            email=d["email"],
            password=d["password"],
            full_name=d["full_name"],
            company_name=d["company_name"],
            timezone_name=d["timezone"],
            request=request,
        )
        return Response({"status": "verification_sent"}, status=status.HTTP_202_ACCEPTED)


class VerifyEmailView(PublicAuthView):
    throttle_scope = "auth_verify"

    @extend_schema(tags=["auth"], request=TokenSerializer, responses={200: dict})
    def post(self, request):
        data = TokenSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = tokens.read_verification_token(data.validated_data["token"])
        if user is None:
            raise ValidationError({"token": "This link is invalid or has expired."}, code="invalid_token")  # nosec B105
        services.verify_email(user, request)
        return Response({"status": "verified"})


class ResendVerificationView(PublicAuthView):
    throttle_scope = "auth_verify"

    @extend_schema(tags=["auth"], request=EmailSerializer, responses={202: dict})
    def post(self, request):
        data = EmailSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.filter(email=data.validated_data["email"].lower(), email_verified_at__isnull=True).first()
        if user:
            enqueue(send_verification_email, str(user.pk))
        return Response(GENERIC_OK, status=status.HTTP_202_ACCEPTED)  # same answer whether or not the account exists


class LoginView(PublicAuthView):
    throttle_scope = "auth_login"

    @extend_schema(tags=["auth"], request=LoginSerializer, responses={200: dict})
    def post(self, request):
        data = LoginSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        # `request` is passed so django-axes can lock out repeated failures; failures also emit an audit event.
        user = authenticate(request, username=data.validated_data["email"].lower(), password=data.validated_data["password"])
        if user is None:
            raise AuthenticationFailed("Incorrect email or password.", code="invalid_credentials")
        if user.email_verified_at is None:
            raise PermissionDenied("Confirm your email address before logging in.", code="email_not_verified")
        login(request, user)
        return Response(user_payload(user))


class GoogleLoginView(PublicAuthView):
    throttle_scope = "auth_google"

    @extend_schema(tags=["auth"], request=GoogleLoginSerializer, responses={200: dict})
    def post(self, request):
        data = GoogleLoginSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        claims = services.verify_google_token(data.validated_data["id_token"])
        user = services.google_user(claims, data.validated_data["company_name"])
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        security.log_security_event(security.GOOGLE_LOGIN, request=request, actor=user, identifier=user.email)
        return Response(user_payload(user))


class MicrosoftLoginView(PublicAuthView):
    throttle_scope = "auth_microsoft"

    @extend_schema(tags=["auth"], request=MicrosoftLoginSerializer, responses={200: dict})
    def post(self, request):
        data = MicrosoftLoginSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        claims = services.verify_microsoft_token(data.validated_data["id_token"])
        if not secrets.compare_digest(str(claims.get("nonce", "")), data.validated_data["nonce"]):
            raise services.InvalidMicrosoftToken()
        user = services.microsoft_user(claims, data.validated_data["company_name"])
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        security.log_security_event(security.MICROSOFT_LOGIN, request=request, actor=user, identifier=user.email)
        return Response(user_payload(user))


class PasswordResetRequestView(PublicAuthView):
    throttle_scope = "auth_password_reset"

    @extend_schema(tags=["auth"], request=EmailSerializer, responses={202: dict})
    def post(self, request):
        data = EmailSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        email = data.validated_data["email"].lower()
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.filter(email=email, is_active=True).first()
        security.log_security_event(security.PASSWORD_RESET_REQUESTED, request=request, actor=user, identifier=email)
        if user:
            enqueue(send_password_reset_email, str(user.pk))
        return Response(GENERIC_OK, status=status.HTTP_202_ACCEPTED)


class PasswordResetConfirmView(PublicAuthView):
    throttle_scope = "auth_password_reset"

    @extend_schema(tags=["auth"], request=PasswordResetConfirmSerializer, responses={200: dict})
    def post(self, request):
        data = PasswordResetConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        d = data.validated_data
        user = tokens.read_reset_token(d["uid"], d["token"])
        if user is None:
            raise ValidationError({"token": "This link is invalid or has expired."}, code="invalid_token")  # nosec B105
        # Re-run the validators with the user so "too similar to your email" applies.
        _validate_new_password(d["new_password"], user)
        user.set_password(d["new_password"])
        services.verify_email(user, request)  # the emailed link proves control of the address (also covers invites)
        user.save(update_fields=["password"])  # changes the session hash: every existing session is logged out
        security.log_security_event(security.PASSWORD_RESET_COMPLETED, request=request, actor=user, identifier=user.email)
        return Response({"status": "password_changed"})


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["auth"], request=None, responses={204: None})
    def post(self, request):
        logout(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["auth"], responses={200: dict})
    def get(self, request):
        return Response(user_payload(request.user))
