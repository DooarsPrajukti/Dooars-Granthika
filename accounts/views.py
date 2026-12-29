import base64
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import (
    authenticate,
    login,
    logout,
)
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.validators import validate_email
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.timesince import timesince
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import (
    Library,
    LibraryRuleSettings,
    MemberSettings,
    SecuritySettings,
    NotificationSettings,
    AppearanceSettings,
)

# subscriptions app models (imported lazily to avoid circular issues)
def _get_subscription_models():
    from subscriptions.models import Subscription, Plan
    return Subscription, Plan
from .utils import generate_random_password, generate_username
from core.models import OTPVerification
from core.otp_service import (
    issue_otp,
    verify_otp,
    mask_email,
    resolve_library_account,
    resolve_email_admin_libraries,
    resolve_email_library_memberships,
    check_otp_send_rate_limit,
    check_otp_verify_rate_limit,
    seconds_until_resend,
)
from core.security import get_client_ip, validate_uploaded_image

# ── Email service ─────────────────────────────────────────────
# All email functions available:
#   send_account_credentials(email, password, username)
#   send_password_reset_email(user, new_password, lib_name, username)
#   send_member_confirmation_email(member)
#   send_member_reactivation_email(member)
#   send_clearance_confirmation_email(member)
#   send_overdue_reminder_email(member, overdue_transactions)
#   send_member_deletion_email(member_name, member_id, member_email)
try:
    from core import email_service
    EMAIL_ENABLED = True
except ImportError:
    email_service  = None
    EMAIL_ENABLED  = False


def _send_email(fn_name, *args, **kwargs):
    """
    Safe wrapper — calls email_service.<fn_name>(*args) and silently
    swallows any exception so an email failure never breaks a view.
    Returns True on success, False on failure / unavailable.
    """
    if not EMAIL_ENABLED or email_service is None:
        return False
    try:
        fn = getattr(email_service, fn_name)
        return fn(*args, **kwargs)
    except Exception as exc:
        print(f"[email_service] {fn_name} failed: {exc}")
        return False


# ── WhatsApp Business service ──────────────────────────────────
# All WhatsApp functions available:
#   send_account_credentials_whatsapp(phone, password, username)
#   send_password_reset_whatsapp(user, new_password, lib_name, username)
#   send_member_confirmation_whatsapp(member)
#   send_member_reactivation_whatsapp(member)
#   send_clearance_confirmation_whatsapp(member)
#   send_overdue_reminder_whatsapp(member, overdue_transactions)
#   send_member_deletion_whatsapp(member_name, member_id, member_phone)
try:
    from core import whatsapp_service
    WHATSAPP_ENABLED = True
except ImportError:
    whatsapp_service  = None
    WHATSAPP_ENABLED  = False


def _send_whatsapp(fn_name, *args, **kwargs):
    """
    Safe wrapper — calls whatsapp_service.<fn_name>(*args) and silently
    swallows any exception so a WhatsApp failure never breaks a view.
    Returns True on success, False on failure / unavailable.
    """
    if not WHATSAPP_ENABLED or whatsapp_service is None:
        return False
    try:
        fn = getattr(whatsapp_service, fn_name)
        return fn(*args, **kwargs)
    except Exception as exc:
        print(f"[whatsapp_service] {fn_name} failed: {exc}")
        return False


# ==========================================================
# 🔐 SIGN IN
# ==========================================================
def _post_login_redirect(user):
    """
    Central routing logic after a successful login.
    Priority order:
      1. Django superuser / authorized company staff  →  /superuser/
      2. Linked Student / Teacher / Library Member  →  dedicated portal
      3. Library admin (has Library profile) →  /authentication/admin_dashboard/
      4. Fallback  →  /authentication/admin_dashboard/
    """
    if user.is_superuser:
        return redirect("/superuser/")
    staff = getattr(user, "staff_profile", None)
    if staff is not None:
        if staff.can_access_portal and staff.status == "active":
            return redirect("/superuser/")
        return redirect("superuser:staff_login")
    try:
        member = user.member_profile
        from portal.services import get_portal_home_url_name
        return redirect(get_portal_home_url_name(member.role))
    except Exception:
        pass
    return redirect("/authentication/admin_dashboard/")


def _maybe_send_portal_login_email(user, recipient_email, context_label, ip_address):
    """Send login confirmation email when permitted by the target library's security settings."""
    if not recipient_email:
        return
    send_login_notif = True
    lib_obj = Library.objects.filter(user=user).first()
    if lib_obj is None:
        member_prof = getattr(user, "member_profile", None)
        if member_prof is not None and getattr(member_prof, "owner_id", None):
            lib_obj = Library.objects.filter(user_id=member_prof.owner_id).first()
    if lib_obj:
        sec = SecuritySettings.objects.filter(library=lib_obj).first()
        if sec is not None:
            send_login_notif = sec.login_email_notification
    if send_login_notif:
        _send_email(
            "send_login_confirmation_email",
            recipient_email,
            username=user.username,
            display_name=user.get_full_name() or context_label or user.username,
            account_label=context_label or "Library Portal",
            ip_address=ip_address,
        )


