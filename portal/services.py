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
from core.realtime import publish_live_update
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
            sent_ok = True
            if send_email and member.email:
                try:
                    sent_ok = bool(
                        email_service.send_portal_credentials_email(
                            member,
                            user.username,
                            raw_password,
                            library,
                            portal_url=portal_url,
                            synchronous=True,
                        )
                    )
                except Exception:
                    sent_ok = False
            return user, raw_password, sent_ok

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

    sent_ok = True
    if send_email and member.email:
        try:
            sent_ok = bool(
                email_service.send_portal_credentials_email(
                    member,
                    username,
                    raw_password,
                    library,
                    portal_url=portal_url,
                    synchronous=True,
                )
            )
        except Exception:
            sent_ok = False

    return user, raw_password, sent_ok


def sync_member_portal_status(member) -> None:
    """
    Synchronize portal login status with membership status.

    A closed General Member retains portal login access for membership
    renewal. Other inactive member statuses remain blocked.
    """
    if not getattr(member, "user_id", None):
        return
    try:
        user = member.user
        should_be_active = (
            member.status == "active"
            or (
                member.role == "general"
                and member.status == "membership_closed"
            )
        )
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
    notification = PortalNotification.objects.create(
        library=library,
        member=member,
        title=title[:180],
        message=message,
        notif_type=notif_type,
        related_book=related_book,
        link_url=link_url[:255] if link_url else "",
    )

    publish_live_update(
        library.pk,
        "notifications",
        "created",
        member_id=member.pk,
    )

    return notification


def expire_stale_prebookings(library, book) -> int:
    """Auto-expire any stale READY pre-bookings whose hold date has already passed."""
    if library is None or book is None:
        return 0
    expired_qs = BookPreBooking.objects.filter(
        library=library,
        book=book,
        status=BookPreBooking.STATUS_READY,
        expires_at__lt=date.today(),
    )

    affected_member_ids = list(
        expired_qs.values_list("member_id", flat=True).distinct()
    )

    updated_count = expired_qs.update(
        status=BookPreBooking.STATUS_EXPIRED,
        updated_at=timezone.now(),
    )

    if updated_count:
        publish_live_update(
            library.pk,
            "prebookings",
            "status_changed",
            member_ids=affected_member_ids,
        )

    return updated_count


def assign_copy_for_prebooking(
    library,
    book,
    *,
    prefer_available: bool = True,
    exclude_booking_pk: Optional[int] = None,
):
    """
    Pick an unreserved BookCopy for *book* at *library*.
    Prefers AVAILABLE copies; when *prefer_available* is False, falls back to
    an unreserved BORROWED copy so pending queue items still track a Book Copy ID.
    """
    if library is None or book is None:
        return None
    from books.models import BookCopy

    expire_stale_prebookings(library, book)

    reserved_qs = BookPreBooking.objects.filter(
        library=library,
        book=book,
        status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
        book_copy__isnull=False,
    )
    if exclude_booking_pk is not None:
        reserved_qs = reserved_qs.exclude(pk=exclude_booking_pk)
    reserved_ids = list(reserved_qs.values_list("book_copy_id", flat=True))

    base_qs = BookCopy.objects.filter(book=book).exclude(pk__in=reserved_ids).order_by("copy_id")
    copy = base_qs.filter(status=BookCopy.Status.AVAILABLE).first()
    if copy is not None or prefer_available:
        return copy
    return base_qs.filter(status=BookCopy.Status.BORROWED).first()


