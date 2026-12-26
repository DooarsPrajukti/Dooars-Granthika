from __future__ import annotations

import calendar
import logging
from datetime import date, timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from members.models import Member, MemberRenewalRequest

logger = logging.getLogger(__name__)


def add_calendar_months(start_date: date, months: int) -> date:
    """Add calendar months while safely clamping the day to month-end."""
    months = int(months)
    if months < 1 or months > 12:
        raise ValueError("Renewal period must be between 1 and 12 months.")

    month_index = start_date.month - 1 + months
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])

    return date(year, month, day)


def _create_renewal_notification(member, renewal):
    """Notify the member after the renewal has been committed."""
    try:
        from portal.services import create_portal_notification

        library = renewal.library
        create_portal_notification(
            library=library,
            member=member,
            notif_type="general",
            title="Membership Renewed Successfully",
            message=(
                f"Your membership has been renewed for "
                f"{renewal.billing_months} month(s). "
                f"Your membership is valid until "
                f"{member.membership_expires_at.strftime('%d %b %Y')}. "
                f"Your Member ID remains {member.member_id}."
            ),
            link_url=reverse("portal:member_dashboard"),
        )
    except Exception:
        logger.exception(
            "Renewal notification failed for request %s",
            renewal.pk,
        )
    try:
        from core.email_service import send_membership_renewal_approved_email
        send_membership_renewal_approved_email(member, renewal)
    except Exception:
        logger.exception("Renewal email failed for request %s", renewal.pk)


@transaction.atomic
def approve_membership_renewal(
    renewal_request: MemberRenewalRequest,
    *,
    approved_by=None,
) -> Member:
    """
    Approve renewal for an existing General Member.

    This function never creates a new Member or portal User.
    Payment verification and membership approval are separate actions.
    This function only accepts payments already marked as paid.
    """
    renewal = (
        MemberRenewalRequest.objects
        .select_for_update()
        .select_related("library")
        .get(pk=renewal_request.pk)
    )

    if renewal.status == MemberRenewalRequest.STATUS_APPROVED:
        return renewal.member

    if renewal.status == MemberRenewalRequest.STATUS_REJECTED:
        raise ValueError("Rejected renewal requests cannot be approved.")

    if renewal.status != MemberRenewalRequest.STATUS_PENDING_APPROVAL:
        raise ValueError(
            "The renewal request must be pending admin approval."
        )

    library = renewal.library

    # Serialize reactivation with all other member creation/activation paths.
    from accounts.models import Library
    from subscriptions.models import Subscription
    from subscriptions.features import check_library_quota, company_plans_configured
    Library.objects.select_for_update().get(pk=library.pk)
    if company_plans_configured():
        try:
            Subscription.objects.select_for_update().get(library_id=library.pk)
        except Subscription.DoesNotExist as exc:
            raise ValueError("Your library does not have an active subscription plan.") from exc

    if library.is_academic_institution:
        raise ValueError(
            "Membership renewal is only available for non-academic libraries."
        )

    member = (
        Member.objects
        .select_for_update()
        .select_related("user")
        .get(
            pk=renewal.member_id,
            owner=library.user,
            role="general",
        )
    )

    if member.status not in ("active", "membership_closed"):
        raise ValueError(
            "This member's current status does not allow membership renewal."
        )

    if member.status != "active":
        allowed, error = check_library_quota(library, "members", 1)
        if not allowed:
            raise ValueError(error)

    if not member.user_id:
        raise ValueError(
            "The member's existing portal login is missing. "
            "Resolve the account link before approving renewal."
        )

    months = int(renewal.billing_months or 0)
    if months < 1 or months > 12:
        raise ValueError("Invalid renewal period. Choose 1 to 12 months.")

    if renewal.fee_amount > 0:
        if renewal.payment_status != MemberRenewalRequest.PAY_PAID:
            raise ValueError(
                "Payment must be separately verified by an administrator "
                "before membership renewal approval."
            )
    else:
        renewal.payment_status = MemberRenewalRequest.PAY_NOT_REQUIRED

    today = timezone.localdate()
    previous_expiry = member.membership_expires_at

    if previous_expiry and previous_expiry >= today:
        expiry_base = previous_expiry
        new_term_start = previous_expiry + timedelta(days=1)
    else:
        expiry_base = today
        new_term_start = today

    new_expiry = add_calendar_months(expiry_base, months)

    if new_expiry < new_term_start:
        raise ValueError("Calculated renewal dates are invalid.")

    member.status = "active"
    member.membership_valid_from = new_term_start
    member.membership_expires_at = new_expiry

    # A new active membership term begins a fresh clearance cycle.
    member.clearance_status = "pending"
    member.clearance_date = None
    member.cleared_by = None

    member.save(update_fields=[
        "status",
        "membership_valid_from",
        "membership_expires_at",
        "clearance_status",
        "clearance_date",
        "cleared_by",
        "updated_at",
    ])

    renewal.validity_days = (new_expiry - new_term_start).days + 1
    renewal.status = MemberRenewalRequest.STATUS_APPROVED
    renewal.reviewed_by = approved_by
    renewal.reviewed_at = timezone.now()

    renewal.save(update_fields=[
        "payment_status",
        "paid_at",
        "receipt_number",
        "validity_days",
        "status",
        "reviewed_by",
        "reviewed_at",
        "updated_at",
    ])

    # Reactivate the same linked portal login.
    from portal.services import sync_member_portal_status
    sync_member_portal_status(member)

    transaction.on_commit(
        lambda: _create_renewal_notification(member, renewal)
    )

    return member


