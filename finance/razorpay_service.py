"""Shared server-side Razorpay Test Mode order and capture verification."""

from decimal import Decimal


class RazorpayVerificationError(Exception):
    """Raised when Razorpay cannot confirm a captured payment for an order."""


def amount_to_paise(amount) -> int:
    return int(Decimal(str(amount)) * 100)


def create_fine_order(*, library, fine, collected_by, credentials):
    """Create or reuse one pending Razorpay order for an unpaid fine."""
    from django.db import transaction
    from finance.models import Fine, Payment, generate_receipt_number
    import razorpay

    if not credentials.is_configured():
        raise RazorpayVerificationError("Razorpay Test Mode credentials are not configured.")

    with transaction.atomic():
        locked_fine = Fine.objects.for_library(library).select_for_update().get(pk=fine.pk)
        if locked_fine.status != Fine.STATUS_UNPAID:
            raise RazorpayVerificationError("This fine is already settled.")
        if Payment.objects.filter(
                library=library, fine=locked_fine, status=Payment.STATUS_SUCCESS
        ).exists():
            raise RazorpayVerificationError("This fine already has a successful payment record.")

        payment = Payment.objects.select_for_update().filter(
            library=library,
            fine=locked_fine,
            status=Payment.STATUS_PENDING,
            method=Payment.METHOD_ONLINE,
        ).order_by("-pk").first()
        if payment and payment.gateway_order_id and payment.amount == locked_fine.amount:
            return payment
        if payment and payment.gateway_order_id:
            payment.mark_failed()
            payment = None

        if payment is None:
            payment = Payment.objects.create(
                fine=locked_fine,
                amount=locked_fine.amount,
                method=Payment.METHOD_ONLINE,
                status=Payment.STATUS_PENDING,
                receipt_number=generate_receipt_number(library),
                library=library,
                collected_by=collected_by,
            )

        client = razorpay.Client(auth=(credentials.key_id, credentials.key_secret))
        order = client.order.create({
            "amount": amount_to_paise(locked_fine.amount),
            "currency": "INR",
            "receipt": payment.receipt_number,
            "notes": {"fine_id": locked_fine.fine_id, "library_id": str(library.pk)},
        })
        payment.gateway_order_id = order["id"]
        payment.save(update_fields=["gateway_order_id", "updated_at"])
        return payment


def verify_and_capture_payment(client, *, order_id, payment_id, signature, amount, currency="INR"):
    """Verify the Checkout HMAC, capture authorized payments, and validate totals.

    Signature verification is delegated to Razorpay's SDK. The SDK computes the
    HMAC-SHA256 over ``order_id|payment_id`` using the API Key Secret.
    """
    try:
        client.utility.verify_payment_signature({
            "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": signature,
        })
        expected_amount = amount_to_paise(amount)
        remote_payment = client.payment.fetch(payment_id)
        if (remote_payment.get("order_id") != order_id
                or int(remote_payment.get("amount") or 0) != expected_amount
                or remote_payment.get("currency") != currency):
            raise RazorpayVerificationError("Payment details do not match the pending order.")

        if remote_payment.get("status") == "authorized":
            client.payment.capture(payment_id, expected_amount)
            remote_payment = client.payment.fetch(payment_id)

        remote_order = client.order.fetch(order_id)
    except RazorpayVerificationError:
        raise
    except Exception as exc:
        raise RazorpayVerificationError("Razorpay payment verification failed.") from exc

    if (remote_payment.get("status") != "captured"
            or remote_order.get("status") != "paid"
            or int(remote_order.get("amount_paid") or 0) != expected_amount
            or remote_order.get("currency") != currency):
        raise RazorpayVerificationError("Payment is not captured and paid in full.")
    return remote_payment, remote_order


def reconcile_razorpay_order(client, *, order_id, amount, currency="INR"):
    """Query Razorpay directly for the latest payment/order state of an order."""
    expected_amount = amount_to_paise(amount)
    try:
        remote_order = client.order.fetch(order_id) or {}
        payments_resp = client.order.payments(order_id) or {}
    except Exception as exc:
        raise RazorpayVerificationError("Unable to query Razorpay order status.") from exc

    items = payments_resp.get("items") or []
    order_status = (remote_order.get("status") or "").lower()
    order_paid = int(remote_order.get("amount_paid") or 0)
    order_currency = (remote_order.get("currency") or "").upper()

    for item in items:
        if (
            (item.get("status") or "").lower() == "captured"
            and int(item.get("amount") or 0) == expected_amount
            and (item.get("currency") or "").upper() == currency.upper()
            and order_status == "paid"
            and order_paid >= expected_amount
            and (not order_currency or order_currency == currency.upper())
        ):
            return {"state": "captured", "payment": item, "order": remote_order}

    for item in items:
        if (
            (item.get("status") or "").lower() == "authorized"
            and int(item.get("amount") or 0) == expected_amount
            and (item.get("currency") or "").upper() == currency.upper()
        ):
            try:
                client.payment.capture(item.get("id", ""), expected_amount)
                refreshed = client.payment.fetch(item.get("id", "")) or {}
                refreshed_order = client.order.fetch(order_id) or remote_order
                if (
                    (refreshed.get("status") or "").lower() == "captured"
                    and (refreshed_order.get("status") or "").lower() == "paid"
                    and int(refreshed_order.get("amount_paid") or 0) >= expected_amount
                ):
                    return {"state": "captured", "payment": refreshed, "order": refreshed_order}
            except Exception:
                return {"state": "authorized", "payment": item, "order": remote_order}

    failed_items = [i for i in items if (i.get("status") or "").lower() == "failed"]
    if failed_items and len(failed_items) == len(items):
        last_fail = failed_items[-1]
        return {
            "state": "failed",
            "payment": last_fail,
            "order": remote_order,
            "reason": last_fail.get("error_description") or last_fail.get("error_reason") or "Payment failed at Razorpay.",
        }

    return {"state": "pending", "payment": None, "order": remote_order}
