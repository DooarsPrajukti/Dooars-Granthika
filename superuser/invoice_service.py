"""Shared invoice settlement helpers (Cash & Razorpay Online only)."""

from __future__ import annotations

from django.db import transaction as db_txn
from django.utils import timezone


def create_invoice_razorpay_order(invoice) -> dict:
    """Create a Razorpay Test Mode order for an unpaid/overdue company Invoice."""
    import razorpay
    from finance.razorpay_config import get_razorpay_credentials
    from finance.razorpay_service import RazorpayVerificationError, amount_to_paise
    from superuser.models import Invoice

    if invoice.status not in (Invoice.STATUS_UNPAID, Invoice.STATUS_OVERDUE):
        raise RazorpayVerificationError(f"Invoice {invoice.number} is already {invoice.get_status_display().lower()}.")

    creds = get_razorpay_credentials(platform_only=True)
    if not creds.is_configured():
        raise RazorpayVerificationError("Razorpay Test Mode credentials are not configured.")

    amount_paise = amount_to_paise(invoice.total)
    if amount_paise <= 0:
        raise RazorpayVerificationError("Invoice amount must be positive for online payment.")

    client = razorpay.Client(auth=(creds.key_id, creds.key_secret))
    order = client.order.create({
        "amount": amount_paise,
        "currency": "INR",
        "receipt": invoice.number[:40],
        "notes": {
            "invoice_id": str(invoice.pk),
            "invoice_number": invoice.number,
            "library_id": str(invoice.library_id),
        },
    })
    return {
        "order_id": order["id"],
        "amount": amount_paise,
        "key_id": creds.key_id,
        "invoice_number": invoice.number,
        "library_name": invoice.library.library_name if invoice.library_id else "Dooars Granthika",
        "test_mode": True,
    }


def settle_invoice_payment(
    invoice,
    *,
    method: str,
    actor=None,
    gateway_reference: str = "",
    notes: str = "",
):
    """Atomically mark an unpaid/overdue company Invoice paid in Cash or Razorpay."""
    from superuser.models import ActivityLog, BillingTransaction, Invoice

    clean_method = "cash" if method == "cash" else "razorpay"
    gateway_label = "Cash" if clean_method == "cash" else "Razorpay"

    with db_txn.atomic():
        locked = Invoice.objects.select_for_update().select_related("library", "accounts_subscription").get(pk=invoice.pk)
        if locked.status == Invoice.STATUS_PAID:
            existing_tx = locked.billing_transactions.filter(status=BillingTransaction.STATUS_PAID).first()
            return locked, existing_tx, False

        today = timezone.localdate()
        locked.status = Invoice.STATUS_PAID
        locked.paid_date = today
        if notes:
            locked.notes = f"{locked.notes}\n{notes}".strip() if locked.notes else notes
        locked.save(update_fields=["status", "paid_date", "notes", "updated_at"])

        tx = BillingTransaction.objects.create(
            library=locked.library,
            accounts_subscription=locked.accounts_subscription,
            invoice=locked,
            plan_name=locked.plan_name,
            library_name=locked.library_name or (locked.library.library_name if locked.library_id else ""),
            status=BillingTransaction.STATUS_PAID,
            type=BillingTransaction.TYPE_RENEWAL,
            amount=locked.total,
            currency="INR",
            gateway=gateway_label,
            gateway_reference=gateway_reference,
            payment_method=clean_method,
            subtotal=locked.amount,
            tax_amount=locked.tax_amount,
            net_amount=locked.total,
            period_start=locked.period_start,
            period_end=locked.period_end,
            notes=notes,
        )

    ActivityLog.log(
        action=f"invoice_paid_{clean_method}",
        user=actor,
        model_name="Invoice",
        object_id=locked.pk,
        notes=f"Invoice {locked.number} settled via {gateway_label} (₹{locked.total})",
    )
    return locked, tx, True


def verify_and_settle_invoice_razorpay(
    invoice,
    *,
    order_id: str,
    payment_id: str,
    signature: str,
    actor=None,
):
    """Verify Razorpay Checkout signature + capture and settle the Invoice."""
    import razorpay
    from finance.razorpay_config import get_razorpay_credentials
    from finance.razorpay_service import RazorpayVerificationError, verify_and_capture_payment

    creds = get_razorpay_credentials(platform_only=True)
    if not creds.is_configured():
        raise RazorpayVerificationError("Razorpay Test Mode credentials are not configured.")

    client = razorpay.Client(auth=(creds.key_id, creds.key_secret))
    verify_and_capture_payment(
        client,
        order_id=order_id,
        payment_id=payment_id,
        signature=signature,
        amount=invoice.total,
        currency="INR",
    )
    return settle_invoice_payment(
        invoice,
        method="razorpay",
        actor=actor,
        gateway_reference=payment_id,
        notes=f"Paid online via Razorpay (Order: {order_id}, Payment: {payment_id})",
    )
