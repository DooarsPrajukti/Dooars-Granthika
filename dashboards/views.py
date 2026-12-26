import base64
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models as db_models
from django.db.models import (
    Case, Count, DecimalField, ExpressionWrapper,
    F, Sum, Value, When,
)
from django.db.models.functions import Greatest
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.timesince import timesince
from django.views.decorators.http import require_POST

from core.security import is_safe_redirect_url
from core.realtime import publish_live_update


# ==========================================================
# 🏠 ADMIN DASHBOARD
# ==========================================================
@login_required
def admin_dashboard(request):
    from accounts.models import Library, LibraryRuleSettings
    from books.models import Book, BookCopy, Category
    from members.models import Member
    from transactions.models import Transaction

    library = _get_library_or_404(request)

    rules_qs = LibraryRuleSettings.objects.filter(library=library).first()
    if not rules_qs or not getattr(rules_qs, "is_setup_complete", False):
        return redirect("accounts:library_setup")

    owner = library.user
    today            = date.today()
    this_month_start = _first_of_month(today, months_back=0)
    last_month_start = _first_of_month(today, months_back=1)
    last_month_end   = this_month_start - timedelta(days=1)

    Transaction.sync_overdue_for_library(library)

    # ── Library count ─────────────────────────────────────────
    if request.user.is_superuser:
        total_libraries      = Library.objects.count()
        libraries_this_month = Library.objects.filter(
            created_at__date__gte=this_month_start
        ).count()
        libraries_last_month = Library.objects.filter(
            created_at__date__gte=last_month_start,
            created_at__date__lte=last_month_end,
        ).count()
    else:
        total_libraries = 1
        libraries_this_month = libraries_last_month = 0
    libraries_change = libraries_this_month - libraries_last_month

    # ── Books ─────────────────────────────────────────────────
    total_books = BookCopy.objects.filter(book__owner=owner).count()
    books_this_month = Book.objects.filter(
        owner=owner, created_at__date__gte=this_month_start
    ).count()
    books_last_month = Book.objects.filter(
        owner=owner,
        created_at__date__gte=last_month_start,
        created_at__date__lte=last_month_end,
    ).count()
    books_change = books_this_month - books_last_month

    # ── Members ───────────────────────────────────────────────
    total_members      = Member.objects.filter(owner=owner, status="active").count()
    members_this_month = Member.objects.filter(
        owner=owner,
        date_joined__date__gte=this_month_start,
    ).count()
    members_last_month = Member.objects.filter(
        owner=owner,
        date_joined__date__gte=last_month_start,
        date_joined__date__lte=last_month_end,
    ).count()
    members_change = members_this_month - members_last_month

    # ── Transactions ──────────────────────────────────────────
    base_txns = Transaction.objects.for_library(library)

    active_transactions = base_txns.filter(
        status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE)
    ).count()

    txns_this_month = base_txns.filter(issue_date__gte=this_month_start).count()
    txns_last_month = base_txns.filter(
        issue_date__gte=last_month_start,
        issue_date__lte=last_month_end,
    ).count()
    transactions_change = txns_this_month - txns_last_month

    # ── Member status breakdown ───────────────────────────────
    count_map = {
        row["status"]: row["cnt"]
        for row in Member.objects.filter(owner=owner)
            .values("status")
            .annotate(cnt=Count("id"))
    }
    active_count   = count_map.get("active",   0)
    passout_count  = count_map.get("passout",  0) + count_map.get("retired", 0)
    inactive_count = count_map.get("inactive", 0) + count_map.get("blocked", 0)
    total_count    = active_count + passout_count + inactive_count

    def _pct(n):
        return round(n / total_count * 100, 1) if total_count else 0

    stats = {
        "active_count":        active_count,
        "passout_count":       passout_count,
        "inactive_count":      inactive_count,
        "total_count":         total_count,
        "active_percentage":   _pct(active_count),
        "passout_percentage":  _pct(passout_count),
        "inactive_percentage": _pct(inactive_count),
    }

    # ── Chart 1: Monthly Loans (last 6 months) ────────────────
    _loan_labels_raw, _loan_data_raw = [], []
    for i in range(5, -1, -1):
        ms  = _first_of_month(today, months_back=i)
        me  = _first_of_next_month(ms)
        cnt = base_txns.filter(issue_date__gte=ms, issue_date__lt=me).count()
        _loan_labels_raw.append(ms.strftime("%b %Y"))
        _loan_data_raw.append(cnt)
    loans_have_data = any(v > 0 for v in _loan_data_raw)

    # ── Chart 2: Books by Category ────────────────────────────
    cat_qs = (
        Category.objects
        .filter(owner=owner)
        .annotate(cnt=Count("books"))
        .filter(cnt__gt=0)
        .order_by("-cnt")[:8]
    )
    _cat_labels_raw      = [c.name for c in cat_qs]
    _cat_data_raw        = [c.cnt  for c in cat_qs]
    categories_have_data = len(_cat_labels_raw) > 0

    # ── Chart 3: New Members per day (last 7 days) ────────────
    day_count_map = {
        row["date_joined__date"]: row["cnt"]
        for row in Member.objects.filter(
            owner=owner,
            date_joined__date__gte=today - timedelta(days=6),
            date_joined__date__lte=today,
        ).values("date_joined__date").annotate(cnt=Count("id"))
    }
    _day_labels_raw, _day_data_raw = [], []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        _day_labels_raw.append(d.strftime("%a"))
        _day_data_raw.append(day_count_map.get(d, 0))
    members_chart_have_data = any(v > 0 for v in _day_data_raw)

    # ── Chart 4: Members by Department ───────────────────────
    dept_qs = (
        Member.objects
        .filter(owner=owner)
        .values("department__name")
        .annotate(cnt=Count("id"))
        .order_by("-cnt")
    )
    _dept_labels_raw = [row["department__name"] or "No Department" for row in dept_qs]
    _dept_data_raw   = [row["cnt"] for row in dept_qs]
    dept_have_data   = len(_dept_labels_raw) > 0

    # ── Chart 5: Member Status (pie) ──────────────────────────
    status_have_data = total_count > 0

    # ── Overdue & Fines (authoritative finance.Fine / finance.Payment tables) ──
    from finance.models import Fine as FineModel, Payment as PaymentModel

    overdue_qs = (
        base_txns
        .filter(status=Transaction.STATUS_OVERDUE)
        .select_related("member", "book")
        .order_by("due_date")
    )
    overdue_count   = overdue_qs.count()
    due_today_count = base_txns.filter(
        due_date=today,
        status=Transaction.STATUS_ISSUED,
    ).count()

    auto_fine = bool(rules_qs.auto_fine) if rules_qs else True
    grace_days = int(rules_qs.grace_period or 0) if rules_qs else 0

    total_fines_pending = (
        FineModel.objects.for_library(library)
        .filter(status=FineModel.STATUS_UNPAID)
        .aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    # Also include live accruing overdue fines not yet synced to Fine table
    for txn in overdue_qs.filter(fine_paid=False):
        if not FineModel.objects.for_library(library).filter(
            transaction=txn, fine_type=FineModel.TYPE_OVERDUE
        ).exists():
            days_late = max(0, (today - txn.due_date).days - grace_days)
            if auto_fine and days_late > 0:
                total_fines_pending += Decimal(str(txn.fine_rate_per_day or 0)) * days_late
    total_fines_pending = Decimal(str(total_fines_pending)).quantize(Decimal("0.01"))

    total_fines_collected = (
        PaymentModel.objects.filter(library=library, status=PaymentModel.STATUS_SUCCESS)
        .aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    total_fines_collected = Decimal(str(total_fines_collected)).quantize(Decimal("0.01"))

    overdue_transactions = []
    for txn in overdue_qs[:10]:
        raw_days = max(0, (today - txn.due_date).days)
        chargeable = max(0, raw_days - grace_days)
        txn.days_overdue = raw_days
        txn.display_fine = (
            (Decimal(str(txn.fine_rate_per_day or 0)) * chargeable).quantize(Decimal("0.01"))
            if auto_fine else Decimal("0.00")
        )
        overdue_transactions.append(txn)

    # ── Book Pre-Bookings (Students, Teachers & Members) ──────
    from portal.models import BookPreBooking

    active_prebookings_qs = (
        BookPreBooking.objects.filter(
            library=library,
            status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
        )
        .select_related("member", "book", "book_copy")
        .order_by("-created_at")
    )
    active_prebookings_count = active_prebookings_qs.count()
    active_prebookings = list(active_prebookings_qs[:15])

    # ── Recent Activity Feed ──────────────────────────────────
    recent_activities = []
    for pb in active_prebookings_qs[:4]:
        role_label = pb.member.get_role_display() if hasattr(pb.member, "get_role_display") else "Member"
        recent_activities.append({
            "title":       f"Pre-booking ({role_label}): {pb.book.title}",
            "description": f"{pb.member.full_name} ({pb.member.member_id}) · {pb.get_status_display()}",
            "icon":        "bookmark",
            "color":       "yellow" if pb.status == BookPreBooking.STATUS_PENDING else "green",
            "timestamp":   timesince(pb.created_at) + " ago",
            "_sort_dt":    pb.created_at,
        })

    for txn in base_txns.select_related("member", "book").order_by("-created_at")[:5]:
        if txn.status == Transaction.STATUS_RETURNED:
            icon, color, title = "undo-alt",             "green",  f"Book returned: {txn.book.title}"
        elif txn.status == Transaction.STATUS_OVERDUE:
            icon, color, title = "exclamation-triangle", "red",    f"Overdue: {txn.book.title}"
        elif txn.status == Transaction.STATUS_LOST:
            icon, color, title = "times-circle",         "red",    f"Lost book: {txn.book.title}"
        else:
            icon, color, title = "book",                 "blue",   f"Book issued: {txn.book.title}"
        recent_activities.append({
            "title":       title,
            "description": f"{txn.member.first_name} {txn.member.last_name}",
            "icon":        icon,
            "color":       color,
            "timestamp":   timesince(txn.created_at) + " ago",
            "_sort_dt":    txn.created_at,
        })

    for m in Member.objects.filter(owner=owner).order_by("-date_joined", "-id")[:3]:
        role_label = m.get_role_display() if hasattr(m, "get_role_display") else ""
        recent_activities.append({
            "title":       f"New member: {m.first_name} {m.last_name}",
            "description": f"ID: {m.member_id}  {role_label}".strip(),
            "icon":        "user-plus",
            "color":       "purple",
            "timestamp":   timesince(m.date_joined) + " ago",
            "_sort_dt":    m.date_joined,
        })
    recent_activities.sort(key=lambda item: item["_sort_dt"], reverse=True)
    recent_activities = recent_activities[:8]

    recent_members = (
        Member.objects
        .filter(owner=owner)
        .select_related("department")
        .order_by("-date_joined", "-id")[:5]
    )

    # ── Library logo ──────────────────────────────────────────
    library_logo_b64 = ""
    if library.library_logo and library.library_logo_mime:
        raw_data = library.library_logo
        if isinstance(raw_data, memoryview):
            raw_data = raw_data.tobytes()
        elif not isinstance(raw_data, bytes):
            raw_data = bytes(raw_data)
        raw = base64.b64encode(raw_data).decode("ascii")
        library_logo_b64 = f"data:{library.library_logo_mime};base64,{raw}"

    notification_count = overdue_count
    context = {
        # ── Section 1: Library Overview ──────────────────────
        "total_libraries":       total_libraries,
        "libraries_change":      libraries_change,
        "total_books":           total_books,
        "books_change":          books_change,
        "total_members":         total_members,
        "members_change":        members_change,
        "active_transactions":   active_transactions,
        "transactions_change":   transactions_change,

        # ── Section 2: Membership Stats ──────────────────────
        "stats":                 stats,

        # ── Section 4: Charts (raw Python lists serialized safely via json_script) ──
        "loans_have_data":       loans_have_data,
        "categories_have_data":  categories_have_data,
        "monthly_loan_labels":   _loan_labels_raw if loans_have_data else [],
        "monthly_loan_data":     _loan_data_raw   if loans_have_data else [],
        "category_labels":       _cat_labels_raw  if categories_have_data else [],
        "category_data":         _cat_data_raw    if categories_have_data else [],
        "member_day_labels":     _day_labels_raw  if members_chart_have_data else [],
        "member_day_data":       _day_data_raw    if members_chart_have_data else [],
        "department_labels":     _dept_labels_raw if dept_have_data else [],
        "department_data":       _dept_data_raw   if dept_have_data else [],
        "status_have_data":      status_have_data,

        # ── Section 5: Overdue & Fines ───────────────────────
        "overdue_count":         overdue_count,
        "overdue_transactions":  overdue_transactions,
        "total_fines_pending":   total_fines_pending,
        "total_fines_collected": total_fines_collected,
        "due_today_count":       due_today_count,

        # ── Section 6: Recent Activity, Pre-Bookings & Members ──
        "recent_activities":        recent_activities,
        "recent_members":           recent_members,
        "active_prebookings":       active_prebookings,
        "active_prebookings_count": active_prebookings_count,

        # ── UI ───────────────────────────────────────────────
        "library_logo_b64":      library_logo_b64,
        "notification_count":    notification_count,
    }
    return render(request, "dashboards/admin_dashboard.html", context)


# ==========================================================
# 🔔 LIBRARY ADMIN NOTIFICATIONS & PRE-BOOKING MANAGEMENT
# ==========================================================
@login_required
def notifications_page(request):
    from .models import LibraryNotification
    from portal.models import BookPreBooking

    library = _get_library_or_404(request)
    active_filter = (request.GET.get("filter") or "all").strip().lower()

    qs = LibraryNotification.objects.filter(library=library).select_related(
        "member", "book", "book_copy", "prebooking", "prebooking__book_copy"
    )
    if active_filter == "unread":
        qs = qs.filter(is_read=False)
    elif active_filter == "applications":
        qs = qs.filter(notif_type=LibraryNotification.TYPE_APPLICATION)
    elif active_filter == "prebookings":
        qs = qs.filter(
            notif_type__in=(
                LibraryNotification.TYPE_PREBOOKING,
                LibraryNotification.TYPE_PREBOOKING_READY,
                LibraryNotification.TYPE_PREBOOKING_CANCELLED,
            )
        )
    else:
        active_filter = "all"

    notifications = list(qs[:60])
    unread_count = LibraryNotification.objects.filter(library=library, is_read=False).count()

    # Automatically mark viewed notifications as seen/read when the user opens Notifications
    seen_unread_ids = [n.pk for n in notifications if not n.is_read]
    if seen_unread_ids:
        LibraryNotification.objects.filter(
            library=library, pk__in=seen_unread_ids, is_read=False
        ).update(is_read=True)
        for notification in notifications:
            if notification.pk in seen_unread_ids:
                notification.is_read = True
        publish_live_update(library.pk, "notifications", "status_changed")
        unread_count = LibraryNotification.objects.filter(library=library, is_read=False).count()

    active_prebookings = list(
        BookPreBooking.objects.filter(
            library=library,
            status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
        )
        .select_related("member", "book", "book_copy")
        .order_by("-created_at")[:30]
    )

    return render(
        request,
        "dashboards/notifications.html",
        {
            "library": library,
            "notifications": notifications,
            "unread_count": unread_count,
            "active_filter": active_filter,
            "active_prebookings": active_prebookings,
        },
    )


@login_required
def open_notification(request, pk):
    """Mark a single notification as read and jump straight to its target page."""
    from .models import LibraryNotification

    library = _get_library_or_404(request)
    notif = get_object_or_404(LibraryNotification, pk=pk, library=library)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])
        publish_live_update(library.pk, "notifications", "status_changed")

    fallback = reverse("dashboard:notifications")
    target = (notif.link_url or "").strip() or fallback
    next_url = target if is_safe_redirect_url(request, target) else fallback
    return redirect(next_url)


