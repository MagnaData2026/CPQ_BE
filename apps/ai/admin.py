from django.contrib import admin

from .models import AiDraft


@admin.register(AiDraft)
class AiDraftAdmin(admin.ModelAdmin):
    list_display = ("company", "status", "detail", "quote", "updated_at")
    list_filter = ("status",)
