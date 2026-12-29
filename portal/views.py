"""
portal/views.py
===============
Views for Student Portal, Teacher Portal (+ Classrooms & Study Materials),
and Rural/Urban Library Member Portal (+ Cross-Library Search & Pre-Booking).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction as db_transaction
from django.db.models import Avg, Q, Count
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.models import Library
from books.models import Book, BookCopy, Category
from core import email_service
from core.realtime import publish_live_update
from core.models import OTPVerification
from core.otp_service import (
    issue_otp,
    verify_otp,
    mask_email,
    resolve_portal_member,
    check_otp_send_rate_limit,
    check_otp_verify_rate_limit,
    seconds_until_resend,
)
from core.security import get_client_ip, is_safe_redirect_url, sanitize_filename
from members.models import Member
from subscriptions.features import (
    PUBLIC_LIBRARY_TYPES,
    library_has_feature,
    portal_capabilities_for_library,
    role_has_portal_access,
)
from transactions.models import Transaction
from .forms import (
    AssignmentSubmissionForm,
    BookAcquisitionRequestForm,
    ClassroomAnnouncementForm,
    ClassroomAttendanceSessionForm,
    ClassroomForm,
    ClassroomQuestionForm,
    ClassroomResultAssessmentForm,
    ClassroomScheduleForm,
    ClearanceRequestForm,
    StudyMaterialForm,
)
from .models import (
    AssignmentSubmission,
    BookAcquisitionRequest,
    BookPreBooking,
    BookReview,
    Classroom,
    ClassroomAnnouncement,
    ClassroomAttendanceRecord,
    ClassroomAttendanceSession,
    ClassroomDiscussionComment,
    ClassroomEnrollment,
    ClassroomQuestion,
    ClassroomResultAssessment,
    ClassroomResultAuditLog,
    ClassroomResultMark,
    ClassroomResultSubject,
    ClassroomSchedule,
    ClassroomSubject,
    ClassroomTeacherAssignment,
    ClearanceRequest,
    ClearanceRequestAudit,
    PortalNotification,
    StudyMaterial,
)
from .classroom_services import (
    available_teachers_for_add_qs,
    build_student_result_card,
    commit_validated_result_updates,
    compute_assignment_status,
    default_academic_session,
    ensure_classroom_default_subject,
    find_matching_schedules_for_attendance,
    generate_result_excel_bytes,
    get_actor_subject_scope,
    get_classroom_role_flags,
    get_classroom_schedule_views,
    get_classroom_teachers_overview,
    get_classroom_topics_for_actor,
    get_student_attendance_context,
    get_teacher_attendance_context,
    get_teacher_attendance_overview_context,
    get_teacher_classrooms_queryset,
    get_teacher_overall_attendance_details_context,
    get_teacher_schedule_views,
    mark_schedule_status,
    parse_and_validate_result_excel,
    register_classroom_topic,
    reschedule_classroom_schedule,
    save_attendance_policy,
    save_classroom_attendance_session,
    sync_classroom_topics_from_text,
    teacher_can_manage_subject,
)
from finance.razorpay_config import get_razorpay_credentials
from .services import (
    assign_copy_for_prebooking,
    create_portal_notification,
    expire_stale_prebookings,
    get_portal_home_url_name,
    get_portal_login_path,
)


# ─────────────────────────────────────────────────────────────────────────────
# Access helpers & decorators
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_member_and_library(user):
    """Return (member, library) for a logged-in portal user, or (None, None)."""
    try:
        member = user.member_profile
        library = member.owner.library
        return member, library
    except Exception:
        return None, None


def _member_can_access_portal_login(member):
    """
    Active members can sign in normally.
    Closed General Members retain their existing portal login so they
    can submit a membership renewal request.
    """
    if member is None:
        return False

    if member.status == "active":
        return True

    if member.role == "general" and member.status == "membership_closed":
        try:
            if not member.user_id:
                return False

            user = member.user

            # Older closure logic disabled the linked User account.
            # Restore it so the existing member can request renewal.
            if not user.is_active:
                user.is_active = True
                user.save(update_fields=["is_active"])

            return True
        except Exception:
            return False

    return False


def _portal_base_ctx(member: Member, library: Library) -> dict:
    from members.id_card import build_member_card_verify_url
    notifs = PortalNotification.objects.filter(member=member, library=library)
    unread_count = notifs.filter(is_read=False).count()
    try:
        download_allowed = bool(library.member_settings.enable_member_id_download)
    except Exception:
        download_allowed = True
    return {
        "member": member,
        "library": library,
        "caps": portal_capabilities_for_library(library),
        "unread_notifications_count": unread_count,
        "recent_notifications": notifs[:6],
        "member_card_verify_url": build_member_card_verify_url(member),
        "portal_card_download_enabled": download_allowed,
    }


def _portal_required(expected_role: str):
    """
    Decorator enforcing:
      1. Authenticated user with linked active Member matching *expected_role*.
      2. Library type + active subscription plan permit that portal.
    """
    def decorator(view_fn):
        @wraps(view_fn)
        def wrapped(request, *args, **kwargs):
            login_url = get_portal_login_path(expected_role)
            if not request.user.is_authenticated:
                return redirect(f"{login_url}?next={request.path}")

            member, library = _resolve_member_and_library(request.user)
            if member is None or library is None:
                if request.user.is_superuser or request.user.is_staff or hasattr(request.user, "staff_profile"):
                    return redirect("superuser:dashboard")
                if hasattr(request.user, "library"):
                    return redirect("accounts:admin_dashboard")
                messages.error(request, "No portal profile is linked to this account.")
                return redirect(login_url)

            if member.role != expected_role:
                messages.info(request, "Redirected to your assigned portal.")
                return redirect(get_portal_home_url_name(member.role))

            if member.role == "general" and member.status == "membership_closed":
                if view_fn.__name__ != "member_dashboard":
                    messages.info(
                        request,
                        "Your membership is closed. Submit a renewal request to restore library access.",
                    )
                    return redirect("portal:member_dashboard")
            elif member.status != "active":
                logout(request)
                messages.error(request, "Your portal account is currently inactive. Contact your library administrator.")
                return redirect(login_url)

            # A closed General Member must retain access to the dashboard
            # to submit and track renewal, even if the library plan's
            # member_portal feature is currently unavailable.
            is_closed_member_dashboard = (
                member.role == "general"
                and member.status == "membership_closed"
                and view_fn.__name__ == "member_dashboard"
            )

            if (
                not is_closed_member_dashboard
                and not role_has_portal_access(library, expected_role)
            ):
                return render(
                    request,
                    "portal/portal_locked.html",
                    {
                        **_portal_base_ctx(member, library),
                        "expected_role": expected_role,
                    },
                    status=403,
                )

            request.portal_member = member
            request.portal_library = library
            return view_fn(request, *args, **kwargs)
        return wrapped
    return decorator


@login_required
def pickup_approval_pending(request):
    try:
        library = request.user.library
    except Exception:
        return JsonResponse({"success": False, "message": "Library staff access required."}, status=403)
    from .models import QRIssueDesk
    desk = QRIssueDesk.objects.select_related("pending_booking__member", "pending_copy__book").filter(library=library).first()
    requested_booking_id = request.GET.get("booking_id")
    if requested_booking_id and (
        not desk
        or desk.consumed_at
        or not desk.expires_at
        or desk.expires_at <= timezone.now()
        or str(desk.pending_booking_id) != str(requested_booking_id)
    ):
        try:
            req_pk = int(requested_booking_id)
        except (TypeError, ValueError):
            req_pk = None
        if req_pk:
            from dashboards.models import LibraryNotification
            from portal.qr_issue import PICKUP_APPROVAL_TTL_SECONDS
            booking = (
                BookPreBooking.objects.select_related("member", "book_copy", "book")
                .filter(
                    pk=req_pk,
                    library=library,
                    status=BookPreBooking.STATUS_READY,
                    book_copy__isnull=False,
                )
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gte=date.today()))
                .first()
            )
            if booking and LibraryNotification.objects.filter(
                library=library,
                prebooking=booking,
                notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
                link_url__contains=f"pickup_approval={booking.pk}",
            ).exists():
                desk, _ = QRIssueDesk.objects.get_or_create(library=library)
                desk.pending_booking = booking
                desk.pending_copy = booking.book_copy
                desk.expires_at = timezone.now() + timedelta(seconds=PICKUP_APPROVAL_TTL_SECONDS)
                desk.consumed_at = None
                desk.save(update_fields=[
                    "pending_booking",
                    "pending_copy",
                    "expires_at",
                    "consumed_at",
                    "updated_at",
                ])
                desk = QRIssueDesk.objects.select_related(
                    "pending_booking__member", "pending_copy__book"
                ).get(pk=desk.pk)

    if (
        not desk
        or not desk.pending_booking_id
        or not desk.pending_copy_id
        or desk.consumed_at
        or not desk.expires_at
        or desk.expires_at <= timezone.now()
    ):
        return JsonResponse({"success": True, "pending": False})
    version = f"{desk.pk}:{desk.updated_at.timestamp():.6f}:{desk.expires_at.timestamp():.6f}"
    response = {
        "success": True, "pending": True,
        "version": version,
        "booking_id": desk.pending_booking_id,
        "member": desk.pending_booking.member.full_name,
        "role": desk.pending_booking.member.get_role_display(),
        "book": desk.pending_copy.book.title,
        "copy_id": desk.pending_copy.copy_id,
        "reservation": f"PB-{desk.pending_booking_id:06d}",
        "expires_at": desk.expires_at.isoformat(),
    }
    return JsonResponse(response)


@login_required
@require_POST
def dismiss_pickup_popup(request):
    """Temporarily dismiss the active pickup popup without approving/rejecting, freeing the QR desk for next scans."""
    try:
        library = request.user.library
    except Exception:
        return JsonResponse({"success": False, "message": "Library staff access required."}, status=403)
    from .models import QRIssueDesk
    desk = QRIssueDesk.objects.filter(library=library).first()
    if desk and not desk.consumed_at:
        booking_id = request.POST.get("booking_id")
        if not booking_id or str(desk.pending_booking_id) == str(booking_id):
            desk.consumed_at = timezone.now()
            desk.save(update_fields=["consumed_at", "updated_at"])
    return JsonResponse({"success": True})


@login_required
@require_POST
def decide_pickup_request(request):
    """Approve or reject a pending mobile pickup request."""
    try:
        library = request.user.library
    except Exception:
        return HttpResponse("Library staff access required.", status=403)

    try:
        booking_id = int(request.POST.get("booking_id", ""))
    except (TypeError, ValueError):
        messages.error(request, "The pickup request is invalid. Refresh notifications and try again.")
        return redirect("dashboard:notifications")

    decision = (request.POST.get("decision") or "approve").strip().lower()
    if decision == "approve":
        from .qr_issue import approve_mobile_pickup
        result, error = approve_mobile_pickup(library, booking_id, request.user)
    elif decision == "reject":
        from .qr_issue import reject_mobile_pickup
        result, error = reject_mobile_pickup(library, booking_id)
    else:
        result, error = None, "Choose approve or reject for this pickup request."
    if error:
        messages.error(request, error)
        return redirect("dashboard:notifications")

    booking = result["booking"]
    member = result["member"]

    try:
        from dashboards.models import LibraryNotification
        LibraryNotification.objects.filter(
            library=library,
            prebooking=booking,
            notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
            link_url__contains=f"pickup_approval={booking.pk}",
        ).update(is_read=True, link_url=reverse("dashboard:notifications"))
        publish_live_update(library.pk, "notifications", "status_changed")
    except Exception:
        pass

    if decision == "approve":
        txn = result["transaction"]
        try:
            create_portal_notification(
                library=library,
                member=member,
                title=f"Book issued: {txn.book.title}",
                message=(
                    f"{txn.book.title} ({txn.book_copy.copy_id}) was issued after "
                    f"librarian approval. Please return it by {txn.due_date:%d %b %Y}."
                ),
                notif_type=PortalNotification.TYPE_GENERAL,
                related_book=txn.book,
                link_url=reverse(
                    "portal:student_loans" if member.role == "student"
                    else "portal:teacher_loans" if member.role == "teacher"
                    else "portal:member_loans"
                ),
            )
        except Exception:
            pass
        try:
            if member.email:
                email_service.send_book_issued_email(member, txn)
        except Exception:
            pass
        publish_live_update(library.pk, "transactions", "created", member_id=member.pk)
        messages.success(
            request,
            f'Pickup approved. "{txn.book.title}" ({txn.book_copy.copy_id}) was issued to {member.full_name}.',
        )
    else:
        try:
            create_portal_notification(
                library=library,
                member=member,
                title=f"Pickup request declined: {booking.book.title}",
                message=(
                    f"Your pickup request for {booking.book.title} was declined by "
                    "the librarian. Please contact the library for details."
                ),
                notif_type=PortalNotification.TYPE_GENERAL,
                related_book=booking.book,
                link_url=reverse(
                    "portal:student_prebookings" if member.role == "student"
                    else "portal:teacher_prebookings" if member.role == "teacher"
                    else "portal:member_prebookings"
                ),
            )
        except Exception:
            pass
        messages.success(
            request,
            f'Pickup request for "{booking.book.title}" was rejected. No book was issued.',
        )

    publish_live_update(library.pk, "prebookings", "status_changed", member_id=member.pk)
    return redirect("dashboard:notifications")


@login_required
@require_POST
def student_scan_issue_qr(request):
    """Portal user scans the physical copy QR to request librarian approval."""
    import json
    from django.core.cache import cache
    member, library = _resolve_member_and_library(request.user)
    if not member or not library or member.role not in ("student", "teacher", "general"):
        return JsonResponse({"success": False, "message": "An authenticated member portal account is required."}, status=403)
    if member.status != "active" or not role_has_portal_access(library, member.role):
        return JsonResponse({"success": False, "message": "Your account is not eligible to request a pickup."}, status=403)

    bucket = f"qr-issue-invalid:{request.user.pk}"
    attempts = cache.get(bucket, 0)
    if attempts >= 12:
        return JsonResponse({"success": False, "message": "Too many scan attempts. Wait a minute and try again."}, status=429)
    try:
        data = json.loads(request.body or b"{}")
    except (TypeError, ValueError):
        data = request.POST
    scanned_value = data.get("scan_value") or data.get("copy_id") or data.get("book_id") or ""
    booking_id = data.get("booking_id")
    from .qr_issue import start_mobile_pickup
    pickup, error = start_mobile_pickup(library, member, scanned_value, booking_id=booking_id)
    if error:
        cache.set(bucket, attempts + 1, 60)
        return JsonResponse({"success": False, "message": error}, status=400)
    cache.delete(bucket)

    booking = pickup["booking"]
    copy = pickup["copy"]
    try:
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification
        desk_url = (
            reverse("dashboard:admin_dashboard")
            + f"?pickup_approval={booking.pk}"
        )
        existing_qs = LibraryNotification.objects.filter(
            library=library,
            prebooking=booking,
            notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
            link_url__contains=f"pickup_approval={booking.pk}",
        )
        if not existing_qs.exists():
            create_library_notification(
                library=library,
                title=f"Pickup approval needed: {booking.book.title}",
                message=(
                    f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                    f"scanned reserved copy {copy.copy_id} for pre-booking "
                    f"PB-{booking.pk:06d}. Approve or reject it from the pickup popup."
                ),
                notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
                member=member,
                book=booking.book,
                book_copy=copy,
                prebooking=booking,
                link_url=desk_url,
            )
        elif pickup.get("retriggered"):
            existing_qs.update(is_read=False)
        publish_live_update(library.pk, "notifications", "status_changed")
    except Exception:
        pass

    return JsonResponse({
        "success": True,
        "stage": "awaiting_approval",
        "message": "Pickup request sent. The librarian will approve and issue your book.",
        "book": booking.book.title,
        "copy_id": copy.copy_id,
        "reservation": f"PB-{booking.pk:06d}",
        "expires_at": pickup["expires_at"].isoformat(),
    })


# ─────────────────────────────────────────────────────────────────────────────
# Portal entry, role-specific login, logout, password change & notifications
# ─────────────────────────────────────────────────────────────────────────────

def portal_home(request):
    """Route logged-in users to their dashboard, or redirect guests to the unified Sign In page."""
    if request.user.is_authenticated:
        member, _ = _resolve_member_and_library(request.user)
        if member:
            return redirect(get_portal_home_url_name(member.role))
        if request.user.is_superuser or request.user.is_staff or hasattr(request.user, "staff_profile"):
            return redirect("superuser:dashboard")
        if hasattr(request.user, "library"):
            return redirect("accounts:admin_dashboard")
    return redirect("accounts:signin")


@never_cache
def _handle_role_login(request, expected_role: str):
    """Shared passwordless Email-OTP login logic for Student (User ID + OTP), Teacher, and Member portals."""
    role_meta = {
        "student": {
            "title": "Student Portal",
            "subtitle": "Institution Students — Sign in with your Student ID & Email OTP",
            "badge": "Institution Student",
            "id_label": "Student ID",
            "id_placeholder": "Enter Student ID (e.g. DGABCST12261234)",
            "change_label": "← Change Student ID",
        },
        "teacher": {
            "title": "Teacher Portal",
            "subtitle": "Institution Faculty — Sign in with your Teacher / Member ID or Email ID & Email OTP",
            "badge": "Institution Teacher",
            "id_label": "Teacher / Member ID or Email ID",
            "id_placeholder": "Enter Teacher ID (e.g. DGABCTC12261234) or Email ID",
            "change_label": "← Change Teacher ID / Email",
        },
        "general": {
            "title": "Member Portal",
            "subtitle": "Rural & Urban Libraries — Sign in with your Member ID or Email ID & Email OTP",
            "badge": "Library Member",
            "id_label": "Member ID or Email ID",
            "id_placeholder": "Enter Member ID (e.g. DGFALMEM12261234) or Email ID",
            "change_label": "← Change Member ID / Email",
        },
    }[expected_role]

    if request.user.is_authenticated:
        member, _ = _resolve_member_and_library(request.user)
        if member:
            return redirect(get_portal_home_url_name(member.role))
        if request.user.is_superuser or request.user.is_staff or hasattr(request.user, "staff_profile"):
            return redirect("superuser:dashboard")
        if hasattr(request.user, "library"):
            return redirect("accounts:admin_dashboard")

    session_key = f"portal_login_pending_{expected_role}"
    pending = request.session.get(session_key)

    if request.method == "POST":
        action = request.POST.get("action")
        if not action:
            action = "verify_otp" if request.POST.get("otp_code") and pending else "send_otp"
        client_ip = get_client_ip(request)

        if action == "reset":
            request.session.pop(session_key, None)
            return redirect(get_portal_login_path(expected_role))

        if action == "resend_otp" and pending:
            member = Member.objects.select_related("user", "owner__library").filter(pk=pending.get("member_id")).first()
            if not _member_can_access_portal_login(member) or not pending.get("email"):
                request.session.pop(session_key, None)
                messages.error(request, "Session expired. Please enter your User ID or Email ID again.")
                return redirect(get_portal_login_path(expected_role))

            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
            )
            if wait > 0:
                messages.warning(request, f"Please wait {wait} seconds before requesting another OTP.")
                return render(
                    request,
                    "portal/portal_login.html",
                    {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
                )

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_PORTAL,
                identifier=pending["otp_identifier"],
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(
                    request,
                    "portal/portal_login.html",
                    {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
                )

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
                recipient_email=pending["email"],
                user=member.user,
                context_label=pending.get("otp_context") or role_meta["title"],
            )
            if otp_rec is None:
                messages.error(
                    request,
                    "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
                )
                return render(
                    request,
                    "portal/portal_login.html",
                    {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
                )

            pending["otp_id"] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh OTP has been sent to {pending['masked_email']}.")
            return render(
                request,
                "portal/portal_login.html",
                {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
            )

        if action == "verify_otp":
            if not pending:
                messages.error(request, "Please enter your User ID or Email ID first.")
                return redirect(get_portal_login_path(expected_role))

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(
                    request,
                    "portal/portal_login.html",
                    {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
                )

            otp_code = request.POST.get("otp_code", "").strip()
            remember = request.POST.get("remember_me")
            member = Member.objects.select_related("user", "owner__library").filter(pk=pending.get("member_id")).first()
            if not _member_can_access_portal_login(member):
                request.session.pop(session_key, None)
                messages.error(request, "Your portal account is inactive or not found.")
                return redirect(get_portal_login_path(expected_role))

            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
                code=otp_code,
                otp_id=pending.get("otp_id"),
                expected_user=member.user,
            )
            if not ok:
                messages.error(request, err)
                return render(
                    request,
                    "portal/portal_login.html",
                    {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
                )

            user = member.user
            if user is None:
                from .services import provision_portal_account
                user, _, _ = provision_portal_account(member, library=member.owner.library, send_email=False)
            if user is None or not user.is_active:
                request.session.pop(session_key, None)
                messages.error(request, "Unable to sign in. Contact your library administrator.")
                return redirect(get_portal_login_path(expected_role))

            request.session.pop(session_key, None)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            request.session.set_expiry(timedelta(days=7) if remember else 0)
            try:
                email_service.send_login_confirmation_email(
                    pending["email"],
                    username=user.username,
                    display_name=member.full_name,
                    account_label=role_meta["title"],
                    ip_address=client_ip,
                )
            except Exception:
                pass
            messages.success(request, f"Welcome back, {member.full_name}!")
            return redirect(get_portal_home_url_name(member.role))

        # Step 1: Resolve User ID or Email ID and send OTP
        identifier = (request.POST.get("username") or "").strip()
        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_PORTAL,
            identifier=f"{expected_role}:{identifier}",
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(
                request,
                "portal/portal_login.html",
                {"expected_role": expected_role, "role_meta": role_meta, "pending": pending},
            )

        member, lookup_err = resolve_portal_member(identifier, expected_role)
        if member is None:
            messages.error(request, lookup_err)
        elif member.role != expected_role:
            role_label = member.get_role_display()
            messages.error(
                request,
                f"This login belongs to a {role_label} account. Please use the matching portal login.",
            )
        elif not _member_can_access_portal_login(member):
            messages.error(request, "Your account is inactive. Contact your library administrator.")
        else:
            recipient_email = (member.email or (member.user.email if member.user else "") or "").strip()
            if not recipient_email:
                messages.error(request, "No email address is registered on your profile to receive OTP.")
            else:
                lib = getattr(member.owner, "library", None)
                lib_name = lib.library_name if lib else ""
                otp_context = f"{lib_name} ({role_meta['title']})" if lib_name else role_meta["title"]
                otp_identifier = f"{expected_role}:{member.pk}:{recipient_email.lower()}"
                otp_rec, _ = issue_otp(
                    scope=OTPVerification.SCOPE_PORTAL,
                    purpose=OTPVerification.PURPOSE_LOGIN,
                    identifier=otp_identifier,
                    recipient_email=recipient_email,
                    user=member.user,
                    context_label=otp_context,
                )
                if otp_rec is None:
                    messages.error(
                        request,
                        "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
                    )
                else:
                    pending = {
                        "member_id": member.pk,
                        "email": recipient_email.lower(),
                        "otp_identifier": otp_identifier,
                        "display_identifier": identifier,
                        "library_name": lib_name,
                        "otp_context": otp_context,
                        "masked_email": mask_email(recipient_email),
                        "otp_id": otp_rec.pk,
                    }
                    request.session[session_key] = pending
                    messages.success(request, f"A 6-digit login OTP has been sent to {pending['masked_email']}.")

    return render(
        request,
        "portal/portal_login.html",
        {
            "expected_role": expected_role,
            "role_meta": role_meta,
            "pending": pending,
        },
    )


def student_login(request):
    if request.user.is_authenticated:
        return portal_home(request)
    return redirect("accounts:signin")


def teacher_login(request):
    if request.user.is_authenticated:
        return portal_home(request)
    return redirect("accounts:signin")


def member_login(request):
    if request.user.is_authenticated:
        return portal_home(request)
    return redirect("accounts:signin")


@require_POST
@never_cache
def portal_logout(request):
    logout(request)
    messages.success(request, "Signed out of portal.")
    response = redirect("/?signed_out=1")
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


@login_required
def portal_library_logo(request):
    """Serve the authenticated portal member's specific library logo (or site logo fallback)."""
    _, library = _resolve_member_and_library(request.user)
    if library is not None and library.library_logo:
        logo_bytes = bytes(library.library_logo)
        if logo_bytes:
            mime = (library.library_logo_mime or "image/png").strip() or "image/png"
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                mime = "application/octet-stream"
            resp = HttpResponse(logo_bytes, content_type=mime)
            resp["Cache-Control"] = "private, max-age=300"
            resp["X-Content-Type-Options"] = "nosniff"
            return resp
    from core.views import site_logo_view
    return site_logo_view(request)


