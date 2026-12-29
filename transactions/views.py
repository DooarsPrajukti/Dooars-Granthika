"""
transactions/views.py

Tenant resolution:  request.user.library  (OneToOneField on accounts.Library)

books.Book and members.Member are scoped by  owner = FK(User) —
the library admin's User object.  We resolve this as  library.user.

Transaction / Fine / MissingBook are scoped by  library = FK(Library)
and queried via  Model.objects.for_library(library).

═══════════════════════════════════════════════════════════════════════════════
BUSINESS RULES
═══════════════════════════════════════════════════════════════════════════════

1. ISSUE BOOK
   ✔ Member must be active
   ✔ Book must have available copies
   ✔ Member must not have exceeded their borrow limit
   ✔ Member must have no pending (unpaid) fines

2. RETURN BOOK
   ✔ Transaction must belong to this library (tenant check)
   ✔ Book must not already be returned
   ✔ If return_date > due_date → overdue Fine upserted automatically
   ✔ If book is damaged → damage Fine upserted automatically

3. RENEW BOOK
   ✔ Member must be active
   ✔ Renewal count must be below library limit
   ✔ No unpaid Fine rows on this transaction (Fine table is authoritative)
   ✔ If renewal_date > due_date → overdue Fine created BEFORE extending due_date

4. FINE APPLIED WHEN
   ✔ Late return    → Fine(TYPE_OVERDUE)  in return_book
   ✔ Late renewal   → Fine(TYPE_OVERDUE)  in renew_book
   ✔ Book lost      → Fine(TYPE_LOST)     in mark_lost / add_penalty
   ✔ Book damaged   → Fine(TYPE_DAMAGE)   in return_book

═══════════════════════════════════════════════════════════════════════════════

Overdue sync strategy
─────────────────────
A background daemon thread (fine_sync.py) runs
Transaction.sync_overdue_for_library() every FINE_SYNC_INTERVAL seconds.
Views call _sync_overdue_if_stale() which is a no-op when the background
thread has already synced within STALE_THRESHOLD_SECONDS.

Double-fine prevention
──────────────────────
fine_sync.py uses get_or_create keyed on (library, transaction, fine_type).
return_book now uses the same get_or_create pattern so whichever path runs
first wins and the second path only updates the existing unpaid row instead
of inserting a duplicate.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction as db_transaction
from django.db.models import Count, Q, Sum, DecimalField as _DF
from django.http import (
    Http404,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from core.realtime import publish_live_update

from accounts.models import format_decimal_days
from finance.models import Fine
from .forms import (
    AddPenaltyForm,
    IssueBookForm,
    MarkFinePaidForm,
    MarkLostForm,
    ReturnBookForm,
)
from .models import MissingBook, Transaction, _get_library_tz, compute_due_schedule


# ─────────────────────────────────────────────────────────────────────────────
# Email service
# ─────────────────────────────────────────────────────────────────────────────

try:
    from core import email_service as _email_svc
    _EMAIL_AVAILABLE = True
except ImportError:
    _email_svc = None
    _EMAIL_AVAILABLE = False


def _send_email(fn_name: str, *args, **kwargs) -> bool:
    """
    Fire-and-forget wrapper around core.email_service.<fn_name>.
    Never raises — a broken email must never abort a transaction view.
    """
    if not _EMAIL_AVAILABLE:
        return False
    try:
        return getattr(_email_svc, fn_name)(*args, **kwargs)
    except Exception as _exc:
        import logging
        logging.getLogger("transactions.email").warning(
            "_send_email(%s) failed: %s", fn_name, _exc
        )
        return False


def _member_emails_on(library) -> bool:
    """
    Master toggle: True if transactional member emails are enabled.
    Reads NotificationSettings.email_overdue_reminder as the shared
    'send member emails' flag (add a dedicated field if you need finer control).
    Also requires the subscription to be active.
    """
    if not _subscription_is_active(library):
        return False
    try:
        return bool(library.notifications.email_overdue_reminder)
    except Exception:
        return False


def _member_sms_on(library) -> bool:
    """
    True if SMS reminders are enabled in both NotificationSettings
    AND the library's current plan includes allow_sms.
    """
    if not _subscription_is_active(library):
        return False
    if not _plan_allows(library, "sms"):
        return False
    try:
        return bool(library.notifications.sms_reminder)
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_library_or_404(request):
    """Return the Library for the logged-in user or raise Http404."""
    try:
        return request.user.library
    except Exception:
        raise Http404("No library associated with this account.")


def _get_library_rules(library):
    """Safely return library.rules or None."""
    try:
        return library.rules
    except Exception:
        return None


def _get_borrow_limit(library, member=None) -> int:
    """
    Role-specific borrow limit from LibraryRuleSettings.
    Returns 0 when no limit is configured (= unlimited).
    """
    role = getattr(member, "role", "") if member else ""
    try:
        rules = library.rules
        if role in ("teacher", "faculty", "staff"):
            limit = getattr(rules, "teacher_borrow_limit", None)
        else:
            limit = getattr(rules, "student_borrow_limit", None)
        if limit is None:
            limit = getattr(rules, "max_books_per_member", None)
        if limit is not None:
            return int(limit)
    except Exception:
        pass
    try:
        from accounts.models import MemberSettings
        ms = MemberSettings.objects.get(library=library)
        role = getattr(member, "role", "") if member else ""
        if role in ("teacher", "faculty", "staff"):
            limit = getattr(ms, "teacher_borrow_limit", 0)
        elif role == "student":
            limit = getattr(ms, "student_borrow_limit", 0)
        else:
            limit = getattr(ms, "member_borrow_limit", 0)
        if limit:
            return int(limit)
    except Exception:
        pass
    return 0


def _get_max_renewals(library) -> int:
    """Max renewals from library rules; falls back to 2."""
    try:
        rules = library.rules
        for attr in ("max_renewal_count", "max_renewals", "renewal_limit"):
            val = getattr(rules, attr, None)
            if val is not None:
                return int(val)
    except Exception:
        pass
    return 2


def _get_fine_rate(library, txn=None) -> Decimal:
    """Live fine rate from library rules; falls back to txn snapshot then ₹2."""
    try:
        rate = library.rules.late_fine
        if rate is not None:
            return Decimal(rate)
    except Exception:
        pass
    if txn is not None:
        return txn.fine_rate_per_day
    return Decimal("2.00")


def _auto_fine_enabled(library) -> bool:
    """Return True if the library has auto-fine enabled (default True)."""
    try:
        return bool(library.rules.auto_fine)
    except Exception:
        return True


def _renewal_allowed(library) -> bool:
    """Return True if the library has renewals enabled (default True)."""
    try:
        return bool(library.rules.allow_renewal)
    except Exception:
        return True


def _partial_payment_allowed(library) -> bool:
    """Return True if partial fine payments are allowed (default False)."""
    try:
        return bool(library.rules.allow_partial_payment)
    except Exception:
        return False


def _auto_mark_lost_enabled(library) -> bool:
    """Return True if the library auto-marks severely overdue books as lost."""
    try:
        return bool(library.rules.auto_mark_lost)
    except Exception:
        return False


def _advance_booking_allowed(library) -> bool:
    """Return True if the library allows advance booking (default False)."""
    try:
        return bool(library.rules.allow_advance_booking)
    except Exception:
        return False


def _get_grace_period(library) -> int:
    """Return the grace period in days before a fine begins to accrue (default 0)."""
    try:
        return int(library.rules.grace_period or 0)
    except Exception:
        return 0


# ─────────────────────────────────────────────────────────────────────────────
# Subscription / Plan enforcement
# ─────────────────────────────────────────────────────────────────────────────
#
# _get_subscription(library)
#   Returns the subscriptions.Subscription for the library, or None.
#
# _subscription_is_active(library)
#   True only when status == 'active' AND expiry_date >= today.
#   If no subscription record exists at all → treated as inactive.
#
# _plan_allows(library, feature)
#   Checks a boolean feature flag on the linked Plan object.
#   Falls back to False when no subscription / plan is found.
#
# _require_active_subscription(request, library)
#   Call at the top of any view that requires an active subscription.
#   Returns None when OK, or an HttpResponse redirect with an error
#   message when the subscription is inactive / expired.
#
# _require_plan_feature(request, library, feature, feature_label)
#   Same pattern but checks a specific plan feature flag.
#   Returns None when OK, or an HttpResponse redirect when the feature
#   is not included in the library's current plan.
#
# Feature flag → Plan field mapping
# ─────────────────────────────────
#   "reports"          → Plan.allow_reports
#   "export"           → Plan.allow_export
#   "sms"              → Plan.allow_sms
#   "email_reminders"  → Plan.allow_email_reminders
#   "api_access"       → Plan.allow_api_access
#   "custom_branding"  → Plan.allow_custom_branding
#   "advance_booking"  → Plan.allow_advance_booking
#   "priority_support" → Plan.priority_support
# ─────────────────────────────────────────────────────────────────────────────

_PLAN_FEATURE_MAP = {
    "reports":          "allow_reports",
    "export":           "allow_export",
    "sms":              "allow_sms",
    "email_reminders":  "allow_email_reminders",
    "api_access":       "allow_api_access",
    "custom_branding":  "allow_custom_branding",
    "advance_booking":  "allow_advance_booking",
    "priority_support": "priority_support",
}


def _get_subscription(library):
    """Return the subscriptions.Subscription for this library, or None."""
    try:
        return library.subscription_detail
    except Exception:
        return None


def _subscription_is_active(library) -> bool:
    """
    True when no company plans exist yet (unrestricted mode) OR when the library
    holds an active, non-expired subscription linked to a company Plan.
    """
    from subscriptions.features import library_has_active_subscription
    return library_has_active_subscription(library)


def _plan_allows(library, feature: str) -> bool:
    """
    Check whether the library may use *feature*.
    Unrestricted when no company plans are configured; strictly plan-scoped once plans exist.
    """
    from subscriptions.features import library_has_feature
    return library_has_feature(library, feature)


def _require_active_subscription(request, library):
    """
    Returns None if the subscription is active.
    Returns an HttpResponse (redirect) with an error message if not.
    """
    if _subscription_is_active(library):
        return None

    sub = _get_subscription(library)
    if sub is None:
        msg = (
            "Your library does not have an active subscription. "
            "Please choose a plan to continue."
        )
    elif sub.expiry_date < date.today():
        msg = (
            f"Your subscription expired on {sub.expiry_date.strftime('%d %b %Y')}. "
            "Please renew your plan to continue using this feature."
        )
    else:
        msg = (
            f"Your subscription is currently {sub.get_status_display().lower()}. "
            "Please contact the platform administrator or renew your plan."
        )

    messages.error(request, msg)
    return redirect("accounts:settings")


def _require_plan_feature(request, library, feature: str, feature_label: str):
    """
    Returns None if the plan includes *feature*.
    Returns an HttpResponse (redirect) with an upgrade message if not.
    Implicitly also requires an active subscription.
    """
    # Active check first
    guard = _require_active_subscription(request, library)
    if guard is not None:
        return guard

    if _plan_allows(library, feature):
        return None

    sub  = _get_subscription(library)
    plan = getattr(sub, "plan", None)
    plan_name = plan.name if plan else "your current plan"

    messages.error(
        request,
        f"'{feature_label}' is not available on the {plan_name} plan. "
        "Please upgrade your subscription to access this feature.",
    )
    return redirect("subscriptions:plans")


def _member_has_overdue_loan(member, library) -> bool:
    """
    Rule 5: Return True if the member has ANY active overdue transaction.
    An overdue member may not issue or renew books, and must return all loans.
    """
    return Transaction.objects.for_library(library).filter(
        member=member,
        status=Transaction.STATUS_OVERDUE,
    ).exists()


def _member_is_blocked(member) -> bool:
    """
    Rule 6: Return True if the member account is blocked.
    Blocked status is stored on Member.status == 'blocked'.
    """
    return getattr(member, "status", "active") == "blocked"


def _block_member_if_overdue(member, library) -> bool:
    """
    Rule 6: Block the member if they have overdue books that have not been
    returned. Called after sync. Returns True if the member was blocked.
    """
    if _member_has_overdue_loan(member, library):
        if getattr(member, "status", "active") not in ("blocked", "inactive", "passout", "retired"):
            try:
                member.status = "blocked"
                member.save(update_fields=["status"])
                # ── Email: account blocked notification ────────────────────────
                if _member_emails_on(library) and getattr(member, "email", None):
                    _send_email("send_member_blocked_email", member)
                return True
            except Exception:
                pass
    return False


def _has_unpaid_fine(txn, library) -> tuple[bool, Decimal]:
    """
    Query Fine table directly (authoritative source).
    Returns (has_unpaid: bool, total_unpaid: Decimal).
    """
    qs = Fine.objects.for_library(library).filter(
        transaction=txn, status=Fine.STATUS_UNPAID
    )
    if not qs.exists():
        return False, Decimal("0.00")
    total = qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    return True, total


def _create_overdue_fine(txn, library, overdue_days: int, fine_rate: Decimal) -> Fine | None:
    """
    Create a TYPE_OVERDUE Fine for the given number of overdue days.
    Returns the Fine instance, or None if overdue_days <= 0.
    """
    if overdue_days <= 0:
        return None
    amount = Decimal(overdue_days) * fine_rate
    return Fine.objects.create(
        library     = library,
        transaction = txn,
        fine_type   = Fine.TYPE_OVERDUE,
        amount      = amount,
        status      = Fine.STATUS_UNPAID,
    )


def _wants_json(request) -> bool:
    return (
        request.GET.get("format") == "json"
        or "application/json" in request.headers.get("Accept", "")
    )


# ── Throttled overdue sync ─────────────────────────────────────────────────────
_last_sync: dict[int, float] = {}
STALE_THRESHOLD_SECONDS: int = 90


def _sync_overdue_if_stale(library) -> None:
    now  = time.monotonic()
    last = _last_sync.get(library.pk, 0.0)
    if now - last >= STALE_THRESHOLD_SECONDS:
        Transaction.sync_overdue_for_library(library)
        _last_sync[library.pk] = now
        # Bulk-settle overdue transactions whose fines are all paid
        _sync_overdue_settled_for_library(library)
        # Rule: auto-mark severely overdue books as lost (if toggle ON)
        _auto_mark_lost_overdue_books(library)
        # Rule 6: block members who have overdue loans that are not returned
        _auto_block_overdue_members(library)


def _auto_mark_lost_overdue_books(library) -> None:
    """
    Rule: if auto_mark_lost is ON, automatically mark transactions as STATUS_LOST
    when a book is severely overdue (overdue_days > 30 * max_renewal_count, or
    a flat 60-day threshold). Called from the sync path.
    """
    if not _auto_mark_lost_enabled(library):
        return
    try:
        AUTO_LOST_THRESHOLD_DAYS = 60
        cutoff = date.today() - timedelta(days=AUTO_LOST_THRESHOLD_DAYS)
        overdue_qs = Transaction.objects.for_library(library).filter(
            status=Transaction.STATUS_OVERDUE,
            due_date__lt=cutoff,
        ).select_related("book")
        for txn in overdue_qs:
            try:
                from django.db import transaction as _dbt
                with _dbt.atomic():
                    # Compute fine BEFORE setting status = STATUS_LOST
                    lost_fine_amt = Decimal(str(txn.fine_amount or 0))
                    txn.status    = Transaction.STATUS_LOST
                    txn.lost_date = date.today()
                    txn.notes     = (txn.notes or "") + " [Auto-marked lost: overdue > 60 days]"
                    txn.save(update_fields=["status", "lost_date", "notes", "updated_at"])
                    book = txn.book
                    if txn.book_copy_id:
                        from books.models import BookCopy as _BC
                        bc = txn.book_copy
                        bc.status = _BC.Status.LOST
                        bc.save(update_fields=["status", "updated_at"])
                    else:
                        book.total_copies     = max(0, book.total_copies - 1)
                        book.available_copies = min(book.available_copies, book.total_copies)
                        book.save(update_fields=["total_copies", "available_copies"])
                    from .models import MissingBook
                    MissingBook.objects.update_or_create(
                        transaction=txn,
                        defaults={
                            "library":        library,
                            "book":           book,
                            "status":         MissingBook.STATUS_LOST,
                            "reported_date":  date.today(),
                            "penalty_amount": lost_fine_amt,
                            "notes":          "Auto-marked lost: overdue > 60 days",
                        },
                    )
                    if _auto_fine_enabled(library) and lost_fine_amt > Decimal("0.00"):
                        from finance.models import Fine as _Fine
                        _Fine.objects.get_or_create(
                            library=library,
                            transaction=txn,
                            fine_type=_Fine.TYPE_LOST,
                            defaults={"amount": lost_fine_amt, "status": _Fine.STATUS_UNPAID},
                        )
                # ── Email: book auto-marked lost ───────────────────────────────
                if _member_emails_on(library):
                    try:
                        _member = txn.member if hasattr(txn, "member") else None
                        if _member and getattr(_member, "email", None):
                            _send_email("send_book_lost_email", _member, txn, penalty_amount=lost_fine_amt)
                    except Exception:
                        pass
            except Exception as exc:
                import logging
                logging.getLogger("transactions.views").warning(
                    "auto_mark_lost: failed for txn %s: %s", txn.pk, exc
                )
    except Exception:
        pass


def _auto_block_overdue_members(library) -> None:
    """
    Rule 6: For every member with at least one STATUS_OVERDUE transaction,
    flip their status to 'blocked' so issue / renew are prevented until
    they return all overdue books.
    Only touches members whose current status is 'active'.
    """
    from members.models import Member
    try:
        overdue_member_ids = set(
            Transaction.objects.for_library(library)
            .filter(status=Transaction.STATUS_OVERDUE)
            .values_list("member_id", flat=True)
            .distinct()
        )
        if overdue_member_ids:
            # Collect members about to be blocked so we can email them
            if _member_emails_on(library):
                members_to_notify = list(
                    Member.objects.filter(
                        pk__in=overdue_member_ids,
                        status="active",
                    ).exclude(email="").only("pk", "email", "first_name", "last_name", "member_id", "status")
                )
            else:
                members_to_notify = []

            Member.objects.filter(
                owner=library.user,
                pk__in=overdue_member_ids,
                status="active",
            ).update(status="blocked")

            # Send blocked notification to each newly blocked member
            for _m in members_to_notify:
                _m.status = "blocked"  # reflect new state for email content
                _send_email("send_member_blocked_email", _m)
    except Exception:
        pass


def _sync_overdue_settled_for_library(library) -> None:
    """
    Bulk-flip overdue → overdue_settled for transactions where:
      1. At least one Fine row exists (paid or waived), AND
      2. No UNPAID Fine rows remain.

    This prevents transactions with zero fines (fine not yet created)
    from being incorrectly marked as settled.
    """
    today = date.today()

    # Collect all transaction PKs that are currently OVERDUE for this library
    overdue_pks = set(
        Transaction.objects.for_library(library)
        .filter(status=Transaction.STATUS_OVERDUE)
        .values_list("pk", flat=True)
    )
    if not overdue_pks:
        return

    # Transactions that still have at least one UNPAID fine → must NOT settle
    has_unpaid = set(
        Fine.objects.for_library(library)
        .filter(transaction_id__in=overdue_pks, status=Fine.STATUS_UNPAID)
        .values_list("transaction_id", flat=True)
        .distinct()
    )

    # Transactions that have at least one PAID or WAIVED fine → eligible
    has_paid = set(
        Fine.objects.for_library(library)
        .filter(
            transaction_id__in=overdue_pks,
            status__in=(Fine.STATUS_PAID, Fine.STATUS_WAIVED),
        )
        .values_list("transaction_id", flat=True)
        .distinct()
    )

    # Settle only if: has a paid/waived fine AND has no unpaid fine
    settled_pks = has_paid - has_unpaid
    if not settled_pks:
        return

    Transaction.objects.filter(pk__in=settled_pks).update(
        status         = Transaction.STATUS_OVERDUE_SETTLED,
        fine_paid      = True,
        fine_paid_date = today,
    )


def _reset_overdue_after_fine_settled(txn, library) -> None:
    """
    After a Fine is paid or waived: if the transaction is still OVERDUE,
    has no remaining UNPAID fines, AND has at least one PAID/WAIVED fine,
    flip it to OVERDUE_SETTLED immediately (instant feedback at payment time).
    """
    if txn.status != Transaction.STATUS_OVERDUE:
        return
    has_unpaid, _ = _has_unpaid_fine(txn, library)
    if has_unpaid:
        return
    # Guard: only settle if at least one paid/waived fine exists
    has_paid = Fine.objects.for_library(library).filter(
        transaction=txn,
        status__in=(Fine.STATUS_PAID, Fine.STATUS_WAIVED),
    ).exists()
    if not has_paid:
        return
    today = date.today()
    txn.status         = Transaction.STATUS_OVERDUE_SETTLED
    txn.fine_paid      = True
    txn.fine_paid_date = today
    txn.save(update_fields=["status", "fine_paid", "fine_paid_date", "updated_at"])


# ─────────────────────────────────────────────────────────────────────────────
# Helper: upsert a Fine row without creating duplicates
# ─────────────────────────────────────────────────────────────────────────────

def _upsert_fine(
    library,
    txn,
    fine_type: str,
    amount: Decimal,
    status: str,
    paid_date=None,
) -> Fine:
    """
    Create-or-update a Fine row keyed on (library, transaction, fine_type).

    Rules:
      • If no row exists → create it with the supplied values.
      • If an UNPAID row exists → update amount / status / paid_date in-place.
      • If a PAID or WAIVED row already exists → leave it untouched and return it.

    This is the single canonical path used by both return_book (view) and
    fine_sync (background thread) so neither can produce a duplicate row.
    """
    fine_obj, created = Fine.objects.get_or_create(
        library     = library,
        transaction = txn,
        fine_type   = fine_type,
        defaults={
            "principal_amount": amount,
            "amount":           amount,
            "status":           status,
            "paid_date":        paid_date,
        },
    )
    if not created and fine_obj.status == Fine.STATUS_UNPAID:
        changed = False
        interest_part = fine_obj.interest_amount or Decimal("0.00")
        expected_total = amount + interest_part
        if fine_obj.principal_amount != amount:
            fine_obj.principal_amount = amount
            changed = True
        if fine_obj.amount != expected_total:
            fine_obj.amount = expected_total
            changed = True
        if fine_obj.status != status:
            fine_obj.status = status
            changed = True
        if fine_obj.paid_date != paid_date:
            fine_obj.paid_date = paid_date
            changed = True
        if changed:
            fine_obj.save(update_fields=["principal_amount", "amount", "status", "paid_date", "updated_at"])
    return fine_obj


# ─────────────────────────────────────────────────────────────────────────────
# 1. Transaction List
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def transaction_list(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    _sync_overdue_if_stale(library)

    from django.db.models import OuterRef, Subquery, Sum as _Sum, DecimalField as _DCF
    from finance.models import Fine as _Fine

    qs = Transaction.objects.for_library(library).select_related("member", "book")

    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(
            Q(member__first_name__icontains=q)
            | Q(member__last_name__icontains=q)
            | Q(book__title__icontains=q)
            | Q(transaction_id__icontains=q)
            | Q(pk__icontains=q)
        )

    status = request.GET.get("status", "").strip()
    if status:
        qs = qs.filter(status=status)

    def _safe_date(val):
        try:
            return date.fromisoformat(str(val).strip()) if val else None
        except (ValueError, TypeError):
            return None

    date_from = _safe_date(request.GET.get("date_from", ""))
    date_to   = _safe_date(request.GET.get("date_to",   ""))
    if date_from:
        qs = qs.filter(issue_date__gte=date_from)
    if date_to:
        qs = qs.filter(issue_date__lte=date_to)

    # Annotate each transaction with the real total fine from the Fine table.
    # This replaces txn.fine_amount (a live property = overdue_days × rate)
    # which returns 0 for returned/settled books even when fines were charged.
    fine_subq = (
        _Fine.objects
        .filter(transaction=OuterRef("pk"))
        .values("transaction")
        .annotate(total=_Sum("amount", output_field=_DCF()))
        .values("total")
    )
    qs = qs.annotate(db_total_fine=Subquery(fine_subq, output_field=_DCF()))

    base           = Transaction.objects.for_library(library)
    total_count    = base.count()
    issued_count   = base.filter(status=Transaction.STATUS_ISSUED).count()
    overdue_count  = base.filter(status=Transaction.STATUS_OVERDUE).count()
    returned_count = base.filter(status=Transaction.STATUS_RETURNED).count()
    lost_count     = base.filter(status=Transaction.STATUS_LOST).count()

    try:
        per_page = max(1, min(int(request.GET.get("per_page", 5)), 100))
    except (TypeError, ValueError):
        per_page = 5
    paginator    = Paginator(qs.order_by("-created_at"), per_page)
    transactions = paginator.get_page(request.GET.get("page", 1))

    return render(request, "transactions/transaction_list.html", {
        "transactions":   transactions,
        "total_count":    total_count,
        "issued_count":   issued_count,
        "overdue_count":  overdue_count,
        "returned_count": returned_count,
        "lost_count":     lost_count,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 2. Transaction Detail
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def transaction_detail(request, pk):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    txn = get_object_or_404(
        Transaction.objects.for_library(library).select_related("member", "book"),
        pk=pk,
    )
    fines = list(txn.fines.all().order_by("-created_at"))

    member             = txn.member
    active_loans_count = Transaction.objects.for_library(library).filter(
        member=member,
        status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE),
    ).count()

    # ── Fine breakdown from finance_fine table (single query set, reused) ──
    fine_qs = Fine.objects.for_library(library).filter(transaction=txn)

    def _sum(qs):
        return qs.aggregate(t=Sum("amount", output_field=_DF()))["t"] or Decimal("0.00")

    # Per-type totals — used for the breakdown rows in the Fine Details card
    db_overdue_fine  = _sum(fine_qs.filter(fine_type=Fine.TYPE_OVERDUE))
    db_damage_charge = _sum(fine_qs.filter(fine_type=Fine.TYPE_DAMAGE))
    db_lost_penalty  = _sum(fine_qs.filter(fine_type=Fine.TYPE_LOST))

    # Per-status totals — used for Amount Due / Already Paid rows
    unpaid_fine_amount = _sum(fine_qs.filter(status=Fine.STATUS_UNPAID))
    paid_fine_amount   = _sum(fine_qs.filter(status=Fine.STATUS_PAID))
    waived_fine_amount = _sum(fine_qs.filter(status=Fine.STATUS_WAIVED))

    # Outstanding fine = all unpaid fines across ALL of this member's transactions
    # (shown in the Member info card — may differ from unpaid_fine_amount above)
    outstanding_fine = (
        Fine.objects.for_library(library)
        .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
        .aggregate(t=Sum("amount", output_field=_DF()))["t"] or Decimal("0.00")
    )

    return render(request, "transactions/transaction_detail.html", {
        "transaction":        txn,
        "fines":              fines,
        "active_loans_count": active_loans_count,
        "borrow_limit":       _get_borrow_limit(library, member),
        "outstanding_fine":   outstanding_fine,
        "max_renewals":       _get_max_renewals(library),
        # ── Fine Details card context ──────────────────────────────────────
        "db_overdue_fine":    db_overdue_fine,
        "db_damage_charge":   db_damage_charge,
        "db_lost_penalty":    db_lost_penalty,
        "unpaid_fine_amount": unpaid_fine_amount,
        "paid_fine_amount":   paid_fine_amount,
        "waived_fine_amount": waived_fine_amount,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 3. Issue Book
# ─────────────────────────────────────────────────────────────────────────────
#
# RULES ENFORCED:
#   ✔ Member active (not blocked / inactive / passout)
#   ✔ Member has no overdue loans (Rule 5)
#   ✔ Book available (copy status + available_copies)
#   ✔ Borrow limit not exceeded
#   ✔ No unpaid fines (Rule 1)
#   ✔ Auto-fine setting respected when creating fines (Rule 7)
# ─────────────────────────────────────────────────────────────────────────────

def _execute_book_issue(
    request,
    library,
    member,
    book,
    book_copy=None,
    issue_date: date | None = None,
    notes: str = "",
):
    """
    Canonical atomic book-issue validation + transaction creation helper.
    Shared by both Manual Issue and Two-Step Barcode Scan to Issue.
    Returns (txn, error_message, http_status).
    """
    from books.models import BookCopy as _IssueBC
    from members.models import Member as _IssueMember
    from portal.models import BookPreBooking, PortalNotification
    from portal.services import create_portal_notification, fulfill_prebooking_on_issue

    rules = _get_library_rules(library)
    if not rules:
        return None, "Library rule settings not configured.", 400

    issue_date = issue_date or date.today()
    borrowing_period = Decimal(str(rules.borrowing_period if rules.borrowing_period is not None else "14"))
    fine_rate_per_day = rules.late_fine or Decimal("0.00")

    if issue_date > date.today() and not _advance_booking_allowed(library):
        return (
            None,
            "Cannot issue — advance booking (future issue date) is disabled. "
            "Enable it in Settings → Fine & Loans → Allow Advance Booking.",
            400,
        )

    due_date, due_at = compute_due_schedule(issue_date, borrowing_period, library=library)

    with db_transaction.atomic():
        locked_member = _IssueMember.objects.select_for_update().get(pk=member.pk, owner=library.user)

        if _member_is_blocked(locked_member):
            return (
                None,
                f"Cannot issue — {locked_member.first_name} {locked_member.last_name}'s account "
                f"is blocked. They must return all overdue books first.",
                400,
            )

        if getattr(locked_member, "status", "active") != "active":
            return (
                None,
                f"{locked_member.first_name} {locked_member.last_name} is not an active member "
                f"(status: {locked_member.get_status_display()}).",
                400,
            )

        if getattr(locked_member, "is_membership_expired", False):
            return (
                None,
                f"Cannot issue — {locked_member.first_name} {locked_member.last_name}'s membership expired on "
                f"{locked_member.membership_expires_at.strftime('%d %b %Y')}. Renew membership first.",
                400,
            )

        if _member_has_overdue_loan(locked_member, library):
            return (
                None,
                f"Cannot issue — {locked_member.first_name} {locked_member.last_name} has "
                f"overdue books. They must return all overdue loans before borrowing new books.",
                400,
            )

        has_fine, fine_total = _has_unpaid_fine_for_member(locked_member, library)
        if has_fine:
            return (
                None,
                f"Cannot issue — {locked_member.first_name} {locked_member.last_name} "
                f"has an unpaid fine of ₹{fine_total}. Please clear it first.",
                400,
            )

        borrow_limit = _get_borrow_limit(library, locked_member)
        if borrow_limit:
            active_loans = Transaction.objects.for_library(library).filter(
                member=locked_member,
                status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE),
            ).count()
            if active_loans >= borrow_limit:
                return (
                    None,
                    f"Cannot issue — {locked_member.first_name} {locked_member.last_name} "
                    f"has reached their borrow limit ({borrow_limit} books).",
                    400,
                )

        if book_copy is not None:
            locked_copy = _IssueBC.objects.select_for_update().get(pk=book_copy.pk, book__owner=library.user)
            if locked_copy.status != _IssueBC.Status.AVAILABLE:
                return (
                    None,
                    f'Book copy "{locked_copy.copy_id}" is not available (status: {locked_copy.get_status_display()}).',
                    409,
                )
            active_copy_txn = Transaction.objects.for_library(library).filter(
                book_copy=locked_copy,
                status__in=(
                    Transaction.STATUS_ISSUED,
                    Transaction.STATUS_OVERDUE,
                    Transaction.STATUS_OVERDUE_SETTLED,
                ),
            ).exists()
            if active_copy_txn:
                return (
                    None,
                    f'Book copy "{locked_copy.copy_id}" already has an active issue transaction.',
                    409,
                )
            protected_hold = (
                BookPreBooking.objects.select_for_update()
                .filter(
                    library=library,
                    book_copy=locked_copy,
                    status=BookPreBooking.STATUS_READY,
                )
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gte=date.today()))
                .first()
            )
            if protected_hold and protected_hold.member_id != locked_member.pk:
                return (
                    None,
                    "This copy is held for another member's confirmed pre-booking.",
                    409,
                )
            book_copy = locked_copy
            book = locked_copy.book
        else:
            from books.models import Book as _IssueBook
            book = _IssueBook.objects.select_for_update().get(pk=book.pk, owner=library.user)
            if book.available_copy_count <= 0:
                return (
                    None,
                    f'No available copies of "{book.title}" are in stock.',
                    409,
                )

        txn = Transaction.objects.create(
            library            = library,
            member             = locked_member,
            book               = book,
            book_copy          = book_copy,
            issue_date         = issue_date,
            due_date           = due_date,
            due_at             = due_at,
            loan_duration_days = borrowing_period,
            fine_rate_per_day  = fine_rate_per_day,
            status             = Transaction.STATUS_ISSUED,
            issued_by          = request.user.get_full_name() or request.user.username,
            notes              = notes or "",
        )

        if book_copy is not None:
            book_copy.status = _IssueBC.Status.BORROWED
            book_copy.borrowed_at = timezone.now()
            book_copy.returned_at = None
            book_copy.save(update_fields=["status", "borrowed_at", "returned_at", "updated_at"])
        else:
            if hasattr(book, "available_copies"):
                book.available_copies = max(0, book.available_copies - 1)
                book.save(update_fields=["available_copies"])

    try:
        fulfill_prebooking_on_issue(library, book, locked_member, book_copy=book_copy)
    except Exception:
        pass

    due_str = (
        timezone.localtime(due_at, _get_library_tz(library)).strftime("%d %B %Y, %I:%M:%S %p")
        if due_at
        else due_date.strftime("%d %B %Y")
    )

    publish_live_update(
        library.pk,
        "transactions",
        "created",
        member_id=locked_member.pk,
    )

    create_portal_notification(
        library=library,
        member=locked_member,
        title=f"Book issued: {book.title}",
        message=(
            f'"{book.title}" has been issued to you. '
            f"Please return it by {due_str}."
        ),
        notif_type=PortalNotification.TYPE_GENERAL,
        related_book=book,
        link_url=(
            reverse("portal:student_loans")
            if locked_member.role == "student"
            else reverse("portal:teacher_loans")
            if locked_member.role == "teacher"
            else reverse("portal:member_loans")
        ),
    )
    if _member_emails_on(library) and getattr(locked_member, "email", None):
        _send_email("send_book_issued_email", locked_member, txn)

    return txn, "", 201


@login_required
def issue_book(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user
    rules   = _get_library_rules(library)

    from members.models import Member
    from books.models import Book

    if not rules:
        messages.error(request, "Library rule settings not configured.")
        return redirect("transactions:transaction_list")

    borrowing_period  = Decimal(str(rules.borrowing_period if rules.borrowing_period is not None else "14"))
    borrowing_period_display = format_decimal_days(borrowing_period)
    fine_rate_per_day = rules.late_fine or Decimal("0.00")
    max_renewal_count = _get_max_renewals(library)
    max_books_per_member = _get_borrow_limit(library)

    student_borrow_limit = getattr(rules, "student_borrow_limit", None)
    teacher_borrow_limit = getattr(rules, "teacher_borrow_limit", None)
    is_institute         = bool(student_borrow_limit or teacher_borrow_limit)
    student_borrow_limit = student_borrow_limit or max_books_per_member
    teacher_borrow_limit = teacher_borrow_limit or max_books_per_member

    today            = date.today()
    default_due_date, default_due_at = compute_due_schedule(today, borrowing_period, library=library)
    default_due_display = (
        timezone.localtime(default_due_at, _get_library_tz(library)).strftime("%d %B %Y, %I:%M:%S %p")
        if default_due_at
        else default_due_date.strftime("%d %B %Y")
    )

    # ── Member list annotated with active loan count ───────────────────────────
    _members_qs = (
        Member.objects
        .filter(owner=owner, status="active")
        .annotate(active_loans_count=Count(
            "issue_transactions",
            filter=Q(
                issue_transactions__library=library,
                issue_transactions__status__in=(
                    Transaction.STATUS_ISSUED,
                    Transaction.STATUS_OVERDUE,
                ),
            ),
        ))
        .order_by("first_name", "last_name")
    )

    # Bulk unpaid fine totals — no N+1
    _fine_totals = {
        row["transaction__member_id"]: row["total"]
        for row in Fine.objects.for_library(library)
        .filter(status=Fine.STATUS_UNPAID)
        .values("transaction__member_id")
        .annotate(total=Sum("amount", output_field=_DF()))
    }

    members = []
    for m in _members_qs:
        _limit            = _get_borrow_limit(library, m)
        m.slots_available = max(0, _limit - m.active_loans_count) if _limit else -1
        m.total_due       = _fine_totals.get(m.pk, Decimal("0.00"))
        members.append(m)

    books = Book.objects.filter(owner=owner, available_copies__gt=0).order_by("title")

    if request.method == "POST":
        prefill_member_id = (request.POST.get("member_id") or "").strip()
        prefill_book_copy_id = (request.POST.get("book_copy_id") or "").strip()
    else:
        prefill_member_id = (request.GET.get("member_id") or "").strip()
        prefill_book_copy_id = (
            request.GET.get("book_id")
            or request.GET.get("book_copy_id")
            or request.GET.get("copy_id")
            or ""
        ).strip()

    def _issue_ctx(current_form):
        return {
            "form":                 current_form,
            "members":              members,
            "books":                books,
            "prefill_member_id":    prefill_member_id,
            "prefill_book_copy_id": prefill_book_copy_id,
            "today":                today.isoformat(),
            "default_due_date":     default_due_date,
            "default_due_display":  default_due_display,
            "rules":                rules,
            "fine_rate_per_day":    fine_rate_per_day,
            "default_loan_days":    borrowing_period_display,
            "max_books_per_member": max_books_per_member,
            "max_renewal_count":    max_renewal_count,
            "is_institute":         is_institute,
            "student_borrow_limit": student_borrow_limit,
            "teacher_borrow_limit": teacher_borrow_limit,
        }

    # ── POST ──────────────────────────────────────────────────────────────────
    if request.method == "POST":
        form = IssueBookForm(request.POST, library=library)

        if form.is_valid():
            cd = form.cleaned_data
            txn, err_msg, _ = _execute_book_issue(
                request=request,
                library=library,
                member=cd["member"],
                book=cd["book"],
                book_copy=cd.get("book_copy"),
                issue_date=cd["issue_date"],
                notes=cd.get("notes", ""),
            )
            if txn is None:
                messages.error(request, err_msg)
                return render(request, "transactions/issue_book.html", _issue_ctx(form))

            messages.success(
                request,
                f'"{txn.book.title}" issued to {txn.member.first_name} {txn.member.last_name}. '
                f"Due: {txn.due_display}.",
            )
            return redirect("transactions:transaction_detail", pk=txn.pk)

        for _field, errs in form.errors.items():
            for e in errs:
                messages.error(request, e)

    else:
        initial_data = {}
        if prefill_member_id:
            pre_member = Member.objects.filter(
                member_id__iexact=prefill_member_id, owner=owner
            ).first()
            if pre_member:
                initial_data["member"] = pre_member.pk
        if prefill_book_copy_id:
            from books.models import BookCopy as _PreBC
            pre_copy = _PreBC.objects.select_related("book").filter(
                copy_id__iexact=prefill_book_copy_id, book__owner=owner
            ).first()
            if pre_copy:
                initial_data["book"] = pre_copy.book_id
                initial_data["book_copy"] = pre_copy.pk
        form = IssueBookForm(library=library, initial=initial_data)

    return render(request, "transactions/issue_book.html", _issue_ctx(form))


def _has_unpaid_fine_for_member(member, library) -> tuple[bool, Decimal]:
    """Any unpaid fine across ALL transactions for this member."""
    qs = (
        Fine.objects.for_library(library)
        .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
    )
    if not qs.exists():
        return False, Decimal("0.00")
    total = qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    return True, total


# ─────────────────────────────────────────────────────────────────────────────
# 4. Return Book
# ─────────────────────────────────────────────────────────────────────────────
#
# RULES ENFORCED:
#   ✔ Transaction must belong to this library
#   ✔ Not already returned
#   ✔ Late return  → Fine(TYPE_OVERDUE) upserted via _upsert_fine (Rule 7)
#   ✔ Damaged      → Fine(TYPE_DAMAGE)  upserted via _upsert_fine (Rule 7)
#   ✔ On successful return — unblock member if no remaining overdue loans (Rule 6)
#
# FIX: replaced Fine.objects.create() with _upsert_fine() so that if
# fine_sync already created a row for this (library, transaction, fine_type)
# the view updates it in-place instead of inserting a duplicate.
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def return_book(request, pk):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    txn = get_object_or_404(
        Transaction.objects.for_library(library).select_related("member", "book"),
        pk=pk,
    )

    if txn.status == Transaction.STATUS_RETURNED:
        messages.info(request, "This book has already been returned.")
        return redirect("transactions:transaction_detail", pk=txn.pk)
    if txn.status == Transaction.STATUS_LOST:
        messages.warning(request, "This transaction is marked as lost. Use 'Mark Recovered' in Missing Books instead.")
        return redirect("transactions:missing_books")

    today = date.today()

    if request.method == "POST":
        form = ReturnBookForm(request.POST)
        if form.is_valid():
            cd            = form.cleaned_data
            return_date   = cd.get("return_date") or today
            condition     = cd.get("condition", "good")
            damage_charge = cd.get("damage_charge") or Decimal("0.00")
            return_notes  = cd.get("return_notes", "")
            fine_paid_now = cd.get("fine_paid_now", False)
            settlement_mode = (cd.get("settlement_mode") or "").strip()

            # For damaged/lost the form always sends fine_paid_now=1
            # so payment is captured at the same moment as the return.
            is_damaged = condition == Transaction.CONDITION_DAMAGED
            is_lost    = condition == "lost"   # not a model constant but valid condition value

            # ── Rule: late return → compute overdue fine (with grace period) ──
            grace_period = _get_grace_period(library)
            raw_overdue_days = txn.compute_overdue_days(
                reference_date=return_date,
                reference_dt=(timezone.now() if return_date == today else None),
            )
            overdue_days = max(0, raw_overdue_days - grace_period)
            fine_rate    = _get_fine_rate(library, txn)
            overdue_fine = Decimal(overdue_days) * fine_rate if overdue_days > 0 else Decimal("0.00")

            fine_status = Fine.STATUS_PAID if fine_paid_now else Fine.STATUS_UNPAID
            fine_date   = return_date if fine_paid_now else None

            # ── Rule 7: only create fines if auto_fine is enabled ──────────────
            apply_fines = _auto_fine_enabled(library)

            with db_transaction.atomic():
                # ── Lost returned inline — treat as lost + return in one shot ──
                if is_lost:
                    txn.status    = Transaction.STATUS_LOST
                    txn.lost_date = return_date
                else:
                    txn.status = Transaction.STATUS_RETURNED

                txn.return_date      = return_date
                txn.return_condition = condition
                txn.damage_charge    = damage_charge
                txn.return_notes     = return_notes
                txn.returned_to      = request.user.get_full_name() or request.user.username
                # NOTE: fine_paid / fine_paid_date are set AFTER payment
                # is collected on the finance:process_payment screen.
                txn.save()

                # ── Restore / update copy status based on condition ────────────
                book = txn.book
                from books.models import BookCopy as _BookCopy
                copy_to_return = txn.book_copy
                if copy_to_return is not None:
                    try:
                        if is_damaged:
                            copy_to_return.status      = _BookCopy.Status.DAMAGED
                            copy_to_return.returned_at = timezone.now()
                        elif is_lost:
                            copy_to_return.status = _BookCopy.Status.LOST
                        else:
                            copy_to_return.status      = _BookCopy.Status.AVAILABLE
                            copy_to_return.returned_at = timezone.now()
                        copy_to_return.save(update_fields=["status", "returned_at", "updated_at"])
                    except Exception:
                        pass
                elif hasattr(book, "available_copies") and hasattr(book, "total_copies"):
                    # Only update counts manually when no BookCopy row is tracked
                    if is_damaged or is_lost:
                        book.total_copies     = max(0, book.total_copies - 1)
                        book.available_copies = min(book.available_copies, book.total_copies)
                        book.save(update_fields=["total_copies", "available_copies"])
                    else:
                        book.available_copies = min(book.total_copies, book.available_copies + 1)
                        book.save(update_fields=["available_copies"])

                # ── MissingBook record for lost copies ─────────────────────────
                if is_lost:
                    MissingBook.objects.update_or_create(
                        transaction=txn,
                        defaults={
                            "library":        library,
                            "book":           book,
                            "status":         MissingBook.STATUS_LOST,
                            "reported_date":  return_date,
                            "notes":          return_notes,
                            "penalty_amount": damage_charge,
                            "penalty_reason": "lost",
                            "penalty_paid":   False,
                        },
                    )

                # ── Rule 2: fine for late return — always create as UNPAID ──────
                overdue_fine_obj = None
                if overdue_days > 0 and apply_fines:
                    overdue_fine_obj = _upsert_fine(
                        library   = library,
                        txn       = txn,
                        fine_type = Fine.TYPE_OVERDUE,
                        amount    = overdue_fine,
                        status    = Fine.STATUS_UNPAID,
                        paid_date = None,
                    )

                # ── Rule 4: fine for damaged/lost — always create, even at 0 ──
                # When book price is NULL the charge arrives as 0; we still
                # create the Fine so staff can update the amount on the payment
                # screen later.
                charge_fine_obj = None
                if (is_damaged or is_lost) and apply_fines:
                    fine_type_for_charge = Fine.TYPE_LOST if is_lost else Fine.TYPE_DAMAGE
                    charge_fine_obj = _upsert_fine(
                        library   = library,
                        txn       = txn,
                        fine_type = fine_type_for_charge,
                        amount    = damage_charge,
                        status    = Fine.STATUS_UNPAID,
                        paid_date = None,
                    )

                # ── For normal (good/fair) return with fine_paid_now ───────────
                if fine_paid_now and not (is_damaged or is_lost) and apply_fines:
                    Fine.objects.for_library(library).filter(
                        transaction=txn,
                        status=Fine.STATUS_UNPAID,
                    ).update(status=Fine.STATUS_PAID, paid_date=return_date)
                    txn.fine_paid      = True
                    txn.fine_paid_date = return_date
                    txn.save(update_fields=["fine_paid", "fine_paid_date", "updated_at"])

                # ── Rule 6: unblock member if no remaining overdue loans ────────
                member = txn.member
                if not _member_has_overdue_loan(member, library):
                    if getattr(member, "status", "active") == "blocked":
                        try:
                            member.status = "active"
                            member.save(update_fields=["status"])
                        except Exception:
                            pass

            # ── Redirect: damaged/lost → process_payment for collection ────────
            member = txn.member

            from portal.models import PortalNotification
            from portal.services import create_portal_notification

            publish_live_update(
                library.pk,
                "transactions",
                "updated",
                member_id=member.pk,
            )

            return_title = (
                f"Book marked lost: {txn.book.title}"
                if is_lost
                else f"Book returned: {txn.book.title}"
            )

            return_message = (
                f'The library has marked "{txn.book.title}" as lost.'
                if is_lost
                else (
                    f'Your book "{txn.book.title}" has been recorded as returned'
                    + (" in damaged condition." if is_damaged else ".")
                )
            )

            primary_fine = None
            if apply_fines:
                primary_fine = charge_fine_obj or overdue_fine_obj or (
                    Fine.objects.for_library(library)
                    .filter(transaction=txn, status=Fine.STATUS_UNPAID)
                    .order_by("-created_at")
                    .first()
                )

            effective_settlement = (
                settlement_mode
                if settlement_mode in ("pay_now", "pay_later")
                else ("pay_now" if (is_damaged or is_lost) else "pay_later")
            )

            unpaid_total_for_txn = Decimal("0.00")
            if apply_fines and not (fine_paid_now and not (is_damaged or is_lost)):
                unpaid_total_for_txn = sum(
                    (
                        f.amount
                        for f in Fine.objects.for_library(library).filter(
                            transaction=txn, status=Fine.STATUS_UNPAID
                        )
                    ),
                    Decimal("0.00"),
                )

            if unpaid_total_for_txn > Decimal("0.00") and primary_fine and effective_settlement == "pay_later":
                due_txt = (
                    primary_fine.payment_due_date.strftime("%d %b %Y")
                    if getattr(primary_fine, "payment_due_date", None)
                    else ""
                )
                return_message += (
                    f" An unpaid fine of ₹{unpaid_total_for_txn:.2f} has been added to your account"
                    + (f" (due by {due_txt})." if due_txt else ".")
                    + " Open My Fines to Pay Now via Razorpay."
                )
                notif_link = reverse("portal:my_fines")
            else:
                notif_link = (
                    reverse("portal:student_loans")
                    if member.role == "student"
                    else reverse("portal:teacher_loans")
                    if member.role == "teacher"
                    else reverse("portal:member_loans")
                )

            create_portal_notification(
                library=library,
                member=member,
                title=return_title,
                message=return_message,
                notif_type=PortalNotification.TYPE_GENERAL,
                related_book=txn.book,
                link_url=notif_link,
            )

            # ── Next pre-booking & email (always notify even when collecting now) ─
            if not is_damaged and not is_lost:
                try:
                    from portal.services import notify_next_prebooking_for_book
                    notified_pb = notify_next_prebooking_for_book(
                        library, txn.book, request=request, returned_copy=copy_to_return
                    )
                    if notified_pb:
                        messages.info(
                            request,
                            f'Pre-booking alert sent (in-app & email) to {notified_pb.member.full_name} for "{txn.book.title}".',
                        )
                except Exception:
                    pass

            if _member_emails_on(library) and getattr(member, "email", None):
                _send_email("send_book_returned_email", member, txn, overdue_fine)

            if effective_settlement == "pay_now" and primary_fine and not (
                fine_paid_now and not (is_damaged or is_lost)
            ):
                if is_damaged or is_lost:
                    messages.info(
                        request,
                        f'"{txn.book.title}" {"marked Lost" if is_lost else "returned as Damaged"}. '
                        f"Copy removed from inventory. Collect payment below via Cash or Razorpay.",
                    )
                else:
                    messages.info(
                        request,
                        f'"{txn.book.title}" returned with ₹{overdue_fine:.2f} overdue fine. Collect payment below via Cash or Razorpay.',
                    )
                return redirect(
                    reverse("finance:process_payment") + f"?fine_id={primary_fine.fine_id}"
                )

            # ── Success message (normal return / Pay Later) ───────────────────
            if is_lost:
                action_msg = f'"{txn.book.title}" marked as Lost. Copy removed from inventory.'
            elif is_damaged:
                action_msg = f'"{txn.book.title}" returned — copy marked Damaged and removed from inventory.'
            else:
                action_msg = f'"{txn.book.title}" returned successfully.'

            fine_msg = ""
            if apply_fines and (overdue_days > 0 or is_damaged or is_lost):
                if fine_paid_now and not (is_damaged or is_lost):
                    fine_msg += f" Overdue fine ₹{overdue_fine} collected."
                elif unpaid_total_for_txn > Decimal("0.00") and primary_fine:
                    due_note = (
                        f" (Due by {primary_fine.payment_due_date.strftime('%d %b %Y')}; member can Pay Now via Razorpay in their portal.)"
                        if getattr(primary_fine, "payment_due_date", None)
                        else " (Member can Pay Now via Razorpay in their portal.)"
                    )
                    fine_msg += f" Unpaid fine ₹{unpaid_total_for_txn:.2f} recorded for Pay Later{due_note}"

            messages.success(request, action_msg + fine_msg)

            return redirect("transactions:transaction_detail", pk=txn.pk)

    else:
        form = ReturnBookForm(initial={
            "transaction_id": txn.pk,
            "return_date":    today.isoformat(),
        })

    # Preview fine for the return form (grace period applied)
    grace_period_preview = _get_grace_period(library)
    overdue_days_preview = max(
        0,
        txn.compute_overdue_days(reference_date=today, reference_dt=timezone.now()) - grace_period_preview,
    )
    fine_rate_preview    = _get_fine_rate(library, txn)
    fine_preview         = Decimal(overdue_days_preview) * fine_rate_preview

    from subscriptions.features import library_has_feature
    try:
        rules_obj = library.rules
    except Exception:
        rules_obj = None
    fine_due_days = max(0, int(getattr(rules_obj, "fine_due_days", 0) or 0))
    fine_payment_due_date = today + timedelta(days=fine_due_days)
    fine_interest_enabled = bool(
        library_has_feature(library, "fine_interest")
        and getattr(rules_obj, "enable_fine_interest", False)
    )
    fine_interest_rate = getattr(rules_obj, "fine_interest_rate", Decimal("0.00"))
    fine_interest_basis = getattr(rules_obj, "fine_interest_basis", "monthly")

    return render(request, "transactions/return_book.html", {
        "transaction":            txn,
        "form":                   form,
        "today":                  today,
        "overdue_days":           overdue_days_preview,
        "fine_preview":           fine_preview,
        "fine_rate_per_day":      fine_rate_preview,
        "book_price":             txn.book.price,
        "fine_due_days":          fine_due_days,
        "fine_payment_due_date":  fine_payment_due_date,
        "fine_interest_enabled":  fine_interest_enabled,
        "fine_interest_rate":     fine_interest_rate,
        "fine_interest_basis":    fine_interest_basis,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 5. Renew Book
# ─────────────────────────────────────────────────────────────────────────────
#
# RULES ENFORCED:
#   ✔ Member active and not blocked (Rule 6)
#   ✔ Member has no OTHER overdue loans besides this one (Rule 5)
#   ✔ Renewal count < max_renewal_count
#   ✔ No unpaid Fine rows on this transaction  (Fine table = authoritative)
#   ✔ Late renewal (renewal_date > due_date) → Fine(TYPE_OVERDUE) created
#     BEFORE extending the due_date — only if auto_fine is ON (Rule 7)
#
# NOTE: txn.fine_amount is a @property (overdue_days × rate). It must NOT
# be used as the fine check — it ignores payments. We only query Fine table.
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def renew_book(request, pk):
    if request.method != "POST":
        return redirect("transactions:transaction_detail", pk=pk)

    library   = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    want_json = _wants_json(request)

    txn = get_object_or_404(
        Transaction.objects.for_library(library).select_related("member", "book"),
        pk=pk,
    )

    def _error(msg, extra=None):
        if want_json:
            payload = {"ok": False, "error": msg}
            if extra:
                payload.update(extra)
            return JsonResponse(payload, status=400)
        messages.error(request, msg)
        return redirect("transactions:transaction_detail", pk=pk)

    # ── Rule: renewals must be enabled in library settings ────────────────────
    if not _renewal_allowed(library):
        return _error("Book renewals are currently disabled by the library administrator.")

    # ── Guard: only active loans ───────────────────────────────────────────────
    if txn.status not in (Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE, Transaction.STATUS_OVERDUE_SETTLED):
        return _error(
            f"Only issued or overdue loans can be renewed. "
            f"Current status: {txn.get_status_display()}."
        )

    # ── Rule 6: member must not be blocked ────────────────────────────────────
    member = txn.member
    if _member_is_blocked(member):
        return _error(
            f"Cannot renew — {member.first_name} {member.last_name}'s account "
            f"is blocked. They must return all overdue books first."
        )

    # ── Rule: member active ────────────────────────────────────────────────────
    if getattr(member, "status", "active") != "active":
        return _error(
            f"Cannot renew — {member.first_name} {member.last_name}'s account is "
            f"not active (status: {member.get_status_display()})."
        )

    # ── Rule 5: member must not have OTHER overdue loans ──────────────────────
    other_overdue = Transaction.objects.for_library(library).filter(
        member=member,
        status=Transaction.STATUS_OVERDUE,
    ).exclude(pk=txn.pk).exists()
    if other_overdue:
        return _error(
            f"Cannot renew — {member.first_name} {member.last_name} has other "
            f"overdue books. They must return all overdue loans first."
        )

    # ── Rule: renewal limit ────────────────────────────────────────────────────
    max_renewals = _get_max_renewals(library)
    if txn.renewal_count >= max_renewals:
        return _error(
            f"Cannot renew — renewal limit of {max_renewals} already reached.",
            {"renewal_count": txn.renewal_count, "max_renewals": max_renewals},
        )

    # ── Rule: no unpaid fine (Fine table is authoritative) ────────────────────
    has_fine, fine_total = _has_unpaid_fine(txn, library)
    if has_fine:
        return _error(
            f"Cannot renew — this loan has an unpaid fine of ₹{fine_total}. "
            "Please clear the fine before renewing.",
            {"fine_amount": str(fine_total)},
        )

    # ── Rule: late renewal → create overdue Fine BEFORE extending due_date ─────
    today        = date.today()
    fine_rate    = _get_fine_rate(library, txn)
    grace_period = _get_grace_period(library)
    overdue_days = max(
        0,
        txn.compute_overdue_days(reference_date=today, reference_dt=timezone.now()) - grace_period,
    )
    new_due_date, new_due_at = compute_due_schedule(today, txn.loan_duration_days, library=library)

    with db_transaction.atomic():
        # ── Rule 7: only apply late fine if auto_fine is enabled ──────────────
        late_fine_created = None
        if overdue_days > 0 and _auto_fine_enabled(library):
            late_fine_amount  = Decimal(overdue_days) * fine_rate
            existing_overdue  = Fine.objects.filter(
                library=library, transaction=txn, fine_type=Fine.TYPE_OVERDUE
            ).order_by("-created_at").first()
            if existing_overdue and existing_overdue.status == Fine.STATUS_UNPAID:
                existing_overdue.amount = late_fine_amount
                existing_overdue.save(update_fields=["amount", "updated_at"])
                late_fine_created = existing_overdue
            elif not existing_overdue:
                late_fine_created = Fine.objects.create(
                    library     = library,
                    transaction = txn,
                    fine_type   = Fine.TYPE_OVERDUE,
                    amount      = late_fine_amount,
                    status      = Fine.STATUS_UNPAID,
                )
            else:
                # Overdue fine was already settled; record additional late charge as TYPE_OTHER
                late_fine_created = Fine.objects.create(
                    library     = library,
                    transaction = txn,
                    fine_type   = Fine.TYPE_OTHER,
                    amount      = late_fine_amount,
                    status      = Fine.STATUS_UNPAID,
                )

        # Extend the loan
        txn.renewal_count    += 1
        txn.due_date          = new_due_date
        txn.due_at            = new_due_at
        txn.fine_rate_per_day = fine_rate        # refresh from live rule
        txn.status            = Transaction.STATUS_ISSUED   # clear overdue flag
        txn.save(update_fields=[
            "renewal_count", "due_date", "due_at", "fine_rate_per_day", "status", "updated_at",
        ])

    msg = (
        f'Loan renewed. New due date: {new_due_date.strftime("%d %B %Y")} '
        f'(renewal {txn.renewal_count}/{max_renewals}).'
    )
    if late_fine_created:
        msg += (
            f" An overdue fine of ₹{late_fine_created.amount} "
            f"({overdue_days} day(s) late) has been applied."
        )

    from portal.models import PortalNotification
    from portal.services import create_portal_notification

    create_portal_notification(
        library=library,
        member=member,
        title=f"Loan renewed: {txn.book.title}",
        message=(
            f'Your loan for "{txn.book.title}" has been renewed. '
            f"Your new due date is {new_due_date.strftime('%d %b %Y')}."
        ),
        notif_type=PortalNotification.TYPE_GENERAL,
        related_book=txn.book,
        link_url=(
            reverse("portal:student_loans")
            if member.role == "student"
            else reverse("portal:teacher_loans")
            if member.role == "teacher"
            else reverse("portal:member_loans")
        ),
    )

    publish_live_update(
        library.pk,
        "transactions",
        "updated",
        member_id=member.pk,
    )

    if _member_emails_on(library) and getattr(member, "email", None):
        _send_email(
            "send_book_renewed_email",
            member,
            txn,
            late_fine_created.amount if late_fine_created else None,
        )

    if want_json:
        return JsonResponse({
            "ok":               True,
            "message":          msg,
            "new_due_date":     new_due_date.isoformat(),
            "renewal_count":    txn.renewal_count,
            "max_renewals":     max_renewals,
            "late_fine_amount": str(late_fine_created.amount) if late_fine_created else "0.00",
        })

    messages.success(request, msg)

    return redirect("transactions:transaction_detail", pk=pk)


# ─────────────────────────────────────────────────────────────────────────────
# 6. Overdue List
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def overdue_list(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    _sync_overdue_if_stale(library)

    qs = (
        Transaction.objects.for_library(library)
        .filter(status=Transaction.STATUS_OVERDUE)
        .select_related("member", "book")
    )

    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(
            Q(member__first_name__icontains=q)
            | Q(member__last_name__icontains=q)
            | Q(book__title__icontains=q)
        )

    severity = request.GET.get("severity", "")
    today    = date.today()
    if severity == "mild":
        qs = qs.filter(due_date__gte=today - timedelta(days=7))
    elif severity == "moderate":
        qs = qs.filter(
            due_date__range=(today - timedelta(days=30), today - timedelta(days=8))
        )
    elif severity == "severe":
        qs = qs.filter(due_date__lt=today - timedelta(days=30))

    overdue_transactions = list(qs.order_by("due_date"))

    sort = request.GET.get("sort", "")
    if sort == "overdue_days":
        overdue_transactions.sort(key=lambda t: t.overdue_days)
    elif sort == "-fine_amount":
        overdue_transactions.sort(key=lambda t: t.fine_amount, reverse=True)
    else:
        overdue_transactions.sort(key=lambda t: t.overdue_days, reverse=True)

    total_fine = sum(t.fine_amount for t in overdue_transactions)

    return render(request, "transactions/overdue_list.html", {
        "overdue_transactions": overdue_transactions,
        "total_fine":           total_fine,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 7. Fine List
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def fine_list(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    from transactions.fine_sync import sync_fine_interest_for_library
    sync_fine_interest_for_library(library, Fine=Fine)
    qs = (
        Fine.objects.for_library(library)
        .select_related("transaction__member", "transaction__book")
        .prefetch_related("payments")
    )

    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(
            Q(fine_id__icontains=q)
            | Q(payment_ref__icontains=q)
            | Q(payments__gateway_payment_id__icontains=q)
            | Q(transaction__member__first_name__icontains=q)
            | Q(transaction__member__last_name__icontains=q)
            | Q(transaction__member__member_id__icontains=q)
            | Q(transaction__transaction_id__icontains=q)
        ).distinct()

    status = request.GET.get("status", "").strip()
    if status in (Fine.STATUS_UNPAID, Fine.STATUS_PAID, Fine.STATUS_WAIVED):
        qs = qs.filter(status=status)

    fine_type = request.GET.get("type", "").strip()
    if fine_type in (Fine.TYPE_OVERDUE, Fine.TYPE_LOST, Fine.TYPE_DAMAGE):
        qs = qs.filter(fine_type=fine_type)

    def _safe_fine_date(val):
        try:
            return date.fromisoformat(str(val).strip()) if val else None
        except (ValueError, TypeError):
            return None

    date_from = _safe_fine_date(request.GET.get("date_from", ""))
    date_to   = _safe_fine_date(request.GET.get("date_to",   ""))
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    base = Fine.objects.for_library(library)

    def _agg(subqs):
        return subqs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    total_fine       = _agg(base)
    total_fine_count = base.count()
    unpaid_qs        = base.filter(status=Fine.STATUS_UNPAID)
    unpaid_fine      = _agg(unpaid_qs)
    unpaid_count     = unpaid_qs.count()
    paid_qs          = base.filter(status=Fine.STATUS_PAID)
    paid_fine        = _agg(paid_qs)
    paid_count       = paid_qs.count()
    waived_qs        = base.filter(status=Fine.STATUS_WAIVED)
    waived_fine      = _agg(waived_qs)
    waived_count     = waived_qs.count()

    paginator = Paginator(qs.order_by("-created_at"), 25)
    fines     = paginator.get_page(request.GET.get("page", 1))
    from finance.models import Payment as _FinePayment
    for f_obj in fines:
        txn_ref = ""
        if f_obj.status == Fine.STATUS_PAID:
            paid_payment = next(
                (p for p in f_obj.payments.all() if p.status == _FinePayment.STATUS_SUCCESS),
                None,
            )
            if paid_payment is not None:
                txn_ref = (
                    paid_payment.gateway_payment_id
                    or paid_payment.receipt_number
                    or f_obj.payment_ref
                    or ""
                )
            else:
                txn_ref = f_obj.payment_ref or ""
        f_obj.gateway_txn_id = txn_ref

    return render(request, "transactions/fine_list.html", {
        "fines":            fines,
        "total_fine":       total_fine,
        "total_fine_count": total_fine_count,
        "unpaid_fine":      unpaid_fine,
        "unpaid_count":     unpaid_count,
        "paid_fine":        paid_fine,
        "paid_count":       paid_count,
        "waived_fine":      waived_fine,
        "waived_count":     waived_count,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 8. Mark Fine Paid  (POST only)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def mark_fine_paid(request, pk=None):
    if request.method != "POST":
        return redirect("transactions:fine_list")

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    form    = MarkFinePaidForm(request.POST)

    if form.is_valid():
        from django.utils.http import url_has_allowed_host_and_scheme
        cd   = form.cleaned_data
        raw_fid = str(cd["fine_id"]).strip()
        fine_qs = Fine.objects.for_library(library).select_related("transaction")
        if raw_fid.isdigit():
            fine = get_object_or_404(fine_qs, pk=int(raw_fid))
        else:
            fine = get_object_or_404(fine_qs, fine_id=raw_fid)
        # ── Rule: partial payments require the toggle to be ON ──────────────
        payment_amount = cd.get("payment_amount", None)
        is_partial = (
            payment_amount is not None
            and payment_amount < fine.amount
        )
        if is_partial and not _partial_payment_allowed(library):
            messages.error(
                request,
                f"Partial payment of ₹{payment_amount} is not allowed. "
                "Enable partial payments in Settings → Fine & Loans → Allow Partial Payment, "
                f"or pay the full amount of ₹{fine.amount}.",
            )
            nxt = request.POST.get("next", "")
            if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
                return redirect(nxt)
            return redirect(reverse("transactions:fine_list"))

        if fine.status == Fine.STATUS_UNPAID:
            with db_transaction.atomic():
                fine.mark_paid(
                    method=cd["payment_method"],
                    ref=cd.get("payment_ref", ""),
                )
                if fine.transaction_id:
                    txn_fresh = Transaction.objects.select_related("member").get(
                        pk=fine.transaction_id
                    )
                    _reset_overdue_after_fine_settled(txn_fresh, library)
            messages.success(request, f"Fine of ₹{fine.amount} marked as paid.")
            _member = fine.transaction.member if fine.transaction and hasattr(fine.transaction, "member") else None
            if _member and _member_emails_on(library) and getattr(_member, "email", None):
                _send_email("send_fine_paid_email", _member, fine, fine.transaction)
        else:
            messages.warning(request, "Fine is already paid.")
    else:
        messages.error(request, "Invalid form submission.")

    from django.utils.http import url_has_allowed_host_and_scheme
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(reverse("transactions:fine_list"))


# ─────────────────────────────────────────────────────────────────────────────
# 9. Missing / Lost Books  (was 10)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def missing_books(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    qs = (
        MissingBook.objects.for_library(library)
        .select_related("transaction__member", "book")
    )

    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(
            Q(book__title__icontains=q)
            | Q(book__isbn__icontains=q)
            | Q(transaction__member__first_name__icontains=q)
            | Q(transaction__member__last_name__icontains=q)
        )

    status = request.GET.get("status", "").strip()
    if status in (MissingBook.STATUS_MISSING, MissingBook.STATUS_LOST, MissingBook.STATUS_RECOVERED):
        qs = qs.filter(status=status)

    penalty = request.GET.get("penalty", "").strip()
    if penalty == "pending":
        qs = qs.filter(penalty_amount__gt=0, penalty_paid=False)
    elif penalty == "paid":
        qs = qs.filter(penalty_paid=True)

    base            = MissingBook.objects.for_library(library)
    lost_count      = base.filter(status=MissingBook.STATUS_LOST).count()
    missing_count   = base.filter(status=MissingBook.STATUS_MISSING).count()
    recovered_count = base.filter(status=MissingBook.STATUS_RECOVERED).count()
    total_penalty   = base.aggregate(t=Sum("penalty_amount"))["t"] or Decimal("0.00")

    return render(request, "transactions/missing_books.html", {
        "missing_books":   qs.order_by("-created_at"),
        "lost_count":      lost_count,
        "missing_count":   missing_count,
        "recovered_count": recovered_count,
        "total_penalty":   total_penalty,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 11. Mark Lost  (POST only)
# ─────────────────────────────────────────────────────────────────────────────
#
# RULE: Book lost → Fine(TYPE_LOST) created automatically
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def mark_lost(request, pk=None):
    if request.method != "POST":
        return redirect("transactions:missing_books")

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    form    = MarkLostForm(request.POST)

    if not form.is_valid():
        messages.error(request, "Invalid submission.")
        return redirect("transactions:missing_books")

    txn = get_object_or_404(
        Transaction.objects.for_library(library).select_related("book"),
        pk=form.cleaned_data["transaction_id"],
    )

    if txn.status == Transaction.STATUS_RETURNED:
        messages.error(request, "Cannot mark a returned transaction as lost.")
        return redirect("transactions:missing_books")
    if txn.status == Transaction.STATUS_LOST:
        messages.info(request, "This transaction is already marked as lost.")
        return redirect("transactions:missing_books")

    with db_transaction.atomic():
        fine_paid_now  = form.cleaned_data.get("fine_paid_now", False)
        raw_book_price = form.cleaned_data.get("book_price")
        penalty_amount = raw_book_price if raw_book_price is not None else (txn.fine_amount or Decimal("0.00"))

        txn.status    = Transaction.STATUS_LOST
        txn.lost_date = date.today()
        txn.notes     = form.cleaned_data.get("notes", "")
        if fine_paid_now:
            txn.fine_paid      = True
            txn.fine_paid_date = date.today()
        txn.save(update_fields=["status", "lost_date", "notes", "fine_paid", "fine_paid_date", "updated_at"])

        book = txn.book

        # Mark the linked physical copy as lost (blocks re-issue)
        from books.models import BookCopy as _BookCopy
        if txn.book_copy_id:
            copy_to_lose = txn.book_copy
            copy_to_lose.status = _BookCopy.Status.LOST
            copy_to_lose.save(update_fields=["status", "updated_at"])

        missing_obj, _ = MissingBook.objects.update_or_create(
            transaction=txn,
            defaults={
                "library":        library,
                "book":           book,
                "status":         MissingBook.STATUS_LOST,
                "reported_date":  date.today(),
                "notes":          form.cleaned_data.get("notes", ""),
                "penalty_amount": penalty_amount,
                "penalty_reason": form.cleaned_data.get("reason", "lost"),
                "penalty_paid":   fine_paid_now,
            },
        )

        # ── Rule 4/7: fine for lost book (only if auto_fine enabled) ──────────
        if _auto_fine_enabled(library) and penalty_amount > Decimal("0.00"):
            fine_obj, created = Fine.objects.get_or_create(
                library     = library,
                transaction = txn,
                fine_type   = Fine.TYPE_LOST,
                defaults    = {
                    "amount":    penalty_amount,
                    "status":    Fine.STATUS_PAID if fine_paid_now else Fine.STATUS_UNPAID,
                    "paid_date": date.today() if fine_paid_now else None,
                },
            )
            if not created and fine_obj.status == Fine.STATUS_UNPAID:
                fine_obj.amount = penalty_amount
                update_cols = ["amount", "updated_at"]
                if fine_paid_now:
                    fine_obj.status    = Fine.STATUS_PAID
                    fine_obj.paid_date = date.today()
                    update_cols += ["status", "paid_date"]
                fine_obj.save(update_fields=update_cols)

            # Also sweep any other unpaid fines on this txn if paying now
            if fine_paid_now:
                Fine.objects.for_library(library).filter(
                    transaction=txn,
                    status=Fine.STATUS_UNPAID,
                ).exclude(fine_type=Fine.TYPE_LOST).update(
                    status=Fine.STATUS_PAID, paid_date=date.today()
                )

    paid_msg = f" Penalty of ₹{penalty_amount} collected." if fine_paid_now else f" Penalty of ₹{penalty_amount} recorded (unpaid)."
    messages.success(request, f'"{txn.book.title}" marked as lost. Copy removed from inventory.' + paid_msg)

    # ── Email: book marked lost notification ───────────────────────────────────
    _member = txn.member if hasattr(txn, "member") else None
    if _member and _member_emails_on(library) and getattr(_member, "email", None):
        _send_email("send_book_lost_email", _member, txn, penalty_amount=penalty_amount)

    return redirect("transactions:missing_books")


# ─────────────────────────────────────────────────────────────────────────────
# 12. Mark Recovered  (POST only)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def mark_recovered(request, pk):
    if request.method != "POST":
        return redirect("transactions:missing_books")

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    missing = get_object_or_404(
        MissingBook.objects.for_library(library).select_related("book"),
        pk=pk,
    )

    if missing.status == MissingBook.STATUS_RECOVERED:
        messages.info(request, "Book is already marked as recovered.")
        return redirect("transactions:missing_books")

    with db_transaction.atomic():
        missing.status = MissingBook.STATUS_RECOVERED
        missing.save(update_fields=["status", "updated_at"])

        if missing.transaction_id and missing.transaction.status == Transaction.STATUS_LOST:
            txn = missing.transaction
            txn.status = Transaction.STATUS_RETURNED
            txn.return_date = txn.return_date or date.today()
            txn.save(update_fields=["status", "return_date", "updated_at"])
            if txn.book_copy:
                from books.models import BookCopy as _BC
                txn.book_copy.status = _BC.Status.AVAILABLE
                txn.book_copy.returned_at = timezone.now()
                txn.book_copy.save(update_fields=["status", "returned_at", "updated_at"])
            else:
                book = missing.book
                book.total_copies += 1
                book.available_copies += 1
                book.save(update_fields=["total_copies", "available_copies"])
            try:
                from portal.services import notify_next_prebooking_for_book
                notify_next_prebooking_for_book(library, missing.book, request=request)
            except Exception:
                pass

    messages.success(request, f'"{missing.book.title}" marked as recovered.')
    return redirect("transactions:missing_books")


# ─────────────────────────────────────────────────────────────────────────────
# 13. Add / Update Penalty  (POST only)
# ─────────────────────────────────────────────────────────────────────────────
#
# RULE: Book lost → Fine(TYPE_LOST) upserted with the confirmed penalty amount
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def add_penalty(request, pk=None):
    if request.method != "POST":
        return redirect("transactions:missing_books")

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    form    = AddPenaltyForm(request.POST)

    if not form.is_valid():
        messages.error(request, "Invalid penalty form.")
        return redirect("transactions:missing_books")

    cd      = form.cleaned_data
    if pk is not None and int(cd["missing_id"]) != int(pk):
        messages.error(request, "Invalid missing-book record reference.")
        return redirect("transactions:missing_books")
    missing = get_object_or_404(MissingBook.objects.for_library(library), pk=cd["missing_id"])
    if missing.penalty_paid:
        messages.warning(request, "Cannot modify the penalty after it has already been paid.")
        return redirect("transactions:missing_books")

    with db_transaction.atomic():
        missing.penalty_amount = cd["penalty_amount"]
        missing.penalty_reason = cd["penalty_reason"]
        if cd.get("notes"):
            missing.notes = cd["notes"]
        missing.save(update_fields=["penalty_amount", "penalty_reason", "notes", "updated_at"])

        # ── Rule: upsert Fine(TYPE_LOST) without overwriting already-paid status ──
        existing_lost = Fine.objects.filter(
            library=library, transaction=missing.transaction, fine_type=Fine.TYPE_LOST
        ).first()
        if existing_lost:
            if existing_lost.status == Fine.STATUS_UNPAID:
                existing_lost.amount = cd["penalty_amount"]
                existing_lost.save(update_fields=["amount", "updated_at"])
        else:
            Fine.objects.create(
                library=library,
                transaction=missing.transaction,
                fine_type=Fine.TYPE_LOST,
                amount=cd["penalty_amount"],
                status=Fine.STATUS_UNPAID,
            )

    messages.success(request, f"Penalty of ₹{cd['penalty_amount']} applied.")

    # ── Email: fine applied notification ──────────────────────────────────────
    if _member_emails_on(library):
        try:
            _txn    = missing.transaction
            _member = _txn.member if hasattr(_txn, "member") else None
            _fine   = Fine.objects.for_library(library).filter(
                transaction=_txn, fine_type=Fine.TYPE_LOST
            ).order_by("-created_at").first()
            if _member and _fine and getattr(_member, "email", None):
                _send_email("send_fine_created_email", _member, _fine, _txn)
        except Exception:
            pass

    return redirect("transactions:missing_books")


# ─────────────────────────────────────────────────────────────────────────────
# 14. Member Search API  (AJAX / JSON)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def member_search_api(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    from members.models import Member

    q  = request.GET.get("q", "").strip()
    qs = Member.objects.filter(owner=owner, status="active")
    if q:
        qs = qs.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(member_id__icontains=q)
            | Q(email__icontains=q)
        )

    members_list = list(qs.order_by("first_name", "last_name")[:20])

    active_counts = {
        row["member_id"]: row["cnt"]
        for row in Transaction.objects.for_library(library).filter(
            member__in=members_list,
            status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE),
        ).values("member_id").annotate(cnt=Count("id"))
    }

    def _photo_url(member):
        for _f in ("photo", "profile_photo", "avatar", "profile_picture", "image", "profile_image"):
            _v = getattr(member, _f, None)
            if _v:
                try:
                    if hasattr(_v, "name") and _v.name:
                        return request.build_absolute_uri(_v.url)
                except Exception:
                    pass
        try:
            return request.build_absolute_uri(reverse("transactions:member_photo_image", args=[member.pk]))
        except Exception:
            return None

    results = [
        {
            "id":           m.pk,
            "name":         f"{m.first_name} {m.last_name}".strip(),
            "member_id":    m.member_id,
            "active_loans": active_counts.get(m.pk, 0),
            "borrow_limit": _get_borrow_limit(library, m),
            "photo_url":    _photo_url(m),
        }
        for m in members_list
    ]
    return JsonResponse({"results": results})


# ─────────────────────────────────────────────────────────────────────────────
# 15. Book Search API  (AJAX / JSON)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def book_search_api(request):
    try:
        library = _get_library_or_404(request)
        guard = _require_active_subscription(request, library)
        if guard: return guard
        owner   = library.user

        from books.models import Book, BookCopy as _BookCopy

        q = request.GET.get("q", "").strip()

        if q:
            matching_pks = (
                _BookCopy.objects
                .filter(book__owner=owner, status="available", copy_id__icontains=q)
                .values_list("book_id", flat=True).distinct()
            )
            qs = Book.objects.filter(owner=owner, available_copies__gt=0, pk__in=matching_pks)
        else:
            qs = Book.objects.filter(owner=owner, available_copies__gt=0)

        results = []
        for b in qs.order_by("title")[:20]:
            copy_filter = {"book": b, "status": "available"}
            if q:
                copy_filter["copy_id__icontains"] = q
            copy_ids = list(
                _BookCopy.objects.filter(**copy_filter)
                .values_list("copy_id", flat=True).order_by("copy_id")[:10]
            )
            results.append({
                "id":               b.pk,
                "title":            b.title,
                "author":           b.author,
                "isbn":             getattr(b, "isbn", "") or "",
                "book_id":          getattr(b, "book_id", "") or "",
                "available_copies": b.available_copies,
                "copy_ids":         copy_ids,
            })
        return JsonResponse({"results": results})

    except Exception:
        import logging, traceback
        logging.getLogger("transactions.views").error("book_search_api: %s", traceback.format_exc())
        return JsonResponse({"results": [], "error": "Unable to search books right now."}, status=500)


# ─────────────────────────────────────────────────────────────────────────────
# 16. Member Lookup  (AJAX / JSON)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def member_suggestions_api(request):
    """
    Autocomplete endpoint — returns up to 10 members whose member_id,
    first_name, or last_name contains the query string (case-insensitive).
    Called on every keystroke in the Member ID field.
    """
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    from members.models import Member

    q = request.GET.get("q", "").strip()
    if not q:
        return JsonResponse({"results": []})

    # Evaluate queryset into a list so we can reuse it without a second DB hit
    members = list(
        Member.objects.filter(owner=owner).filter(
            Q(member_id__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
        ).order_by("member_id")[:10]
    )

    if not members:
        return JsonResponse({"results": []})

    # Bulk unpaid fine totals — keyed by member PK
    member_pks = [m.pk for m in members]
    fine_totals = {
        row["transaction__member_id"]: row["total"]
        for row in Fine.objects.for_library(library)
        .filter(transaction__member_id__in=member_pks, status=Fine.STATUS_UNPAID)
        .values("transaction__member_id")
        .annotate(total=Sum("amount", output_field=_DF()))
    }

    def _suggestion_photo_url(member):
        if getattr(member, "photo", None):
            try:
                return request.build_absolute_uri(
                    reverse("transactions:member_photo_image", args=[member.pk])
                )
            except Exception:
                pass
        return None

    results = [
        {
            "member_id": m.member_id,
            "name":      f"{m.first_name} {m.last_name}".strip(),
            "status":    m.status,
            "total_due": str(fine_totals.get(m.pk, Decimal("0.00"))),
            "photo_url": _suggestion_photo_url(m),
        }
        for m in members
    ]

    return JsonResponse({"results": results})


@login_required
def member_lookup_api(request):
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    from members.models import Member

    raw_id = request.GET.get("member_id", "").strip().upper()
    if not raw_id:
        return JsonResponse({"found": False, "error": "No member_id supplied."})

    try:
        member = Member.objects.get(member_id=raw_id, owner=owner)
    except Member.DoesNotExist:
        return JsonResponse({"found": False, "error": f'Member ID "{raw_id}" not found.'})

    borrow_limit = _get_borrow_limit(library, member)
    active_loans = (
        Transaction.objects.for_library(library)
        .filter(member=member, status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE))
        .count()
    )
    total_due = (
        Fine.objects.for_library(library)
        .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
        .aggregate(t=Sum("amount", output_field=_DF()))["t"] or Decimal("0.00")
    )
    slots = max(0, borrow_limit - active_loans) if borrow_limit else -1

    # photo is a raw BLOB — use member_photo_image route only when data exists
    photo_url = None
    if getattr(member, "photo", None):
        try:
            photo_url = request.build_absolute_uri(
                reverse("transactions:member_photo_image", args=[member.pk])
            )
        except Exception:
            pass

    # Department/course are optional in general libraries and are shown only
    # when present. Active loan count and available slots are the borrowing
    # summary used by the issue page.
    department = getattr(getattr(member, "department", None), "name", "") or ""
    course = getattr(getattr(member, "course", None), "name", "") or ""

    return JsonResponse({
        "found":        True,
        "pk":           member.pk,
        "member_id":    member.member_id,
        "name":         f"{member.first_name} {member.last_name}".strip(),
        "role":         member.get_role_display() if hasattr(member, "get_role_display") else "",
        "email":        member.email or "",
        "status":       member.status,
        "department":   department,
        "course":       course,
        "active_loans": active_loans,
        "borrow_limit": borrow_limit,
        "slots":        slots,
        "total_due":    str(total_due),
        "photo_url":    photo_url,
    })


# ─────────────────────────────────────────────────────────────────────────────
# 17. Book Lookup  (AJAX / JSON)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def book_lookup_api(request):
    import traceback
    try:
        library = _get_library_or_404(request)
        guard = _require_active_subscription(request, library)
        if guard: return guard
        owner   = library.user

        from books.models import Book, BookCopy

        raw_id = "".join((request.GET.get("book_id", "") or "").split()).upper()
        if not raw_id:
            return JsonResponse({"found": False, "error": "No book_id supplied."})

        try:
            copy = BookCopy.objects.select_related("book").get(copy_id__iexact=raw_id, book__owner=owner)
        except BookCopy.DoesNotExist:
            return JsonResponse({"found": False, "error": f'Book copy ID "{raw_id}" not found.'})
        except Exception:
            import logging
            logging.getLogger("transactions.views").exception("book_lookup_api copy lookup failed")
            return JsonResponse({"found": False, "error": "Could not look up that copy ID."}, status=500)

        book = copy.book

        try:
            available_copies = BookCopy.objects.filter(book=book, status="available").count()
            total_copies     = BookCopy.objects.filter(book=book).count()
        except Exception:
            available_copies = getattr(book, "available_copies", 0) or 0
            total_copies     = getattr(book, "total_copies", available_copies) or available_copies

        try:
            category_name = book.category.name if getattr(book, "category_id", None) else ""
        except Exception:
            category_name = ""

        cover_url = None
        try:
            if getattr(book, "cover_image", None):
                cover_url = request.build_absolute_uri(
                    reverse("transactions:book_cover_image", args=[book.pk])
                )
        except Exception:
            pass

        return JsonResponse({
            "found":            True,
            "pk":               book.pk,
            "copy_pk":          copy.pk,
            "book_id":          raw_id,
            "title":            getattr(book, "title",  "") or "",
            "author":           getattr(book, "author", "") or "",
            "isbn":             getattr(book, "isbn",   "") or "",
            "available_copies": available_copies,
            "total_copies":     total_copies,
            "category":         category_name,
            "cover_url":        cover_url,
            "copy_status":      getattr(copy, "status",    ""),
            "copy_condition":   getattr(copy, "condition", ""),
            "shelf_location":   getattr(book, "shelf_location", "") or "",
        })

    except Exception:
        import logging
        logging.getLogger("transactions.views").error(
            "book_lookup_api: %s", traceback.format_exc()
        )
        return JsonResponse(
            {"found": False, "error": "Unable to look up book right now."},
            status=500,
        )


# ─────────────────────────────────────────────────────────────────────────────
# 18. Book Cover Image  (serves BLOB by book PK)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def book_cover_image(request, pk):
    """
    Serve the cover image BLOB for a book identified by its PK.

    Owner is resolved via library.user (same pattern as every other view)
    so staff / superuser accounts that are the library admin still match.
    Returns 404 when the book has no cover — the <img> onerror handler
    in the template then shows the letter-initial fallback.
    """
    from books.models import Book

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    book = get_object_or_404(Book, pk=pk, owner=owner)

    raw = book.cover_image
    if not raw:
        raise Http404("No cover image.")

    image_bytes = bytes(raw)
    if not image_bytes:
        raise Http404("Cover image is empty.")

    mime     = (getattr(book, "cover_mime_type", None) or "image/jpeg").strip() or "image/jpeg"
    response = HttpResponse(image_bytes, content_type=mime)
    response["Cache-Control"] = "private, max-age=3600"
    return response


# ─────────────────────────────────────────────────────────────────────────────
# 18a. Book Cover by Copy ID
#      GET /transactions/api/book-cover/copy/<copy_id>/
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def book_cover_by_copy_id(request, copy_id):
    """
    Resolve a BookCopy.copy_id → Book → cover BLOB and serve it.
    """
    from books.models import BookCopy

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    try:
        copy = (
            BookCopy.objects
            .select_related("book")
            .get(copy_id=copy_id.strip().upper(), book__owner=owner)
        )
    except BookCopy.DoesNotExist:
        raise Http404(f"Copy ID '{copy_id}' not found.")

    book        = copy.book
    raw         = book.cover_image
    if not raw:
        raise Http404("This book has no cover image.")
    image_bytes = bytes(raw)
    if not image_bytes:
        raise Http404("Cover image is empty.")
    mime        = (getattr(book, "cover_mime_type", None) or "image/jpeg").strip() or "image/jpeg"
    response    = HttpResponse(image_bytes, content_type=mime)
    response["Cache-Control"] = "private, max-age=3600"
    return response

# ─────────────────────────────────────────────────────────────────────────────
# 19. Member Photo  (serves BLOB by member PK)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def member_photo_image(request, pk):
    """
    Serve the photo BLOB for a member identified by PK.
    photo_mime_type column is used when present, falls back to image/jpeg.
    Returns 404 when the member has no photo so the frontend initial-avatar
    fallback renders instead of a broken <img>.
    """
    from members.models import Member

    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard: return guard
    owner   = library.user

    member = get_object_or_404(Member, pk=pk, owner=owner)

    raw = getattr(member, "photo", None)
    if not raw:
        raise Http404("No photo.")

    image_bytes = bytes(raw)
    if not image_bytes:
        raise Http404("Photo is empty.")

    mime = (getattr(member, "photo_mime_type", None) or "image/jpeg").strip() or "image/jpeg"
    response = HttpResponse(image_bytes, content_type=mime)
    response["Cache-Control"] = "private, max-age=3600"
    return response
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from django.http import HttpResponse
from .models import Transaction


@login_required
def export_transactions_excel(request):
    library = _get_library_or_404(request)
    guard = _require_plan_feature(request, library, "export", "Excel Export")
    if guard: return guard

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Transactions"

    headers = [
        "Transaction ID",
        "Member",
        "Book",
        "Issue Date",
        "Due Date",
        "Return Date",
        "Status",
        "Days Borrowed",
        "Overdue Days",
        "Fine Amount",
        "Damage Charge",
        "Fine Paid",
        "Issued By",
        "Returned To",
    ]

    # Header Style
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center")

    sheet.append(headers)

    for col in range(1, len(headers) + 1):
        cell = sheet.cell(row=1, column=col)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align

    transactions = Transaction.objects.for_library(library).select_related("member", "book")

    row = 2
    for t in transactions:

        # Fine paid logic
        if t.status == "issued" or t.fine_amount == 0:
            fine_status = ""
        else:
            fine_status = "✔" if t.fine_paid else "❌"

        def _safe_xl(val):
            s = "" if val is None else str(val)
            return ("'" + s) if s and s[0] in ("=", "+", "-", "@", "\t", "\r") else s

        sheet.append([
            _safe_xl(t.transaction_id),
            _safe_xl(t.member),
            _safe_xl(t.book),
            t.issue_date,
            t.due_date,
            t.return_date,
            t.status,
            t.days_borrowed,
            t.overdue_days,
            float(t.fine_amount),
            float(t.damage_charge),
            fine_status,
            _safe_xl(t.issued_by),
            _safe_xl(t.returned_to),
        ])

        # STATUS COLOR
        status_cell = sheet.cell(row=row, column=7)

        if t.status == "returned":
            status_cell.font = Font(color="00B050", bold=True)  # green
        elif t.status == "lost":
            status_cell.font = Font(color="FF0000", bold=True)  # red
        elif t.status == "issued":
            status_cell.font = Font(color="0070C0", bold=True)  # blue

        # FINE PAID COLOR
        fine_cell = sheet.cell(row=row, column=12)

        if fine_status == "✔":
            fine_cell.font = Font(color="00B050", bold=True)
        elif fine_status == "❌":
            fine_cell.font = Font(color="FF0000", bold=True)

        row += 1

    # Column widths
    sheet.column_dimensions["A"].width = 27
    sheet.column_dimensions["B"].width = 27
    sheet.column_dimensions["C"].width = 70

    for col in range(4, 15):
        column_letter = get_column_letter(col)
        sheet.column_dimensions[column_letter].width = 18

    # Freeze header
    sheet.freeze_panes = "A2"

    # Filter
    sheet.auto_filter.ref = sheet.dimensions

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    response["Content-Disposition"] = "attachment; filename=Transactions.xlsx"

    workbook.save(response)

    return response


@login_required
def scan_lookup_api(request):
    """
    Resolve a scanned Book Copy Barcode/QR (or Transaction ID) for Scan to Return search.
    GET ?code=<copy_id or transaction_id>
    Returns return_url (/transactions/<pk>/return/) immediately when an active loan exists.
    """
    import json
    from urllib.parse import parse_qs, urlparse

    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse({"found": False, "active_loan": False, "error": "Subscription required."}, status=403)

    raw_code = (request.GET.get("code") or "").strip()
    if raw_code.startswith("{"):
        try:
            obj = json.loads(raw_code)
            raw_code = str(obj.get("copy_id") or obj.get("code") or obj.get("transaction_id") or "").strip()
        except Exception:
            pass
    elif "://" in raw_code or raw_code.startswith("/"):
        parsed = urlparse(raw_code)
        qs = parse_qs(parsed.query)
        candidate = (qs.get("code") or qs.get("copy_id") or [None])[0]
        if not candidate:
            parts = [p for p in parsed.path.split("/") if p]
            if parts:
                candidate = parts[-1]
        if candidate:
            raw_code = candidate.strip()

    code = "".join(raw_code.split()).upper()
    if not code:
        return JsonResponse({"found": False, "active_loan": False, "error": "Empty scan code."}, status=400)

    active_statuses = [
        Transaction.STATUS_ISSUED,
        Transaction.STATUS_OVERDUE,
        Transaction.STATUS_OVERDUE_SETTLED,
    ]
    base_qs = Transaction.objects.for_library(library).select_related("book", "book_copy", "member")

    txn = (
        base_qs.filter(
            Q(book_copy__copy_id__iexact=code) | Q(transaction_id__iexact=code),
            status__in=active_statuses,
        ).order_by("-created_at").first()
    )
    if txn:
        return JsonResponse({
            "found": True,
            "active_loan": True,
            "transaction_pk": txn.pk,
            "transaction_id": txn.transaction_id,
            "book_id": txn.book_id,
            "book_title": txn.book.title,
            "book_author": txn.book.author or "",
            "copy_id": txn.book_copy.copy_id if txn.book_copy else code,
            "member_id": txn.member.member_id,
            "member_name": txn.member.full_name,
            "return_url": reverse("transactions:return_book", args=[txn.pk]),
            "detail_url": reverse("transactions:transaction_detail", args=[txn.pk]),
        })

    from books.models import BookCopy
    copy_obj = (
        BookCopy.objects.filter(book__owner=library.user, copy_id__iexact=code)
        .select_related("book")
        .first()
    )
    if copy_obj is not None:
        return JsonResponse({
            "found": True,
            "active_loan": False,
            "copy_id": copy_obj.copy_id,
            "book_title": copy_obj.book.title,
            "copy_status": copy_obj.get_status_display(),
            "error": (
                f'Book copy "{copy_obj.copy_id}" ("{copy_obj.book.title}") '
                f"is currently {copy_obj.get_status_display()} and has no active loan to return."
            ),
        }, status=409)

    any_txn = (
        base_qs.filter(
            Q(book_copy__copy_id__iexact=code) | Q(transaction_id__iexact=code)
        ).order_by("-created_at").first()
    )
    if any_txn:
        return JsonResponse({
            "found": True,
            "active_loan": False,
            "transaction_id": any_txn.transaction_id,
            "book_title": any_txn.book.title,
            "member_name": any_txn.member.full_name,
            "detail_url": reverse("transactions:transaction_detail", args=[any_txn.pk]),
            "error": f'Loan {any_txn.transaction_id} ("{any_txn.book.title}") is already {any_txn.get_status_display()}.',
        }, status=409)

    return JsonResponse({
        "found": False,
        "active_loan": False,
        "error": f'No active issued book found for code "{code}".',
    }, status=404)


@login_required
def scan_to_issue(request):
    """Dedicated automatic camera-based Two-Step Scan to Issue page (no manual entry)."""
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard:
        return guard
    rules = _get_library_rules(library)
    if not rules:
        messages.error(request, "Library rule settings not configured.")
        return redirect("transactions:transaction_list")

    borrowing_period = Decimal(str(rules.borrowing_period if rules.borrowing_period is not None else "14"))
    return render(
        request,
        "transactions/scan_issue.html",
        {
            "library": library,
            "default_loan_days": format_decimal_days(borrowing_period),
            "fine_rate_per_day": rules.late_fine or Decimal("0.00"),
            "max_books_per_member": _get_borrow_limit(library),
            "max_renewal_count": _get_max_renewals(library),
        },
    )


@login_required
def scan_issue_member_api(request):
    """
    Step 1 of Two-Step Barcode Scan to Issue:
    Verify Student / Member strictly by scanned Member ID card barcode and evaluate
    all member-level issue rules up front before enabling Step 2 (Book Barcode Scan).
    """
    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse(
            {"found": False, "eligible": False, "error": "An active subscription is required to issue books."},
            status=403,
        )

    from members.models import Member

    raw_code = request.GET.get("barcode") or request.GET.get("member_id") or ""
    code = "".join(raw_code.split()).upper()
    if not code:
        return JsonResponse(
            {"found": False, "eligible": False, "error": "Please scan a valid Student / Member ID barcode."},
            status=400,
        )

    member = (
        Member.objects.select_related("department", "course")
        .filter(owner=library.user, member_id__iexact=code)
        .first()
    )
    if member is None:
        return JsonResponse(
            {"found": False, "eligible": False, "error": f'No member found for ID barcode "{code}".'},
            status=404,
        )

    borrow_limit = _get_borrow_limit(library, member)
    active_loans = (
        Transaction.objects.for_library(library)
        .filter(member=member, status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE))
        .count()
    )
    has_overdue = _member_has_overdue_loan(member, library)
    has_fine, fine_total = _has_unpaid_fine_for_member(member, library)
    slots = max(0, borrow_limit - active_loans) if borrow_limit else -1

    ineligible_reason = ""
    if _member_is_blocked(member):
        ineligible_reason = (
            f"Cannot issue — {member.full_name}'s account is blocked. "
            "They must return all overdue books first."
        )
    elif getattr(member, "status", "active") != "active":
        ineligible_reason = (
            f"{member.full_name} is not an active member "
            f"(status: {member.get_status_display()})."
        )
    elif getattr(member, "is_membership_expired", False):
        ineligible_reason = (
            f"Cannot issue — {member.full_name}'s membership expired on "
            f"{member.membership_expires_at.strftime('%d %b %Y')}. Renew membership first."
        )
    elif has_overdue:
        ineligible_reason = (
            f"Cannot issue — {member.full_name} has overdue books. "
            "They must return all overdue loans before borrowing new books."
        )
    elif has_fine:
        ineligible_reason = (
            f"Cannot issue — {member.full_name} has an unpaid fine of ₹{fine_total}. "
            "Please clear it first."
        )
    elif borrow_limit and active_loans >= borrow_limit:
        ineligible_reason = (
            f"Cannot issue — {member.full_name} has reached their borrow limit ({borrow_limit} books)."
        )

    photo_url = None
    if getattr(member, "photo", None):
        try:
            photo_url = request.build_absolute_uri(
                reverse("transactions:member_photo_image", args=[member.pk])
            )
        except Exception:
            pass

    return JsonResponse({
        "found":          True,
        "eligible":       not bool(ineligible_reason),
        "error":          ineligible_reason,
        "pk":             member.pk,
        "member_id":      member.member_id,
        "name":           member.full_name,
        "role":           member.get_role_display(),
        "role_code":      member.role,
        "roll_number":    member.roll_number or "",
        "department":     getattr(getattr(member, "department", None), "name", "") or "",
        "course":         getattr(getattr(member, "course", None), "name", "") or "",
        "email":          member.email or "",
        "status":         member.status,
        "status_display": member.get_status_display(),
        "active_loans":   active_loans,
        "borrow_limit":   borrow_limit,
        "slots":          slots,
        "total_due":      str(fine_total),
        "photo_url":      photo_url,
    })


@login_required
def scan_issue_execute_api(request):
    """
    Step 2 + Automatic Issue of Two-Step Barcode Scan to Issue:
    Accepts Member Barcode + Book Copy Barcode, runs ALL existing issue validations
    inside an atomic select_for_update() transaction, and issues immediately
    without requiring a second confirmation click.
    """
    import json
    from django.views.decorators.http import require_POST  # noqa: F401

    if request.method != "POST":
        return JsonResponse({"success": False, "error": "POST method required."}, status=405)

    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse(
            {"success": False, "error": "An active subscription is required to issue books."},
            status=403,
        )

    payload = {}
    if "application/json" in (request.content_type or "").lower():
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"success": False, "error": "Invalid JSON payload."}, status=400)
    else:
        payload = request.POST

    raw_member_code = payload.get("member_barcode") or payload.get("member_id") or ""
    raw_book_code = payload.get("book_barcode") or payload.get("book_copy_id") or payload.get("copy_id") or ""
    notes = (payload.get("notes") or "").strip()[:500]

    member_code = "".join(str(raw_member_code).split()).upper()
    book_code = "".join(str(raw_book_code).split()).upper()

    if not member_code:
        return JsonResponse(
            {"success": False, "step": 1, "error": "Student / Member ID barcode is required."},
            status=400,
        )
    if not book_code:
        return JsonResponse(
            {"success": False, "step": 2, "error": "Book copy barcode is required."},
            status=400,
        )

    from books.models import BookCopy
    from members.models import Member

    member = Member.objects.filter(owner=library.user, member_id__iexact=member_code).first()
    if member is None:
        return JsonResponse(
            {"success": False, "step": 1, "error": f'No member found for barcode "{member_code}".'},
            status=404,
        )

    copy = (
        BookCopy.objects.select_related("book")
        .filter(book__owner=library.user, copy_id__iexact=book_code)
        .first()
    )
    if copy is None:
        return JsonResponse(
            {"success": False, "step": 2, "error": f'Book barcode "{book_code}" not found in this library.'},
            status=404,
        )

    txn, err_msg, err_status = _execute_book_issue(
        request=request,
        library=library,
        member=member,
        book=copy.book,
        book_copy=copy,
        issue_date=date.today(),
        notes=notes,
    )
    if txn is None:
        return JsonResponse(
            {
                "success":          False,
                "step":             2,
                "error":            err_msg,
                "book_id":          copy.book.pk,
                "book_title":       copy.book.title,
                "book_author":      copy.book.author or "",
                "copy_id":          copy.copy_id,
                "accession_number": copy.copy_id,
                "copy_status":      copy.get_status_display(),
            },
            status=err_status,
        )

    copy.refresh_from_db()
    book = copy.book
    book.refresh_from_db()
    active_loans = (
        Transaction.objects.for_library(library)
        .filter(member=member, status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE))
        .count()
    )
    return JsonResponse(
        {
            "success":             True,
            "transaction_pk":      txn.pk,
            "transaction_id":      txn.transaction_id,
            "transaction_status":  txn.get_status_display(),
            "member_id":           member.member_id,
            "member_name":         member.full_name,
            "member_role":         member.get_role_display(),
            "roll_number":         member.roll_number or "",
            "book_pk":             book.pk,
            "book_id":             book.pk,
            "book_title":          book.title,
            "book_author":         book.author or "",
            "copy_id":             copy.copy_id,
            "accession_number":    copy.copy_id,
            "copy_number":         copy.copy_number,
            "loan_duration_days":  txn.loan_duration_display,
            "loan_duration_label": f"{txn.loan_duration_display} days",
            "issue_date":          txn.issue_date.strftime("%d %b %Y"),
            "due_display":         txn.due_display,
            "available_copies":    book.available_copy_count,
            "total_copies":        book.copy_count,
            "active_loans":        active_loans,
            "detail_url":          reverse("transactions:transaction_detail", args=[txn.pk]),
            "message":             f'"{book.title}" ({copy.copy_id}) issued to {member.full_name} ({member.member_id}) for {txn.loan_duration_display} days. Due: {txn.due_display}.',
        },
        status=201,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 20. Two-Step Barcode Scan to Return + Condition Lists
# ─────────────────────────────────────────────────────────────────────────────

def _scan_return_list_snapshots(library):
    """Build tenant-scoped Available, Damaged, Lost copy lists and recent return history."""
    from books.models import BookCopy

    owner = library.user
    available_copies = list(
        BookCopy.objects.select_related("book", "book__category")
        .filter(book__owner=owner, status=BookCopy.Status.AVAILABLE)
        .order_by("-updated_at")[:50]
    )
    damaged_copies = list(
        BookCopy.objects.select_related("book", "book__category")
        .filter(book__owner=owner, status=BookCopy.Status.DAMAGED)
        .order_by("-updated_at")[:50]
    )
    lost_copies = list(
        BookCopy.objects.select_related("book", "book__category")
        .filter(book__owner=owner, status=BookCopy.Status.LOST)
        .order_by("-updated_at")[:50]
    )
    counts = {
        "available": BookCopy.objects.filter(book__owner=owner, status=BookCopy.Status.AVAILABLE).count(),
        "damaged":   BookCopy.objects.filter(book__owner=owner, status=BookCopy.Status.DAMAGED).count(),
        "lost":      BookCopy.objects.filter(book__owner=owner, status=BookCopy.Status.LOST).count(),
    }
    recent_returns = list(
        Transaction.objects.for_library(library)
        .select_related("member", "book", "book_copy")
        .filter(status__in=(Transaction.STATUS_RETURNED, Transaction.STATUS_LOST))
        .order_by("-updated_at")[:20]
    )
    return available_copies, damaged_copies, lost_copies, counts, recent_returns


@login_required
def scan_to_return(request):
    """Dedicated Two-Step Barcode Scan to Return workflow (leaves Manual Return untouched)."""
    library = _get_library_or_404(request)
    guard = _require_active_subscription(request, library)
    if guard:
        return guard

    available_copies, damaged_copies, lost_copies, list_counts, recent_returns = _scan_return_list_snapshots(library)
    active_list = (request.GET.get("list") or "available").strip().lower()
    if active_list not in ("available", "damaged", "lost", "history"):
        active_list = "available"

    return render(
        request,
        "transactions/scan_return.html",
        {
            "available_copies": available_copies,
            "damaged_copies":   damaged_copies,
            "lost_copies":      lost_copies,
            "list_counts":      list_counts,
            "recent_returns":   recent_returns,
            "active_list":      active_list,
            "today":            date.today(),
        },
    )


@login_required
def scan_return_member_api(request):
    """Step 1: Identify student/member strictly by Student ID Card Barcode."""
    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse(
            {"found": False, "error": "An active subscription is required to process returns."},
            status=403,
        )

    from members.models import Member

    raw_code = request.GET.get("barcode") or request.GET.get("member_id") or ""
    code = "".join(raw_code.split()).upper()
    if not code:
        return JsonResponse(
            {"found": False, "error": "Please scan a valid Student / Member ID barcode."},
            status=400,
        )

    member = (
        Member.objects.select_related("department", "course")
        .filter(owner=library.user, member_id__iexact=code)
        .first()
    )
    if member is None:
        return JsonResponse(
            {"found": False, "error": f'No student / member found for barcode "{code}".'},
            status=404,
        )

    active_loans = (
        Transaction.objects.for_library(library)
        .filter(
            member=member,
            status__in=(
                Transaction.STATUS_ISSUED,
                Transaction.STATUS_OVERDUE,
                Transaction.STATUS_OVERDUE_SETTLED,
            ),
        )
        .count()
    )
    photo_url = None
    if getattr(member, "photo", None):
        try:
            photo_url = request.build_absolute_uri(
                reverse("transactions:member_photo_image", args=[member.pk])
            )
        except Exception:
            pass

    return JsonResponse({
        "found":          True,
        "pk":             member.pk,
        "member_id":      member.member_id,
        "name":           member.full_name,
        "role":           member.get_role_display(),
        "roll_number":    member.roll_number or "",
        "department":     getattr(getattr(member, "department", None), "name", "") or "",
        "course":         getattr(getattr(member, "course", None), "name", "") or "",
        "status":         member.status,
        "status_display": member.get_status_display(),
        "active_loans":   active_loans,
        "photo_url":      photo_url,
    })


def _resolve_scan_return_pair(library, raw_member_code: str, raw_book_code: str):
    """
    Validate Student Barcode + Book Barcode + active Transaction ownership.
    Returns (member, copy, txn, error_message, http_status).
    """
    from books.models import BookCopy
    from members.models import Member

    member_code = "".join(str(raw_member_code or "").split()).upper()
    book_code = "".join(str(raw_book_code or "").split()).upper()
    if not member_code:
        return None, None, None, "Please scan the Student ID Card barcode first.", 400
    if not book_code:
        return None, None, None, "Please scan a Book barcode.", 400

    member = Member.objects.filter(owner=library.user, member_id__iexact=member_code).first()
    if member is None:
        return None, None, None, f'No student / member found for barcode "{member_code}".', 404

    copy = (
        BookCopy.objects.select_related("book", "book__category")
        .filter(book__owner=library.user, copy_id__iexact=book_code)
        .first()
    )
    if copy is None:
        return member, None, None, f'Book barcode "{book_code}" not found in this library.', 404

    active_statuses = (
        Transaction.STATUS_ISSUED,
        Transaction.STATUS_OVERDUE,
        Transaction.STATUS_OVERDUE_SETTLED,
    )
    active_txns = list(
        Transaction.objects.for_library(library)
        .select_related("member", "book", "book_copy")
        .filter(book_copy=copy, status__in=active_statuses)
        .order_by("-created_at")
    )
    if len(active_txns) > 1:
        return (
            member,
            copy,
            None,
            f'Book copy "{copy.copy_id}" has conflicting active transactions and requires manual inspection.',
            409,
        )
    if not active_txns:
        if copy.status == BookCopy.Status.AVAILABLE:
            return member, copy, None, f'Book copy "{copy.copy_id}" is already Available in stock (not currently issued).', 409
        if copy.status == BookCopy.Status.DAMAGED:
            return member, copy, None, f'Book copy "{copy.copy_id}" is already marked as Damaged.', 409
        if copy.status == BookCopy.Status.LOST:
            return member, copy, None, f'Book copy "{copy.copy_id}" is already marked as Lost.', 409
        latest = (
            Transaction.objects.for_library(library)
            .filter(book_copy=copy)
            .order_by("-created_at")
            .first()
        )
        if latest and latest.status == Transaction.STATUS_RETURNED:
            return member, copy, None, f'Book copy "{copy.copy_id}" has already been returned.', 409
        if latest and latest.status == Transaction.STATUS_LOST:
            return member, copy, None, f'Book copy "{copy.copy_id}" is already marked as Lost.', 409
        return member, copy, None, f'Book copy "{copy.copy_id}" does not have an active issue transaction.', 409

    txn = active_txns[0]
    if txn.member_id != member.pk:
        return (
            member,
            copy,
            None,
            f'This book copy ("{copy.copy_id}") is currently issued to {txn.member.full_name} ({txn.member.member_id}), not {member.full_name} ({member.member_id}).',
            403,
        )

    return member, copy, txn, "", 200


@login_required
def scan_return_book_api(request):
    """Step 2: Validate Book Barcode against Step 1 Student Barcode before enabling condition choice."""
    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse(
            {"valid": False, "error": "An active subscription is required to process returns."},
            status=403,
        )

    member_code = request.GET.get("member_barcode") or request.GET.get("member_id") or ""
    book_code = request.GET.get("book_barcode") or request.GET.get("copy_id") or ""
    member, copy, txn, err_msg, err_status = _resolve_scan_return_pair(library, member_code, book_code)
    if txn is None:
        err_payload = {"valid": False, "error": err_msg}
        if copy is not None:
            err_payload.update({
                "book_id": copy.book.pk,
                "book_title": copy.book.title,
                "book_author": copy.book.author or "",
                "accession_number": copy.copy_id,
                "copy_id": copy.copy_id,
                "copy_status": copy.get_status_display(),
            })
        return JsonResponse(err_payload, status=err_status)

    grace_period = _get_grace_period(library)
    raw_overdue_days = txn.compute_overdue_days(
        reference_date=date.today(),
        reference_dt=timezone.now(),
    )
    overdue_days = max(0, raw_overdue_days - grace_period)
    fine_rate = _get_fine_rate(library, txn)
    auto_fine_on = _auto_fine_enabled(library)
    overdue_fine = (
        Decimal(overdue_days) * fine_rate
        if (overdue_days > 0 and auto_fine_on)
        else Decimal("0.00")
    )
    book_price = (
        Decimal(copy.book.price)
        if getattr(copy.book, "price", None) is not None
        else Decimal("0.00")
    )

    cover_url = None
    if getattr(copy.book, "cover_image", None):
        try:
            cover_url = request.build_absolute_uri(
                reverse("transactions:book_cover_image", args=[copy.book.pk])
            )
        except Exception:
            pass

    return JsonResponse({
        "valid":             True,
        "transaction_pk":    txn.pk,
        "transaction_id":    txn.transaction_id,
        "member_id":         member.member_id,
        "member_name":       member.full_name,
        "roll_number":       member.roll_number or "",
        "book_pk":           copy.book.pk,
        "book_id":           copy.book.pk,
        "book_title":        copy.book.title,
        "book_author":       copy.book.author or "",
        "isbn":              copy.book.isbn or "",
        "book_price":        f"{book_price:.2f}",
        "overdue_days":      overdue_days,
        "overdue_fine":      f"{overdue_fine:.2f}",
        "auto_fine_enabled": auto_fine_on,
        "copy_id":           copy.copy_id,
        "accession_number":  copy.copy_id,
        "copy_number":       copy.copy_number,
        "copy_status":       copy.get_status_display(),
        "issue_date":        txn.issue_date.strftime("%d %b %Y"),
        "due_display":       txn.due_short_display or txn.due_display,
        "is_overdue":        txn.is_overdue,
        "cover_url":         cover_url,
    })


@login_required
def scan_return_execute_api(request):
    """
    Step 3: Execute Return or Lost processing based on selected condition
    ('good', 'damaged', or 'lost') inside an atomic transaction.
    Reuses canonical overdue + damaged/lost fine generation so Pay Now / Pay Later
    payment options match Manual Return while keeping Manual Return completely separate.
    """
    import json
    from decimal import InvalidOperation

    if request.method != "POST":
        return JsonResponse({"success": False, "error": "POST method required."}, status=405)

    library = _get_library_or_404(request)
    if not _subscription_is_active(library):
        return JsonResponse(
            {"success": False, "error": "An active subscription is required to process returns."},
            status=403,
        )

    if "application/json" in (request.content_type or "").lower():
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"success": False, "error": "Invalid JSON payload."}, status=400)
    else:
        payload = request.POST

    member_code = payload.get("member_barcode") or payload.get("member_id") or ""
    book_code = payload.get("book_barcode") or payload.get("copy_id") or ""
    condition = str(payload.get("condition") or "").strip().lower()
    notes = (payload.get("notes") or "").strip()[:500]
    raw_override_charge = payload.get("damage_charge")

    if condition not in ("good", "damaged", "lost"):
        return JsonResponse(
            {"success": False, "error": "Select a valid book condition: Good, Damaged, or Lost."},
            status=400,
        )

    member, copy, txn, err_msg, err_status = _resolve_scan_return_pair(library, member_code, book_code)
    if txn is None:
        return JsonResponse({"success": False, "error": err_msg}, status=err_status)

    from books.models import BookCopy
    from portal.models import PortalNotification
    from portal.services import create_portal_notification, notify_next_prebooking_for_book

    today = date.today()
    now_ts = timezone.now()
    librarian_name = request.user.get_full_name() or request.user.username
    apply_fines = _auto_fine_enabled(library)

    grace_period = _get_grace_period(library)
    raw_overdue_days = txn.compute_overdue_days(
        reference_date=today,
        reference_dt=now_ts,
    )
    overdue_days = max(0, raw_overdue_days - grace_period)
    fine_rate = _get_fine_rate(library, txn)
    overdue_fine = (
        Decimal(overdue_days) * fine_rate
        if (overdue_days > 0 and apply_fines)
        else Decimal("0.00")
    )

    with db_transaction.atomic():
        locked_copy = BookCopy.objects.select_for_update().get(pk=copy.pk, book__owner=library.user)
        active_statuses = (
            Transaction.STATUS_ISSUED,
            Transaction.STATUS_OVERDUE,
            Transaction.STATUS_OVERDUE_SETTLED,
        )
        locked_txns = list(
            Transaction.objects.select_for_update()
            .for_library(library)
            .filter(book_copy=locked_copy, status__in=active_statuses)
        )
        if len(locked_txns) != 1 or locked_txns[0].pk != txn.pk:
            return JsonResponse(
                {"success": False, "error": f'Book copy "{locked_copy.copy_id}" has already been processed or changed state.'},
                status=409,
            )
        locked_txn = locked_txns[0]
        if locked_txn.member_id != member.pk:
            return JsonResponse(
                {"success": False, "error": "Transaction ownership changed; scan rejected."},
                status=403,
            )

        book_price = (
            Decimal(locked_copy.book.price)
            if getattr(locked_copy.book, "price", None) is not None
            else Decimal("0.00")
        )
        if condition in ("damaged", "lost"):
            damage_charge = max(Decimal("0.00"), book_price)
            if raw_override_charge not in (None, ""):
                try:
                    damage_charge = max(Decimal("0.00"), Decimal(str(raw_override_charge)))
                except (InvalidOperation, ValueError, TypeError):
                    pass
        else:
            damage_charge = Decimal("0.00")

        locked_txn.return_date = today
        locked_txn.return_condition = condition
        locked_txn.damage_charge = damage_charge
        locked_txn.returned_to = librarian_name
        if notes:
            locked_txn.return_notes = notes

        if condition == "good":
            locked_txn.status = Transaction.STATUS_RETURNED
            locked_txn.save(
                update_fields=[
                    "status", "return_date", "return_condition",
                    "damage_charge", "returned_to", "return_notes", "updated_at",
                ]
            )
            locked_copy.status = BookCopy.Status.AVAILABLE
            locked_copy.returned_at = now_ts
            locked_copy.save(update_fields=["status", "returned_at", "updated_at"])
        elif condition == "damaged":
            locked_txn.status = Transaction.STATUS_RETURNED
            locked_txn.save(
                update_fields=[
                    "status", "return_date", "return_condition",
                    "damage_charge", "returned_to", "return_notes", "updated_at",
                ]
            )
            locked_copy.status = BookCopy.Status.DAMAGED
            locked_copy.returned_at = now_ts
            locked_copy.save(update_fields=["status", "returned_at", "updated_at"])
        else:  # condition == "lost"
            locked_txn.status = Transaction.STATUS_LOST
            locked_txn.lost_date = today
            locked_txn.save(
                update_fields=[
                    "status", "lost_date", "return_date", "return_condition",
                    "damage_charge", "returned_to", "return_notes", "updated_at",
                ]
            )
            locked_copy.status = BookCopy.Status.LOST
            locked_copy.save(update_fields=["status", "updated_at"])
            MissingBook.objects.update_or_create(
                transaction=locked_txn,
                defaults={
                    "library":        library,
                    "book":           locked_copy.book,
                    "status":         MissingBook.STATUS_LOST,
                    "reported_date":  today,
                    "reason":         "lost",
                    "notes":          notes or "Marked Lost via Scan to Return",
                    "penalty_amount": damage_charge,
                    "penalty_reason": "lost",
                    "penalty_paid":   False,
                },
            )

        overdue_fine_obj = None
        if overdue_days > 0 and apply_fines:
            overdue_fine_obj = _upsert_fine(
                library=library,
                txn=locked_txn,
                fine_type=Fine.TYPE_OVERDUE,
                amount=overdue_fine,
                status=Fine.STATUS_UNPAID,
                paid_date=None,
            )

        charge_fine_obj = None
        if condition in ("damaged", "lost") and (apply_fines or damage_charge > Decimal("0.00")):
            charge_fine_obj = _upsert_fine(
                library=library,
                txn=locked_txn,
                fine_type=(Fine.TYPE_LOST if condition == "lost" else Fine.TYPE_DAMAGE),
                amount=damage_charge,
                status=Fine.STATUS_UNPAID,
                paid_date=None,
            )

        primary_fine = charge_fine_obj or overdue_fine_obj or (
            Fine.objects.for_library(library)
            .filter(transaction=locked_txn, status=Fine.STATUS_UNPAID)
            .order_by("-created_at")
            .first()
        )
        unpaid_total_for_txn = sum(
            (
                f.amount
                for f in Fine.objects.for_library(library).filter(
                    transaction=locked_txn, status=Fine.STATUS_UNPAID
                )
            ),
            Decimal("0.00"),
        )

        if not _member_has_overdue_loan(member, library):
            if getattr(member, "status", "active") == "blocked":
                member.status = "active"
                member.save(update_fields=["status"])

    publish_live_update(
        library.pk,
        "transactions",
        "updated",
        member_id=member.pk,
    )

    if condition == "good":
        try:
            notify_next_prebooking_for_book(
                library, locked_copy.book, request=request, returned_copy=locked_copy
            )
        except Exception:
            pass

    if unpaid_total_for_txn > Decimal("0.00") and primary_fine:
        due_txt = (
            primary_fine.payment_due_date.strftime("%d %b %Y")
            if getattr(primary_fine, "payment_due_date", None)
            else ""
        )
        notif_link = reverse("portal:my_fines")
        fine_notice = (
            f" An unpaid fine of ₹{unpaid_total_for_txn:.2f} has been added to your account"
            + (f" (due by {due_txt})." if due_txt else ".")
            + " Open My Fines to Pay Now via Razorpay."
        )
    else:
        notif_link = (
            reverse("portal:student_loans")
            if member.role == "student"
            else reverse("portal:teacher_loans")
            if member.role == "teacher"
            else reverse("portal:member_loans")
        )
        fine_notice = ""

    condition_msg = (
        f'"{locked_copy.book.title}" ({locked_copy.copy_id}) marked as Lost.'
        if condition == "lost"
        else f'"{locked_copy.book.title}" ({locked_copy.copy_id}) returned'
        + (" in Damaged condition." if condition == "damaged" else " in Good condition.")
    )
    create_portal_notification(
        library=library,
        member=member,
        title=f"Book {'marked lost' if condition == 'lost' else 'returned'}: {locked_copy.book.title}"[:180],
        message=condition_msg + fine_notice,
        notif_type=PortalNotification.TYPE_GENERAL,
        related_book=locked_copy.book,
        link_url=notif_link,
    )

    if _member_emails_on(library) and getattr(member, "email", None):
        _send_email("send_book_returned_email", member, locked_txn, overdue_fine)

    locked_copy.book.refresh_from_db()
    _, _, _, list_counts, _ = _scan_return_list_snapshots(library)

    payment_url = (
        reverse("finance:process_payment") + f"?fine_id={primary_fine.fine_id}"
        if primary_fine
        else ""
    )

    return JsonResponse({
        "success":            True,
        "condition":          condition,
        "selected_condition": condition.title(),
        "transaction_pk":     locked_txn.pk,
        "transaction_id":     locked_txn.transaction_id,
        "transaction_status": locked_txn.get_status_display(),
        "member_id":          member.member_id,
        "member_name":        member.full_name,
        "roll_number":        member.roll_number or "",
        "book_id":            locked_copy.book_id,
        "book_title":         locked_copy.book.title,
        "book_author":        locked_copy.book.author or "",
        "book_price":         f"{book_price:.2f}",
        "copy_id":            locked_copy.copy_id,
        "accession_number":   locked_copy.copy_id,
        "copy_status":        locked_copy.get_status_display(),
        "copy_status_code":   locked_copy.status,
        "return_date":        today.strftime("%d %b %Y"),
        "processing_date":    today.strftime("%d %b %Y"),
        "processed_by":       librarian_name,
        "available_copies":   locked_copy.book.available_copy_count,
        "total_copies":       locked_copy.book.copy_count,
        "list_counts":        list_counts,
        "detail_url":         reverse("transactions:transaction_detail", args=[locked_txn.pk]),
        "fine_pk":            primary_fine.pk if primary_fine else None,
        "fine_id":            primary_fine.fine_id if primary_fine else "",
        "fine_status":        primary_fine.get_status_display() if primary_fine else "No Fine",
        "fine_due_date":      (
            primary_fine.payment_due_date.strftime("%d %b %Y")
            if (primary_fine and getattr(primary_fine, "payment_due_date", None))
            else ""
        ),
        "damage_charge":      f"{damage_charge:.2f}",
        "overdue_fine":       f"{overdue_fine:.2f}",
        "total_fine":         f"{unpaid_total_for_txn:.2f}",
        "requires_payment":   bool(primary_fine),
        "payment_url":        payment_url,
        "portal_fines_url":   reverse("portal:my_fines"),
        "message":            condition_msg,
    })
