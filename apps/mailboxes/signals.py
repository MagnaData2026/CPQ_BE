from django.dispatch import Signal

# Sent after a sync finds new inbound mail. kwargs: connection (MailboxConnection), refs (list[MessageRef]).
# Carries ids only; consumers (Phase 3 email ingestion) fetch content themselves through the service layer.
new_messages_discovered = Signal()