@login_required
@require_POST
def mark_notifications_seen(request):
    """Mark visible dropdown or banner notification(s) as read without page reload."""
    from django.http import JsonResponse
    from .models import LibraryNotification

    library = _get_library_or_404(request)
    notif_id = request.POST.get("notification_id")
    if not notif_id and request.content_type == "application/json":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
            notif_id = payload.get("notification_id")
        except Exception:
            notif_id = None

    if notif_id:
        try:
            nid = int(notif_id)
            updated = LibraryNotification.objects.filter(
                library=library, pk=nid, is_read=False
            ).update(is_read=True)
        except (TypeError, ValueError):
            updated = 0
    else:
        recent_ids = list(
            LibraryNotification.objects.filter(library=library, is_read=False)
            .order_by("-created_at")
            .values_list("pk", flat=True)[:20]
        )
        updated = (
            LibraryNotification.objects.filter(library=library, pk__in=recent_ids).update(is_read=True)
            if recent_ids
            else 0
        )

    if updated:
        publish_live_update(library.pk, "notifications", "status_changed")

    remaining = LibraryNotification.objects.filter(library=library, is_read=False).count()
    return JsonResponse({"ok": True, "marked": updated, "unread_count": remaining})


@login_required
@require_POST
def mark_notification_read(request, pk):
    from .models import LibraryNotification

    library = _get_library_or_404(request)
    notif = get_object_or_404(LibraryNotification, pk=pk, library=library)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])
        publish_live_update(library.pk, "notifications", "status_changed")

    fallback = reverse("dashboard:notifications")
    candidate = request.POST.get("next") or fallback
    next_url = candidate if is_safe_redirect_url(request, candidate) else fallback
    return redirect(next_url)


