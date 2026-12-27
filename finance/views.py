# finance/views.py
# ─────────────────────────────────────────────────────────────────────────────
# All views for the finance app.
#
# Naming conventions
# ──────────────────
#   _get_library_or_404(request) — scoped helper; raises Http404 if no library
#   _month_range(n)              — returns (year, month) tuples for chart data
#
# Every view is @login_required and tenant-scoped to request.user.library.
# ─────────────────────────────────────────────────────────────────────────────

import csv
import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Expense, ExpenseDeletionRequest, Fine, Payment, generate_receipt_number


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_library_or_404(request):
    """Return the Library linked to the logged-in user, or raise Http404."""
    try:
        return request.user.library
    except Exception:
        raise Http404("No library associated with this account.")


def _month_range(n: int = 12):
    """
    Return a list of (year, month) tuples for the last *n* calendar months,
    ordered oldest first.
    """
    today = timezone.localdate()
    y, m = today.year, today.month
    months = []
    for _ in range(n):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()
    return months


# ─────────────────────────────────────────────────────────────────────────────
# Library Logo  (binary-serving)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def library_logo(request):
    """
    Serve the library logo stored as a BinaryField / LONGBLOB in the Library
    model (accounts app).  Scoped to the authenticated user — no PK needed.
    """
    library = _get_library_or_404(request)

    # Support both `logo` (accounts model) and `library_logo` field names
    raw = getattr(library, "library_logo", None) or getattr(library, "logo", None)
    if raw is None:
        return HttpResponse(status=404)

    logo_bytes = bytes(raw)
    if not logo_bytes:
        return HttpResponse(status=404)

    mime_type = (
        getattr(library, "library_logo_mime", None)
        or getattr(library, "logo_mime_type", None)
        or "image/jpeg"
    ).strip() or "image/jpeg"
    if mime_type not in ("image/jpeg", "image/png", "image/webp"):
        mime_type = "application/octet-stream"

    response = HttpResponse(logo_bytes, content_type=mime_type)
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    return response