@login_required
def portal_member_photo(request):
    """Serve the authenticated portal member's own stored profile photo."""
    member, _ = _resolve_member_and_library(request.user)
    if member is None or member.photo is None:
        return HttpResponse(status=404)

    photo_bytes = bytes(member.photo)
    if not photo_bytes:
        return HttpResponse(status=404)

    mime = (member.photo_mime_type or "image/jpeg").strip() or "image/jpeg"
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        mime = "image/jpeg"

    etag = (
        f'"{int(member.updated_at.timestamp())}"'
        if getattr(member, "updated_at", None)
        else f'"{len(photo_bytes)}"'
    )
    if request.META.get("HTTP_IF_NONE_MATCH") == etag:
        return HttpResponse(status=304)

    resp = HttpResponse(photo_bytes, content_type=mime)
    resp["ETag"] = etag
    resp["Cache-Control"] = "private, max-age=0, must-revalidate"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@login_required
def portal_change_password(request):
    member, library = _resolve_member_and_library(request.user)
    if member is None or library is None:
        return redirect("accounts:signin")

    if request.method == "POST":
        current_pw = request.POST.get("current_password") or ""
        new_pw = request.POST.get("new_password") or ""
        confirm_pw = request.POST.get("confirm_password") or ""

        if not request.user.check_password(current_pw):
            messages.error(request, "Current password is incorrect.")
        elif new_pw != confirm_pw:
            messages.error(request, "New passwords do not match.")
        else:
            try:
                validate_password(new_pw, user=request.user)
            except DjangoValidationError as exc:
                for err in exc.messages:
                    messages.error(request, err)
            else:
                request.user.set_password(new_pw)
                request.user.save()
                update_session_auth_hash(request, request.user)
                try:
                    from core.email_service import send_password_change_confirmation_email
                    send_password_change_confirmation_email(request.user, context_label=library.library_name)
                except Exception:
                    pass
                messages.success(request, "Password updated successfully.")
                return redirect(get_portal_home_url_name(member.role))

    return render(
        request,
        "portal/change_password.html",
        _portal_base_ctx(member, library),
    )


def _safe_portal_next_url(request, candidate: str, fallback: str) -> str:
    """Resolve a safe redirect target that never routes users to internal live-fragment endpoints."""
    live_fragment_path = reverse("portal:notifications_live_fragment")
    for target in (candidate, request.META.get("HTTP_REFERER", "")):
        raw = (target or "").strip()
        if not raw or not is_safe_redirect_url(request, raw):
            continue
        parsed = urlsplit(raw)
        if parsed.path.rstrip("/") == live_fragment_path.rstrip("/"):
            continue
        return raw
    return fallback


@login_required
@require_POST
def mark_notification_read(request, pk):
    member, library = _resolve_member_and_library(request.user)
    if member is None or library is None:
        return redirect("portal:portal_home")
    notif = get_object_or_404(
        PortalNotification,
        pk=pk,
        member=member,
        library=library,
    )
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])

        publish_live_update(
            library.pk,
            "notifications",
            "status_changed",
            member_id=member.pk,
        )
    fallback = reverse(get_portal_home_url_name(member.role))
    candidate = request.POST.get("next") or notif.link_url or fallback
    next_url = _safe_portal_next_url(request, candidate, fallback)
    return redirect(next_url)


@login_required
@require_POST
def mark_portal_notifications_seen(request):
    """Mark visible portal bell notifications as read without navigating away."""
    member, library = _resolve_member_and_library(request.user)
    if member is None or library is None:
        return JsonResponse({"ok": False}, status=403)

    notification_id = request.POST.get("notification_id", "").strip()
    unread = PortalNotification.objects.filter(
        member=member,
        library=library,
        is_read=False,
    )
    if notification_id:
        try:
            updated = unread.filter(pk=int(notification_id)).update(is_read=True)
        except (TypeError, ValueError):
            updated = 0
    else:
        visible_ids = list(unread.order_by("-created_at").values_list("pk", flat=True)[:6])
        updated = unread.filter(pk__in=visible_ids).update(is_read=True) if visible_ids else 0

    if updated:
        publish_live_update(
            library.pk,
            "notifications",
            "status_changed",
            member_id=member.pk,
        )

    unread_count = PortalNotification.objects.filter(
        member=member,
        library=library,
        is_read=False,
    ).count()
    return JsonResponse({"ok": True, "marked": updated, "unread_count": unread_count})


@login_required
@require_POST
def mark_all_notifications_read(request):
    member, library = _resolve_member_and_library(request.user)
    if member is None:
        return redirect("portal:portal_home")
    updated_count = PortalNotification.objects.filter(
        member=member,
        library=library,
        is_read=False,
    ).update(is_read=True)

    if updated_count:
        publish_live_update(
            library.pk,
            "notifications",
            "status_changed",
            member_id=member.pk,
        )

    messages.success(request, "All notifications marked as read.")
    fallback = reverse(get_portal_home_url_name(member.role))
    candidate = request.POST.get("next") or fallback
    next_url = _safe_portal_next_url(request, candidate, fallback)
    return redirect(next_url)


# ─────────────────────────────────────────────────────────────────────────────
@login_required
@never_cache
def portal_notifications_live_fragment(request):
    member, library = _resolve_member_and_library(request.user)

    if member is None or library is None:
        return HttpResponse(status=403)

    fallback_home = reverse(get_portal_home_url_name(member.role))
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.GET.get("fragment") == "1"
    if not is_ajax:
        return redirect(fallback_home)

    context = _portal_base_ctx(member, library)
    context["notif_next_url"] = _safe_portal_next_url(request, "", fallback_home)

    return render(
        request,
        "portal/partials/notifications_live_fragment.html",
        context,
    )

# Shared query helpers (Books, Loans, Pre-Bookings)
# ─────────────────────────────────────────────────────────────────────────────

def _annotate_books_for_portal(library: Library, member: Member, query: str = "", availability: str = "", category_id: str = ""):
    books_qs = (
        Book.objects.filter(owner=library.user)
        .select_related("category")
        .annotate(
            dyn_total=Count("copies", distinct=True),
            dyn_available=Count("copies", filter=Q(copies__status=BookCopy.Status.AVAILABLE), distinct=True),
            dyn_borrowed=Count("copies", filter=Q(copies__status=BookCopy.Status.BORROWED), distinct=True),
            avg_rating=Avg("reviews__rating"),
            review_count=Count("reviews", distinct=True),
        )
        .order_by("title")
    )

    if query:
        books_qs = books_qs.filter(
            Q(title__icontains=query) | Q(author__icontains=query) | Q(isbn__icontains=query)
        )
    if category_id and category_id.isdigit():
        books_qs = books_qs.filter(category_id=int(category_id))

    if availability == "available":
        books_qs = books_qs.filter(dyn_available__gt=0)
    elif availability == "rented":
        books_qs = books_qs.filter(dyn_available=0, dyn_borrowed__gt=0)

    active_prebookings = {
        pb.book_id: pb
        for pb in BookPreBooking.objects.filter(
            library=library,
            member=member,
            status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
        )
    }

    items = list(books_qs)
    for b in items:
        b.portal_total = b.dyn_total
        b.portal_available = b.dyn_available
        b.portal_rented = b.dyn_borrowed
        b.member_prebooking = active_prebookings.get(b.pk)
    return items


def _loans_with_time_period(library: Library, member: Member):
    Transaction.sync_overdue_for_library(library)
    today = date.today()
    txns = list(
        Transaction.objects.for_library(library)
        .filter(member=member)
        .select_related("book", "book_copy")
        .order_by("-issue_date", "-created_at")
    )
    active_loans = []
    history_loans = []
    for txn in txns:
        if txn.status in (Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE):
            delta = (txn.due_date - today).days
            txn.days_remaining = max(0, delta)
            txn.overdue_days_count = max(0, -delta)
            active_loans.append(txn)
        else:
            history_loans.append(txn)
    return active_loans, history_loans


@db_transaction.atomic
def _place_prebooking_action(request, member: Member, library: Library, book_id: int, redirect_url_name: str):
    if not library_has_feature(library, "advance_booking"):
        messages.error(request, "Book pre-booking is not enabled on your library's subscription plan.")
        return redirect(redirect_url_name)
    if member.is_membership_expired:
        messages.error(
            request,
            f"Your library membership expired on {member.membership_expires_at.strftime('%d %b %Y')}. Renew your membership to pre-book books.",
        )
        return redirect(redirect_url_name)

    book = get_object_or_404(Book.objects.select_for_update(), pk=book_id, owner=library.user)
    if member.owner_id != library.user_id or member.status != "active":
        messages.error(request, "Your account is not eligible to pre-book books.")
        return redirect(redirect_url_name)
    from finance.models import Fine
    from transactions.models import Transaction
    from transactions.views import _get_borrow_limit
    if Fine.objects.for_library(library).filter(status=Fine.STATUS_UNPAID).filter(
        Q(transaction__member=member) | Q(member_id_snapshot=member.member_id)
    ).exists():
        messages.error(request, "Please settle your unpaid fines before pre-booking a book.")
        return redirect(redirect_url_name)
    active_loans = Transaction.objects.for_library(library).filter(
        member=member, status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE)
    ).count()
    borrow_limit = _get_borrow_limit(library, member)
    active_holds = BookPreBooking.objects.filter(
        library=library, member=member, status=BookPreBooking.STATUS_READY,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gte=date.today())).count()
    if borrow_limit and active_loans + active_holds >= borrow_limit:
        messages.error(request, f"Your borrowing limit ({borrow_limit} books) has been reached.")
        return redirect(redirect_url_name)
    existing = BookPreBooking.objects.filter(
        library=library,
        book=book,
        member=member,
        status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
    ).first()
    if existing:
        messages.info(request, f'You already have an active pre-booking for "{book.title}".')
        return redirect(redirect_url_name)

    expire_stale_prebookings(library, book)
    available_now = book.available_copy_count > 0
    ready_count = BookPreBooking.objects.filter(
        library=library, book=book, status=BookPreBooking.STATUS_READY
    ).count()

    if available_now and ready_count < book.available_copy_count:
        assigned_copy = assign_copy_for_prebooking(library, book, prefer_available=True)
        expires_at = date.today() + timedelta(days=3)
        pb = BookPreBooking.objects.create(
            library=library,
            book=book,
            book_copy=assigned_copy,
            member=member,
            status=BookPreBooking.STATUS_READY,
            notified_at=timezone.now(),
            expires_at=expires_at,
            notes=(request.POST.get("notes") or "").strip(),
        )
        copy_note = f" (Book ID: {assigned_copy.copy_id})" if assigned_copy else ""
        create_portal_notification(
            library=library,
            member=member,
            title=f"Pre-booking ready: {book.title}",
            message=f'"{book.title}"{copy_note} is available at {library.library_name}. Hold valid until {expires_at.strftime("%d %b %Y")}.',
            notif_type=PortalNotification.TYPE_PREBOOKING_READY,
            related_book=book,
            link_url=reverse(redirect_url_name),
        )
        try:
            email_service.send_prebooking_available_email(
                pb, portal_url=request.build_absolute_uri(reverse(redirect_url_name))
            )
        except Exception:
            pass
        try:
            from dashboards.models import LibraryNotification
            from dashboards.services import create_library_notification

            create_library_notification(
                library=library,
                title=f"New Pre-Booking ({member.get_role_display()}): {book.title}",
                message=(
                    f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                    f'pre-booked "{book.title}"{copy_note} — Ready for Pickup until {expires_at.strftime("%d %b %Y")}.'
                ),
                notif_type=LibraryNotification.TYPE_PREBOOKING,
                member=member,
                book=book,
                book_copy=assigned_copy,
                prebooking=pb,
                link_url=reverse("dashboard:notifications"),
            )
        except Exception:
            pass
        messages.success(request, f'"{book.title}"{copy_note} is currently in stock and reserved for you until {expires_at.strftime("%d %b %Y")}.')
    else:
        assigned_copy = assign_copy_for_prebooking(library, book, prefer_available=False)
        pb = BookPreBooking.objects.create(
            library=library,
            book=book,
            book_copy=assigned_copy,
            member=member,
            status=BookPreBooking.STATUS_PENDING,
            notes=(request.POST.get("notes") or "").strip(),
        )
        copy_note = f" (Book ID: {assigned_copy.copy_id})" if assigned_copy else ""
        create_portal_notification(
            library=library,
            member=member,
            title=f"Pre-booking queued: {book.title}",
            message=f'You will be notified in-app and by email when "{book.title}"{copy_note} is returned at {library.library_name}.',
            notif_type=PortalNotification.TYPE_PREBOOKING_CONFIRMED,
            related_book=book,
            link_url=reverse(redirect_url_name),
        )
        try:
            from dashboards.models import LibraryNotification
            from dashboards.services import create_library_notification

            create_library_notification(
                library=library,
                title=f"New Pre-Booking ({member.get_role_display()}): {book.title}",
                message=(
                    f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                    f'placed a pre-booking request for "{book.title}"{copy_note} (Waiting in Queue).'
                ),
                notif_type=LibraryNotification.TYPE_PREBOOKING,
                member=member,
                book=book,
                book_copy=assigned_copy,
                prebooking=pb,
                link_url=reverse("dashboard:notifications"),
            )
        except Exception:
            pass
        messages.success(
            request,
            f'Pre-booking placed for "{book.title}"{copy_note}. You will be notified in-app and by email as soon as a copy is returned.',
        )
    try:
        email_service.send_prebooking_confirmation_email(
            pb,
            portal_url=request.build_absolute_uri(reverse(redirect_url_name)),
        )
    except Exception:
        pass

    publish_live_update(
        library.pk,
        "prebookings",
        "created",
        member_id=member.pk,
    )

    return redirect(redirect_url_name)


def _cancel_prebooking_action(request, member: Member, library: Library, pk: int, redirect_url_name: str):
    pb = get_object_or_404(BookPreBooking, pk=pk, member=member, library=library)
    if pb.status in (BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY):
        pb.status = BookPreBooking.STATUS_CANCELLED
        pb.save(update_fields=["status", "updated_at"])
        try:
            from dashboards.models import LibraryNotification
            from dashboards.services import create_library_notification

            create_library_notification(
                library=library,
                title=f"Pre-Booking Cancelled: {pb.book.title}",
                message=(
                    f"{member.full_name} ({member.get_role_display()} · {member.member_id}) "
                    f'cancelled their pre-booking for "{pb.book.title}".'
                ),
                notif_type=LibraryNotification.TYPE_PREBOOKING_CANCELLED,
                member=member,
                book=pb.book,
                prebooking=pb,
                link_url=reverse("dashboard:notifications"),
            )
        except Exception:
            pass

        try:
            email_service.send_prebooking_cancelled_email(pb)
        except Exception:
            pass

        publish_live_update(
            library.pk,
            "prebookings",
            "status_changed",
            member_id=member.pk,
        )

        messages.info(request, f'Pre-booking for "{pb.book.title}" cancelled.')
    return redirect(redirect_url_name)


# ─────────────────────────────────────────────────────────────────────────────
# STUDENT PORTAL (Institution only)
# ─────────────────────────────────────────────────────────────────────────────

@_portal_required("student")
def student_dashboard(request):
    member = request.portal_member
    library = request.portal_library
    active_loans, history_loans = _loans_with_time_period(library, member)
    enrollments = (
        ClassroomEnrollment.objects.filter(student=member, classroom__library=library, classroom__is_active=True)
        .select_related("classroom", "classroom__teacher")
    )
    prebookings = BookPreBooking.objects.filter(
        member=member, library=library, status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY)
    ).select_related("book")
    recent_materials = (
        StudyMaterial.objects.filter(classroom__enrollments__student=member, classroom__library=library)
        .select_related("classroom", "teacher")
        .distinct()
        .order_by("-created_at")[:6]
    )

    return render(
        request,
        "portal/student/dashboard.html",
        {
            **_portal_base_ctx(member, library),
            "active_loans": active_loans,
            "history_count": len(history_loans),
            "enrollments": enrollments,
            "prebookings": prebookings,
            "recent_materials": recent_materials,
        },
    )


@_portal_required("student")
def student_books(request):
    member = request.portal_member
    library = request.portal_library
    q = (request.GET.get("q") or "").strip()
    availability = (request.GET.get("availability") or "").strip()
    category_id = (request.GET.get("category") or "").strip()

    books = _annotate_books_for_portal(library, member, q, availability, category_id)
    categories = Category.objects.filter(owner=library.user).order_by("name")
    return render(
        request,
        "portal/student/books.html",
        {
            **_portal_base_ctx(member, library),
            "books": books,
            "categories": categories,
            "q": q,
            "availability": availability,
            "selected_category": category_id,
        },
    )


@_portal_required("student")
def student_loans(request):
    member = request.portal_member
    library = request.portal_library
    active_loans, history_loans = _loans_with_time_period(library, member)
    return render(
        request,
        "portal/student/loans.html",
        {
            **_portal_base_ctx(member, library),
            "active_loans": active_loans,
            "history_loans": history_loans,
        },
    )


@_portal_required("student")
def student_prebookings(request):
    member = request.portal_member
    library = request.portal_library
    prebookings = (
        BookPreBooking.objects.filter(member=member, library=library)
        .select_related("book", "book_copy")
        .order_by("-created_at")
    )
    return render(
        request,
        "portal/student/prebookings.html",
        {
            **_portal_base_ctx(member, library),
            "prebookings": prebookings,
        },
    )


@_portal_required("student")
@require_POST
def student_prebook_book(request, book_id):
    return _place_prebooking_action(
        request, request.portal_member, request.portal_library, book_id, "portal:student_prebookings"
    )


@_portal_required("student")
@require_POST
def student_cancel_prebooking(request, pk):
    return _cancel_prebooking_action(
        request, request.portal_member, request.portal_library, pk, "portal:student_prebookings"
    )


@_portal_required("student")
def student_classrooms(request):
    member = request.portal_member
    library = request.portal_library
    enrollments = (
        ClassroomEnrollment.objects.filter(student=member, classroom__library=library, classroom__is_active=True)
        .select_related("classroom", "classroom__teacher")
        .prefetch_related("classroom__teacher_assignments__teacher", "classroom__teacher_assignments__subject")
        .order_by("-enrolled_at")
    )
    return render(
        request,
        "portal/student/classrooms.html",
        {
            **_portal_base_ctx(member, library),
            "enrollments": enrollments,
        },
    )


@_portal_required("student")
def student_classroom_detail(request, pk):
    member = request.portal_member
    library = request.portal_library
    classroom = get_object_or_404(Classroom, pk=pk, library=library, is_active=True)
    get_object_or_404(ClassroomEnrollment, classroom=classroom, student=member)

    valid_tabs = {
        "overview", "materials", "assignments", "schedule", "attendance",
        "discussions", "questions", "announcements", "results", "classmates",
    }
    requested_tab = (request.GET.get("tab") or "overview").strip().lower()
    if requested_tab == "questions":
        requested_tab = "discussions"
    active_tab = requested_tab if requested_tab in valid_tabs else "overview"

    if active_tab == "assignments" and not classroom.allow_submit_assignments:
        return HttpResponseForbidden("Assignment submission is disabled for this classroom.")
    if active_tab == "discussions" and not classroom.allow_ask_questions:
        return HttpResponseForbidden("Discussions and asking questions are disabled for this classroom.")
    if active_tab == "announcements" and not classroom.allow_view_announcements:
        return HttpResponseForbidden("Viewing announcements is disabled for this classroom.")
    if active_tab == "classmates" and not classroom.allow_view_classmates:
        return HttpResponseForbidden("Viewing classmates is disabled for this classroom.")

    classroom_subjects = list(classroom.subjects.order_by("name"))
    teacher_assignments = list(
        classroom.teacher_assignments.select_related("teacher", "subject").order_by("-is_class_teacher", "teacher__first_name")
    )

    # ── Study Materials (search, subject & category/type filter) ─────────────
    mat_q = (request.GET.get("q") or "").strip()
    mat_type = (request.GET.get("mtype") or "").strip()
    mat_subj = (request.GET.get("subj") or "").strip()
    materials_qs = classroom.materials.select_related("teacher", "subject").order_by("-created_at")
    recent_materials = list(materials_qs[:5])
    if mat_q:
        materials_qs = materials_qs.filter(Q(title__icontains=mat_q) | Q(description__icontains=mat_q) | Q(file_name__icontains=mat_q))
    if mat_type:
        materials_qs = materials_qs.filter(material_type=mat_type)
    if mat_subj and mat_subj.isdigit():
        materials_qs = materials_qs.filter(subject_id=int(mat_subj))
    materials = list(materials_qs)

    # ── Assignments (strictly gated by allow_submit_assignments) ─────────────
    assignments = []
    pending_assignments = []
    submission_form = None
    if classroom.allow_submit_assignments:
        raw_assignments = list(
            classroom.materials.filter(material_type=StudyMaterial.TYPE_ASSIGNMENT)
            .select_related("teacher", "subject")
            .order_by("-created_at")
        )
        submissions_by_material = {
            sub.material_id: sub
            for sub in AssignmentSubmission.objects.filter(classroom=classroom, student=member).select_related("evaluated_by")
        }
        for item in raw_assignments:
            sub = submissions_by_material.get(item.pk)
            st_code, st_label = compute_assignment_status(item, sub)
            item.student_submission = sub
            item.effective_status_code = st_code
            item.effective_status_label = st_label
            assignments.append(item)
            if sub is None:
                pending_assignments.append(item)
        submission_form = AssignmentSubmissionForm()

    # ── Class Schedule (Daily & Weekly + Subject Filter for enrolled student) ─
    schedule_view_mode = (request.GET.get("sview") or "daily").strip().lower()
    schedule_date_str = (request.GET.get("sdate") or "").strip()
    schedule_subj = (request.GET.get("ssubj") or "").strip()
    schedule_ctx = get_classroom_schedule_views(
        classroom,
        view_mode=schedule_view_mode,
        ref_date_str=schedule_date_str,
        subject_id=schedule_subj,
    )

    # ── Discussions / Ask Questions (strictly gated by allow_ask_questions) ──
    discussions = []
    question_form = None
    disc_subj = (request.GET.get("dsubj") or "").strip()
    if classroom.allow_ask_questions:
        disc_qs = (
            classroom.questions.filter(is_hidden=False)
            .select_related("student", "subject", "replied_by")
            .prefetch_related("comments__author")
            .order_by("-is_pinned", "-created_at")
        )
        if disc_subj and disc_subj.isdigit():
            disc_qs = disc_qs.filter(subject_id=int(disc_subj))
        discussions = list(disc_qs)
        question_form = ClassroomQuestionForm(classroom=classroom)

    # ── Announcements (only Published, strictly gated by allow_view_announcements)
    announcements = []
    if classroom.allow_view_announcements:
        now_dt = timezone.now()
        announcements = list(
            classroom.announcements.filter(status=ClassroomAnnouncement.STATUS_PUBLISHED)
            .filter(Q(published_at__isnull=True) | Q(published_at__lte=now_dt))
            .select_related("author")
            .order_by("-is_pinned", "-published_at", "-created_at")
        )

    # ── My Results (strictly Published results for THIS student only) ─────────
    published_assessments = list(
        classroom.result_assessments.filter(status=ClassroomResultAssessment.STATUS_PUBLISHED)
        .prefetch_related("subjects__classroom_subject")
        .order_by("-publication_date", "-published_at", "-created_at")
    )
    student_results = [build_student_result_card(assess, member) for assess in published_assessments]

    # ── Classmates (strictly gated by allow_view_classmates) ─────────────────
    classmates = []
    if classroom.allow_view_classmates:
        classmates = list(
            classroom.enrollments.select_related("student", "student__department", "student__course")
            .exclude(student=member)
            .order_by("student__first_name", "student__last_name")
        )

    # ── Attendance ("My Attendance" strictly isolated to this student) ───────
    att_subj = (request.GET.get("att_subj") or "").strip()
    att_date = (request.GET.get("att_date") or "").strip()
    attendance_ctx = get_student_attendance_context(
        classroom,
        member,
        filter_subject=att_subj,
        filter_date=att_date,
    )

    return render(
        request,
        "portal/student/classroom_detail.html",
        {
            **_portal_base_ctx(member, library),
            "classroom": classroom,
            "active_tab": active_tab,
            "classroom_subjects": classroom_subjects,
            "teacher_assignments": teacher_assignments,
            "recent_materials": recent_materials,
            "materials": materials,
            "material_types": StudyMaterial.MATERIAL_TYPE_CHOICES,
            "mat_q": mat_q,
            "mat_type": mat_type,
            "mat_subj": mat_subj,
            "assignments": assignments,
            "pending_assignments": pending_assignments,
            "submission_form": submission_form,
            "schedule_ctx": schedule_ctx,
            "schedule_subj": schedule_subj,
            "attendance_ctx": attendance_ctx,
            "questions": discussions,
            "discussions": discussions,
            "question_form": question_form,
            "disc_subj": disc_subj,
            "announcements": announcements,
            "student_results": student_results,
            "is_school_library": library.is_school_library,
            "classmates": classmates,
        },
    )


