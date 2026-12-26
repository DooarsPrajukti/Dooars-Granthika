"""
members/views.py
────────────────
All views for the members app.
Every queryset is filtered by `owner=request.user` (multi-tenancy).

Photo serving
─────────────
Member photos are stored as binary blobs (BinaryField) in MySQL.
Use the `member_photo` view to serve them:
    <img src="{% url 'members:member_photo' member.pk %}">
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.db.models import Q, Count, Sum, F, ExpressionWrapper, IntegerField
from django.utils import timezone
from django.core.paginator import Paginator
from django.urls import reverse
from django.views.decorators.http import require_POST
from datetime import timedelta
import base64
import json

from .models import Member, MemberRegistrationRequest, MemberRenewalRequest, Department, Course, AcademicYear, Semester, Transaction
from .forms import (
    MemberForm, DepartmentForm, CourseForm, AcademicYearForm, SemesterForm,
    StudentMemberForm, TeacherMemberForm, GeneralMemberForm,
)

# Optional email service — graceful no-op if not wired yet
try:
    from core.email_service import send_member_confirmation_email
except ImportError:
    def send_member_confirmation_email(member):
        pass


# ── Role form map ─────────────────────────────────────────────────────────────
_ROLE_FORM_MAP = {
    "student": StudentMemberForm,
    "teacher": TeacherMemberForm,
    "general": GeneralMemberForm,
}


def _get_role_form(role):
    return _ROLE_FORM_MAP.get(role, StudentMemberForm)


def _get_institute_type(user):
    try:
        lib = user.library
        if lib.is_academic_institution:
            return "Institution"
        return lib.institute_type or ""
    except Exception:
        return ""


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _library_admin_required(fn):
    """Ensure the logged-in user owns a Library (blocks portal members and non-library accounts)."""
    from functools import wraps

    @wraps(fn)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if hasattr(request.user, "member_profile"):
            from portal.services import get_portal_home_url_name
            return redirect(get_portal_home_url_name(request.user.member_profile.role))
        if not hasattr(request.user, "library"):
            if request.user.is_superuser or hasattr(request.user, "staff_profile"):
                return redirect("superuser:dashboard")
            messages.error(request, "A library account is required to access member management.")
            return redirect("accounts:signin")
        return fn(request, *args, **kwargs)
    return _wrapped


def _owner_ctx(request):
    """Return the four lookup querysets and institute type that list pages need."""
    return {
        "departments":    Department.objects.filter(owner=request.user),
        "courses":        Course.objects.filter(owner=request.user),
        "academic_years": AcademicYear.objects.filter(owner=request.user),
        "semesters":      Semester.objects.filter(owner=request.user),
        "institute_type": _get_institute_type(request.user),
    }


def _paginate(qs_or_list, request, per_page=20):
    paginator = Paginator(qs_or_list, per_page)
    page_obj  = paginator.get_page(request.GET.get("page"))
    return page_obj


def _pending_counts(member, owner):
    """
    Return (pending_books, pending_fines_decimal, lost_items) for one member.

    Queries the transactions app (Fine + Transaction scoped by library) as the
    authoritative source.  Falls back to the legacy members.Transaction model
    (scoped by owner) if the transactions app is unavailable.
    """
    library = None
    try:
        library = owner.library   # OneToOneField on accounts.Library
    except Exception:
        pass

    if library is not None:
        from transactions.models import Transaction as TxnModel
        from finance.models import Fine as FineModel
        from django.db.models import Sum as _Sum

        pending_books = TxnModel.objects.for_library(library).filter(
            member=member,
            status__in=[TxnModel.STATUS_ISSUED, TxnModel.STATUS_OVERDUE],
        ).count()

        lost_items = TxnModel.objects.for_library(library).filter(
            member=member,
            status=TxnModel.STATUS_LOST,
        ).exclude(missing_record__status="recovered").count()

        # All unpaid fines: overdue + damage + lost-book penalties
        pending_fines = (
            FineModel.objects.for_library(library).filter(
                transaction__member=member,
                status=FineModel.STATUS_UNPAID,
            ).aggregate(total=_Sum("amount"))["total"]
            or 0
        )

        return pending_books, pending_fines, lost_items

    # Legacy fallback: members.Transaction scoped by owner
    pending_books = Transaction.objects.filter(
        member=member, owner=owner, status__in=["issued", "overdue"]
    ).count()

    pending_fines = (
        Transaction.objects.filter(
            member=member, owner=owner, fine_paid=False
        ).aggregate(total=Sum("fine_amount"))["total"]
        or 0
    )

    lost_items = Transaction.objects.filter(
        member=member, owner=owner, status="lost"
    ).count()

    return pending_books, pending_fines, lost_items


def _wants_json(request):
    """True when the caller expects a JSON response (AJAX fetch)."""
    return (
        request.headers.get("Accept", "").startswith("application/json")
        or request.content_type == "application/json"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )


# ──────────────────────────────────────────────────────────────────────────────
# Dashboard
# ──────────────────────────────────────────────────────────────────────────────

@_library_admin_required
def members_dashboard(request):
    members = Member.objects.filter(owner=request.user)

    total    = members.count()
    active   = members.filter(status="active").count()
    passout  = members.filter(status__in=["passout", "retired"]).count()
    inactive = members.filter(status="inactive").count()

    def pct(n):
        return round(n / total * 100, 1) if total else 0

    stats = {
        "total_count":         total,
        "active_count":        active,
        "passout_count":       passout,
        "inactive_count":      inactive,
        "active_percentage":   pct(active),
        "passout_percentage":  pct(passout),
        "inactive_percentage": pct(inactive),
    }

    recent_members = members.order_by("-created_at")[:10]

    departments = (
        Department.objects.filter(owner=request.user)
        .annotate(member_count=Count("members"))
        .filter(member_count__gt=0)
    )

    context = {
        **stats,
        "stats":             stats,
        "recent_members":    recent_members,
        "department_labels": json.dumps([d.name for d in departments]),
        "department_data":   json.dumps([d.member_count for d in departments]),
    }
    return render(request, "members/members_dashboard.html", context)


# ──────────────────────────────────────────────────────────────────────────────
# Member list views
# ──────────────────────────────────────────────────────────────────────────────

def _safe_int(val):
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


@_library_admin_required
def members_list(request):
    members = Member.objects.filter(owner=request.user).select_related(
        "department", "course", "year", "semester"
    )

    if request.GET.get("status"):
        members = members.filter(status=request.GET["status"])
    if request.GET.get("role"):
        members = members.filter(role=request.GET["role"])
    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))
    if _safe_int(request.GET.get("course")) is not None:
        members = members.filter(course_id=_safe_int(request.GET["course"]))
    if _safe_int(request.GET.get("year")) is not None:
        members = members.filter(year_id=_safe_int(request.GET["year"]))
    if _safe_int(request.GET.get("semester")) is not None:
        members = members.filter(semester_id=_safe_int(request.GET["semester"]))

    search = request.GET.get("search", "").strip()
    if search:
        members = members.filter(
            Q(first_name__icontains=search) | Q(last_name__icontains=search)
            | Q(email__icontains=search)    | Q(member_id__icontains=search)
            | Q(phone__icontains=search)    | Q(roll_number__icontains=search)
        )

    total_count = members.count()
    page_obj    = _paginate(members, request)
    context = {
        **_owner_ctx(request),
        "members":      page_obj,
        "page_obj":     page_obj,
        "is_paginated": page_obj.has_other_pages(),
        "total_count":  total_count,
    }
    return render(request, "members/members_list.html", context)


@_library_admin_required
def members_active(request):
    members = Member.objects.filter(
        owner=request.user, status="active"
    ).select_related("department", "course", "year", "semester")

    if request.GET.get("role"):
        members = members.filter(role=request.GET["role"])
    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))
    if _safe_int(request.GET.get("course")) is not None:
        members = members.filter(course_id=_safe_int(request.GET["course"]))
    if _safe_int(request.GET.get("year")) is not None:
        members = members.filter(year_id=_safe_int(request.GET["year"]))

    search = request.GET.get("search", "").strip()
    if search:
        members = members.filter(
            Q(first_name__icontains=search) | Q(last_name__icontains=search)
            | Q(email__icontains=search)    | Q(member_id__icontains=search)
        )

    total_count = members.count()
    page_obj    = _paginate(members, request)
    context = {
        **_owner_ctx(request),
        "members":      page_obj,
        "page_obj":     page_obj,
        "is_paginated": page_obj.has_other_pages(),
        "total_count":  total_count,
    }
    return render(request, "members/members_active.html", context)


@_library_admin_required
def members_inactive(request):
    members = Member.objects.filter(
        owner=request.user, status="inactive"
    ).select_related("department", "course", "year", "semester")

    if request.GET.get("role"):
        members = members.filter(role=request.GET["role"])
    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))
    if request.GET.get("reason"):
        reason = request.GET["reason"].strip()
        members = members.filter(
            Q(inactive_reason_type=reason) | Q(inactive_reason__icontains=reason)
        )
    if _safe_int(request.GET.get("year")) is not None:
        members = members.filter(year_id=_safe_int(request.GET["year"]))

    total_count = members.count()
    page_obj    = _paginate(members, request)
    context = {
        **_owner_ctx(request),
        "members":      page_obj,
        "page_obj":     page_obj,
        "is_paginated": page_obj.has_other_pages(),
        "total_count":  total_count,
    }
    return render(request, "members/members_inactive.html", context)


@_library_admin_required
def teachers_active(request):
    """Dedicated Active Teachers list (separate from Inactive & Retired teachers)."""
    members = Member.objects.filter(
        owner=request.user, role="teacher", status="active"
    ).select_related("department")

    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))

    search = request.GET.get("search", "").strip()
    if search:
        members = members.filter(
            Q(first_name__icontains=search) | Q(last_name__icontains=search)
            | Q(email__icontains=search)    | Q(member_id__icontains=search)
            | Q(roll_number__icontains=search)
        )

    total_count = members.count()
    inactive_retired_count = Member.objects.filter(
        owner=request.user, role="teacher", status__in=["inactive", "retired"]
    ).count()
    page_obj = _paginate(members, request)
    context = {
        **_owner_ctx(request),
        "members":                page_obj,
        "page_obj":               page_obj,
        "is_paginated":           page_obj.has_other_pages(),
        "total_count":            total_count,
        "inactive_retired_count": inactive_retired_count,
    }
    return render(request, "members/teachers_active.html", context)


@_library_admin_required
def teachers_inactive_retired(request):
    """Dedicated Inactive (Transferred / On Leave) & Retired Teachers list."""
    base_qs = Member.objects.filter(
        owner=request.user, role="teacher", status__in=["inactive", "retired"]
    ).select_related("department")

    inactive_count = base_qs.filter(status="inactive").count()
    retired_count = base_qs.filter(status="retired").count()
    transferred_count = base_qs.filter(
        status="inactive", inactive_reason_type=Member.INACTIVE_REASON_TRANSFERRED
    ).count()
    on_leave_count = base_qs.filter(
        status="inactive", inactive_reason_type=Member.INACTIVE_REASON_ON_LEAVE
    ).count()
    active_teachers_count = Member.objects.filter(
        owner=request.user, role="teacher", status="active"
    ).count()

    members = base_qs
    status_filter = (request.GET.get("status") or "").strip().lower()
    if status_filter in ("inactive", "retired"):
        members = members.filter(status=status_filter)

    reason_filter = (request.GET.get("reason") or "").strip().lower()
    if reason_filter in (Member.INACTIVE_REASON_TRANSFERRED, Member.INACTIVE_REASON_ON_LEAVE):
        members = members.filter(status="inactive", inactive_reason_type=reason_filter)

    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))

    search = request.GET.get("search", "").strip()
    if search:
        members = members.filter(
            Q(first_name__icontains=search) | Q(last_name__icontains=search)
            | Q(email__icontains=search)    | Q(member_id__icontains=search)
            | Q(roll_number__icontains=search)
        )

    total_count = members.count()
    page_obj = _paginate(members, request)
    context = {
        **_owner_ctx(request),
        "members":               page_obj,
        "page_obj":              page_obj,
        "is_paginated":          page_obj.has_other_pages(),
        "total_count":           total_count,
        "inactive_count":        inactive_count,
        "retired_count":         retired_count,
        "transferred_count":     transferred_count,
        "on_leave_count":        on_leave_count,
        "active_teachers_count": active_teachers_count,
    }
    return render(request, "members/teachers_inactive_retired.html", context)


@_library_admin_required
def members_passout(request):
    """Pass-out members with department / passout-year / clearance filtering."""
    members = Member.objects.filter(
        owner=request.user, status="passout"
    ).select_related("department", "course", "year", "semester")

    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))

    if request.GET.get("passout_year"):
        try:
            py = int(request.GET["passout_year"])
            members = members.annotate(
                computed_passout_year=ExpressionWrapper(
                    F("admission_year") + F("course__duration"),
                    output_field=IntegerField(),
                )
            ).filter(computed_passout_year=py)
        except (ValueError, TypeError):
            pass

    if request.GET.get("clearance"):
        members = members.filter(clearance_status=request.GET["clearance"])

    # Distinct passout years for the dropdown
    passout_years = (
        Member.objects.filter(owner=request.user, status="passout")
        .exclude(admission_year__isnull=True)
        .exclude(course__isnull=True)
        .annotate(
            passout_yr=ExpressionWrapper(
                F("admission_year") + F("course__duration"),
                output_field=IntegerField(),
            )
        )
        .values_list("passout_yr", flat=True)
        .distinct()
        .order_by("-passout_yr")
    )

    total_count = members.count()
    page_obj    = _paginate(members, request)

    context = {
        **_owner_ctx(request),
        "members":       page_obj,
        "page_obj":      page_obj,
        "is_paginated":  page_obj.has_other_pages(),
        "total_count":   total_count,
        "passout_years": passout_years,
    }
    return render(request, "members/members_passout.html", context)


# ──────────────────────────────────────────────────────────────────────────────
# Member CRUD
# ──────────────────────────────────────────────────────────────────────────────

@_library_admin_required
def member_detail(request, pk):
    member = get_object_or_404(Member, pk=pk, owner=request.user)
    try:
        from transactions.models import Transaction as TxnModel
        transactions = TxnModel.objects.filter(
            member=member, library__user=request.user
        ).select_related("book").order_by("-issue_date")[:10]
    except Exception:
        transactions = Transaction.objects.filter(
            member=member, owner=request.user
        ).order_by("-issue_date")[:10]

    # BinaryField is always truthy — check bytes length instead
    has_photo = bool(member.photo and bytes(member.photo))

    try:
        from subscriptions.features import role_has_portal_access
        library = getattr(request.user, "library", None)
        portal_eligible = role_has_portal_access(library, member.role)
    except Exception:
        portal_eligible = False

    from .id_card import build_member_card_verify_url
    library = getattr(request.user, "library", None)
    context = {
        "member":           member,
        "library":          library,
        "has_photo":        has_photo,
        "transactions":     transactions,
        "portal_eligible":  portal_eligible,
        "blocking_reasons": _build_blocking_reasons(member, request.user),
        "card_verify_url":  build_member_card_verify_url(member, request=request),
    }
    return render(request, "members/member_detail.html", context)


@_library_admin_required
def member_add(request):
    institute_type = _get_institute_type(request.user)
    default_role   = "student" if institute_type == "Institution" else "general"

    if request.method == "POST":
        library = getattr(request.user, "library", None)
        from subscriptions.features import check_library_quota
        ok_members, err_members = check_library_quota(library, "members", 1)
        if not ok_members:
            messages.warning(request, err_members)
            return redirect("subscriptions:plans")
        role = request.POST.get("role", default_role)
        if institute_type and institute_type != "Institution":
            role = "general"
        FormClass = _get_role_form(role)
        form      = FormClass(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            member = form.save_with_create()
            send_member_confirmation_email(member)
            portal_created = False
            try:
                from portal.services import provision_portal_account
                library = getattr(request.user, "library", None)
                _, _, portal_created = provision_portal_account(
                    member, library=library, send_email=True, request=request
                )
            except Exception:
                pass
            if portal_created and member.user:
                label_map = {
                    "teacher": "Teacher ID (Portal Login ID)",
                    "student": "Student ID (Portal Login ID)",
                    "general": "Member ID (Portal Login ID)",
                }
                id_label = label_map.get(member.role, "Portal Login ID")
                messages.success(
                    request,
                    f"Member {member.full_name} added! {id_label}: {member.user.username} (emailed to {member.email}).",
                )
            else:
                messages.success(request, f"Member {member.full_name} added successfully!")
            return redirect("members:member_detail", pk=member.pk)
        messages.error(request, "Please correct the errors below.")
    else:
        form = _get_role_form(default_role)(user=request.user)

    context = {
        **_owner_ctx(request),
        "form":           form,
        "institute_type": institute_type,
    }
    return render(request, "members/member_add.html", context)


@_library_admin_required
def member_edit(request, pk):
    member         = get_object_or_404(Member, pk=pk, owner=request.user)
    institute_type = _get_institute_type(request.user)

    if request.method == "POST":
        role      = request.POST.get("role", member.role)
        if institute_type and institute_type != "Institution":
            role = "general"
        FormClass = _get_role_form(role)
        form      = FormClass(request.POST, request.FILES, instance=member, user=request.user)
        if form.is_valid():
            member = form.save_with_create()
            try:
                from portal.services import (
                    provision_portal_account,
                    sync_member_portal_status,
                    sync_member_portal_username,
                )
                sync_member_portal_status(member)
                sync_member_portal_username(member)
                if member.status == "active" and member.user is None:
                    provision_portal_account(
                        member, library=getattr(request.user, "library", None), send_email=True, request=request
                    )
            except Exception:
                pass
            messages.success(request, f"Member {member.full_name} updated successfully!")
            return redirect("members:member_detail", pk=member.pk)
        for err in form.non_field_errors():
            messages.error(request, err)
        messages.error(request, "Please correct the errors below.")
    else:
        form = _get_role_form(member.role)(instance=member, user=request.user)

    context = {
        **_owner_ctx(request),
        "form":             form,
        "member":           member,
        "institute_type":   institute_type,
        "blocking_reasons": _build_blocking_reasons(member, request.user),
    }
    return render(request, "members/member_edit.html", context)


@_library_admin_required
def member_send_portal_credentials(request, pk):
    """Admin action: create or reset portal login credentials and email them to the member."""
    if request.method != "POST":
        return redirect("members:member_detail", pk=pk)

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    library = getattr(request.user, "library", None)
    try:
        from subscriptions.features import role_has_portal_access
        from portal.services import provision_portal_account
    except ImportError:
        messages.error(request, "Portal service is unavailable.")
        return redirect("members:member_detail", pk=pk)

    if not role_has_portal_access(library, member.role):
        messages.error(
            request,
            "Portal access for this member role is not enabled on your current subscription plan or library type.",
        )
        return redirect("members:member_detail", pk=pk)

    if member.status != "active":
        messages.error(request, "Portal credentials can only be issued to active members.")
        return redirect("members:member_detail", pk=pk)

    user, _, sent = provision_portal_account(
        member, library=library, force_reset=True, send_email=True, request=request
    )
    if user and sent:
        messages.success(
            request,
            f"Portal login credentials for {user.username} have been generated and emailed to {member.email}.",
        )
    else:
        messages.error(request, "Could not generate portal credentials. Check member email and plan access.")
    return redirect("members:member_detail", pk=pk)


@_library_admin_required
def member_delete(request, pk):
    """
    General Members are closed after clearance checks; their Member record,
    transaction history and portal login are retained.

    Student and Teacher deletion keeps the existing behavior.
    """
    if request.method != "POST":
        return redirect("members:member_detail", pk=pk)

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    name = member.full_name
    json_resp = _wants_json(request)

    if member.role == "general":
        if member.status not in ("active", "membership_closed"):
            msg = (
                f"Cannot close membership while the member status is "
                f"'{member.get_status_display()}'."
            )
            if json_resp:
                return JsonResponse({"success": False, "message": msg}, status=400)
            messages.error(request, msg)
            return redirect("members:member_detail", pk=pk)

        if member.status == "membership_closed":
            try:
                from portal.services import sync_member_portal_status
                sync_member_portal_status(member)
            except Exception:
                pass

            msg = (
                f"Membership for {name} is already closed. "
                "The existing portal login remains available for renewal."
            )
            if json_resp:
                return JsonResponse({
                    "success": True,
                    "message": msg,
                    "redirect_url": reverse("members:members_list"),
                })
            messages.info(request, msg)
            return redirect("members:members_list")

        # Use the same authoritative clearance blocker helper as
        # the Library Clearance Certificate workflow.
        blocking = _build_blocking_reasons(member, request.user)

        if blocking["has_blocking"]:
            reasons = []
            if blocking["active_loans"]:
                reasons.append(
                    f'{blocking["active_loans"]} active/unreturned or overdue book(s)'
                )
            if blocking["lost_items"]:
                reasons.append(
                    f'{blocking["lost_items"]} unresolved lost item(s)'
                )
            if blocking["unpaid_fine"] > 0:
                reasons.append(
                    f'₹{blocking["unpaid_fine"]:.2f} unpaid fine(s)'
                )

            msg = (
                "Membership cannot be closed. Clear all outstanding obligations first: "
                + "; ".join(reasons)
                + "."
            )
            if json_resp:
                return JsonResponse({
                    "success": False,
                    "message": msg,
                    "blocking": blocking,
                }, status=400)
            messages.error(request, msg)
            return redirect("members:member_detail", pk=pk)

        now = timezone.now()
        member.status = "membership_closed"

        if member.clearance_status != "cleared":
            member.clearance_status = "cleared"
            member.clearance_date = now
            member.cleared_by = request.user

        member.save()

        try:
            _resolve_clearance_requests(member, request.user)
        except Exception:
            pass

        try:
            from portal.services import sync_member_portal_status
            sync_member_portal_status(member)
        except Exception:
            pass

        msg = (
            f"Membership closed successfully for {name}. "
            "Member ID, transaction history and portal login have been retained. "
            "The member can sign in to request renewal."
        )

        if json_resp:
            return JsonResponse({
                "success": True,
                "message": msg,
                "redirect_url": reverse("members:members_list"),
                "new_status": member.status,
                "portal_login_retained": True,
            })

        messages.success(request, msg)
        return redirect("members:members_list")

    # Existing hard-delete behavior for non-General Members.
    portal_user = member.user

    try:
        member.delete()
        if portal_user and not portal_user.is_superuser and not portal_user.is_staff:
            from accounts.models import Library as _Library
            if not _Library.objects.filter(user=portal_user).exists():
                try:
                    portal_user.delete()
                except Exception:
                    portal_user.is_active = False
                    portal_user.save(update_fields=["is_active"])
    except Exception as exc:
        if json_resp:
            return JsonResponse(
                {"success": False, "message": f"Could not delete member: {exc}"},
                status=500,
            )
        messages.error(request, f"Could not delete member: {exc}")
        return redirect("members:member_detail", pk=pk)

    msg = f"Member {name} deleted successfully!"

    if json_resp:
        return JsonResponse({
            "success": True,
            "message": msg,
            "redirect_url": reverse("members:members_list"),
        })

    messages.success(request, msg)
    return redirect("members:members_list")


@_library_admin_required
def member_photo(request, pk):
    """
    Serve a member photo stored as BinaryField (LONGBLOB in MySQL).
    Must cast memoryview to bytes and check length — not truthiness.

    Cache strategy:
    • ETag is built from member.updated_at so the browser revalidates
      automatically after any edit (including a photo change).
    • max-age=0 + must-revalidate means the browser always checks the
      ETag before using its cached copy — no stale photo after an edit.
    """
    member = get_object_or_404(Member, pk=pk, owner=request.user)

    raw = member.photo
    if raw is None:
        return HttpResponse(status=404)

    photo_bytes = bytes(raw)
    if not photo_bytes:
        return HttpResponse(status=404)

    # Build a strong ETag from the member's last-update timestamp
    etag = f'"{pk}-{int(member.updated_at.timestamp())}"'

    # Respond 304 Not Modified if the browser's cached copy is still fresh
    if request.META.get("HTTP_IF_NONE_MATCH") == etag:
        return HttpResponse(status=304)

    mime = (member.photo_mime_type or "image/jpeg").strip() or "image/jpeg"
    response = HttpResponse(photo_bytes, content_type=mime)
    response["ETag"] = etag
    response["Cache-Control"] = "private, max-age=0, must-revalidate"
    response["X-Content-Type-Options"] = "nosniff"
    return response


# ──────────────────────────────────────────────────────────────────────────────
# Member actions
# ──────────────────────────────────────────────────────────────────────────────

@_library_admin_required
def member_reactivate(request, pk):
    """
    Reactivate an inactive member.

    • AJAX POST → JSON { success, message }
    • Regular POST → redirect + Django message
    """
    if request.method != "POST":
        if _wants_json(request):
            return JsonResponse({"success": False, "message": "Method not allowed."}, status=405)
        return redirect("members:members_inactive")

    member = get_object_or_404(Member, pk=pk, owner=request.user)

    if member.role == "general" and member.status == "membership_closed":
        msg = "This membership is closed. Use membership renewal to activate it again."
        if _wants_json(request):
            return JsonResponse({"success": False, "message": msg}, status=400)
        messages.error(request, msg)
        return redirect("members:member_detail", pk=pk)

    member.status          = "active"
    member.inactive_since  = None
    member.inactive_reason = None
    member.save()
    try:
        from portal.services import sync_member_portal_status
        sync_member_portal_status(member)
    except Exception:
        pass

    msg = f"Member {member.full_name} reactivated successfully!"

    if _wants_json(request):
        from django.urls import reverse as _reverse
        return JsonResponse({
            "success":      True,
            "message":      msg,
            "redirect_url": _reverse("members:member_detail", kwargs={"pk": pk}),
        })

    messages.success(request, msg)
    return redirect("members:member_detail", pk=pk)


@_library_admin_required
def teacher_add_leave(request, pk):
    """
    Add/extend leave days for a Teacher currently marked Inactive (On Leave).
    """
    from django.urls import reverse as _reverse
    from core.security import is_safe_redirect_url

    if request.method != "POST":
        if _wants_json(request):
            return JsonResponse({"success": False, "message": "Method not allowed."}, status=405)
        return redirect("members:teachers_inactive_retired")

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    fallback = _reverse("members:teachers_inactive_retired")
    candidate = request.POST.get("next") or request.META.get("HTTP_REFERER") or fallback
    next_url = candidate if is_safe_redirect_url(request, candidate) else fallback

    if member.role != "teacher" or member.status != "inactive" or member.inactive_reason_type != Member.INACTIVE_REASON_ON_LEAVE:
        msg = "Leave days can only be added for an Inactive teacher currently on leave."
        if _wants_json(request):
            return JsonResponse({"success": False, "message": msg}, status=400)
        messages.error(request, msg)
        return redirect(next_url)

    raw_days = request.POST.get("additional_days")
    if raw_days is None and request.body:
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
            raw_days = body.get("additional_days")
        except (ValueError, UnicodeDecodeError):
            raw_days = None

    try:
        additional_days = int(raw_days)
    except (TypeError, ValueError):
        additional_days = 0

    if additional_days < 1:
        msg = "Please enter a valid number of additional leave days (minimum 1)."
        if _wants_json(request):
            return JsonResponse({"success": False, "message": msg}, status=400)
        messages.error(request, msg)
        return redirect(next_url)

    member.leave_days = (member.leave_days or 0) + additional_days
    member.save()

    msg = f"Added {additional_days} day(s) of leave for {member.full_name}. Total leave: {member.leave_days} days."
    if _wants_json(request):
        return JsonResponse({
            "success": True,
            "message": msg,
            "leave_days": member.leave_days,
            "leave_end_date": member.leave_end_date.strftime("%d %b %Y") if member.leave_end_date else None,
        })

    messages.success(request, msg)
    return redirect(next_url)


def _resolve_clearance_requests(member, owner) -> None:
    """Mark any pending portal ClearanceRequests for *member* approved & notify."""
    try:
        from portal.models import ClearanceRequest, PortalNotification
        from portal.services import create_portal_notification

        library = getattr(owner, "library", None)
        if library is None:
            return
        pending_qs = ClearanceRequest.objects.filter(
            library=library, member=member, status=ClearanceRequest.STATUS_PENDING
        )
        if pending_qs.exists():
            pending_qs.update(
                status=ClearanceRequest.STATUS_APPROVED,
                resolved_at=timezone.now(),
            )
        create_portal_notification(
            library=library,
            member=member,
            title="Library Clearance Certificate Issued",
            message="All library obligations are cleared. Your Library Clearance Certificate is ready for download.",
            notif_type=PortalNotification.TYPE_GENERAL,
            link_url="/portal/clearance/",
        )
    except Exception:
        pass


@_library_admin_required
def member_mark_cleared(request, pk):
    """
    Mark a member as cleared.
    • HTML form POST  → redirect + Django message
    • AJAX fetch with Accept: application/json → JSON { success, message }
    """
    if request.method != "POST":
        return redirect("members:pending_clearance")

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    pending_books, pending_fines, lost_items = _pending_counts(member, request.user)
    json_resp = _wants_json(request)

    from decimal import Decimal as _D
    if pending_books == 0 and _D(str(pending_fines or 0)) == _D("0.00") and lost_items == 0:
        member.clearance_status = "cleared"
        member.clearance_date   = timezone.now()
        member.cleared_by       = request.user

        if member.role == "general":
            member.status = "membership_closed"

        member.save()
        _resolve_clearance_requests(member, request.user)

        if member.role == "general":
            try:
                from portal.services import sync_member_portal_status
                sync_member_portal_status(member)
            except Exception:
                pass
            msg = f"{member.full_name} has been cleared and their membership has been closed."
        else:
            msg = f"{member.full_name} has been marked as cleared."
        if json_resp:
            return JsonResponse({"success": True, "message": msg})
        messages.success(request, msg)
        return redirect("members:member_detail", pk=pk)
    else:
        msg = (
            f"Cannot clear {member.full_name}. "
            f"Pending: {pending_books} book(s), {lost_items} lost item(s), ₹{_D(str(pending_fines or 0)):.2f} in fines."
        )
        if json_resp:
            return JsonResponse({"success": False, "message": msg}, status=400)
        messages.error(request, msg)
        return redirect("members:member_detail", pk=pk)


@_library_admin_required
def send_reminder(request, pk):
    """Send an actual overdue/fine email reminder — POST only, returns JSON { success, message }."""
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Method not allowed."}, status=405)

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    pending_books, pending_fines, lost_items = _pending_counts(member, request.user)

    if not member.email:
        return JsonResponse(
            {"success": False, "message": f"{member.full_name} does not have an email address on file."},
            status=400,
        )

    library = getattr(request.user, "library", None)
    sent = False
    try:
        from core import email_service
        from transactions.models import Transaction as TxnModel
        from finance.models import Fine as FineModel

        overdue_txns = (
            list(
                TxnModel.objects.for_library(library)
                .filter(member=member, status=TxnModel.STATUS_OVERDUE)
                .select_related("book")
            )
            if library is not None else []
        )
        unpaid_fines = (
            list(
                FineModel.objects.for_library(library)
                .filter(transaction__member=member, status=FineModel.STATUS_UNPAID)
                .select_related("transaction", "transaction__book")
            )
            if library is not None else []
        )
        lib_name = library.library_name if library else "Dooars Granthika"
        if overdue_txns:
            sent = bool(email_service.send_overdue_reminder_email(member, overdue_txns))
        elif unpaid_fines:
            sent = bool(email_service.send_fine_daily_reminder(member, unpaid_fines, library_name=lib_name))
        else:
            return JsonResponse({
                "success": True,
                "message": f"{member.full_name} has no overdue books or unpaid fines to remind about.",
            })
    except Exception:
        sent = False

    if not sent:
        return JsonResponse(
            {"success": False, "message": f"Failed to queue reminder email to {member.email}."},
            status=500,
        )

    parts = []
    if pending_books:
        parts.append(f"{pending_books} unreturned book(s)")
    if float(pending_fines) > 0:
        parts.append(f"₹{float(pending_fines):.2f} in unpaid fines")
    if lost_items:
        parts.append(f"{lost_items} lost item(s)")

    detail = "; ".join(parts) if parts else "outstanding dues"
    return JsonResponse({
        "success": True,
        "message": f"Reminder email sent to {member.full_name} ({detail}).",
    })


# ──────────────────────────────────────────────────────────────────────────────
# Clearance views
# ──────────────────────────────────────────────────────────────────────────────

@_library_admin_required
def clearance_check(request):
    """
    GET  → render the search page.
    POST → return JSON consumed by clearance_check.js.
    """
    if request.method == "POST":
        query = (request.POST.get("member_id") or "").strip()
        if not query:
            return JsonResponse({"success": False, "message": "Please enter a Member ID or phone number."}, status=400)
        try:
            member = (
                Member.objects.filter(owner=request.user)
                .filter(Q(member_id__iexact=query) | Q(phone=query))
                .select_related("department")
                .first()
            )
            if not member:
                return JsonResponse({"success": False, "message": "Member not found."})

            pending_books, pending_fines, lost_items = _pending_counts(member, request.user)
            is_cleared = (pending_books == 0 and float(pending_fines) == 0 and lost_items == 0)

            payload = {
                "pk":               member.pk,
                "member_id":        member.member_id,
                "full_name":        member.full_name,
                "email":            member.email or "",
                "phone":            member.phone or "",
                "department":       member.department.name if member.department else None,
                "role":             member.get_role_display(),
                "role_code":        member.role,
                "status":           member.status,
                "clearance_status": member.clearance_status,
                "pending_books":    pending_books,
                "lost_items":       lost_items,
                "pending_fines":    float(pending_fines),
                "is_cleared":       is_cleared,
                "clearance_date":   (
                    member.clearance_date.strftime("%d %b %Y")
                    if member.clearance_date else None
                ),
            }
            return JsonResponse({"success": True, "data": payload})

        except Exception:
            import logging
            logging.getLogger(__name__).exception("clearance_check failed")
            return JsonResponse({"success": False, "message": "Could not complete clearance check. Please try again."}, status=500)

    # GET — pass departments context so the page renders cleanly
    return render(request, "members/clearance_check.html", _owner_ctx(request))


@_library_admin_required
def cleared_members(request):
    """Members whose clearance_status == 'cleared'."""
    members = Member.objects.filter(
        owner=request.user, clearance_status="cleared"
    ).select_related("department", "cleared_by").order_by("-clearance_date")

    if _safe_int(request.GET.get("department")) is not None:
        members = members.filter(department_id=_safe_int(request.GET["department"]))

    now = timezone.now()
    date_filter = request.GET.get("clearance_date")
    if date_filter == "today":
        members = members.filter(clearance_date__date=now.date())
    elif date_filter == "week":
        members = members.filter(clearance_date__gte=now - timedelta(days=7))
    elif date_filter == "month":
        members = members.filter(clearance_date__gte=now - timedelta(days=30))
    elif date_filter == "year":
        members = members.filter(clearance_date__gte=now - timedelta(days=365))

    if request.GET.get("member_type"):
        members = members.filter(status=request.GET["member_type"])

    total_count = members.count()
    page_obj    = _paginate(members, request)

    context = {
        **_owner_ctx(request),
        "members":      page_obj,
        "page_obj":     page_obj,
        "is_paginated": page_obj.has_other_pages(),
        "total_count":  total_count,
    }
    return render(request, "members/cleared_members.html", context)


@_library_admin_required
def pending_clearance(request):
    """Members with outstanding books or unpaid fines."""
    base_qs = Member.objects.filter(
        owner=request.user, clearance_status="pending"
    ).select_related("department")

    # Annotate pending data in Python to keep owner-scoping simple
    pending_members = []
    for member in base_qs:
        pending_books, pending_fines, lost_items = _pending_counts(member, request.user)

        if pending_books > 0 or float(pending_fines) > 0 or lost_items > 0:
            oldest = (
                Transaction.objects.filter(
                    member=member, owner=request.user,
                    status__in=["issued", "overdue"],
                ).order_by("issue_date").first()
            )
            member.pending_books   = pending_books
            member.total_fine      = pending_fines
            member.pending_damages = 0
            member.pending_lost    = lost_items
            member.days_pending    = (
                (timezone.now().date() - oldest.issue_date.date()).days
                if oldest else 0
            )
            pending_members.append(member)

    # Post-annotation filters
    if request.GET.get("department"):
        try:
            did = int(request.GET["department"])
            pending_members = [m for m in pending_members if m.department_id == did]
        except (ValueError, TypeError):
            pass

    issue_type = request.GET.get("issue_type")
    if issue_type == "books":
        pending_members = [m for m in pending_members if m.pending_books > 0]
    elif issue_type == "fines":
        pending_members = [m for m in pending_members if float(m.total_fine) > 0]
    elif issue_type == "damages":
        pending_members = [m for m in pending_members if m.pending_damages > 0]
    elif issue_type == "lost":
        pending_members = [m for m in pending_members if m.pending_lost > 0]

    priority = request.GET.get("priority")
    if priority == "high":
        pending_members = [m for m in pending_members if m.days_pending > 30]
    elif priority == "medium":
        pending_members = [m for m in pending_members if 15 < m.days_pending <= 30]
    elif priority == "low":
        pending_members = [m for m in pending_members if m.days_pending <= 15]

    stats = {
        "unreturned_books": sum(m.pending_books for m in pending_members),
        "total_fines":      round(sum(float(m.total_fine) for m in pending_members), 2),
        "overdue_books":    Transaction.objects.filter(
            owner=request.user, status="overdue"
        ).count(),
    }

    total_count = len(pending_members)
    page_obj    = _paginate(pending_members, request)

    clearance_requests = []
    try:
        from portal.models import ClearanceRequest
        lib = getattr(request.user, "library", None)
        if lib is not None:
            clearance_requests = list(
                ClearanceRequest.objects.filter(
                    library=lib, status=ClearanceRequest.STATUS_PENDING
                ).select_related("member", "member__department")[:25]
            )
    except Exception:
        pass

    context = {
        **_owner_ctx(request),
        "members":            page_obj,
        "page_obj":           page_obj,
        "is_paginated":       page_obj.has_other_pages(),
        "total_count":        total_count,
        "stats":              stats,
        "clearance_requests": clearance_requests,
    }
    return render(request, "members/pending_clearance.html", context)


@_library_admin_required
def clearance_certificate(request, pk):
    """Generate and download the official PDF clearance certificate."""
    import logging

    member = get_object_or_404(
        Member.objects.select_related("department", "cleared_by"),
        pk=pk,
        owner=request.user,
        clearance_status="cleared",
    )
    library = getattr(request.user, "library", None)

    try:
        from django.urls import reverse as _reverse
        from .clearance_certificate import (
            build_clearance_pdf,
            compute_clearance_signature,
        )

        sig = compute_clearance_signature(member)
        verify_url = request.build_absolute_uri(
            _reverse("members:verify_clearance", args=[member.pk, sig])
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
        return response

    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("members:member_detail", pk=pk)

    except Exception:
        logging.getLogger(__name__).exception(
            "Admin clearance PDF generation failed for member %s", member.pk
        )
        messages.error(
            request,
            "The PDF certificate could not be generated. Please check the server log.",
        )
        return redirect("members:member_detail", pk=pk)



def verify_clearance(request, pk, sig):
    """Public QR verification endpoint for Library Clearance Certificates."""
    from .clearance_certificate import _cert_number, verify_clearance_signature

    member = Member.objects.select_related("department", "cleared_by", "owner__library").filter(pk=pk).first()
    is_valid = bool(member and verify_clearance_signature(member, sig))
    library = getattr(member.owner, "library", None) if member else None
    inst_name = getattr(library, "library_name", None) or "Library"
    cert_no = _cert_number(member.member_id, inst_name, member.role) if is_valid else ""
    cleared_by_name = (
        (member.cleared_by.get_full_name() or member.cleared_by.username)
        if (is_valid and member.cleared_by)
        else "System"
    )
    return render(request, "members/verify_clearance.html", {
        "is_valid": is_valid,
        "member": member,
        "institution_name": inst_name,
        "cert_no": cert_no,
        "cleared_by_name": cleared_by_name,
    })


@_library_admin_required
def issue_clearance(request, pk):
    """
    Issue final library clearance for a cleared member.

    Blocking conditions — clearance is REFUSED if ANY of the following exist:
      • Active Transaction (status=issued / overdue) in the transactions app
      • Lost Transaction (status=lost) with no resolved MissingBook
      • Unpaid Fine in the Fine ledger (overdue / damage / lost-book penalty)

    Two-step AJAX flow (Accept: application/json):
      Step 1  POST { confirm: false }
              → Runs full blocking check.  Returns JSON { success, ready, message }
                or { success: false, message, blocking } on failure.
      Step 2  POST { confirm: true }
              → Commits: clearance_status=cleared, status=passout, saves member.
                Returns { success, certificate_url } so JS opens the PDF.
    """
    member = get_object_or_404(Member, pk=pk, owner=request.user)

    # Open the member-specific clearance check from the admin notification.
    if request.method == "GET":
        from django.urls import reverse as _reverse
        from urllib.parse import urlencode
        target_url = _reverse("members:clearance_check")
        query_string = urlencode({"member_id": member.member_id})
        return redirect(f"{target_url}?{query_string}")

    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Method not allowed."}, status=405)

    # Parse body — support JSON body and form POST
    confirm = False
    target_status = ""
    try:
        body    = json.loads(request.body or "{}")
        confirm = bool(body.get("confirm", False))
        target_status = (body.get("target_status") or "").strip().lower()
    except (json.JSONDecodeError, ValueError):
        confirm = request.POST.get("confirm") == "true"
        target_status = (request.POST.get("target_status") or "").strip().lower()

    # ── Full blocking check using the transactions app ────────────────────────
    blocking = _build_blocking_reasons(member, request.user)

    if blocking["has_blocking"]:
        lines = []
        if blocking["active_loans"]:
            lines.append(
                f"{blocking['active_loans']} unreturned/overdue book(s) must be returned first."
            )
        if blocking["lost_items"]:
            lines.append(
                f"{blocking['lost_items']} lost item(s) — penalty must be resolved."
            )
        if blocking["unpaid_fine"] > 0:
            lines.append(
                f"₹{blocking['unpaid_fine']:.2f} in unpaid fines must be cleared."
            )

        return JsonResponse({
                "success": False,
                "message": "Cannot issue clearance. Outstanding obligations:\n• " 
                        + "\n• ".join(lines),
                "blocking": blocking,
            }, status=400)

    # All clear
    if not confirm:
        # Step 1: preflight only — no DB write
        if member.role == "teacher":
            preflight_msg = (
                f"{member.full_name} has no pending books, fines, or lost-item obligations. "
                "Select the target status and confirm to issue the library clearance certificate."
            )
        elif member.role == "general":
            preflight_msg = (
                f"{member.full_name} has no pending books, fines, or lost-item obligations. "
                "Confirm to issue the Library Clearance Certificate and close their membership."
            )
        else:
            preflight_msg = (
                f"{member.full_name} has no pending books, fines, or lost-item obligations. "
                "Confirm to issue the certificate and move them to Passout."
            )
        return JsonResponse({
            "success":        True,
            "ready":          True,
            "message":        preflight_msg,
            "current_status": member.status,
            "role_code":      member.role,
        })

    # Step 2: commit
    now = timezone.now()
    if member.clearance_status != "cleared":
        member.clearance_status = "cleared"
        member.clearance_date   = now
        member.cleared_by       = request.user

    if member.role == "teacher":
        if target_status == "transferred":
            member.status = "inactive"
            member.inactive_reason_type = Member.INACTIVE_REASON_TRANSFERRED
            member.inactive_reason = "Transferred"
            action_note = "marked Inactive (Transferred)"
        elif target_status == "retired":
            member.status = "retired"
            action_note = "marked Retired"
        else:
            action_note = "granted Library Clearance"
    elif member.role == "general":
        member.status = "membership_closed"
        action_note = "granted Library Clearance and closed the membership"
    else:
        member.status = "passout"
        action_note = "moved to Passout"

    member.save()
    _resolve_clearance_requests(member, request.user)
    try:
        from portal.services import sync_member_portal_status
        sync_member_portal_status(member)
    except Exception:
        pass

    from django.urls import reverse as _reverse
    cert_url = _reverse("members:clearance_certificate", kwargs={"pk": member.pk})

    return JsonResponse({
        "success":         True,
        "message":         f"Clearance issued. {member.full_name} has been {action_note}.",
        "certificate_url": cert_url,
        "member_id":       member.member_id,
        "full_name":       member.full_name,
        "new_status":      member.status,
    })


def _build_blocking_reasons(member, owner):
    """
    Query BOTH the transactions app (authoritative) AND the legacy
    members.Transaction model for any obligation that blocks clearance.

    Returns a dict:
      {
        has_blocking: bool,
        active_loans: int,   # issued + overdue books
        lost_items:   int,   # lost books not yet resolved
        unpaid_fine:  float, # total unpaid Fine amount (₹)
        source:       str,   # 'transactions_app' | 'legacy'
      }
    """
    from decimal import Decimal as _D

    library = None
    try:
        library = owner.library
    except Exception:
        pass

    if library is not None:
        from transactions.models import Transaction as TxnModel, MissingBook as MissingBookModel
        from finance.models import Fine as FineModel
        from django.db.models import (
            Exists as _Exists,
            OuterRef as _OuterRef,
            Q as _Q,
            Sum as _Sum,
        )

        active_loans = TxnModel.objects.for_library(library).filter(
            member=member,
            status__in=[TxnModel.STATUS_ISSUED, TxnModel.STATUS_OVERDUE],
        ).count()

        settled_lost_penalties = FineModel.objects.for_library(library).filter(
            transaction_id=_OuterRef("pk"),
            fine_type=FineModel.TYPE_LOST,
            status__in=(FineModel.STATUS_PAID, FineModel.STATUS_WAIVED),
        )

        lost_items = (
            TxnModel.objects.for_library(library)
            .filter(
                member=member,
                status=TxnModel.STATUS_LOST,
            )
            .annotate(
                lost_penalty_settled=_Exists(settled_lost_penalties)
            )
            .exclude(
                missing_record__status=MissingBookModel.STATUS_RECOVERED
            )
            .exclude(
                _Q(missing_record__penalty_paid=True)
                | _Q(lost_penalty_settled=True)
            )
            .count()
        )

        unpaid_fine = float(
            FineModel.objects.for_library(library).filter(
                transaction__member=member,
                status=FineModel.STATUS_UNPAID,
            ).aggregate(total=_Sum("amount"))["total"]
            or _D("0.00")
        )

        return {
            "has_blocking": active_loans > 0 or lost_items > 0 or unpaid_fine > 0,
            "active_loans":  active_loans,
            "lost_items":    lost_items,
            "unpaid_fine":   unpaid_fine,
            "source":        "transactions_app",
        }

    # Legacy fallback
    active_loans = Transaction.objects.filter(
        member=member, owner=owner, status__in=["issued", "overdue"]
    ).count()

    lost_items = Transaction.objects.filter(
        member=member,
        owner=owner,
        status="lost",
        fine_paid=False,
    ).count()

    unpaid_fine = float(
        Transaction.objects.filter(
            member=member, owner=owner, fine_paid=False
        ).aggregate(total=Sum("fine_amount"))["total"]
        or 0
    )

    return {
        "has_blocking": active_loans > 0 or lost_items > 0 or unpaid_fine > 0,
        "active_loans":  active_loans,
        "lost_items":    lost_items,
        "unpaid_fine":   unpaid_fine,
        "source":        "legacy",
    }


@_library_admin_required
def member_id_card(request, pk):
    """Download printable Digital Library ID Card PDF (with QR + Barcode) for a member."""
    from .id_card import build_member_card_verify_url, build_member_id_card_pdf

    member = get_object_or_404(
        Member.objects.select_related("department", "course"),
        pk=pk,
        owner=request.user,
    )
    library = getattr(request.user, "library", None)
    verify_url = build_member_card_verify_url(member, request=request)
    pdf_bytes, filename = build_member_id_card_pdf(member, library=library, verify_url=verify_url)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def verify_member_card(request, pk, sig):
    """
    Public QR verification endpoint for Digital Membership Cards.
    Both the library admin and the member can scan the QR code to verify
    membership status, validity, and view complete member information.
    """
    from .id_card import verify_member_card_signature

    member = (
        Member.objects.select_related("department", "course", "owner__library")
        .filter(pk=pk)
        .first()
    )
    is_valid_sig = bool(member and verify_member_card_signature(member, sig))
    library = getattr(member.owner, "library", None) if member else None

    photo_b64 = None
    if is_valid_sig and member.photo:
        try:
            raw = bytes(member.photo)
            mime = (member.photo_mime_type or "").lower()
            if raw and mime in ("image/jpeg", "image/png", "image/webp"):
                photo_b64 = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        except Exception:
            photo_b64 = None

    is_active_valid = bool(
        is_valid_sig
        and member.status == "active"
        and not member.is_membership_expired
    )

    return render(request, "members/verify_card.html", {
        "is_valid_sig": is_valid_sig,
        "is_active_valid": is_active_valid,
        "member": member,
        "library": library,
        "photo_b64": photo_b64,
    })


@_library_admin_required
@require_POST
def member_email_id_card(request, pk):
    """Send or re-send the printable Digital Membership Card PDF (with QR) to the member's email."""
    from core.email_service import send_membership_card_email
    from .id_card import build_member_card_verify_url, build_member_id_card_pdf

    member = get_object_or_404(Member, pk=pk, owner=request.user)
    library = getattr(request.user, "library", None)
    if not member.email:
        messages.error(request, "This member does not have an email address.")
        return redirect("members:member_detail", pk=pk)

    verify_url = build_member_card_verify_url(member, request=request)
    pdf_bytes, filename = build_member_id_card_pdf(member, library=library, verify_url=verify_url)
    portal_url = request.build_absolute_uri(reverse("accounts:signin"))
    ok = send_membership_card_email(member, library, pdf_bytes, filename, verify_url, portal_url=portal_url)
    if ok:
        messages.success(request, f"Digital Membership Card PDF emailed to {member.email}.")
    else:
        messages.error(request, f"Could not send Digital Membership Card email to {member.email}.")
    return redirect("members:member_detail", pk=pk)


