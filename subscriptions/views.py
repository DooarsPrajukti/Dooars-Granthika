"""
subscriptions/views.py
Dooars Granthika — Subscription views.

URL map (see urls.py):
    plans/                  → PlansView          (all tenants)
    my-subscription/        → MySubscriptionView (tenant)
    checkout/<plan_slug>/   → CheckoutView       (tenant)
    payment-status/<uuid>/  → PaymentStatusView  (tenant)

    # Superadmin only
    admin/plans/            → AdminPlanListView
    admin/plans/create/     → AdminPlanCreateView
    admin/plans/<id>/edit/  → AdminPlanEditView
    admin/plans/<id>/delete/→ AdminPlanDeleteView
"""

from __future__ import annotations

import json
import uuid
import logging
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import DeleteView, ListView

from .models import Payment, Plan, Subscription


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_library(request):
    """Return the Library linked to the logged-in user, or raise 404."""
    try:
        return request.user.library
    except Exception:
        raise Http404("No library associated with this account.")


# Trial length in days — change here to adjust globally.
TRIAL_DAYS = 14


def _resolve_subscription(library):
    """
    Fetch the library's subscription, auto-assigning a published zero-cost/free
    plan when missing, and apply expiry checks for paid subscriptions.
    Paid plans are never assigned as a side effect here.
    """
    from .models import ensure_library_free_subscription

    try:
        sub = library.subscription_detail
    except Subscription.DoesNotExist:
        sub = None

    if sub is None:
        return ensure_library_free_subscription(library)

    if not sub.is_active and sub.status != Subscription.STATUS_CANCELLED:
        sub.expire_to_free()
        sub.refresh_from_db()

    return sub


# Keep old name as alias so other callers (PaymentStatusView etc.) still work.
def _get_or_create_subscription(library):
    return _resolve_subscription(library)


# ─────────────────────────────────────────────────────────────────────────────
# Superadmin mixin
# ─────────────────────────────────────────────────────────────────────────────

class SuperuserRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_authenticated and self.request.user.is_superuser


# ─────────────────────────────────────────────────────────────────────────────
# Tenant-facing views
# ─────────────────────────────────────────────────────────────────────────────

class PlansView(LoginRequiredMixin, View):
    """
    GET /subscriptions/plans/
    Shows all active plans; highlights the current plan.
    """
    template_name = "subscriptions/plans.html"

    def get(self, request):
        from .models import SubscriptionHistory

        library      = _get_library(request)
        subscription = _resolve_subscription(library)
        current_plan = subscription.plan if subscription else None
        plans        = Plan.objects.filter(is_active=True, is_draft=False).exclude(slug__isnull=True).order_by("display_order", "price")

        # Annotate each plan: can the library still select it?
        # Zero-price/free plans are system-managed fallbacks; paid plans above or equal tier are selectable.
        for plan in plans:
            plan.is_free_tier   = plan.is_free
            plan.is_downgrade   = bool(
                current_plan
                and not current_plan.is_free
                and plan.tier and current_plan.tier
                and plan.tier_rank < current_plan.tier_rank
            )
            plan.is_selectable  = (not plan.is_free) and not plan.is_downgrade
            plan.is_current     = bool(current_plan and plan.pk == current_plan.pk)

        recent_downgrade = (
            SubscriptionHistory.objects.filter(
                library=library,
                event_type=SubscriptionHistory.EVENT_EXPIRED_DOWNGRADE,
            )
            .order_by("-created_at")
            .first()
        )
        # Only highlight the recent downgrade banner while still on the fallback zero-price plan
        if recent_downgrade and current_plan and not current_plan.is_free:
            recent_downgrade = None

        from .features import company_plans_configured
        unrestricted_mode = not company_plans_configured()

        return render(request, self.template_name, {
            "plans":             plans,
            "subscription":      subscription,
            "current_plan":      current_plan,
            "recent_downgrade":  recent_downgrade,
            "unrestricted_mode": unrestricted_mode,
            "on_trial":          subscription.is_on_trial if subscription else False,
            "trial_days":        subscription.days_remaining if (subscription and subscription.is_on_trial) else 0,
        })