def notify_next_prebooking_for_book(
    library,
    book,
    request=None,
    returned_copy=None,
) -> Optional[BookPreBooking]:
    """
    Called when a copy of *book* at *library* is returned or added back to stock.
    Finds the oldest waiting pre-booking for that book, assigns the available copy,
    marks it READY, creates an in-app notification, and emails the student/member.
    """
    if library is None or book is None:
        return None
    if getattr(book, "available_copy_count", 0) <= 0:
        return None

    from books.models import BookCopy

    today = date.today()
    expire_stale_prebookings(library, book)

    # If someone is already holding a READY reservation and only 1 copy came back, don't double-promise
    ready_count = BookPreBooking.objects.filter(
        library=library,
        book=book,
        status=BookPreBooking.STATUS_READY,
    ).count()
    if ready_count >= book.available_copy_count:
        return None

    next_booking = (
        BookPreBooking.objects.select_related("member", "book", "book_copy", "library")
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

    assigned_copy = None
    if (
        returned_copy is not None
        and getattr(returned_copy, "book_id", None) == book.pk
        and getattr(returned_copy, "status", None) == BookCopy.Status.AVAILABLE
    ):
        already_ready_held = BookPreBooking.objects.filter(
            library=library,
            book=book,
            status=BookPreBooking.STATUS_READY,
            book_copy=returned_copy,
        ).exists()
        if not already_ready_held:
            assigned_copy = returned_copy

    if assigned_copy is None and next_booking.book_copy_id:
        candidate = next_booking.book_copy
        if candidate.status == BookCopy.Status.AVAILABLE and not BookPreBooking.objects.filter(
            library=library,
            book=book,
            status=BookPreBooking.STATUS_READY,
            book_copy=candidate,
        ).exclude(pk=next_booking.pk).exists():
            assigned_copy = candidate

    if assigned_copy is None:
        assigned_copy = assign_copy_for_prebooking(
            library,
            book,
            prefer_available=True,
            exclude_booking_pk=next_booking.pk,
        )

    affected_member_ids = {next_booking.member_id}

    if assigned_copy is not None:
        old_copy = next_booking.book_copy if next_booking.book_copy_id != assigned_copy.pk else None
        conflicting_pending = list(
            BookPreBooking.objects.filter(
                library=library,
                book=book,
                status=BookPreBooking.STATUS_PENDING,
                book_copy=assigned_copy,
            ).exclude(pk=next_booking.pk)
        )
        for other_pb in conflicting_pending:
            replacement = (
                old_copy
                if (old_copy is not None and old_copy.status == BookCopy.Status.BORROWED)
                else None
            )
            other_pb.book_copy = replacement
            other_pb.save(update_fields=["book_copy", "updated_at"])
            affected_member_ids.add(other_pb.member_id)
            old_copy = None

    next_booking.status = BookPreBooking.STATUS_READY
    next_booking.book_copy = assigned_copy
    next_booking.notified_at = timezone.now()
    next_booking.expires_at = today + timedelta(days=3)
    next_booking.save(update_fields=["status", "book_copy", "notified_at", "expires_at", "updated_at"])

    member = next_booking.member
    if member.role == "student":
        target_path = reverse("portal:student_prebookings")
    elif member.role == "teacher":
        target_path = reverse("portal:teacher_prebookings")
    else:
        target_path = reverse("portal:member_prebookings")
    portal_url = request.build_absolute_uri(target_path) if request else target_path

    copy_number_note = (
        f", Copy No. {assigned_copy.copy_number:03d}"
        if assigned_copy and assigned_copy.copy_number else ""
    )
    copy_note = (
        f" (Book ID: {assigned_copy.copy_id}{copy_number_note})"
        if assigned_copy else ""
    )
    create_portal_notification(
        library=library,
        member=member,
        title=f"Pre-booked book available: {book.title}",
        message=(
            f'"{book.title}"{copy_note} is now back in stock at {library.library_name}. '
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
                f'Returned copy of "{book.title}"{copy_note} is now on hold for '
                f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                f"until {next_booking.expires_at.strftime('%d %b %Y')}."
            ),
            notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
            member=member,
            book=book,
            book_copy=assigned_copy,
            prebooking=next_booking,
            link_url=reverse("dashboard:notifications"),
        )
    except Exception:
        pass

    try:
        email_service.send_prebooking_available_email(next_booking, portal_url=portal_url)
    except Exception:
        pass

    publish_live_update(
        library.pk,
        "prebookings",
        "status_changed",
        member_ids=list(affected_member_ids),
    )

    return next_booking


def fulfill_prebooking_on_issue(library, book, member, book_copy=None) -> None:
    """When a book is issued to *member*, mark any pending/ready prebooking as fulfilled."""
    if library is None or book is None or member is None:
        return
    matching_qs = BookPreBooking.objects.filter(
        library=library,
        book=book,
        member=member,
        status__in=(BookPreBooking.STATUS_READY, BookPreBooking.STATUS_PENDING),
    )
    matching_ids = list(matching_qs.values_list("pk", flat=True))
    if not matching_ids:
        return

    now = timezone.now()
    if book_copy is not None:
        matching_qs.filter(book_copy__isnull=True).update(
            book_copy=book_copy,
            status=BookPreBooking.STATUS_FULFILLED,
            updated_at=now,
        )
    BookPreBooking.objects.filter(pk__in=matching_ids).exclude(
        status=BookPreBooking.STATUS_FULFILLED
    ).update(status=BookPreBooking.STATUS_FULFILLED, updated_at=now)

    try:
        from dashboards.models import LibraryNotification

        LibraryNotification.objects.filter(
            library=library,
            prebooking_id__in=matching_ids,
            is_read=False,
        ).update(is_read=True)
    except Exception:
        pass

    publish_live_update(
        library.pk,
        "prebookings",
        "status_changed",
        member_id=member.pk,
    )


def _norm_catalog_text(value: str) -> str:
    """Normalize book titles and author names for punctuation-tolerant matching."""
    import re
    cleaned = re.sub(r"[^\w\u0980-\u09ff\s]", " ", (value or "").strip().lower())
    return " ".join(cleaned.split())


def _norm_isbn(value: str) -> str:
    import re
    return re.sub(r"[\s-]", "", (value or "").strip()).upper()


def _book_matches_acquisition_request(book, req) -> bool:
    """Return True if *book* satisfies *req* (normalized Title + Author, or exact ISBN)."""
    req_title = _norm_catalog_text(getattr(req, "title", ""))
    book_title = _norm_catalog_text(getattr(book, "title", ""))
    req_author = _norm_catalog_text(getattr(req, "author", ""))
    book_author = _norm_catalog_text(getattr(book, "author", ""))
    req_isbn = _norm_isbn(getattr(req, "isbn", ""))
    book_isbn = _norm_isbn(getattr(book, "isbn", ""))

    # Author check: whenever request specified an author, it must match the catalog author
    author_ok = True
    if req_author:
        if not book_author:
            author_ok = False
        elif req_author == book_author:
            author_ok = True
        else:
            req_tokens = set(req_author.split())
            book_tokens = set(book_author.split())
            author_ok = bool(req_tokens) and (
                req_tokens.issubset(book_tokens) or book_tokens.issubset(req_tokens)
            )

    if req_isbn and book_isbn and req_isbn == book_isbn and author_ok:
        return True

    if not req_title or not book_title:
        return False
    if req_title != book_title:
        return False
    return author_ok


def fulfill_acquisition_requests_for_book(book) -> int:
    """Auto-update matching open BookAcquisitionRequests when a Book is added to a library.

    Transitions matching pending/approved requests for the book's library to
    ``STATUS_ORDERED`` ("Ordered / Added"), records an automatic note, and
    sends direct in-app + email notifications to every requesting member.
    Uses an atomic status claim so concurrent or duplicate saves never notify twice.
    """
    if book is None or not getattr(book, "owner_id", None):
        return 0

    from accounts.models import Library
    from .models import BookAcquisitionRequest

    library = Library.objects.filter(user_id=book.owner_id).first()
    if library is None:
        return 0

    open_statuses = (
        BookAcquisitionRequest.STATUS_PENDING,
        BookAcquisitionRequest.STATUS_APPROVED,
    )
    candidates = list(
        BookAcquisitionRequest.objects.select_related("member", "member__user")
        .filter(library=library, status__in=open_statuses)
        .order_by("created_at")
    )
    if not candidates:
        return 0

    now = timezone.now()
    fulfilled_count = 0
    fulfilled_member_ids = []

    for req in candidates:
        if not _book_matches_acquisition_request(book, req):
            continue

        auto_note = f'Auto-updated: "{book.title}" by {book.author} is now in the library catalog.'
        if req.admin_note and req.admin_note.strip():
            new_note = f"{req.admin_note.strip()}\n{auto_note}"[:500]
        else:
            new_note = auto_note[:500]

        claimed = BookAcquisitionRequest.objects.filter(
            pk=req.pk,
            status__in=open_statuses,
        ).update(
            status=BookAcquisitionRequest.STATUS_ORDERED,
            admin_note=new_note,
            updated_at=now,
        )
        if not claimed:
            continue

        fulfilled_count += 1
        fulfilled_member_ids.append(req.member_id)
        req.status = BookAcquisitionRequest.STATUS_ORDERED
        req.admin_note = new_note

        member = req.member
        if member.role == "student":
            books_url = reverse("portal:student_books")
        elif member.role == "teacher":
            books_url = reverse("portal:teacher_books")
        else:
            books_url = reverse("portal:member_books")

        try:
            create_portal_notification(
                library=library,
                member=member,
                title=f"Requested Book Added: {book.title}"[:180],
                message=(
                    f'Your requested book "{book.title}" by {book.author} has been added to '
                    f"{library.library_name} and is now available in the catalog."
                ),
                notif_type=PortalNotification.TYPE_GENERAL,
                related_book=book,
                link_url=books_url,
            )
        except Exception:
            pass

        try:
            email_service.send_book_request_email(
                member,
                req,
                "added",
                detail=f'Author: {book.author}. Library: {library.library_name}.',
                link_url=books_url,
            )
        except Exception:
            pass

    if fulfilled_count:
        publish_live_update(
            library.pk,
            "acquisitions",
            "status_changed",
            member_ids=fulfilled_member_ids,
        )

    return fulfilled_count