@_library_admin_required
@require_POST
def member_renew_validity(request, pk):
    """Extend a member's membership validity term from today or current expiry date."""
    member = get_object_or_404(Member, pk=pk, owner=request.user)
    library = getattr(request.user, "library", None)
    cfg = getattr(library, "member_settings", None)
    default_days = max(1, int(getattr(cfg, "membership_validity_days", 365) or 365))
    try:
        days = int(request.POST.get("days") or default_days)
        days = max(1, min(3650, days))
    except (TypeError, ValueError):
        days = default_days

    today = timezone.localdate()
    base = max(today, member.membership_expires_at) if member.membership_expires_at else today
    if not member.membership_valid_from:
        member.membership_valid_from = today
    member.membership_expires_at = base + timedelta(days=days)
    member.status = "active"
    member.save(update_fields=["membership_valid_from", "membership_expires_at", "status", "updated_at"])
    messages.success(
        request,
        f"Membership renewed for {member.full_name} — valid until {member.membership_expires_at.strftime('%d %b %Y')}.",
    )
    return redirect("members:member_detail", pk=pk)


@_library_admin_required
def member_registrations_list(request):
    """Admin review queue for non-academic member self-registration applications."""
    library = getattr(request.user, "library", None)
    if library is None or library.is_academic_institution:
        messages.info(request, "Member self-registration approvals are only applicable to non-academic libraries.")
        return redirect("members:members_list")

    status_filter = (request.GET.get("status") or "").strip()
    qs = MemberRegistrationRequest.objects.filter(
        library=library
    ).select_related("member", "reviewed_by")

    renewal_qs = MemberRenewalRequest.objects.filter(
        library=library
    ).select_related("member", "reviewed_by")

    if status_filter in dict(MemberRegistrationRequest.STATUS_CHOICES):
        qs = qs.filter(status=status_filter)

    if status_filter in dict(MemberRenewalRequest.STATUS_CHOICES):
        renewal_qs = renewal_qs.filter(status=status_filter)

    counts = {
        "pending_approval": MemberRegistrationRequest.objects.filter(
            library=library, status=MemberRegistrationRequest.STATUS_PENDING_APPROVAL
        ).count(),
        "pending_payment": MemberRegistrationRequest.objects.filter(
            library=library, status=MemberRegistrationRequest.STATUS_PENDING_PAYMENT
        ).count(),
        "approved": MemberRegistrationRequest.objects.filter(
            library=library, status=MemberRegistrationRequest.STATUS_APPROVED
        ).count(),
        "rejected": MemberRegistrationRequest.objects.filter(
            library=library, status=MemberRegistrationRequest.STATUS_REJECTED
        ).count(),
    }

    renewal_counts = {
        "pending_approval": MemberRenewalRequest.objects.filter(
            library=library,
            status=MemberRenewalRequest.STATUS_PENDING_APPROVAL,
        ).count(),
        "pending_payment": MemberRenewalRequest.objects.filter(
            library=library,
            status=MemberRenewalRequest.STATUS_PENDING_PAYMENT,
        ).count(),
        "approved": MemberRenewalRequest.objects.filter(
            library=library,
            status=MemberRenewalRequest.STATUS_APPROVED,
        ).count(),
        "rejected": MemberRenewalRequest.objects.filter(
            library=library,
            status=MemberRenewalRequest.STATUS_REJECTED,
        ).count(),
    }

    return render(request, "members/registrations_list.html", {
        "library": library,
        "registrations": qs,
        "renewal_requests": renewal_qs,
        "renewal_counts": renewal_counts,
        "status_filter": status_filter,
        "counts": counts,
    })