class MySubscriptionView(LoginRequiredMixin, View):
    """
    GET /subscriptions/my-subscription/
    Shows the tenant's current subscription details, usage, and payment history.
    """
    template_name = "subscriptions/my_subscription.html"

    def get(self, request):
        from .models import SubscriptionHistory

        library      = _get_library(request)
        subscription = _get_or_create_subscription(library)
        payments     = Payment.objects.filter(library=library).order_by("-created_at")[:10]
        subscription_history = list(
            SubscriptionHistory.objects.filter(library=library)
            .select_related("previous_plan", "new_plan")
            .order_by("-created_at")[:10]
        )

        # Usage stats (best-effort — gracefully skip missing apps)
        usage = {}
        try:
            from members.models import Member
            usage["members"] = Member.objects.filter(owner=library.user).count()
        except Exception:
            usage["members"] = 0

        try:
            from books.models import Book, BookCopy
            usage["books"]      = Book.objects.filter(owner=library.user).count()
            usage["book_copies"] = BookCopy.objects.filter(book__owner=library.user).count()
        except Exception:
            usage["books"]      = 0
            usage["book_copies"] = 0

        from .features import company_plans_configured
        from finance.razorpay_config import get_razorpay_credentials
        from superuser.models import Invoice

        invoices = list(Invoice.objects.filter(library=library).order_by("-issued_date")[:10])
        creds = get_razorpay_credentials(library, platform_only=True)
        return render(request, self.template_name, {
            "subscription":         subscription,
            "payments":             payments,
            "subscription_history": subscription_history,
            "invoices":             invoices,
            "gateway_ready":     creds.is_configured(),
            "usage":             usage,
            "plan":              subscription.plan if subscription else None,
            "unrestricted_mode": not company_plans_configured(),
            "on_trial":          subscription.is_on_trial if subscription else False,
            "trial_days":        subscription.days_remaining if (subscription and subscription.is_on_trial) else 0,
        })


class InvoiceRazorpayOrderView(LoginRequiredMixin, View):
    """Create a Razorpay Test Mode order for a library's unpaid/overdue Company Invoice."""

    def post(self, request, pk):
        from superuser.models import Invoice
        from superuser.invoice_service import create_invoice_razorpay_order
        from finance.razorpay_service import RazorpayVerificationError

        library = _get_library(request)
        invoice = get_object_or_404(Invoice, pk=pk, library=library)
        try:
            return JsonResponse(create_invoice_razorpay_order(invoice))
        except RazorpayVerificationError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except Exception:
            logging.getLogger(__name__).exception("InvoiceRazorpayOrderView failed for invoice %s", invoice.pk)
            return JsonResponse({"error": "Could not initiate Razorpay payment for this invoice."}, status=502)


class InvoiceRazorpayVerifyView(LoginRequiredMixin, View):
    """Verify Razorpay Checkout callback for a library's Company Invoice."""

    def post(self, request, pk):
        from superuser.models import Invoice
        from superuser.invoice_service import verify_and_settle_invoice_razorpay
        from finance.razorpay_service import RazorpayVerificationError

        library = _get_library(request)
        invoice = get_object_or_404(Invoice, pk=pk, library=library)
        order_id = (request.POST.get("razorpay_order_id") or "").strip()
        payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
        signature = (request.POST.get("razorpay_signature") or "").strip()
        if not (order_id and payment_id and signature):
            messages.error(request, "Missing Razorpay verification details.")
            return redirect("subscriptions:my_subscription")

        try:
            verify_and_settle_invoice_razorpay(
                invoice,
                order_id=order_id,
                payment_id=payment_id,
                signature=signature,
                actor=request.user,
            )
            messages.success(request, f"Invoice {invoice.number} paid via Razorpay ({payment_id}).")
        except RazorpayVerificationError as exc:
            messages.error(request, str(exc))
        except Exception:
            messages.error(request, "Razorpay verification failed for this invoice.")
        return redirect("subscriptions:my_subscription")


