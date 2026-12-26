"""
Approval and independent email delivery for self-registration.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.email_service import (
    send_membership_card_email,
    send_portal_credentials_email,
)
from members.id_card import (
    build_member_card_verify_url,
    build_member_membership_a5_pdf,
)
from members.models import Member, MemberRegistrationRequest
from portal.services import create_portal_notification, provision_portal_account
from subscriptions.features import member_capacity_lock

logger = logging.getLogger(__name__)


def _save_delivery_result(reg_req, delivery, success, error=""):
    """Persist the independent result for one registration email."""
    fields = {
        "credentials": (
            "credentials_email_sent",
            "credentials_email_sent_at",
            "credentials_email_error",
        ),
        "card": (
            "membership_card_email_sent",
            "membership_card_email_sent_at",
            "membership_card_email_error",
        ),
    }

    if delivery not in fields:
        raise ValueError("Unknown registration email delivery type.")

    sent_field, sent_at_field, error_field = fields[delivery]

    setattr(reg_req, sent_field, bool(success))
    setattr(
        reg_req,
        sent_at_field,
        timezone.now() if success else None,
    )
    setattr(
        reg_req,
        error_field,
        "" if success else (str(error or "Email backend did not accept the message.")[:4000]),
    )

    reg_req.save(update_fields=[
        sent_field,
        sent_at_field,
        error_field,
        "updated_at",
    ])


def _deliver_credentials_email(reg_req, member, library, request=None):
    """Provision the portal account and send the login confirmation email."""
    if reg_req.credentials_email_sent:
        return True

    try:
        portal_user, _, _ = provision_portal_account(
            member,
            library=library,
            send_email=False,
            request=request,
        )

        if portal_user is None:
            portal_user = getattr(member, "user", None)

        if portal_user is None:
            raise RuntimeError(
                "Portal account is unavailable. Check the library's "
                "Member Portal subscription feature."
            )

        portal_path = reverse("accounts:signin")
        portal_url = (
            request.build_absolute_uri(portal_path)
            if request else portal_path
        )

        # This system uses passwordless Email OTP login.
        # The password argument is retained for function compatibility;
        # no raw password is included in the email.
        sent = send_portal_credentials_email(
            member,
            portal_user.username,
            "",
            library,
            portal_url=portal_url,
            synchronous=True,
        )

        if not sent:
            raise RuntimeError(
                "Login confirmation email was not accepted by the email backend."
            )

        _save_delivery_result(reg_req, "credentials", True)
        logger.info(
            "Registration login email accepted for request=%s member=%s",
            reg_req.pk,
            member.pk,
        )
        return True

    except Exception as exc:
        logger.exception(
            "Registration login email failed for request=%s",
            reg_req.pk,
        )
        _save_delivery_result(reg_req, "credentials", False, str(exc))
        return False


def _deliver_membership_card_email(reg_req, member, library, request=None):
    """Generate and synchronously email the printable A5 membership card."""
    if reg_req.membership_card_email_sent:
        return True

    try:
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
                "A5 membership card email was not accepted by the email backend."
            )

        _save_delivery_result(reg_req, "card", True)
        logger.info(
            "Registration A5 card email accepted for request=%s member=%s",
            reg_req.pk,
            member.pk,
        )
        return True

    except Exception as exc:
        logger.exception(
            "Registration A5 card email failed for request=%s",
            reg_req.pk,
        )
        _save_delivery_result(reg_req, "card", False, str(exc))
        return False


def approve_registration_request(
    reg_req: MemberRegistrationRequest,
    *,
    approved_by=None,
    request=None,
    delivery=None,
) -> Member:
    """
    Idempotently approve a registration and independently deliver:
      - login confirmation email
      - A5 digital membership card PDF email

    delivery=None attempts both unsent emails.
    delivery='credentials' retries only the login email.
    delivery='card' retries only the A5 card email.
    """
    library = reg_req.library

    if library.is_academic_institution:
        raise ValueError(
            "Self-registration is only available for non-academic libraries."
        )

    if reg_req.status == MemberRegistrationRequest.STATUS_REJECTED:
        raise ValueError("Rejected applications cannot be approved.")

    if reg_req.status not in (
        MemberRegistrationRequest.STATUS_PENDING_APPROVAL,
        MemberRegistrationRequest.STATUS_WAITING_LIST,
        MemberRegistrationRequest.STATUS_APPROVED,
    ):
        raise ValueError("This application is not ready for approval.")

    if delivery not in (None, "credentials", "card"):
        raise ValueError("Invalid email delivery action.")

    member = reg_req.member
    newly_created = False

    if member is None:
        if delivery is not None:
            raise ValueError(
                "Approve the registration before retrying an email."
            )

        if Member.objects.filter(
            owner=library.user,
            email__iexact=reg_req.email,
        ).exists():
            raise ValueError(
                "A member with this email already exists in this library."
            )

        today = timezone.localdate()
        cfg = getattr(library, "member_settings", None)
        validity_days = int(
            reg_req.validity_days
            or getattr(cfg, "membership_validity_days", 365)
            or 365
        )
        validity_days = max(1, validity_days)

        notes_parts = []
        if reg_req.area_type:
            notes_parts.append(
                f"[{reg_req.area_type.replace('_', ' ').title()}]"
            )
        notes_parts.append(
            f"Self-registered ({reg_req.request_code})"
        )
        if reg_req.receipt_number:
            notes_parts.append(f"Receipt: {reg_req.receipt_number}")

        with member_capacity_lock(library, 1):
            member = Member.objects.create(
                owner=library.user,
                role="general",
                first_name=reg_req.first_name,
                last_name=reg_req.last_name,
                email=reg_req.email,
                phone=reg_req.phone,
                date_of_birth=reg_req.date_of_birth,
                gender=reg_req.gender,
                address=reg_req.address,
                specialization=reg_req.occupation or None,
                roll_number=reg_req.govt_id or None,
                academic_notes=" ".join(notes_parts),
                photo=reg_req.photo,
                photo_mime_type=(reg_req.photo_mime_type or "image/jpeg"),
                status="active",
                membership_valid_from=today,
                membership_expires_at=today + timedelta(days=validity_days),
            )

            if (
                reg_req.payment_status
                == MemberRegistrationRequest.PAY_SUBMITTED
            ):
                reg_req.payment_status = MemberRegistrationRequest.PAY_PAID
                reg_req.paid_at = reg_req.paid_at or timezone.now()
                reg_req.receipt_number = (
                    reg_req.receipt_number or reg_req.request_code
                )

            reg_req.status = MemberRegistrationRequest.STATUS_APPROVED
            reg_req.member = member
            reg_req.reviewed_by = approved_by
            reg_req.reviewed_at = timezone.now()
            reg_req.save()

        newly_created = True

    elif reg_req.status != MemberRegistrationRequest.STATUS_APPROVED:
        reg_req.status = MemberRegistrationRequest.STATUS_APPROVED
        reg_req.reviewed_by = approved_by
        reg_req.reviewed_at = timezone.now()
        reg_req.save(update_fields=[
            "status",
            "reviewed_by",
            "reviewed_at",
            "updated_at",
        ])

    if delivery in (None, "credentials"):
        _deliver_credentials_email(
            reg_req,
            member,
            library,
            request=request,
        )

    if delivery in (None, "card"):
        _deliver_membership_card_email(
            reg_req,
            member,
            library,
            request=request,
        )

    if newly_created:
        try:
            create_portal_notification(
                library=library,
                member=member,
                notif_type="general",
                title=f"Welcome to {library.library_name}!",
                message=(
                    f"Membership active until "
                    f"{member.membership_expires_at.strftime('%d %b %Y')}. "
                    f"Your Member ID is {member.member_id}."
                ),
                link_url=reverse("portal:member_dashboard"),
            )
        except Exception:
            logger.exception(
                "Welcome notification failed for member %s",
                member.pk,
            )

    # Expose persisted results to the calling view.
    member._registration_credentials_email_sent = (
        reg_req.credentials_email_sent
    )
    member._registration_credentials_email_error = (
        reg_req.credentials_email_error
    )
    member._registration_card_email_sent = (
        reg_req.membership_card_email_sent
    )
    member._registration_card_email_error = (
        reg_req.membership_card_email_error
    )
    member._registration_newly_created = newly_created

    return member