@_library_admin_required
@require_POST
def member_registration_approve(request, pk):
    """Approve a registration or retry one independent email delivery."""
    import logging
    from .registration_service import approve_registration_request

    logger = logging.getLogger(__name__)
    library = getattr(request.user, "library", None)

    reg_req = get_object_or_404(
        MemberRegistrationRequest,
        pk=pk,
        library=library,
    )

    delivery = (request.POST.get("delivery") or "").strip().lower()
    if delivery not in ("", "credentials", "card"):
        messages.error(request, "Invalid email retry action.")
        return redirect("members:member_registrations")

    is_retry = bool(delivery)

    if reg_req.status == MemberRegistrationRequest.STATUS_REJECTED:
        messages.error(request, "Rejected applications cannot be approved.")
        return redirect("members:member_registrations")

    if is_retry and (
        reg_req.status != MemberRegistrationRequest.STATUS_APPROVED
        or reg_req.member_id is None
    ):
        messages.error(
            request,
            "Approve this registration before retrying an email.",
        )
        return redirect("members:member_registrations")

    if not is_retry and reg_req.status != MemberRegistrationRequest.STATUS_APPROVED:
        if (
            reg_req.fee_amount > 0
            and reg_req.payment_status not in (
                MemberRegistrationRequest.PAY_PAID,
                MemberRegistrationRequest.PAY_SUBMITTED,
                MemberRegistrationRequest.PAY_NOT_REQUIRED,
            )
        ):
            messages.error(
                request,
                "Membership fee payment must be completed or submitted before approval.",
            )
            return redirect("members:member_registrations")

    try:
        member = approve_registration_request(
            reg_req,
            approved_by=request.user,
            request=request,
            delivery=delivery or None,
        )
        reg_req.refresh_from_db()

    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("members:member_registrations")

    except Exception:
        logger.exception(
            "Registration approval failed for request %s",
            reg_req.pk,
        )
        messages.error(
            request,
            "Approval could not be completed. Please check the server log.",
        )
        return redirect("members:member_registrations")

    if delivery == "credentials":
        if reg_req.credentials_email_sent:
            messages.success(
                request,
                "Login Confirmation email was accepted by the email backend.",
            )
        else:
            messages.warning(
                request,
                "Login Confirmation email failed: "
                + (reg_req.credentials_email_error or "Unknown email error"),
            )

    elif delivery == "card":
        if reg_req.membership_card_email_sent:
            messages.success(
                request,
                "A5 Membership Card PDF email was accepted by the email backend.",
            )
        else:
            messages.warning(
                request,
                "A5 Membership Card email failed: "
                + (reg_req.membership_card_email_error or "Unknown email error"),
            )

    else:
        if reg_req.credentials_email_sent:
            messages.success(
                request,
                f"Login Confirmation email accepted for {member.email}.",
            )
        else:
            messages.warning(
                request,
                "Login Confirmation email is pending/failed: "
                + (reg_req.credentials_email_error or "Unknown email error"),
            )

        if reg_req.membership_card_email_sent:
            messages.success(
                request,
                f"A5 Membership Card PDF email accepted for {member.email}.",
            )
        else:
            messages.warning(
                request,
                "A5 Membership Card email is pending/failed: "
                + (reg_req.membership_card_email_error or "Unknown email error"),
            )

        messages.info(
            request,
            f"Membership approved. Member ID: {member.member_id}.",
        )

    if is_retry:
        return redirect("members:member_registrations")

    return redirect("members:member_detail", pk=member.pk)