@_portal_required("student")
@require_POST
def student_submit_assignment(request, pk, material_id):
    member = request.portal_member
    library = request.portal_library
    classroom = get_object_or_404(Classroom, pk=pk, library=library, is_active=True)
    get_object_or_404(ClassroomEnrollment, classroom=classroom, student=member)
    if not classroom.allow_submit_assignments:
        return HttpResponseForbidden("Assignment submission is disabled for this classroom.")

    material = get_object_or_404(
        StudyMaterial,
        pk=material_id,
        classroom=classroom,
        material_type=StudyMaterial.TYPE_ASSIGNMENT,
    )
    existing_sub = AssignmentSubmission.objects.filter(material=material, student=member).first()
    if existing_sub is not None and not material.allow_resubmit:
        return HttpResponseForbidden("Resubmission is disabled for this assignment.")

    form = AssignmentSubmissionForm(request.POST, request.FILES)
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return redirect(reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=assignments")

    f = form.cleaned_data["submission_file"]
    f.seek(0)
    raw_bytes = f.read()
    note = form.cleaned_data.get("submission_note", "")

    sub, created = AssignmentSubmission.objects.update_or_create(
        material=material,
        student=member,
        defaults={
            "classroom": classroom,
            "submission_note": note,
            "file_data": raw_bytes,
            "file_name": f.name,
            "file_mime_type": getattr(f, "content_type", "") or "application/octet-stream",
            "file_size": f.size,
            "status": AssignmentSubmission.STATUS_SUBMITTED,
        },
    )
    recipient_teacher = material.teacher or classroom.teacher
    if recipient_teacher:
        try:
            create_portal_notification(
                library=library,
                member=recipient_teacher,
                title=f"Assignment {'Submitted' if created else 'Resubmitted'}: {material.title}"[:180],
                message=f"{member.full_name} ({member.member_id}) uploaded {sub.file_name} in {classroom.name}.",
                notif_type=PortalNotification.TYPE_GENERAL,
                link_url=reverse("portal:teacher_classroom_detail", kwargs={"pk": classroom.pk}),
            )
        except Exception:
            pass
    messages.success(request, f'Assignment "{material.title}" submitted successfully.')
    return redirect(reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=assignments")


@_portal_required("student")
@require_POST
def student_ask_question(request, pk):
    member = request.portal_member
    library = request.portal_library
    classroom = get_object_or_404(Classroom, pk=pk, library=library, is_active=True)
    get_object_or_404(ClassroomEnrollment, classroom=classroom, student=member)
    if not classroom.allow_ask_questions:
        return HttpResponseForbidden("Asking questions is disabled for this classroom.")

    form = ClassroomQuestionForm(request.POST, request.FILES, classroom=classroom)
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return redirect(reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=discussions")

    q_obj = form.save(commit=False)
    q_obj.classroom = classroom
    q_obj.student = member
    f = form.cleaned_data.get("attachment_file")
    if f is not None:
        f.seek(0)
        q_obj.file_data = f.read()
        q_obj.file_name = f.name
        q_obj.file_mime_type = getattr(f, "content_type", "") or "application/octet-stream"
        q_obj.file_size = f.size
    q_obj.save()

    try:
        create_portal_notification(
            library=library,
            member=classroom.teacher,
            title=f"New Discussion in {classroom.name}"[:180],
            message=f"{member.full_name} ({member.member_id}) posted: {(q_obj.title or q_obj.question_text)[:140]}",
            notif_type=PortalNotification.TYPE_GENERAL,
            link_url=reverse("portal:teacher_classroom_detail", kwargs={"pk": classroom.pk}),
        )
    except Exception:
        pass
    messages.success(request, "Your discussion question has been posted.")
    return redirect(reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=discussions")


@_portal_required("student")
@require_POST
def student_post_discussion_comment(request, pk, q_pk):
    member = request.portal_member
    library = request.portal_library
    classroom = get_object_or_404(Classroom, pk=pk, library=library, is_active=True)
    get_object_or_404(ClassroomEnrollment, classroom=classroom, student=member)
    if not classroom.allow_ask_questions:
        return HttpResponseForbidden("Discussions are disabled for this classroom.")

    q_obj = get_object_or_404(ClassroomQuestion, pk=q_pk, classroom=classroom, is_hidden=False)
    comment_text = " ".join((request.POST.get("comment_text") or "").split())
    if not comment_text:
        messages.error(request, "Please enter a comment before posting.")
    else:
        ClassroomDiscussionComment.objects.create(
            question=q_obj,
            author=member,
            comment_text=comment_text[:1000],
        )
        messages.success(request, "Comment added to discussion.")
    return redirect(reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=discussions")


def _serve_binary_attachment(request, raw_bytes, file_name: str, mime_type: str, default_name: str):
    """Serve stored binary attachments safely, supporting inline preview for PDFs/images/text."""
    safe_name = sanitize_filename(file_name or default_name, default=default_name)
    disposition = (request.GET.get("disposition") or "attachment").strip().lower()
    mime = (mime_type or "").lower().strip()
    if not mime or mime == "application/octet-stream":
        lower_name = safe_name.lower()
        if lower_name.endswith(".pdf"):
            mime = "application/pdf"
        elif lower_name.endswith(".png"):
            mime = "image/png"
        elif lower_name.endswith((".jpg", ".jpeg")):
            mime = "image/jpeg"
        elif lower_name.endswith(".webp"):
            mime = "image/webp"
        elif lower_name.endswith(".gif"):
            mime = "image/gif"
        elif lower_name.endswith(".txt"):
            mime = "text/plain"

    safe_preview_mimes = (
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "text/plain",
        "text/csv",
    )
    if disposition == "inline" and mime in safe_preview_mimes:
        resp = HttpResponse(bytes(raw_bytes), content_type=mime)
        resp["Content-Disposition"] = f'inline; filename="{safe_name}"'
        resp["X-Frame-Options"] = "SAMEORIGIN"
    else:
        resp = HttpResponse(bytes(raw_bytes), content_type="application/octet-stream")
        resp["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@login_required
def download_announcement_attachment(request, pk):
    library_admin = getattr(request.user, "library", None)
    member, member_lib = _resolve_member_and_library(request.user)
    if library_admin and library_admin.is_academic_institution:
        ann = get_object_or_404(ClassroomAnnouncement, pk=pk, classroom__library=library_admin)
    elif member and member_lib and member.status == "active":
        ann = get_object_or_404(ClassroomAnnouncement, pk=pk, classroom__library=member_lib)
        if member.role == "student":
            if (
                not ann.classroom.allow_view_announcements
                or ann.status != ClassroomAnnouncement.STATUS_PUBLISHED
                or not ClassroomEnrollment.objects.filter(classroom=ann.classroom, student=member).exists()
            ):
                return HttpResponseForbidden("Access denied.")
        elif member.role == "teacher":
            if not ann.classroom.has_teacher(member):
                raise Http404("Unauthorized")
        else:
            raise Http404("Unauthorized")
    else:
        raise Http404("Unauthorized")

    if not ann.has_attachment:
        raise Http404("No attachment")

    return _serve_binary_attachment(
        request,
        ann.attachment_data,
        ann.attachment_name,
        ann.attachment_mime,
        f"announcement_{ann.pk}",
    )


@login_required
def download_discussion_attachment(request, pk):
    library_admin = getattr(request.user, "library", None)
    member, member_lib = _resolve_member_and_library(request.user)
    if library_admin and library_admin.is_academic_institution:
        q_obj = get_object_or_404(ClassroomQuestion, pk=pk, classroom__library=library_admin)
    elif member and member_lib and member.status == "active":
        q_obj = get_object_or_404(ClassroomQuestion, pk=pk, classroom__library=member_lib)
        if member.role == "student":
            if (
                not q_obj.classroom.allow_ask_questions
                or q_obj.is_hidden
                or not ClassroomEnrollment.objects.filter(classroom=q_obj.classroom, student=member).exists()
            ):
                return HttpResponseForbidden("Access denied.")
        elif member.role == "teacher":
            if not q_obj.classroom.has_teacher(member):
                raise Http404("Unauthorized")
        else:
            raise Http404("Unauthorized")
    else:
        raise Http404("Unauthorized")

    if not q_obj.has_file:
        raise Http404("No attachment")

    return _serve_binary_attachment(
        request,
        q_obj.file_data,
        q_obj.file_name,
        q_obj.file_mime_type,
        f"discussion_{q_obj.pk}",
    )


@login_required
def download_assignment_submission(request, pk):
    """Allow authorized Teacher/Admin or the submitting Student (when enabled) to download submission file."""
    library_admin = getattr(request.user, "library", None)
    member, member_lib = _resolve_member_and_library(request.user)
    if library_admin and library_admin.is_academic_institution:
        sub = get_object_or_404(
            AssignmentSubmission.objects.select_related("classroom", "material", "student"),
            pk=pk,
            classroom__library=library_admin,
        )
    elif member and member_lib and member.status == "active":
        sub = get_object_or_404(
            AssignmentSubmission.objects.select_related("classroom", "material", "student"),
            pk=pk,
            classroom__library=member_lib,
        )
        is_owner_teacher = (
            member.role == "teacher"
            and sub.classroom.has_teacher(member)
            and role_has_portal_access(member_lib, "teacher")
        )
        is_submitting_student = (
            member.role == "student"
            and sub.student_id == member.pk
            and sub.classroom.allow_submit_assignments
            and role_has_portal_access(member_lib, "student")
            and ClassroomEnrollment.objects.filter(classroom=sub.classroom, student=member).exists()
        )
        if not (is_owner_teacher or is_submitting_student):
            return HttpResponseForbidden("Access denied.")
    else:
        raise Http404("Unauthorized")

    if not sub.has_file:
        raise Http404("No file attached")

    resp = HttpResponse(bytes(sub.file_data), content_type="application/octet-stream")
    safe_name = sanitize_filename(sub.file_name or f"submission_{sub.pk}", default=f"submission_{sub.pk}")
    resp["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


# ─────────────────────────────────────────────────────────────────────────────
# TEACHER PORTAL (Institution only — Classrooms & Study Materials)
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_classroom_actor(request, classroom_pk=None):
    """
    Resolve (library, teacher_member_or_None, is_admin, classroom_or_None)
    for Teacher Portal OR Institution Admin Classroom management.
    """
    member, library = _resolve_member_and_library(request.user)
    if (
        member is None
        or library is None
        or not _member_can_access_portal_login(member)
        or member.role != "teacher"
        or not role_has_portal_access(library, "teacher")
    ):
        raise Http404("Unauthorized")

    if classroom_pk is None:
        return library, member, False, None

    cls = get_teacher_classrooms_queryset(library, member).filter(pk=classroom_pk).first()
    if cls is None:
        raise Http404("Classroom not found")
    return library, member, False, cls


def _classroom_detail_redirect(classroom_pk: int, is_admin: bool, anchor: str = "", tab: str = ""):
    name = "portal:admin_classroom_detail" if is_admin else "portal:teacher_classroom_detail"
    url = reverse(name, kwargs={"pk": classroom_pk})
    if tab:
        if anchor.startswith("?"):
            return redirect(f"{url}?tab={tab}&{anchor[1:]}")
        return redirect(f"{url}?tab={tab}{anchor}")
    return redirect(f"{url}{anchor}" if anchor else url)


def _classroom_manage_ctx(request, library, member, is_admin: bool, classroom: Classroom):
    ensure_classroom_default_subject(classroom)
    valid_tabs = {
        "overview", "materials", "students", "attendance", "schedule",
        "submissions", "announcements", "discussions", "results", "access", "faculty",
    }
    requested_tab = (request.GET.get("tab") or "").strip().lower()
    if requested_tab in valid_tabs:
        active_tab = requested_tab
    elif any((request.GET.get(k) or "").strip() for k in ("sc_period", "sc_date", "sc_subject", "sc_status")):
        active_tab = "schedule"
    elif any(
        (request.GET.get(k) or "").strip()
        for k in ("att_date", "att_subject", "att_student", "att_session", "mark_date", "mark_subject", "mark_label")
    ):
        active_tab = "attendance"
    else:
        active_tab = "overview"
    is_full_manager, allowed_subject_ids, assigned_subjects = get_actor_subject_scope(
        classroom, member=member, is_admin=is_admin
    )
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    teachers_overview = get_classroom_teachers_overview(classroom)
    addable_teachers_count = (
        available_teachers_for_add_qs(library, classroom).count()
        if role_flags["can_manage_teachers"]
        else 0
    )
    all_subjects = list(classroom.subjects.order_by("name"))
    classroom_topics = get_classroom_topics_for_actor(
        classroom,
        allowed_subj_ids=allowed_subject_ids,
        is_full_manager=is_full_manager,
    )
    teacher_assignments = list(
        classroom.teacher_assignments.select_related("teacher", "subject")
        .order_by("-is_class_teacher", "teacher__first_name", "subject__name")
    )
    enrollments = classroom.enrollments.select_related("student", "student__department", "student__course").order_by("student__first_name")
    materials = classroom.materials.select_related("subject", "teacher").order_by("-created_at")
    material_form = StudyMaterialForm(classroom=classroom, allowed_subjects=assigned_subjects if not is_full_manager else classroom.subjects.order_by("name"))
    announcements = classroom.announcements.select_related("author").order_by("-is_pinned", "-published_at", "-created_at")
    questions = classroom.questions.select_related("student", "subject", "replied_by").prefetch_related("comments__author").order_by("-is_pinned", "-created_at")
    submissions = classroom.assignment_submissions.select_related("material", "material__subject", "student", "evaluated_by").order_by("-updated_at")
    announcement_form = ClassroomAnnouncementForm()

    allowed_teachers = Member.objects.filter(owner=library.user, role="teacher", status="active").order_by("first_name", "last_name")
    schedule_teacher_qs = allowed_teachers if is_full_manager else Member.objects.filter(pk=member.pk)
    schedule_form = ClassroomScheduleForm(
        classroom=classroom,
        library=library,
        allowed_subjects=assigned_subjects if not is_full_manager else classroom.subjects.order_by("name"),
        allowed_teachers=schedule_teacher_qs,
        initial={
            "teacher": member.pk if member else classroom.teacher_id,
            "class_mode": ClassroomSchedule.MODE_PHYSICAL,
            "meeting_platform": ClassroomSchedule.PLATFORM_GMEET,
        },
    )
    sc_period = (request.GET.get("sc_period") or "all").strip().lower()
    sc_date = (request.GET.get("sc_date") or "").strip()
    sc_subject = (request.GET.get("sc_subject") or "").strip()
    sc_status = (request.GET.get("sc_status") or "").strip().lower()
    sc_month = (request.GET.get("sc_month") or "").strip()
    schedule_teacher_ctx = get_teacher_schedule_views(
        classroom,
        period=sc_period,
        filter_date=sc_date,
        filter_subject=sc_subject,
        filter_status=sc_status,
        ref_date_str=sc_month,
    )
    schedules = schedule_teacher_ctx["schedules"]
    attendance_ctx = get_teacher_attendance_context(
        classroom,
        member=member,
        is_admin=is_admin,
        filter_date=(request.GET.get("att_date") or "").strip(),
        filter_subject=(request.GET.get("att_subject") or "").strip(),
        filter_student=(request.GET.get("att_student") or "").strip(),
        session_id=(request.GET.get("att_session") or "").strip(),
        take_schedule_id=(request.GET.get("take_schedule") or "").strip(),
        mark_date=(request.GET.get("mark_date") or "").strip(),
        mark_subject=(request.GET.get("mark_subject") or "").strip(),
        mark_label=(request.GET.get("mark_label") or "").strip(),
    )
    selected_att_session = attendance_ctx["selected_session"]
    att_initial = {
        "attendance_date": attendance_ctx["mark_date"],
        "subject": attendance_ctx["mark_subject_id"] or None,
        "batch_label": attendance_ctx.get("mark_batch") or "",
        "session_label": attendance_ctx["mark_label"],
        "academic_session": (
            selected_att_session.academic_session
            if selected_att_session and selected_att_session.academic_session
            else default_academic_session(attendance_ctx["mark_date"])
        ),
        "notes": attendance_ctx.get("mark_notes") or "",
        "actual_start_time": attendance_ctx.get("mark_actual_start"),
        "actual_end_time": attendance_ctx.get("mark_actual_end"),
        "class_status": (
            selected_att_session.class_status
            if selected_att_session is not None
            else ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED
        ),
    }
    attendance_form = ClassroomAttendanceSessionForm(
        classroom=classroom,
        allowed_subjects=assigned_subjects if not is_full_manager else classroom.subjects.order_by("name"),
        is_full_manager=is_full_manager,
        initial=att_initial,
    )
    open_att_modal = bool(
        (request.GET.get("att_session") or "").strip()
        or (request.GET.get("take_schedule") or "").strip()
        or (request.GET.get("att_new") or "").strip()
        or (request.GET.get("mark_date") or "").strip()
        or (request.GET.get("mark_subject") or "").strip()
    )
    managed_classrooms = list(
        Classroom.objects.filter(library=library).order_by("-created_at")
        if is_admin
        else get_teacher_classrooms_queryset(library, member)
    )
    assessments = list(
        classroom.result_assessments.prefetch_related("subjects__classroom_subject")
        .order_by("-publication_date", "-created_at")
    )
    result_form = ClassroomResultAssessmentForm(initial={"academic_session": f"{date.today().year}–{date.today().year + 1}"})

    enrolled_ids = set(enrollments.values_list("student_id", flat=True))
    available_students = (
        Member.objects.filter(owner=library.user, role="student", status="active")
        .exclude(pk__in=enrolled_ids)
        .select_related("department", "course", "year", "semester")
        .order_by("first_name", "last_name")
    )

    base = {"library": library, "is_admin_classroom_view": is_admin}
    if member is not None:
        base.update(_portal_base_ctx(member, library))

    return {
        **base,
        "base_template": "dashboard_base.html" if is_admin else "portal/teacher/base_teacher.html",
        "active_tab": active_tab,
        "classroom": classroom,
        "is_full_manager": is_full_manager,
        "is_creator": role_flags["is_creator"],
        "can_manage_teachers": role_flags["can_manage_teachers"],
        "teachers_overview": teachers_overview,
        "addable_teachers_count": addable_teachers_count,
        "allowed_subject_ids": allowed_subject_ids,
        "assigned_subjects": list(assigned_subjects),
        "all_subjects": all_subjects,
        "classroom_topics": classroom_topics,
        "teacher_assignments": teacher_assignments,
        "available_teachers": list(allowed_teachers),
        "enrollments": enrollments,
        "materials": materials,
        "material_form": material_form,
        "available_students": available_students,
        "announcements": announcements,
        "questions": questions,
        "submissions": submissions,
        "announcement_form": announcement_form,
        "schedule_form": schedule_form,
        "schedules": schedules,
        "schedule_teacher_ctx": schedule_teacher_ctx,
        "attendance_form": attendance_form,
        "attendance_ctx": attendance_ctx,
        "open_att_modal": open_att_modal,
        "managed_classrooms": managed_classrooms,
        "assessments": assessments,
        "result_form": result_form,
        "is_school_library": library.is_school_library,
    }


@_portal_required("teacher")
def teacher_dashboard(request):
    member = request.portal_member
    library = request.portal_library
    classrooms = get_teacher_classrooms_queryset(library, member).filter(is_active=True)
    materials = StudyMaterial.objects.filter(
        classroom__in=classrooms, classroom__library=library
    ).select_related("classroom")[:6]
    total_students = ClassroomEnrollment.objects.filter(classroom__in=classrooms).values("student_id").distinct().count()
    active_loans, _ = _loans_with_time_period(library, member)
    prebookings = BookPreBooking.objects.filter(
        member=member,
        library=library,
        status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
    ).select_related("book")

    return render(
        request,
        "portal/teacher/dashboard.html",
        {
            **_portal_base_ctx(member, library),
            "classrooms": classrooms,
            "recent_materials": materials,
            "total_students_reached": total_students,
            "active_loans": active_loans,
            "prebookings": prebookings,
        },
    )


@_portal_required("teacher")
def teacher_classrooms(request):
    member = request.portal_member
    library = request.portal_library
    classrooms = get_teacher_classrooms_queryset(library, member).prefetch_related("teacher_assignments__teacher", "teacher_assignments__subject")
    return render(
        request,
        "portal/teacher/classrooms.html",
        {
            **_portal_base_ctx(member, library),
            "classrooms": classrooms,
            "create_form": ClassroomForm(),
            "is_admin_classroom_view": False,
        },
    )


@_portal_required("teacher")
def teacher_classroom_create(request):
    member = request.portal_member
    library = request.portal_library
    form = ClassroomForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        cls = form.save(commit=False)
        cls.library = library
        cls.teacher = member
        cls.save()
        ensure_classroom_default_subject(cls)
        messages.success(request, f'Classroom "{cls.name}" ({cls.class_code}) created!')
        return redirect("portal:teacher_classroom_detail", pk=cls.pk)

    return render(
        request,
        "portal/teacher/classroom_form.html",
        {
            **_portal_base_ctx(member, library),
            "form": form,
        },
    )


def _resolve_teacher_classroom_for_delete(request, pk):
    """Enforce that ONLY the owning classroom teacher (never Admin, Student, or Subject Teacher) can delete."""
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        return None, None, None, JsonResponse(
            {"success": False, "error": "Only the classroom teacher can delete this classroom."},
            status=403,
        )
    if is_admin or member is None or member.role != "teacher" or classroom.teacher_id != member.pk:
        return None, None, None, JsonResponse(
            {"success": False, "error": "Only the classroom teacher can delete this classroom."},
            status=403,
        )
    return library, member, classroom, None


@login_required
@require_POST
def teacher_classroom_delete_send_otp(request, pk):
    """Send a 6-digit classroom deletion OTP strictly to the classroom teacher's email."""
    library, member, classroom, err_resp = _resolve_teacher_classroom_for_delete(request, pk)
    if err_resp is not None:
        return err_resp

    teacher_email = (member.email or "").strip()
    if not teacher_email:
        return JsonResponse(
            {"success": False, "error": "No email address is registered on your teacher profile to receive an OTP."},
            status=400,
        )

    otp_identifier = f"classroom_delete:{classroom.pk}:{member.pk}"
    is_resend = (request.POST.get("resend") or "").strip().lower() in ("1", "true", "yes")
    if is_resend:
        wait_secs = seconds_until_resend(
            scope=OTPVerification.SCOPE_PORTAL,
            purpose=OTPVerification.PURPOSE_CLASSROOM_DELETE,
            identifier=otp_identifier,
        )
        if wait_secs > 0:
            return JsonResponse(
                {"success": False, "error": f"Please wait {wait_secs}s before requesting another OTP."},
                status=429,
            )

    allowed, rate_err = check_otp_send_rate_limit(
        scope=OTPVerification.SCOPE_PORTAL,
        identifier=otp_identifier,
        ip_address=get_client_ip(request),
    )
    if not allowed:
        return JsonResponse({"success": False, "error": rate_err}, status=429)

    otp_record, _ = issue_otp(
        scope=OTPVerification.SCOPE_PORTAL,
        purpose=OTPVerification.PURPOSE_CLASSROOM_DELETE,
        identifier=otp_identifier,
        recipient_email=teacher_email,
        user=request.user,
        context_label=f"{library.library_name} — {classroom.name}",
    )
    if otp_record is None:
        return JsonResponse(
            {"success": False, "error": "Failed to send OTP to your email. Please verify email settings and try again."},
            status=502,
        )

    masked = mask_email(teacher_email)
    return JsonResponse(
        {
            "success": True,
            "masked_email": masked,
            "classroom_name": classroom.name,
            "message": f"A 6-digit OTP has been sent to {masked}.",
        }
    )


@login_required
@require_POST
def teacher_classroom_delete_confirm(request, pk):
    """Verify classroom deletion OTP and permanently delete the classroom."""
    library, member, classroom, err_resp = _resolve_teacher_classroom_for_delete(request, pk)
    if err_resp is not None:
        return err_resp

    allowed, rate_err = check_otp_verify_rate_limit(ip_address=get_client_ip(request))
    if not allowed:
        return JsonResponse({"success": False, "error": rate_err}, status=429)

    otp_code = (request.POST.get("otp_code") or "").strip()
    otp_identifier = f"classroom_delete:{classroom.pk}:{member.pk}"
    ok, _, otp_err = verify_otp(
        scope=OTPVerification.SCOPE_PORTAL,
        purpose=OTPVerification.PURPOSE_CLASSROOM_DELETE,
        identifier=otp_identifier,
        code=otp_code,
        expected_user=request.user,
    )
    if not ok:
        return JsonResponse({"success": False, "error": otp_err}, status=400)

    with db_transaction.atomic():
        cls_name = classroom.name
        classroom.delete()

    messages.success(request, f'Classroom "{cls_name}" has been deleted.')
    return JsonResponse(
        {
            "success": True,
            "redirect_url": reverse("portal:teacher_classrooms"),
            "message": f'Classroom "{cls_name}" deleted.',
        }
    )


@_portal_required("teacher")
def teacher_classroom_detail(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    return render(
        request,
        "portal/teacher/classroom_detail.html",
        _classroom_manage_ctx(request, library, member, is_admin, classroom),
    )


@login_required
@require_POST
def teacher_add_subject(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    is_full, _, _ = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    if not is_full:
        return HttpResponseForbidden("Only Admin or Class Teacher can add classroom subjects.")
    name = " ".join((request.POST.get("subject_name") or "").split())[:120]
    code = " ".join((request.POST.get("subject_code") or "").split())[:30]
    if len(name) < 2:
        messages.error(request, "Enter a valid subject name.")
    else:
        ClassroomSubject.objects.get_or_create(
            classroom=classroom,
            name=name,
            defaults={"library": library, "code": code},
        )
        messages.success(request, f'Subject "{name}" added to classroom.')
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")


@login_required
@require_POST
def teacher_create_topic_api(request, pk):
    """AJAX endpoint to create (or reuse) a canonical Topic inside a Classroom dropdown."""
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=403)

    is_full, _, _ = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    raw_name = (request.POST.get("name") or "").strip()
    subj_raw = (request.POST.get("subject_id") or "").strip()
    subj_obj = None
    if subj_raw.isdigit():
        subj_obj = classroom.subjects.filter(pk=int(subj_raw)).first()
        if subj_obj is None:
            return JsonResponse({"success": False, "error": "Selected subject not found."}, status=404)
        if not teacher_can_manage_subject(classroom, subj_obj, member=member, is_admin=is_admin):
            return JsonResponse({"success": False, "error": "You are not assigned to this subject."}, status=403)
    elif not is_full:
        return JsonResponse({"success": False, "error": "Select one of your assigned subjects for this topic."}, status=403)

    try:
        topic_obj, created = register_classroom_topic(
            classroom,
            raw_name,
            subject=subj_obj,
            created_by=member,
        )
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    return JsonResponse({
        "success": True,
        "created": created,
        "topic": {
            "id": topic_obj.pk,
            "name": topic_obj.name,
            "subject_id": topic_obj.subject_id,
            "subject_name": topic_obj.subject.name if topic_obj.subject else "",
        },
        "message": (
            f'Topic "{topic_obj.name}" added to dropdown list.'
            if created
            else f'Topic "{topic_obj.name}" already exists — selected automatically.'
        ),
    })


@login_required
@require_POST
def teacher_assign_teacher(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"]:
        return HttpResponseForbidden("Only the classroom creator can assign teachers.")

    teacher_id = (request.POST.get("teacher_id") or "").strip()
    subject_id = (request.POST.get("subject_id") or "").strip()
    is_ct = request.POST.get("is_class_teacher") in ("1", "true", "on", "yes")

    teacher_obj = Member.objects.filter(pk=teacher_id, owner=library.user, role="teacher", status="active").first() if teacher_id.isdigit() else None
    if teacher_obj is None:
        messages.error(request, "Select a valid active teacher.")
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")

    subj_obj = ClassroomSubject.objects.filter(pk=subject_id, classroom=classroom).first() if subject_id.isdigit() else None
    if subj_obj is None and not is_ct:
        messages.error(request, "Select a Subject (or check Class Teacher for full-classroom access).")
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")

    ClassroomTeacherAssignment.objects.update_or_create(
        classroom=classroom,
        teacher=teacher_obj,
        subject=subj_obj,
        defaults={"is_class_teacher": is_ct, "assigned_by": member},
    )
    messages.success(
        request,
        f"{teacher_obj.full_name} assigned to {subj_obj.name if subj_obj else 'Class Teacher (All Subjects)'}.",
    )
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")


@login_required
def teacher_available_teachers_api(request, pk):
    """Return active same-institution teachers available to add to this classroom (Creator/Admin only)."""
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=403)
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"]:
        return JsonResponse({"success": False, "error": "Only the classroom creator can manage teachers."}, status=403)

    q = (request.GET.get("q") or "").strip()
    teachers = list(available_teachers_for_add_qs(library, classroom, search_q=q))
    items = []
    for t in teachers:
        raw_photo = t.photo
        has_photo = bool(raw_photo and len(bytes(raw_photo)) > 0)
        designation = (
            (t.specialization or "").strip()
            or (t.department.name if t.department else "")
            or "Faculty"
        )
        items.append({
            "id": t.pk,
            "full_name": t.full_name,
            "member_id": t.member_id,
            "email": t.email or "",
            "designation": designation,
            "initials": f"{(t.first_name or '')[:1]}{(t.last_name or '')[:1]}".upper() or "T",
            "photo_url": reverse("portal:teacher_peer_photo", kwargs={"pk": classroom.pk, "teacher_id": t.pk}) if has_photo else "",
        })
    return JsonResponse({"success": True, "teachers": items})


@login_required
@require_POST
def teacher_assign_teachers(request, pk):
    """Bulk-assign one or more institution teachers as classroom co-teachers (Creator/Admin only)."""
    import json

    is_json_req = "application/json" in (request.content_type or "").lower()
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        if is_json_req:
            return JsonResponse({"success": False, "error": "Unauthorized"}, status=403)
        raise
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"]:
        msg = "Only the classroom creator can assign teachers."
        if is_json_req:
            return JsonResponse({"success": False, "error": msg}, status=403)
        return HttpResponseForbidden(msg)

    raw_ids = []
    if is_json_req:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
            raw_ids = payload.get("teacher_ids") or []
        except Exception:
            return JsonResponse({"success": False, "error": "Invalid JSON payload."}, status=400)
    else:
        raw_ids = request.POST.getlist("teacher_ids")

    clean_ids = []
    for val in raw_ids:
        if str(val).isdigit():
            clean_ids.append(int(val))

    if not clean_ids:
        msg = "Select at least one teacher to assign."
        if is_json_req:
            return JsonResponse({"success": False, "error": msg}, status=400)
        messages.error(request, msg)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")

    already_ids = set(
        ClassroomTeacherAssignment.objects.filter(classroom=classroom).values_list("teacher_id", flat=True)
    )
    if classroom.teacher_id:
        already_ids.add(classroom.teacher_id)

    eligible_teachers = list(
        Member.objects.filter(pk__in=clean_ids, owner=library.user, role="teacher", status="active")
        .exclude(pk__in=already_ids)
        .order_by("first_name", "last_name")
    )
    if not eligible_teachers:
        msg = "Selected teachers are invalid, inactive, from another institution, or already assigned."
        if is_json_req:
            return JsonResponse({"success": False, "error": msg}, status=400)
        messages.error(request, msg)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")

    actor_name = member.full_name if member else "Library Admin"
    added_names = []
    with db_transaction.atomic():
        for t in eligible_teachers:
            _, created = ClassroomTeacherAssignment.objects.get_or_create(
                classroom=classroom,
                teacher=t,
                subject=None,
                defaults={"is_class_teacher": True, "assigned_by": member},
            )
            if created:
                added_names.append(t.full_name)
                create_portal_notification(
                    library=library,
                    member=t,
                    title=f"Assigned to Classroom: {classroom.name}"[:180],
                    message=f"{actor_name} added you as a teacher in {classroom.name} ({classroom.class_code}).",
                    notif_type=PortalNotification.TYPE_GENERAL,
                    link_url=reverse("portal:teacher_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=faculty",
                )

    ok_msg = f"{len(added_names)} teacher(s) assigned to {classroom.name}."
    messages.success(request, ok_msg)
    if is_json_req:
        return JsonResponse({"success": True, "added_count": len(added_names), "added_names": added_names, "message": ok_msg})
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")


@login_required
@require_POST
def teacher_remove_co_teacher(request, pk, teacher_id):
    """Remove an Assigned Teacher's access to *classroom* (Creator/Admin only), preserving historical records."""
    is_json_req = "application/json" in (request.content_type or "").lower() or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        if is_json_req:
            return JsonResponse({"success": False, "error": "Unauthorized"}, status=403)
        raise
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"]:
        msg = "Only the classroom creator can remove assigned teachers."
        if is_json_req:
            return JsonResponse({"success": False, "error": msg}, status=403)
        return HttpResponseForbidden(msg)

    if int(teacher_id) == classroom.teacher_id:
        msg = "The classroom creator cannot be removed."
        if is_json_req:
            return JsonResponse({"success": False, "error": msg}, status=400)
        return HttpResponseForbidden(msg)

    target_teacher = Member.objects.filter(pk=teacher_id, owner=library.user, role="teacher").first()
    if target_teacher is None:
        if is_json_req:
            return JsonResponse({"success": False, "error": "Teacher not found."}, status=404)
        raise Http404("Teacher not found")

    ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=target_teacher).delete()
    msg = f"{target_teacher.full_name} removed from {classroom.name}. Historical activity records remain preserved."
    messages.info(request, msg)
    if is_json_req:
        return JsonResponse({"success": True, "message": msg})
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")


@login_required
def teacher_peer_photo(request, pk, teacher_id):
    """Serve a teacher's profile photo ONLY to authorized institution Admin or teachers sharing the library."""
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    target = get_object_or_404(Member, pk=teacher_id, owner=library.user, role="teacher")
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"] and target.pk != classroom.teacher_id and not ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=target).exists():
        raise Http404("Photo not available")
    raw = target.photo
    if not raw:
        raise Http404("No photo")
    photo_bytes = bytes(raw)
    if not photo_bytes:
        raise Http404("No photo")
    mime = (target.photo_mime_type or "image/jpeg").strip() or "image/jpeg"
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        mime = "image/jpeg"
    resp = HttpResponse(photo_bytes, content_type=mime)
    resp["Cache-Control"] = "private, max-age=300"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@login_required
@require_POST
def teacher_remove_teacher_assignment(request, pk, assign_pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    role_flags = get_classroom_role_flags(classroom, member=member, is_admin=is_admin)
    if not role_flags["can_manage_teachers"]:
        return HttpResponseForbidden("Only the classroom creator can remove teacher assignments.")
    assign = get_object_or_404(ClassroomTeacherAssignment, pk=assign_pk, classroom=classroom)
    if assign.teacher_id == classroom.teacher_id and assign.is_class_teacher and assign.subject_id is None:
        return HttpResponseForbidden("Cannot remove the classroom creator.")
    assign.delete()
    messages.info(request, "Teacher subject assignment removed.")
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="faculty")


@login_required
@require_POST
def teacher_update_student_access(request, pk):
    """Update per-classroom ON/OFF Student Access Control toggles cleanly."""
    import json

    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)

    perm_fields = (
        "allow_submit_assignments",
        "allow_ask_questions",
        "allow_view_announcements",
        "allow_view_classmates",
    )

    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"success": False, "message": "Invalid JSON payload."}, status=400)
        for field in perm_fields:
            if field in payload:
                setattr(classroom, field, bool(payload[field]))
        classroom.save(update_fields=[*perm_fields, "updated_at"])
        return JsonResponse({
            "success": True,
            "permissions": {field: getattr(classroom, field) for field in perm_fields},
        })

    for field in perm_fields:
        setattr(classroom, field, request.POST.get(field) in ("1", "true", "on", "yes"))
    classroom.save(update_fields=[*perm_fields, "updated_at"])
    messages.success(request, "Student Access Control permissions updated.")
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="access")


@login_required
@require_POST
def teacher_post_announcement(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    ann_pk = (request.POST.get("announcement_id") or "").strip()
    existing = get_object_or_404(ClassroomAnnouncement, pk=ann_pk, classroom=classroom) if ann_pk.isdigit() else None

    form = ClassroomAnnouncementForm(request.POST, request.FILES, instance=existing)
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="announcements")

    ann = form.save(commit=False)
    ann.classroom = classroom
    if existing is None:
        ann.author = member
        ann.created_by_admin = is_admin
    if ann.status == ClassroomAnnouncement.STATUS_PUBLISHED and not ann.published_at:
        ann.published_at = timezone.now()

    f = form.cleaned_data.get("attachment_file")
    if f is not None:
        f.seek(0)
        ann.attachment_data = f.read()
        ann.attachment_name = f.name
        ann.attachment_mime = getattr(f, "content_type", "") or "application/octet-stream"
        ann.attachment_size = f.size
    ann.save()

    if ann.status == ClassroomAnnouncement.STATUS_PUBLISHED and classroom.allow_view_announcements:
        link_url = reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + "?tab=announcements"
        for enrollment in classroom.enrollments.select_related("student"):
            create_portal_notification(
                library=library,
                member=enrollment.student,
                title=f"Announcement in {classroom.name}: {ann.title}"[:180],
                message=ann.message[:220],
                notif_type=PortalNotification.TYPE_GENERAL,
                link_url=link_url,
            )

    messages.success(
        request,
        f'Announcement "{ann.title}" {"saved as draft" if ann.status == ClassroomAnnouncement.STATUS_DRAFT else "published"}.',
    )
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="announcements")


@login_required
@require_POST
def teacher_announcement_action(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    ann = get_object_or_404(ClassroomAnnouncement, pk=pk, classroom__library=library)
    if not is_admin and not ann.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    action = (request.POST.get("action") or "").strip().lower()
    if action == "publish":
        ann.status = ClassroomAnnouncement.STATUS_PUBLISHED
        ann.published_at = ann.published_at or timezone.now()
        ann.save(update_fields=["status", "published_at", "updated_at"])
        messages.success(request, f'Announcement "{ann.title}" published.')
    elif action == "draft":
        ann.status = ClassroomAnnouncement.STATUS_DRAFT
        ann.save(update_fields=["status", "updated_at"])
        messages.info(request, f'Announcement "{ann.title}" moved to draft.')
    elif action == "toggle_pin":
        ann.is_pinned = not ann.is_pinned
        ann.save(update_fields=["is_pinned", "updated_at"])
        messages.success(request, "Announcement pin status updated.")
    return _classroom_detail_redirect(ann.classroom_id, is_admin, tab="announcements")


@login_required
@require_POST
def teacher_delete_announcement(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    ann = get_object_or_404(ClassroomAnnouncement, pk=pk, classroom__library=library)
    if not is_admin and not ann.classroom.has_teacher(member):
        raise Http404("Unauthorized")
    classroom_id = ann.classroom_id
    ann.delete()
    messages.info(request, "Announcement removed.")
    return _classroom_detail_redirect(classroom_id, is_admin, tab="announcements")


@login_required
@require_POST
def teacher_reply_question(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    q_obj = get_object_or_404(ClassroomQuestion, pk=pk, classroom__library=library)
    if not is_admin and not q_obj.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    reply = " ".join((request.POST.get("teacher_reply") or "").split())
    if not reply:
        messages.error(request, "Please enter a reply before submitting.")
        return _classroom_detail_redirect(q_obj.classroom_id, is_admin, tab="discussions")

    q_obj.teacher_reply = reply[:2000]
    q_obj.replied_by = member
    q_obj.replied_at = timezone.now()
    q_obj.save(update_fields=["teacher_reply", "replied_by", "replied_at", "updated_at"])

    if q_obj.classroom.allow_ask_questions and not q_obj.is_hidden:
        create_portal_notification(
            library=library,
            member=q_obj.student,
            title=f"Teacher replied in {q_obj.classroom.name}"[:180],
            message=reply[:220],
            notif_type=PortalNotification.TYPE_GENERAL,
            link_url=reverse("portal:student_classroom_detail", kwargs={"pk": q_obj.classroom_id}) + "?tab=discussions",
        )
    messages.success(request, "Reply sent to student.")
    return _classroom_detail_redirect(q_obj.classroom_id, is_admin, tab="discussions")


@login_required
@require_POST
def teacher_discussion_action(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    q_obj = get_object_or_404(ClassroomQuestion, pk=pk, classroom__library=library)
    if not is_admin and not q_obj.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    action = (request.POST.get("action") or "").strip().lower()
    classroom_id = q_obj.classroom_id
    if action == "toggle_pin":
        q_obj.is_pinned = not q_obj.is_pinned
        q_obj.save(update_fields=["is_pinned", "updated_at"])
        messages.success(request, "Discussion pin updated.")
    elif action == "toggle_hide":
        q_obj.is_hidden = not q_obj.is_hidden
        q_obj.save(update_fields=["is_hidden", "updated_at"])
        messages.info(request, "Discussion visibility updated.")
    elif action == "delete":
        q_obj.delete()
        messages.info(request, "Discussion deleted.")
    return _classroom_detail_redirect(classroom_id, is_admin, tab="discussions")


@login_required
@require_POST
def teacher_enroll_students(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    student_ids = request.POST.getlist("student_ids")

    added_count = 0
    actor_name = member.full_name if member else "Admin"
    for sid in student_ids:
        if not str(sid).isdigit():
            continue
        student = Member.objects.filter(
            pk=int(sid), owner=library.user, role="student", status="active"
        ).first()
        if not student:
            continue
        _, created = ClassroomEnrollment.objects.get_or_create(classroom=classroom, student=student)
        if created:
            added_count += 1
            create_portal_notification(
                library=library,
                member=student,
                title=f"Added to classroom: {classroom.name}",
                message=f"{actor_name} added you to {classroom.name} ({classroom.class_code}).",
                notif_type=PortalNotification.TYPE_CLASSROOM_ADDED,
                link_url=reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}),
            )

    if added_count:
        messages.success(request, f"{added_count} student(s) added to {classroom.name}.")
    else:
        messages.info(request, "No new students were added.")
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="students")


@login_required
@require_POST
def teacher_remove_student(request, pk, student_id):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    ClassroomEnrollment.objects.filter(classroom=classroom, student_id=student_id).delete()
    messages.info(request, "Student removed from classroom.")
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="students")


@login_required
@require_POST
def teacher_upload_material(request, pk):
    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    is_full, _, assigned_subjects = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    allowed_subj_qs = classroom.subjects.order_by("name") if is_full else assigned_subjects

    form = StudyMaterialForm(
        request.POST,
        request.FILES,
        classroom=classroom,
        allowed_subjects=allowed_subj_qs,
    )
    if form.is_valid():
        mat = form.save(commit=False)
        if mat.subject and not teacher_can_manage_subject(classroom, mat.subject, member=member, is_admin=is_admin):
            return HttpResponseForbidden("You are not assigned to upload for this subject.")
        mat.classroom = classroom
        mat.teacher = member
        mat.created_by_admin = is_admin
        f = form.cleaned_data.get("upload_file")
        if f is not None:
            f.seek(0)
            mat.file_data = f.read()
            mat.file_name = f.name
            mat.file_mime_type = getattr(f, "content_type", "") or "application/octet-stream"
            mat.file_size = f.size
        mat.save()

        # Notify all enrolled students inside Student Portal
        tab = "assignments" if mat.material_type == StudyMaterial.TYPE_ASSIGNMENT else "materials"
        link_url = reverse("portal:student_classroom_detail", kwargs={"pk": classroom.pk}) + f"?tab={tab}"
        uploader_name = member.full_name if member else "Library Admin"
        for enrollment in classroom.enrollments.select_related("student"):
            create_portal_notification(
                library=library,
                member=enrollment.student,
                title=f"New material in {classroom.name}: {mat.title}"[:180],
                message=f"{uploader_name} uploaded {mat.get_material_type_display()}: {mat.title}.",
                notif_type=PortalNotification.TYPE_STUDY_MATERIAL,
                link_url=link_url,
            )

        messages.success(request, f'Study material "{mat.title}" uploaded and shared with students.')
    else:
        for err_list in form.errors.values():
            for err in err_list:
                messages.error(request, err)
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="materials")


@login_required
@require_POST
def teacher_evaluate_submission(request, pk):
    """Evaluate a student's Assignment submission with status, marks, and feedback."""
    from decimal import Decimal, InvalidOperation

    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    sub = get_object_or_404(
        AssignmentSubmission.objects.select_related("classroom", "material", "material__subject", "student"),
        pk=pk,
        classroom__library=library,
    )
    if not is_admin:
        if not sub.classroom.has_teacher(member):
            raise Http404("Unauthorized")
        if sub.material.subject and not teacher_can_manage_subject(
            sub.classroom, sub.material.subject, member=member, is_admin=False
        ):
            return HttpResponseForbidden("You are not authorized to evaluate submissions for this subject.")

    st = (request.POST.get("status") or AssignmentSubmission.STATUS_EVALUATED).strip()
    if st not in (AssignmentSubmission.STATUS_SUBMITTED, AssignmentSubmission.STATUS_UNDER_REVIEW, AssignmentSubmission.STATUS_EVALUATED):
        st = AssignmentSubmission.STATUS_EVALUATED

    raw_marks = (request.POST.get("marks_obtained") or "").strip()
    marks_val = None
    if raw_marks != "":
        try:
            marks_val = Decimal(raw_marks).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            messages.error(request, "Enter valid numeric marks.")
            return _classroom_detail_redirect(sub.classroom_id, is_admin, tab="submissions")
        if marks_val < Decimal("0.00"):
            messages.error(request, "Marks cannot be negative.")
            return _classroom_detail_redirect(sub.classroom_id, is_admin, tab="submissions")
        if sub.material.max_marks is not None and marks_val > sub.material.max_marks:
            messages.error(request, f"Marks cannot exceed maximum marks ({sub.material.max_marks}).")
            return _classroom_detail_redirect(sub.classroom_id, is_admin, tab="submissions")

    sub.status = st
    sub.marks_obtained = marks_val
    sub.teacher_feedback = " ".join((request.POST.get("teacher_feedback") or "").split())[:2000]
    sub.evaluated_by = member
    sub.evaluated_at = timezone.now()
    sub.save(update_fields=["status", "marks_obtained", "teacher_feedback", "evaluated_by", "evaluated_at", "updated_at"])

    if sub.classroom.allow_submit_assignments:
        create_portal_notification(
            library=library,
            member=sub.student,
            title=f"Assignment {sub.get_status_display()}: {sub.material.title}"[:180],
            message=(f"Marks: {sub.marks_obtained}. " if sub.marks_obtained is not None else "") + (sub.teacher_feedback[:160] or "Check feedback in Assignments."),
            notif_type=PortalNotification.TYPE_GENERAL,
            link_url=reverse("portal:student_classroom_detail", kwargs={"pk": sub.classroom_id}) + "?tab=assignments",
        )
    messages.success(request, f"Evaluation saved for {sub.student.full_name}.")
    return _classroom_detail_redirect(sub.classroom_id, is_admin, tab="submissions")


@login_required
@require_POST
def teacher_delete_material(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    mat = get_object_or_404(StudyMaterial.objects.select_related("classroom", "subject"), pk=pk, classroom__library=library)
    if not is_admin:
        if not mat.classroom.has_teacher(member):
            raise Http404("Unauthorized")
        if mat.subject and not teacher_can_manage_subject(mat.classroom, mat.subject, member=member, is_admin=False):
            return HttpResponseForbidden("Cannot remove materials for an unassigned subject.")
    classroom_id = mat.classroom_id
    mat.delete()
    messages.info(request, "Study material removed.")
    return _classroom_detail_redirect(classroom_id, is_admin, tab="materials")


@login_required
def download_study_material(request, pk):
    """Download or safely preview binary study material for authorized Teacher/Admin or enrolled Student."""
    admin_lib = getattr(request.user, "library", None)
    member, member_lib = _resolve_member_and_library(request.user)

    if admin_lib is not None and admin_lib.is_academic_institution:
        mat = get_object_or_404(StudyMaterial, pk=pk, classroom__library=admin_lib)
    elif member is not None and member_lib is not None and member.status == "active":
        mat = get_object_or_404(StudyMaterial, pk=pk, classroom__library=member_lib)
        is_owner_teacher = (
            member.role == "teacher"
            and mat.classroom.has_teacher(member)
            and role_has_portal_access(member_lib, "teacher")
        )
        is_enrolled_student = (
            member.role == "student"
            and role_has_portal_access(member_lib, "student")
            and ClassroomEnrollment.objects.filter(classroom=mat.classroom, student=member).exists()
        )
        if not (is_owner_teacher or is_enrolled_student):
            raise Http404("Access denied")
    else:
        raise Http404("Unauthorized")

    if not mat.has_file:
        if mat.external_url and mat.external_url.lower().startswith(("http://", "https://")):
            return redirect(mat.external_url)
        raise Http404("No file attached")

    safe_name = sanitize_filename(mat.file_name or f"material_{mat.pk}", default=f"material_{mat.pk}")
    disposition = (request.GET.get("disposition") or "attachment").strip().lower()
    mime = (mat.file_mime_type or "").lower()
    safe_preview_mimes = (
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "text/plain",
        "text/csv",
    )
    if disposition == "inline" and mime in safe_preview_mimes:
        resp = HttpResponse(bytes(mat.file_data), content_type=mime)
        resp["Content-Disposition"] = f'inline; filename="{safe_name}"'
        resp["X-Frame-Options"] = "SAMEORIGIN"
    else:
        resp = HttpResponse(bytes(mat.file_data), content_type="application/octet-stream")
        resp["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


# ── Class Schedule (Online & Physical) ───────────────────────────────────────

@login_required
@require_POST
def teacher_save_schedule(request, pk):
    from django.core.exceptions import ValidationError as DjangoValidationError

    target_cls_raw = (request.POST.get("target_classroom_id") or "").strip()
    resolved_pk = int(target_cls_raw) if target_cls_raw.isdigit() else pk
    library, member, is_admin, classroom = _resolve_classroom_actor(request, resolved_pk)
    is_full, _, assigned_subjects = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    sched_id = (request.POST.get("schedule_id") or "").strip()
    existing = get_object_or_404(ClassroomSchedule, pk=sched_id, classroom=classroom) if sched_id.isdigit() else None
    if existing is not None and not is_admin:
        if not is_full and existing.teacher_id != member.pk and (
            not existing.subject or not teacher_can_manage_subject(classroom, existing.subject, member=member, is_admin=False)
        ):
            return HttpResponseForbidden("You cannot edit another teacher's class schedule.")

    allowed_subj_qs = classroom.subjects.order_by("name") if is_full else assigned_subjects
    allowed_teachers = (
        Member.objects.filter(owner=library.user, role="teacher", status="active")
        if is_full
        else Member.objects.filter(pk=member.pk)
    )
    form = ClassroomScheduleForm(
        request.POST,
        instance=existing,
        classroom=classroom,
        library=library,
        allowed_subjects=allowed_subj_qs,
        allowed_teachers=allowed_teachers,
    )
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="schedule")

    sched = form.save(commit=False)
    if sched.subject and not teacher_can_manage_subject(classroom, sched.subject, member=member, is_admin=is_admin):
        return HttpResponseForbidden("You are not assigned to schedule classes for this subject.")
    sched.library = library
    sched.classroom = classroom
    sched.subject_name = sched.subject.name if sched.subject else (classroom.subject or "")
    sched.created_by_admin = is_admin
    if sched.topic:
        canonical_topics = sync_classroom_topics_from_text(
            classroom, sched.topic, subject=sched.subject, created_by=member
        )
        if canonical_topics:
            sched.topic = ", ".join(canonical_topics)[:250]
    try:
        sched.full_clean()
    except DjangoValidationError as exc:
        for err in exc.messages:
            messages.error(request, err)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="schedule")
    sched.save()

    action_label = "updated" if existing is not None else "saved"
    messages.success(
        request,
        f"{sched.get_class_mode_display()} schedule {action_label} for {sched.class_date.strftime('%d %b %Y')}.",
    )
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="schedule")


@login_required
@require_POST
def teacher_schedule_action(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    sched = get_object_or_404(ClassroomSchedule.objects.select_related("classroom", "subject"), pk=pk, library=library)
    if not is_admin:
        if not sched.classroom.has_teacher(member):
            raise Http404("Unauthorized")
        is_full, _, _ = get_actor_subject_scope(sched.classroom, member=member, is_admin=False)
        if not is_full:
            if sched.subject:
                if not teacher_can_manage_subject(sched.classroom, sched.subject, member=member, is_admin=False):
                    return HttpResponseForbidden("You cannot modify schedules for another teacher's subject.")
            elif sched.teacher_id != member.pk:
                return HttpResponseForbidden("You cannot modify schedules belonging to another teacher.")

    action = (request.POST.get("action") or "").strip().lower()
    cls_id = sched.classroom_id
    if action == "cancel":
        mark_schedule_status(sched, new_status=ClassroomSchedule.STATUS_CANCELLED)
        messages.info(request, "Class schedule marked as Cancelled.")
    elif action == "not_conducted":
        mark_schedule_status(sched, new_status=ClassroomSchedule.STATUS_NOT_CONDUCTED)
        messages.info(request, "Class schedule marked as Not Conducted.")
    elif action == "complete":
        mark_schedule_status(sched, new_status=ClassroomSchedule.STATUS_COMPLETED)
        messages.success(request, "Class schedule marked as Conducted / Completed.")
    elif action == "reopen":
        mark_schedule_status(sched, new_status=ClassroomSchedule.STATUS_UPCOMING)
        messages.success(request, "Class schedule restored.")
    elif action == "reschedule":
        from django.core.exceptions import ValidationError as DjangoValidationError

        new_date_raw = (request.POST.get("new_date") or "").strip()
        new_start_raw = (request.POST.get("new_start_time") or "").strip()
        new_end_raw = (request.POST.get("new_end_time") or "").strip()
        new_topic = (request.POST.get("new_topic") or "").strip()
        try:
            new_d = date.fromisoformat(new_date_raw)
            new_st = datetime.strptime(new_start_raw, "%H:%M").time()
            new_et = datetime.strptime(new_end_raw, "%H:%M").time()
            new_sched = reschedule_classroom_schedule(
                sched,
                new_date=new_d,
                new_start_time=new_st,
                new_end_time=new_et,
                new_topic=new_topic,
            )
            messages.success(
                request,
                f"Class rescheduled to {new_sched.class_date.strftime('%d %b %Y')} "
                f"({new_sched.start_time.strftime('%H:%M')}–{new_sched.end_time.strftime('%H:%M')}).",
            )
        except (ValueError, DjangoValidationError) as exc:
            err_msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            messages.error(request, err_msg or "Enter valid reschedule date and time values.")
    elif action == "delete":
        sched.delete()
        messages.info(request, "Class schedule deleted.")
    return _classroom_detail_redirect(cls_id, is_admin, tab="schedule")


# ── Attendance Management ────────────────────────────────────────────────────

@login_required
def teacher_attendance_match_schedule_api(request, pk):
    """Return matching active scheduled classes for Date + Subject in Manual Attendance Entry."""
    try:
        library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    except Http404:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=403)
    is_full, _, _ = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    raw_date = (request.GET.get("date") or "").strip()
    try:
        target_date = date.fromisoformat(raw_date)
    except ValueError:
        return JsonResponse({"success": True, "schedules": []})

    raw_subj = (request.GET.get("subject") or "").strip()
    subj_obj = classroom.subjects.filter(pk=int(raw_subj)).first() if raw_subj.isdigit() else None
    matches = find_matching_schedules_for_attendance(
        classroom,
        target_date,
        subject=subj_obj,
        member=member,
        is_full_manager=is_full,
    )
    items = []
    for sc in matches:
        linked = sc.linked_attendance_session
        completed = bool(
            linked is not None
            and linked.attendance_status == ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED
        )
        items.append({
            "id": sc.pk,
            "subject_id": sc.subject_id,
            "subject_name": sc.display_subject,
            "topic": sc.topic,
            "batch_label": sc.display_batch,
            "teacher_name": sc.teacher.full_name if sc.teacher else classroom.teacher.full_name,
            "start_time": sc.start_time.strftime("%H:%M"),
            "end_time": sc.end_time.strftime("%H:%M"),
            "time_display": f"{sc.start_time.strftime('%I:%M %p')} – {sc.end_time.strftime('%I:%M %p')}",
            "attendance_completed": completed,
            "session_id": linked.pk if linked is not None else None,
        })
    return JsonResponse({"success": True, "schedules": items})


@login_required
@require_POST
def teacher_save_attendance(request, pk):
    is_json_req = "application/json" in (request.content_type or "").lower() or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    target_cls_raw = (request.POST.get("target_classroom_id") or "").strip()
    resolved_pk = int(target_cls_raw) if target_cls_raw.isdigit() else pk
    library, member, is_admin, classroom = _resolve_classroom_actor(request, resolved_pk)
    is_full, allowed_subj_ids, assigned_subjects = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    submitted_subj_raw = (request.POST.get("subject") or "").strip()
    if not is_full:
        if not submitted_subj_raw or (submitted_subj_raw.isdigit() and int(submitted_subj_raw) not in allowed_subj_ids):
            return HttpResponseForbidden("You are not assigned to record attendance for this subject.")

    allowed_subj_qs = classroom.subjects.order_by("name") if is_full else assigned_subjects
    form = ClassroomAttendanceSessionForm(
        request.POST,
        classroom=classroom,
        allowed_subjects=allowed_subj_qs,
        is_full_manager=is_full,
    )
    if not form.is_valid():
        err_list = [err for errs in form.errors.values() for err in errs]
        if is_json_req:
            return JsonResponse({"success": False, "error": "; ".join(err_list)}, status=400)
        for err in err_list:
            messages.error(request, err)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="attendance")

    schedule_obj = None
    sched_raw = (request.POST.get("schedule_id") or "").strip()
    if sched_raw.isdigit():
        schedule_obj = ClassroomSchedule.objects.filter(
            pk=int(sched_raw), classroom=classroom, library=library
        ).select_related("subject", "teacher").first()
        if schedule_obj is None:
            if is_json_req:
                return JsonResponse({"success": False, "error": "Selected scheduled class was not found."}, status=404)
            messages.error(request, "Selected scheduled class was not found.")
            return _classroom_detail_redirect(classroom.pk, is_admin, tab="attendance")

    enrolled_ids = set(
        ClassroomEnrollment.objects.filter(classroom=classroom).values_list("student_id", flat=True)
    )
    entries = {}
    for key, val in request.POST.items():
        if not key.startswith("status_"):
            continue
        stu_raw = key[len("status_"):].strip()
        if not stu_raw.isdigit():
            continue
        stu_pk = int(stu_raw)
        if stu_pk not in enrolled_ids:
            return HttpResponseForbidden("Student is not enrolled in this classroom.")
        status_val = (val or "").strip().lower()
        if status_val:
            remarks_val = request.POST.get(f"remarks_{stu_pk}", "")
            entries[stu_pk] = (status_val, remarks_val)

    editing_raw = (request.POST.get("session_id") or "").strip()
    editing_session_id = int(editing_raw) if editing_raw.isdigit() else None
    allow_extra = (request.POST.get("allow_extra_session") or "").strip() in ("1", "true", "yes", "on")

    try:
        sess, created, metrics = save_classroom_attendance_session(
            classroom=classroom,
            library=library,
            attendance_date=form.cleaned_data["attendance_date"],
            subject=form.cleaned_data.get("subject"),
            session_label=form.cleaned_data.get("session_label") or ClassroomAttendanceSession.DEFAULT_SESSION_LABEL,
            academic_session=form.cleaned_data.get("academic_session") or "",
            notes=form.cleaned_data.get("notes") or "",
            batch_label=form.cleaned_data.get("batch_label") or "",
            schedule=schedule_obj,
            class_status=form.cleaned_data.get("class_status") or ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED,
            actual_start_time=form.cleaned_data.get("actual_start_time"),
            actual_end_time=form.cleaned_data.get("actual_end_time"),
            allow_extra_session=allow_extra,
            taken_by=member,
            entries=entries,
            editing_session_id=editing_session_id,
            member=member,
            is_admin=is_admin,
        )
    except PermissionError as exc:
        if is_json_req:
            return JsonResponse({"success": False, "error": str(exc)}, status=403)
        return HttpResponseForbidden(str(exc))
    except ValueError as exc:
        if is_json_req:
            return JsonResponse({"success": False, "error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="attendance")

    if sess.attendance_status == ClassroomAttendanceSession.ATTENDANCE_STATUS_NOT_APPLICABLE:
        ok_msg = f"Class on {sess.attendance_date.strftime('%d %b %Y')} ({sess.display_subject}) recorded as {sess.get_class_status_display()}."
    else:
        verb = "saved" if created else "updated"
        ok_msg = (
            f"Attendance {verb} for {sess.attendance_date.strftime('%d %b %Y')} ({sess.display_subject}): "
            f"{metrics['present']} Present, {metrics['absent']} Absent."
        )
    messages.success(request, ok_msg)
    if is_json_req:
        return JsonResponse({"success": True, "session_id": sess.pk, "message": ok_msg, "metrics": metrics})
    return _classroom_detail_redirect(classroom.pk, is_admin, tab="attendance")


@_portal_required("teacher")
def teacher_overall_attendance_details(request, pk):
    """Teacher Portal: Complete Overall Attendance Details Page (3 stacked reports)."""
    library, member, _is_admin, classroom = _resolve_classroom_actor(request, pk)
    details_ctx = get_teacher_overall_attendance_details_context(classroom, member=member)
    return render(
        request,
        "portal/teacher/overall_attendance_details.html",
        {
            **_portal_base_ctx(member, library),
            "classroom": classroom,
            **details_ctx,
        },
    )


@_portal_required("teacher")
def teacher_attendance_overview(request):
    """Redirect legacy overview URL straight into the teacher's Classroom Attendance tab."""
    member = request.portal_member
    library = request.portal_library
    if not library.is_academic_institution:
        raise Http404("Unauthorized")
    first_cls = (
        get_teacher_classrooms_queryset(library, member)
        .filter(is_active=True)
        .order_by("-created_at", "name")
        .first()
    )
    if first_cls is not None:
        return _classroom_detail_redirect(first_cls.pk, False, tab="attendance")
    return redirect("portal:teacher_classrooms")


@_portal_required("teacher")
@require_POST
def teacher_save_attendance_policy(request):
    """Save Classroom, Subject, or Default minimum attendance threshold from Classroom Attendance."""
    member = request.portal_member
    library = request.portal_library
    if not library.is_academic_institution:
        raise Http404("Unauthorized")

    cls_raw = (request.POST.get("classroom_id") or "").strip()
    subj_raw = (request.POST.get("subject_id") or "").strip()
    pct_raw = (request.POST.get("minimum_percentage") or "").strip()
    return_cls_raw = (request.POST.get("return_classroom_id") or "").strip()

    teacher_classrooms = get_teacher_classrooms_queryset(library, member)
    cls_obj = teacher_classrooms.filter(pk=int(cls_raw)).first() if cls_raw.isdigit() else None
    subj_obj = (
        ClassroomSubject.objects.filter(pk=int(subj_raw), classroom__in=teacher_classrooms)
        .select_related("classroom")
        .first()
        if subj_raw.isdigit()
        else None
    )
    if subj_raw.isdigit() and subj_obj is None:
        return HttpResponseForbidden("You do not have permission to configure policy for that subject.")
    if cls_raw.isdigit() and cls_obj is None:
        return HttpResponseForbidden("You do not have permission to configure policy for that classroom.")
    if subj_obj is not None:
        cls_obj = subj_obj.classroom
        if not teacher_can_manage_subject(cls_obj, subj_obj, member=member, is_admin=False):
            return HttpResponseForbidden("You are not authorized to set attendance policy for this subject.")
    elif cls_obj is not None:
        is_full_m, _, _ = get_actor_subject_scope(cls_obj, member=member, is_admin=False)
        if not is_full_m:
            return HttpResponseForbidden("Only the Classroom Creator or Assigned Class Teacher can set classroom-wide policy.")
    else:
        has_managed_cls = any(
            get_actor_subject_scope(c, member=member, is_admin=False)[0]
            for c in teacher_classrooms
        )
        if not has_managed_cls:
            return HttpResponseForbidden("Only a Classroom Creator or Assigned Class Teacher can update the default minimum policy.")

    try:
        pct_val = Decimal(pct_raw).quantize(Decimal("0.01"))
        save_attendance_policy(
            library=library,
            minimum_percentage=pct_val,
            classroom=cls_obj,
            subject=subj_obj,
            updated_by=member,
        )
        messages.success(request, f"Minimum attendance policy updated to {pct_val}%.")
    except (InvalidOperation, ValueError) as exc:
        messages.error(request, str(exc) or "Enter a valid percentage between 0 and 100.")

    target_return_cls = None
    if return_cls_raw.isdigit() and teacher_classrooms.filter(pk=int(return_cls_raw)).exists():
        target_return_cls = int(return_cls_raw)
    elif cls_obj is not None:
        target_return_cls = cls_obj.pk
    if target_return_cls is not None:
        return _classroom_detail_redirect(target_return_cls, False, tab="attendance")
    return redirect("portal:teacher_classrooms")


@login_required
@require_POST
def teacher_delete_attendance_session(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    sess = get_object_or_404(
        ClassroomAttendanceSession.objects.select_related("classroom", "subject", "schedule"),
        pk=pk,
        library=library,
    )
    classroom = sess.classroom
    if not is_admin:
        if not classroom.has_teacher(member):
            raise Http404("Unauthorized")
        is_full, allowed_subj_ids, _ = get_actor_subject_scope(classroom, member=member, is_admin=False)
        if not is_full and sess.subject_id not in allowed_subj_ids:
            return HttpResponseForbidden("You cannot delete an attendance session outside your assigned subject(s).")

    label = f"{sess.attendance_date.strftime('%d %b %Y')} ({sess.display_subject} · {sess.session_label})"
    cls_pk = classroom.pk
    linked_sched = sess.schedule
    with db_transaction.atomic():
        sess.delete()
        if linked_sched is not None and linked_sched.status in (
            ClassroomSchedule.STATUS_CONDUCTED,
            ClassroomSchedule.STATUS_COMPLETED,
        ):
            linked_sched.status = ClassroomSchedule.STATUS_UPCOMING
            linked_sched.save(update_fields=["status", "updated_at"])
    messages.success(request, f"Deleted attendance session: {label}.")
    return _classroom_detail_redirect(cls_pk, is_admin, tab="attendance")


# ── Bulk Excel Result Management ─────────────────────────────────────────────

@login_required
@require_POST
def teacher_result_create(request, pk):
    from decimal import Decimal, InvalidOperation

    library, member, is_admin, classroom = _resolve_classroom_actor(request, pk)
    ensure_classroom_default_subject(classroom)
    form = ClassroomResultAssessmentForm(request.POST)
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="results")

    subject_ids = request.POST.getlist("subject_ids")
    all_subs = {str(s.pk): s for s in classroom.subjects.all()}
    selected_subs = [all_subs[sid] for sid in subject_ids if sid in all_subs]
    if not selected_subs:
        selected_subs = list(classroom.subjects.all())
    if not selected_subs:
        messages.error(request, "Add at least one subject to the classroom before creating a result.")
        return _classroom_detail_redirect(classroom.pk, is_admin, tab="results")

    cd = form.cleaned_data
    res_type = (cd.get("custom_result_type") or "").strip() if cd["result_type"] == "custom" else cd["result_type"]
    if not res_type:
        res_type = "term_result"

    with db_transaction.atomic():
        assess = ClassroomResultAssessment.objects.create(
            library=library,
            classroom=classroom,
            created_by_member=member,
            academic_session=cd["academic_session"],
            exam_name=cd["exam_name"],
            result_type=res_type,
            term_or_semester=cd.get("term_or_semester", ""),
            status=ClassroomResultAssessment.STATUS_DRAFT,
            publication_date=cd.get("publication_date"),
        )
        for s in selected_subs:
            try:
                max_m = Decimal(str(request.POST.get(f"max_marks_{s.pk}") or "100").strip())
                pass_m = Decimal(str(request.POST.get(f"passing_marks_{s.pk}") or "35").strip())
            except (InvalidOperation, ValueError):
                max_m = Decimal("100.00")
                pass_m = Decimal("35.00")
            if max_m <= Decimal("0"):
                max_m = Decimal("100.00")
            if pass_m < Decimal("0") or pass_m > max_m:
                pass_m = Decimal("0.00")
            ClassroomResultSubject.objects.create(
                assessment=assess,
                classroom_subject=s,
                max_marks=max_m,
                passing_marks=pass_m,
            )
        ClassroomResultAuditLog.objects.create(
            assessment=assess,
            actor_member=member,
            actor_label=member.full_name if member else "Admin",
            action="create",
            summary=f'Created draft result "{assess.exam_name}" with {len(selected_subs)} subject(s).',
        )

    messages.success(request, f'Result "{assess.exam_name}" created in Draft status.')
    detail_url_name = "portal:admin_result_detail" if is_admin else "portal:teacher_result_detail"
    return redirect(detail_url_name, pk=assess.pk)


@login_required
def teacher_result_detail(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    classroom = assess.classroom
    if not is_admin and not classroom.has_teacher(member):
        raise Http404("Unauthorized")

    is_full, allowed_ids, assigned_subjects = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    res_subjects = list(assess.subjects.select_related("classroom_subject").order_by("classroom_subject__name"))
    enrollments = list(
        ClassroomEnrollment.objects.filter(classroom=classroom)
        .select_related("student")
        .order_by("student__roll_number", "student__first_name", "student__last_name")
    )
    marks_map = {
        (m.student_id, m.result_subject_id): m
        for m in assess.marks.all()
    }

    student_matrix = []
    missing_cells = 0
    for enr in enrollments:
        stu = enr.student
        row_marks = []
        for rs in res_subjects:
            m_obj = marks_map.get((stu.pk, rs.pk))
            if m_obj is None or m_obj.marks_obtained is None:
                missing_cells += 1
            row_marks.append({
                "rs": rs,
                "mark": m_obj.marks_obtained if m_obj else None,
                "can_edit": is_full or (allowed_ids is not None and rs.classroom_subject_id in allowed_ids),
            })
        student_matrix.append({"student": stu, "cells": row_marks})

    preview_key = f"result_excel_preview_{assess.pk}"
    excel_preview = request.session.get(preview_key)
    audit_logs = list(assess.audit_logs.all()[:30])

    ctx = {
        "library": library,
        "is_admin_classroom_view": is_admin,
        "base_template": "dashboard_base.html" if is_admin else "portal/teacher/base_teacher.html",
        "classroom": classroom,
        "assessment": assess,
        "res_subjects": res_subjects,
        "student_matrix": student_matrix,
        "missing_cells": missing_cells,
        "is_full_manager": is_full,
        "allowed_subject_ids": allowed_ids,
        "excel_preview": excel_preview,
        "audit_logs": audit_logs,
    }
    if member is not None:
        ctx.update(_portal_base_ctx(member, library))
    return render(request, "portal/teacher/result_detail.html", ctx)


@login_required
def teacher_result_excel_template(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    if not is_admin and not assess.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    xlsx_bytes = generate_result_excel_bytes(assess)
    safe_name = sanitize_filename(f"{assess.classroom.class_code}_{assess.exam_name}_marks_template.xlsx", default="marks_template.xlsx")
    resp = HttpResponse(
        xlsx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    return resp


@login_required
@require_POST
def teacher_result_excel_upload(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    if not is_admin and not assess.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    excel_file = request.FILES.get("excel_file")
    if excel_file is None:
        messages.error(request, "Please select an Excel (.xlsx) file to upload and validate.")
        return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)

    excel_file.seek(0)
    validation = parse_and_validate_result_excel(
        excel_file.read(),
        assess,
        library,
        member=member,
        is_admin=is_admin,
    )
    request.session[f"result_excel_preview_{assess.pk}"] = validation
    request.session.modified = True

    if validation["valid"]:
        messages.info(
            request,
            f"Excel validated successfully ({validation['summary']['updates_count']} updates ready, "
            f"{validation['summary']['blank_cells']} blank cells preserved). Review preview and click Confirm Upload to save.",
        )
    else:
        messages.error(
            request,
            f"Validation found {validation['summary']['error_count']} error(s). Nothing was saved to database.",
        )
    return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)


@login_required
@require_POST
def teacher_result_excel_confirm(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    if not is_admin and not assess.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    preview_key = f"result_excel_preview_{assess.pk}"
    preview = request.session.get(preview_key)
    if not preview or not preview.get("valid"):
        messages.error(request, "No valid validated Excel preview found. Fix errors and re-upload first.")
        return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)

    try:
        saved_count = commit_validated_result_updates(
            assess,
            preview.get("updates", []),
            member=member,
            is_admin=is_admin,
            actor_label=member.full_name if member else "Admin",
        )
        request.session.pop(preview_key, None)
        messages.success(request, f"Successfully saved {saved_count} mark entry/entries.")
    except (PermissionError, ValueError) as exc:
        messages.error(request, str(exc))

    return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)


@login_required
@require_POST
def teacher_result_manual_save(request, pk):
    from decimal import Decimal, InvalidOperation

    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    classroom = assess.classroom
    if not is_admin and not classroom.has_teacher(member):
        raise Http404("Unauthorized")

    res_subjects = {rs.pk: rs for rs in assess.subjects.select_related("classroom_subject")}
    enrolled_pks = set(ClassroomEnrollment.objects.filter(classroom=classroom).values_list("student_id", flat=True))
    reason = " ".join((request.POST.get("correction_reason") or "").split())[:300]

    changed = 0
    with db_transaction.atomic():
        for key, raw_val in request.POST.items():
            if not key.startswith("mark_"):
                continue
            parts = key.split("_")
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                continue
            stu_pk = int(parts[1])
            rs_pk = int(parts[2])
            if stu_pk not in enrolled_pks or rs_pk not in res_subjects:
                continue
            rs = res_subjects[rs_pk]
            if not teacher_can_manage_subject(classroom, rs.classroom_subject, member=member, is_admin=is_admin):
                continue

            val_s = (raw_val or "").strip()
            if val_s == "":
                # Do NOT overwrite blank cell unless explicitly cleared; preserve untouched
                continue
            try:
                mark_dec = Decimal(val_s).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                messages.error(request, f"Invalid numeric mark '{val_s}' for {rs.classroom_subject.name}.")
                return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)
            if mark_dec < Decimal("0.00") or mark_dec > rs.max_marks:
                messages.error(request, f"Marks ({mark_dec}) must be between 0 and {rs.max_marks} for {rs.classroom_subject.name}.")
                return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)

            existing = ClassroomResultMark.objects.filter(assessment=assess, result_subject=rs, student_id=stu_pk).first()
            if existing is None or existing.marks_obtained != mark_dec:
                ClassroomResultMark.objects.update_or_create(
                    assessment=assess,
                    result_subject=rs,
                    student_id=stu_pk,
                    defaults={
                        "marks_obtained": mark_dec,
                        "updated_by": member,
                        "updated_by_label": member.full_name if member else "Admin",
                    },
                )
                changed += 1

        if changed:
            action = "correction" if assess.status == ClassroomResultAssessment.STATUS_PUBLISHED else "manual_edit"
            ClassroomResultAuditLog.objects.create(
                assessment=assess,
                actor_member=member,
                actor_label=member.full_name if member else "Admin",
                action=action,
                summary=f"Updated {changed} mark entries manually." + (f" Reason: {reason}" if reason else ""),
                details_json={"changed": changed, "reason": reason},
            )

    messages.success(request, f"Saved {changed} mark update(s).")
    return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)


@login_required
@require_POST
def teacher_result_publish(request, pk):
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    is_full, _, _ = get_actor_subject_scope(assess.classroom, member=member, is_admin=is_admin)
    if not is_full:
        return HttpResponseForbidden("Only Admin or Class Teacher can publish classroom results.")

    assess.status = ClassroomResultAssessment.STATUS_PUBLISHED
    assess.published_at = timezone.now()
    if not assess.publication_date:
        assess.publication_date = date.today()
    assess.save(update_fields=["status", "published_at", "publication_date", "updated_at"])

    ClassroomResultAuditLog.objects.create(
        assessment=assess,
        actor_member=member,
        actor_label=member.full_name if member else "Admin",
        action="publish",
        summary=f'Published result "{assess.exam_name}".',
    )

    link_url = reverse("portal:student_classroom_detail", kwargs={"pk": assess.classroom_id}) + "?tab=results"
    for enr in assess.classroom.enrollments.select_related("student"):
        create_portal_notification(
            library=library,
            member=enr.student,
            title=f"Result Published: {assess.exam_name}"[:180],
            message=f"Results for {assess.classroom.name} ({assess.academic_session}) are now available in My Results.",
            notif_type=PortalNotification.TYPE_GENERAL,
            link_url=link_url,
        )

    messages.success(request, f'Result "{assess.exam_name}" published to students.')
    return redirect("portal:admin_result_detail" if is_admin else "portal:teacher_result_detail", pk=assess.pk)


@login_required
@require_POST
def teacher_result_delete(request, pk):
    """Allow deleting a result assessment ONLY while it is in Draft status."""
    library, member, is_admin, _ = _resolve_classroom_actor(request, None)
    assess = get_object_or_404(ClassroomResultAssessment.objects.select_related("classroom"), pk=pk, library=library)
    if not is_admin and not assess.classroom.has_teacher(member):
        raise Http404("Unauthorized")

    is_full, _, _ = get_actor_subject_scope(assess.classroom, member=member, is_admin=is_admin)
    if not (is_full or (member is not None and assess.created_by_member_id == member.pk)):
        return HttpResponseForbidden("Only Admin, Class Teacher, or the draft creator can delete this draft result.")

    with db_transaction.atomic():
        locked = ClassroomResultAssessment.objects.select_for_update().get(pk=assess.pk, library=library)
        if locked.status != ClassroomResultAssessment.STATUS_DRAFT:
            return HttpResponseForbidden("Published results cannot be deleted.")
        exam_name = locked.exam_name
        classroom_id = locked.classroom_id
        locked.delete()

    messages.info(request, f'Draft result "{exam_name}" deleted.')
    return _classroom_detail_redirect(classroom_id, is_admin, tab="results")


@_portal_required("teacher")
def teacher_books(request):
    member = request.portal_member
    library = request.portal_library
    q = (request.GET.get("q") or "").strip()
    availability = (request.GET.get("availability") or "").strip()
    category_id = (request.GET.get("category") or "").strip()
    books = _annotate_books_for_portal(library, member, q, availability, category_id)
    categories = Category.objects.filter(owner=library.user).order_by("name")
    return render(
        request,
        "portal/teacher/books.html",
        {
            **_portal_base_ctx(member, library),
            "books": books,
            "categories": categories,
            "q": q,
            "availability": availability,
            "selected_category": category_id,
        },
    )


@_portal_required("teacher")
def teacher_loans(request):
    member = request.portal_member
    library = request.portal_library
    active_loans, history_loans = _loans_with_time_period(library, member)
    return render(
        request,
        "portal/teacher/loans.html",
        {
            **_portal_base_ctx(member, library),
            "active_loans": active_loans,
            "history_loans": history_loans,
        },
    )


@_portal_required("teacher")
def teacher_prebookings(request):
    member = request.portal_member
    library = request.portal_library
    prebookings = (
        BookPreBooking.objects.filter(member=member, library=library)
        .select_related("book", "book_copy")
        .order_by("-created_at")
    )
    return render(
        request,
        "portal/teacher/prebookings.html",
        {
            **_portal_base_ctx(member, library),
            "prebookings": prebookings,
        },
    )


@_portal_required("teacher")
@require_POST
def teacher_prebook_book(request, book_id):
    return _place_prebooking_action(
        request, request.portal_member, request.portal_library, book_id, "portal:teacher_prebookings"
    )


@_portal_required("teacher")
@require_POST
def teacher_cancel_prebooking(request, pk):
    return _cancel_prebooking_action(
        request, request.portal_member, request.portal_library, pk, "portal:teacher_prebookings"
    )


# ─────────────────────────────────────────────────────────────────────────────
# RURAL / URBAN LIBRARY MEMBER PORTAL
# ─────────────────────────────────────────────────────────────────────────────

@_portal_required("general")
def member_dashboard(request):
    member = request.portal_member
    library = request.portal_library

    if member.status == "membership_closed":
        from members.models import MemberRenewalRequest

        latest_renewal = (
            MemberRenewalRequest.objects
            .filter(member=member, library=library)
            .order_by("-created_at")
            .first()
        )

        member_cfg = getattr(library, "member_settings", None)

        return render(
            request,
            "portal/member/dashboard.html",
            {
                **_portal_base_ctx(member, library),
                "membership_closed": True,
                "renewal_request": latest_renewal,
                "monthly_membership_fee": getattr(
                    member_cfg, "monthly_membership_fee", 0
                ),
            },
        )

    active_loans, history_loans = _loans_with_time_period(library, member)
    prebookings = BookPreBooking.objects.filter(
        member=member,
        library=library,
        status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
    ).select_related("book")

    books_qs = Book.objects.filter(owner=library.user)
    total_titles = books_qs.count()
    in_stock_titles = books_qs.filter(
        copies__status=BookCopy.Status.AVAILABLE
    ).distinct().count()
    on_rent_copies = BookCopy.objects.filter(
        book__owner=library.user,
        status=BookCopy.Status.BORROWED,
    ).count()

    return render(
        request,
        "portal/member/dashboard.html",
        {
            **_portal_base_ctx(member, library),
            "membership_closed": False,
            "active_loans": active_loans,
            "history_count": len(history_loans),
            "prebookings": prebookings,
            "total_titles": total_titles,
            "in_stock_titles": in_stock_titles,
            "on_rent_copies": on_rent_copies,
        },
    )


@_portal_required("general")
def member_books(request):
    """Books inside the Member's subscribed library (In Stock vs On Rent / Unavailable + Pre-book)."""
    member = request.portal_member
    library = request.portal_library
    q = (request.GET.get("q") or "").strip()
    availability = (request.GET.get("availability") or "").strip()
    category_id = (request.GET.get("category") or "").strip()

    books = _annotate_books_for_portal(library, member, q, availability, category_id)
    categories = Category.objects.filter(owner=library.user).order_by("name")
    return render(
        request,
        "portal/member/books.html",
        {
            **_portal_base_ctx(member, library),
            "books": books,
            "categories": categories,
            "q": q,
            "availability": availability,
            "selected_category": category_id,
        },
    )


@_portal_required("general")
def member_library_catalog(request):
    """
    Search which Rural/Urban public library has which book, and view availability per library.
    """
    member = request.portal_member
    library = request.portal_library
    q = (request.GET.get("q") or "").strip()
    lib_id = (request.GET.get("library_id") or "").strip()

    public_libraries = Library.objects.exclude(
        institute_type__in=Library.ACADEMIC_INSTITUTE_TYPES
    ).order_by("library_name")
    owner_user_ids = list(public_libraries.values_list("user_id", flat=True))
    lib_by_owner = {lib.user_id: lib for lib in public_libraries}

    books_qs = (
        Book.objects.filter(owner_id__in=owner_user_ids)
        .select_related("category")
        .annotate(
            dyn_total=Count("copies", distinct=True),
            dyn_available=Count("copies", filter=Q(copies__status=BookCopy.Status.AVAILABLE), distinct=True),
            dyn_borrowed=Count("copies", filter=Q(copies__status=BookCopy.Status.BORROWED), distinct=True),
            avg_rating=Avg("reviews__rating"),
            review_count=Count("reviews", distinct=True),
        )
        .order_by("title")
    )
    if q:
        books_qs = books_qs.filter(
            Q(title__icontains=q) | Q(author__icontains=q) | Q(isbn__icontains=q)
        )
    if lib_id and lib_id.isdigit():
        selected_lib = public_libraries.filter(pk=int(lib_id)).first()
        if selected_lib:
            books_qs = books_qs.filter(owner_id=selected_lib.user_id)

    results = list(books_qs[:120])
    for b in results:
        b.book_library = lib_by_owner.get(b.owner_id)
        b.is_own_library = (b.owner_id == library.user_id)
        b.portal_total = b.dyn_total
        b.portal_available = b.dyn_available
        b.portal_rented = b.dyn_borrowed

    return render(
        request,
        "portal/member/library_catalog.html",
        {
            **_portal_base_ctx(member, library),
            "books": results,
            "public_libraries": public_libraries,
            "q": q,
            "selected_library_id": lib_id,
        },
    )


@_portal_required("general")
def member_loans(request):
    member = request.portal_member
    library = request.portal_library
    active_loans, history_loans = _loans_with_time_period(library, member)
    return render(
        request,
        "portal/member/loans.html",
        {
            **_portal_base_ctx(member, library),
            "active_loans": active_loans,
            "history_loans": history_loans,
        },
    )


@_portal_required("general")
def member_prebookings(request):
    member = request.portal_member
    library = request.portal_library
    prebookings = (
        BookPreBooking.objects.filter(member=member, library=library)
        .select_related("book", "book_copy")
        .order_by("-created_at")
    )
    return render(
        request,
        "portal/member/prebookings.html",
        {
            **_portal_base_ctx(member, library),
            "prebookings": prebookings,
        },
    )


@_portal_required("general")
@require_POST
def member_prebook_book(request, book_id):
    return _place_prebooking_action(
        request, request.portal_member, request.portal_library, book_id, "portal:member_prebookings"
    )


@_portal_required("general")
@require_POST
def member_cancel_prebooking(request, pk):
    return _cancel_prebooking_action(
        request, request.portal_member, request.portal_library, pk, "portal:member_prebookings"
    )


def _any_portal_required(view_fn):
    """
    Decorator for shared portal endpoints (ID card, clearance, reviews, book requests, fines).
    Enforces: active authenticated member_profile, active status, AND role_has_portal_access.
    """
    @wraps(view_fn)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('accounts:signin')}?next={request.path}")
        member, library = _resolve_member_and_library(request.user)
        if member is None or library is None:
            return redirect("portal:portal_home")
        if member.role == "general" and member.status == "membership_closed":
            messages.info(
                request,
                "Your membership is closed. Submit a renewal request to restore library access.",
            )
            return redirect("portal:member_dashboard")

        if member.status != "active":
            logout(request)
            messages.error(request, "Your portal account is currently inactive. Contact your library administrator.")
            return redirect("accounts:signin")
        if not role_has_portal_access(library, member.role):
            return render(
                request,
                "portal/portal_locked.html",
                {
                    **_portal_base_ctx(member, library),
                    "expected_role": member.role,
                },
                status=403,
            )
        request.portal_member = member
        request.portal_library = library
        return view_fn(request, *args, **kwargs)
    return wrapped


