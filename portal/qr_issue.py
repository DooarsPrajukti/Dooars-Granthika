"""Member scans the physical book QR; a librarian approves the pickup."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

from django.db import transaction as db_transaction
from django.db.models import Q
from django.utils import timezone

from books.models import BookCopy
from finance.models import Fine
from portal.models import BookPreBooking, QRIssueDesk
from transactions.models import Transaction, compute_due_schedule

PICKUP_APPROVAL_TTL_SECONDS = 15 * 60


def _extract_copy_id(raw_value: str) -> str:
    """Normalize raw QR/barcode/manual Book ID paste into the underlying copy/book identifier."""
    text = (raw_value or "").strip()
    if not text:
        return ""
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                candidate = parsed.get("copy_id") or parsed.get("book_id") or parsed.get("scan_value")
                if candidate:
                    return str(candidate).strip()
        except Exception:
            pass
    if "://" in text or "copy_id=" in text.lower():
        try:
            qs = parse_qs(urlparse(text).query if "://" in text else text.split("?", 1)[-1])
            for key in ("copy_id", "code", "id"):
                if qs.get(key):
                    return qs[key][0].strip()
        except Exception:
            pass
    text = re.sub(r"^(?:book\s*id|copy\s*id|id)\s*[:#-]*\s*", "", text, flags=re.IGNORECASE).strip()
    return text


def start_mobile_pickup(library, member, scanned_copy_id, booking_id=None):
    """Register an approval request after the member scans QR or submits Book ID via Use Code."""
    copy_id = _extract_copy_id(scanned_copy_id)
    if not copy_id:
        return None, "Scan the book QR/barcode or paste the Book ID and click Use Code."

    with db_transaction.atomic():
        copy = BookCopy.objects.select_for_update().select_related("book").filter(
            copy_id__iexact=copy_id,
            book__owner=library.user,
        ).first()

        # Fallback: if the member pasted their Book ISBN / Book PK / Reservation ID for their own ready reservation
        if not copy:
            ready_qs = BookPreBooking.objects.select_for_update().select_related(
                "book", "book_copy", "member"
            ).filter(
                library=library,
                member=member,
                status=BookPreBooking.STATUS_READY,
                book_copy__isnull=False,
            ).filter(
                Q(expires_at__isnull=True) | Q(expires_at__gte=date.today())
            )
            if booking_id:
                try:
                    ready_qs = ready_qs.filter(pk=int(booking_id))
                except (TypeError, ValueError):
                    pass
            norm_lower = copy_id.lower()
            matched_pb = None
            for cand in ready_qs:
                pb_code = f"pb-{cand.pk:06d}"
                book_isbn = (cand.book.isbn or "").strip().lower()
                if (
                    norm_lower in {pb_code, str(cand.pk), str(cand.book_id)}
                    or (book_isbn and norm_lower == book_isbn)
                ):
                    matched_pb = cand
                    break
            if matched_pb and matched_pb.book_copy and matched_pb.book_copy.status == BookCopy.Status.AVAILABLE:
                copy = matched_pb.book_copy

        if not copy or copy.status != BookCopy.Status.AVAILABLE:
            return None, "That Book ID / copy is not available in this library."

        bookings = BookPreBooking.objects.select_for_update().select_related(
            "book", "member"
        ).filter(
            library=library,
            member=member,
            book_copy=copy,
            status=BookPreBooking.STATUS_READY,
        ).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gte=date.today())
        ).order_by("created_at")
        booking = bookings.first()
        if not booking:
            return None, (
                "You do not have a confirmed pre-booking for this physical copy. "
                "Use the regular library issue desk."
            )
        if bookings.count() > 1:
            return None, (
                "More than one reservation is linked to this copy. "
                "Ask the library administrator to resolve it."
            )

        desk, _ = QRIssueDesk.objects.select_for_update().get_or_create(
            library=library
        )
        now = timezone.now()
        if (
            desk.pending_booking_id
            and desk.expires_at
            and desk.expires_at > now
            and not desk.consumed_at
        ):
            if desk.pending_booking_id != booking.pk:
                return None, (
                    "Another pickup is waiting for librarian approval. "
                    "Please wait or ask the librarian."
                )
            desk.expires_at = now + timedelta(seconds=PICKUP_APPROVAL_TTL_SECONDS)
            desk.save(update_fields=["expires_at", "updated_at"])
            return {
                "booking": booking,
                "copy": copy,
                "expires_at": desk.expires_at,
                "created": False,
                "retriggered": True,
            }, None

        desk.challenge_token = ""
        desk.pending_booking = booking
        desk.pending_copy = copy
        desk.expires_at = now + timedelta(seconds=PICKUP_APPROVAL_TTL_SECONDS)
        desk.consumed_at = None
        desk.save(update_fields=[
            "challenge_token",
            "pending_booking",
            "pending_copy",
            "expires_at",
            "consumed_at",
            "updated_at",
        ])
        return {
            "booking": booking,
            "copy": copy,
            "expires_at": desk.expires_at,
            "created": True,
            "retriggered": False,
        }, None


def approve_mobile_pickup(library, booking_id, approved_by):
    """Issue the reserved copy after the library administrator approves it."""
    with db_transaction.atomic():
        desk = QRIssueDesk.objects.select_for_update().select_related(
            "pending_booking__member",
            "pending_booking__book",
            "pending_copy__book",
        ).filter(library=library).first()
        now = timezone.now()
        if not desk or desk.consumed_at or not desk.pending_booking_id:
            return None, "There is no pickup waiting for approval."
        if desk.pending_booking_id != booking_id:
            return None, "This pickup request is no longer active. Refresh notifications and try again."
        if not desk.expires_at or desk.expires_at <= now:
            return None, "This pickup request expired. Ask the member to scan the book QR again."

        booking = BookPreBooking.objects.select_for_update().select_related(
            "member", "book"
        ).filter(
            pk=booking_id,
            library=library,
            status=BookPreBooking.STATUS_READY,
            book_copy_id=desk.pending_copy_id,
        ).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gte=date.today())
        ).first()
        member = booking.member if booking else None
        if not booking or not member:
            return None, "The reservation is no longer ready for pickup."
        if (
            member.status != "active"
            or member.owner_id != library.user_id
            or member.is_membership_expired
        ):
            return None, "The member account or membership is not eligible to borrow books."

        copy = BookCopy.objects.select_for_update().select_related("book").filter(
            pk=desk.pending_copy_id,
            book__owner=library.user,
            status=BookCopy.Status.AVAILABLE,
        ).first()
        if not copy or copy.pk != booking.book_copy_id or copy.book_id != booking.book_id:
            return None, "The reserved copy is no longer available."
        if Fine.objects.for_library(library).filter(
            status=Fine.STATUS_UNPAID
        ).filter(
            Q(transaction__member=member) | Q(member_id_snapshot=member.member_id)
        ).exists():
            return None, "The member must settle unpaid fines before borrowing this book."

        rules = getattr(library, "rules", None)
        if not rules:
            return None, "The library circulation rules are not configured."

        from subscriptions.features import role_has_portal_access
        if not role_has_portal_access(library, member.role):
            return None, "The member does not have access to this library portal."

        from transactions.views import _get_borrow_limit
        limit = _get_borrow_limit(library, member)
        loans = Transaction.objects.for_library(library).filter(
            member=member,
            status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE),
        )
        if loans.filter(due_date__lt=date.today()).exists():
            return None, "The member must resolve overdue books before borrowing another."
        if limit and loans.count() >= limit:
            return None, f"The member has reached the borrowing limit ({limit} books)."

        period = rules.borrowing_period if rules.borrowing_period is not None else 14
        issue_date = timezone.localdate()
        due_date, due_at = compute_due_schedule(issue_date, period, library=library)
        transaction = Transaction.objects.create(
            library=library,
            member=member,
            book=booking.book,
            book_copy=copy,
            issue_date=issue_date,
            due_date=due_date,
            due_at=due_at,
            loan_duration_days=period,
            fine_rate_per_day=rules.late_fine or 0,
            status=Transaction.STATUS_ISSUED,
            issued_by=(approved_by.get_full_name() or approved_by.get_username())[:150],
            notes=f"Librarian-approved QR pickup for pre-booking #{booking.pk}.",
        )

        copy.status = BookCopy.Status.BORROWED
        copy.borrowed_at = now
        copy.returned_at = None
        copy.save(update_fields=["status", "borrowed_at", "returned_at", "updated_at"])
        booking.status = BookPreBooking.STATUS_FULFILLED
        booking.save(update_fields=["status", "updated_at"])

        desk.consumed_at = now
        desk.challenge_token = ""
        desk.last_transaction = transaction
        desk.save(update_fields=[
            "consumed_at", "challenge_token", "last_transaction", "updated_at"
        ])

        return {
            "transaction": transaction,
            "booking": booking,
            "copy": copy,
            "member": member,
        }, None


def reject_mobile_pickup(library, booking_id):
    """Reject a pending pickup request and release its reservation."""
    with db_transaction.atomic():
        desk = QRIssueDesk.objects.select_for_update().filter(library=library).first()
        now = timezone.now()
        if not desk or desk.consumed_at or not desk.pending_booking_id:
            return None, "There is no pickup waiting for a decision."
        if desk.pending_booking_id != booking_id:
            return None, "This pickup request is no longer active. Refresh notifications and try again."
        if not desk.expires_at or desk.expires_at <= now:
            return None, "This pickup request expired. Ask the member to scan again."

        booking = BookPreBooking.objects.select_for_update().select_related(
            "member", "book", "book_copy"
        ).filter(
            pk=booking_id,
            library=library,
            status=BookPreBooking.STATUS_READY,
        ).first()
        if not booking:
            return None, "The reservation is no longer ready for pickup."

        booking.status = BookPreBooking.STATUS_CANCELLED
        booking.save(update_fields=["status", "updated_at"])
        desk.consumed_at = now
        desk.challenge_token = ""
        desk.save(update_fields=["consumed_at", "challenge_token", "updated_at"])
        return {
            "booking": booking,
            "copy": booking.book_copy,
            "member": booking.member,
        }, None