@_library_admin_required
@require_POST
def member_registration_reject(request, pk):
    """Reject a self-registration application."""
    library = getattr(request.user, "library", None)
    reg_req = get_object_or_404(MemberRegistrationRequest, pk=pk, library=library)
    if reg_req.status == MemberRegistrationRequest.STATUS_APPROVED:
        messages.warning(request, "This application has already been approved.")
        return redirect("members:member_registrations")

    reg_req.status = MemberRegistrationRequest.STATUS_REJECTED
    reg_req.rejection_reason = (request.POST.get("reason") or "Application declined by administrator.").strip()[:500]
    reg_req.reviewed_by = request.user
    reg_req.reviewed_at = timezone.now()
    reg_req.save(update_fields=["status", "rejection_reason", "reviewed_by", "reviewed_at", "updated_at"])
    messages.info(request, f"Registration {reg_req.request_code} marked as rejected.")
    return redirect("members:member_registrations")




@_library_admin_required
@require_POST
def member_renewal_verify_payment(request, pk):
    """Verify a submitted manual renewal payment before approval."""
    library = getattr(request.user, "library", None)
    renewal = get_object_or_404(
        MemberRenewalRequest,
        pk=pk,
        library=library,
    )

    if renewal.status != MemberRenewalRequest.STATUS_PENDING_APPROVAL:
        messages.error(request, "Only renewals pending approval can have payment verified.")
        return redirect("members:member_registrations")

    if renewal.fee_amount <= 0:
        messages.error(request, "This renewal does not require payment verification.")
        return redirect("members:member_registrations")

    if renewal.payment_status == MemberRenewalRequest.PAY_PAID:
        messages.info(request, "Payment is already verified.")
        return redirect("members:member_registrations")

    if renewal.payment_status != MemberRenewalRequest.PAY_SUBMITTED:
        messages.error(request, "No submitted payment is available for verification.")
        return redirect("members:member_registrations")

    if not (renewal.payment_reference or renewal.gateway_payment_id):
        messages.error(request, "Payment reference or gateway payment ID is missing.")
        return redirect("members:member_registrations")

    renewal.payment_status = MemberRenewalRequest.PAY_PAID
    renewal.paid_at = timezone.now()
    renewal.receipt_number = (
        renewal.receipt_number or f"RCP-{renewal.request_code}"
    )
    renewal.save(update_fields=[
        "payment_status",
        "paid_at",
        "receipt_number",
        "updated_at",
    ])

    messages.success(
        request,
        f"Payment verified for {renewal.request_code}. "
        "Membership approval is still pending.",
    )
    return redirect("members:member_registrations")