@_any_portal_required
def portal_id_card(request):
    """Show the complete Membership Card Studio inside the portal layout."""
    from members.id_card import build_member_card_preview_context

    card_ctx = build_member_card_preview_context(
        request.portal_member,
        library=request.portal_library,
        request=request,
    )
    try:
        can_download = bool(request.portal_library.member_settings.enable_member_id_download)
    except Exception:
        can_download = True
    return render(request, "portal/id_card.html", {
        **_portal_base_ctx(request.portal_member, request.portal_library),
        "card_ctx": card_ctx,
        "can_download_id_card": can_download,
    })


@_any_portal_required
def portal_id_card_download(request):
    """Allow logged-in portal users to view or download their enabled Membership Card."""
    from django.http import HttpResponseForbidden
    from members.id_card import (
        CARD_TYPE_DIGITAL,
        CARD_TYPE_PAPER,
        CARD_TYPE_PVC,
        build_member_card_asset,
        build_member_card_verify_url,
        resolve_requested_card_type,
    )

    member = request.portal_member
    library = request.portal_library
    disposition = "inline" if (request.GET.get("disposition") or "").strip().lower() == "inline" else "attachment"
    if disposition == "attachment":
        try:
            if not library.member_settings.enable_member_id_download:
                return HttpResponseForbidden("Member ID Card download is disabled by your library administrator.")
        except Exception:
            pass

    requested_card_type = (request.GET.get("card_type") or "").strip().lower() or None
    resolved_type, allowed, reason = resolve_requested_card_type(library, requested_card_type)
    if not allowed or resolved_type is None:
        return HttpResponseForbidden(reason or "This membership card format is disabled for your library.")

    req_fmt = (request.GET.get("format") or "").strip().lower()
    if resolved_type == CARD_TYPE_DIGITAL and req_fmt == "pdf":
        return HttpResponseForbidden("Digital Membership Card is only available in PNG format.")
    if resolved_type == CARD_TYPE_PAPER and req_fmt == "png":
        return HttpResponseForbidden("Normal Paper Card (A5) is only available in PDF format.")

    verify_url = build_member_card_verify_url(member, request=request)
    raw_side = (request.GET.get("side") or "").strip().lower()
    if resolved_type == CARD_TYPE_PVC:
        side = raw_side if raw_side in ("front", "back", "duplex") else "duplex"
        out_fmt = "png" if req_fmt == "png" else "pdf"
    elif resolved_type == CARD_TYPE_DIGITAL:
        side = "inside"
        out_fmt = "png"
    else:
        side = raw_side if raw_side in ("inside", "outside", "duplex") else "inside"
        out_fmt = "pdf"

    bleed = (request.GET.get("bleed") or "").strip().lower() in ("1", "true", "yes")
    asset_bytes, filename, content_type = build_member_card_asset(
        member,
        library=library,
        verify_url=verify_url,
        side=side,
        bleed=bleed,
        card_type=resolved_type,
        output_format=out_fmt,
        request=request,
    )
    response = HttpResponse(asset_bytes, content_type=content_type)
    response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    return response