@login_required
@require_POST
def mark_all_notifications_read(request):
    from .models import LibraryNotification

    library = _get_library_or_404(request)
    LibraryNotification.objects.filter(library=library, is_read=False).update(is_read=True)
    messages.success(request, "All notifications marked as read.")

    fallback = reverse("dashboard:notifications")
    candidate = request.POST.get("next") or fallback
    next_url = candidate if is_safe_redirect_url(request, candidate) else fallback
    return redirect(next_url)


@login_required
@require_POST
def update_prebooking_status(request, pk):
    from books.models import BookCopy
    from portal.models import BookPreBooking, PortalNotification
    from portal.services import assign_copy_for_prebooking, create_portal_notification

    library = _get_library_or_404(request)
    pb = get_object_or_404(BookPreBooking.objects.select_related("member", "book", "book_copy"), pk=pk, library=library)
    new_status = (request.POST.get("status") or "").strip().lower()

    if new_status == BookPreBooking.STATUS_READY:
        expires_at = date.today() + timedelta(days=3)
        assigned_copy = pb.book_copy
        if assigned_copy is None or assigned_copy.status != BookCopy.Status.AVAILABLE:
            assigned_copy = assign_copy_for_prebooking(
                library, pb.book, prefer_available=True, exclude_booking_pk=pb.pk
            ) or pb.book_copy
        pb.status = BookPreBooking.STATUS_READY
        pb.book_copy = assigned_copy
        pb.notified_at = timezone.now()
        pb.expires_at = expires_at
        pb.save(update_fields=["status", "book_copy", "notified_at", "expires_at", "updated_at"])

        if pb.member.role == "student":
            target_path = reverse("portal:student_prebookings")
        elif pb.member.role == "teacher":
            target_path = reverse("portal:teacher_prebookings")
        else:
            target_path = reverse("portal:member_prebookings")

        create_portal_notification(
            library=library,
            member=pb.member,
            title=f"Pre-booked book ready: {pb.book.title}",
            message=(
                f'"{pb.book.title}" is ready for pickup at {library.library_name}. '
                f'Please collect it by {expires_at.strftime("%d %b %Y")}.'
            ),
            notif_type=PortalNotification.TYPE_PREBOOKING_READY,
            related_book=pb.book,
            link_url=target_path,
        )
        messages.success(request, f'Pre-booking marked Ready for {pb.member.full_name} ("{pb.book.title}").')
    elif new_status in (BookPreBooking.STATUS_FULFILLED, BookPreBooking.STATUS_CANCELLED):
        pb.status = new_status
        pb.save(update_fields=["status", "updated_at"])
        label = "Fulfilled" if new_status == BookPreBooking.STATUS_FULFILLED else "Cancelled"

        create_portal_notification(
            library=library,
            member=pb.member,
            title=f"Pre-booking {label.lower()}: {pb.book.title}",
            message=(
                f'Your pre-booking for "{pb.book.title}" has been marked '
                f'{label.lower()} by the library administrator.'
            ),
            notif_type=PortalNotification.TYPE_GENERAL,
            related_book=pb.book,
            link_url=(
                reverse("portal:student_prebookings")
                if pb.member.role == "student"
                else reverse("portal:teacher_prebookings")
                if pb.member.role == "teacher"
                else reverse("portal:member_prebookings")
            ),
        )

        messages.info(request, f'Pre-booking for "{pb.book.title}" marked {label}.')
    else:
        messages.error(request, "Invalid pre-booking status update requested.")

    if new_status in (
        BookPreBooking.STATUS_READY,
        BookPreBooking.STATUS_FULFILLED,
        BookPreBooking.STATUS_CANCELLED,
    ):
        publish_live_update(
            library.pk,
            "prebookings",
            "status_changed",
            member_id=pb.member_id,
        )

    fallback = reverse("dashboard:admin_dashboard")
    candidate = request.POST.get("next") or request.META.get("HTTP_REFERER") or fallback
    next_url = candidate if is_safe_redirect_url(request, candidate) else fallback
    return redirect(next_url)