@_library_admin_required
@require_POST
def member_renewal_approve(request, pk):
    """Approve a renewal only after required payment has been verified."""
    import logging
    from .renewal_service import (
        approve_membership_renewal,
        deliver_renewal_membership_card,
    )

    logger = logging.getLogger(__name__)
    library = getattr(request.user, "library", None)
    renewal = get_object_or_404(
        MemberRenewalRequest,
        pk=pk,
        library=library,
    )

    if renewal.status == MemberRenewalRequest.STATUS_APPROVED:
        messages.info(request, "This membership renewal is already approved.")
        return redirect("members:member_registrations")

    try:
        member = approve_membership_renewal(
            renewal,
            approved_by=request.user,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("members:member_registrations")
    except Exception:
        logger.exception("Membership renewal approval failed: %s", renewal.pk)
        messages.error(
            request,
            "Renewal approval failed. Check the server log for details.",
        )
        return redirect("members:member_registrations")

    renewal.refresh_from_db()

    card_sent = deliver_renewal_membership_card(
        renewal,
        request=request,
    )
    renewal.refresh_from_db()

    messages.success(
        request,
        f"Membership renewed for {member.full_name}. "
        f"Member ID retained: {member.member_id}.",
    )

    if card_sent:
        messages.success(request, "Updated membership card email was sent.")
    else:
        messages.warning(
            request,
            "Membership is active, but card email failed. "
            "Use Retry Card Email in the renewal queue. "
            + (renewal.membership_card_email_error or ""),
        )

    return redirect("members:member_registrations")


@_library_admin_required
@require_POST
def member_renewal_reject(request, pk):
    """Reject a renewal request without deleting the existing member."""
    library = getattr(request.user, "library", None)
    renewal = get_object_or_404(
        MemberRenewalRequest,
        pk=pk,
        library=library,
    )

    if renewal.status == MemberRenewalRequest.STATUS_APPROVED:
        messages.warning(request, "An approved renewal cannot be rejected.")
        return redirect("members:member_registrations")

    if renewal.status == MemberRenewalRequest.STATUS_REJECTED:
        messages.info(request, "This renewal request is already rejected.")
        return redirect("members:member_registrations")

    was_paid = renewal.payment_status == MemberRenewalRequest.PAY_PAID

    renewal.status = MemberRenewalRequest.STATUS_REJECTED
    renewal.rejection_reason = (
        request.POST.get("reason")
        or "Membership renewal declined by administrator."
    ).strip()[:500]
    renewal.reviewed_by = request.user
    renewal.reviewed_at = timezone.now()
    renewal.save(update_fields=[
        "status",
        "rejection_reason",
        "reviewed_by",
        "reviewed_at",
        "updated_at",
    ])

    if was_paid:
        messages.warning(
            request,
            f"{renewal.request_code} rejected. Payment was already marked paid; "
            "handle any refund separately.",
        )
    else:
        messages.info(request, f"Renewal {renewal.request_code} rejected.")

    return redirect("members:member_registrations")


@_library_admin_required
@require_POST
def member_renewal_card_retry(request, pk):
    """Retry delivery of an updated membership card after approval."""
    import logging
    from .renewal_service import deliver_renewal_membership_card

    logger = logging.getLogger(__name__)
    library = getattr(request.user, "library", None)
    renewal = get_object_or_404(
        MemberRenewalRequest,
        pk=pk,
        library=library,
    )

    try:
        sent = deliver_renewal_membership_card(
            renewal,
            request=request,
        )
        renewal.refresh_from_db()

        if sent:
            messages.success(request, "Updated membership card email sent.")
        else:
            messages.warning(
                request,
                "Card email could not be sent: "
                + (renewal.membership_card_email_error or "Unknown email error"),
            )
    except ValueError as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Renewal card retry failed: %s", renewal.pk)
        messages.error(request, "Card email retry failed. Check the server log.")

    return redirect("members:member_registrations")



@_library_admin_required
def member_import_bulk(request):
    """Bulk import members from Excel/CSV with 2-step preview & quota enforcement."""
    import io
    from datetime import datetime as _dt
    from .forms import MemberImportForm, parse_member_import_rows

    institute_type = _get_institute_type(request.user)
    default_role = "student" if institute_type == "Institution" else "general"

    if request.method == "POST":
        step = request.POST.get("step", "upload")
        if step == "upload":
            form = MemberImportForm(request.POST, request.FILES)
            if form.is_valid():
                rows = parse_member_import_rows(
                    form.cleaned_data["import_file"],
                    request.user,
                    default_role=default_role,
                )
                if not rows:
                    messages.error(request, "No member rows found in the uploaded file.")
                else:
                    request.session["member_import_preview"] = rows
                    return render(request, "members/member_import.html", {
                        "step": "preview",
                        "rows": rows,
                        "new_count": sum(1 for r in rows if r["status"] == "new"),
                        "dup_count": sum(1 for r in rows if r["status"] == "duplicate"),
                        "err_count": sum(1 for r in rows if r["status"] == "error"),
                        "form": MemberImportForm(),
                    })
            return render(request, "members/member_import.html", {"step": "upload", "form": form})

        if step == "confirm":
            rows = request.session.pop("member_import_preview", [])
            if not rows:
                messages.error(request, "Import session expired. Please upload the file again.")
                return redirect("members:member_import_bulk")

            selected = set(request.POST.getlist("selected_rows"))
            library = getattr(request.user, "library", None)
            from subscriptions.features import check_library_quota

            created = skipped = 0
            for r in rows:
                if str(r["row"]) not in selected or r["status"] != "new":
                    skipped += 1
                    continue
                ok_quota, err_quota = check_library_quota(library, "members", 1)
                if not ok_quota:
                    messages.warning(request, err_quota)
                    break

                d = r["data"]
                role = d["role"] if institute_type == "Institution" else "general"
                dept = Department.objects.get_or_create(owner=request.user, name=d["department"])[0] if d["department"] else None
                course = Course.objects.get_or_create(owner=request.user, name=d["course"])[0] if d["course"] else None
                yr = AcademicYear.objects.get_or_create(owner=request.user, name=d["year"])[0] if d["year"] else None
                sem = Semester.objects.get_or_create(owner=request.user, name=d["semester"])[0] if d["semester"] else None

                member = Member.objects.create(
                    owner=request.user,
                    role=role,
                    first_name=d["first_name"],
                    last_name=d["last_name"],
                    email=d["email"],
                    phone=d["phone"],
                    date_of_birth=_dt.strptime(d["date_of_birth"], "%Y-%m-%d").date(),
                    gender=d["gender"],
                    department=dept,
                    course=course,
                    year=yr,
                    semester=sem,
                    roll_number=d["roll_number"] or None,
                    admission_year=d["admission_year"],
                    address=d["address"] or None,
                    status="active",
                )
                try:
                    from portal.services import provision_portal_account
                    provision_portal_account(member, library=library, send_email=False, request=request)
                except Exception:
                    pass
                created += 1

            messages.success(request, f"Bulk import complete: {created} member(s) added, {skipped} skipped.")
            return redirect("members:members_list")

    return render(request, "members/member_import.html", {"step": "upload", "form": MemberImportForm()})


@_library_admin_required
def download_member_import_template(request):
    """Download sample Excel (.xlsx) template for bulk member import."""
    import io
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        messages.error(request, "openpyxl is not installed.")
        return redirect("members:member_import_bulk")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Members"
    headers = [
        "First Name", "Last Name", "Email", "Phone", "Date of Birth",
        "Gender", "Role", "Department", "Course", "Academic Year",
        "Semester", "Roll Number", "Admission Year", "Address",
    ]
    ws.append(headers)
    fill = PatternFill("solid", fgColor="1E3A5F")
    font = Font(color="FFFFFF", bold=True, size=10)
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=ci)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(ci)].width = max(16, len(h) + 4)

    ws.append([
        "Required", "Required", "Required (unique)", "10-digit mobile",
        "YYYY-MM-DD", "M / F / O", "student / teacher / general",
        "e.g. Computer Science", "e.g. B.Tech", "e.g. 1st Year",
        "e.g. Semester 1", "Optional", "e.g. 2025", "Optional",
    ])
    ws.append([
        "Aarav", "Roy", "aarav.roy@example.com", "9876543210",
        "2005-04-12", "M", "student", "Computer Science", "B.Tech",
        "1st Year", "Semester 1", "CS2025001", 2025, "Alipurduar, WB",
    ])
    ws.freeze_panes = "A3"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = 'attachment; filename="member_import_template.xlsx"'
    return resp


