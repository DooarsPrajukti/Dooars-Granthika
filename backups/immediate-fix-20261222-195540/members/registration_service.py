"""
members/registration_service.py
───────────────────────────────
Approval, membership-validity provisioning, and Digital Membership Card QR email
delivery for non-academic library self-registration requests.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.email_service import send_membership_card_email
from members.id_card import build_member_card_verify_url, build_member_id_card_pdf
from members.models import Member, MemberRegistrationRequest
from portal.services import create_portal_notification, provision_portal_account
from subscriptions.features import check_library_quota


def approve_registration_request(reg_req: MemberRegistrationRequest, *, approved_by=None, request=None) -> Member:
    """
    Approve a self-registration request for a non-academic library:
      - Enforces quota & same-library email uniqueness
      - Creates permanent active Member with membership_valid_from / membership_expires_at
      - Provisions portal User account (Member ID login)
      - Generates PDF Digital Membership Card with signed QR verification URL
      - Emails the Digital Card PDF & verification link to the member
    """
    library = reg_req.library
    if library.is_academic_institution:
        raise ValueError("Self-registration is only available for non-academic libraries.")

    if reg_req.status == MemberRegistrationRequest.STATUS_APPROVED and reg_req.member is not None:
        return reg_req.member

    ok_q, err_q = check_library_quota(library, "members", 1)
    if not ok_q:
        raise ValueError(err_q)

    if Member.objects.filter(owner=library.user, email__iexact=reg_req.email).exists():
        raise ValueError("A member with this email already exists in this library.")

    today = timezone.localdate()
    cfg = getattr(library, "member_settings", None)
    validity_days = int(reg_req.validity_days or getattr(cfg, "membership_validity_days", 365) or 365)
    validity_days = max(1, validity_days)

    notes_parts = []
    if reg_req.area_type:
        notes_parts.append(f"[{reg_req.area_type.replace('_', ' ').title()}]")
    notes_parts.append(f"Self-registered ({reg_req.request_code})")
    if reg_req.receipt_number:
        notes_parts.append(f"Receipt: {reg_req.receipt_number}")

    with transaction.atomic():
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
            photo_mime_type=reg_req.photo_mime_type,
            status="active",
            membership_valid_from=today,
            membership_expires_at=today + timedelta(days=validity_days),
        )

        if reg_req.payment_status == MemberRegistrationRequest.PAY_SUBMITTED:
            reg_req.payment_status = MemberRegistrationRequest.PAY_PAID
            reg_req.paid_at = reg_req.paid_at or timezone.now()
            reg_req.receipt_number = reg_req.receipt_number or reg_req.request_code

        reg_req.status = MemberRegistrationRequest.STATUS_APPROVED
        reg_req.member = member
        reg_req.reviewed_by = approved_by
        reg_req.reviewed_at = timezone.now()
        reg_req.save()

    provision_portal_account(member, library=library, send_email=False, request=request)

    verify_url = build_member_card_verify_url(member, request=request)
    pdf_bytes, filename = build_member_id_card_pdf(member, library=library, verify_url=verify_url)
    portal_path = reverse("accounts:signin")
    portal_url = request.build_absolute_uri(portal_path) if request else portal_path
    send_membership_card_email(
        member,
        library,
        pdf_bytes,
        filename,
        verify_url,
        portal_url=portal_url,
    )

    try:
        create_portal_notification(
            library=library,
            member=member,
            notif_type="general",
            title=f"Welcome to {library.library_name}!",
            message=(
                f"Membership active until {member.membership_expires_at.strftime('%d %b %Y')}. "
                f"Your Member ID is {member.member_id}."
            ),
            link_url=reverse("portal:member_dashboard"),
        )
    except Exception:
        pass

    return member