@_any_portal_required
def portal_clearance(request):
    """Self-service library clearance status, request submission, and certificate download."""
    member = request.portal_member
    library = request.portal_library

    from members.views import _build_blocking_reasons
    blocking = _build_blocking_reasons(member, member.owner)

    form = ClearanceRequestForm(member=member)
    if request.method == "POST":
        form = ClearanceRequestForm(request.POST, member=member)
        if form.is_valid():
            with db_transaction.atomic():
                locked_member = Member.objects.select_for_update().get(pk=member.pk)
                pending = ClearanceRequest.objects.select_for_update().filter(
                    library=library,
                    member=locked_member,
                    status=ClearanceRequest.STATUS_PENDING,
                ).exists()
                blocking = _build_blocking_reasons(locked_member, locked_member.owner)
                if pending:
                    form.add_error(None, "You already have a pending clearance request.")
                elif blocking["has_blocking"]:
                    form.add_error(None, "Resolve all outstanding books, lost or damaged items, and unpaid fines before requesting clearance.")
                elif locked_member.clearance_status == "cleared":
                    form.add_error(None, "Your clearance has already been approved.")
                else:
                    clearance_request = form.save(commit=False)
                    clearance_request.library = library
                    clearance_request.member = locked_member
                    clearance_request.save()
                    ClearanceRequestAudit.objects.create(
                        clearance_request=clearance_request,
                        to_status=ClearanceRequest.STATUS_PENDING,
                        reason=clearance_request.notes,
                        actor=request.user,
                    )
            if form.errors:
                messages.error(request, "The clearance request could not be submitted. Review the details below.")
            else:
                try:
                    from dashboards.models import LibraryNotification
                    from dashboards.services import create_library_notification

                    create_library_notification(
                        library=library,
                        title=f"Clearance Request: {member.full_name}",
                        message=f"{member.full_name} ({member.member_id}) requested clearance for {clearance_request.get_reason_display()}.",
                        notif_type=LibraryNotification.TYPE_CLEARANCE_REQUEST,
                        member=member,
                        link_url=reverse("members:pending_clearance"),
                    )
                except Exception:
                    pass
                try:
                    from core.email_service import send_clearance_request_email
                    send_clearance_request_email(member, clearance_request, "submitted")
                    from core.email_service import send_admin_activity_notification_email
                    send_admin_activity_notification_email(
                        library,
                        subject=f"New clearance request: {member.full_name}",
                        message=f"{member.full_name} submitted a clearance request for {clearance_request.get_reason_display()}.",
                    )
                except Exception:
                    pass
                messages.success(request, "Your clearance certificate request has been submitted to the library.")
                return redirect("portal:clearance_request")

    requests_list = ClearanceRequest.objects.filter(library=library, member=member)
    has_pending_req = requests_list.filter(status=ClearanceRequest.STATUS_PENDING).exists()

    return render(
        request,
        "portal/clearance.html",
        {
            **_portal_base_ctx(member, library),
            "blocking": blocking,
            "clearance_requests": requests_list,
            "has_pending_req": has_pending_req,
            "clearance_form": form,
        },
    )