class CheckoutView(LoginRequiredMixin, View):
    """
    GET  /subscriptions/checkout/<plan_slug>/  → show checkout page
    POST /subscriptions/checkout/<plan_slug>/  → initiate payment (upgrade/renewal only)
    """
    template_name = "subscriptions/checkout.html"

    def _get_plan(self, slug):
        return get_object_or_404(Plan, slug=slug, is_active=True, is_draft=False)

    def get(self, request, plan_slug):
        library = _get_library(request)
        plan    = self._get_plan(plan_slug)
        sub     = _resolve_subscription(library)

        # Free-tier plans are managed by the system; users cannot check out to them.
        if plan.is_free:
            messages.error(request, "This plan is not available for selection.")
            return redirect("subscriptions:plans")

        is_downgrade = bool(
            sub
            and sub.plan
            and not sub.plan.is_free
            and plan.tier
            and sub.plan.tier
            and plan.tier_rank < sub.plan.tier_rank
        )

        if is_downgrade:
            messages.error(
                request,
                f"You cannot downgrade from {sub.plan.name} to {plan.name}. "
                "Please choose a plan equal to or higher than your current tier."
            )
            return redirect("subscriptions:plans")

        from finance.razorpay_config import get_razorpay_credentials, is_razorpay_test_mode
        credentials = get_razorpay_credentials(library, platform_only=True)
        return render(request, self.template_name, {
            "plan":          plan,
            "subscription":  sub,
            "library":       library,
            "is_renewal":    sub and plan.pk == sub.plan.pk,
            "on_trial":      sub.is_on_trial if sub else False,
            "is_test_mode":  is_razorpay_test_mode(),
            "gateway_ready": credentials.is_configured(),
            "gateway_error": credentials.error_code,
        })

    def post(self, request, plan_slug):
        library = _get_library(request)
        plan    = self._get_plan(plan_slug)
        sub     = _resolve_subscription(library)

        # ── Block free-plan checkout (system-managed only) ─────────────────
        if plan.is_free or Decimal(plan.price) <= 0:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"error": "This plan is not available for online checkout."}, status=400)
            messages.error(request, "This plan is not available for selection.")
            return redirect("subscriptions:plans")

        # ── Hard block: never allow a user-initiated downgrade ─────────────
        current_rank = sub.plan.tier_rank if (sub and sub.plan and not sub.plan.is_free) else 0
        if not (sub and sub.plan and sub.plan.is_free) and plan.tier and sub and sub.plan.tier and plan.tier_rank < current_rank:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse(
                    {"error": f"Downgrade not allowed. You are currently on {sub.plan.name}."},
                    status=400,
                )
            messages.error(
                request,
                f"Downgrade not allowed. You are currently on {sub.plan.name}. "
                "Please choose a plan equal to or higher than your current tier."
            )
            return redirect("subscriptions:plans")

        from finance.razorpay_config import get_razorpay_credentials
        credentials = get_razorpay_credentials(library, platform_only=True)
        if not credentials.is_configured():
            msg = (
                "Live Razorpay keys are blocked while Test Mode is active. Configure Test Mode keys (rzp_test_...) in .env."
                if credentials.error_code == "live_key_blocked"
                else "Razorpay Test Mode is not configured. Check platform test keys in .env."
            )
            return JsonResponse({"error": msg}, status=503)

        try:
            import razorpay
        except ImportError:
            return JsonResponse({"error": "Razorpay support is not installed on the server."}, status=503)

        is_renewal = bool(sub and plan.pk == sub.plan.pk)
        purpose = f"{plan.name} — Subscription {'Renewal' if is_renewal else 'Upgrade'}"

        existing_payment = Payment.objects.filter(
            library=library,
            plan=plan,
            amount=plan.price,
            payment_method=Payment.METHOD_RAZORPAY,
            status=Payment.STATUS_PENDING,
            gateway_response__order_status="created",
            gateway_response__key_id=credentials.key_id,
        ).exclude(gateway_order_id="").order_by("-created_at").first()
        prefill = {
            "name": (request.user.get_full_name() or library.library_name or "").strip(),
            "email": (getattr(library, "institute_email", "") or getattr(request.user, "email", "") or "").strip(),
            "contact": "".join(ch for ch in (getattr(library, "phone_number", "") or "") if ch.isdigit())[-10:],
        }
        if existing_payment:
            from finance.razorpay_service import amount_to_paise
            return JsonResponse({
                "payment_id": str(existing_payment.payment_id),
                "order_id": existing_payment.gateway_order_id,
                "key_id": credentials.key_id,
                "amount": amount_to_paise(existing_payment.amount),
                "currency": existing_payment.currency or "INR",
                "name": library.library_name,
                "description": purpose,
                "prefill": prefill,
                "test_mode": True,
                "verify_url": reverse("subscriptions:payment_verify", kwargs={"payment_id": existing_payment.payment_id}),
                "abort_url": reverse("subscriptions:payment_abort", kwargs={"payment_id": existing_payment.payment_id}),
                "status_url": reverse("subscriptions:payment_status", kwargs={"payment_id": existing_payment.payment_id}),
                "reconcile_url": reverse("subscriptions:payment_reconcile", kwargs={"payment_id": existing_payment.payment_id}),
            })

        # Close stale pending orders (e.g. from older keys or pseudo-orders)
        Payment.objects.filter(
            library=library, plan=plan, status=Payment.STATUS_PENDING,
        ).exclude(
            gateway_response__order_status="created",
            gateway_response__key_id=credentials.key_id,
        ).update(
            status=Payment.STATUS_FAILED,
            notes="Replaced by a fresh Razorpay Test Mode order.",
            updated_at=timezone.now(),
        )

        payment = Payment.objects.create(
            library=library,
            plan=plan,
            amount=plan.price,
            payment_method=Payment.METHOD_RAZORPAY,
            status=Payment.STATUS_PENDING,
            initiated_by=request.user,
            gateway_response={"stage": "initiated", "purpose": purpose, "test_mode": True, "key_id": credentials.key_id},
        )
        try:
            client = razorpay.Client(auth=(credentials.key_id, credentials.key_secret))
            from finance.razorpay_service import amount_to_paise
            amount_paise = amount_to_paise(plan.price)
            order = client.order.create({
                "amount": amount_paise,
                "currency": payment.currency or "INR",
                "receipt": f"SUB-{payment.payment_id.hex[:20]}",
                "notes": {
                    "payment_id": str(payment.payment_id),
                    "library_id": str(library.pk),
                    "plan_slug": plan.slug,
                    "purpose": purpose[:120],
                },
            })
            payment.gateway_order_id = order["id"]
            payment.gateway_response = {
                "stage": "initiated",
                "purpose": purpose,
                "test_mode": True,
                "key_id": credentials.key_id,
                "order_status": order.get("status", "created"),
            }
            payment.save(update_fields=["gateway_order_id", "gateway_response", "updated_at"])
        except Exception as exc:
            detail = str(exc).strip()[:180]
            payment.mark_failed(notes=f"Razorpay could not create the order: {detail or 'Check test credentials and network.'}")
            logging.getLogger(__name__).exception("Razorpay order creation failed for subscription payment %s", payment.payment_id)
            return JsonResponse({"error": "Could not create a Razorpay test order. Verify the test keys and try again."}, status=502)

        return JsonResponse({
            "payment_id": str(payment.payment_id),
            "order_id": payment.gateway_order_id,
            "key_id": credentials.key_id,
            "amount": amount_paise,
            "currency": payment.currency or "INR",
            "name": library.library_name,
            "description": purpose,
            "prefill": prefill,
            "test_mode": True,
            "verify_url": reverse("subscriptions:payment_verify", kwargs={"payment_id": payment.payment_id}),
            "abort_url": reverse("subscriptions:payment_abort", kwargs={"payment_id": payment.payment_id}),
            "status_url": reverse("subscriptions:payment_status", kwargs={"payment_id": payment.payment_id}),
            "reconcile_url": reverse("subscriptions:payment_reconcile", kwargs={"payment_id": payment.payment_id}),
        })