# ─────────────────────────────────────────────────────────────────────────────
# Process Payment  — shows fine details and the cash / online payment form
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def process_payment(request):
    """
    GET ?fine_id=<id>   — pre-load a specific fine.
    GET ?member_id=<pk> — pre-load all unpaid fines for a member.
    GET (no params)     — show the member selector.
    """
    library = _get_library_or_404(request)

    from transactions.fine_sync import sync_fine_interest_for_library
    sync_fine_interest_for_library(library, Fine=Fine)

    fine_id   = request.GET.get("fine_id") or request.POST.get("fine_id")
    member_id = request.GET.get("member_id") or request.POST.get("member_id")

    fine             = None
    member           = None
    all_unpaid_fines = []
    total_fine       = Decimal("0.00")

    # ── Fine lookup ───────────────────────────────────────────────────────────
    if fine_id:
        try:
            fine_qs = Fine.objects.for_library(library).select_related(
                "transaction__member", "transaction__book"
            )
            if str(fine_id).strip().isdigit():
                fine = fine_qs.get(pk=int(str(fine_id).strip()))
            else:
                fine = fine_qs.get(fine_id=str(fine_id).strip())
            member = fine.transaction.member if fine.transaction else None
        except Fine.DoesNotExist:
            pass  # fine_id from a different library — silently ignore

    # ── Member lookup (fallback) ──────────────────────────────────────────────
    elif member_id:
        from members.models import Member
        try:
            member = Member.objects.get(pk=member_id, owner=library.user)
        except Member.DoesNotExist:
            pass

    # ── Collect all unpaid fines for the resolved member ─────────────────────
    if member:
        all_unpaid_fines = (
            Fine.objects
            .for_library(library)
            .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
            .select_related("transaction__book")
            .order_by("-created_at")
        )
        total_fine = (
            all_unpaid_fines.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
        )
        if fine is None and all_unpaid_fines.exists():
            fine = all_unpaid_fines.first()

    # ── Members who have at least one unpaid fine (for the dropdown) ──────────
    from members.models import Member
    members_with_fines = (
        Member.objects
        .filter(
            owner=library.user,
            issue_transactions__library=library,
            issue_transactions__fines__status=Fine.STATUS_UNPAID,
        )
        .distinct()
        .order_by("first_name", "last_name")
    )

    # ── Check whether the member has a stored photo ───────────────────────────
    member_has_photo = False
    if member:
        raw_photo = getattr(member, "photo", None)
        if raw_photo is not None:
            try:
                member_has_photo = len(bytes(raw_photo)) > 0
            except Exception:
                member_has_photo = False

    ps = get_razorpay_credentials(library)
    return render(request, "finance/process_payment.html", {
        "fine":                   fine,
        "member":                 member,
        "member_has_photo":       member_has_photo,
        "all_unpaid_fines":       all_unpaid_fines,
        "total_fine":             total_fine,
        "fine_id":                fine.fine_id if fine else "",
        "member_id":              member.pk if member else "",
        "members_with_fines":     members_with_fines,
        "payment_method_choices": [(Payment.METHOD_CASH, "Cash")],
        "razorpay_ready":         ps.is_configured(),
        "razorpay_test_mode":     True,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Cash Payment  (POST only — creates Payment + marks fines paid)
# ─────────────────────────────────────────────────────────────────────────────

from django.db import transaction as db_txn
from django.utils.http import url_has_allowed_host_and_scheme
from finance.razorpay_config import get_razorpay_credentials

def _csv_cell(val):
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s

def _parse_iso_date(val):
    if not val:
        return None
    try:
        return date.fromisoformat(str(val).strip())
    except (ValueError, TypeError):
        return None


@login_required
def cash_payment(request):
    """
    POST fields
    ───────────
    fine_id   — the Fine.fine_id being settled
    pay_all   — "1"  → settle ALL unpaid fines for the member
    method    — "cash" | "online"  (default: "cash"; online settles via Razorpay)
    transaction_ref — optional cash receipt / reference
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    library = _get_library_or_404(request)

    fine_id         = request.POST.get("fine_id", "").strip()
    if not fine_id:
        messages.error(request, "Fine ID is required.")
        return redirect("transactions:fine_list")
    pay_all         = request.POST.get("pay_all") == "1"
    raw_method      = request.POST.get("method", Payment.METHOD_CASH).strip()
    valid_methods   = {Payment.METHOD_CASH, Payment.METHOD_ONLINE}
    if raw_method not in valid_methods:
        messages.error(request, "Only Cash and Online (Razorpay) payment methods are supported.")
        return redirect("transactions:fine_list")
    method          = raw_method
    transaction_ref = request.POST.get("transaction_ref", "").strip()

    from transactions.fine_sync import sync_fine_interest_for_library
    sync_fine_interest_for_library(library, Fine=Fine)

    with db_txn.atomic():
        # ── Resolve & lock the primary fine ──────────────────────────────────
        fine_qs = Fine.objects.select_for_update().for_library(library).select_related(
            "transaction__member", "transaction__book"
        )
        if fine_id.isdigit():
            fine = get_object_or_404(fine_qs, pk=int(fine_id))
        else:
            fine = get_object_or_404(fine_qs, fine_id=fine_id)
        member = fine.transaction.member if fine.transaction else None
        member_label = (
            f"{member.first_name} {member.last_name}".strip()
            if member else (fine.member_name or "Member")
        )

        # ── Decide which fines to settle ─────────────────────────────────────
        if pay_all and member:
            fines_to_pay = (
                Fine.objects.select_for_update()
                .for_library(library)
                .filter(transaction__member=member, status=Fine.STATUS_UNPAID)
            )
        else:
            fines_to_pay = (
                Fine.objects.select_for_update()
                .for_library(library)
                .filter(pk=fine.pk, status=Fine.STATUS_UNPAID)
            )

        total_amount = fines_to_pay.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

        if total_amount == Decimal("0.00"):
            messages.warning(request, "No unpaid fines to collect.")
            return redirect(
                reverse("finance:process_payment") + f"?fine_id={fine.fine_id}"
            )

        # ── Create the Payment record ────────────────────────────────────────
        receipt_number = generate_receipt_number(library)
        is_online = method in (Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD)

        payment = Payment.objects.create(
            fine               = fine,
            amount             = total_amount,
            method             = method,
            status             = Payment.STATUS_SUCCESS,
            receipt_number     = receipt_number,
            collected_by       = request.user.get_full_name() or request.user.username,
            library            = library,
            transaction_date   = timezone.now(),
            gateway_order_id   = transaction_ref if is_online else "",
            gateway_payment_id = transaction_ref if is_online else "",
        )

        # ── Mark fines as paid + sync transactions ───────────────────────────
        txn_ids = [tid for tid in fines_to_pay.values_list("transaction_id", flat=True) if tid]
        today   = date.today()

        fines_to_pay.update(
            status         = Fine.STATUS_PAID,
            paid_date      = today,
            payment_method = method,
            payment_ref    = transaction_ref or receipt_number,
        )

        try:
            from transactions.models import Transaction
            for tid in set(txn_ids):
                if not Fine.objects.filter(transaction_id=tid, status=Fine.STATUS_UNPAID).exists():
                    Transaction.objects.filter(pk=tid).update(
                        fine_paid      = True,
                        fine_paid_date = today,
                    )
        except Exception:
            pass

    messages.success(
        request,
        f"₹{total_amount} collected from {member_label}. Receipt: {receipt_number}",
    )
    try:
        from core.email_service import send_payment_receipt_email
        send_payment_receipt_email(payment)
    except Exception:
        pass
    return redirect("finance:payment_receipt", payment_id=payment.pk)


# ─────────────────────────────────────────────────────────────────────────────
# Payment Receipt
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def payment_receipt(request, payment_id):
    """Render or download a tenant-scoped printable receipt for a Payment."""
    library = _get_library_or_404(request)

    payment = get_object_or_404(
        Payment.objects.select_related(
            "fine__transaction__member",
            "fine__transaction__book",
            "library",
        ),
        pk=payment_id,
        library=library,
    )

    txn    = None
    member = None
    fines  = []

    if payment.fine:
        txn    = payment.fine.transaction
        member = txn.member if txn else None

        # Gather all fines settled in the same payment batch (same receipt ref)
        if member and payment.fine.paid_date and payment.fine.payment_ref:
            fines = list(
                Fine.objects
                .for_library(library)
                .filter(
                    transaction__member = member,
                    paid_date           = payment.fine.paid_date,
                    payment_ref         = payment.fine.payment_ref,
                    status              = Fine.STATUS_PAID,
                )
                .select_related("transaction__book")
                .order_by("created_at")
            )
        else:
            fines = [payment.fine]

    library_name = (
        getattr(library, "library_name", None)
        or getattr(library, "name", None)
        or "Dooars Granthika"
    )

    # Logo URL — only set when the library actually has binary logo data
    raw_logo   = getattr(library, "library_logo", None) or getattr(library, "logo", None)
    logo_bytes = bytes(raw_logo) if raw_logo is not None else b""
    library_logo_url = (
        request.build_absolute_uri(reverse("finance:library_logo"))
        if logo_bytes else None
    )

    # Check if the member has a stored profile photo
    member_has_photo = False
    if member:
        raw_photo = getattr(member, "photo", None)
        if raw_photo is not None:
            try:
                member_has_photo = len(bytes(raw_photo)) > 0
            except Exception:
                pass

    receipt_number = (
        payment.receipt_number
        or payment.gateway_payment_id
        or f"DG-RCT-{payment.pk:08d}"
    )
    fines_for_receipt = fines or ([payment.fine] if payment.fine_id else [])
    if request.GET.get("download") == "1":
        from .receipt_pdf import build_payment_receipt_pdf
        from core.security import sanitize_filename

        pdf_bytes = build_payment_receipt_pdf(
            payment=payment,
            library=library,
            fines=fines_for_receipt,
        )
        filename = sanitize_filename(f"receipt_{receipt_number}.pdf", default="payment_receipt.pdf")
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    return render(request, "finance/payment_receipt.html", {
        "payment":          payment,
        "transaction":      txn,
        "member":           member,
        "fines":            fines,
        "library_name":     library_name,
        "library_logo_url": library_logo_url,
        "member_has_photo": member_has_photo,
        "receipt_number":  receipt_number,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Confirm Recovery  (fine detail + action buttons)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def confirm_recovery(request):
    """
    GET ?fine_id=<id>  — render the confirm_recovery template for a fine.

    Used as a step between "view fine" and "process payment" so librarians
    can review the details before collecting cash.
    """
    library = _get_library_or_404(request)
    fine_id = request.GET.get("fine_id") or request.POST.get("fine_id")

    if not fine_id:
        raise Http404("fine_id is required.")

    fine_qs = Fine.objects.for_library(library).select_related(
        "transaction__member", "transaction__book"
    )
    if str(fine_id).strip().isdigit():
        fine = get_object_or_404(fine_qs, pk=int(str(fine_id).strip()))
    else:
        fine = get_object_or_404(fine_qs, fine_id=str(fine_id).strip())

    return render(request, "finance/confirm_recovery.html", {
        "fine":   fine,
        "member": fine.transaction.member if fine.transaction else None,
        "book":   fine.transaction.book   if fine.transaction else None,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Waive Fine  (POST only)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def waive_fine(request, fine_id):
    """Mark a fine as waived (no payment collected) and settle parent transaction if clear."""
    library = _get_library_or_404(request)
    fine = get_object_or_404(
        Fine.objects.for_library(library).select_related("transaction__member"),
        pk=fine_id,
    )

    if fine.status == Fine.STATUS_UNPAID:
        with db_txn.atomic():
            fine.status         = Fine.STATUS_WAIVED
            fine.paid_date      = date.today()
            fine.payment_method = Fine.METHOD_WAIVER
            fine.save(update_fields=["status", "paid_date", "payment_method", "updated_at"])
            # Sync parent transaction & unblock member if no unpaid fines / overdue loans remain
            if fine.transaction_id:
                txn = fine.transaction
                remaining_unpaid = Fine.objects.for_library(library).filter(
                    transaction=txn, status=Fine.STATUS_UNPAID
                ).exists()
                if not remaining_unpaid:
                    from transactions.models import Transaction as _Txn
                    txn.fine_paid = True
                    txn.fine_paid_date = date.today()
                    upd = ["fine_paid", "fine_paid_date", "updated_at"]
                    if txn.status == _Txn.STATUS_OVERDUE:
                        txn.status = _Txn.STATUS_OVERDUE_SETTLED
                        upd.append("status")
                    txn.save(update_fields=upd)
                    member = txn.member
                    if member and member.status == "blocked":
                        still_overdue = _Txn.objects.for_library(library).filter(
                            member=member, status=_Txn.STATUS_OVERDUE
                        ).exists()
                        if not still_overdue:
                            member.status = "active"
                            member.save(update_fields=["status"])
        member_label = (
            f"{fine.transaction.member.first_name} {fine.transaction.member.last_name}".strip()
            if fine.transaction and fine.transaction.member else (fine.member_name or "Member")
        )
        messages.success(request, f"Fine of ₹{fine.amount} waived for {member_label}.")
    else:
        messages.warning(request, "Only unpaid fines can be waived.")

    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("transactions:fine_list")


# ─────────────────────────────────────────────────────────────────────────────
# Online Payment — Razorpay order creation
# ─────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def create_online_order(request):
    """
    POST fine_id=<id>

    Creates a Razorpay order and a pending Payment record, returning JSON:
        { order_id, amount (paise), key_id, fine_id, member }
    """
    library = _get_library_or_404(request)

    from transactions.fine_sync import sync_fine_interest_for_library
    sync_fine_interest_for_library(library, Fine=Fine)

    fine_id = (request.POST.get("fine_id") or "").strip()

    fine = get_object_or_404(
        Fine.objects.for_library(library), fine_id=fine_id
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
            collected_by=request.user.get_full_name() or request.user.username,
            credentials=ps,
        )

        return JsonResponse({
            "order_id": payment.gateway_order_id,
            "amount":   amount_to_paise(payment.amount),
            "key_id":   ps.key_id,
            "fine_id":  fine.fine_id,
            "member":   fine.member_name,
            "test_mode": True,
        })

    except ImportError:
        return JsonResponse({"error": "razorpay package is not installed."}, status=500)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("create_online_order failed")
        return JsonResponse({"error": "Unable to create payment order. Please try again."}, status=500)


# ─────────────────────────────────────────────────────────────────────────────
# Online Payment — success callback
# ─────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def payment_success(request):
    """
    Handles the Razorpay callback after a successful online payment.
    Verifies razorpay_signature using the library's key_secret and binds the
    order strictly to a pre-created pending Payment record for this fine.
    """
    library             = _get_library_or_404(request)
    razorpay_order_id   = (request.POST.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
    razorpay_signature  = (request.POST.get("razorpay_signature") or "").strip()
    fine_id             = (request.POST.get("fine_id") or "").strip()

    fine = get_object_or_404(Fine.objects.for_library(library), fine_id=fine_id)

    # Idempotency check if payment already recorded for this gateway_payment_id
    if razorpay_payment_id:
        existing = Payment.objects.filter(
            library=library, fine=fine, gateway_payment_id=razorpay_payment_id, status=Payment.STATUS_SUCCESS
        ).first()
        if existing:
            return redirect("finance:payment_receipt", payment_id=existing.pk)

    if not (razorpay_order_id and razorpay_payment_id and razorpay_signature):
        messages.error(request, "Missing Razorpay verification parameters.")
        return redirect(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}")

    try:
        import razorpay
        ps = get_razorpay_credentials(library)
        if not ps.is_configured():
            messages.error(request, "Payment gateway is not configured.")
            return redirect(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}")

        from finance.razorpay_service import verify_and_capture_payment
        payment = Payment.objects.filter(
            library=library, fine=fine, gateway_order_id=razorpay_order_id,
            status=Payment.STATUS_PENDING,
        ).first()
        if payment is None:
            messages.error(request, "No matching pending payment order found for this fine.")
            return redirect(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}")
        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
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
        return redirect(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}")

    if fine.status != Fine.STATUS_UNPAID:
        messages.warning(request, "Fine is already settled.")
        return redirect("transactions:fine_list")

    with db_txn.atomic():
        payment = Payment.objects.select_for_update().filter(
            library=library, fine=fine, gateway_order_id=razorpay_order_id, status=Payment.STATUS_PENDING
        ).first()
        if payment is None:
            messages.error(request, "No matching pending payment order found for this fine.")
            return redirect(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}")
        payment.mark_success(gateway_payment_id=razorpay_payment_id)

    try:
        from core.email_service import send_payment_receipt_email
        send_payment_receipt_email(payment)
    except Exception:
        pass
    return redirect("finance:payment_receipt", payment_id=payment.pk)


# ─────────────────────────────────────────────────────────────────────────────
# Razorpay Webhook
# ─────────────────────────────────────────────────────────────────────────────

@csrf_exempt
@require_POST
def razorpay_webhook(request, library_id):
    """
    Webhook endpoint: POST /finance/webhook/razorpay/<library_id>/
    The dedicated webhook secret is required. Checkout success does not depend
    on this endpoint being publicly reachable because the browser callback has
    its own server-side signature and capture verification.
    """
    from accounts.models import Library

    try:
        library = Library.objects.get(pk=library_id)
        ps      = get_razorpay_credentials(library)
    except Exception:
        return HttpResponse(status=404)

    if not ps.webhook_secret:
        return HttpResponse(status=403)

    signature = request.headers.get("X-Razorpay-Signature", "")
    from finance.razorpay_config import verify_razorpay_webhook_signature
    if not verify_razorpay_webhook_signature(request.body, signature, ps.webhook_secret):
        return HttpResponse(status=400)

    event_id = (request.headers.get("X-Razorpay-Event-Id") or "").strip()
    if event_id:
        from django.core.cache import cache
        if not cache.add(f"rzp_fin_evt:{library_id}:{event_id}", 1, timeout=86400):
            return HttpResponse(status=200)

    try:
        payload = json.loads(request.body)
        event = payload.get("event", "")
        if event not in {"payment.authorized", "payment.captured", "payment.failed", "order.paid"}:
            return HttpResponse(status=200)
        from finance.razorpay_webhooks import process_razorpay_event
        process_razorpay_event(library, event, payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return HttpResponse(status=400)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("razorpay_webhook processing failed for library %s", library_id)
        return HttpResponse(status=500)
    return HttpResponse(status=200)


# ─────────────────────────────────────────────────────────────────────────────
# Member Fine Summary  (self-service)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def member_fine_summary(request):
    """
    Shows all unpaid fines for the logged-in user's library account.
    Portal members are redirected to their self-service portal fine page.
    """
    if hasattr(request.user, "member_profile"):
        return redirect("portal:my_fines")

    library = _get_library_or_404(request)

    unpaid = (
        Fine.objects
        .for_library(library)
        .filter(status=Fine.STATUS_UNPAID)
        .select_related("transaction__member", "transaction__book")
        .order_by("-created_at")
    )
    total = unpaid.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    return render(request, "finance/member_fine_summary.html", {
        "fines": unpaid,
        "total": total,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Income List
# ─────────────────────────────────────────────────────────────────────────────

def _attach_payment_member_photos(library, payment_items):
    """
    Resolve ``member_photo_pk`` onto each Payment object so Audit Log,
    Income List, and Daily Collection can render member photos (with
    snapshot fallback when fine/transaction relations are null).
    """
    from members.models import Member

    items = list(payment_items)
    if not items:
        return items

    missing_member_ids = set()
    for p in items:
        member = None
        if getattr(p, "fine_id", None) and getattr(p.fine, "transaction_id", None):
            member = p.fine.transaction.member
        if member is None and getattr(p, "member_id_snapshot", ""):
            missing_member_ids.add(p.member_id_snapshot.strip())

    snapshot_map = {}
    if missing_member_ids:
        for m in Member.objects.filter(
            owner=library.user,
            member_id__in=missing_member_ids,
        ).only("id", "member_id", "photo"):
            snapshot_map[m.member_id] = m

    for p in items:
        member = None
        if getattr(p, "fine_id", None) and getattr(p.fine, "transaction_id", None):
            member = p.fine.transaction.member
        if member is None and getattr(p, "member_id_snapshot", ""):
            member = snapshot_map.get(p.member_id_snapshot.strip())

        has_photo = False
        if member is not None and member.photo is not None:
            try:
                has_photo = len(bytes(member.photo)) > 0
            except Exception:
                has_photo = False
        p.member_photo_pk = member.pk if has_photo else None

    return items


@login_required
def income_list(request):
    """
    Paginated list of all successful payments (income).

    Filters: ?q= ?method= ?from_date= ?to_date= ?export=csv
    """
    library = _get_library_or_404(request)

    qs = (
        Payment.objects
        .filter(library=library, status=Payment.STATUS_SUCCESS)
        .select_related("fine__transaction__member", "fine__transaction__book")
        .order_by("-transaction_date")
    )

    # ── Filters ───────────────────────────────────────────────────────────────
    method    = request.GET.get("method", "").strip()
    from_date = request.GET.get("from_date", "").strip()
    to_date   = request.GET.get("to_date", "").strip()
    q         = request.GET.get("q", "").strip()

    if method == Payment.METHOD_ONLINE:
        qs = qs.filter(method__in=[Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD])
    elif method:
        qs = qs.filter(method=method)
    d_from = _parse_iso_date(from_date)
    d_to   = _parse_iso_date(to_date)
    if d_from:
        qs = qs.filter(transaction_date__date__gte=d_from)
    if d_to:
        qs = qs.filter(transaction_date__date__lte=d_to)
    if q:
        qs = qs.filter(
            Q(receipt_number__icontains=q)
            | Q(member_name__icontains=q)
            | Q(member_id_snapshot__icontains=q)
            | Q(fine__transaction__member__first_name__icontains=q)
            | Q(fine__transaction__member__last_name__icontains=q)
        )

    # ── Aggregate stats ───────────────────────────────────────────────────────
    stats = qs.aggregate(
        total_income  = Sum("amount"),
        cash_income   = Sum("amount", filter=Q(method=Payment.METHOD_CASH)),
        online_income = Sum("amount", filter=Q(method__in=[
            Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD,
        ])),
        total_count   = Count("id"),
    )
    total_income  = stats["total_income"]  or Decimal("0.00")
    cash_income   = stats["cash_income"]   or Decimal("0.00")
    online_income = stats["online_income"] or Decimal("0.00")
    total_count   = stats["total_count"]   or 0

    # ── CSV export ─────────────────────────────────────────────────────────────
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="income.csv"'
        writer = csv.writer(response)
        writer.writerow(["Date", "Receipt", "Member", "Member ID", "Book", "Fine Type", "Method", "Amount"])
        for p in qs:
            try:
                m     = p.fine.transaction.member
                mname = f"{m.first_name} {m.last_name}"
                mid   = m.member_id
                btitle = p.fine.transaction.book.title
            except Exception:
                mname  = p.member_name or ""
                mid    = p.member_id_snapshot or ""
                btitle = p.book_title or ""
            writer.writerow([
                _csv_cell(p.transaction_date.strftime("%d %b %Y")),
                _csv_cell(p.receipt_number or ""),
                _csv_cell(mname),
                _csv_cell(mid),
                _csv_cell(btitle),
                _csv_cell(p.fine_type_snapshot or ""),
                _csv_cell(p.get_method_display()),
                _csv_cell(p.amount),
            ])
        return response

    payments = _attach_payment_member_photos(library, qs)

    return render(request, "finance/income_list.html", {
        "payments":      payments,
        "total_income":  total_income,
        "cash_income":   cash_income,
        "online_income": online_income,
        "total_count":   total_count,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Expense List
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def expense_list(request):
    """List all expenses for the library. Supports CSV export and Company deletion requests."""
    from core.models import SiteSettings

    library = _get_library_or_404(request)

    expenses_qs = (
        Expense.objects
        .filter(library=library)
        .order_by("-date", "-created_at")
    )
    total_expense = expenses_qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="expenses.csv"'
        writer = csv.writer(response)
        writer.writerow(["Date", "Description", "Category", "Amount", "Recorded By", "Notes"])
        for e in expenses_qs:
            writer.writerow([
                e.date,
                _csv_cell(e.description),
                _csv_cell(e.get_category_display() if e.category else ""),
                e.amount,
                _csv_cell(e.recorded_by),
                _csv_cell(e.notes),
            ])
        return response

    expenses = list(expenses_qs)
    deletion_requests = list(
        ExpenseDeletionRequest.objects
        .filter(library=library)
        .select_related("expense")
        .order_by("-created_at")
    )
    latest_req_by_expense = {}
    for req in deletion_requests:
        if req.expense_id and req.expense_id not in latest_req_by_expense:
            latest_req_by_expense[req.expense_id] = req

    for e in expenses:
        e.latest_deletion_request = latest_req_by_expense.get(e.pk)

    pending_deletion_count = sum(
        1 for req in deletion_requests if req.status == ExpenseDeletionRequest.STATUS_PENDING
    )

    return render(request, "finance/expense_list.html", {
        "expenses":               expenses,
        "total_expense":          total_expense,
        "deletion_requests":      deletion_requests,
        "pending_deletion_count": pending_deletion_count,
        "company_support":        SiteSettings.get_solo(),
    })


# ─────────────────────────────────────────────────────────────────────────────
# Add / Edit Expense
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def add_expense(request, expense_id=None):
    """
    GET  — render the add/edit form.
    POST — create or update an Expense record.

    expense_id being non-None triggers edit mode.
    """
    library = _get_library_or_404(request)
    expense = None

    if expense_id:
        expense = get_object_or_404(Expense, pk=expense_id, library=library)

    if request.method == "POST":
        amount_raw  = request.POST.get("amount", "").strip()
        description = request.POST.get("description", "").strip()
        raw_cat     = request.POST.get("category", "").strip()
        valid_cats  = {c[0] for c in Expense.CATEGORY_CHOICES}
        category    = raw_cat if raw_cat in valid_cats else (Expense.CATEGORY_OTHER if raw_cat else "")
        notes       = request.POST.get("notes", "").strip()
        exp_date_s  = request.POST.get("date", "").strip()
        exp_date    = _parse_iso_date(exp_date_s) if exp_date_s else date.today()

        # ── Validate ──────────────────────────────────────────────────────────
        if not amount_raw or not description:
            messages.error(request, "Amount and description are required.")
        elif exp_date is None:
            messages.error(request, "Enter a valid expense date (YYYY-MM-DD).")
        else:
            try:
                amount = Decimal(amount_raw)
                if not amount.is_finite() or amount <= 0 or amount > Decimal("99999999.99"):
                    raise ValueError("Amount out of range.")
                amount = amount.quantize(Decimal("0.01"))
            except Exception:
                messages.error(request, "Enter a valid positive amount (max 99,999,999.99).")
                amount = None

            if amount is not None:
                if expense:
                    expense.amount      = amount
                    expense.description = description
                    expense.category    = category
                    expense.notes       = notes
                    expense.date        = exp_date
                    expense.save()
                    messages.success(request, "Expense updated.")
                else:
                    Expense.objects.create(
                        library     = library,
                        amount      = amount,
                        description = description,
                        category    = category,
                        notes       = notes,
                        date        = exp_date,
                        recorded_by = request.user.get_full_name() or request.user.username,
                    )
                    messages.success(request, "Expense recorded.")
                return redirect("finance:expense_list")

    return render(request, "finance/add_expense.html", {
        "expense":    expense,
        "today":      date.today().isoformat(),
        "categories": Expense.CATEGORY_CHOICES,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Delete Expense
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def delete_expense(request, expense_id):
    """
    POST — Expenses cannot be deleted directly by a Library once recorded.
    Requires a written reason and creates/updates a Company approval request.
    Only the Company (Superuser panel) can approve and delete the expense.
    """
    from core.models import SiteSettings
    from django.utils.html import escape

    library = _get_library_or_404(request)
    expense = get_object_or_404(Expense, pk=expense_id, library=library)

    if request.method == "POST":
        reason = (request.POST.get("reason") or "").strip()
        if not reason:
            messages.error(
                request,
                "A written reason is required before an expense can be deleted. "
                "Please submit a written reason and contact the Company for approval.",
            )
            return redirect("finance:expense_list")

        company_support = SiteSettings.get_solo()
        requester_name = request.user.get_full_name() or request.user.username
        requester_email = getattr(request.user, "email", "") or getattr(library, "institute_email", "") or ""
        category_display = expense.get_category_display() if expense.category else ""

        pending_req = ExpenseDeletionRequest.objects.filter(
            library=library,
            expense=expense,
            status=ExpenseDeletionRequest.STATUS_PENDING,
        ).first()

        if pending_req:
            pending_req.reason = reason
            pending_req.requested_by = requester_name[:150]
            pending_req.requested_by_email = requester_email
            pending_req.save(update_fields=["reason", "requested_by", "requested_by_email", "updated_at"])
            del_req = pending_req
            verb = "updated"
        else:
            del_req = ExpenseDeletionRequest.objects.create(
                library=library,
                expense=expense,
                expense_amount=expense.amount,
                expense_date=expense.date,
                expense_description=expense.description,
                expense_category=category_display[:60],
                expense_recorded_by=(expense.recorded_by or "")[:150],
                reason=reason,
                requested_by=requester_name[:150],
                requested_by_email=requester_email,
                status=ExpenseDeletionRequest.STATUS_PENDING,
            )
            verb = "submitted"

        # Notify Company support email asynchronously
        try:
            from core.email_service import build_html_email, send_basic_email
            support_to = (company_support.support_email or "").strip()
            if support_to:
                subj = f"Expense Deletion Request #{del_req.pk} — {library.library_name}"
                plain = (
                    f"Library: {library.library_name} ({library.library_code})\n"
                    f"Requested By: {requester_name}\n"
                    f"Expense: {expense.description} | Date: {expense.date} | Amount: Rs. {expense.amount}\n"
                    f"Written Reason:\n{reason}\n\n"
                    "Please review and approve/reject in Superuser Dashboard > Expense Deletions."
                )
                body = (
                    f"<p><strong>{escape(library.library_name)}</strong> ({escape(library.library_code)}) "
                    f"has submitted a written request to delete a recorded expense.</p>"
                    f"<p><strong>Expense:</strong> {escape(expense.description)}<br>"
                    f"<strong>Date:</strong> {escape(str(expense.date))}<br>"
                    f"<strong>Amount:</strong> &#8377;{escape(str(expense.amount))}</p>"
                    f"<p><strong>Written Reason:</strong><br>{escape(reason)}</p>"
                    f"<p>Review this request in the Superuser Dashboard under <strong>Expense Deletions</strong>.</p>"
                )
                send_basic_email(subj, plain, build_html_email(subj, body), support_to)
        except Exception:
            pass

        messages.success(
            request,
            f"Written deletion request ({verb}) sent to {company_support.company_name}. "
            f"Please contact the Company ({company_support.support_email}"
            f"{' / ' + company_support.support_phone if company_support.support_phone else ''}) "
            f"— the expense will remain locked until approved by the Company.",
        )

    return redirect("finance:expense_list")


# ─────────────────────────────────────────────────────────────────────────────
# Finance Reports Overview  (name: finance:overview)
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def finance_reports(request):
    """
    Main finance dashboard.

    Supports period filter: ?period=this_month|last_month|this_year
    Supports CSV export:    ?export=csv
    """
    library = _get_library_or_404(request)

    # ── Period filter ─────────────────────────────────────────────────────────
    period = request.GET.get("period", "this_month")
    from calendar import month_name
    today  = timezone.localdate()
    if period == "last_month":
        first_day = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        last_day  = today.replace(day=1) - timedelta(days=1)
        period_label = f"{month_name[first_day.month]} {first_day.year}"

    elif period == "this_year":
        first_day = today.replace(month=1, day=1)
        last_day  = today
        period_label = f"{today.year}"

    else:  # this_month
        period = "this_month"
        first_day = today.replace(day=1)
        last_day  = today
        period_label = f"{month_name[today.month]} {today.year}"

    payments = Payment.objects.filter(
        library  = library,
        status   = Payment.STATUS_SUCCESS,
        transaction_date__date__gte = first_day,
        transaction_date__date__lte = last_day,
    )
    expenses = Expense.objects.filter(
        library  = library,
        date__gte = first_day,
        date__lte = last_day,
    )

    total_income   = payments.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    total_expenses = expenses.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    net_surplus    = total_income - total_expenses

    pending_fines = (
        Fine.objects
        .for_library(library)
        .filter(status=Fine.STATUS_UNPAID)
        .aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    )

    # ── 12-month bar chart data ───────────────────────────────────────────────
    months       = _month_range(12)
    labels       = []
    monthly_data = []
    for yr, mo in months:
        labels.append(date(yr, mo, 1).strftime("%b %Y"))
        amt = (
            Payment.objects
            .filter(
                library  = library,
                status   = Payment.STATUS_SUCCESS,
                transaction_date__year  = yr,
                transaction_date__month = mo,
            )
            .aggregate(t=Sum("amount"))["t"] or 0
        )
        monthly_data.append(float(amt))

    # ── CSV export ─────────────────────────────────────────────────────────────
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="finance_overview.csv"'
        writer = csv.writer(response)
        writer.writerow(["Period", "Total Income", "Total Expenses", "Net Surplus", "Pending Fines"])
        writer.writerow([_csv_cell(period_label), total_income, total_expenses, net_surplus, pending_fines])
        return response

    return render(request, "finance/finance_reports.html", {
        "period":         period,
        "period_label":   period_label,
        "total_income":   total_income,
        "total_expenses": total_expenses,
        "net_surplus":    net_surplus,
        "pending_fines":  pending_fines,
        "monthly_labels": json.dumps(labels),
        "monthly_data":   json.dumps(monthly_data),
    })


# ─────────────────────────────────────────────────────────────────────────────
# Daily Collection
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def daily_collection(request):
    """
    Show all successful payments collected on a specific date.

    Filter: ?date=YYYY-MM-DD  (defaults to today)
    """
    library  = _get_library_or_404(request)
    today    = timezone.localdate()
    date_str = request.GET.get("date", today.isoformat())

    try:
        selected_date = date.fromisoformat(date_str)
    except ValueError:
        selected_date = today
        date_str      = selected_date.isoformat()

    payments = (
        Payment.objects
        .filter(
            library  = library,
            status   = Payment.STATUS_SUCCESS,
            transaction_date__date = selected_date,
        )
        .select_related("fine__transaction__member", "fine__transaction__book")
        .order_by("-transaction_date")
    )

    stats = payments.aggregate(
        day_total    = Sum("amount"),
        cash_total   = Sum("amount", filter=Q(method=Payment.METHOD_CASH)),
        online_total = Sum("amount", filter=Q(method__in=[
            Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD,
        ])),
    )
    payments_list = _attach_payment_member_photos(library, payments)

    return render(request, "finance/daily_collection.html", {
        "payments":      payments_list,
        "day_total":     stats["day_total"]    or Decimal("0.00"),
        "cash_total":    stats["cash_total"]   or Decimal("0.00"),
        "online_total":  stats["online_total"] or Decimal("0.00"),
        "selected_date": selected_date,
        "report_date":   date_str,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Cash Book
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def cash_book(request):
    """
    Chronological ledger showing all income (credits) and expenses (debits)
    with a running balance.

    Supports CSV export: ?export=csv
    """
    library  = _get_library_or_404(request)

    payments = (
        Payment.objects
        .filter(library=library, status=Payment.STATUS_SUCCESS)
        .select_related("fine__transaction__member")
        .order_by("transaction_date")
    )
    expenses = Expense.objects.filter(library=library).order_by("date")

    # ── Build unified chronological entries list ───────────────────────────────
    entries = []

    for p in payments:
        try:
            m     = p.fine.transaction.member
            mname = f"{m.first_name} {m.last_name}".strip()
        except Exception:
            mname = p.member_name or ""
        entries.append({
            "entry_type":  "credit",
            "date":        p.transaction_date.date(),
            "description": f"Fine payment — {mname}",
            "amount":      p.amount,
            "ref":         p.receipt_number or "",
        })

    for e in expenses:
        entries.append({
            "entry_type":  "debit",
            "date":        e.date,
            "description": e.description,
            "amount":      e.amount,
            "ref":         e.get_category_display() if e.category else "",
        })

    entries.sort(key=lambda x: x["date"])

    # ── Running balance ────────────────────────────────────────────────────────
    balance = Decimal("0.00")
    for entry in entries:
        if entry["entry_type"] == "credit":
            balance += entry["amount"]
        else:
            balance -= entry["amount"]
        entry["running_balance"] = balance

    total_credits   = sum(e["amount"] for e in entries if e["entry_type"] == "credit")
    total_debits    = sum(e["amount"] for e in entries if e["entry_type"] == "debit")
    closing_balance = total_credits - total_debits

    # ── CSV export ─────────────────────────────────────────────────────────────
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="cash_book.csv"'
        writer = csv.writer(response)
        writer.writerow(["Date", "Type", "Description", "Reference", "Amount", "Running Balance"])
        for e in entries:
            writer.writerow([
                e["date"],
                _csv_cell(e["entry_type"]),
                _csv_cell(e["description"]),
                _csv_cell(e["ref"]),
                e["amount"],
                e["running_balance"],
            ])
        return response

    return render(request, "finance/cash_book.html", {
        "entries":         entries,
        "total_credits":   total_credits,
        "total_debits":    total_debits,
        "closing_balance": closing_balance,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Profit & Loss
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def profit_loss(request):
    """
    All-time profit & loss report with a 12-month income vs expenses chart.
    """
    library = _get_library_or_404(request)

    total_income = (
        Payment.objects
        .filter(library=library, status=Payment.STATUS_SUCCESS)
        .aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    )
    total_expense = (
        Expense.objects.filter(library=library)
        .aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
    )
    net_surplus = total_income - total_expense

    # ── Income breakdown by fine type ─────────────────────────────────────────
    income_breakdown = []
    for ftype, label in Fine.FINE_TYPE_CHOICES:
        amt = (
            Fine.objects
            .for_library(library)
            .filter(fine_type=ftype, status=Fine.STATUS_PAID)
            .aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
        )
        if amt > 0:
            income_breakdown.append({"label": label, "amount": amt})

    # ── Expense breakdown by category ─────────────────────────────────────────
    expense_breakdown = []
    for cat, label in Expense.CATEGORY_CHOICES:
        amt = (
            Expense.objects
            .filter(library=library, category=cat)
            .aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
        )
        if amt > 0:
            expense_breakdown.append({"label": label, "amount": amt})

    # ── 12-month chart data ───────────────────────────────────────────────────
    months         = _month_range(12)
    chart_labels   = []
    chart_income   = []
    chart_expenses = []

    for yr, mo in months:
        chart_labels.append(date(yr, mo, 1).strftime("%b %Y"))
        inc = (
            Payment.objects
            .filter(
                library  = library,
                status   = Payment.STATUS_SUCCESS,
                transaction_date__year  = yr,
                transaction_date__month = mo,
            )
            .aggregate(t=Sum("amount"))["t"] or 0
        )
        exp = (
            Expense.objects
            .filter(library=library, date__year=yr, date__month=mo)
            .aggregate(t=Sum("amount"))["t"] or 0
        )
        chart_income.append(float(inc))
        chart_expenses.append(float(exp))

    return render(request, "finance/profit_loss.html", {
        "total_income":      total_income,
        "total_expense":     total_expense,
        "net_surplus":       net_surplus,
        "income_breakdown":  income_breakdown,
        "expense_breakdown": expense_breakdown,
        "chart_labels":      json.dumps(chart_labels),
        "chart_income":      json.dumps(chart_income),
        "chart_expenses":    json.dumps(chart_expenses),
    })


# ─────────────────────────────────────────────────────────────────────────────
# Audit Log
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def audit_log(request):
    """
    Paginated, filterable log of all Payment records.

    Filters: ?from_date= ?to_date= ?method= ?status= ?q= ?export=csv
    """
    library = _get_library_or_404(request)

    qs = (
        Payment.objects
        .filter(library=library)
        .select_related("fine__transaction__member", "fine__transaction__book")
        .order_by("-transaction_date")
    )

    from_date = request.GET.get("from_date", "").strip()
    to_date   = request.GET.get("to_date",   "").strip()
    method    = request.GET.get("method",    "").strip()
    status    = request.GET.get("status",    "").strip()
    q         = request.GET.get("q",         "").strip()

    d_from = _parse_iso_date(from_date)
    d_to   = _parse_iso_date(to_date)
    if d_from:
        qs = qs.filter(transaction_date__date__gte=d_from)
    if d_to:
        qs = qs.filter(transaction_date__date__lte=d_to)
    if method == Payment.METHOD_ONLINE:
        qs = qs.filter(method__in=[Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD])
    elif method:
        qs = qs.filter(method=method)
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(
            Q(receipt_number__icontains=q)
            | Q(gateway_payment_id__icontains=q)
            | Q(collected_by__icontains=q)
            | Q(member_name__icontains=q)
            | Q(member_id_snapshot__icontains=q)
            | Q(book_title__icontains=q)
            | Q(fine__transaction__member__first_name__icontains=q)
            | Q(fine__transaction__member__last_name__icontains=q)
            | Q(fine__transaction__member__member_id__icontains=q)
            | Q(fine__transaction__book__title__icontains=q)
        )

    # ── CSV export ─────────────────────────────────────────────────────────────
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="audit_log.csv"'
        writer = csv.writer(response)
        writer.writerow([
            "Date", "Time", "Receipt/ID", "Member", "Member ID",
            "Book", "Method", "Collected By", "Status", "Amount",
        ])
        for p in qs:
            try:
                member = p.fine.transaction.member
                book   = p.fine.transaction.book
                mname  = f"{member.first_name} {member.last_name}"
                mid    = member.member_id
                btitle = book.title
            except Exception:
                mname  = p.member_name or ""
                mid    = p.member_id_snapshot or ""
                btitle = p.book_title or ""
            writer.writerow([
                _csv_cell(p.transaction_date.strftime("%d %b %Y")),
                _csv_cell(p.transaction_date.strftime("%H:%M")),
                _csv_cell(p.receipt_number or p.gateway_payment_id or ""),
                _csv_cell(mname), _csv_cell(mid), _csv_cell(btitle),
                _csv_cell(p.get_method_display()),
                _csv_cell(p.collected_by or ""),
                _csv_cell(p.status),
                _csv_cell(p.amount),
            ])
        return response

    # ── Aggregate stats for the summary strip ─────────────────────────────────
    all_stats = qs.aggregate(
        total_collected = Sum("amount", filter=Q(status=Payment.STATUS_SUCCESS)),
        cash_total      = Sum("amount", filter=Q(
            status=Payment.STATUS_SUCCESS,
            method=Payment.METHOD_CASH,
        )),
        online_total    = Sum("amount", filter=Q(
            status=Payment.STATUS_SUCCESS,
            method__in=[Payment.METHOD_ONLINE, Payment.METHOD_UPI, Payment.METHOD_CARD],
        )),
        success_count   = Count("id", filter=Q(status=Payment.STATUS_SUCCESS)),
        failed_count    = Count("id", filter=Q(status__in=[
            Payment.STATUS_FAILED, Payment.STATUS_PENDING,
        ])),
    )

    paginator = Paginator(qs, 50)
    page_obj  = paginator.get_page(request.GET.get("page", 1))
    _attach_payment_member_photos(library, page_obj.object_list)

    return render(request, "finance/audit_log.html", {
        "page_obj":        page_obj,
        "total_collected": all_stats["total_collected"] or Decimal("0.00"),
        "cash_total":      all_stats["cash_total"]      or Decimal("0.00"),
        "online_total":    all_stats["online_total"]    or Decimal("0.00"),
        "success_count":   all_stats["success_count"],
        "failed_count":    all_stats["failed_count"],
    })


# ─────────────────────────────────────────────────────────────────────────────
# Vendors & Book Acquisition Purchase Ledger
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def vendor_list(request):
    """Manage book suppliers/vendors for the library."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    from .models import Vendor

    library = _get_library_or_404(request)
    form_errors = {}
    form_data = {}
    modal_open = False

    if request.method == "POST":
        vendor_id = (request.POST.get("vendor_id") or "").strip()
        name = (request.POST.get("name") or "").strip()[:200]
        phone = (request.POST.get("phone") or "").strip()[:20]
        email = (request.POST.get("email") or "").strip()
        gstin = (request.POST.get("gstin") or "").strip().upper()[:20]
        address = (request.POST.get("address") or "").strip()
        notes = (request.POST.get("notes") or "").strip()

        form_data = {
            "vendor_id": vendor_id,
            "name": name,
            "phone": phone,
            "email": email,
            "gstin": gstin,
            "address": address,
            "notes": notes,
        }

        if not name:
            form_errors["name"] = "Vendor name is required."
        if not phone:
            form_errors["phone"] = "Phone number is required."
        if not email:
            form_errors["email"] = "Email address is required."
        else:
            try:
                validate_email(email)
            except ValidationError:
                form_errors["email"] = "Please enter a valid email address."
        if not address:
            form_errors["address"] = "Address is required."
        if not gstin:
            form_errors["gstin"] = "GST number (GSTIN) is required."

        existing_vendor = None
        if vendor_id.isdigit():
            existing_vendor = Vendor.objects.filter(library=library, pk=int(vendor_id)).first()
            if existing_vendor and name and Vendor.objects.filter(
                library=library, name=name
            ).exclude(pk=existing_vendor.pk).exists():
                form_errors["name"] = "Another vendor with this name already exists."

        if form_errors:
            modal_open = True
            messages.error(request, next(iter(form_errors.values())))
        else:
            defaults = {
                "contact_person": "",
                "phone":          phone,
                "email":          email,
                "gstin":          gstin,
                "address":        address,
                "notes":          notes,
            }
            if existing_vendor:
                existing_vendor.name = name
                for field, value in defaults.items():
                    setattr(existing_vendor, field, value)
                existing_vendor.save()
                messages.success(request, f'Vendor "{name}" updated.')
            else:
                Vendor.objects.update_or_create(
                    library=library,
                    name=name,
                    defaults=defaults,
                )
                messages.success(request, f'Vendor "{name}" saved.')
            return redirect("finance:vendor_list")

    vendors = list(
        Vendor.objects.filter(library=library).annotate(purchase_count=Count("purchases"))
    )
    return render(
        request,
        "finance/vendor_list.html",
        {
            "vendors": vendors,
            "total_purchases": sum(v.purchase_count for v in vendors),
            "gstin_count": sum(1 for v in vendors if (v.gstin or "").strip()),
            "modal_open": modal_open,
            "form_errors": form_errors,
            "form_data": form_data,
        },
    )


@login_required
@require_POST
def vendor_delete(request, pk):
    from .models import Vendor

    library = _get_library_or_404(request)
    vendor = get_object_or_404(Vendor, pk=pk, library=library)
    vendor.delete()
    messages.success(request, "Vendor removed.")
    return redirect("finance:vendor_list")


@login_required
def purchase_list(request):
    """Record and review book acquisition purchases; paid purchases sync to Expense."""
    from books.models import Book
    from .models import BookPurchase, Expense, Vendor

    library = _get_library_or_404(request)
    vendors = Vendor.objects.filter(library=library)
    books = Book.objects.filter(owner=library.user).order_by("title")

    if request.method == "POST":
        title_snap = (request.POST.get("title_snapshot") or "").strip()
        book_pk = (request.POST.get("book_id") or "").strip()
        vendor_pk = (request.POST.get("vendor_id") or "").strip()
        invoice_no = (request.POST.get("invoice_number") or "").strip()[:60]
        pdate = _parse_iso_date(request.POST.get("purchase_date") or "") or date.today()
        payment_status = (request.POST.get("payment_status") or BookPurchase.STATUS_PAID).strip()
        if payment_status not in (BookPurchase.STATUS_PAID, BookPurchase.STATUS_PENDING):
            payment_status = BookPurchase.STATUS_PAID

        book = Book.objects.filter(pk=book_pk, owner=library.user).first() if book_pk.isdigit() else None
        vendor = Vendor.objects.filter(pk=vendor_pk, library=library).first() if vendor_pk.isdigit() else None
        if book and not title_snap:
            title_snap = book.title

        try:
            qty = max(1, int(request.POST.get("quantity") or 1))
            unit_cost = Decimal(str(request.POST.get("unit_cost") or "0.00"))
            if unit_cost < Decimal("0.00"):
                raise ValueError("Negative unit cost")
            raw_total = (request.POST.get("total_amount") or "").strip()
            total_amt = Decimal(raw_total) if raw_total else (unit_cost * Decimal(qty))
        except Exception:
            messages.error(request, "Invalid quantity or amount.")
            return redirect("finance:purchase_list")

        if not title_snap or total_amt <= Decimal("0.00"):
            messages.error(request, "Title and a positive total amount are required.")
            return redirect("finance:purchase_list")

        with db_txn.atomic():
            exp = None
            if payment_status == BookPurchase.STATUS_PAID:
                vendor_label = f" ({vendor.name})" if vendor else ""
                exp = Expense.objects.create(
                    library=library,
                    date=pdate,
                    description=f"Book Purchase: {title_snap} x{qty}{vendor_label}",
                    category=Expense.CATEGORY_BOOKS,
                    amount=total_amt,
                    notes=f"Invoice: {invoice_no}" if invoice_no else "",
                    recorded_by=request.user.get_full_name() or request.user.username,
                )
            BookPurchase.objects.create(
                library=library,
                vendor=vendor,
                book=book,
                title_snapshot=title_snap[:255],
                invoice_number=invoice_no,
                purchase_date=pdate,
                quantity=qty,
                unit_cost=unit_cost,
                total_amount=total_amt,
                payment_status=payment_status,
                expense=exp,
                notes=(request.POST.get("notes") or "").strip(),
            )
        messages.success(request, f'Recorded book purchase "{title_snap}" (₹{total_amt:.2f}).')
        return redirect("finance:purchase_list")

    purchases = (
        BookPurchase.objects
        .filter(library=library)
        .select_related("vendor", "book", "expense")
    )
    total_spent = purchases.aggregate(t=Sum("total_amount"))["t"] or Decimal("0.00")
    pending_amt = purchases.filter(payment_status=BookPurchase.STATUS_PENDING).aggregate(t=Sum("total_amount"))["t"] or Decimal("0.00")
    ps = get_razorpay_credentials(library)

    return render(request, "finance/purchase_list.html", {
        "purchases": purchases,
        "vendors": vendors,
        "books": books,
        "total_spent": total_spent,
        "pending_amount": pending_amt,
        "today": date.today().isoformat(),
        "razorpay_ready": ps.is_configured(),
    })


@login_required
@require_POST
def mark_purchase_paid(request, pk):
    from .models import BookPurchase, Expense

    library = _get_library_or_404(request)
    purchase = get_object_or_404(BookPurchase, pk=pk, library=library)
    if purchase.payment_status != BookPurchase.STATUS_PAID:
        with db_txn.atomic():
            exp = purchase.expense
            if exp is None:
                vendor_label = f" ({purchase.vendor.name})" if purchase.vendor else ""
                note_parts = [p for p in [f"Invoice: {purchase.invoice_number}" if purchase.invoice_number else "", "Method: Cash"] if p]
                exp = Expense.objects.create(
                    library=library,
                    date=date.today(),
                    description=f"Book Purchase: {purchase.title_snapshot} x{purchase.quantity}{vendor_label}",
                    category=Expense.CATEGORY_BOOKS,
                    amount=purchase.total_amount,
                    notes=" · ".join(note_parts),
                    recorded_by=request.user.get_full_name() or request.user.username,
                )
            purchase.payment_status = BookPurchase.STATUS_PAID
            purchase.expense = exp
            purchase.save(update_fields=["payment_status", "expense"])
        messages.success(request, f'Purchase "{purchase.title_snapshot}" marked paid in Cash and logged to Expenses.')
    return redirect("finance:purchase_list")


@login_required
@require_POST
def create_purchase_order(request, pk):
    """Create a Razorpay Test Mode order for a pending BookPurchase."""
    from .models import BookPurchase

    library = _get_library_or_404(request)
    purchase = get_object_or_404(BookPurchase, pk=pk, library=library)
    if purchase.payment_status == BookPurchase.STATUS_PAID:
        return JsonResponse({"error": "This book purchase is already marked paid."}, status=400)

    ps = get_razorpay_credentials(library)
    if not ps.is_configured():
        return JsonResponse({"error": "Razorpay Test Mode credentials are not configured."}, status=503)

    try:
        import razorpay
        from finance.razorpay_service import amount_to_paise

        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
        amount_paise = amount_to_paise(purchase.total_amount)
        order = client.order.create({
            "amount": amount_paise,
            "currency": "INR",
            "receipt": f"PUR-{purchase.pk}",
            "notes": {"purchase_id": str(purchase.pk), "library_id": str(library.pk)},
        })
        return JsonResponse({
            "order_id": order["id"],
            "amount": amount_paise,
            "key_id": ps.key_id,
            "purchase_id": purchase.pk,
            "title": purchase.title_snapshot,
            "library_name": library.library_name,
        })
    except Exception:
        import logging
        logging.getLogger(__name__).exception("create_purchase_order failed for purchase %s", purchase.pk)
        return JsonResponse({"error": "Unable to start Razorpay order for purchase."}, status=502)


@login_required
@require_POST
def purchase_payment_success(request, pk):
    """Verify Razorpay payment for a pending BookPurchase and sync to Expense."""
    from .models import BookPurchase, Expense
    from finance.razorpay_service import RazorpayVerificationError, verify_and_capture_payment

    library = _get_library_or_404(request)
    purchase = get_object_or_404(BookPurchase, pk=pk, library=library)
    if purchase.payment_status == BookPurchase.STATUS_PAID:
        messages.info(request, f'Purchase "{purchase.title_snapshot}" is already paid.')
        return redirect("finance:purchase_list")

    order_id = (request.POST.get("razorpay_order_id") or "").strip()
    payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
    signature = (request.POST.get("razorpay_signature") or "").strip()
    if not (order_id and payment_id and signature):
        messages.error(request, "Missing Razorpay payment details.")
        return redirect("finance:purchase_list")

    ps = get_razorpay_credentials(library)
    if not ps.is_configured():
        messages.error(request, "Razorpay Test Mode credentials are not configured.")
        return redirect("finance:purchase_list")

    try:
        import razorpay
        client = razorpay.Client(auth=(ps.key_id, ps.key_secret))
        verify_and_capture_payment(
            client,
            order_id=order_id,
            payment_id=payment_id,
            signature=signature,
            amount=purchase.total_amount,
            currency="INR",
        )
    except RazorpayVerificationError as exc:
        messages.error(request, str(exc))
        return redirect("finance:purchase_list")
    except Exception:
        messages.error(request, "Razorpay verification failed for book purchase.")
        return redirect("finance:purchase_list")

    with db_txn.atomic():
        locked = BookPurchase.objects.select_for_update().get(pk=purchase.pk, library=library)
        if locked.payment_status != BookPurchase.STATUS_PAID:
            exp = locked.expense
            if exp is None:
                vendor_label = f" ({locked.vendor.name})" if locked.vendor else ""
                note_parts = [
                    p for p in [
                        f"Invoice: {locked.invoice_number}" if locked.invoice_number else "",
                        f"Method: Razorpay ({payment_id})",
                    ] if p
                ]
                exp = Expense.objects.create(
                    library=library,
                    date=date.today(),
                    description=f"Book Purchase: {locked.title_snapshot} x{locked.quantity}{vendor_label}",
                    category=Expense.CATEGORY_BOOKS,
                    amount=locked.total_amount,
                    notes=" · ".join(note_parts),
                    recorded_by=request.user.get_full_name() or request.user.username,
                )
            locked.payment_status = BookPurchase.STATUS_PAID
            locked.expense = exp
            locked.save(update_fields=["payment_status", "expense"])

    messages.success(request, f'Purchase "{purchase.title_snapshot}" paid via Razorpay ({payment_id}) and logged to Expenses.')
    return redirect("finance:purchase_list")
