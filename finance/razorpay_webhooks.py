"""Idempotent processing for signed Razorpay payment events."""

from decimal import Decimal

from django.db import transaction

from finance.models import Payment as FinePayment
from subscriptions.models import Payment as SubscriptionPayment


def _amount_matches(amount, amount_paise):
    return int(Decimal(str(amount)) * 100) == int(amount_paise or 0)


@transaction.atomic
def process_razorpay_event(library, event, payload):
    """Process supported signed events; only captured/full payments settle."""
    data = payload.get("payload") or {}
    payment_entity = ((data.get("payment") or {}).get("entity") or {})
    order_entity = ((data.get("order") or {}).get("entity") or {})

    if event == "order.paid":
        if not payment_entity or order_entity.get("status") != "paid":
            return False
        if (order_entity.get("id") != payment_entity.get("order_id")
                or order_entity.get("currency") != payment_entity.get("currency")
                or int(order_entity.get("amount_paid") or 0) != int(payment_entity.get("amount") or 0)):
            return False
    elif event not in {"payment.authorized", "payment.captured", "payment.failed"}:
        return False

    order_id = payment_entity.get("order_id") or order_entity.get("id")
    payment_id = payment_entity.get("id", "")
    currency = payment_entity.get("currency", "")
    amount_paise = payment_entity.get("amount")
    if not order_id or not payment_id:
        return False

    fine_payment = FinePayment.objects.select_for_update().filter(
        library=library, gateway_order_id=order_id,
    ).first()
    subscription_payment = SubscriptionPayment.objects.select_for_update().filter(
        library=library, gateway_order_id=order_id,
    ).first()
    matched = False
    for payment in (fine_payment, subscription_payment):
        if (payment is None
                or getattr(payment, "currency", "INR") != currency
                or not _amount_matches(payment.amount, amount_paise)):
            continue
        matched = True
        if event == "payment.authorized":
            if payment.status == payment.STATUS_PENDING and not payment.gateway_payment_id:
                payment.gateway_payment_id = payment_id
                payment.save(update_fields=["gateway_payment_id", "updated_at"])
            continue
        if event == "payment.failed":
            if payment.status == payment.STATUS_PENDING:
                # A failed payment attempt does not necessarily close the
                # Razorpay Order; Checkout may retry another payment on it.
                payment.gateway_payment_id = payment_id
                payment.save(update_fields=["gateway_payment_id", "updated_at"])
            continue

        if payment_entity.get("status") != "captured" or payment.status == payment.STATUS_FAILED:
            continue
        if payment.status == payment.STATUS_PENDING:
            if isinstance(payment, FinePayment):
                payment.mark_success(gateway_payment_id=payment_id)
            else:
                payment.gateway_payment_id = payment_id
                payment.save(update_fields=["gateway_payment_id", "updated_at"])
                payment.mark_success()
    return matched