class PaymentStatusView(LoginRequiredMixin, View):
    """
    GET /subscriptions/payment-status/<uuid>/
    Confirms payment result for the given payment record.
    """
    template_name = "subscriptions/payment_status.html"

    def get(self, request, payment_id):
        library = _get_library(request)
        payment = get_object_or_404(Payment, payment_id=payment_id, library=library)
        meta = payment.gateway_response if isinstance(payment.gateway_response, dict) else {}
        stage = meta.get("stage", "")
        from finance.razorpay_config import is_razorpay_test_mode
        return render(request, self.template_name, {
            "payment":      payment,
            "plan":         payment.plan,
            "subscription": _get_or_create_subscription(library),
            "is_cancelled": payment.status == Payment.STATUS_FAILED and stage == "cancelled",
            "purpose":      meta.get("purpose") or f"{payment.plan.name} Subscription",
            "is_test_mode": is_razorpay_test_mode(),
        })


class PaymentVerifyView(LoginRequiredMixin, View):
    """Verify a Razorpay checkout callback before activating a paid plan."""

    def post(self, request, payment_id):
        library = _get_library(request)
        payment = get_object_or_404(Payment, payment_id=payment_id, library=library)
        status_url = reverse("subscriptions:payment_status", kwargs={"payment_id": payment.payment_id})
        if payment.status == Payment.STATUS_SUCCESS:
            return JsonResponse({"ok": True, "status_url": status_url})
        if payment.status != Payment.STATUS_PENDING or not payment.gateway_order_id:
            return JsonResponse({"error": "This payment order is no longer pending.", "status_url": status_url}, status=409)

        order_id = (request.POST.get("razorpay_order_id") or "").strip()
        gateway_payment_id = (request.POST.get("razorpay_payment_id") or "").strip()
        signature = (request.POST.get("razorpay_signature") or "").strip()
        if order_id != payment.gateway_order_id or not gateway_payment_id or not signature:
            return JsonResponse({"error": "Razorpay returned incomplete or mismatched payment details."}, status=400)

        from finance.razorpay_config import get_razorpay_credentials
        credentials = get_razorpay_credentials(library, platform_only=True)
        if not credentials.is_configured():
            return JsonResponse({"error": "Razorpay Test Mode credentials are not configured."}, status=503)
        try:
            import razorpay
            from finance.razorpay_service import RazorpayVerificationError, verify_and_capture_payment
            client = razorpay.Client(auth=(credentials.key_id, credentials.key_secret))
            remote_payment, remote_order = verify_and_capture_payment(
                client,
                order_id=order_id,
                payment_id=gateway_payment_id,
                signature=signature,
                amount=payment.amount,
                currency=payment.currency or "INR",
            )
        except RazorpayVerificationError as exc:
            logging.getLogger(__name__).warning("Razorpay verification rejected payment %s: %s", payment.payment_id, exc)
            return JsonResponse({"error": str(exc), "status_url": status_url}, status=400)
        except Exception:
            logging.getLogger(__name__).warning("Razorpay verification failed for subscription payment %s", payment.payment_id)
            return JsonResponse({"error": "Razorpay has not confirmed this payment. It remains pending.", "status_url": status_url}, status=400)

        from django.db import transaction as db_txn
        with db_txn.atomic():
            locked = Payment.objects.select_for_update().get(pk=payment.pk)
            if locked.status == Payment.STATUS_PENDING:
                meta = dict(locked.gateway_response or {})
                meta.update({
                    "stage": "captured",
                    "payment_status": remote_payment.get("status"),
                    "order_status": remote_order.get("status"),
                    "method": remote_payment.get("method", "razorpay"),
                    "test_mode": True,
                })
                locked.gateway_payment_id = gateway_payment_id
                locked.gateway_signature = signature
                locked.gateway_response = meta
                locked.save(update_fields=["gateway_payment_id", "gateway_signature", "gateway_response", "updated_at"])
                locked.mark_success()
            if locked.status != Payment.STATUS_SUCCESS:
                return JsonResponse({"error": "This payment was already closed and was not activated.", "status_url": status_url}, status=409)

        return JsonResponse({"ok": True, "status_url": status_url})