def _handle_otp_signin(request, *, admin_only: bool):
    """
    Shared Email-OTP sign-in handler:
      - `admin_only=False` (Portal Sign In): STRICTLY for Student, Teacher, and
        General Member accounts (Library Admins are blocked and must use Admin Login).
      - `admin_only=True` (Admin Login): STRICTLY for Library Admin accounts by
        User ID + Email OTP (Portal members are blocked).
    """
    if request.user.is_authenticated:
        return _post_login_redirect(request.user)

    session_key = "lib_admin_login_pending" if admin_only else "lib_login_pending"
    route_name = "accounts:admin_signin" if admin_only else "accounts:signin"
    pending = request.session.get(session_key)
    base_ctx = {"is_admin_mode": admin_only}

    if request.method == "POST":
        action = request.POST.get("action")
        if not action:
            # OTP forms may lose their submit button's action when the
            # client-side loading state disables it before native submission.
            action = "verify_otp" if request.POST.get("otp_code") and pending else "send_otp"
        client_ip = get_client_ip(request)

        if action == "reset":
            request.session.pop(session_key, None)
            return redirect(route_name)

        if action == "resend_otp" and pending:
            user = User.objects.filter(pk=pending.get("user_id"), is_active=True).first()
            if not user or not pending.get("otp_identifier") or not pending.get("recipient_email"):
                request.session.pop(session_key, None)
                messages.error(request, "Session expired. Please enter your User ID again.")
                return redirect(route_name)

            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
            )
            if wait > 0:
                messages.warning(request, f"Please wait {wait} seconds before requesting another OTP.")
                return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_LIBRARY,
                identifier=pending["otp_identifier"],
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
                recipient_email=pending["recipient_email"],
                user=user,
                context_label=pending.get("context_label", "Dooars Granthika"),
            )
            if otp_rec is None:
                messages.error(
                    request,
                    "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
                )
                return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

            pending["otp_id"] = otp_rec.pk
            request.session[session_key] = pending
            return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending, "otp_resent": True})

        if action == "verify_otp":
            if not pending:
                messages.error(request, "Please enter your User ID first.")
                return redirect(route_name)

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

            otp_code = request.POST.get("otp_code", "").strip()
            remember_me = request.POST.get("remember_me")
            user = User.objects.filter(pk=pending.get("user_id")).first()
            if not user or not user.is_active:
                request.session.pop(session_key, None)
                messages.error(request, "Account is inactive or not found.")
                return redirect(route_name)

            member_prof = getattr(user, "member_profile", None)
            is_lib_admin = Library.objects.filter(user=user).exists()
            if admin_only and not is_lib_admin:
                request.session.pop(session_key, None)
                messages.error(request, "Only Library Admin accounts can sign in here.")
                return redirect(route_name)
            if not admin_only:
                if is_lib_admin and member_prof is None:
                    request.session.pop(session_key, None)
                    messages.error(request, "Library Admin accounts must sign in via the Admin Login page.")
                    return redirect(route_name)
                if member_prof is None or member_prof.role not in ("student", "teacher", "general"):
                    request.session.pop(session_key, None)
                    messages.error(request, "Only Student, Teacher, and Member accounts can sign in here.")
                    return redirect(route_name)

            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending["otp_identifier"],
                code=otp_code,
                otp_id=pending.get("otp_id"),
                expected_user=user,
            )
            if not ok:
                messages.error(request, err)
                return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

            if pending.get("multi_library"):
                verified_email = (pending.get("recipient_email") or "").strip().lower()
                request.session.pop(session_key, None)

                if admin_only:
                    eligible_libs = resolve_email_admin_libraries(verified_email)
                    if not eligible_libs:
                        messages.error(
                            request,
                            "No active Library Admin accounts remain for this Email ID.",
                        )
                        return redirect(route_name)

                    if len(eligible_libs) == 1:
                        chosen_lib = eligible_libs[0]
                        chosen_user = chosen_lib.user
                        login(request, chosen_user, backend="django.contrib.auth.backends.ModelBackend")
                        request.session.set_expiry(timedelta(days=7) if remember_me else 0)
                        _maybe_send_portal_login_email(
                            chosen_user,
                            verified_email,
                            chosen_lib.library_name,
                            client_ip,
                        )
                        messages.success(request, "Login successful.")
                        return _post_login_redirect(chosen_user)

                    request.session["lib_select_verified"] = {
                        "is_admin": True,
                        "email": verified_email,
                        "allowed_library_ids": [lib.pk for lib in eligible_libs],
                        "remember_me": bool(remember_me),
                        "verified_at": timezone.now().isoformat(),
                    }
                    request.session.set_expiry(timedelta(days=7) if remember_me else 0)
                    return redirect("accounts:select_library")

                eligible_members = resolve_email_library_memberships(verified_email)

                if not eligible_members:
                    messages.error(
                        request,
                        "No active library memberships remain for this Email ID. Contact your library administrator.",
                    )
                    return redirect(route_name)

                if len(eligible_members) == 1:
                    chosen_member = eligible_members[0]
                    chosen_user = chosen_member.user
                    login(request, chosen_user, backend="django.contrib.auth.backends.ModelBackend")
                    request.session.set_expiry(timedelta(days=7) if remember_me else 0)
                    _maybe_send_portal_login_email(
                        chosen_user,
                        verified_email,
                        chosen_member.owner.library.library_name,
                        client_ip,
                    )
                    messages.success(request, "Login successful.")
                    return _post_login_redirect(chosen_user)

                request.session["lib_select_verified"] = {
                    "email": verified_email,
                    "allowed_member_ids": [m.pk for m in eligible_members],
                    "allowed_library_ids": [m.owner.library.pk for m in eligible_members],
                    "remember_me": bool(remember_me),
                    "verified_at": timezone.now().isoformat(),
                }
                request.session.set_expiry(timedelta(days=7) if remember_me else 0)
                return redirect("accounts:select_library")

            request.session.pop(session_key, None)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            request.session.set_expiry(timedelta(days=7) if remember_me else 0)

            _maybe_send_portal_login_email(
                user,
                pending["recipient_email"],
                pending.get("context_label", "Library Portal"),
                client_ip,
            )
            messages.success(request, "Login successful.")
            return _post_login_redirect(user)

        # Step 1: Resolve User ID or Registered Email + send OTP
        identifier = request.POST.get("username", "").strip()
        if not identifier:
            msg = "Please enter your Admin User ID or Email." if admin_only else "Please enter your User ID."
            messages.error(request, msg)
            return render(request, "accounts/sign_in.html", base_ctx)

        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_LIBRARY,
            identifier=f"{'admin' if admin_only else 'unified'}:{identifier}",
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, "accounts/sign_in.html", base_ctx)

        user, lib, email = resolve_library_account(identifier, admin_only=admin_only)
        if user is None:
            if "@" in identifier:
                clean_email = identifier.strip().lower()
                if admin_only:
                    eligible_admin_multi = resolve_email_admin_libraries(clean_email)
                    if len(eligible_admin_multi) > 1:
                        primary_lib = eligible_admin_multi[0]
                        primary_user = primary_lib.user
                        otp_identifier = f"admin_multi:{clean_email}"
                        context_label = f"{len(eligible_admin_multi)} Linked Libraries"
                        otp_rec, _ = issue_otp(
                            scope=OTPVerification.SCOPE_LIBRARY,
                            purpose=OTPVerification.PURPOSE_LOGIN,
                            identifier=otp_identifier,
                            recipient_email=clean_email,
                            user=primary_user,
                            context_label=context_label,
                        )
                        if otp_rec is None:
                            messages.error(
                                request,
                                "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
                            )
                            return render(request, "accounts/sign_in.html", base_ctx)

                        account_name = (
                            primary_user.get_full_name()
                            or primary_lib.library_name
                            or primary_user.username
                        )
                        pending = {
                            "user_id": primary_user.pk,
                            "otp_identifier": otp_identifier,
                            "recipient_email": clean_email,
                            "identifier": clean_email,
                            "display_identifier": identifier,
                            "account_name": account_name,
                            "masked_email": mask_email(clean_email),
                            "context_label": context_label,
                            "otp_id": otp_rec.pk,
                            "multi_library": True,
                            "library_count": len(eligible_admin_multi),
                        }
                        request.session[session_key] = pending
                        return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

                    from members.models import Member as _SignInMember
                    if (
                        Library.objects.filter(
                            Q(institute_email__iexact=clean_email) | Q(user__email__iexact=clean_email)
                        ).exists()
                    ):
                        messages.error(
                            request,
                            "Your Library Admin accounts for this Email ID are currently inactive.",
                        )
                    elif _SignInMember.objects.filter(
                        Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email)
                    ).exists():
                        messages.error(
                            request,
                            "Student, Teacher, and Member accounts must sign in via the Sign In button.",
                        )
                    else:
                        messages.error(
                            request,
                            "No Library Admin account found for that Email ID.",
                        )
                    return render(request, "accounts/sign_in.html", base_ctx)

                if not admin_only:
                    eligible_multi = resolve_email_library_memberships(clean_email)
                    if len(eligible_multi) > 1:
                        primary_member = eligible_multi[0]
                        primary_user = primary_member.user
                        otp_identifier = f"multi:{clean_email}"
                        context_label = f"{len(eligible_multi)} Linked Libraries"
                        otp_rec, _ = issue_otp(
                            scope=OTPVerification.SCOPE_LIBRARY,
                            purpose=OTPVerification.PURPOSE_LOGIN,
                            identifier=otp_identifier,
                            recipient_email=clean_email,
                            user=primary_user,
                            context_label=context_label,
                        )
                        if otp_rec is None:
                            messages.error(
                                request,
                                "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
                            )
                            return render(request, "accounts/sign_in.html", base_ctx)

                        account_name = (
                            primary_member.full_name
                            or primary_user.get_full_name()
                            or primary_member.member_id
                        )
                        pending = {
                            "user_id": primary_user.pk,
                            "otp_identifier": otp_identifier,
                            "recipient_email": clean_email,
                            "identifier": clean_email,
                            "display_identifier": identifier,
                            "account_name": account_name,
                            "masked_email": mask_email(clean_email),
                            "context_label": context_label,
                            "otp_id": otp_rec.pk,
                            "multi_library": True,
                            "library_count": len(eligible_multi),
                        }
                        request.session[session_key] = pending
                        return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

                    from members.models import Member as _SignInMember
                    inactive_multi = (
                        _SignInMember.objects.filter(
                            Q(email__iexact=clean_email) | Q(user__email__iexact=clean_email),
                            user__isnull=False,
                        )
                        .count()
                        > 1
                    )
                    if inactive_multi:
                        messages.error(
                            request,
                            "Your portal accounts for this Email ID are currently inactive. Contact your library administrator.",
                        )
                        return render(request, "accounts/sign_in.html", base_ctx)

                if not admin_only and (
                    Library.objects.filter(institute_email__iexact=identifier).exists()
                    or User.objects.filter(library__isnull=False, email__iexact=identifier).exists()
                ):
                    messages.error(request, "Library Admin accounts must sign in via the Admin Login page.")
                else:
                    messages.error(
                        request,
                        "No matching Student, Teacher, or Member account was found for that Email ID.",
                    )
            else:
                messages.error(request, "No account found for that User ID.")
            return render(request, "accounts/sign_in.html", base_ctx)

        if not user.is_active:
            messages.error(request, "Your account has been deactivated.")
            return render(request, "accounts/sign_in.html", base_ctx)

        if user.is_superuser:
            messages.info(request, "Superuser accounts should sign in via Dooars-Granthika Login.")
            return redirect("superuser:login")

        if hasattr(user, "staff_profile"):
            messages.info(request, "Company staff accounts must sign in on the Staff Login page.")
            return redirect("superuser:staff_login")

        member = getattr(user, "member_profile", None)
        is_lib_admin = Library.objects.filter(user=user).exists()
        if admin_only:
            if not is_lib_admin:
                if member is not None:
                    messages.error(request, "Student, Teacher, and Member accounts must sign in via the Sign In button.")
                else:
                    messages.error(request, "No Library Admin account found for that User ID.")
                return render(request, "accounts/sign_in.html", base_ctx)
        else:
            if is_lib_admin and member is None:
                messages.error(request, "Library Admin accounts must sign in via the Admin Login page.")
                return render(request, "accounts/sign_in.html", base_ctx)
            if member is None or member.role not in ("student", "teacher", "general"):
                messages.error(request, "Only Student, Teacher, and Member accounts can sign in here.")
                return render(request, "accounts/sign_in.html", base_ctx)
            if member.status != "active":
                messages.error(request, "Your portal account is currently inactive. Contact your library administrator.")
                return render(request, "accounts/sign_in.html", base_ctx)

        recipient_email = (email or user.email or "").strip()
        if not recipient_email:
            messages.error(request, "No email address is registered on this account to send OTP.")
            return render(request, "accounts/sign_in.html", base_ctx)

        otp_identifier = f"u:{user.pk}:{recipient_email.lower()}"
        context_label = lib.library_name if lib else "Dooars Granthika"
        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_LIBRARY,
            purpose=OTPVerification.PURPOSE_LOGIN,
            identifier=otp_identifier,
            recipient_email=recipient_email,
            user=user,
            context_label=context_label,
        )
        if otp_rec is None:
            messages.error(
                request,
                "Unable to send OTP email right now. Please verify email/SMTP settings or try again shortly.",
            )
            return render(request, "accounts/sign_in.html", base_ctx)

        if member is not None:
            account_name = member.full_name or user.get_full_name() or member.member_id
        elif lib is not None:
            account_name = user.get_full_name() or lib.library_name or user.username
        else:
            account_name = user.get_full_name() or user.username

        pending = {
            "user_id": user.pk,
            "otp_identifier": otp_identifier,
            "recipient_email": recipient_email.lower(),
            "identifier": recipient_email.lower(),
            "display_identifier": identifier,
            "account_name": account_name,
            "masked_email": mask_email(recipient_email),
            "context_label": context_label,
            "otp_id": otp_rec.pk,
        }
        request.session[session_key] = pending
        return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})

    return render(request, "accounts/sign_in.html", {**base_ctx, "pending": pending})


@never_cache
def view_signin(request):
    return _handle_otp_signin(request, admin_only=False)


@never_cache
def view_admin_signin(request):
    return _handle_otp_signin(request, admin_only=True)