# ==========================================================
# HELPERS
# ==========================================================

def _get_library_or_404(request):
    try:
        return request.user.library
    except Exception:
        raise Http404("No library associated with this account.")


def _first_of_month(ref_date, months_back=0):
    m, y = ref_date.month - months_back, ref_date.year
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def _first_of_next_month(d):
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)

# ==========================================================
# LIVE ADMIN DASHBOARD FRAGMENTS
# ==========================================================

@login_required
def prebookings_live_fragment(request):
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        return redirect(f"{reverse('dashboard:admin_dashboard')}#prebookings-section")

    from portal.models import BookPreBooking

    library = _get_library_or_404(request)

    qs = BookPreBooking.objects.filter(
        library=library,
        status__in=(
            BookPreBooking.STATUS_PENDING,
            BookPreBooking.STATUS_READY,
        ),
    ).select_related(
        "member", "book", "book_copy"
    ).order_by("-created_at")

    context = {
        "active_prebookings": list(qs[:15]),
        "active_prebookings_count": qs.count(),
    }

    return render(
        request,
        "dashboards/partials/admin_prebookings_panel.html",
        context,
    )


@login_required
def notification_badge_fragment(request):
    from dashboards.models import LibraryNotification

    library = _get_library_or_404(request)

    unread_count = LibraryNotification.objects.filter(
        library=library,
        is_read=False,
    ).count()

    return render(
        request,
        "dashboards/partials/notification_badge.html",
        {"unread_count": unread_count},
    )