class PaymentAbortView(LoginRequiredMixin, View):
    """Record a cancelled or failed Razorpay Checkout modal attempt on a pending payment."""

    def post(self, request, payment_id):
        library = _get_library(request)
        payment = get_object_or_404(Payment, payment_id=payment_id, library=library)
        status_url = reverse("subscriptions:payment_status", kwargs={"payment_id": payment.payment_id})

        if payment.status == Payment.STATUS_SUCCESS:
            return JsonResponse({"ok": True, "status": payment.status, "status_url": status_url})

        outcome = (request.POST.get("outcome") or "cancelled").strip().lower()
        if outcome not in {"cancelled", "failed"}:
            outcome = "failed"
        reason = (request.POST.get("reason") or "").strip()[:300]
        if not reason:
            reason = (
                "Checkout window closed before payment completed."
                if outcome == "cancelled"
                else "Test payment failed at Razorpay Checkout."
            )
        gateway_payment_id = (request.POST.get("razorpay_payment_id") or "").strip()[:120]

        from django.db import transaction as db_txn
        with db_txn.atomic():
            locked = Payment.objects.select_for_update().get(pk=payment.pk)
            if locked.status == Payment.STATUS_PENDING:
                meta = dict(locked.gateway_response or {})
                meta.update({"stage": outcome, "reason": reason, "test_mode": True})
                locked.gateway_response = meta
                if gateway_payment_id and not locked.gateway_payment_id:
                    locked.gateway_payment_id = gateway_payment_id
                locked.save(update_fields=["gateway_response", "gateway_payment_id", "updated_at"])
                locked.mark_failed(notes=reason)

        return JsonResponse({"ok": True, "status": Payment.STATUS_FAILED, "stage": outcome, "status_url": status_url})