def _get_authorized_multi_library_context(request):
    """Resolve verified Email-login multi-library memberships/admin libraries from session & DB.

    Returns ``(entries, verified_email, remember_me, is_admin_mode, error_code)`` where
    ``error_code`` is None, ``"expired"``, or ``"unauthenticated"``.
    """
    select_data = request.session.get("lib_select_verified")
    if isinstance(select_data, dict):
        verified_email = (select_data.get("email") or "").strip().lower()
        verified_at_raw = select_data.get("verified_at")
        remember_me = bool(select_data.get("remember_me"))
        is_admin_mode = bool(select_data.get("is_admin"))
        try:
            verified_at = datetime.fromisoformat(verified_at_raw) if verified_at_raw else None
        except Exception:
            verified_at = None

        if verified_at is None or (timezone.now() - verified_at) > timedelta(minutes=15):
            request.session.pop("lib_select_verified", None)
            return [], "", False, is_admin_mode, "expired"

        if not verified_email:
            request.session.pop("lib_select_verified", None)
            return [], "", False, is_admin_mode, "unauthenticated"

        allowed_library_ids = set(select_data.get("allowed_library_ids") or [])
        if is_admin_mode:
            libs = [
                lib
                for lib in resolve_email_admin_libraries(verified_email)
                if not allowed_library_ids or lib.pk in allowed_library_ids
            ]
            if not libs:
                request.session.pop("lib_select_verified", None)
                return [], "", False, True, "unauthenticated"
            return libs, verified_email, remember_me, True, None

        allowed_member_ids = set(select_data.get("allowed_member_ids") or [])
        memberships = [
            m
            for m in resolve_email_library_memberships(verified_email)
            if (not allowed_member_ids or m.pk in allowed_member_ids)
            and (not allowed_library_ids or m.owner.library.pk in allowed_library_ids)
        ]
        if not memberships:
            request.session.pop("lib_select_verified", None)
            return [], "", False, False, "unauthenticated"
        return memberships, verified_email, remember_me, False, None

    if request.user.is_authenticated:
        verified_email = (request.session.get("auth_verified_email") or "").strip().lower()
        if not verified_email:
            return [], "", False, False, "unauthenticated"
        if Library.objects.filter(user=request.user).exists():
            return [], "", False, False, "unauthenticated"
        current_member = getattr(request.user, "member_profile", None)
        if current_member is None or current_member.role not in ("student", "teacher", "general"):
            return [], "", False, False, "unauthenticated"
        member_emails = {
            (current_member.email or "").strip().lower(),
            (request.user.email or "").strip().lower(),
        }
        if verified_email not in member_emails:
            return [], "", False, False, "unauthenticated"

        memberships = resolve_email_library_memberships(verified_email)
        if not memberships:
            return [], "", False, False, "unauthenticated"
        remember_me = bool(request.session.get("auth_remember_me", False))
        return memberships, verified_email, remember_me, False, None

    return [], "", False, False, "unauthenticated"


@never_cache
def view_select_library(request):
    """Display and process the post-OTP library selector when an Email links to 2+ libraries."""
    entries, verified_email, remember_me, is_admin_mode, err_code = _get_authorized_multi_library_context(request)
    fallback_route = "accounts:admin_signin" if is_admin_mode else "accounts:signin"
    if err_code == "expired":
        messages.error(request, "Your library selection session expired. Please sign in again.")
        return redirect(fallback_route)
    if err_code or not entries:
        if request.user.is_authenticated:
            return _post_login_redirect(request.user)
        return redirect(fallback_route)

    if request.method == "POST":
        action = (request.POST.get("action") or "select").strip()
        if action == "cancel":
            request.session.pop("lib_select_verified", None)
            if request.user.is_authenticated:
                return _post_login_redirect(request.user)
            return redirect(fallback_route)

        raw_library_id = (request.POST.get("library_id") or "").strip()
        try:
            target_library_id = int(raw_library_id)
        except (TypeError, ValueError):
            return HttpResponseForbidden("You are not authorized to access this library.")

        if is_admin_mode:
            authorized_libs = {lib.pk: lib for lib in entries}
            if target_library_id not in authorized_libs:
                return HttpResponseForbidden("You are not authorized to access this library.")
            chosen_library = next(
                (lib for lib in resolve_email_admin_libraries(verified_email) if lib.pk == target_library_id),
                None,
            )
            if chosen_library is None:
                return HttpResponseForbidden("This Library Admin account is no longer active or authorized.")
            chosen_user = chosen_library.user
            login(request, chosen_user, backend="django.contrib.auth.backends.ModelBackend")
            request.session.pop("lib_select_verified", None)
            request.session.set_expiry(timedelta(days=7) if remember_me else 0)
            _maybe_send_portal_login_email(
                chosen_user,
                verified_email,
                chosen_library.library_name,
                get_client_ip(request),
            )
            messages.success(request, f"Signed in to {chosen_library.library_name}.")
            return _post_login_redirect(chosen_user)

        authorized_map = {m.owner.library.pk: m for m in entries}
        chosen_member = authorized_map.get(target_library_id)
        if chosen_member is None:
            return HttpResponseForbidden("You are not authorized to access this library.")

        # Re-verify current active DB status immediately before creating tenant session
        chosen_member = resolve_email_library_memberships(verified_email)
        chosen_member = next(
            (m for m in chosen_member if m.owner.library.pk == target_library_id),
            None,
        )
        if chosen_member is None:
            return HttpResponseForbidden("This library membership is no longer active or authorized.")

        was_pre_login = "lib_select_verified" in request.session
        chosen_user = chosen_member.user
        chosen_library = chosen_member.owner.library

        login(request, chosen_user, backend="django.contrib.auth.backends.ModelBackend")
        request.session.pop("lib_select_verified", None)
        request.session["auth_verified_email"] = verified_email
        request.session["auth_remember_me"] = remember_me
        request.session.set_expiry(timedelta(days=7) if remember_me else 0)

        if was_pre_login:
            _maybe_send_portal_login_email(
                chosen_user,
                verified_email,
                chosen_library.library_name,
                get_client_ip(request),
            )
            messages.success(request, f"Signed in to {chosen_library.library_name}.")
        else:
            messages.success(request, f"Switched active library to {chosen_library.library_name}.")

        return _post_login_redirect(chosen_user)

    # Single remaining eligible library -> skip selector UI
    if len(entries) == 1:
        only_entry = entries[0]
        only_user = only_entry.user if is_admin_mode else only_entry.user
        if request.user.is_authenticated and request.user.pk == only_user.pk:
            return _post_login_redirect(request.user)
        login(request, only_user, backend="django.contrib.auth.backends.ModelBackend")
        request.session.pop("lib_select_verified", None)
        request.session.pop("auth_verified_email", None)
        request.session.set_expiry(timedelta(days=7) if remember_me else 0)
        return _post_login_redirect(only_user)

    current_user_id = request.user.pk if request.user.is_authenticated else None
    library_cards = []
    if is_admin_mode:
        for lib in entries:
            library_cards.append(
                {
                    "library_id": lib.pk,
                    "library_name": lib.library_name,
                    "library_code": lib.library_code or f"LIB-{lib.pk}",
                    "institute_type": lib.get_institute_type_display() if hasattr(lib, "get_institute_type_display") else lib.institute_type,
                    "city_state": ", ".join(p for p in (lib.district, lib.state) if p),
                    "has_logo": bool(lib.library_logo),
                    "logo_url": reverse("accounts:select_library_logo", args=[lib.pk]),
                    "member_id": lib.user.username,
                    "member_name": lib.user.get_full_name() or lib.library_name,
                    "role_label": "Library Administrator",
                    "is_current": current_user_id == lib.user_id,
                }
            )
    else:
        for m in entries:
            lib = m.owner.library
            library_cards.append(
                {
                    "library_id": lib.pk,
                    "library_name": lib.library_name,
                    "library_code": lib.library_code or f"LIB-{lib.pk}",
                    "institute_type": lib.get_institute_type_display() if hasattr(lib, "get_institute_type_display") else lib.institute_type,
                    "city_state": ", ".join(p for p in (lib.district, lib.state) if p),
                    "has_logo": bool(lib.library_logo),
                    "logo_url": reverse("accounts:select_library_logo", args=[lib.pk]),
                    "member_id": m.member_id,
                    "member_name": m.full_name,
                    "role_label": m.get_role_display(),
                    "is_current": current_user_id == m.user_id,
                }
            )

    return render(
        request,
        "accounts/select_library.html",
        {
            "libraries": library_cards,
            "verified_email": verified_email,
            "masked_email": mask_email(verified_email),
            "is_switching": request.user.is_authenticated,
            "library_count": len(library_cards),
        },
    )


@never_cache
def view_select_library_logo(request, library_id):
    """Serve a library logo exclusively when ``library_id`` belongs to the verified multi-library session."""
    entries, _, _, is_admin_mode, err_code = _get_authorized_multi_library_context(request)
    if err_code or not entries:
        return HttpResponseForbidden("Forbidden")

    if is_admin_mode:
        authorized_lib = next((lib for lib in entries if lib.pk == library_id), None)
    else:
        authorized_lib = next(
            (m.owner.library for m in entries if m.owner.library.pk == library_id),
            None,
        )
    if authorized_lib is None:
        return HttpResponseForbidden("Forbidden")

    if authorized_lib.library_logo:
        logo_bytes = bytes(authorized_lib.library_logo)
        if logo_bytes:
            mime = (authorized_lib.library_logo_mime or "image/png").strip() or "image/png"
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                mime = "application/octet-stream"
            resp = HttpResponse(logo_bytes, content_type=mime)
            resp["Cache-Control"] = "private, no-store"
            resp["X-Content-Type-Options"] = "nosniff"
            return resp

    from core.views import site_logo_view
    return site_logo_view(request)


# ==========================================================
# 🚪 LOGOUT
# ==========================================================
@require_POST
@never_cache
def view_logout(request):
    logout(request)
    messages.success(request, "Logged out successfully.")
    response = redirect("/?signed_out=1")
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


