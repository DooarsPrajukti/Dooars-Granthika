from django.contrib import admin

from .models import LibraryNotification


@admin.register(LibraryNotification)
class LibraryNotificationAdmin(admin.ModelAdmin):
    list_display = ("library", "notif_type", "title", "member", "book", "book_copy", "is_read", "created_at")
    list_filter = ("notif_type", "is_read", "library")
    search_fields = ("title", "message", "member__member_id", "member__first_name", "book__title", "book_copy__copy_id")
    readonly_fields = ("created_at",)