def deliver_renewal_membership_card(
    renewal_request: MemberRenewalRequest,
    *,
    request=None,
) -> bool:
    """Email the updated A5 membership card; safe to retry independently."""
    renewal = (
        MemberRenewalRequest.objects
        .select_related("library", "member", "member__user")
        .get(pk=renewal_request.pk)
    )

    if renewal.status != MemberRenewalRequest.STATUS_APPROVED:
        raise ValueError(
            "Approve the renewal before sending the updated membership card."
        )

    if renewal.membership_card_email_sent:
        return True

    member = renewal.member
    library = renewal.library

    try:
        from core.email_service import send_membership_card_email
        from members.id_card import (
            build_member_card_verify_url,
            build_member_membership_a5_pdf,
        )

        verify_url = build_member_card_verify_url(
            member,
            request=request,
        )

        pdf_bytes, filename = build_member_membership_a5_pdf(
            member,
            library=library,
            verify_url=verify_url,
        )

        portal_path = reverse("accounts:signin")
        portal_url = (
            request.build_absolute_uri(portal_path)
            if request else portal_path
        )

        sent = send_membership_card_email(
            member,
            library,
            pdf_bytes,
            filename,
            verify_url,
            portal_url=portal_url,
            synchronous=True,
        )

        if not sent:
            raise RuntimeError(
                "Updated membership card email was not accepted by the email backend."
            )

        renewal.membership_card_email_sent = True
        renewal.membership_card_email_sent_at = timezone.now()
        renewal.membership_card_email_error = ""

        renewal.save(update_fields=[
            "membership_card_email_sent",
            "membership_card_email_sent_at",
            "membership_card_email_error",
            "updated_at",
        ])

        return True

    except Exception as exc:
        logger.exception(
            "Renewal card email failed for request %s",
            renewal.pk,
        )

        renewal.membership_card_email_sent = False
        renewal.membership_card_email_sent_at = None
        renewal.membership_card_email_error = str(exc)[:4000]

        renewal.save(update_fields=[
            "membership_card_email_sent",
            "membership_card_email_sent_at",
            "membership_card_email_error",
            "updated_at",
        ])

        return False