class PaymentReconcileView(LoginRequiredMixin, View):
    """Server-side check against Razorpay API to reconcile a pending payment."""

    def post(self, request, payment_id):
        library = _get_library(request)
        payment = get_object_or_404(Payment, payment_id=payment_id, library=library)
        status_url = reverse("subscriptions:payment_status", kwargs={"payment_id": payment.payment_id})

        if payment.status == Payment.STATUS_SUCCESS:
            messages.success(request, "This payment is already verified and active.")
            return redirect(status_url)

        if not payment.gateway_order_id:
            messages.error(request, "No Razorpay Order ID exists on this attempt. Please start a new payment.")
            return redirect(status_url)

        from finance.razorpay_config import get_razorpay_credentials
        from finance.razorpay_service import RazorpayVerificationError, reconcile_razorpay_order
        credentials = get_razorpay_credentials(library, platform_only=True)
        if not credentials.is_configured():
            messages.error(request, "Razorpay Test Mode credentials are not configured.")
            return redirect(status_url)

        try:
            import razorpay
            client = razorpay.Client(auth=(credentials.key_id, credentials.key_secret))
            result = reconcile_razorpay_order(
                client,
                order_id=payment.gateway_order_id,
                amount=payment.amount,
                currency=payment.currency or "INR",
            )
        except RazorpayVerificationError as exc:
            messages.error(request, str(exc))
            return redirect(status_url)
        except Exception:
            messages.error(request, "Could not reach Razorpay to verify this order.")
            return redirect(status_url)

        state = result.get("state")
        remote_payment = result.get("payment") or {}
        if state == "captured":
            from django.db import transaction as db_txn
            with db_txn.atomic():
                locked = Payment.objects.select_for_update().get(pk=payment.pk)
                meta = dict(locked.gateway_response or {})
                recoverable_cancel = locked.status == Payment.STATUS_FAILED and meta.get("stage") in {"cancelled", "failed"}
                if recoverable_cancel:
                    locked.status = Payment.STATUS_PENDING
                    locked.save(update_fields=["status", "updated_at"])
                if locked.status == Payment.STATUS_PENDING:
                    meta.update({
                        "stage": "captured",
                        "reconciled": True,
                        "payment_status": remote_payment.get("status", "captured"),
                        "order_status": (result.get("order") or {}).get("status", "paid"),
                    })
                    locked.gateway_payment_id = remote_payment.get("id", locked.gateway_payment_id)
                    locked.gateway_response = meta
                    locked.save(update_fields=["gateway_payment_id", "gateway_response", "updated_at"])
                    locked.mark_success()
            messages.success(request, f"Payment verified! {payment.plan.name} is now active.")
        elif state == "failed":
            reason = result.get("reason") or "Payment failed at Razorpay."
            from django.db import transaction as db_txn
            with db_txn.atomic():
                locked = Payment.objects.select_for_update().get(pk=payment.pk)
                if locked.status == Payment.STATUS_PENDING:
                    meta = dict(locked.gateway_response or {})
                    meta.update({"stage": "failed", "reason": reason})
                    locked.gateway_response = meta
                    locked.gateway_payment_id = remote_payment.get("id", locked.gateway_payment_id)
                    locked.save(update_fields=["gateway_response", "gateway_payment_id", "updated_at"])
                    locked.mark_failed(notes=reason)
            messages.error(request, reason)
        else:
            messages.info(request, "Razorpay still shows this order as pending payment.")

        return redirect(status_url)


