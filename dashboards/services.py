from __future__ import annotations

from django.urls import reverse
from core.realtime import publish_live_update

from .models import LibraryNotification


def create_library_notification(
    library,
    title: str,
    message: str,
    *,
    notif_type: str = LibraryNotification.TYPE_GENERAL,
    member=None,
    book=None,
    book_copy=None,
    prebooking=None,
    link_url: str = "",
) -> LibraryNotification | None:
    """Create an in-app notification row for a Library Administrator."""
    if library is None:
        return None
    if book_copy is None and prebooking is not None:
        book_copy = getattr(prebooking, "book_copy", None)
    if not link_url:
        try:
            link_url = reverse("dashboard:notifications")
        except Exception:
            link_url = ""
    notification = LibraryNotification.objects.create(
        library=library,
        member=member,
        book=book,
        book_copy=book_copy,
        prebooking=prebooking,
        title=title[:180],
        message=message,
        notif_type=notif_type,
        link_url=link_url[:255] if link_url else "",
    )

    publish_live_update(
        library.pk,
        "notifications",
        "created",
    )

    return notification