@_any_portal_required
@require_POST
def portal_cancel_clearance_request(request, pk):
    member = request.portal_member
    library = request.portal_library
    reason = " ".join((request.POST.get("cancellation_reason") or "").split())
    if len(reason) < 5 or len(reason) > 500:
        messages.error(request, "Add a cancellation reason between 5 and 500 characters.")
        return redirect("portal:clearance_request")

    with db_transaction.atomic():
        clearance_request = get_object_or_404(
            ClearanceRequest.objects.select_for_update(),
            pk=pk,
            member=member,
            library=library,
        )
        if clearance_request.status != ClearanceRequest.STATUS_PENDING:
            messages.error(request, "Only a pending clearance request can be cancelled.")
            return redirect("portal:clearance_request")
        clearance_request.status = ClearanceRequest.STATUS_CANCELLED
        clearance_request.cancelled_at = timezone.now()
        clearance_request.resolved_at = clearance_request.cancelled_at
        clearance_request.cancellation_reason = reason
        clearance_request.save(update_fields=["status", "cancelled_at", "resolved_at", "cancellation_reason"])
        ClearanceRequestAudit.objects.create(
            clearance_request=clearance_request,
            from_status=ClearanceRequest.STATUS_PENDING,
            to_status=ClearanceRequest.STATUS_CANCELLED,
            reason=reason,
            actor=request.user,
        )
    messages.success(request, "Your clearance request was cancelled. You can submit another after resolving any outstanding issue.")
    try:
        from core.email_service import send_clearance_request_email
        send_clearance_request_email(member, clearance_request, "cancelled", detail=reason)
    except Exception:
        pass
    return redirect("portal:clearance_request")