@_library_admin_required
def member_batch_promote(request):
    """Batch promote students to next Academic Year/Semester or mark batch Pass Out."""
    qs = Member.objects.filter(
        owner=request.user,
        role="student",
        status="active",
    ).select_related("department", "course", "year", "semester").order_by("first_name", "last_name")

    dept_id = _safe_int(request.GET.get("department"))
    course_id = _safe_int(request.GET.get("course"))
    year_id = _safe_int(request.GET.get("year"))
    sem_id = _safe_int(request.GET.get("semester"))
    adm_yr = _safe_int(request.GET.get("admission_year"))

    if dept_id:
        qs = qs.filter(department_id=dept_id)
    if course_id:
        qs = qs.filter(course_id=course_id)
    if year_id:
        qs = qs.filter(year_id=year_id)
    if sem_id:
        qs = qs.filter(semester_id=sem_id)
    if adm_yr:
        qs = qs.filter(admission_year=adm_yr)

    if request.method == "POST":
        action = (request.POST.get("batch_action") or "").strip()
        member_pks = [_safe_int(p) for p in request.POST.getlist("member_ids")]
        member_pks = [p for p in member_pks if p]
        targets = Member.objects.filter(owner=request.user, role="student", pk__in=member_pks)

        if not targets.exists():
            messages.error(request, "Please select at least one student.")
            return redirect("members:member_batch_promote")

        if action == "promote":
            to_year_id = _safe_int(request.POST.get("target_year"))
            to_sem_id = _safe_int(request.POST.get("target_semester"))
            to_year = AcademicYear.objects.filter(pk=to_year_id, owner=request.user).first() if to_year_id else None
            to_sem = Semester.objects.filter(pk=to_sem_id, owner=request.user).first() if to_sem_id else None
            if not to_year and not to_sem:
                messages.error(request, "Select a target Academic Year or Semester to promote to.")
                return redirect("members:member_batch_promote")

            updated = 0
            for m in targets:
                if to_year:
                    m.year = to_year
                if to_sem:
                    m.semester = to_sem
                m.save()
                updated += 1
            messages.success(request, f"Promoted {updated} student(s) successfully.")
            return redirect("members:member_batch_promote")

        if action == "passout":
            require_cleared = request.POST.get("only_no_dues") == "1"
            moved = blocked = 0
            now = timezone.now()
            for m in targets:
                if require_cleared and _build_blocking_reasons(m, request.user)["has_blocking"]:
                    blocked += 1
                    continue
                m.status = "passout"
                if m.clearance_status != "cleared" and not _build_blocking_reasons(m, request.user)["has_blocking"]:
                    m.clearance_status = "cleared"
                    m.clearance_date = now
                    m.cleared_by = request.user
                m.save()
                try:
                    from portal.services import sync_member_portal_status
                    sync_member_portal_status(m)
                except Exception:
                    pass
                moved += 1
            msg = f"Marked {moved} student(s) as Pass Out."
            if blocked:
                msg += f" {blocked} skipped due to pending books or fines."
            messages.success(request, msg)
            return redirect("members:members_passout")

    return render(request, "members/member_batch_promote.html", {
        **_owner_ctx(request),
        "students": qs[:200],
    })