# ==========================================================
# 📝 REGISTER LIBRARY (Email OTP)
# ==========================================================
@never_cache
def register_library(request):
    session_key = "lib_reg_pending"
    pending = request.session.get(session_key)
    base_ctx = {"library_type_groups": Library.INSTITUTE_TYPE_CHOICES}

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        # The shared auth script disables the clicked submit button during the
        # submit event. Disabled buttons are omitted from the browser's POST,
        # so recognize an OTP submission by its code if its action is absent.
        if not action:
            action = "verify_otp" if request.POST.get("otp_code") else "send_otp"
        client_ip = get_client_ip(request)

        if action == "reset":
            request.session.pop(session_key, None)
            return redirect("accounts:signup")

        if action == "resend_otp" and pending:
            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["institute_email"],
            )
            if wait > 0:
                messages.warning(request, f"Please wait {wait} seconds before requesting another OTP.")
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_LIBRARY,
                identifier=pending["institute_email"],
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["institute_email"],
                recipient_email=pending["institute_email"],
                context_label=pending.get("library_name", "Library Registration"),
            )
            if otp_rec is None:
                messages.error(
                    request,
                    "Unable to send verification OTP email right now. Please check email/SMTP settings or try again shortly.",
                )
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            pending["otp_id"] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh verification OTP has been sent to {pending['masked_email']}.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

        if action == "verify_otp":
            if not pending:
                messages.error(request, "Please fill in the registration form first.")
                return redirect("accounts:signup")

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            otp_code = request.POST.get("otp_code", "").strip()
            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_LIBRARY,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending["institute_email"],
                code=otp_code,
                otp_id=pending.get("otp_id"),
            )
            if not ok:
                messages.error(request, err)
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            try:
                Library.phone_validator(pending.get("phone_number") or "")
            except DjangoValidationError:
                messages.error(request, "A valid phone number is required to register this library. Please restart registration and enter one.")
                request.session.pop(session_key, None)
                return redirect("accounts:signup")

            institute_email = pending["institute_email"]

            name_parts = pending["admin_full_name"].split(maxsplit=1)
            first_name = name_parts[0]
            last_name  = name_parts[1] if len(name_parts) > 1 else ""

            logo_data = None
            logo_mime = pending.get("logo_mime")
            if pending.get("logo_b64"):
                logo_data = base64.b64decode(pending["logo_b64"])

            try:
                with transaction.atomic():
                    from core.id_generator import generate_role_id

                    username = generate_role_id(
                        pending["library_name"],
                        "admin",
                        when=timezone.now(),
                        exists_fn=lambda c: User.objects.filter(username__iexact=c).exists(),
                    )

                    user = User.objects.create_user(
                        username=username,
                        email=institute_email,
                        password=None,
                        first_name=first_name,
                        last_name=last_name,
                    )

                    accepted_at = pending.get("accepted_at")
                    try:
                        parsed_accepted_at = datetime.fromisoformat(accepted_at) if accepted_at else timezone.now()
                    except Exception:
                        parsed_accepted_at = timezone.now()

                    library = Library.objects.create(
                        user=user,
                        library_name=pending["library_name"],
                        institute_name=pending["institute_name"],
                        institute_type=pending["institute_type"],
                        institute_email=institute_email,
                        phone_number=pending.get("phone_number") or None,
                        address=pending["address"],
                        district=pending["district"],
                        state=pending["state"],
                        country=pending["country"],
                        library_logo=logo_data,
                        library_logo_mime=logo_mime,
                        terms_accepted_version=pending.get("terms_version", "1.0"),
                        terms_accepted_at=parsed_accepted_at,
                        declaration_acknowledgements=pending.get("acknowledgements") or {},
                    )
                    from subscriptions.models import ensure_library_free_subscription
                    ensure_library_free_subscription(library)
            except IntegrityError:
                request.session.pop(session_key, None)
                messages.error(request, "A library with this email is already registered.")
                return redirect("accounts:signup")
            except Exception as e:
                import logging
                logging.getLogger(__name__).exception("Library registration failed: %s", e)
                messages.error(request, "Registration failed due to a server error. Please try again.")
                return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

            request.session.pop(session_key, None)
            _send_email(
                "send_account_credentials",
                institute_email,
                "",
                username,
                library_code=library.library_code,
            )

            messages.success(
                request,
                f"Library registered! Library Code: {library.library_code} | User ID: {username}. Sign in using your User ID with OTP.",
            )
            return redirect("accounts:admin_signin")

        # Step 1: Validate registration fields and send Email OTP
        p = request.POST
        library_name    = " ".join(p.get("library_name", "").split())
        institute_name  = " ".join(p.get("institute_name", "").split())
        institute_type  = p.get("institute_type",  "").strip()
        institute_email = p.get("institute_email", "").strip().lower()
        phone_number    = p.get("phone_number",    "").strip()
        address         = p.get("address",         "").strip()
        district        = p.get("district",        "").strip()
        state           = p.get("state",           "").strip()
        country         = p.get("country",         "").strip()
        admin_full_name       = p.get("admin_full_name", "").strip()
        legacy_decl           = p.get("declaration")
        ack_terms             = (p.get("declaration_terms") == "accepted") or bool(legacy_decl)
        ack_privacy           = (p.get("declaration_privacy") == "accepted") or bool(legacy_decl)
        ack_authority         = (p.get("declaration_authority") == "accepted") or bool(legacy_decl)
        marketing_opt_in      = p.get("marketing_opt_in") == "accepted"

        required = {
            "Library name":       library_name,
            "Library type":       institute_type,
            "Official email":     institute_email,
            "Phone number":       phone_number,
            "Address":            address,
            "District":           district,
            "State":              state,
            "Country":            country,
            "Administrator name": admin_full_name,
        }
        missing = [label for label, val in required.items() if not val]
        if missing:
            messages.error(request, f"Please fill in: {', '.join(missing)}.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        if not (ack_terms and ack_privacy and ack_authority):
            messages.error(
                request,
                "Please accept all three required registration acknowledgements (Terms of Service, Privacy Policy, and Institutional Authority Declaration).",
            )
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", institute_email):
            messages.error(request, "Please enter a valid email address.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        try:
            Library.phone_validator(phone_number)
        except DjangoValidationError:
            messages.error(request, "Please enter a valid phone number.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        valid_types = Library.valid_institute_types()
        if institute_type not in valid_types:
            messages.error(request, "Invalid library type selected.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        if institute_type in Library.ACADEMIC_INSTITUTE_TYPES and not institute_name:
            messages.error(request, "Institution name is required for academic/institutional libraries.")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        if "library_logo" not in request.FILES:
            messages.error(request, "Library logo is required. Please upload a JPG or PNG image (max 2 MB).")
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        logo_b64 = None
        logo_mime = None
        try:
            raw_logo, logo_mime = validate_uploaded_image(
                request.FILES["library_logo"],
                max_bytes=2 * 1024 * 1024,
                allowed_mimes=("image/jpeg", "image/png"),
            )
            logo_b64 = base64.b64encode(raw_logo).decode("ascii")
        except ValueError as img_err:
            messages.error(request, str(img_err))
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_LIBRARY,
            identifier=institute_email,
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_LIBRARY,
            purpose=OTPVerification.PURPOSE_REGISTER,
            identifier=institute_email,
            recipient_email=institute_email,
            context_label=library_name,
        )
        if otp_rec is None:
            messages.error(
                request,
                "Unable to send verification OTP email right now. Please check email/SMTP settings or try again shortly.",
            )
            return render(request, "accounts/sign_up.html", {**base_ctx, "post": p})

        pending = {
            "library_name": library_name,
            "institute_name": institute_name,
            "institute_type": institute_type,
            "institute_email": institute_email,
            "phone_number": phone_number,
            "address": address,
            "district": district,
            "state": state,
            "country": country,
            "admin_full_name": admin_full_name,
            "terms_version": "1.0",
            "accepted_at": timezone.now().isoformat(),
            "acknowledgements": {
                "terms": ack_terms,
                "privacy": ack_privacy,
                "authority": ack_authority,
                "marketing_opt_in": marketing_opt_in,
            },
            "logo_b64": logo_b64,
            "logo_mime": logo_mime,
            "masked_email": mask_email(institute_email),
            "otp_id": otp_rec.pk,
        }
        request.session[session_key] = pending
        messages.success(request, f"A 6-digit verification OTP has been sent to {pending['masked_email']}.")
        return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})

    return render(request, "accounts/sign_up.html", {**base_ctx, "pending": pending, "post": {}})


# ==========================================================
# 🔑 FORGOT PASSWORD
# ==========================================================
@never_cache
def view_forget_password(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        user  = User.objects.filter(email__iexact=email, is_active=True).first()

        if user:
            uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
            token  = default_token_generator.make_token(user)
            reset_path = reverse("accounts:password_reset_confirm", kwargs={"uidb64": uidb64, "token": token})
            reset_url  = request.build_absolute_uri(reset_path)

            lib      = getattr(user, "library", None)
            lib_name = lib.library_name if lib else (user.get_full_name() or user.username)
            _send_email("send_password_reset_link_email", user, reset_url, lib_name)

        messages.success(request, "If this email exists, password reset instructions have been sent.")
        return redirect("accounts:signin")

    return render(request, "accounts/forget_password.html")


@never_cache
def view_password_reset_confirm(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid, is_active=True)
    except Exception:
        user = None

    if user is None or not default_token_generator.check_token(user, token):
        messages.error(request, "This password reset link is invalid or has expired.")
        return redirect("accounts:forgetpassword")

    if request.method == "POST":
        new_pw     = request.POST.get("new_password", "")
        confirm_pw = request.POST.get("confirm_password", "")
        if new_pw != confirm_pw:
            messages.error(request, "Passwords do not match.")
        else:
            try:
                validate_password(new_pw, user=user)
            except DjangoValidationError as exc:
                for err in exc.messages:
                    messages.error(request, err)
            else:
                user.set_password(new_pw)
                user.save()
                try:
                    from core.email_service import send_password_change_confirmation_email
                    send_password_change_confirmation_email(user)
                except Exception:
                    pass
                messages.success(request, "Your password has been updated. Please sign in.")
                return redirect("accounts:signin")

    return render(request, "accounts/reset_password_confirm.html", {
        "uidb64": uidb64,
        "token":  token,
    })


# ==========================================================
# 🏛️ LIBRARY SETUP  (first-time onboarding)
# ==========================================================

_VALID_TIMEZONES = {
    "Asia/Kolkata", "Asia/Dhaka", "Asia/Kathmandu", "Asia/Colombo",
    "Asia/Dubai", "Asia/Singapore", "Asia/Tokyo",
    "Europe/London", "Europe/Paris",
    "America/New_York", "America/Chicago", "America/Los_Angeles",
}

_VALID_DAYS = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}


@login_required
def library_setup_view(request):
    """
    First-time library configuration page.

    GET  – Render setup form. If already configured, redirect to dashboard.
    POST – Validate and save everything to LibraryRuleSettings.
           Borrow limits are also mirrored to MemberSettings.
           Notifications are saved to NotificationSettings.
    """
    library = _get_library_or_404(request)
    rules, _ = LibraryRuleSettings.objects.get_or_create(library=library)

    if _is_setup_complete(library, rules):
        return redirect("/authentication/admin_dashboard/")

    if request.method == "POST":
        errors = {}
        p = request.POST

        timezone_val         = p.get("timezone",              "").strip()
        student_borrow_limit = p.get("student_borrow_limit",  "").strip()
        teacher_borrow_limit = p.get("teacher_borrow_limit",  "").strip()
        max_books            = p.get("max_books_per_member",   "").strip()
        late_fine            = p.get("late_fine",              "").strip()
        working_days_raw     = p.get("working_days",           "").strip()

        # ── Validate timezone ─────────────────────────────────────
        if not timezone_val or timezone_val not in _VALID_TIMEZONES:
            errors["timezone"] = "Please select a valid time zone."

        # ── Validate borrow limits based on library type ──────────
        if library.is_academic_institution:
            sbl_val = _int(student_borrow_limit, None)
            if sbl_val is None or not (1 <= sbl_val <= 50):
                errors["student_borrow_limit"] = "Enter a value between 1 and 50."
            tbl_val = _int(teacher_borrow_limit, None)
            if tbl_val is None or not (1 <= tbl_val <= 50):
                errors["teacher_borrow_limit"] = "Enter a value between 1 and 50."
            mb_val = _int(max_books, None)
            if mb_val is None or not (1 <= mb_val <= 50):
                mb_val = max(sbl_val or 3, tbl_val or 5)
        else:
            mb_val = _int(max_books, None)
            if mb_val is None or not (1 <= mb_val <= 50):
                errors["max_books_per_member"] = "Enter a value between 1 and 50."
            sbl_val = rules.student_borrow_limit or 3
            tbl_val = rules.teacher_borrow_limit or 5

        # ── Validate late fine ────────────────────────────────────
        lf_val = _dec(late_fine, None)
        if lf_val is None or lf_val < 0:
            errors["late_fine"] = "Must be 0 or greater."

        # ── Validate working days ─────────────────────────────────
        days_list = [
            d.strip() for d in working_days_raw.split(",")
            if d.strip() in _VALID_DAYS
        ]
        if not days_list:
            errors["working_days"] = "Select at least one working day."

        # ── Library code is permanent once generated ───────────────

        # ── Return errors ─────────────────────────────────────────
        if errors:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"ok": False, "errors": errors}, status=422)
            for msg in errors.values():
                messages.error(request, msg)
            return render(request, "accounts/library_setup.html", _setup_ctx(library, rules))

        # ── Save everything to LibraryRuleSettings ────────────────
        try:
            with transaction.atomic():

                # Core rule fields
                rules.student_borrow_limit  = sbl_val
                rules.teacher_borrow_limit  = tbl_val
                rules.max_books_per_member  = mb_val
                rules.late_fine             = lf_val
                rules.timezone              = timezone_val
                rules.working_days          = ",".join(days_list)
                rules.is_setup_complete     = True

                # Loan behaviour toggles
                rules.auto_fine             = p.get("auto_fine")             == "on"
                rules.allow_renewal         = p.get("allow_renewal")         == "on"
                rules.allow_partial_payment = p.get("allow_partial_payment") == "on"
                rules.auto_mark_lost        = p.get("auto_mark_lost")        == "on"
                from subscriptions.features import library_has_feature
                rules.allow_advance_booking = (
                    p.get("allow_advance_booking") == "on"
                    and library_has_feature(library, "advance_booking")
                )
                rules.save()

                # Mirror borrow limits + member permissions to MemberSettings
                member_cfg, _ = MemberSettings.objects.get_or_create(library=library)
                member_cfg.student_borrow_limit      = sbl_val
                member_cfg.teacher_borrow_limit      = tbl_val
                member_cfg.allow_self_registration   = p.get("allow_self_registration")   == "on"
                member_cfg.require_admin_approval    = p.get("require_admin_approval")    == "on"
                member_cfg.enable_member_id_download = p.get("enable_member_id_download") == "on"
                member_cfg.allow_profile_edit        = p.get("allow_profile_edit")        == "on"
                member_cfg.save()

                # Notification preferences
                notif, _ = NotificationSettings.objects.get_or_create(library=library)
                notif.email_overdue_reminder = p.get("email_overdue_reminder") == "on"
                notif.sms_reminder           = p.get("sms_reminder")           == "on"
                notif.monthly_usage_report   = p.get("monthly_usage_report")   == "on"
                notif.weekly_database_backup = p.get("weekly_database_backup") == "on"
                notif.daily_activity_summary = p.get("daily_activity_summary") == "on"
                notif.save()

                library.save()

        except Exception as exc:
            import traceback; traceback.print_exc()
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"ok": False, "errors": {"__all__": str(exc)}}, status=500)
            messages.error(request, f"Setup failed: {exc}")
            return render(request, "accounts/library_setup.html", _setup_ctx(library, rules))

        # ── Success ───────────────────────────────────────────────
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({
                "ok":      True,
                "code":    library.library_code,
                "redirect": "/authentication/admin_dashboard/",
            })

        messages.success(request, "✅ Library configured successfully! All modules are now active.")
        return redirect("/authentication/admin_dashboard/")

    # GET
    return render(request, "accounts/library_setup.html", _setup_ctx(library, rules))


