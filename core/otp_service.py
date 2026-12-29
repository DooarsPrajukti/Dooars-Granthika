"""
core/otp_service.py
===================
Channel-based OTP generation, delivery, verification, rate limiting, and account lookup.

Currently supports EMAIL delivery (synchronously verified so callers know
immediately if SMTP delivery fails); structured with a channel dispatcher
so SMS / WhatsApp message OTP delivery can be plugged in later without
changing any registration or login view.

Account Lookup Policy:
- Company / Superuser / Staff: Employee ID + Email OTP only
- Library Admin:               User ID OR Email ID + Email OTP
- Portal Users (Student/Teacher/Member): User ID OR Email ID + Email OTP
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import email_service
from .models import OTPVerification
from .security import check_rate_limit

logger = logging.getLogger(__name__)

OTP_LENGTH = 6
DEFAULT_TTL_MINUTES = 10
OTP_RESEND_COOLDOWN_SECONDS = 30
OTP_SEND_LIMIT_PER_IDENTIFIER = 5
OTP_SEND_LIMIT_PER_IP = 20
OTP_SEND_WINDOW_SECONDS = 15 * 60
OTP_VERIFY_LIMIT_PER_IP = 30
OTP_VERIFY_WINDOW_SECONDS = 15 * 60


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


def check_otp_send_rate_limit(*, scope: str, identifier: str, ip_address: str = ""):
    """Enforce per-identifier and per-IP OTP send limits. Returns (allowed, error_message)."""
    norm_id = (identifier or "").strip().lower()
    if norm_id:
        ok_id, _ = check_rate_limit(
            f"otp_send:{scope}:{norm_id}",
            limit=OTP_SEND_LIMIT_PER_IDENTIFIER,
            window_seconds=OTP_SEND_WINDOW_SECONDS,
        )
        if not ok_id:
            return False, "Too many OTP requests for this account. Please wait a few minutes and try again."
    if ip_address:
        ok_ip, _ = check_rate_limit(
            f"otp_send_ip:{ip_address}",
            limit=OTP_SEND_LIMIT_PER_IP,
            window_seconds=OTP_SEND_WINDOW_SECONDS,
        )
        if not ok_ip:
            return False, "Too many OTP requests from this network. Please wait a few minutes and try again."
    return True, ""


def check_otp_verify_rate_limit(*, ip_address: str = ""):
    """Enforce per-IP OTP verification attempt limit. Returns (allowed, error_message)."""
    if ip_address:
        ok_ip, _ = check_rate_limit(
            f"otp_verify_ip:{ip_address}",
            limit=OTP_VERIFY_LIMIT_PER_IP,
            window_seconds=OTP_VERIFY_WINDOW_SECONDS,
        )
        if not ok_ip:
            return False, "Too many verification attempts. Please wait a few minutes and try again."
    return True, ""


def seconds_until_resend(*, scope: str, purpose: str, identifier: str, cooldown_seconds: int = OTP_RESEND_COOLDOWN_SECONDS) -> int:
    """Return remaining cooldown seconds before another OTP can be resent."""
    norm_identifier = (identifier or "").strip().lower()
    if not norm_identifier or cooldown_seconds <= 0:
        return 0
    latest = (
        OTPVerification.objects.filter(scope=scope, purpose=purpose, identifier=norm_identifier)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if not latest:
        return 0
    elapsed = (timezone.now() - latest).total_seconds()
    remaining = int(round(cooldown_seconds - elapsed))
    return max(0, remaining)


# ─────────────────────────────────────────────────────────────────────────────
# Channel delivery dispatcher (Email active now; SMS/WhatsApp ready for future)
# ─────────────────────────────────────────────────────────────────────────────

def _deliver_email_otp(otp_record: OTPVerification, raw_code: str, *, context_label: str, ttl_minutes: int) -> bool:
    if not otp_record.recipient_email:
        return False
    if otp_record.purpose == OTPVerification.PURPOSE_REGISTER:
        purpose_label = "Registration"
    elif otp_record.purpose == OTPVerification.PURPOSE_CLASSROOM_DELETE:
        purpose_label = "Classroom Deletion"
    else:
        purpose_label = "Login"
    try:
        return bool(
            email_service.send_otp_email(
                otp_record.recipient_email,
                raw_code,
                purpose_label=purpose_label,
                context_label=context_label or "Dooars Granthika",
                ttl_minutes=ttl_minutes,
            )
        )
    except Exception as exc:
        logger.exception("OTP email delivery raised error for %s: %s", otp_record.recipient_email, exc)
        return False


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
    If delivery fails, immediately invalidates the OTP record and returns
    (None, "").
    Returns (otp_record | None, raw_code).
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

    sent = deliver_otp(otp_record, raw_code, context_label=context_label, ttl_minutes=ttl_minutes)
    if not sent:
        otp_record.is_used = True
        otp_record.save(update_fields=["is_used"])
        logger.error(
            "OTP delivery failed (scope=%s, purpose=%s, email=%s)",
            scope,
            purpose,
            otp_record.recipient_email,
        )
        return None, ""

    return otp_record, raw_code


def verify_otp(
    *,
    scope: str,
    purpose: str,
    identifier: str,
    code: str,
    otp_id: int | None = None,
    expected_user=None,
):
    """
    Atomically verify an OTP code (prevents TOCTOU race conditions on concurrent requests).
    Returns (ok: bool, otp_record: OTPVerification | None, error_message: str).
    """
    clean_code = (code or "").strip()
    if not clean_code or not clean_code.isdigit() or len(clean_code) != OTP_LENGTH:
        return False, None, f"Please enter a valid {OTP_LENGTH}-digit numeric OTP."

    norm_identifier = (identifier or "").strip().lower()

    with transaction.atomic():
        qs = OTPVerification.objects.select_for_update().filter(
            scope=scope,
            purpose=purpose,
            is_used=False,
        )
        if otp_id:
            qs = qs.filter(pk=otp_id)
        if norm_identifier:
            qs = qs.filter(identifier=norm_identifier)
        if expected_user is not None:
            qs = qs.filter(user=expected_user)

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
# Account Resolvers
# - Company / Superuser / Staff: Employee ID + Email OTP only
# - Library Users / Admin:       User ID OR Email ID + Email OTP
# ─────────────────────────────────────────────────────────────────────────────

def resolve_superuser_account(identifier: str):
    """Find a Company Superuser / CEO strictly by Employee ID (`user.username`) — email login is not allowed."""
    clean = (identifier or "").strip()
    if not clean or "@" in clean:
        return None
    User = get_user_model()
    return (
        User.objects.filter(username__iexact=clean)
        .order_by("-is_superuser", "id")
        .first()
    )


def resolve_staff_account(identifier: str):
    """
    Find a Company Staff / Board Member strictly by Employee ID (`employee_id`).
    Email ID and User ID are not used for company/staff OTP sign-in.
    """
    from superuser.models import StaffMember

    clean = (identifier or "").strip()
    if not clean or "@" in clean:
        return None
    return (
        StaffMember.objects.select_related("user", "primary_role")
        .filter(employee_id__iexact=clean)
        .first()
    )


def is_member_portal_login_eligible(member) -> bool:
    """Return True if a Member + Library + User can enter the Member/Teacher Portal."""
    if member is None:
        return False
    user = getattr(member, "user", None)
    if user is None or not getattr(user, "is_active", False):
        return False
    if getattr(member, "role", None) not in ("student", "teacher", "general"):
        return False
    if getattr(member, "status", "") != "active":
        return False
    try:
        lib = member.owner.library
    except Exception:
        lib = None
    return lib is not None


def resolve_email_library_memberships(identifier_email: str) -> list:
    """Return deduplicated (per library) portal-eligible Members sharing ``identifier_email``.

    Includes active Student, Teacher, and General Member portal accounts;
    ordered deterministically by library name and PK.
    """
    from members.models import Member

    clean_email = (identifier_email or "").strip().lower()
    if not clean_email or "@" not in clean_email:
        return []

    qs = (
        Member.objects.select_related("user", "owner", "owner__library")
        .filter(
            Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email),
            user__isnull=False,
        )
        .order_by("owner__library__library_name", "owner__library__id", "id")
    )

    eligible = []
    seen_library_ids = set()
    for m in qs:
        if not is_member_portal_login_eligible(m):
            continue
        lib = m.owner.library
        if lib.pk in seen_library_ids:
            continue
        seen_library_ids.add(lib.pk)
        eligible.append(m)
    return eligible


def resolve_email_admin_libraries(identifier_email: str) -> list:
    """Return deduplicated active Library objects whose admin account matches ``identifier_email``.

    Checks ``Library.institute_email`` and ``Library.user.email`` while excluding
    superuser/staff users and keeping deterministic ordering.
    """
    from accounts.models import Library

    clean_email = (identifier_email or "").strip().lower()
    if not clean_email or "@" not in clean_email:
        return []

    qs = (
        Library.objects.select_related("user")
        .filter(
            Q(institute_email__iexact=clean_email) | Q(user__email__iexact=clean_email),
            user__isnull=False,
            user__is_active=True,
            user__is_superuser=False,
        )
        .filter(user__staff_profile__isnull=True)
        .order_by("library_name", "id")
    )

    eligible = []
    seen_library_ids = set()
    for lib in qs:
        if lib.pk in seen_library_ids:
            continue
        seen_library_ids.add(lib.pk)
        eligible.append(lib)
    return eligible


def resolve_library_account(identifier: str, *, admin_only: bool = False):
    """
    Resolve an account for the separated Portal Sign In / Library Admin login flows:
      - `admin_only=True` (Admin Login): Accepts Library Admin User ID (`user.username`)
        OR registered Admin/Institute Email ID (`@`), never Library Code or Portal Member accounts.
      - `admin_only=False` (Portal Sign In — Student / Teacher / Member only):
          * User ID (`user.username` / `member_id`): resolves Member (and Library Admin
            so the view can reject Admin logins on this route with a clear message).
          * Email ID (`@`): allowed for Student, Teacher, and General Member accounts
            (Library Admins are blocked here and must use Admin Login).
    Returns (user, library, email).
    """
    from accounts.models import Library
    from members.models import Member

    clean = (identifier or "").strip()
    if not clean:
        return None, None, ""

    User = get_user_model()

    # Email ID lookup
    if "@" in clean:
        clean_email = clean.lower()
        if admin_only:
            admin_libs = resolve_email_admin_libraries(clean_email)
            if len(admin_libs) == 1:
                lib = admin_libs[0]
                email = (lib.institute_email or lib.user.email or clean_email).strip()
                return lib.user, lib, email
            if len(admin_libs) == 0:
                inactive_libs = list(
                    Library.objects.select_related("user")
                    .filter(
                        Q(institute_email__iexact=clean_email) | Q(user__email__iexact=clean_email),
                        user__isnull=False,
                        user__is_superuser=False,
                    )
                    .filter(user__staff_profile__isnull=True)
                    .distinct()[:2]
                )
                if len(inactive_libs) == 1:
                    lib = inactive_libs[0]
                    email = (lib.institute_email or lib.user.email or clean_email).strip()
                    return lib.user, lib, email
            return None, None, ""

        eligible_matches = resolve_email_library_memberships(clean_email)
        if len(eligible_matches) == 1:
            m = eligible_matches[0]
            try:
                lib = m.owner.library
            except Exception:
                lib = None
            return m.user, lib, (m.email or m.user.email or clean_email)

        # Preserve single-account inactive/status error path when no active match exists
        if len(eligible_matches) == 0:
            raw_matches = list(
                Member.objects.select_related("user", "owner", "owner__library")
                .filter(
                    Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email),
                    user__isnull=False,
                )
                .distinct()[:2]
            )
            if len(raw_matches) == 1:
                m = raw_matches[0]
                try:
                    lib = m.owner.library
                except Exception:
                    lib = None
                return m.user, lib, (m.email or m.user.email or clean_email)

        # Fallback: superuser / staff lookup so view can route them to their dedicated portal
        other_user = User.objects.filter(
            Q(is_superuser=True) | Q(staff_profile__isnull=False),
            email__iexact=clean_email,
        ).first()
        if other_user:
            return other_user, None, other_user.email or clean_email

        return None, None, ""

    # User ID (`username`) lookup — or Member / Student / Teacher ID lookup on unified Sign In
    user = User.objects.filter(username__iexact=clean).first()
    if not user and not admin_only:
        member_matches = list(
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(member_id__iexact=clean, user__isnull=False)[:2]
        )
        if len(member_matches) == 1:
            m_obj = member_matches[0]
            try:
                lib = m_obj.owner.library
            except Exception:
                lib = None
            email = (m_obj.email or m_obj.user.email or "").strip()
            return m_obj.user, lib, email
    if not user:
        return None, None, ""

    lib = Library.objects.filter(user=user).first()
    if lib:
        email = (lib.institute_email if lib.institute_email else user.email) or ""
        return user, lib, email

    # Portal member signing in with their User ID (USR...)
    member = Member.objects.select_related("owner", "owner__library").filter(user=user).first()
    if member:
        try:
            lib = member.owner.library
        except Exception:
            lib = None
        email = (member.email or user.email or "").strip()
        return user, lib, email

    return user, None, user.email or ""


def resolve_portal_member(identifier: str, expected_role: str):
    """
    Find a portal Member for ``student``, ``teacher``, or ``general``
    by Member / Student / Teacher ID (`user.username` / `member_id`) OR Email ID.
    Returns (member, error_message).
    """
    from members.models import Member

    clean = (identifier or "").strip()
    if expected_role == "student":
        if not clean:
            return None, "Please enter your Student ID or registered Email ID."
        if "@" in clean:
            clean_email = clean.lower()
            student_matches = list(
                Member.objects.select_related("user", "owner", "owner__library")
                .filter(
                    Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email),
                    role="student",
                )
                .distinct()[:2]
            )
            if len(student_matches) == 1:
                return student_matches[0], ""
            if len(student_matches) > 1:
                return None, "Multiple student accounts share this Email ID. Please select your library or sign in with your Student ID."
            return None, "No student portal account found for that Email ID."
        member = (
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(user__username__iexact=clean)
            .first()
        )
        if member is None:
            student_matches = list(
                Member.objects.select_related("user", "owner", "owner__library")
                .filter(role="student", member_id__iexact=clean)[:2]
            )
            if len(student_matches) == 1:
                member = student_matches[0]
        if member is None:
            if Member.objects.filter(roll_number__iexact=clean).exists():
                return None, "Roll Number cannot be used to sign in. Please enter your Student ID."
            return None, "No student portal account found for that Student ID."
        return member, ""

    if not clean:
        return None, "Please enter your User ID or Email ID."

    if "@" in clean:
        clean_email = clean.lower()
        # First look within the requested role so a person with dual accounts matches cleanly
        role_matches = list(
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(
                Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email),
                role=expected_role,
            )
            .distinct()[:2]
        )
        if len(role_matches) == 1:
            return role_matches[0], ""
        if len(role_matches) > 1:
            return None, "Multiple accounts share this Email ID. Please sign in with your User ID."

        # If no match for expected_role, check if it exists for another role
        other_match = (
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email))
            .first()
        )
        if other_match:
            return other_match, ""
        return None, "No portal account found for that Email ID."

    member = (
        Member.objects.select_related("user", "owner", "owner__library")
        .filter(user__username__iexact=clean)
        .first()
    )
    if member is None:
        role_matches = list(
            Member.objects.select_related("user", "owner", "owner__library")
            .filter(role=expected_role, member_id__iexact=clean)[:2]
        )
        if len(role_matches) == 1:
            member = role_matches[0]
        elif len(role_matches) > 1:
            return None, "Multiple accounts share this Member ID. Please sign in with your registered Email ID."
    if member is None:
        if Member.objects.filter(roll_number__iexact=clean).exists():
            return None, "Roll Number cannot be used to sign in. Please enter your Member ID or registered Email ID."
        return None, "No portal account found for that ID."

    return member, ""