@_any_portal_required
def portal_clearance_certificate(request):
    """Download the same QR-verified PDF certificate used by the admin dashboard."""
    import logging

    member = request.portal_member
    library = request.portal_library

    if member.clearance_status != "cleared":
        messages.warning(
            request,
            "Your library clearance has not been approved yet.",
        )
        return redirect("portal:clearance_request")

    try:
        from members.clearance_certificate import (
            build_clearance_pdf,
            compute_clearance_signature,
        )

        sig = compute_clearance_signature(member)
        verify_url = request.build_absolute_uri(
            reverse("members:verify_clearance", args=[member.pk, sig])
        )

        pdf_bytes, filename = build_clearance_pdf(
            member,
            library=library,
            verify_url=verify_url,
        )

        if not pdf_bytes.startswith(b"%PDF-"):
            raise RuntimeError("The certificate generator returned invalid PDF data.")

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Content-Length"] = str(len(pdf_bytes))
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response

    except ValueError as exc:
        messages.warning(request, str(exc))
        return redirect("portal:clearance_request")

    except Exception:
        logging.getLogger(__name__).exception(
            "Portal clearance PDF generation failed for member %s", member.pk
        )
        messages.error(
            request,
            "The clearance certificate PDF could not be generated. Please contact the library administrator.",
        )
        return redirect("portal:clearance_request")




@_any_portal_required
def portal_book_reviews(request, book_id):
    """View and submit ratings/reviews for a book inside the member's library."""
    member = request.portal_member
    library = request.portal_library

    book = get_object_or_404(Book, pk=book_id, owner=library.user)

    if request.method == "POST":
        try:
            rating = int(request.POST.get("rating", 5))
        except (TypeError, ValueError):
            rating = 5
        rating = max(1, min(5, rating))
        review_text = (request.POST.get("review_text") or "").strip()[:1000]

        BookReview.objects.update_or_create(
            book=book,
            member=member,
            defaults={
                "library": library,
                "rating": rating,
                "review_text": review_text,
            },
        )
        messages.success(request, "Your rating and review have been saved.")
        return redirect("portal:book_reviews", book_id=book.pk)

    reviews = BookReview.objects.filter(library=library, book=book).select_related("member")
    my_review = reviews.filter(member=member).first()
    avg_rating = reviews.aggregate(avg=Avg("rating"))["avg"]

    books_back_url = (
        reverse("portal:student_books")
        if member.role == "student"
        else (reverse("portal:teacher_books") if member.role == "teacher" else reverse("portal:member_books"))
    )

    return render(
        request,
        "portal/book_reviews.html",
        {
            **_portal_base_ctx(member, library),
            "book": book,
            "reviews": reviews,
            "my_review": my_review,
            "avg_rating": avg_rating,
            "books_back_url": books_back_url,
        },
    )


@_any_portal_required
def portal_book_requests(request):
    """Submit and track New Book Purchase / Acquisition Requests from the portal."""
    member = request.portal_member
    library = request.portal_library
    form = BookAcquisitionRequestForm(member=member, library=library)

    if request.method == "POST":
        form = BookAcquisitionRequestForm(request.POST, member=member, library=library)
        if form.is_valid():
            book_request = form.save(commit=False)
            book_request.library = library
            book_request.member = member
            book_request.save()
            try:
                from dashboards.models import LibraryNotification
                from dashboards.services import create_library_notification

                create_library_notification(
                    library=library,
                    title=f"New Book Request: {book_request.title[:120]}",
                    message=f"{member.full_name} ({member.member_id}) suggested purchasing \"{book_request.title}\".",
                    notif_type=LibraryNotification.TYPE_GENERAL,
                    member=member,
                    link_url=reverse("books:acquisition_requests"),
                )
            except Exception:
                pass
            try:
                from core.email_service import send_book_request_email
                send_book_request_email(member, book_request, "submitted")
                from core.email_service import send_admin_activity_notification_email
                send_admin_activity_notification_email(
                    library,
                    subject=f"New book request: {book_request.title}",
                    message=f"{member.full_name} submitted a book request for {book_request.title}.",
                )
            except Exception:
                pass
            messages.success(request, f'Requested "{book_request.title}" for the library collection.')
            return redirect("portal:book_requests")

    req_list = BookAcquisitionRequest.objects.filter(library=library, member=member)
    status_filter = (request.GET.get("status") or "").strip()
    valid_statuses = {value for value, _label in BookAcquisitionRequest.STATUS_CHOICES}
    if status_filter in valid_statuses:
        req_list = req_list.filter(status=status_filter)
    else:
        status_filter = ""
    search = (request.GET.get("q") or "").strip()[:100]
    if search:
        req_list = req_list.filter(
            Q(title__icontains=search)
            | Q(author__icontains=search)
            | Q(isbn__icontains=search)
            | Q(reason__icontains=search)
        )
    return render(
        request,
        "portal/book_requests.html",
        {
            **_portal_base_ctx(member, library),
            "book_requests": req_list,
            "request_form": form,
            "status_filter": status_filter,
            "search_query": search,
            "status_choices": BookAcquisitionRequest.STATUS_CHOICES,
        },
    )


@_any_portal_required
@require_POST
def portal_cancel_book_request(request, pk):
    member = request.portal_member
    library = request.portal_library
    book_request = get_object_or_404(
        BookAcquisitionRequest,
        pk=pk,
        member=member,
        library=library,
    )
    if book_request.status != BookAcquisitionRequest.STATUS_PENDING:
        messages.error(request, "Only pending book requests can be cancelled.")
        return redirect("portal:book_requests")

    book_request.status = BookAcquisitionRequest.STATUS_CANCELLED
    book_request.save(update_fields=["status", "updated_at"])
    try:
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification

        create_library_notification(
            library=library,
            title=f"Book Request Cancelled: {book_request.title[:120]}",
            message=f"{member.full_name} ({member.member_id}) cancelled their request for \"{book_request.title}\".",
            notif_type=LibraryNotification.TYPE_GENERAL,
            member=member,
            link_url=reverse("books:acquisition_requests"),
        )
    except Exception:
        pass
    messages.success(request, f'Your request for "{book_request.title}" was cancelled.')
    try:
        from core.email_service import send_book_request_email
        send_book_request_email(member, book_request, "cancelled")
    except Exception:
        pass
    return redirect("portal:book_requests")


@_any_portal_required
def portal_my_fines(request):
    """Self-service Fine ledger + online Razorpay checkout inside Student/Teacher/Member portal."""
    from decimal import Decimal
    from django.db.models import Sum
    from finance.models import Fine, Payment
    from subscriptions.features import library_has_feature
    from transactions.fine_sync import sync_fine_interest_for_library

    member = request.portal_member
    library = request.portal_library

    sync_fine_interest_for_library(library, Fine=Fine)

    unpaid_fines = (
        Fine.objects.for_library(library)
        .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
        .select_related("transaction", "transaction__book")
        .order_by("-created_at")
    )
    role_prefix = "member" if member.role == "general" else "student"
    can_view_payment_history = library_has_feature(library, f"{role_prefix}_payment_history")
    paid_payments = (
        Payment.objects.filter(
            library=library,
            fine__transaction__member=member,
            status=Payment.STATUS_SUCCESS,
        )
        .select_related("fine", "fine__transaction", "fine__transaction__book")
        .order_by("-transaction_date")[:25]
    ) if can_view_payment_history else Payment.objects.none()
    total_due = unpaid_fines.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    gateway_ready = False
    razorpay_key_id = ""
    try:
        ps = get_razorpay_credentials(library)
        gateway_ready = bool(ps.is_configured())
        if gateway_ready:
            razorpay_key_id = ps.key_id
    except Exception:
        pass

    return render(
        request,
        "portal/my_fines.html",
        {
            **_portal_base_ctx(member, library),
            "unpaid_fines": unpaid_fines,
            "paid_payments": paid_payments,
            "can_view_payment_history": can_view_payment_history,
            "total_due": total_due,
            "gateway_ready": gateway_ready,
            "razorpay_key_id": razorpay_key_id,
            "razorpay_test_mode": gateway_ready,
        },
    )


@_any_portal_required
@require_POST
def portal_create_fine_order(request):
    """Create a Razorpay order for one of the logged-in portal member's own unpaid fines."""
    from django.http import JsonResponse
    from finance.models import Fine, Payment, generate_receipt_number
    from transactions.fine_sync import sync_fine_interest_for_library

    member = request.portal_member
    library = request.portal_library

    sync_fine_interest_for_library(library, Fine=Fine)

    fine_id = (request.POST.get("fine_id") or "").strip()
    fine = get_object_or_404(
        Fine.objects.for_library(library),
        fine_id=fine_id,
        transaction__member=member,
    )
    if fine.status != Fine.STATUS_UNPAID:
        return JsonResponse({"error": "This fine is already settled."}, status=400)

    try:
        import razorpay
        ps = get_razorpay_credentials(library)
        if not ps.is_configured():
            return JsonResponse({"error": "Razorpay Test Mode credentials are not configured."}, status=503)

        from finance.razorpay_service import amount_to_paise, create_fine_order
        payment = create_fine_order(
            library=library,
            fine=fine,
            collected_by=f"Portal ({member.member_id})",
            credentials=ps,
        )
        return JsonResponse({
            "order_id": payment.gateway_order_id,
            "amount": amount_to_paise(payment.amount),
            "key_id": ps.key_id,
            "fine_id": fine.fine_id,
            "member": member.full_name,
            "test_mode": True,
        })
    except ImportError:
        return JsonResponse({"error": "razorpay package is not installed."}, status=500)
    except Exception:
        return JsonResponse({"error": "Unable to initiate online payment."}, status=500)


@_any_portal_required
@require_POST
def portal_fine_payment_success(request):
    """Verify Razorpay signature for a portal member's fine payment and mark paid."""
    from django.db import transaction as db_txn
    from finance.models import Fine, Payment

    member = request.portal_member
    library = request.portal_library

    razorpay_order_id = (request.POST.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
    razorpay_signature = (request.POST.get("razorpay_signature") or "").strip()
    fine_id = (request.POST.get("fine_id") or "").strip()

    fine = get_object_or_404(
        Fine.objects.for_library(library),
        fine_id=fine_id,
        transaction__member=member,
    )

    if razorpay_payment_id:
        existing = Payment.objects.filter(
            library=library, fine=fine, gateway_payment_id=razorpay_payment_id, status=Payment.STATUS_SUCCESS
        ).first()
        if existing:
            return redirect("portal:fine_receipt", payment_id=existing.pk)

    if not (razorpay_order_id and razorpay_payment_id and razorpay_signature):
        messages.error(request, "Missing Razorpay verification parameters.")
        return redirect("portal:my_fines")

    try:
        import razorpay
        ps = get_razorpay_credentials(library)
        if not ps.is_configured():
            messages.error(request, "Online payment gateway is not configured.")
            return redirect("portal:my_fines")

        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
        from finance.razorpay_service import verify_and_capture_payment
        payment = Payment.objects.filter(
            library=library,
            fine=fine,
            gateway_order_id=razorpay_order_id,
            status=Payment.STATUS_PENDING,
        ).first()
        if payment is None:
            messages.error(request, "No matching pending payment order found.")
            return redirect("portal:my_fines")
        verify_and_capture_payment(
            client,
            order_id=razorpay_order_id,
            payment_id=razorpay_payment_id,
            signature=razorpay_signature,
            amount=payment.amount,
            currency="INR",
        )
    except Exception:
        messages.error(request, "Payment signature verification failed.")
        return redirect("portal:my_fines")

    if fine.status != Fine.STATUS_UNPAID:
        messages.info(request, "This fine is already settled.")
        return redirect("portal:my_fines")

    with db_txn.atomic():
        payment = Payment.objects.select_for_update().filter(
            library=library, fine=fine, gateway_order_id=razorpay_order_id, status=Payment.STATUS_PENDING
        ).first()
        if payment is None:
            messages.error(request, "No matching pending payment order found.")
            return redirect("portal:my_fines")
        payment.mark_success(gateway_payment_id=razorpay_payment_id)

    try:
        from core.email_service import send_payment_receipt_email
        send_payment_receipt_email(payment)
    except Exception:
        pass

    messages.success(request, f"Fine ₹{payment.amount} paid successfully! Receipt {payment.receipt_number} generated.")
    return redirect("portal:fine_receipt", payment_id=payment.pk)


@_any_portal_required
def portal_fine_receipt(request, payment_id):
    """Display a printable payment receipt for one of the logged-in portal member's payments."""
    from finance.models import Payment

    member = request.portal_member
    library = request.portal_library

    payment = get_object_or_404(
        Payment.objects.select_related("fine", "fine__transaction", "fine__transaction__book"),
        pk=payment_id,
        library=library,
        fine__transaction__member=member,
    )
    return render(
        request,
        "portal/fine_receipt.html",
        {
            **_portal_base_ctx(member, library),
            "payment": payment,
        },
    )


@_any_portal_required
def portal_drive_backup(request):
    """Student / Teacher / Member Google Drive Backup dashboard."""
    from core.gdrive_backup import get_target_drive_folder_name, oauth_is_configured, resolve_redirect_uri
    from core.models import GoogleDriveBackupConnection

    member = request.portal_member
    library = request.portal_library
    gdrive_conn = GoogleDriveBackupConnection.objects.filter(user=request.user).first()

    return render(
        request,
        "portal/drive_backup.html",
        {
            **_portal_base_ctx(member, library),
            "gdrive_conn": gdrive_conn,
            "gdrive_folder_name": get_target_drive_folder_name(request.user),
            "gdrive_oauth_ready": oauth_is_configured(),
            "gdrive_redirect_uri": resolve_redirect_uri(request),
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC MEMBER SELF-REGISTRATION (NON-ACADEMIC LIBRARIES ONLY)
# ─────────────────────────────────────────────────────────────────────────────

def _notify_admin_new_registration(library: Library, reg_req) -> None:
    try:
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification
        from core.realtime import publish_live_update

        pay_note = (
            f"Fee ₹{reg_req.fee_amount} ({reg_req.get_payment_status_display()})"
            if reg_req.fee_amount > 0
            else "No fee required"
        )
        create_library_notification(
            library=library,
            title=f"New member registration: {reg_req.full_name}",
            message=f"{reg_req.full_name} ({reg_req.email}) submitted self-registration ({reg_req.request_code}). {pay_note}.",
            notif_type=LibraryNotification.TYPE_GENERAL,
            link_url=reverse("members:member_registrations"),
        )
        publish_live_update(library.pk, "registrations", "created")
    except Exception:
        pass


def _authorize_registration_access(request, reg_req):
    token = (request.GET.get("token") or request.POST.get("token") or "").strip()
    sess_token = request.session.get(f"selfreg_token_{reg_req.request_code}", "")
    if token and token == reg_req.access_token:
        request.session[f"selfreg_token_{reg_req.request_code}"] = token
        return True
    if sess_token and sess_token == reg_req.access_token:
        return True
    return False


def member_self_register_directory(request):
    """
    Public directory of non-academic (Rural / Urban / Community / Public / Special)
    libraries with self-registration enabled.
    Academic / Teacher-Student institutions are excluded.
    """
    q = (request.GET.get("q") or "").strip()
    qs = (
        Library.objects.exclude(institute_type__in=Library.ACADEMIC_INSTITUTE_TYPES)
        .filter(member_settings__allow_self_registration=True)
        .select_related("member_settings")
        .order_by("library_name")
    )
    if q:
        qs = qs.filter(
            Q(library_name__icontains=q)
            | Q(library_code__icontains=q)
            | Q(district__icontains=q)
            | Q(state__icontains=q)
        )
    selected_library_code = (request.GET.get("library_code") or "").strip()
    if selected_library_code:
        selected_library = qs.filter(library_code__iexact=selected_library_code).first()
        if selected_library:
            return redirect(
                "portal:member_self_register_library",
                library_code=selected_library.library_code,
            )
        messages.error(request, "Select a library that currently allows online self-registration.")

    libraries = list(qs[:60])
    return render(request, "portal/self_register_directory.html", {
        "libraries": libraries,
        "q": q,
    })


@never_cache
def member_self_register_form(request, library_code):
    """
    Public self-registration + Email OTP verification for a specific non-academic library.
    Flow: Details + OTP -> Payment (if fee > 0) -> Admin Approval -> Permanent Member + Digital QR Card.
    """
    import base64
    import re
    from datetime import datetime as _dt
    from decimal import Decimal
    from core.security import validate_uploaded_image
    from members.models import MemberRegistrationRequest
    from subscriptions.features import check_library_quota

    library = get_object_or_404(Library, library_code__iexact=(library_code or "").strip())
    from subscriptions.features import company_plans_configured, get_active_plan
    if company_plans_configured() and get_active_plan(library) is None:
        messages.error(request, "This library does not have an active subscription plan. Self-registration is unavailable right now.")
        return redirect("portal:member_self_register")
    if library.is_academic_institution:
        messages.error(request, "Self-registration is only available for non-academic / public libraries.")
        return redirect("portal:member_self_register")

    member_cfg = getattr(library, "member_settings", None)
    if not member_cfg or not member_cfg.allow_self_registration:
        messages.error(request, f"{library.library_name} does not currently allow online self-registration.")
        return redirect("portal:member_self_register")

    session_key = f"member_selfreg_{library.pk}"
    pending = request.session.get(session_key)
    fee_amount = Decimal(str(getattr(member_cfg, "membership_fee", "0.00") or "0.00"))
    validity_days = max(1, int(getattr(member_cfg, "membership_validity_days", 365) or 365))

    base_ctx = {
        "library": library,
        "member_cfg": member_cfg,
        "fee_amount": fee_amount,
        "validity_days": validity_days,
        "pending": pending,
        "post": {},
    }

    if request.method == "POST":
        action = request.POST.get("action")
        if not action:
            action = "verify_otp" if request.POST.get("otp_code") and pending else "send_otp"
        client_ip = get_client_ip(request)

        if action == "reset":
            request.session.pop(session_key, None)
            return redirect("portal:member_self_register_library", library_code=library.library_code)

        if action == "resend_otp" and pending:
            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["otp_identifier"],
            )
            if wait > 0:
                messages.warning(request, f"Please wait {wait} seconds before requesting another OTP.")
                return render(request, "portal/self_register_form.html", base_ctx)

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_PORTAL,
                identifier=pending["otp_identifier"],
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "portal/self_register_form.html", base_ctx)

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["otp_identifier"],
                recipient_email=pending["email"],
                context_label=f"{library.library_name} Member Registration",
            )
            if otp_rec is None:
                messages.error(request, "Unable to send OTP right now. Please try again shortly.")
                return render(request, "portal/self_register_form.html", base_ctx)
            pending["otp_id"] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh OTP has been sent to {pending['masked_email']}.")
            return render(request, "portal/self_register_form.html", {**base_ctx, "pending": pending})

        if action == "verify_otp":
            if not pending:
                messages.error(request, "Please fill out the registration form first.")
                return redirect("portal:member_self_register_library", library_code=library.library_code)

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "portal/self_register_form.html", base_ctx)

            otp_code = (request.POST.get("otp_code") or "").strip()
            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_PORTAL,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["otp_identifier"],
                code=otp_code,
                otp_id=pending.get("otp_id"),
            )
            if not ok:
                messages.error(request, err)
                return render(request, "portal/self_register_form.html", base_ctx)

            email_val = pending["email"]
            if (
                Member.objects.filter(owner=library.user, email__iexact=email_val)
                .exclude(registration_request__status=MemberRegistrationRequest.STATUS_REJECTED)
                .exists()
                or email_val in {
                    (library.institute_email or "").strip().lower(),
                    (library.user.email or "").strip().lower(),
                }
            ):
                request.session.pop(session_key, None)
                messages.error(request, "An account with this email already exists in this library.")
                return redirect("portal:member_self_register_library", library_code=library.library_code)

            slot_available, _ = check_library_quota(library, "members", 1)
            initial_status = (
                MemberRegistrationRequest.STATUS_PENDING_PAYMENT
                if fee_amount > Decimal("0.00") and slot_available
                else MemberRegistrationRequest.STATUS_WAITING_LIST
                if not slot_available
                else MemberRegistrationRequest.STATUS_PENDING_APPROVAL
            )

            photo_bytes = base64.b64decode(pending["photo_b64"]) if pending.get("photo_b64") else None
            dob_val = _dt.strptime(pending["date_of_birth"], "%Y-%m-%d").date()

            reg_req = MemberRegistrationRequest.objects.create(
                library=library,
                first_name=pending["first_name"],
                last_name=pending["last_name"],
                email=email_val,
                phone=pending["phone"],
                date_of_birth=dob_val,
                gender=pending["gender"],
                address=pending["address"],
                occupation=pending.get("occupation", ""),
                area_type=pending.get("area_type", ""),
                govt_id=pending.get("govt_id", ""),
                photo=photo_bytes,
                photo_mime_type=pending.get("photo_mime"),
                fee_amount=fee_amount,
                validity_days=validity_days,
                payment_status=(
                    MemberRegistrationRequest.PAY_PENDING
                    if fee_amount > Decimal("0.00")
                    else MemberRegistrationRequest.PAY_NOT_REQUIRED
                ),
                status=initial_status,
            )
            request.session.pop(session_key, None)
            request.session[f"selfreg_token_{reg_req.request_code}"] = reg_req.access_token

            if fee_amount > Decimal("0.00"):
                if not slot_available:
                    messages.info(request, "All membership slots are currently occupied. Your application has been added to the waiting list. Complete the required fee payment to keep it ready for review.")
                messages.success(
                    request,
                    f"Email verified! Application {reg_req.request_code} created. Please complete membership fee payment of ₹{fee_amount}.",
                )
                return redirect(
                    f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
                )

            if not slot_available:
                _notify_admin_new_registration(library, reg_req)
                messages.info(request, "All membership slots are currently occupied. Your application has been added to the waiting list. The administrator can review it when a slot becomes available.")
            else:
                _notify_admin_new_registration(library, reg_req)
                messages.success(
                    request,
                    f"Application {reg_req.request_code} submitted and awaiting approval from {library.library_name}.",
                )

            return redirect(
                f"{reverse('portal:member_self_register_status', args=[reg_req.request_code])}?token={reg_req.access_token}"
            )

        # Step 1: Validate application form & send Email OTP
        p = request.POST
        first_name = " ".join((p.get("first_name") or "").split())
        last_name = " ".join((p.get("last_name") or "").split())
        email = (p.get("email") or "").strip().lower()
        phone = re.sub(r"\D", "", p.get("phone") or "")
        dob_raw = (p.get("date_of_birth") or "").strip()
        gender = (p.get("gender") or "M").strip().upper()
        address = (p.get("address") or "").strip()
        occupation = (p.get("occupation") or "").strip()[:200]
        area_type = (p.get("area_type") or "").strip()[:30]
        govt_id = (p.get("govt_id") or "").strip()[:50]

        errs = []
        if not first_name or not last_name:
            errs.append("First name and last name are required.")
        if not email or "@" not in email:
            errs.append("Please enter a valid email address.")
        if len(phone) != 10:
            errs.append("Phone number must be exactly 10 digits.")
        try:
            dob_parsed = _dt.strptime(dob_raw, "%Y-%m-%d").date()
            if dob_parsed > date.today():
                errs.append("Date of birth cannot be in the future.")
        except ValueError:
            errs.append("Please enter a valid date of birth.")
        if gender not in ("M", "F", "O"):
            gender = "M"
        if not address:
            errs.append("Address is required.")

        if not errs:
            if (
                Member.objects.filter(owner=library.user, email__iexact=email)
                .exclude(registration_request__status=MemberRegistrationRequest.STATUS_REJECTED)
                .exists()
                or email in {
                    (library.institute_email or "").strip().lower(),
                    (library.user.email or "").strip().lower(),
                }
            ):
                errs.append("An account with this email already exists in this library.")
            elif MemberRegistrationRequest.objects.filter(
                library=library,
                email__iexact=email,
                status__in=(
                    MemberRegistrationRequest.STATUS_PENDING_PAYMENT,
                    MemberRegistrationRequest.STATUS_PENDING_APPROVAL,
                    MemberRegistrationRequest.STATUS_WAITING_LIST,
                ),
            ).exists():
                errs.append("You already have a pending registration application with this email in this library.")

        photo_b64 = None
        photo_mime = None
        if not errs and "photo" in request.FILES:
            try:
                raw_photo, photo_mime = validate_uploaded_image(
                    request.FILES["photo"],
                    max_bytes=2 * 1024 * 1024,
                    allowed_mimes=("image/jpeg", "image/png", "image/webp"),
                )
                photo_b64 = base64.b64encode(raw_photo).decode("ascii")
            except ValueError as img_err:
                errs.append(str(img_err))

        if errs:
            for e in errs:
                messages.error(request, e)
            return render(request, "portal/self_register_form.html", {**base_ctx, "post": p})

        otp_ident = f"selfreg:{library.pk}:{email}"
        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_PORTAL,
            identifier=otp_ident,
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, "portal/self_register_form.html", {**base_ctx, "post": p})

        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_PORTAL,
            purpose=OTPVerification.PURPOSE_REGISTER,
            identifier=otp_ident,
            recipient_email=email,
            context_label=f"{library.library_name} Member Registration",
        )
        if otp_rec is None:
            messages.error(request, "Unable to send OTP email right now. Please check email/SMTP settings.")
            return render(request, "portal/self_register_form.html", {**base_ctx, "post": p})

        pending = {
            "first_name": first_name,
            "last_name": last_name,
            "email": email,
            "phone": phone,
            "date_of_birth": dob_raw,
            "gender": gender,
            "address": address,
            "occupation": occupation,
            "area_type": area_type,
            "govt_id": govt_id,
            "photo_b64": photo_b64,
            "photo_mime": photo_mime,
            "otp_identifier": otp_ident,
            "masked_email": mask_email(email),
            "otp_id": otp_rec.pk,
        }
        request.session[session_key] = pending
        messages.success(request, f"A 6-digit verification OTP has been sent to {pending['masked_email']}.")
        return render(request, "portal/self_register_form.html", {**base_ctx, "pending": pending})

    return render(request, "portal/self_register_form.html", base_ctx)