# ── AJAX: regenerate library code (blocked once generated) ───
@login_required
@require_POST
def regenerate_library_code(request):
    import random, string
    library = _get_library_or_404(request)
    if library.library_code:
        return JsonResponse(
            {
                "ok": False,
                "error": "Library code is permanent and cannot be regenerated once generated.",
                "code": library.library_code,
                "library_code": library.library_code,
            },
            status=403,
        )
    chars    = string.ascii_uppercase.replace("I", "").replace("O", "") + "23456789"
    attempts = 0
    while True:
        code = "DG-" + "".join(random.choices(chars, k=4))
        if not Library.objects.filter(library_code=code).exists():
            break
        attempts += 1
        if attempts > 50:
            return JsonResponse({"ok": False, "error": "Could not generate code."}, status=500)
    library.library_code = code
    library.save(update_fields=["library_code", "updated_at"])
    return JsonResponse({"ok": True, "code": code, "library_code": code})


def _is_setup_complete(library, rules):
    return getattr(rules, "is_setup_complete", False)


def _setup_ctx(library, rules):
    return {
        "library":      library,
        "rules":        rules,
        "timezone":     getattr(rules, "timezone",      "Asia/Kolkata"),
        "working_days": getattr(rules, "working_days",  "Mon,Tue,Wed,Thu,Fri"),
    }


# # ==========================================================
# # 🏠 ADMIN DASHBOARD
# # ==========================================================
# @login_required
# def admin_dashboard(request):
#     library  = _get_library_or_404(request)
#     rules_qs = LibraryRuleSettings.objects.filter(library=library).first()
#     if rules_qs and not _is_setup_complete(library, rules_qs):
#         return redirect("/authentication/library_setup/")

#     owner = library.user

#     from accounts.models import Library
#     from books.models import Book, Category
#     from members.models import Member
#     from transactions.models import Transaction

#     today            = date.today()
#     this_month_start = _first_of_month(today, months_back=0)
#     last_month_start = _first_of_month(today, months_back=1)
#     last_month_end   = this_month_start - timedelta(days=1)

#     if request.user.is_superuser:
#         total_libraries      = Library.objects.count()
#         libraries_this_month = Library.objects.filter(created_at__date__gte=this_month_start).count()
#         libraries_last_month = Library.objects.filter(
#             created_at__date__gte=last_month_start,
#             created_at__date__lte=last_month_end,
#         ).count()
#     else:
#         total_libraries = 1
#         libraries_this_month = libraries_last_month = 0
#     libraries_change = libraries_this_month - libraries_last_month

#     total_books  = Book.objects.filter(owner=owner).count()
#     books_change = (
#         Book.objects.filter(owner=owner, created_at__date__gte=this_month_start).count()
#         - Book.objects.filter(
#             owner=owner,
#             created_at__date__gte=last_month_start,
#             created_at__date__lte=last_month_end,
#         ).count()
#     )

#     total_members  = Member.objects.filter(owner=owner, status="active").count()
#     members_change = (
#         Member.objects.filter(owner=owner, date_joined__gte=this_month_start).count()
#         - Member.objects.filter(
#             owner=owner,
#             date_joined__gte=last_month_start,
#             date_joined__lte=last_month_end,
#         ).count()
#     )

