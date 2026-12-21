"""
portal/services.py
==================
Business logic for:
  1. Provisioning & emailing Student / Teacher / Library Member portal login accounts.
  2. Synchronizing account active state with Member status.
  3. Pre-booking queue management & dual notifications (in-app + email) on return.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from django.contrib.auth.models import User
from django.db import transaction as db_txn
from django.urls import reverse
from django.utils import timezone

from accounts.utils import generate_random_password
from core import email_service
from subscriptions.features import role_has_portal_access
from .models import BookPreBooking, PortalNotification


def get_portal_login_path(role: str) -> str:
    """All portal logins use the single unified Sign In page."""
    return reverse("accounts:signin")


def get_portal_home_url_name(role: str) -> str:
    """Return URL pattern name for the role-specific portal dashboard."""
    if role == "student":
        return "portal:student_dashboard"
    if role == "teacher":
        return "portal:teacher_dashboard"
    return "portal:member_dashboard"


def _unique_portal_username(member) -> str:
    """
    Return the portal login username for *member*:
      - For all portal roles (teacher, student, general member), the Member /
        Student / Teacher ID itself IS the Portal Login ID.
      - If somehow empty or colliding with another Django User, generates a
        fresh `DG<LIB3><ROLE><MM><YY><RRRR>` ID.
    """
    from core.id_generator import generate_role_id

    existing_pk = getattr(member.user, "pk", None)
    member_id = (getattr(member, "member_id", "") or "").strip()
    if member_id and len(member_id) <= 150:
        if not User.objects.filter(username__iexact=member_id).exclude(pk=existing_pk).exists():
            return member_id

    lib_name = ""
    try:
        lib_name = getattr(member.owner.library, "library_name", "") or ""
    except Exception:
        pass
    role = getattr(member, "role", "general")
    if role not in ("student", "teacher", "general"):
        role = "general"

    return generate_role_id(
        lib_name or "LIB",
        role,
        when=timezone.now(),
        exists_fn=lambda c: User.objects.filter(username__iexact=c).exclude(pk=existing_pk).exists(),
    )


def sync_member_portal_username(member) -> bool:
    """Ensure a member's linked portal User.username stays equal to member.member_id."""
    if not getattr(member, "user_id", None):
        return False
    member_id = (getattr(member, "member_id", "") or "").strip()
    if not member_id or len(member_id) > 150:
        return False
    try:
        user = member.user
        if user.username == member_id:
            return False
        if User.objects.filter(username__iexact=member_id).exclude(pk=user.pk).exists():
            return False
        user.username = member_id
        user.save(update_fields=["username"])
        return True
    except Exception:
        return False


def sync_teacher_portal_username(member) -> bool:
    """Backward-compatible wrapper around sync_member_portal_username."""
    return sync_member_portal_username(member)


def provision_portal_account(
    member,
    library=None,
    force_reset: bool = False,
    send_email: bool = True,
    request=None,
):
    """
    Create (or reset) a Django User login for an eligible Student, Teacher, or Member
    and email the credentials cleanly.

    Returns (user_obj | None, raw_password | None, credentials_sent_or_created: bool).
    """
    if library is None:
        try:
            library = member.owner.library
        except Exception:
            library = None

    if library is None or not role_has_portal_access(library, member.role):
        return None, None, False

    if member.status != "active":
        return member.user, None, False

    portal_path = get_portal_login_path(member.role)
    portal_url = request.build_absolute_uri(portal_path) if request else portal_path

    if member.user is not None:
        user = member.user
        changed = False
        member_id = (getattr(member, "member_id", "") or "").strip()
        if (
            member_id
            and len(member_id) <= 150
            and user.username != member_id
            and not User.objects.filter(username__iexact=member_id).exclude(pk=user.pk).exists()
        ):
            user.username = member_id
            changed = True
        if not user.is_active:
            user.is_active = True
            changed = True
        if member.email and user.email != member.email:
            user.email = member.email
            changed = True
        if user.first_name != member.first_name or user.last_name != member.last_name:
            user.first_name = member.first_name
            user.last_name = member.last_name
            changed = True

        if force_reset:
            raw_password = generate_random_password(10)
            user.set_password(raw_password)
            user.save()
            if send_email and member.email:
                try:
                    email_service.send_portal_credentials_email(
                        member, user.username, raw_password, library, portal_url=portal_url
                    )
                except Exception:
                    pass
            return user, raw_password, True

        if changed:
            user.save()
        return user, None, False

    # Create brand-new portal user
    username = _unique_portal_username(member)
    raw_password = generate_random_password(10)
    with db_txn.atomic():
        user = User.objects.create_user(
            username=username,
            email=member.email or "",
            password=raw_password,
            first_name=member.first_name,
            last_name=member.last_name,
            is_staff=False,
            is_superuser=False,
        )
        member.user = user
        member.save(update_fields=["user", "updated_at"])

    if send_email and member.email:
        try:
            email_service.send_portal_credentials_email(
                member, username, raw_password, library, portal_url=portal_url
            )
        except Exception:
            pass

    return user, raw_password, True


