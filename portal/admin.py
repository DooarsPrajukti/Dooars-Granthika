from django.contrib import admin
from .models import (
    BookPreBooking,
    ClassroomAttendanceHistory,
    ClassroomAttendancePolicy,
    PortalNotification,
)

@admin.register(BookPreBooking)
class BookPreBookingAdmin(admin.ModelAdmin):
    list_display = ("book", "book_copy", "member", "library", "status", "notified_at", "expires_at", "created_at")
    list_filter = ("status", "library")
    search_fields = ("book__title", "book_copy__copy_id", "member__member_id", "member__first_name")


@admin.register(PortalNotification)
class PortalNotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "member", "notif_type", "is_read", "created_at")
    list_filter = ("notif_type", "is_read")
    search_fields = ("title", "message", "member__member_id")


@admin.register(ClassroomAttendanceHistory)
class ClassroomAttendanceHistoryAdmin(admin.ModelAdmin):
    list_display = ("student", "classroom", "session", "old_status", "new_status", "changed_by_label", "changed_at")
    list_filter = ("action", "new_status", "library")
    search_fields = ("student__member_id", "student__first_name", "changed_by_label")


@admin.register(ClassroomAttendancePolicy)
class ClassroomAttendancePolicyAdmin(admin.ModelAdmin):
    list_display = ("library", "classroom", "subject", "minimum_percentage", "updated_at")
    list_filter = ("library",)