# ──────────────────────────────────────────────────────────────────────────────
# Lookup management
# ──────────────────────────────────────────────────────────────────────────────

@_library_admin_required
def department_list(request):
    departments = Department.objects.filter(owner=request.user)
    if request.method == "POST":
        form = DepartmentForm(request.POST, user=request.user)
        if form.is_valid():
            dept = form.save(commit=False)
            dept.owner = request.user
            dept.save()
            messages.success(request, f"Department '{dept.name}' created.")
            return redirect("members:department_list")
    else:
        form = DepartmentForm(user=request.user)
    return render(request, "members/department_list.html", {"departments": departments, "form": form})


@_library_admin_required
def department_delete(request, pk):
    if request.method == "POST":
        dept = get_object_or_404(Department, pk=pk, owner=request.user)
        dept.delete()
        messages.success(request, "Department deleted.")
    return redirect("members:department_list")


@_library_admin_required
def course_list(request):
    courses = Course.objects.filter(owner=request.user)
    if request.method == "POST":
        form = CourseForm(request.POST, user=request.user)
        if form.is_valid():
            course = form.save(commit=False)
            course.owner = request.user
            course.save()
            messages.success(request, f"Course '{course.name}' created.")
            return redirect("members:course_list")
    else:
        form = CourseForm(user=request.user)
    return render(request, "members/course_list.html", {"courses": courses, "form": form})


