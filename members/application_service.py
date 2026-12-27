from decimal import Decimal

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from subscriptions.features import member_capacity_lock

from .models import Member, MemberApplication, MemberApplicationStatusHistory


def get_application_admission_fee(library, application=None) -> Decimal:
    """Resolve the one-time admission fee (INR) for an application from MemberSettings."""
    from accounts.models import MemberSettings

    if application is not None:
        if application.payment_status == MemberApplication.PAY_PAID and application.admission_fee_amount > Decimal("0.00"):
            return Decimal(str(application.admission_fee_amount)).quantize(Decimal("0.01"))
        if application.status == MemberApplication.STATUS_PAYMENT_PENDING and application.admission_fee_amount > Decimal("0.00"):
            return Decimal(str(application.admission_fee_amount)).quantize(Decimal("0.01"))

    member_cfg = MemberSettings.objects.filter(library=library).first()
    raw_fee = getattr(member_cfg, "membership_fee", None) if member_cfg else Decimal("0.00")
    try:
        fee = Decimal(str(raw_fee or "0.00")).quantize(Decimal("0.01"))
    except Exception:
        fee = Decimal("0.00")
    return max(Decimal("0.00"), fee)


@transaction.atomic
def change_application_status(application, new_status, *, actor=None, applicant_remarks="", internal_remarks=""):
    application = MemberApplication.objects.select_for_update().get(pk=application.pk)
    old_status = application.status
    if old_status == new_status:
        return application
    if new_status not in dict(MemberApplication.STATUS_CHOICES):
        raise ValueError("Unknown application status.")
    if old_status in (MemberApplication.STATUS_REJECTED, MemberApplication.STATUS_ACCOUNT_ACTIVATED):
        raise ValueError("This application is already in a final status.")
    application.status = new_status
    application.applicant_remarks = applicant_remarks.strip()
    application.internal_remarks = internal_remarks.strip()
    if actor:
        application.reviewed_by = actor
    fields = ["status", "applicant_remarks", "internal_remarks", "reviewed_by", "updated_at"]
    application.save(update_fields=fields)
    MemberApplicationStatusHistory.objects.create(
        application=application,
        previous_status=old_status,
        new_status=new_status,
        changed_by=actor,
        applicant_remarks=applicant_remarks.strip(),
        internal_remarks=internal_remarks.strip(),
    )
    return application


@transaction.atomic
def approve_member_application(application, *, actor, enforce_payment=True):
    application = MemberApplication.objects.select_for_update().select_related("library", "department", "class_course").get(pk=application.pk)
    if application.status in (MemberApplication.STATUS_APPROVED, MemberApplication.STATUS_ACCOUNT_ACTIVATED) and application.member_id:
        return application.member, False
    if application.status == MemberApplication.STATUS_REJECTED:
        raise ValueError("A rejected application cannot be approved.")

    fee = get_application_admission_fee(application.library, application=application)
    if enforce_payment and fee > Decimal("0.00") and application.payment_status != MemberApplication.PAY_PAID:
        raise ValueError("Verified admission fee payment is required before activating this member account.")

    owner = application.library.user
    existing_member = Member.objects.filter(owner=owner, email__iexact=application.email).first()
    if existing_member:
        raise ValueError("A member with this email already exists in this institution.")
    if application.category in ("student", "teacher"):
        if not application.department_id or not application.class_course_id:
            raise ValueError("Student and teacher applications require a department and class/course.")
        if application.department.owner_id != owner.pk or application.class_course.owner_id != owner.pk:
            raise ValueError("The department and class/course must belong to this institution.")

    with member_capacity_lock(application.library, 1):
        member = Member.objects.create(
            owner=owner,
            role=application.category,
            first_name=application.first_name,
            last_name=application.last_name,
            email=application.email,
            phone=application.phone,
            date_of_birth=application.date_of_birth,
            gender="O",
            photo=bytes(application.photo),
            photo_mime_type=application.photo_mime_type,
            govt_id_type=application.id_type if application.category == "general" else "",
            govt_id_document=bytes(application.identity_document) if application.identity_document else None,
            govt_id_document_mime=application.identity_document_mime_type if application.identity_document else "",
            govt_id_document_name=application.identity_document_name if application.identity_document else "",
            department=application.department if application.category in ("student", "teacher") else None,
            course=application.class_course if application.category in ("student", "teacher") else None,
            status="active",
        )
    username = member.member_id
    if User.objects.filter(username__iexact=username).exists():
        member.delete()
        raise ValueError("The generated member login ID conflicts with an existing account. Please retry approval.")
    user = User(username=username, email=application.email, first_name=application.first_name, last_name=application.last_name, is_active=True)
    user.set_unusable_password()
    user.save()
    member.user = user
    member.save(update_fields=["user", "updated_at"])

    application.member = member
    application.approved_by = actor
    application.approved_at = timezone.now()
    application.save(update_fields=["member", "approved_by", "approved_at", "updated_at"])
    change_application_status(application, MemberApplication.STATUS_APPROVED, actor=actor, applicant_remarks="Your application was approved.")
    change_application_status(application, MemberApplication.STATUS_ACCOUNT_ACTIVATED, actor=actor, applicant_remarks="Your library account is active. Sign in with your Member ID or registered email and verify the email OTP. No password is used.")
    application.activated_at = timezone.now()
    application.save(update_fields=["activated_at", "updated_at"])
    return member, True


