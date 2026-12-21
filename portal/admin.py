from django.contrib import admin
from .models import (
    Classroom,
    ClassroomEnrollment,
    StudyMaterial,
    BookPreBooking,
    PortalNotification,
)


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    list_display = ("name", "class_code", "teacher", "library", "is_active", "created_at")
    search_fields = ("name", "class_code", "subject", "teacher__first_name", "teacher__last_name")
    list_filter = ("is_active", "library")


@admin.register(ClassroomEnrollment)
class ClassroomEnrollmentAdmin(admin.ModelAdmin):
    list_display = ("classroom", "student", "enrolled_at")
    search_fields = ("classroom__name", "student__member_id", "student__first_name")


@admin.register(StudyMaterial)
class StudyMaterialAdmin(admin.ModelAdmin):
    list_display = ("title", "material_type", "classroom", "teacher", "file_name", "created_at")
    list_filter = ("material_type",)
    search_fields = ("title", "classroom__name", "file_name")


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
