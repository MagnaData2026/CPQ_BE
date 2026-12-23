from axes.signals import user_locked_out
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from . import security


@receiver(user_logged_in)
def _on_login(sender, request, user, **kwargs):
    security.log_security_event(security.LOGIN_SUCCESS, request=request, actor=user, identifier=getattr(user, "email", ""))


@receiver(user_logged_out)
def _on_logout(sender, request, user, **kwargs):
    security.log_security_event(security.LOGOUT, request=request, actor=user)


@receiver(user_login_failed)
def _on_login_failed(sender, credentials, request=None, **kwargs):
    # Log the attempted identifier only; never the password.
    ident = str(credentials.get("username") or credentials.get("email") or "")
    security.log_security_event(security.LOGIN_FAILED, request=request, identifier=ident)


@receiver(user_locked_out)
def _on_locked_out(sender, request=None, username=None, ip_address=None, **kwargs):
    security.log_security_event(security.ACCOUNT_LOCKED, request=request, identifier=str(username or ""), locked_ip=str(ip_address or ""))