@transaction.atomic
def complete_admission_payment_and_activate(
    application_id,
    *,
    gateway_order_id="",
    gateway_payment_id="",
    gateway_signature="",
    channel="member_portal",
    actor=None,
    amount_paise=None,
):
    """Idempotently verify admission payment state, record Finance transaction, and activate member."""
    from finance.models import Payment as FinancePayment

    application = (
        MemberApplication.objects
        .select_for_update()
        .select_related("library", "department", "class_course")
        .get(pk=application_id)
    )

    if (
        application.payment_status == MemberApplication.PAY_PAID
        and application.member_id
        and application.status == MemberApplication.STATUS_ACCOUNT_ACTIVATED
    ):
        return application.member, False

    fee = get_application_admission_fee(application.library, application=application)
    if fee <= Decimal("0.00"):
        raise ValueError("This application has Free Admission and does not require payment.")

    if amount_paise is not None:
        expected_paise = int((fee * Decimal("100")).quantize(Decimal("1")))
        if int(amount_paise or 0) != expected_paise:
            raise ValueError("Payment amount does not match the required one-time admission fee.")

    if application.gateway_order_id and gateway_order_id and application.gateway_order_id != gateway_order_id:
        raise ValueError("Order ID mismatch for this admission payment.")

    payment_ref = (gateway_payment_id or "").strip()
    order_ref = (gateway_order_id or application.gateway_order_id or "").strip()
    if not payment_ref:
        raise ValueError("Missing Razorpay payment ID.")

    application.admission_fee_amount = fee
    application.payment_status = MemberApplication.PAY_PAID
    application.payment_method = "razorpay"
    if not application.payment_channel:
        application.payment_channel = channel
    if order_ref:
        application.gateway_order_id = order_ref
    application.gateway_payment_id = payment_ref
    application.transaction_id = payment_ref
    application.receipt_number = application.receipt_number or f"ADM-{application.application_number}"
    application.paid_at = application.paid_at or timezone.now()
    application.payment_failure_reason = ""
    application.save(update_fields=[
        "admission_fee_amount",
        "payment_status",
        "payment_method",
        "payment_channel",
        "gateway_order_id",
        "gateway_payment_id",
        "transaction_id",
        "receipt_number",
        "paid_at",
        "payment_failure_reason",
        "updated_at",
    ])

    member, created = approve_member_application(
        application,
        actor=actor or application.library.user,
        enforce_payment=True,
    )

    existing_fin = FinancePayment.objects.select_for_update().filter(
        library=application.library,
        gateway_payment_id=payment_ref,
    ).first()
    if existing_fin is None and order_ref:
        existing_fin = FinancePayment.objects.select_for_update().filter(
            library=application.library,
            gateway_order_id=order_ref,
        ).first()

    if existing_fin is None:
        collected_label = "Member Portal (Razorpay)" if channel == "member_portal" else (
            getattr(actor, "get_full_name", lambda: "")() or getattr(actor, "username", "") or "Admin Desk (Razorpay)"
        )
        FinancePayment.objects.create(
            library=application.library,
            fine=None,
            amount=fee,
            method=FinancePayment.METHOD_ONLINE,
            status=FinancePayment.STATUS_SUCCESS,
            transaction_date=application.paid_at,
            receipt_number=application.receipt_number,
            collected_by=str(collected_label)[:150],
            gateway_order_id=order_ref,
            gateway_payment_id=payment_ref,
            gateway_signature=(gateway_signature or "")[:200],
            transaction_id_snapshot=application.application_number,
            member_name=application.full_name,
            member_id_snapshot=member.member_id,
            book_title="One-Time Admission Fee",
            fine_id_snapshot=application.application_number[:30],
            fine_type_snapshot="Admission Fee",
            fine_amount_snapshot=fee,
        )

    return member, created