def member_self_register_payment(request, request_code):
    """Membership fee payment step after self-registration OTP verification."""
    from members.models import MemberRegistrationRequest
    from subscriptions.features import check_library_quota

    reg_req = get_object_or_404(
        MemberRegistrationRequest.objects.select_related("library", "library__member_settings"),
        request_code=request_code,
    )
    if not _authorize_registration_access(request, reg_req):
        messages.error(request, "Invalid or missing registration access token.")
        return redirect("portal:member_self_register")

    library = reg_req.library
    if reg_req.status not in (
        MemberRegistrationRequest.STATUS_PENDING_PAYMENT,
        MemberRegistrationRequest.STATUS_WAITING_LIST,
    ):
        return redirect(
            f"{reverse('portal:member_self_register_status', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    gateway_ready = False
    razorpay_key_id = ""
    try:
        ps = get_razorpay_credentials(library)
        gateway_ready = bool(ps.is_configured())
        if gateway_ready:
            razorpay_key_id = ps.key_id
    except Exception:
        pass

    if request.method == "POST":
        action = request.POST.get("action", "submit_reference")
        if action == "create_razorpay_order":
            from django.http import JsonResponse
            if not gateway_ready:
                return JsonResponse({"error": "Online payment gateway is not configured by this library."}, status=400)
            try:
                import razorpay
                ps = get_razorpay_credentials(library)
                client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
                amount_paise = int(reg_req.fee_amount * 100)
                order = client.order.create({
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": reg_req.request_code,
                })
                reg_req.gateway_order_id = order["id"]
                reg_req.payment_method = "online"
                reg_req.save(update_fields=["gateway_order_id", "payment_method", "updated_at"])
                return JsonResponse({
                    "order_id": order["id"],
                    "amount": amount_paise,
                    "key_id": ps.key_id,
                    "request_code": reg_req.request_code,
                    "applicant": reg_req.full_name,
                })
            except Exception:
                return JsonResponse({"error": "Unable to initiate Razorpay payment."}, status=500)

        # Cash at Library Desk reference submission (online goes through Razorpay).
        pay_ref = (request.POST.get("payment_reference") or "").strip()[:120]
        if not pay_ref:
            messages.error(request, "Please enter the cash receipt reference from the library desk.")
            return render(request, "portal/self_register_payment.html", {
                "reg_req": reg_req,
                "library": library,
                "gateway_ready": gateway_ready,
                "razorpay_key_id": razorpay_key_id,
            })

        reg_req.payment_method = "cash"
        reg_req.payment_reference = pay_ref
        reg_req.payment_status = MemberRegistrationRequest.PAY_SUBMITTED
        reg_req.receipt_number = reg_req.receipt_number or f"RCP-{reg_req.request_code}"
        reg_req.paid_at = timezone.now()
        slot_available, _ = check_library_quota(library, "members", 1)
        reg_req.status = (
            MemberRegistrationRequest.STATUS_PENDING_APPROVAL
            if slot_available else MemberRegistrationRequest.STATUS_WAITING_LIST
        )
        reg_req.save(update_fields=[
            "payment_method", "payment_reference", "payment_status",
            "receipt_number", "paid_at", "status", "updated_at",
        ])

        _notify_admin_new_registration(library, reg_req)
        if slot_available:
            messages.success(request, f"Payment submitted (Ref: {pay_ref})! Your application is now pending approval by {library.library_name}.")
        else:
            messages.info(request, "All membership slots are currently occupied. Your paid application has been added to the waiting list.")

        return redirect(
            f"{reverse('portal:member_self_register_status', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    return render(request, "portal/self_register_payment.html", {
        "reg_req": reg_req,
        "library": library,
        "gateway_ready": gateway_ready,
        "razorpay_key_id": razorpay_key_id,
    })


@require_POST
def member_self_register_razorpay_verify(request, request_code):
    """Verify Razorpay payment signature for a self-registration fee payment."""
    from members.models import MemberRegistrationRequest

    reg_req = get_object_or_404(
        MemberRegistrationRequest.objects.select_related("library", "library__member_settings"),
        request_code=request_code,
    )
    if not _authorize_registration_access(request, reg_req):
        messages.error(request, "Invalid or missing registration access token.")
        return redirect("portal:member_self_register")

    if reg_req.status not in (
        MemberRegistrationRequest.STATUS_PENDING_PAYMENT,
        MemberRegistrationRequest.STATUS_WAITING_LIST,
    ):
        messages.error(request, "This registration is not awaiting payment.")
        return redirect(
            f"{reverse('portal:member_self_register_status', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    library = reg_req.library
    razorpay_order_id = (request.POST.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
    razorpay_signature = (request.POST.get("razorpay_signature") or "").strip()

    if not (razorpay_order_id and razorpay_payment_id and razorpay_signature):
        messages.error(request, "Missing Razorpay payment verification details.")
        return redirect(
            f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    if razorpay_order_id != reg_req.gateway_order_id:
        messages.error(request, "Order ID mismatch.")
        return redirect(
            f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    try:
        import razorpay
        from finance.razorpay_service import RazorpayVerificationError, verify_and_capture_payment
        ps = get_razorpay_credentials(library)
        if not ps.is_configured():
            messages.error(request, "Online payment gateway is not configured in Test Mode.")
            return redirect(
                f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
            )
        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
        verify_and_capture_payment(
            client,
            order_id=razorpay_order_id,
            payment_id=razorpay_payment_id,
            signature=razorpay_signature,
            amount=reg_req.fee_amount,
            currency="INR",
        )
    except RazorpayVerificationError as exc:
        messages.error(request, str(exc))
        return redirect(
            f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )
    except Exception:
        messages.error(request, "Razorpay could not verify and confirm this test payment.")
        return redirect(
            f"{reverse('portal:member_self_register_payment', args=[reg_req.request_code])}?token={reg_req.access_token}"
        )

    reg_req.gateway_payment_id = razorpay_payment_id
    reg_req.payment_method = "online"
    reg_req.payment_status = MemberRegistrationRequest.PAY_PAID
    reg_req.receipt_number = reg_req.receipt_number or f"RCP-{reg_req.request_code}"
    reg_req.paid_at = timezone.now()
    from subscriptions.features import check_library_quota
    slot_available, _ = check_library_quota(library, "members", 1)
    reg_req.status = (
        MemberRegistrationRequest.STATUS_PENDING_APPROVAL
        if slot_available else MemberRegistrationRequest.STATUS_WAITING_LIST
    )
    reg_req.save(update_fields=[
        "gateway_payment_id", "payment_method", "payment_status",
        "receipt_number", "paid_at", "status", "updated_at",
    ])

    _notify_admin_new_registration(library, reg_req)
    if slot_available:
        messages.success(request, f"Payment verified! Application sent to {library.library_name} for approval.")
    else:
        messages.info(request, "All membership slots are currently occupied. Your paid application has been added to the waiting list.")

    return redirect(
        f"{reverse('portal:member_self_register_status', args=[reg_req.request_code])}?token={reg_req.access_token}"
    )


def member_self_register_status(request, request_code):
    """Public status tracker showing payment, admin approval, Member ID, and Digital QR Card verify link."""
    from members.id_card import build_member_card_verify_url
    from members.models import MemberRegistrationRequest

    reg_req = get_object_or_404(
        MemberRegistrationRequest.objects.select_related("library", "member"),
        request_code=request_code,
    )
    if not _authorize_registration_access(request, reg_req):
        messages.error(request, "Invalid or missing registration access token.")
        return redirect("portal:member_self_register")

    card_verify_url = (
        build_member_card_verify_url(reg_req.member, request=request)
        if reg_req.member_id
        else ""
    )
    return render(request, "portal/self_register_status.html", {
        "reg_req": reg_req,
        "library": reg_req.library,
        "card_verify_url": card_verify_url,
    })


# ==========================================================
# EXISTING GENERAL MEMBER MEMBERSHIP RENEWAL
# ==========================================================

def _renewal_portal_identity(request, *, allow_active=False):
    """
    Resolve only the currently authenticated member's own General Member
    profile. No member ID or request code supplied by the browser is trusted
    as an identity selector.
    """
    if not request.user.is_authenticated:
        return None, None, redirect(
            f"{reverse('portal:member_login')}?next={request.path}"
        )

    member, library = _resolve_member_and_library(request.user)

    if member is None or library is None or member.role != "general":
        raise Http404("General Member portal account not found.")

    if (
        not member.user_id
        or member.user_id != request.user.pk
        or not request.user.is_active
    ):
        logout(request)
        messages.error(request, "Your portal account is not available.")
        return None, None, redirect("portal:member_login")

    allowed_statuses = ("membership_closed", "active") if allow_active else (
        "membership_closed",
    )

    if member.status not in allowed_statuses:
        messages.error(
            request,
            "A renewal request is available only for a closed membership.",
        )
        return None, None, redirect("portal:member_dashboard")

    if library.is_academic_institution:
        raise Http404("Membership renewal is unavailable for this institution.")

    return member, library, None


def _notify_admin_membership_renewal(library, renewal):
    """Create a library-admin notification for a submitted renewal."""
    try:
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification
        from core.realtime import publish_live_update

        payment_note = (
            f"Fee ₹{renewal.fee_amount} "
            f"({renewal.get_payment_status_display()})"
            if renewal.fee_amount > 0
            else "No renewal fee required"
        )

        create_library_notification(
            library=library,
            title=f"Membership renewal: {renewal.member.full_name}",
            message=(
                f"{renewal.member.full_name} "
                f"({renewal.member.member_id}) submitted renewal "
                f"{renewal.request_code} for {renewal.billing_months} month(s). "
                f"{payment_note}."
            ),
            notif_type=LibraryNotification.TYPE_GENERAL,
            member=renewal.member,
            link_url=reverse("members:member_registrations"),
        )
        publish_live_update(library.pk, "registrations", "created")
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Could not notify administrator about renewal %s",
            renewal.pk,
        )


def member_renewal_request(request):
    """
    Create a monthly renewal request for the authenticated closed member.
    The monthly rate is snapshotted so later settings changes cannot alter
    an already-created request.
    """
    from decimal import Decimal, InvalidOperation
    from members.models import MemberRenewalRequest

    member, library, response = _renewal_portal_identity(request)
    if response:
        return response

    cfg = getattr(library, "member_settings", None)
    try:
        monthly_rate = Decimal(
            str(getattr(cfg, "monthly_membership_fee", "0.00") or "0.00")
        ).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        monthly_rate = Decimal("0.00")

    if monthly_rate < 0:
        monthly_rate = Decimal("0.00")

    pending = (
        MemberRenewalRequest.objects
        .filter(
            member=member,
            library=library,
            status__in=(
                MemberRenewalRequest.STATUS_PENDING_PAYMENT,
                MemberRenewalRequest.STATUS_PENDING_APPROVAL,
            ),
        )
        .order_by("-created_at")
        .first()
    )

    if request.method == "POST":
        if pending:
            messages.info(
                request,
                "You already have a renewal request awaiting payment or approval.",
            )
            return redirect(
                "portal:member_renewal_status",
                request_code=pending.request_code,
            )

        raw_months = (request.POST.get("billing_months") or "1").strip()
        try:
            months = int(raw_months)
        except (TypeError, ValueError):
            months = 0

        if months < 1 or months > 12:
            messages.error(request, "Please select a renewal period from 1 to 12 months.")
            return render(request, "portal/member/renewal_request.html", {
                **_portal_base_ctx(member, library),
                "monthly_fee": monthly_rate,
                "selected_months": 1,
            })

        fee_amount = (monthly_rate * months).quantize(Decimal("0.01"))

        if fee_amount > 0:
            payment_status = MemberRenewalRequest.PAY_PENDING
            request_status = MemberRenewalRequest.STATUS_PENDING_PAYMENT
        else:
            payment_status = MemberRenewalRequest.PAY_NOT_REQUIRED
            request_status = MemberRenewalRequest.STATUS_PENDING_APPROVAL

        renewal = MemberRenewalRequest.objects.create(
            library=library,
            member=member,
            monthly_fee_rate=monthly_rate,
            billing_months=months,
            fee_amount=fee_amount,
            validity_days=30 * months,
            payment_status=payment_status,
            status=request_status,
        )

        if fee_amount > 0:
            messages.success(
                request,
                f"Renewal request {renewal.request_code} created. "
                f"Please complete the payment of ₹{fee_amount}.",
            )
            return redirect(
                "portal:member_renewal_payment",
                request_code=renewal.request_code,
            )

        _notify_admin_membership_renewal(library, renewal)
        messages.success(
            request,
            "Your free renewal request has been submitted for administrator approval.",
        )
        return redirect(
            "portal:member_renewal_status",
            request_code=renewal.request_code,
        )

    return render(request, "portal/member/renewal_request.html", {
        **_portal_base_ctx(member, library),
        "monthly_fee": monthly_rate,
        "selected_months": 1,
        "pending_renewal": pending,
    })


def member_renewal_payment(request, request_code):
    """Payment screen for the authenticated member's own renewal request."""
    from members.models import MemberRenewalRequest

    member, library, response = _renewal_portal_identity(
        request, allow_active=True
    )
    if response:
        return response

    renewal = get_object_or_404(
        MemberRenewalRequest.objects.select_related("member", "library"),
        request_code=request_code,
        member=member,
        library=library,
    )

    if renewal.status != MemberRenewalRequest.STATUS_PENDING_PAYMENT:
        return redirect(
            "portal:member_renewal_status",
            request_code=renewal.request_code,
        )

    gateway_ready = False
    razorpay_key_id = ""

    try:
        ps = get_razorpay_credentials(library)
        gateway_ready = bool(ps.is_configured())
        if gateway_ready:
            razorpay_key_id = ps.key_id
    except Exception:
        pass

    if request.method == "POST":
        action = (request.POST.get("action") or "submit_reference").strip()

        if action == "create_razorpay_order":
            from django.http import JsonResponse

            if not gateway_ready:
                return JsonResponse({
                    "error": "Online payment gateway is not configured."
                }, status=400)

            if renewal.payment_status in (
                MemberRenewalRequest.PAY_PAID,
                MemberRenewalRequest.PAY_SUBMITTED,
            ):
                return JsonResponse({
                    "error": "A payment has already been submitted or verified."
                }, status=400)

            try:
                import razorpay
                ps = get_razorpay_credentials(library)
                client = razorpay.Client(auth=(ps.key_id, ps.key_secret))

                amount_paise = int(renewal.fee_amount * 100)
                order = client.order.create({
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": renewal.request_code[:40],
                })

                renewal.gateway_order_id = order["id"]
                renewal.payment_method = "online"
                renewal.save(update_fields=[
                    "gateway_order_id",
                    "payment_method",
                    "updated_at",
                ])

                return JsonResponse({
                    "order_id": order["id"],
                    "amount": amount_paise,
                    "key_id": ps.key_id,
                    "request_code": renewal.request_code,
                    "applicant": member.full_name,
                })
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "Unable to create Razorpay renewal order %s",
                    renewal.pk,
                )
                return JsonResponse({
                    "error": "Unable to initiate online payment."
                }, status=500)

        # Cash at Library Desk reference submission (online goes through Razorpay).
        pay_ref = (
            request.POST.get("payment_reference") or ""
        ).strip()[:120]

        if not pay_ref:
            messages.error(request, "Please enter the cash receipt reference from the library desk.")
            return render(request, "portal/member/renewal_payment.html", {
                **_portal_base_ctx(member, library),
                "renewal": renewal,
                "gateway_ready": gateway_ready,
                "razorpay_key_id": razorpay_key_id,
            })

        if renewal.payment_status in (
            MemberRenewalRequest.PAY_PAID,
            MemberRenewalRequest.PAY_SUBMITTED,
        ):
            messages.info(request, "Payment has already been submitted.")
            return redirect(
                "portal:member_renewal_status",
                request_code=renewal.request_code,
            )

        renewal.payment_method = "cash"
        renewal.payment_reference = pay_ref
        renewal.payment_status = MemberRenewalRequest.PAY_SUBMITTED
        renewal.status = MemberRenewalRequest.STATUS_PENDING_APPROVAL
        renewal.save(update_fields=[
            "payment_method",
            "payment_reference",
            "payment_status",
            "status",
            "updated_at",
        ])

        _notify_admin_membership_renewal(library, renewal)

        messages.success(
            request,
            "Payment reference submitted. Your renewal is awaiting administrator verification and approval.",
        )
        return redirect(
            "portal:member_renewal_status",
            request_code=renewal.request_code,
        )

    return render(request, "portal/member/renewal_payment.html", {
        **_portal_base_ctx(member, library),
        "renewal": renewal,
        "gateway_ready": gateway_ready,
        "razorpay_key_id": razorpay_key_id,
    })


@require_POST
def member_renewal_razorpay_verify(request, request_code):
    """Verify Razorpay signature and move the renewal into admin approval."""
    from members.models import MemberRenewalRequest

    member, library, response = _renewal_portal_identity(
        request, allow_active=True
    )
    if response:
        return response

    renewal = get_object_or_404(
        MemberRenewalRequest,
        request_code=request_code,
        member=member,
        library=library,
    )

    payment_url = reverse(
        "portal:member_renewal_payment",
        kwargs={"request_code": renewal.request_code},
    )

    if renewal.status != MemberRenewalRequest.STATUS_PENDING_PAYMENT:
        return redirect(
            "portal:member_renewal_status",
            request_code=renewal.request_code,
        )

    order_id = (request.POST.get("razorpay_order_id") or "").strip()
    payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
    signature = (request.POST.get("razorpay_signature") or "").strip()

    if not (order_id and payment_id and signature):
        messages.error(request, "Missing Razorpay payment verification details.")
        return redirect(payment_url)

    if order_id != renewal.gateway_order_id:
        messages.error(request, "Razorpay order ID mismatch.")
        return redirect(payment_url)

    if renewal.payment_status == MemberRenewalRequest.PAY_PAID:
        return redirect(
            "portal:member_renewal_status",
            request_code=renewal.request_code,
        )

    try:
        import razorpay
        ps = get_razorpay_credentials(library)

        if not ps.is_configured():
            raise ValueError("Payment gateway is not configured.")

        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))

        # First verify the cryptographic checkout signature.
        client.utility.verify_payment_signature({
            "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": signature,
        })

        # Then independently fetch payment and order from Razorpay.
        # Never trust browser callback fields as proof of captured funds.
        payment = client.payment.fetch(payment_id)
        order = client.order.fetch(order_id)

    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Razorpay renewal payment verification/API fetch failed: %s",
            renewal.pk,
        )
        messages.error(
            request,
            "Razorpay could not confirm this payment. It has not been "
            "marked as paid. Please contact the library administrator "
            "before attempting another payment.",
        )
        return redirect(payment_url)

    expected_amount_paise = int(renewal.fee_amount * 100)

    payment_is_valid = (
        str(payment.get("id") or "") == payment_id
        and str(payment.get("order_id") or "") == order_id
        and int(payment.get("amount") or 0) == expected_amount_paise
        and str(payment.get("currency") or "").upper() == "INR"
        and str(payment.get("status") or "").lower() == "captured"
        and payment.get("captured") is True
    )

    if not payment_is_valid:
        messages.error(
            request,
            "Razorpay payment is not captured or its order, amount, "
            "or currency does not match this renewal. Membership "
            "has not been renewed.",
        )
        return redirect(payment_url)

    order_is_valid = (
        str(order.get("id") or "") == order_id
        and int(order.get("amount") or 0) == expected_amount_paise
        and int(order.get("amount_paid") or 0) == expected_amount_paise
        and str(order.get("currency") or "").upper() == "INR"
        and str(order.get("status") or "").lower() == "paid"
    )

    if not order_is_valid:
        messages.error(
            request,
            "Razorpay order is not fully paid or its amount/currency "
            "does not match this renewal. Membership has not been renewed.",
        )
        return redirect(payment_url)

    renewal.gateway_payment_id = payment_id
    renewal.payment_reference = payment_id
    renewal.payment_method = "online"
    renewal.payment_status = MemberRenewalRequest.PAY_PAID
    renewal.receipt_number = f"RCP-{renewal.request_code}"
    renewal.paid_at = timezone.now()
    renewal.status = MemberRenewalRequest.STATUS_PENDING_APPROVAL

    renewal.save(update_fields=[
        "gateway_payment_id",
        "payment_reference",
        "payment_method",
        "payment_status",
        "receipt_number",
        "paid_at",
        "status",
        "updated_at",
    ])

    _notify_admin_membership_renewal(library, renewal)

    messages.success(
        request,
        "Online payment verified successfully. Your membership renewal is now awaiting administrator approval.",
    )
    return redirect(
        "portal:member_renewal_status",
        request_code=renewal.request_code,
    )


def member_renewal_status(request, request_code):
    """Show renewal request status only to its linked General Member."""
    from members.models import MemberRenewalRequest

    member, library, response = _renewal_portal_identity(
        request, allow_active=True
    )
    if response:
        return response

    renewal = get_object_or_404(
        MemberRenewalRequest.objects.select_related("member", "library", "reviewed_by"),
        request_code=request_code,
        member=member,
        library=library,
    )

    return render(request, "portal/member/renewal_status.html", {
        **_portal_base_ctx(member, library),
        "renewal": renewal,
    })



# Live pre-booking fragments
def _prebookings_live_fragment(request, role):
    member = request.portal_member
    library = request.portal_library

    prebookings = (
        BookPreBooking.objects.filter(member=member, library=library)
        .select_related("book", "book_copy")
        .order_by("-created_at")
    )

    if role == "student":
        context = {
            "heading": "Book Reservations",
            "browse_url": reverse("portal:student_books"),
            "browse_text": "Browse Books to Pre-Book",
            "cancel_url_name": "portal:student_cancel_prebooking",
        }
    elif role == "teacher":
        context = {
            "heading": "Book Reservations",
            "browse_url": reverse("portal:teacher_books"),
            "browse_text": "Browse Books to Pre-Book",
            "cancel_url_name": "portal:teacher_cancel_prebooking",
        }
    else:
        context = {
            "heading": "Pre-Booked Books",
            "browse_url": reverse("portal:member_books"),
            "browse_text": "Browse My Library Books",
            "cancel_url_name": "portal:member_cancel_prebooking",
        }

    context["prebookings"] = prebookings

    return render(
        request,
        "portal/partials/prebookings_list.html",
        context,
    )


@_portal_required("student")
def student_prebookings_fragment(request):
    return _prebookings_live_fragment(request, "student")


@_portal_required("teacher")
def teacher_prebookings_fragment(request):
    return _prebookings_live_fragment(request, "teacher")


@_portal_required("general")
def member_prebookings_fragment(request):
    return _prebookings_live_fragment(request, "general")