#     base_txns           = Transaction.objects.for_library(library)
#     active_transactions = base_txns.filter(
#         status__in=(Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE)
#     ).count()
#     transactions_change = (
#         base_txns.filter(issue_date__gte=this_month_start).count()
#         - base_txns.filter(
#             issue_date__gte=last_month_start,
#             issue_date__lte=last_month_end,
#         ).count()
#     )

#     count_map = {
#         row["status"]: row["cnt"]
#         for row in Member.objects.filter(owner=owner)
#             .values("status")
#             .annotate(cnt=Count("id"))
#     }
#     active_count   = count_map.get("active",   0)
#     passout_count  = count_map.get("passout",  0)
#     inactive_count = count_map.get("inactive", 0)
#     total_count    = active_count + passout_count + inactive_count

#     def _pct(n):
#         return round(n / total_count * 100, 1) if total_count else 0

#     stats = {
#         "active_count":        active_count,
#         "passout_count":       passout_count,
#         "inactive_count":      inactive_count,
#         "total_count":         total_count,
#         "active_percentage":   _pct(active_count),
#         "passout_percentage":  _pct(passout_count),
#         "inactive_percentage": _pct(inactive_count),
#     }

#     # ── Chart 1: Monthly Loans (last 6 months) ────────────────
#     _loan_labels_raw, _loan_data_raw = [], []
#     for i in range(5, -1, -1):
#         ms  = _first_of_month(today, months_back=i)
#         me  = _first_of_next_month(ms)
#         cnt = base_txns.filter(issue_date__gte=ms, issue_date__lt=me).count()
#         _loan_labels_raw.append(ms.strftime("%b %Y"))
#         _loan_data_raw.append(cnt)
#     loans_have_data = any(v > 0 for v in _loan_data_raw)

#     # ── Chart 2: Books by Category ────────────────────────────
#     cat_qs = (
#         Category.objects
#         .filter(owner=owner)
#         .annotate(cnt=Count("books"))
#         .filter(cnt__gt=0)
#         .order_by("-cnt")[:8]
#     )
#     _cat_labels_raw      = [c.name for c in cat_qs]
#     _cat_data_raw        = [c.cnt  for c in cat_qs]
#     categories_have_data = len(_cat_labels_raw) > 0

#     # ── Chart 3: New Members per day (last 7 days) ────────────
#     day_count_map = {
#         row["date_joined"]: row["cnt"]
#         for row in Member.objects.filter(
#             owner=owner,
#             date_joined__gte=today - timedelta(days=6),
#             date_joined__lte=today,
#         ).values("date_joined").annotate(cnt=Count("id"))
#     }
#     _day_labels_raw, _day_data_raw = [], []
#     for i in range(6, -1, -1):
#         d = today - timedelta(days=i)
#         _day_labels_raw.append(d.strftime("%a"))
#         _day_data_raw.append(day_count_map.get(d, 0))
#     members_chart_have_data = any(v > 0 for v in _day_data_raw)

#     # ── Chart 4: Members by Department ───────────────────────
#     dept_qs = (
#         Member.objects
#         .filter(owner=owner)
#         .values("department__name")
#         .annotate(cnt=Count("id"))
#         .order_by("-cnt")
#     )
#     _dept_labels_raw = [row["department__name"] or "No Department" for row in dept_qs]
#     _dept_data_raw   = [row["cnt"] for row in dept_qs]

#     # ── Recent Activity Feed ──────────────────────────────────
#     recent_activities = []
#     for txn in base_txns.select_related("member", "book").order_by("-created_at")[:5]:
#         if txn.status == Transaction.STATUS_RETURNED:
#             icon, color, title = "undo-alt",             "green",  f"Book returned: {txn.book.title}"
#         elif txn.status == Transaction.STATUS_OVERDUE:
#             icon, color, title = "exclamation-triangle",  "red",   f"Overdue: {txn.book.title}"
#         elif txn.status == Transaction.STATUS_LOST:
#             icon, color, title = "times-circle",          "red",   f"Lost book: {txn.book.title}"
#         else:
#             icon, color, title = "book",                  "blue",  f"Book issued: {txn.book.title}"
#         recent_activities.append({
#             "title":       title,
#             "description": f"{txn.member.first_name} {txn.member.last_name}",
#             "icon":        icon,
#             "color":       color,
#             "timestamp":   timesince(txn.created_at) + " ago",
#         })

#     for m in Member.objects.filter(owner=owner).order_by("-date_joined", "-id")[:3]:
#         joined_dt  = datetime.combine(m.date_joined, datetime.min.time())
#         role_label = m.get_role_display() if hasattr(m, "get_role_display") else ""
#         recent_activities.append({
#             "title":       f"New member: {m.first_name} {m.last_name}",
#             "description": f"ID: {m.member_id}  {role_label}".strip(),
#             "icon":        "user-plus",
#             "color":       "purple",
#             "timestamp":   timesince(joined_dt) + " ago",
#         })
#     recent_activities = recent_activities[:8]

#     recent_members = (
#         Member.objects
#         .filter(owner=owner)
#         .select_related("department")
#         .order_by("-date_joined", "-id")[:5]
#     )

#     library_logo_b64 = ""
#     if library.library_logo and library.library_logo_mime:
#         raw = base64.b64encode(bytes(library.library_logo)).decode("ascii")
#         library_logo_b64 = f"data:{library.library_logo_mime};base64,{raw}"

#     notification_count = base_txns.filter(status=Transaction.STATUS_OVERDUE).count()

#     return render(request, "dashboards/admin_dashboard.html", {
#         "total_libraries":     total_libraries,
#         "libraries_change":    libraries_change,
#         "total_books":         total_books,
#         "books_change":        books_change,
#         "total_members":       total_members,
#         "members_change":      members_change,
#         "active_transactions": active_transactions,
#         "transactions_change": transactions_change,
#         "stats":               stats,
#         "monthly_loan_labels": json.dumps(_loan_labels_raw)  if loans_have_data         else "",
#         "monthly_loan_data":   json.dumps(_loan_data_raw)    if loans_have_data         else "",
#         "category_labels":     json.dumps(_cat_labels_raw)   if categories_have_data    else "",
#         "category_data":       json.dumps(_cat_data_raw)     if categories_have_data    else "",
#         "member_day_labels":   json.dumps(_day_labels_raw)   if members_chart_have_data else "",
#         "member_day_data":     json.dumps(_day_data_raw)     if members_chart_have_data else "",
#         "department_labels":   json.dumps(_dept_labels_raw),
#         "department_data":     json.dumps(_dept_data_raw),
#         "recent_activities":   recent_activities,
#         "recent_members":      recent_members,
#         "library_logo_b64":    library_logo_b64,
#         "notification_count":  notification_count,
#     })