@login_required
def registrations_badge_fragment(request):
    from members.models import MemberApplication, MemberRegistrationRequest

    library = _get_library_or_404(request)
    pending_apps = MemberApplication.objects.filter(
        library=library,
        status__in=(
            MemberApplication.STATUS_SUBMITTED,
            MemberApplication.STATUS_UNDER_REVIEW,
            MemberApplication.STATUS_ID_VERIFICATION,
            MemberApplication.STATUS_DOCUMENT_VERIFICATION,
            MemberApplication.STATUS_INFORMATION_REQUIRED,
        ),
    ).count()
    pending_regs = (
        0
        if library.is_academic_institution
        else MemberRegistrationRequest.objects.filter(
            library=library,
            status=MemberRegistrationRequest.STATUS_PENDING_APPROVAL,
        ).count()
    )
    return render(
        request,
        "dashboards/partials/registrations_badge.html",
        {"pending_count": pending_apps + pending_regs},
    )


@login_required
def site_notification_fragment(request):
    from core.context_processors import library_notifications

    ctx = library_notifications(request)
    return render(
        request,
        "dashboards/partials/site_notification_bar.html",
        {"site_notification": ctx.get("site_notification")},
    )

@login_required
def topbar_notifications_fragment(request):
    from dashboards.models import LibraryNotification

    library = _get_library_or_404(request)

    qs = LibraryNotification.objects.filter(
        library=library
    ).select_related(
        "member", "book", "book_copy",
        "prebooking", "prebooking__book_copy"
    ).order_by("-created_at")

    unread_count = qs.filter(is_read=False).count()

    return render(
        request,
        "dashboards/partials/topbar_notifications.html",
        {
            "unread_count": unread_count,
            "recent_notifications": list(qs[:8]),
            "next_url": reverse("dashboard:admin_dashboard"),
        },
    )
