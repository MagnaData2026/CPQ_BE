from django.contrib import admin

from .models import SecurityEvent

admin.site.site_header = "Quoteline operations"
admin.site.site_title = "Quoteline admin"
admin.site.index_title = "Internal administration"
admin.site.enable_nav_sidebar = True


@admin.register(SecurityEvent)
class SecurityEventAdmin(admin.ModelAdmin):
    """Read-only: the audit trail must not be editable from the UI."""

    list_display = ("created_at", "event_type", "severity", "actor", "actor_identifier", "ip_address", "path")
    list_filter = ("severity", "event_type", "created_at")
    search_fields = ("actor_identifier", "ip_address", "correlation_id", "path", "company_id")
    date_hierarchy = "created_at"
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
