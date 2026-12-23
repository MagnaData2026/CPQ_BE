from django.contrib import admin, messages

from apps.tenants.admin import PlatformAdminOnly  # superuser-only mixin used by the other tenant models

from . import services, tasks
from .models import MailboxConnection, ProviderCredential


@admin.register(MailboxConnection)
class MailboxConnectionAdmin(PlatformAdminOnly, admin.ModelAdmin):
    """Token columns are excluded entirely: not even ciphertext is shown or editable."""

    list_display = ("email_address", "provider", "company", "status", "watch_expires_at", "last_synced_at", "last_error_code")
    list_filter = ("provider", "status")
    search_fields = ("email_address", "company__name")
    fields = (
        "company",
        "provider",
        "email_address",
        "provider_account_id",
        "status",
        "connected_by",
        "scopes",
        "watch_id",
        "watch_expires_at",
        "last_synced_at",
        "last_error_code",
        "last_error_at",
        "connected_at",
        "disconnected_at",
    )
    readonly_fields = fields
    actions = ["force_disconnect", "renew_watch", "sync_now"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Force disconnect (revokes and deletes tokens)")
    def force_disconnect(self, request, queryset):
        for conn in queryset.exclude(status=MailboxConnection.Status.DISCONNECTED):
            services.disconnect(conn, request=request, actor=request.user)
        self.message_user(request, "Disconnected.", messages.SUCCESS)

    @admin.action(description="Renew watch / subscription")
    def renew_watch(self, request, queryset):
        for conn in queryset.filter(status=MailboxConnection.Status.ACTIVE):
            tasks.renew_mailbox_watch.delay(str(conn.pk))
        self.message_user(request, "Queued.", messages.SUCCESS)

    @admin.action(description="Sync now")
    def sync_now(self, request, queryset):
        for conn in queryset.filter(status=MailboxConnection.Status.ACTIVE):
            tasks.sync_mailbox.delay(str(conn.pk))
        self.message_user(request, "Queued.", messages.SUCCESS)


@admin.register(ProviderCredential)
class ProviderCredentialAdmin(PlatformAdminOnly, admin.ModelAdmin):
    """Metadata only: the secret column is excluded, so even ciphertext is never displayed."""

    list_display = ("company", "provider", "client_id", "updated_at")
    fields = ("company", "provider", "client_id", "ms_tenant", "updated_by", "created_at", "updated_at")
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