@method_decorator(csrf_exempt, name="dispatch")
class SubscriptionRazorpayWebhookView(View):
    """Platform webhook for SaaS subscription payments (optional for local dev)."""

    def post(self, request):
        from finance.razorpay_config import get_razorpay_credentials, verify_razorpay_webhook_signature
        credentials = get_razorpay_credentials(platform_only=True)
        if not credentials.webhook_secret:
            return HttpResponse(status=403)

        signature = request.headers.get("X-Razorpay-Signature", "")
        if not verify_razorpay_webhook_signature(request.body, signature, credentials.webhook_secret):
            return HttpResponse(status=400)

        event_id = (request.headers.get("X-Razorpay-Event-Id") or "").strip()
        event_cache_key = f"rzp_sub_evt:{event_id}" if event_id else ""
        if event_cache_key and cache.get(event_cache_key):
            return HttpResponse(status=200)

        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return HttpResponse(status=400)

        event = payload.get("event", "")
        if event not in {"payment.authorized", "payment.captured", "payment.failed", "order.paid"}:
            return HttpResponse(status=200)

        data = payload.get("payload") or {}
        payment_entity = (data.get("payment") or {}).get("entity") or {}
        order_entity = (data.get("order") or {}).get("entity") or {}
        order_id = payment_entity.get("order_id") or order_entity.get("id") or ""
        if not order_id:
            return HttpResponse(status=200)

        sub_payment = Payment.objects.select_related("library").filter(gateway_order_id=order_id).first()
        if sub_payment is None:
            return HttpResponse(status=200)

        from finance.razorpay_webhooks import process_razorpay_event
        try:
            process_razorpay_event(sub_payment.library, event, payload)
        except Exception:
            logging.getLogger(__name__).exception("Razorpay subscription webhook processing failed for order %s", order_id)
            return HttpResponse(status=500)
        if event_cache_key:
            cache.set(event_cache_key, 1, timeout=86400)
        return HttpResponse(status=200)


# ─────────────────────────────────────────────────────────────────────────────
# Superadmin plan management views
# ─────────────────────────────────────────────────────────────────────────────

class AdminPlanListView(SuperuserRequiredMixin, ListView):
    def get(self, request, *args, **kwargs):
        return redirect("superuser:plans_list")


class AdminPlanCreateView(SuperuserRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return redirect("superuser:plan_create")

    post = get


class AdminPlanEditView(SuperuserRequiredMixin, View):
    def get(self, request, pk, *args, **kwargs):
        return redirect("superuser:plan_edit", pk=pk)

    post = get


class AdminPlanDeleteView(SuperuserRequiredMixin, DeleteView):
    model         = Plan
    template_name = "subscriptions/admin/plan_confirm_delete.html"
    success_url   = reverse_lazy("subscriptions:admin_plan_list")

    def form_valid(self, form):
        from django.db.models import ProtectedError
        try:
            response = super().form_valid(form)
            messages.success(self.request, "Plan deleted.")
            return response
        except ProtectedError:
            messages.error(
                self.request,
                "Cannot delete this plan because active subscriptions or payments still reference it. Deactivate it instead.",
            )
            return redirect(self.success_url)


# ─────────────────────────────────────────────────────────────────────────────
# AJAX helpers
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def plan_detail_api(request, plan_slug):
    """JSON endpoint: return plan feature list for dynamic comparison."""
    plan = get_object_or_404(Plan, slug=plan_slug, is_active=True, is_draft=False)
    return JsonResponse({
        "name":          plan.name,
        "price":         str(plan.price),
        "price_display": plan.price_display,
        "is_free":       plan.is_free,
        "tier":          plan.tier,
        "tier_rank":     plan.tier_rank,
        "duration_days": plan.duration_days,
        "features":      plan.feature_list,
    })
