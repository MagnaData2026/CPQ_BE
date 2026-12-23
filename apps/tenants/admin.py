from django.contrib import admin, messages

from apps.core import security

from .models import Company, Membership, Plan, UsageCounter


class PlatformAdminOnly:
    """Tenant data is visible to Platform Super Admins only. Support staff need an explicit superuser grant;
    ordinary tenant users are never is_staff, so they cannot reach the admin at all."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self.has_module_permission(request)


@admin.register(Plan)
class PlanAdmin(PlatformAdminOnly, admin.ModelAdmin):
    list_display = (
        "name",
        "code",
        "is_active",
        "is_public",
        "max_users",
        "quotes_per_week",
        "max_mailboxes",
        "max_quote_templates",
        "max_products",
        "followup_reminders_per_quote",
    )
    list_editable = ("is_active", "is_public")
    prepopulated_fields = {"code": ("name",)}

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not (obj and obj.companies.exists())


class MembershipInline(PlatformAdminOnly, admin.TabularInline):
    model = Membership
    fk_name = "company"
    extra = 0
    fields = ("user", "role", "is_active")
    raw_id_fields = ("user",)


@admin.register(Company)
class CompanyAdmin(PlatformAdminOnly, admin.ModelAdmin):
    list_display = ("name", "plan", "status", "currency", "timezone", "member_count", "created_at")
    list_filter = ("status", "plan")
    search_fields = ("name", "slug", "id")
    readonly_fields = ("id", "slug", "created_at", "updated_at")
    inlines = [MembershipInline]
    actions = ["suspend", "reactivate", "reset_weekly_quota"]

    @admin.display(description="Active members")
    def member_count(self, obj):
        return obj.memberships.filter(is_active=True).count()

    def _set_status(self, request, queryset, status):
        for company in queryset:
            old, company.status = company.status, status
            company.save(update_fields=["status", "updated_at"])
            security.log_security_event(
                security.TENANT_STATUS_CHANGED, request=request, actor=request.user, company_id=str(company.pk), old=old, new=status
            )

    @admin.action(description="Suspend selected companies")
    def suspend(self, request, queryset):
        self._set_status(request, queryset, Company.Status.SUSPENDED)

    @admin.action(description="Reactivate selected companies")
    def reactivate(self, request, queryset):
        self._set_status(request, queryset, Company.Status.ACTIVE)

    @admin.action(description="Reset this week's quota")
    def reset_weekly_quota(self, request, queryset):
        from .entitlements import week_start

        removed = sum(UsageCounter.objects.filter(company=c, period_start=week_start(c)).delete()[0] for c in queryset)
        self.message_user(request, f"Reset {removed} counter(s).", messages.SUCCESS)

    def save_model(self, request, obj, form, change):
        if change and "status" in form.changed_data:
            security.log_security_event(
                security.TENANT_STATUS_CHANGED, request=request, actor=request.user, company_id=str(obj.pk), new=obj.status
            )
        super().save_model(request, obj, form, change)


@admin.register(Membership)
class MembershipAdmin(PlatformAdminOnly, admin.ModelAdmin):
    list_display = ("user", "company", "role", "is_active", "created_at")
    list_filter = ("role", "is_active")
    search_fields = ("user__email", "company__name")
    raw_id_fields = ("user", "company", "invited_by")

    def save_model(self, request, obj, form, change):
        old = Membership.objects.filter(pk=obj.pk).values_list("role", flat=True).first() if change else None
        super().save_model(request, obj, form, change)
        if old and old != obj.role:
            security.log_security_event(
                security.MEMBER_ROLE_CHANGED,
                request=request,
                actor=request.user,
                company_id=str(obj.company_id),
                member_id=str(obj.pk),
                old_role=old,
                new_role=obj.role,
            )
        elif not change:
            security.log_security_event(
                security.MEMBER_ADDED,
                request=request,
                actor=request.user,
                company_id=str(obj.company_id),
                member_id=str(obj.pk),
                role=obj.role,
            )

    def delete_model(self, request, obj):
        security.log_security_event(
            security.MEMBER_REMOVED,
            request=request,
            actor=request.user,
            company_id=str(obj.company_id),
            member_id=str(obj.pk),
            role=obj.role,
        )
        super().delete_model(request, obj)


@admin.register(UsageCounter)
class UsageCounterAdmin(PlatformAdminOnly, admin.ModelAdmin):
    list_display = ("company", "metric", "period_start", "count")
    list_filter = ("metric", "period_start")
    search_fields = ("company__name",)

    def has_add_permission(self, request, obj=None):
        return False
