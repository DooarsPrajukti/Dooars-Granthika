from django.contrib import admin
from .models import EmailDelivery, SystemErrorLog


@admin.register(SystemErrorLog)
class SystemErrorLogAdmin(admin.ModelAdmin):
    list_display = ("error_id", "status_code", "error_type", "module", "severity", "status", "created_at")
    list_filter = ("status_code", "severity", "status", "module", "environment")
    search_fields = ("error_id", "error_type", "message", "url", "request_id")
    readonly_fields = (
        "error_id", "status_code", "error_type", "message", "module",
        "request_method", "url", "request_id", "correlation_id",
        "library", "user", "stack_trace", "request_meta", "environment",
        "created_at", "updated_at",
    )
    ordering = ("-created_at",)


@admin.register(EmailDelivery)
class EmailDeliveryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "template_key", "recipient", "status", "attempt_count", "next_retry_at", "sent_at")
    list_filter = ("status", "template_key", "created_at")
    search_fields = ("recipient", "subject", "template_key", "last_error")
    fields = ("created_at", "template_key", "recipient", "subject", "status", "attempt_count", "max_attempts", "last_error", "next_retry_at", "sent_at", "updated_at")
    readonly_fields = fields
    ordering = ("-created_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_staff
