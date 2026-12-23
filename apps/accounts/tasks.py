"""Transactional emails. Tasks take ids and build the secret link inside the worker, so tokens never
travel through the broker."""

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail

from .tokens import make_reset_token, make_verification_token

User = get_user_model()


def _send(to: str, subject: str, body: str) -> None:
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)


@shared_task
def send_verification_email(user_id: str) -> None:
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if not user or user.email_verified_at:
        return
    link = f"{settings.FRONTEND_URL}/verify-email?token={make_verification_token(user)}"
    _send(
        user.email,
        "Confirm your email for Quoteline",
        f"Welcome to Quoteline.\n\nConfirm your email address:\n{link}\n\nThis link expires in 3 days. If you did not sign up, ignore this email.",
    )


@shared_task
def send_password_reset_email(user_id: str, invited: bool = False) -> None:
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if not user:
        return
    uid, token = make_reset_token(user)
    link = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"
    if invited:
        subject, intro = "You have been invited to Quoteline", "You were added to a Quoteline workspace. Choose a password to get started:"
    else:
        subject, intro = "Reset your Quoteline password", "Use this link to choose a new password:"
    _send(
        user.email,
        subject,
        f"{intro}\n{link}\n\nThe link works once and expires in 1 hour.\nIf you did not request this, ignore this email: your password has not changed.",
    )


@shared_task
def send_account_exists_email(email: str) -> None:
    """Sent instead of a verification mail when someone signs up with an address that already has an account."""
    _send(
        email,
        "You already have a Quoteline account",
        f"Someone tried to sign up with this address, but you already have an account.\nLog in at {settings.FRONTEND_URL}/login, or reset your password if you forgot it.\n\nIf this was not you, no action is needed.",
    )