@transaction.atomic
def mark_admission_payment_failed(application_id, *, gateway_payment_id="", reason=""):
    """Mark an unpaid admission payment attempt as failed without activating the member."""
    application = MemberApplication.objects.select_for_update().get(pk=application_id)
    if application.payment_status == MemberApplication.PAY_PAID or application.member_id:
        return application
    application.payment_status = MemberApplication.PAY_FAILED
    application.payment_failure_reason = (reason or "Razorpay payment failed.")[:300]
    if gateway_payment_id and not application.gateway_payment_id:
        application.gateway_payment_id = gateway_payment_id[:120]
    application.save(update_fields=[
        "payment_status",
        "payment_failure_reason",
        "gateway_payment_id",
        "updated_at",
    ])
    return application


def send_application_activation_notifications(application, member, *, request=None):
    """Send digital ID card email, portal notification, and realtime event after activation."""
    from django.urls import reverse
    from .application_views import _send_application_update
    from .onboarding_service import build_member_card_package

    library = application.library
    card_bytes, filename, verify_url, login_url = build_member_card_package(
        member, library=library, request=request
    )
    is_png = str(filename or "").lower().endswith(".png") or (
        isinstance(card_bytes, (bytes, bytearray)) and bytes(card_bytes).startswith(b"\x89PNG")
    )
    mime_type = "image/png" if is_png else "application/pdf"
    login_id = getattr(getattr(member, "user", None), "username", None) or member.member_id
    fee_line = ""
    if application.payment_status == MemberApplication.PAY_PAID and application.admission_fee_amount > Decimal("0.00"):
        fee_line = (
            f"Admission Fee Paid: Rs. {application.admission_fee_amount} "
            f"(Transaction ID: {application.transaction_id})\n"
        )
    email_ok = _send_application_update(
        application,
        f"Membership Confirmed, Login ID & Digital Library Card — {library.library_name or 'Dooars Granthika'}",
        (
            f"Your application {application.application_number} was approved.\n\n"
            f"Login ID / Member ID: {login_id}\n"
            f"Library: {library.library_name} ({library.library_code})\n"
            f"{fee_line}"
            f"Sign in at {login_url} with your Member ID ({login_id}) or registered email and verify the email OTP. "
            f"No password is needed.\n\n"
            f"Your Digital Library Membership Card (PNG with scannable QR code and barcode) is attached to this email."
        ),
        attachments=[(filename, card_bytes, mime_type)],
        synchronous=True,
        portal_url=login_url,
        qr_verify_url=verify_url,
    )
    try:
        from portal.services import create_portal_notification
        create_portal_notification(
            library=library,
            member=member,
            title="Membership application approved",
            message="Your account is active. Sign in with your Member ID or registered email and verify the email OTP. No password is used.",
            link_url=reverse("accounts:signin"),
        )
    except Exception:
        pass
    try:
        from core.realtime import publish_live_update
        publish_live_update(library.pk, "registrations", "status_changed")
    except Exception:
        pass
    return email_ok