@_library_admin_required
def course_delete(request, pk):
    if request.method == "POST":
        course = get_object_or_404(Course, pk=pk, owner=request.user)
        course.delete()
        messages.success(request, "Course deleted.")
    return redirect("members:course_list")


@_library_admin_required
def academic_year_list(request):
    years = AcademicYear.objects.filter(owner=request.user)
    if request.method == "POST":
        form = AcademicYearForm(request.POST, user=request.user)
        if form.is_valid():
            yr = form.save(commit=False)
            yr.owner = request.user
            yr.save()
            messages.success(request, f"Academic year '{yr.name}' created.")
            return redirect("members:academic_year_list")
    else:
        form = AcademicYearForm(user=request.user)
    return render(request, "members/academic_year_list.html", {"years": years, "form": form})


@_library_admin_required
def academic_year_delete(request, pk):
    if request.method == "POST":
        yr = get_object_or_404(AcademicYear, pk=pk, owner=request.user)
        yr.delete()
        messages.success(request, "Academic year deleted.")
    return redirect("members:academic_year_list")


@_library_admin_required
def semester_list(request):
    semesters = Semester.objects.filter(owner=request.user)
    if request.method == "POST":
        form = SemesterForm(request.POST, user=request.user)
        if form.is_valid():
            sem = form.save(commit=False)
            sem.owner = request.user
            sem.save()
            messages.success(request, f"Semester '{sem.name}' created.")
            return redirect("members:semester_list")
    else:
        form = SemesterForm(user=request.user)
    return render(request, "members/semester_list.html", {"semesters": semesters, "form": form})


@_library_admin_required
def semester_delete(request, pk):
    if request.method == "POST":
        sem = get_object_or_404(Semester, pk=pk, owner=request.user)
        sem.delete()
        messages.success(request, "Semester deleted.")
    return redirect("members:semester_list")