def sync_member_portal_status(member) -> None:
    """Enable/disable the linked portal User based on member.status."""
    if not getattr(member, "user_id", None):
        return
    try:
        user = member.user
        should_be_active = member.status == "active"
        if user.is_active != should_be_active:
            user.is_active = should_be_active
            user.save(update_fields=["is_active"])
    except Exception:
        pass


def create_portal_notification(
    library,
    member,
    title: str,
    message: str,
    notif_type: str = PortalNotification.TYPE_GENERAL,
    related_book=None,
    link_url: str = "",
) -> PortalNotification:
    """Create an in-app notification row for a Student, Teacher, or Library Member."""
    return PortalNotification.objects.create(
        library=library,
        member=member,
        title=title[:180],
        message=message,
        notif_type=notif_type,
        related_book=related_book,
        link_url=link_url[:255] if link_url else "",
    )


def notify_next_prebooking_for_book(library, book, request=None) -> Optional[BookPreBooking]:
    """
    Called when a copy of *book* at *library* is returned or added back to stock.
    Finds the oldest waiting pre-booking for that book, marks it READY, creates an
    in-app notification, and emails the student/member.
    """
    if library is None or book is None:
        return None
    if getattr(book, "available_copy_count", 0) <= 0:
        return None

    # Auto-expire any stale READY pre-bookings whose hold date has already passed
    today = date.today()
    BookPreBooking.objects.filter(
        library=library,
        book=book,
        status=BookPreBooking.STATUS_READY,
        expires_at__lt=today,
    ).update(status=BookPreBooking.STATUS_EXPIRED, updated_at=timezone.now())

    # If someone is already holding a READY reservation and only 1 copy came back, don't double-promise
    ready_count = BookPreBooking.objects.filter(
        library=library,
        book=book,
        status=BookPreBooking.STATUS_READY,
    ).count()
    if ready_count >= book.available_copy_count:
        return None

    next_booking = (
        BookPreBooking.objects.select_related("member", "book", "library")
        .filter(
            library=library,
            book=book,
            status=BookPreBooking.STATUS_PENDING,
        )
        .order_by("created_at")
        .first()
    )
    if next_booking is None:
        return None

    next_booking.status = BookPreBooking.STATUS_READY
    next_booking.notified_at = timezone.now()
    next_booking.expires_at = today + timedelta(days=3)
    next_booking.save(update_fields=["status", "notified_at", "expires_at", "updated_at"])

    member = next_booking.member
    if member.role == "student":
        target_path = reverse("portal:student_prebookings")
    elif member.role == "teacher":
        target_path = reverse("portal:teacher_prebookings")
    else:
        target_path = reverse("portal:member_prebookings")
    portal_url = request.build_absolute_uri(target_path) if request else target_path

    create_portal_notification(
        library=library,
        member=member,
        title=f"Pre-booked book available: {book.title}",
        message=(
            f'"{book.title}" is now back in stock at {library.library_name}. '
            f"Your hold is valid until {next_booking.expires_at.strftime('%d %b %Y')}."
        ),
        notif_type=PortalNotification.TYPE_PREBOOKING_READY,
        related_book=book,
        link_url=target_path,
    )

    try:
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification

        create_library_notification(
            library=library,
            title=f"Pre-Booking Ready: {book.title}",
            message=(
                f'Returned copy of "{book.title}" is now on hold for '
                f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                f"until {next_booking.expires_at.strftime('%d %b %Y')}."
            ),
            notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
            member=member,
            book=book,
            prebooking=next_booking,
            link_url=reverse("dashboard:notifications"),
        )
    except Exception:
        pass

    try:
        email_service.send_prebooking_available_email(next_booking, portal_url=portal_url)
    except Exception:
        pass

    return next_booking


def fulfill_prebooking_on_issue(library, book, member) -> None:
    """When a book is issued to *member*, mark any pending/ready prebooking as fulfilled."""
    if library is None or book is None or member is None:
        return
    BookPreBooking.objects.filter(
        library=library,
        book=book,
        member=member,
        status__in=(BookPreBooking.STATUS_READY, BookPreBooking.STATUS_PENDING),
    ).update(status=BookPreBooking.STATUS_FULFILLED, updated_at=timezone.now())
