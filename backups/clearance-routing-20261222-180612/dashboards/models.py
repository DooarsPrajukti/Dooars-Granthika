from __future__ import annotations

from django.db import models

from accounts.models import Library


class LibraryNotification(models.Model):
    """In-app notification delivered to a Library Admin inside the Admin Dashboard."""

    TYPE_PREBOOKING = "prebooking"
    TYPE_PREBOOKING_READY = "prebooking_ready"
    TYPE_PREBOOKING_CANCELLED = "prebooking_cancelled"
    TYPE_GENERAL = "general"

    NOTIF_TYPE_CHOICES = [
        (TYPE_PREBOOKING, "New Book Pre-Booking"),
        (TYPE_PREBOOKING_READY, "Pre-Booked Book Ready"),
        (TYPE_PREBOOKING_CANCELLED, "Pre-Booking Cancelled"),
        (TYPE_GENERAL, "General"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="admin_notifications",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admin_notifications",
    )
    book = models.ForeignKey(
        "books.Book",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admin_notifications",
    )
    book_copy = models.ForeignKey(
        "books.BookCopy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admin_notifications",
    )
    prebooking = models.ForeignKey(
        "portal.BookPreBooking",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admin_notifications",
    )
    title = models.CharField(max_length=180)
    message = models.TextField()
    notif_type = models.CharField(
        max_length=30,
        choices=NOTIF_TYPE_CHOICES,
        default=TYPE_GENERAL,
    )
    link_url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Library Admin Notification"
        verbose_name_plural = "Library Admin Notifications"
        indexes = [
            models.Index(fields=["library", "is_read", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.library.library_code}: {self.title}"

    @property
    def target_copy_id(self) -> str:
        """Return the reserved BookCopy copy_id associated with this notification, if any."""
        if self.prebooking_id and getattr(self.prebooking, "book_copy_id", None):
            return self.prebooking.book_copy.copy_id
        if self.book_copy_id and getattr(self, "book_copy", None):
            return self.book_copy.copy_id
        return ""
