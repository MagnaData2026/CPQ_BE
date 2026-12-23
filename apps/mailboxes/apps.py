from django.apps import AppConfig


class MailboxesConfig(AppConfig):
    name = "apps.mailboxes"
    label = "mailboxes"

    def ready(self) -> None:
        from apps.tenants import entitlements

        from .models import MailboxConnection

        # The Free Plan's "1 mailbox" limit counts every connection that has not been disconnected.
        entitlements.register_usage_counter(
            entitlements.MAILBOXES,
            lambda company: MailboxConnection.objects.filter(company=company).exclude(status=MailboxConnection.Status.DISCONNECTED).count(),
        )
