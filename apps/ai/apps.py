from django.apps import AppConfig


class AiConfig(AppConfig):
    name = "apps.ai"
    label = "ai"

    def ready(self) -> None:
        from apps.mailboxes.signals import new_messages_discovered

        from .tasks import on_new_messages

        new_messages_discovered.connect(on_new_messages, dispatch_uid="ai_auto_draft")