# ==========================================================
# ⚙️ SETTINGS PAGE
# ==========================================================
@login_required
def settings_view(request):
    try:
        library = Library.objects.get(user=request.user)
    except Library.DoesNotExist:
        messages.error(request, "No library found for your account.")
        return redirect("/authentication/admin_dashboard/")

    rules,         _ = LibraryRuleSettings.objects.get_or_create(library=library)
    member_cfg,    _ = MemberSettings.objects.get_or_create(library=library)
    security,      _ = SecuritySettings.objects.get_or_create(library=library)
    notifications, _ = NotificationSettings.objects.get_or_create(library=library)
    appearance,    _ = AppearanceSettings.objects.get_or_create(library=library)

    # ── Subscription (from subscriptions app) ────────────────────────────
    Subscription, Plan = _get_subscription_models()
    subscription = None
    try:
        from subscriptions.views import _resolve_subscription
        subscription = _resolve_subscription(library)
    except Exception:
        try:
            subscription = library.subscription_detail
        except Exception:
            pass

    if request.method == "POST":
        section = request.POST.get("form_type", "").strip()

        # ── Profile ───────────────────────────────────────────────
        if section == "profile":
            user            = request.user
            new_email       = request.POST.get("email", user.email).strip().lower()
            try:
                validate_email(new_email)
            except DjangoValidationError:
                messages.error(request, "Please enter a valid email address.")
                return redirect("/authentication/settings/")
            from members.models import Member as _LibMember
            if _LibMember.objects.filter(owner=user, email__iexact=new_email).exists():
                messages.error(request, "This email address is already used by a member in your library.")
                return redirect("/authentication/settings/")

            user.first_name = request.POST.get("first_name", user.first_name).strip()
            user.last_name  = request.POST.get("last_name",  user.last_name).strip()
            user.email      = new_email
            user.save()

            profile_phone = (
                request.POST.get("profile_phone_number")
                if "profile_phone_number" in request.POST
                else request.POST.get("phone_number", library.phone_number or "")
            ).strip()
            library.phone_number = profile_phone or library.phone_number

            from subscriptions.features import library_has_feature
            _can_brand = library_has_feature(library, "custom_branding")
            if "library_logo" in request.FILES:
                if _can_brand:
                    try:
                        raw_logo, logo_mime = validate_uploaded_image(
                            request.FILES["library_logo"],
                            max_bytes=2 * 1024 * 1024,
                            allowed_mimes=("image/jpeg", "image/png", "image/webp"),
                        )
                        library.library_logo      = raw_logo
                        library.library_logo_mime = logo_mime
                    except ValueError as img_err:
                        messages.error(request, str(img_err))
                        return redirect("/authentication/settings/")
                else:
                    messages.warning(request, "Custom logo upload is not available on your current plan. Upgrade to unlock branding features.")
            elif request.POST.get("remove_logo") == "1":
                if _can_brand:
                    library.library_logo = library.library_logo_mime = None
                else:
                    messages.warning(request, "Custom branding changes are not available on your current plan.")
            library.save()
            messages.success(request, "Profile updated successfully.")

        # ── Security ──────────────────────────────────────────────
        elif section == "security":
            from subscriptions.features import evaluate_library_feature
            sec_eval = evaluate_library_feature(library, "security_controls")
            if not sec_eval["allowed"]:
                messages.warning(
                    request,
                    f"Advanced Security Controls cannot be modified ({sec_eval['status_label']}).",
                )
            else:
                security.two_factor_auth             = request.POST.get("two_factor_auth")             == "on"
                security.lock_after_failed_attempts  = request.POST.get("lock_after_failed_attempts")  == "on"
                security.force_password_reset        = request.POST.get("force_password_reset")        == "on"
                security.login_email_notification    = request.POST.get("login_email_notification")    == "on"
                security.allow_multiple_device_login = request.POST.get("allow_multiple_device_login") == "on"
                security.failed_login_attempts_limit = max(
                    1,
                    min(
                        20,
                        _int(request.POST.get("failed_login_attempts_limit"), security.failed_login_attempts_limit),
                    ),
                )
                security.save()
                messages.success(request, "Security settings saved.")

        # ── System ────────────────────────────────────────────────
        elif section == "system":
            new_inst_email = request.POST.get("institute_email", library.institute_email).strip().lower()
            try:
                validate_email(new_inst_email)
            except DjangoValidationError:
                messages.error(request, "Please enter a valid institute email address.")
                return redirect("/authentication/settings/")
            from members.models import Member as _LibMember
            if _LibMember.objects.filter(owner=library.user, email__iexact=new_inst_email).exists():
                messages.error(request, "This email address is already used by a member in your library.")
                return redirect("/authentication/settings/")

            sys_phone = (
                request.POST.get("system_phone_number")
                if "system_phone_number" in request.POST
                else request.POST.get("phone_number", library.phone_number or "")
            ).strip()
            library.library_name    = request.POST.get("library_name",    library.library_name).strip() or library.library_name
            library.institute_name  = request.POST.get("institute_name",  library.institute_name).strip()
            library.institute_email = new_inst_email
            library.phone_number    = sys_phone
            library.address         = request.POST.get("address",         library.address).strip()
            library.district        = request.POST.get("district",        library.district).strip()
            library.state           = request.POST.get("state",           library.state).strip()
            library.country         = request.POST.get("country",         library.country).strip()
            library.save()
            from subscriptions.features import evaluate_library_feature
            brand_eval = evaluate_library_feature(library, "custom_branding")
            ui_eval = evaluate_library_feature(library, "ui_customization")
            if brand_eval["allowed"]:
                raw_color = request.POST.get("primary_color", appearance.primary_color).strip()
                if re.match(r"^#[0-9a-fA-F]{6}$", raw_color):
                    appearance.primary_color = raw_color
            elif "primary_color" in request.POST and request.POST.get("primary_color", "").strip() != appearance.primary_color:
                messages.warning(request, f"Custom Branding colour skipped ({brand_eval['status_label']}).")
            if ui_eval["allowed"]:
                appearance.dark_mode            = request.POST.get("dark_mode")            == "on"
                appearance.compact_view         = request.POST.get("compact_view")         == "on"
                appearance.dashboard_animation  = request.POST.get("dashboard_animation")  == "on"
                appearance.show_welcome_message = request.POST.get("show_welcome_message") == "on"
            elif any(request.POST.get(k) == "on" for k in ("dark_mode", "compact_view", "dashboard_animation", "show_welcome_message")):
                messages.warning(request, f"Dashboard UI customization skipped ({ui_eval['status_label']}).")
            appearance.save()
            messages.success(request, "System settings updated successfully.")

        # ── Notifications ─────────────────────────────────────────
        elif section == "notifications":
            from subscriptions.features import evaluate_library_feature
            notif_gates = [
                ("email_overdue_reminder", "email_reminders", "Email Overdue Reminder"),
                ("sms_reminder", "sms_notifications", "SMS Reminders"),
                ("monthly_usage_report", "scheduled_reports", "Monthly Usage Report"),
                ("weekly_database_backup", "backup_download", "Weekly Database Backup"),
                ("daily_activity_summary", "scheduled_reports", "Daily Activity Summary"),
            ]
            blocked_msgs = []
            for field_name, fkey, label in notif_gates:
                wants = request.POST.get(field_name) == "on"
                ev = evaluate_library_feature(library, fkey)
                if ev["allowed"]:
                    setattr(notifications, field_name, wants)
                else:
                    if wants:
                        blocked_msgs.append(f"{label} ({ev['status_label']})")
                    setattr(notifications, field_name, False)
            notifications.save()
            if blocked_msgs:
                messages.warning(request, "Restricted notification features were not enabled: " + ", ".join(blocked_msgs) + ".")
            else:
                messages.success(request, "Notification preferences saved.")

        # ── Fine & Loans ──────────────────────────────────────────
        elif section == "fine":
            from subscriptions.features import evaluate_library_feature
            rules.max_books_per_member     = max(1, _int(request.POST.get("max_books_per_member"),  rules.max_books_per_member))
            raw_loan_days = (request.POST.get("loan_period_days") or "").strip()
            try:
                parsed_days = Decimal(raw_loan_days)
                rules.borrowing_period = max(
                    Decimal("0.0001"),
                    min(Decimal("365.0000"), parsed_days.quantize(Decimal("0.0001"))),
                )
            except (InvalidOperation, ValueError):
                pass
            rules.max_renewal_count        = max(0, _int(request.POST.get("renewal_limit"),         rules.max_renewal_count))
            rules.grace_period             = max(0, _int(request.POST.get("grace_period_days"),     rules.grace_period))

            fine_eval = evaluate_library_feature(library, "fine_management")
            if fine_eval["allowed"]:
                rules.late_fine = max(0, _dec(request.POST.get("fine_per_day"), rules.late_fine))
                rules.lost_book_charge_formula = request.POST.get("lost_book_charge_formula", rules.lost_book_charge_formula or "").strip()[:255]

            fine_toggles = [
                ("auto_fine", "fine_management", "Auto Fine"),
                ("allow_renewal", "loan_renewal", "Allow Renewal"),
                ("allow_partial_payment", "payment_management", "Allow Partial Payment"),
                ("auto_mark_lost", "fine_management", "Auto Mark Lost"),
                ("allow_advance_booking", "advance_booking", "Allow Advance Booking"),
            ]
            blocked_rules = []
            for field_name, fkey, label in fine_toggles:
                wants = request.POST.get(field_name) == "on"
                ev = evaluate_library_feature(library, fkey)
                if ev["allowed"]:
                    setattr(rules, field_name, wants)
                else:
                    if wants:
                        blocked_rules.append(f"{label} ({ev['status_label']})")
                    setattr(rules, field_name, False)

            interest_eval = evaluate_library_feature(library, "fine_interest")
            wants_interest = request.POST.get("enable_fine_interest") == "on"
            if interest_eval["allowed"]:
                rules.enable_fine_interest = wants_interest
                rules.fine_due_days = max(0, min(365, _int(request.POST.get("fine_due_days"), rules.fine_due_days)))
                raw_rate = (request.POST.get("fine_interest_rate") or "").strip()
                try:
                    rate_dec = Decimal(raw_rate)
                    rules.fine_interest_rate = max(
                        Decimal("0.00"),
                        min(Decimal("100.00"), rate_dec.quantize(Decimal("0.01"))),
                    )
                except (InvalidOperation, ValueError):
                    pass
                basis_val = (request.POST.get("fine_interest_basis") or rules.fine_interest_basis).strip()
                if basis_val in ("monthly", "daily"):
                    rules.fine_interest_basis = basis_val
            else:
                if wants_interest:
                    blocked_rules.append(f"Overdue Fine Interest ({interest_eval['status_label']})")
                rules.enable_fine_interest = False

            rules.save()
            from transactions.fine_sync import sync_fine_interest_for_library
            sync_fine_interest_for_library(library)
            if blocked_rules:
                messages.warning(request, "Restricted loan/fine features were not enabled: " + ", ".join(blocked_rules) + ".")
            else:
                messages.success(request, "Loan & fine settings saved.")

        # ── Members ───────────────────────────────────────────────
        elif section == "members":
            from subscriptions.features import evaluate_library_feature
            if library.is_academic_institution:
                member_cfg.student_borrow_limit      = _int(request.POST.get("student_borrow_limit"),     member_cfg.student_borrow_limit)
                member_cfg.teacher_borrow_limit      = _int(request.POST.get("teacher_borrow_limit"),     member_cfg.teacher_borrow_limit)
            else:
                member_cfg.member_borrow_limit       = _int(request.POST.get("member_borrow_limit"),      member_cfg.member_borrow_limit)
            member_cfg.membership_validity_days  = max(1, _int(request.POST.get("membership_validity_days"), member_cfg.membership_validity_days))
            if not library.is_academic_institution:
                raw_fee = (request.POST.get("membership_fee") or "").strip()
                try:
                    fee_dec = Decimal(raw_fee)
                    member_cfg.membership_fee = max(
                        Decimal("0.00"),
                        fee_dec.quantize(Decimal("0.01")),
                    )
                except (InvalidOperation, ValueError):
                    pass

                raw_monthly_fee = (
                    request.POST.get("monthly_membership_fee") or ""
                ).strip()
                try:
                    monthly_fee_dec = Decimal(raw_monthly_fee)
                    member_cfg.monthly_membership_fee = max(
                        Decimal("0.00"),
                        monthly_fee_dec.quantize(Decimal("0.01")),
                    )
                except (InvalidOperation, ValueError):
                    pass

            blocked_mem = []
            if not library.is_academic_institution:
                wants_self_reg = request.POST.get("allow_self_registration") == "on"
                app_eval = evaluate_library_feature(library, "member_applications")
                if app_eval["allowed"]:
                    member_cfg.allow_self_registration = wants_self_reg
                else:
                    if wants_self_reg:
                        blocked_mem.append(f"Allow Self Registration ({app_eval['status_label']})")
                    member_cfg.allow_self_registration = False
            else:
                member_cfg.allow_self_registration = False

            member_cfg.require_admin_approval = request.POST.get("require_admin_approval") == "on"

            for field_name, fkey, label in (
                ("enable_member_id_download", "barcode_generation", "Member ID Card Download"),
                ("enable_paper_card", "card_paper", "Normal Paper Card (A5 Foldable)"),
                ("enable_pvc_card", "card_pvc", "PVC Membership Card (CR80)"),
                ("enable_digital_card", "card_digital", "Digital Membership Card"),
                ("allow_profile_edit", "member_profiles", "Allow Profile Edit"),
            ):
                wants = request.POST.get(field_name) == "on"
                ev = evaluate_library_feature(library, fkey)
                if ev["allowed"]:
                    setattr(member_cfg, field_name, wants)
                else:
                    if wants:
                        blocked_mem.append(f"{label} ({ev['status_label']})")
                    setattr(member_cfg, field_name, False)

            member_cfg.save()
            # Keep LibraryRuleSettings in sync
            rules.student_borrow_limit = member_cfg.student_borrow_limit
            rules.teacher_borrow_limit = member_cfg.teacher_borrow_limit
            rules.save()
            if blocked_mem:
                messages.warning(request, "Restricted member settings were not enabled: " + ", ".join(blocked_mem) + ".")
            else:
                messages.success(request, "Member settings saved.")

        elif section == "subscription":
            messages.info(
                request,
                "Subscription plan details are view-only here. Visit Subscription Plans to buy or upgrade a plan.",
            )

        elif section == "features":
            from subscriptions.features import sync_library_feature_settings
            from subscriptions.models import FeatureAccessAuditLog, LibraryFeatureSetting

            controls = sync_library_feature_settings(library)
            submitted = set(request.POST.getlist("enabled_feature"))
            eligible_keys = {
                item["feature"].key
                for item in controls
                if item["eligible"] and item["can_admin_toggle"]
            }
            changed = 0
            for item in controls:
                feature = item["feature"]
                if feature.key not in eligible_keys:
                    continue
                new_enabled = feature.key in submitted
                prev_enabled = item["enabled"]
                LibraryFeatureSetting.objects.update_or_create(
                    library=library,
                    feature=feature,
                    defaults={
                        "is_enabled": new_enabled,
                        "effective_enabled": new_enabled,
                        "plan_eligible": True,
                        "is_locked": False,
                    },
                )
                if new_enabled != prev_enabled:
                    changed += 1
                    FeatureAccessAuditLog.objects.create(
                        scope=FeatureAccessAuditLog.SCOPE_ADMIN_TOGGLE,
                        feature=feature,
                        library=library,
                        actor=request.user,
                        action="admin_enabled" if new_enabled else "admin_disabled",
                        previous_state="Enabled" if prev_enabled else "Disabled",
                        new_state="Enabled" if new_enabled else "Disabled",
                        reason="Updated by institution admin from Settings.",
                    )
            if submitted - eligible_keys:
                messages.warning(
                    request,
                    "Locked, disabled, or plan-excluded features cannot be enabled from Library Settings.",
                )
            elif changed:
                messages.success(request, "Feature toggles saved for your institution-approved capabilities.")
            else:
                messages.info(request, "No feature toggle changes were needed.")

        else:
            messages.warning(request, f"Unknown settings section: '{section}'.")

        return redirect("/authentication/settings/")

    # ── GET: build context ────────────────────────────────────────
    from subscriptions.features import (
        company_plans_configured,
        evaluate_library_feature,
        get_plan_limit,
        get_active_plan,
        library_has_feature,
        sync_library_feature_settings,
    )
    feature_states = {
        key: evaluate_library_feature(library, key)
        for key in (
            "security_controls",
            "custom_branding",
            "ui_customization",
            "email_reminders",
            "sms_notifications",
            "scheduled_reports",
            "backup_download",
            "fine_management",
            "fine_interest",
            "loan_renewal",
            "payment_management",
            "advance_booking",
            "member_applications",
            "barcode_generation",
            "card_paper",
            "card_pvc",
            "card_digital",
            "member_profiles",
        )
    }

    notification_list = [
        {"key": "email_overdue_reminder", "label": "Email Overdue Reminder",  "description": "Send email reminders when a loan becomes overdue.", "enabled": notifications.email_overdue_reminder, "state": feature_states["email_reminders"]},
        {"key": "sms_reminder",           "label": "SMS Reminders",            "description": "Send SMS reminders for due and overdue books.",    "enabled": notifications.sms_reminder,           "state": feature_states["sms_notifications"]},
        {"key": "monthly_usage_report",   "label": "Monthly Usage Report",     "description": "Receive a monthly summary report via email.",       "enabled": notifications.monthly_usage_report,   "state": feature_states["scheduled_reports"]},
        {"key": "weekly_database_backup", "label": "Weekly Database Backup",   "description": "Get notified when weekly backup completes.",        "enabled": notifications.weekly_database_backup, "state": feature_states["backup_download"]},
        {"key": "daily_activity_summary", "label": "Daily Activity Summary",   "description": "Receive a daily digest of library activity.",       "enabled": notifications.daily_activity_summary, "state": feature_states["scheduled_reports"]},
    ]

    system_settings = _Proxy({
        "org_name":       library.library_name,
        "institute_name": library.institute_name,
        "org_email":      library.institute_email,
        "org_phone":      library.phone_number or "",
        "org_address":    library.address,
        "district":       library.district,
        "state":          library.state,
        "country":        library.country,
        "primary_color":  appearance.primary_color,
    })

    loan_settings = _Proxy({
        "max_books_per_member":  rules.max_books_per_member,
        "loan_period_days":      rules.borrowing_period_display,
        "renewal_limit":         rules.max_renewal_count,
        "grace_period_days":     rules.grace_period,
        "fine_per_day":          rules.late_fine,
        "max_fine":              0,
        "waiver_percentage":     0,
        "auto_fine":             rules.auto_fine,
        "allow_renewal":         rules.allow_renewal,
        "allow_partial_payment": rules.allow_partial_payment,
        "auto_mark_lost":        rules.auto_mark_lost,
        "allow_advance_booking": rules.allow_advance_booking,
        "enable_fine_interest":  rules.enable_fine_interest,
        "fine_due_days":         rules.fine_due_days,
        "fine_interest_rate":    rules.fine_interest_rate,
        "fine_interest_basis":   rules.fine_interest_basis,
    })

    library_logo_b64 = None
    if library.library_logo:
        mime    = library.library_logo_mime or "image/png"
        encoded = base64.b64encode(bytes(library.library_logo)).decode("utf-8")
        library_logo_b64 = f"data:{mime};base64,{encoded}"

    unrestricted_mode = not company_plans_configured()
    plan = get_active_plan(library)
    feature_groups = []
    grouped_controls = {}
    for item in sync_library_feature_settings(library):
        group = item["feature"].group
        if group.pk not in grouped_controls:
            grouped_controls[group.pk] = {"group": group, "features": []}
            feature_groups.append(grouped_controls[group.pk])
        grouped_controls[group.pk]["features"].append(item)

    from core.gdrive_backup import get_target_drive_folder_name, oauth_is_configured, resolve_redirect_uri
    from core.models import GoogleDriveBackupConnection
    gdrive_conn = GoogleDriveBackupConnection.objects.filter(user=request.user).first()

    return render(request, "accounts/settings.html", {
        "library":               library,
        "rules":                 rules,
        "member_cfg":            member_cfg,
        "security":              security,
        "notifications":         notifications,
        "appearance":            appearance,
        "subscription":          subscription,
        "plan":                  plan,
        "feature_control_groups": feature_groups,
        "feature_states":        feature_states,
        "unrestricted_mode":     unrestricted_mode,
        "plan_limits": {
            "members": get_plan_limit(plan, "members") if plan else None,
            "books": get_plan_limit(plan, "books") if plan else None,
            "book_copies": get_plan_limit(plan, "book_copies") if plan else None,
        },
        "plan_feature_flags": {
            "reports": library_has_feature(library, "reports"),
            "data_export": library_has_feature(library, "data_export"),
            "sms": library_has_feature(library, "sms_notifications"),
            "email_reminders": library_has_feature(library, "email_reminders"),
            "priority_support": library_has_feature(library, "priority_support"),
        },
        "can_custom_branding":   feature_states["custom_branding"]["allowed"],
        "can_email_reminders":   feature_states["email_reminders"]["allowed"],
        "can_sms":               feature_states["sms_notifications"]["allowed"],
        "can_advance_booking":   feature_states["advance_booking"]["allowed"],
        "can_backup_download":   feature_states["backup_download"]["allowed"],
        "today_date":            timezone.now().date(),
        "system_settings":       system_settings,
        "loan_settings":         loan_settings,
        "notification_settings": notification_list,
        "library_logo_b64":      library_logo_b64,
        "active_sessions":       [],
        "gdrive_conn":           gdrive_conn,
        "gdrive_folder_name":    get_target_drive_folder_name(request.user),
        "gdrive_oauth_ready":    oauth_is_configured(),
        "gdrive_redirect_uri":   resolve_redirect_uri(request),
    })


# ==========================================================
# HELPERS
# ==========================================================

def _get_library_or_404(request):
    try:
        return request.user.library
    except Exception:
        raise Http404("No library associated with this account.")


def _first_of_month(ref_date, months_back=0):
    m, y = ref_date.month - months_back, ref_date.year
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def _first_of_next_month(d):
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _int(value, fallback=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _dec(value, fallback=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


class _Proxy:
    """Dict → dot-accessible object for template context."""
    def __init__(self, data: dict):
        for k, v in data.items():
            setattr(self, k, v)
