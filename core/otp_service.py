"""
core/otp_service.py
===================
Channel-based OTP generation, delivery, verification, and account lookup.

Currently supports EMAIL delivery; structured with a channel dispatcher
so SMS / WhatsApp message OTP delivery can be plugged in later without
changing any registration or login view.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from . import email_service
from .models import OTPVerification

OTP_LENGTH = 6
DEFAULT_TTL_MINUTES = 10


def _hash_code(raw_code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{raw_code}".encode("utf-8")).hexdigest()


def mask_email(email: str) -> str:
    """Return a masked email address for safe UI display (e.g. a***n@gmail.com)."""
    if not email or "@" not in email:
        return email or ""
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "*"
    else:
        masked_local = local[0] + ("*" * min(4, len(local) - 2)) + local[-1]
    return f"{masked_local}@{domain}"


# ─────────────────────────────────────────────────────────────────────────────
# Channel delivery dispatcher (Email active now; SMS/WhatsApp ready for future)
# ─────────────────────────────────────────────────────────────────────────────

def _deliver_email_otp(otp_record: OTPVerification, raw_code: str, *, context_label: str, ttl_minutes: int) -> bool:
    if not otp_record.recipient_email:
        return False
    purpose_label = "Registration" if otp_record.purpose == OTPVerification.PURPOSE_REGISTER else "Login"
    return bool(
        email_service.send_otp_email(
            otp_record.recipient_email,
            raw_code,
            purpose_label=purpose_label,
            context_label=context_label or "Dooars Granthika",
            ttl_minutes=ttl_minutes,
        )
    )


def _deliver_sms_otp(otp_record: OTPVerification, raw_code: str, *, context_label: str, ttl_minutes: int) -> bool:
    """Placeholder hook for future SMS/Message OTP delivery."""
    raise NotImplementedError("SMS OTP delivery is not configured yet.")


_CHANNEL_DELIVERERS = {
    OTPVerification.CHANNEL_EMAIL: _deliver_email_otp,
    OTPVerification.CHANNEL_SMS: _deliver_sms_otp,
}


def deliver_otp(otp_record: OTPVerification, raw_code: str, *, context_label: str = "Dooars Granthika", ttl_minutes: int = DEFAULT_TTL_MINUTES) -> bool:
    handler = _CHANNEL_DELIVERERS.get(otp_record.channel)
    if handler is None:
        raise ValueError(f"Unsupported OTP channel: {otp_record.channel}")
    return handler(otp_record, raw_code, context_label=context_label, ttl_minutes=ttl_minutes)


def issue_otp(
    *,
    scope: str,
    purpose: str,
    identifier: str,
    recipient_email: str = "",
    recipient_phone: str = "",
    user=None,
    channel: str = OTPVerification.CHANNEL_EMAIL,
    context_label: str = "Dooars Granthika",
    ttl_minutes: int = DEFAULT_TTL_MINUTES,
):
    """
    Invalidate any prior unused OTPs for (scope, purpose, identifier),
    create a fresh hashed 6-digit OTPVerification record, and send it via `channel`.
    Returns (otp_record, raw_code).
    """
    norm_identifier = (identifier or "").strip().lower()
    OTPVerification.objects.filter(
        scope=scope,
        purpose=purpose,
        identifier=norm_identifier,
        is_used=False,
    ).update(is_used=True)

    raw_code = f"{secrets.randbelow(10 ** OTP_LENGTH):0{OTP_LENGTH}d}"
    salt = secrets.token_hex(16)
    code_hash = _hash_code(raw_code, salt)

    otp_record = OTPVerification.objects.create(
        scope=scope,
        purpose=purpose,
        channel=channel,
        identifier=norm_identifier,
        recipient_email=(recipient_email or "").strip().lower(),
        recipient_phone=(recipient_phone or "").strip(),
        user=user,
        code_salt=salt,
        code_hash=code_hash,
        expires_at=timezone.now() + timedelta(minutes=ttl_minutes),
    )
    deliver_otp(otp_record, raw_code, context_label=context_label, ttl_minutes=ttl_minutes)
    return otp_record, raw_code


def verify_otp(*, scope: str, purpose: str, identifier: str, code: str, otp_id: int | None = None):
    """
    Verify an OTP code.
    Returns (ok: bool, otp_record: OTPVerification | None, error_message: str).
    """
    clean_code = (code or "").strip()
    if not clean_code:
        return False, None, "Please enter the 6-digit OTP."

    norm_identifier = (identifier or "").strip().lower()
    qs = OTPVerification.objects.filter(
        scope=scope,
        purpose=purpose,
        is_used=False,
    )
    if otp_id:
        qs = qs.filter(pk=otp_id)
    elif norm_identifier:
        qs = qs.filter(identifier=norm_identifier)

    otp_record = qs.order_by("-created_at").first()
    if otp_record is None:
        return False, None, "No active OTP found. Please request a new OTP."

    if otp_record.is_expired:
        otp_record.is_used = True
        otp_record.save(update_fields=["is_used"])
        return False, otp_record, "This OTP has expired. Please request a new OTP."

    if otp_record.attempts >= otp_record.max_attempts:
        otp_record.is_used = True
        otp_record.save(update_fields=["is_used"])
        return False, otp_record, "Too many invalid OTP attempts. Please request a new OTP."

    expected_hash = _hash_code(clean_code, otp_record.code_salt)
    if not hmac.compare_digest(expected_hash, otp_record.code_hash):
        otp_record.attempts += 1
        if otp_record.attempts >= otp_record.max_attempts:
            otp_record.is_used = True
            otp_record.save(update_fields=["attempts", "is_used"])
            return False, otp_record, "Too many invalid OTP attempts. Please request a new OTP."
        otp_record.save(update_fields=["attempts"])
        remaining = otp_record.max_attempts - otp_record.attempts
        return False, otp_record, f"Invalid OTP. {remaining} attempt(s) remaining."

    otp_record.is_used = True
    otp_record.save(update_fields=["is_used"])
    return True, otp_record, ""


# ─────────────────────────────────────────────────────────────────────────────
# Account Resolvers (Email ID OR Institutional / Provided ID)
# ─────────────────────────────────────────────────────────────────────────────

def resolve_superuser_account(identifier: str):
    """Find a User by email or username (provided User ID)."""
    clean = (identifier or "").strip()
    if not clean:
        return None
    User = get_user_model()
    return (
        User.objects.filter(
            Q(username__iexact=clean) | Q(email__iexact=clean)
        )
        .order_by("-is_superuser", "id")
        .first()
    )


def resolve_staff_account(identifier: str):
    """Find a StaffMember by Employee ID, Username, or Email."""
    from superuser.models import StaffMember

    clean = (identifier or "").strip()
    if not clean:
        return None
    return (
        StaffMember.objects.select_related("user", "primary_role")
        .filter(
            Q(employee_id__iexact=clean)
            | Q(user__username__iexact=clean)
            | Q(user__email__iexact=clean)
        )
        .first()
    )


def resolve_library_account(identifier: str):
    """
    Find a Library admin User by:
      - Email (institute_email or user.email)
      - Institutional / Library Code (DG-XXXX)
      - Provided Login User ID (user.username, e.g. DG12345678)
    Returns (user, library, email).
    """
    from accounts.models import Library

    clean = (identifier or "").strip()
    if not clean:
        return None, None, ""

    lib = (
        Library.objects.select_related("user")
        .filter(
            Q(library_code__iexact=clean)
            | Q(institute_email__iexact=clean)
            | Q(user__username__iexact=clean)
            | Q(user__email__iexact=clean)
        )
        .first()
    )
    if lib:
        email = lib.institute_email or lib.user.email
        return lib.user, lib, email

    User = get_user_model()
    user = User.objects.filter(
        Q(username__iexact=clean) | Q(email__iexact=clean)
    ).first()
    if user:
        return user, getattr(user, "library", None), user.email
    return None, None, ""


def resolve_portal_member(identifier: str, expected_role: str):
    """
    Find a portal Member for `expected_role` by:
      - Email ID (member.email or user.email)
      - Institutional / Member ID (member.member_id)
      - Provided Portal Username (user.username)
      - Roll Number (member.roll_number, when unambiguous)
    Returns (member, error_message).
    """
    from members.models import Member

    clean = (identifier or "").strip()
    if not clean:
        return None, "Please enter your Email ID or Institutional ID."

    # 1. Exact unique matches first (portal username, member_id, email)
    matches = list(
        Member.objects.select_related("user", "owner", "owner__library")
        .filter(
            Q(user__username__iexact=clean)
            | Q(member_id__iexact=clean)
            | Q(email__iexact=clean)
            | Q(user__email__iexact=clean)
        )
        .order_by("id")[:5]
    )

    if not matches:
        # 2. Fallback to institutional roll_number
        matches = list(
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(roll_number__iexact=clean)
            .order_by("id")[:5]
        )

    if not matches:
        return None, "No matching member account found for that Email or Institutional ID."

    role_matches = [m for m in matches if m.role == expected_role]
    target_pool = role_matches if role_matches else matches

    if len(target_pool) > 1:
        return None, (
            "Multiple accounts matched that ID across libraries. "
            "Please enter your registered Email ID or Portal Username."
        )

    return target_pool[0], ""
