"""
superuser/views.py
==================
All views for the Dooars Granthika SaaS Superuser Dashboard.

Queries the REAL models:
  accounts.Library          — tenant record (library_name, library_code, status …)
  accounts.Subscription     — plan + expiry for each library
  accounts.LibraryRuleSettings — late_fine, borrowing_period …
  books.BookCopy            — physical copy count per library
  members.Member            — member count per library
  superuser.Plan            — plan definitions (price, features …)
  superuser.Invoice         — billing invoices
  superuser.BillingTransaction — payment events
  superuser.ActivityLog     — audit trail
"""

import hmac
import json
import os
from datetime import date as _date
from functools import wraps
from decimal import Decimal
from calendar import month_abbr
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.paginator import Paginator
from django.db import transaction as dj_tx
from django.db.models.deletion import ProtectedError
from django.db.models import Count, Sum, Q, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.core.cache import cache

from .models import (
    Invoice, BillingTransaction, ActivityLog,
    StaffRole, StaffMember, StaffTask,
    STAFF_PERMISSION_DEFINITIONS, STAFF_PERMISSION_KEYS, STAFF_ACCESS_PRESETS,
)
from .default_roles import DEFAULT_STAFF_ROLE_SLUGS, ensure_default_staff_roles
from core.models import ContactMessage, OTPVerification
from core.otp_service import (
    issue_otp,
    verify_otp,
    mask_email,
    resolve_superuser_account,
    resolve_staff_account,
    check_otp_send_rate_limit,
    check_otp_verify_rate_limit,
    seconds_until_resend,
)
from core.security import (
    check_rate_limit,
    get_client_ip,
    sanitize_filename,
    validate_uploaded_image,
    validate_uploaded_pdf,
)
from subscriptions.models import (
    CommonFeature,
    Feature,
    FeatureAccessAuditLog,
    FeatureGroup,
    LibraryFeatureOverride,
    Plan,
    PlanEntitlement,
    Subscription as PlanSubscription,
)
from .forms import (
    PlanForm, PlanDeleteForm,
    LibraryFilterForm, LibrarySuspendForm,
    SubscriptionFilterForm, SubscriptionActivateForm,
    BillingTransactionFilterForm, InvoiceFilterForm,
)

# ── Email + credential helpers ───────────────────────────────
try:
    from core.email_service import (
        send_staff_credentials_email,
        send_password_reset_email as _send_pw_reset,
    )
    _EMAIL_AVAILABLE = True
except ImportError:
    _EMAIL_AVAILABLE = False

try:
    from accounts.utils import generate_random_password, generate_username, is_valid_email
    _UTILS_AVAILABLE = True
except ImportError:
    import secrets, string as _string
    def generate_random_password(length=12):
        alphabet = _string.ascii_letters + _string.digits
        while True:
            pw = ''.join(secrets.choice(alphabet) for _ in range(length))
            if (any(c.isupper() for c in pw) and
                    any(c.islower() for c in pw) and
                    any(c.isdigit() for c in pw)):
                return pw
    def generate_username(prefix="DG", digits=8):
        number_part = ''.join(secrets.choice(_string.digits) for _ in range(digits))
        return f"{prefix}{number_part}"
    def is_valid_email(email):
        import re
        return bool(re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email.strip()))
    _UTILS_AVAILABLE = False


# ── Lazy imports for cross-app models ───────────────────────

def _get_library_model():
    from accounts.models import Library
    return Library

def _get_acc_subscription_model():
    from accounts.models import Subscription
    return Subscription

def _get_book_copy_model():
    try:
        from books.models import BookCopy
        return BookCopy
    except ImportError:
        return None

def _get_member_model():
    try:
        from members.models import Member
        return Member
    except ImportError:
        return None


# ─────────────────────────────────────────────
#  Access control
# ─────────────────────────────────────────────

def _generate_unique_employee_id(user_model=None):
    """Return a unique auto-generated Company/Staff ID (DPDGXXXXXX), or None if exhausted."""
    User = user_model or get_user_model()
    for _ in range(40):
        candidate = StaffMember._generate_employee_id()
        if (
            not StaffMember.objects.filter(employee_id__iexact=candidate).exists()
            and not User.objects.filter(username__iexact=candidate).exists()
        ):
            return candidate
    return None


def _is_superuser_or_staff(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    staff = getattr(user, 'staff_profile', None)
    return bool(
        staff is not None
        and staff.status == StaffMember.STATUS_ACTIVE
        and staff.can_access_portal
    )


def _unauthorized_portal_redirect(request):
    """Redirect unauthenticated or unauthorized users to the right login page."""
    if not request.user.is_authenticated:
        next_url = quote(request.get_full_path(), safe='')
        return redirect(f"{reverse('superuser:login')}?next={next_url}")
    if hasattr(request.user, 'staff_profile'):
        messages.error(
            request,
            'Access denied. Your staff portal access is disabled or inactive. Contact the Superuser.',
        )
        logout(request)
        return redirect('superuser:staff_login')
    messages.error(request, 'You do not have permission to access this portal.')
    return redirect('home')


def superuser_view(fn):
    """Decorator: login required + must be superuser or authorized portal staff."""
    @wraps(fn)
    def _wrapped(request, *args, **kwargs):
        if not _is_superuser_or_staff(request.user):
            return _unauthorized_portal_redirect(request)
        return fn(request, *args, **kwargs)
    return _wrapped


def superuser_only(fn):
    """Decorator: login required + must be a true superuser (not just staff)."""
    @wraps(fn)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            next_url = quote(request.get_full_path(), safe='')
            return redirect(f"{reverse('superuser:login')}?next={next_url}")
        if not request.user.is_superuser:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': 'Superuser access required.'}, status=403)
            messages.error(request, 'Only a Superuser can access this section.')
            if _is_superuser_or_staff(request.user):
                return redirect('superuser:dashboard')
            return redirect('home')
        return fn(request, *args, **kwargs)
    return _wrapped


def staff_permission_required(*perm_flags):
    """
    Decorator: user must be superuser OR an authorized StaffMember holding
    at least one of `perm_flags`.
    """
    def decorator(fn):
        @wraps(fn)
        def _wrapped(request, *args, **kwargs):
            if not _is_superuser_or_staff(request.user):
                return _unauthorized_portal_redirect(request)
            if request.user.is_superuser:
                return fn(request, *args, **kwargs)
            staff = _get_requesting_staff(request)
            if staff and any(staff.has_perm_flag(flag) for flag in perm_flags):
                return fn(request, *args, **kwargs)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': 'Permission denied.'}, status=403)
            messages.error(request, 'You do not have permission to access that section.')
            return redirect('superuser:dashboard')
        return _wrapped
    return decorator


def _extract_permissions_from_post(post_data):
    """Build granular staff access_permissions dict from POST checkbox inputs."""
    return {key: (post_data.get(f'perm_{key}') == 'on') for key in STAFF_PERMISSION_KEYS}


# ─────────────────────────────────────────────
#  Superuser & Staff Authentication
# ─────────────────────────────────────────────

def _safe_superuser_next(next_url):
    if next_url and next_url.startswith('/superuser/') and not next_url.startswith('//'):
        return next_url
    return None


@never_cache
def superuser_login(request):
    """Dedicated Superuser passwordless Email OTP login page ('Dooars-Granthika Login')."""
    if request.user.is_authenticated and request.user.is_superuser:
        return redirect('superuser:dashboard')

    User = get_user_model()
    has_superuser = User.objects.filter(is_superuser=True).exists()
    session_key = 'su_login_pending'
    pending = request.session.get(session_key)

    if request.method == 'POST':
        action = request.POST.get('action')
        if not action:
            action = 'verify_otp' if request.POST.get('otp_code') and pending else 'send_otp'
        client_ip = get_client_ip(request)

        if action == 'reset':
            request.session.pop(session_key, None)
            return redirect('superuser:login')

        if action == 'resend_otp' and pending:
            user = User.objects.filter(pk=pending.get('user_id'), is_superuser=True, is_active=True).first()
            if not user or not user.email:
                request.session.pop(session_key, None)
                messages.error(request, 'Session expired. Please enter your Employee ID again.')
                return redirect('superuser:login')

            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=user.email,
            )
            if wait > 0:
                messages.warning(request, f'Please wait {wait} seconds before requesting another OTP.')
                return render(request, 'superuser/auth/login.html', {
                    'has_superuser': has_superuser,
                    'pending': pending,
                    'next': request.POST.get('next', ''),
                })

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_SUPERUSER,
                identifier=user.email,
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/login.html', {
                    'has_superuser': has_superuser,
                    'pending': pending,
                    'next': request.POST.get('next', ''),
                })

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=user.email,
                recipient_email=user.email,
                user=user,
                context_label='Dooars-Granthika Login',
            )
            if otp_rec is None:
                messages.error(
                    request,
                    'Unable to send OTP email right now. Please check email/SMTP settings or try again shortly.',
                )
                return render(request, 'superuser/auth/login.html', {
                    'has_superuser': has_superuser,
                    'pending': pending,
                    'next': request.POST.get('next', ''),
                })

            pending['otp_id'] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh OTP has been sent to {pending['masked_email']}.")
            return render(request, 'superuser/auth/login.html', {
                'has_superuser': has_superuser,
                'pending': pending,
                'next': request.POST.get('next', ''),
            })

        if action == 'verify_otp':
            if not pending:
                messages.error(request, 'Please request an OTP first.')
                return redirect('superuser:login')

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/login.html', {
                    'has_superuser': has_superuser,
                    'pending': pending,
                    'next': request.POST.get('next', ''),
                })

            otp_code = request.POST.get('otp_code', '').strip()
            remember_me = request.POST.get('remember_me')
            user = User.objects.filter(pk=pending.get('user_id'), is_superuser=True, is_active=True).first()
            if not user:
                request.session.pop(session_key, None)
                messages.error(request, 'Account not found. Please start again.')
                return redirect('superuser:login')

            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending['identifier'],
                code=otp_code,
                otp_id=pending.get('otp_id'),
                expected_user=user,
            )
            if not ok:
                messages.error(request, err)
                return render(request, 'superuser/auth/login.html', {
                    'has_superuser': has_superuser,
                    'pending': pending,
                    'next': request.POST.get('next', ''),
                })

            request.session.pop(session_key, None)
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            request.session.set_expiry(86400 * 3 if remember_me else 0)
            try:
                from core.email_service import send_login_confirmation_email
                send_login_confirmation_email(
                    user.email,
                    username=user.username,
                    display_name=user.get_full_name() or user.username,
                    account_label='Dooars-Granthika Admin',
                    id_label='Employee ID',
                    ip_address=client_ip,
                )
            except Exception:
                pass
            messages.success(request, 'Signed in successfully.')
            next_url = _safe_superuser_next(request.GET.get('next') or request.POST.get('next'))
            return redirect(next_url or 'superuser:dashboard')

        # Step 1: Resolve Employee ID only (no email login) and send OTP to registered email
        identifier = (request.POST.get('employee_id') or request.POST.get('username') or '').strip()
        saved_next = request.POST.get('next', '')
        if not identifier:
            messages.error(request, 'Please enter your Employee ID.')
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        if '@' in identifier:
            messages.error(request, 'Please sign in using your Employee ID only (email login is disabled).')
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_SUPERUSER,
            identifier=identifier,
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        candidate = resolve_superuser_account(identifier)
        if candidate is None or not candidate.is_active or not candidate.is_superuser:
            if candidate is not None and hasattr(candidate, 'staff_profile'):
                messages.error(request, 'Company staff accounts must sign in using the Company Staff Login page.')
            else:
                messages.error(request, 'No active Superuser account found for that Employee ID.')
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        if not candidate.email:
            messages.error(request, 'No email address is registered on this account to receive OTP.')
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_SUPERUSER,
            purpose=OTPVerification.PURPOSE_LOGIN,
            identifier=candidate.email,
            recipient_email=candidate.email,
            user=candidate,
            context_label='Dooars-Granthika Login',
        )
        if otp_rec is None:
            messages.error(
                request,
                'Unable to send OTP email right now. Please check email/SMTP settings or try again shortly.',
            )
            return render(request, 'superuser/auth/login.html', {'has_superuser': has_superuser, 'next': saved_next})

        pending = {
            'user_id': candidate.pk,
            'identifier': candidate.email.lower(),
            'display_identifier': identifier,
            'masked_email': mask_email(candidate.email),
            'otp_id': otp_rec.pk,
        }
        request.session[session_key] = pending
        messages.success(request, f"A 6-digit login OTP has been sent to {pending['masked_email']}.")
        return render(request, 'superuser/auth/login.html', {
            'has_superuser': has_superuser,
            'pending': pending,
            'next': saved_next,
        })

    return render(request, 'superuser/auth/login.html', {
        'has_superuser': has_superuser,
        'pending': pending,
        'next': request.GET.get('next', ''),
    })


@never_cache
def superuser_register(request):
    """
    Passwordless Email-OTP Superuser self-registration view.
    Open for initial superuser setup (when no superuser exists), when logged in
    as an existing superuser, or if a valid SUPERUSER_REGISTRATION_KEY is provided.
    """
    User = get_user_model()
    has_superuser = User.objects.filter(is_superuser=True).exists()
    reg_key_env = os.getenv('SUPERUSER_REGISTRATION_KEY', '').strip()
    is_existing_superuser = request.user.is_authenticated and request.user.is_superuser
    registration_open = (not has_superuser) or is_existing_superuser or bool(reg_key_env)
    session_key = 'su_reg_pending'
    pending = request.session.get(session_key)

    if request.method == 'POST':
        client_ip = get_client_ip(request)
        if not registration_open:
            request.session.pop(session_key, None)
            messages.error(
                request,
                'Superuser registration is closed. Sign in with an existing superuser account.',
            )
            return redirect('superuser:login')

        action = request.POST.get('action')
        if not action:
            action = 'verify_otp' if request.POST.get('otp_code') and pending else 'send_otp'

        if action == 'reset':
            request.session.pop(session_key, None)
            return redirect('superuser:register')

        if action == 'resend_otp' and pending:
            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending['email'],
            )
            if wait > 0:
                messages.warning(request, f'Please wait {wait} seconds before requesting another OTP.')
                return render(request, 'superuser/auth/register.html', {
                    'has_superuser': has_superuser,
                    'require_key': has_superuser and not is_existing_superuser,
                    'registration_open': registration_open,
                    'pending': pending,
                    'post': pending,
                })

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_SUPERUSER,
                identifier=pending['email'],
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/register.html', {
                    'has_superuser': has_superuser,
                    'require_key': has_superuser and not is_existing_superuser,
                    'registration_open': registration_open,
                    'pending': pending,
                    'post': pending,
                })

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending['email'],
                recipient_email=pending['email'],
                context_label='Superuser Registration',
            )
            if otp_rec is None:
                messages.error(
                    request,
                    'Unable to send verification OTP email right now. Please check email/SMTP settings or try again shortly.',
                )
                return render(request, 'superuser/auth/register.html', {
                    'has_superuser': has_superuser,
                    'require_key': has_superuser and not is_existing_superuser,
                    'registration_open': registration_open,
                    'pending': pending,
                    'post': pending,
                })

            pending['otp_id'] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh OTP has been sent to {pending['masked_email']}.")
            return render(request, 'superuser/auth/register.html', {
                'has_superuser': has_superuser,
                'require_key': has_superuser and not is_existing_superuser,
                'registration_open': registration_open,
                'pending': pending,
                'post': pending,
            })

        if action == 'verify_otp':
            if not pending:
                messages.error(request, 'Please fill in your details and request an OTP first.')
                return redirect('superuser:register')

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/register.html', {
                    'has_superuser': has_superuser,
                    'require_key': has_superuser and not is_existing_superuser,
                    'registration_open': registration_open,
                    'pending': pending,
                    'post': pending,
                })

            otp_code = request.POST.get('otp_code', '').strip()
            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_SUPERUSER,
                purpose=OTPVerification.PURPOSE_REGISTER,
                identifier=pending['email'],
                code=otp_code,
                otp_id=pending.get('otp_id'),
            )
            if not ok:
                messages.error(request, err)
                return render(request, 'superuser/auth/register.html', {
                    'has_superuser': has_superuser,
                    'require_key': has_superuser and not is_existing_superuser,
                    'registration_open': registration_open,
                    'pending': pending,
                    'post': pending,
                })

            username = pending['username']
            email = pending['email']
            with dj_tx.atomic():
                # Re-check inside transaction to prevent concurrent initial-superuser race
                if (
                    User.objects.select_for_update().filter(is_superuser=True).exists()
                    and not is_existing_superuser
                    and not pending.get('key_verified')
                ):
                    request.session.pop(session_key, None)
                    messages.error(request, 'A superuser account has already been created.')
                    return redirect('superuser:login')

                if User.objects.filter(username__iexact=username).exists():
                    request.session.pop(session_key, None)
                    messages.error(request, f'Employee ID "{username}" was taken. Please register again.')
                    return redirect('superuser:register')
                if User.objects.filter(email__iexact=email).exists():
                    request.session.pop(session_key, None)
                    messages.error(request, f'Email "{email}" is already registered.')
                    return redirect('superuser:register')

                user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=None,
                    first_name=pending.get('first_name', ''),
                    last_name=pending.get('last_name', ''),
                    is_superuser=True,
                    is_staff=True,
                )

            request.session.pop(session_key, None)
            ActivityLog.log(
                action='superuser_registered',
                user=user,
                model_name='User',
                object_id=user.pk,
                notes=f'{pending.get("founder_title", "CEO & Founder")} "{username}" registered via Email OTP',
            )
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            try:
                from core.email_service import send_registration_confirmation_email
                send_registration_confirmation_email(
                    user.email,
                    username=user.username,
                    account_label=pending.get('founder_title', 'CEO & Founder'),
                    id_label='Employee ID',
                    extra_details={'Role': pending.get('founder_title', 'CEO & Founder')},
                )
            except Exception:
                pass
            messages.success(request, f'Superuser account "{username}" verified and created! Your Employee ID is {username}.')
            return redirect('superuser:dashboard')

        # Step 1: Validate registration fields and send OTP
        founder_title = request.POST.get('founder_title', 'CEO & Founder').strip() or 'CEO & Founder'
        email = request.POST.get('email', '').strip().lower()
        submitted_key = request.POST.get('registration_key', '').strip()

        ctx = {
            'has_superuser': has_superuser,
            'require_key': has_superuser and not is_existing_superuser,
            'registration_open': registration_open,
            'post': request.POST,
        }

        key_verified = False
        if has_superuser and not is_existing_superuser:
            if not reg_key_env or not hmac.compare_digest(submitted_key, reg_key_env):
                messages.error(request, 'Invalid registration key.')
                return render(request, 'superuser/auth/register.html', ctx)
            key_verified = True

        if not email:
            messages.error(request, 'Email address is required.')
            return render(request, 'superuser/auth/register.html', ctx)

        if not is_valid_email(email):
            messages.error(request, 'Please enter a valid email address.')
            return render(request, 'superuser/auth/register.html', ctx)

        if User.objects.filter(
            Q(is_superuser=True) | Q(staff_profile__isnull=False),
            email__iexact=email,
        ).exists():
            messages.error(request, f'An account with email "{email}" already exists.')
            return render(request, 'superuser/auth/register.html', ctx)

        username = _generate_unique_employee_id(User)
        if not username:
            messages.error(request, 'Unable to generate a unique Employee ID right now. Please try again.')
            return render(request, 'superuser/auth/register.html', ctx)

        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_SUPERUSER,
            identifier=email,
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, 'superuser/auth/register.html', ctx)

        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_SUPERUSER,
            purpose=OTPVerification.PURPOSE_REGISTER,
            identifier=email,
            recipient_email=email,
            context_label='Superuser Registration',
        )
        if otp_rec is None:
            messages.error(
                request,
                'Unable to send verification OTP email right now. Please check email/SMTP settings or try again shortly.',
            )
            return render(request, 'superuser/auth/register.html', ctx)

        pending = {
            'founder_title': founder_title,
            'first_name': '',
            'last_name': '',
            'username': username,
            'email': email,
            'masked_email': mask_email(email),
            'otp_id': otp_rec.pk,
            'key_verified': key_verified,
        }
        request.session[session_key] = pending
        messages.success(request, f"A 6-digit verification OTP has been sent to {pending['masked_email']}.")
        return render(request, 'superuser/auth/register.html', {
            'has_superuser': has_superuser,
            'require_key': has_superuser and not is_existing_superuser,
            'registration_open': registration_open,
            'pending': pending,
            'post': pending,
        })

    return render(request, 'superuser/auth/register.html', {
        'has_superuser': has_superuser,
        'require_key': has_superuser and not is_existing_superuser,
        'registration_open': registration_open,
        'pending': pending,
        'post': pending or {},
    })


@never_cache
def staff_login(request):
    """Separate passwordless Email-OTP login page exclusively for Company Staff members."""
    if _is_superuser_or_staff(request.user) and not request.user.is_superuser:
        return redirect('superuser:dashboard')

    session_key = 'staff_login_pending'
    pending = request.session.get(session_key)

    if request.method == 'POST':
        action = request.POST.get('action')
        if not action:
            action = 'verify_otp' if request.POST.get('otp_code') and pending else 'send_otp'
        client_ip = get_client_ip(request)
        saved_next = request.POST.get('next', '')

        if action == 'reset':
            request.session.pop(session_key, None)
            return redirect('superuser:staff_login')

        if action == 'resend_otp' and pending:
            staff = StaffMember.objects.select_related('user').filter(pk=pending.get('staff_id')).first()
            if not staff or not staff.user.is_active or staff.status != StaffMember.STATUS_ACTIVE or not staff.can_access_portal:
                request.session.pop(session_key, None)
                messages.error(request, 'Staff access is unavailable. Please start again or contact Superuser.')
                return redirect('superuser:staff_login')

            wait = seconds_until_resend(
                scope=OTPVerification.SCOPE_STAFF,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=staff.user.email,
            )
            if wait > 0:
                messages.warning(request, f'Please wait {wait} seconds before requesting another OTP.')
                return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

            ok_rl, err_rl = check_otp_send_rate_limit(
                scope=OTPVerification.SCOPE_STAFF,
                identifier=staff.user.email,
                ip_address=client_ip,
            )
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

            otp_rec, _ = issue_otp(
                scope=OTPVerification.SCOPE_STAFF,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=staff.user.email,
                recipient_email=staff.user.email,
                user=staff.user,
                context_label='Company Staff Portal',
            )
            if otp_rec is None:
                messages.error(
                    request,
                    'Unable to send OTP email right now. Please check email/SMTP settings or try again shortly.',
                )
                return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

            pending['otp_id'] = otp_rec.pk
            request.session[session_key] = pending
            messages.success(request, f"A fresh OTP has been sent to {pending['masked_email']}.")
            return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

        if action == 'verify_otp':
            if not pending:
                messages.error(request, 'Please enter your Employee ID to request an OTP first.')
                return redirect('superuser:staff_login')

            ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
            if not ok_rl:
                messages.error(request, err_rl)
                return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

            otp_code = request.POST.get('otp_code', '').strip()
            remember_me = request.POST.get('remember_me')
            staff = StaffMember.objects.select_related('user').filter(pk=pending.get('staff_id')).first()
            if not staff:
                request.session.pop(session_key, None)
                messages.error(request, 'Staff profile not found.')
                return redirect('superuser:staff_login')

            if not staff.user.is_active or staff.status != StaffMember.STATUS_ACTIVE or not staff.can_access_portal:
                request.session.pop(session_key, None)
                messages.error(request, 'Portal access has been disabled for your account. Please contact the Superuser.')
                return redirect('superuser:staff_login')

            ok, _, err = verify_otp(
                scope=OTPVerification.SCOPE_STAFF,
                purpose=OTPVerification.PURPOSE_LOGIN,
                identifier=pending['identifier'],
                code=otp_code,
                otp_id=pending.get('otp_id'),
                expected_user=staff.user,
            )
            if not ok:
                messages.error(request, err)
                return render(request, 'superuser/auth/staff_login.html', {'pending': pending, 'next': saved_next})

            request.session.pop(session_key, None)
            login(request, staff.user, backend='django.contrib.auth.backends.ModelBackend')
            request.session.set_expiry(86400 * 3 if remember_me else 0)
            try:
                from core.email_service import send_login_confirmation_email
                send_login_confirmation_email(
                    staff.user.email,
                    username=staff.employee_id,
                    display_name=staff.full_name,
                    account_label='Company Staff Portal',
                    id_label='Employee ID',
                    ip_address=client_ip,
                )
            except Exception:
                pass
            messages.success(request, f'Welcome back, {staff.full_name}.')
            next_url = _safe_superuser_next(request.GET.get('next') or saved_next)
            return redirect(next_url or 'superuser:dashboard')

        # Step 1: Resolve strictly by Employee ID (Email ID and User ID are not accepted)
        identifier = request.POST.get('identifier', '').strip()
        if not identifier:
            messages.error(request, 'Please enter your Employee ID.')
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        if '@' in identifier:
            messages.error(
                request,
                'Email login is disabled for Company Staff. Please sign in with your Employee ID.',
            )
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        ok_rl, err_rl = check_otp_send_rate_limit(
            scope=OTPVerification.SCOPE_STAFF,
            identifier=identifier,
            ip_address=client_ip,
        )
        if not ok_rl:
            messages.error(request, err_rl)
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        staff = resolve_staff_account(identifier)
        if (
            staff is None
            or not staff.user.is_active
            or staff.status != StaffMember.STATUS_ACTIVE
            or not staff.can_access_portal
        ):
            messages.error(
                request,
                'Unable to issue login OTP for that Employee ID. Verify your ID or contact the Superuser if portal access is disabled.',
            )
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        if not staff.user.email:
            messages.error(request, 'No email address is registered for this staff account to receive OTP.')
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        otp_rec, _ = issue_otp(
            scope=OTPVerification.SCOPE_STAFF,
            purpose=OTPVerification.PURPOSE_LOGIN,
            identifier=staff.user.email,
            recipient_email=staff.user.email,
            user=staff.user,
            context_label='Company Staff Portal',
        )
        if otp_rec is None:
            messages.error(
                request,
                'Unable to send OTP email right now. Please check email/SMTP settings or try again shortly.',
            )
            return render(request, 'superuser/auth/staff_login.html', {'next': saved_next})

        pending = {
            'staff_id': staff.pk,
            'identifier': staff.user.email.lower(),
            'display_identifier': identifier,
            'masked_email': mask_email(staff.user.email),
            'otp_id': otp_rec.pk,
        }
        request.session[session_key] = pending
        messages.success(request, f"A 6-digit login OTP has been sent to {pending['masked_email']}.")
        return render(request, 'superuser/auth/staff_login.html', {
            'pending': pending,
            'next': saved_next,
        })

    return render(request, 'superuser/auth/staff_login.html', {
        'pending': pending,
        'next': request.GET.get('next', ''),
    })


@require_POST
@never_cache
def superuser_logout(request):
    """Log out superuser or company staff and return to the public home page."""
    logout(request)
    messages.success(request, 'Logged out successfully.')
    response = redirect('/?signed_out=1')
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


# ─────────────────────────────────────────────
#  Staff helper utilities (used by dashboard + staff views)
# ─────────────────────────────────────────────

def _get_requesting_staff(request):
    """Return StaffMember for request.user, or None (means superuser with full access)."""
    if request.user.is_superuser:
        return None
    try:
        return request.user.staff_profile
    except Exception:
        return None


def _assert_can_manage_staff(request, target_level=None):
    """
    Raise PermissionError if current user cannot manage staff.
    Superuser always can. Staff must have can_manage_staff and can only add/edit staff at strictly lower level.
    """
    staff = _get_requesting_staff(request)
    if staff is None:
        return  # superuser — full access
    if not staff.has_perm_flag('can_manage_staff'):
        raise PermissionError("Your account does not have staff management permissions.")
    if target_level is not None and not staff.can_add_staff_at_level(target_level):
        raise PermissionError(
            f"You can only manage staff at a level higher than yours ({staff.hierarchy_level})."
        )


# ─────────────────────────────────────────────
#  Dashboard
# ─────────────────────────────────────────────

@superuser_view
@staff_permission_required('can_view_enquiries')
def enquiries(request):
    queryset = ContactMessage.objects.all()

    if request.method == 'POST':
        try:
            enquiry_id = int(request.POST.get('enquiry_id', ''))
        except (TypeError, ValueError):
            messages.error(request, 'That enquiry could not be found.')
            return redirect('superuser:enquiries')
        enquiry = get_object_or_404(ContactMessage, pk=enquiry_id)
        action = request.POST.get('action')
        if action == 'mark_read':
            enquiry.is_read = True
        elif action == 'mark_unread':
            enquiry.is_read = False
        else:
            messages.error(request, 'That enquiry action is not valid.')
            return redirect('superuser:enquiries')
        enquiry.save(update_fields=['is_read'])
        messages.success(request, 'Enquiry status updated.')
        return redirect('superuser:enquiries')

    search = request.GET.get('q', '').strip()
    status = request.GET.get('status', 'all')
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search) | Q(email__icontains=search) |
            Q(phone__icontains=search) | Q(organization__icontains=search) |
            Q(subject__icontains=search) | Q(message__icontains=search)
        )
    if status == 'unread':
        queryset = queryset.filter(is_read=False)
    elif status == 'read':
        queryset = queryset.filter(is_read=True)
    elif status != 'all':
        status = 'all'

    page = Paginator(queryset, 20).get_page(request.GET.get('page'))
    return render(request, 'superuser/enquiries.html', {
        'enquiries': page,
        'search': search,
        'status': status,
        'unread_count': ContactMessage.objects.filter(is_read=False).count(),
        'total_count': ContactMessage.objects.count(),
    })


@superuser_view
def dashboard(request):
    Library     = _get_library_model()
    AccSub      = _get_acc_subscription_model()
    BookCopy    = _get_book_copy_model()
    Member      = _get_member_model()
    now         = timezone.now()

    # ── Determine who is viewing ──────────────────────────────
    requesting_staff = _get_requesting_staff(request)
    is_su = request.user.is_superuser
    can_libs = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_libraries'))
    can_subs = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_subscriptions'))
    can_bill = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_billing'))
    can_reports = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_reports'))
    can_manage_staff = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_manage_staff'))
    can_view_tasks = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_tasks'))
    can_enquiries = is_su or (requesting_staff and requesting_staff.has_perm_flag('can_view_enquiries'))

    # ── Personal task stats (for any staff member) ────────────
    my_task_stats   = None
    my_recent_tasks = None
    if requesting_staff and can_view_tasks:
        my_qs = StaffTask.objects.filter(assigned_to=requesting_staff)
        my_task_stats = {
            'todo':        my_qs.filter(status=StaffTask.STATUS_TODO).count(),
            'in_progress': my_qs.filter(status=StaffTask.STATUS_IN_PROGRESS).count(),
            'done':        my_qs.filter(status=StaffTask.STATUS_DONE).count(),
            'overdue':     sum(1 for t in my_qs if t.is_overdue),
        }
        my_recent_tasks = my_qs.select_related('assigned_by').order_by('-created_at')[:5]

    # ── Manager KPIs (staff who can add/manage other staff) ───
    managed_staff_count = None
    managed_task_stats  = None
    if requesting_staff and can_manage_staff:
        managed_qs = StaffMember.objects.filter(
            primary_role__level__gt=requesting_staff.hierarchy_level
        )
        managed_staff_count = managed_qs.count()
        mgd_tasks = StaffTask.objects.filter(
            assigned_to__primary_role__level__gt=requesting_staff.hierarchy_level
        )
        managed_task_stats = {
            'todo':        mgd_tasks.filter(status=StaffTask.STATUS_TODO).count(),
            'in_progress': mgd_tasks.filter(status=StaffTask.STATUS_IN_PROGRESS).count(),
            'done':        mgd_tasks.filter(status=StaffTask.STATUS_DONE).count(),
            'overdue':     sum(1 for t in mgd_tasks if t.is_overdue),
        }

    # ── Permission-scoped platform KPIs ───────────────────────
    total_libraries = active_libraries = inactive_libraries = pending_setup_libraries = None
    active_subs = trial_subs = expired_subs = None
    total_books = total_members = mrr = platform_revenue = None
    paid_tx_count = failed_tx_count = unpaid_invoices_count = unread_enquiries_count = None
    plan_dist = expiring_soon = recent_libraries = recent_transactions = recent_activities = None
    has_revenue_data = False
    revenue_labels_json = '[]'
    revenue_values_json = '[]'
    has_growth_data = False
    growth_labels_json = '[]'
    growth_values_json = '[]'

    if can_enquiries:
        unread_enquiries_count = ContactMessage.objects.filter(is_read=False).count()

    if can_libs:
        total_libraries         = Library.objects.count()
        active_libraries        = Library.objects.filter(user__is_active=True).count()
        inactive_libraries      = Library.objects.filter(user__is_active=False).count()
        pending_setup_libraries = Library.objects.filter(rules__is_setup_complete=False).count()
        _books                  = BookCopy.objects.count() if BookCopy else 0
        _members                = Member.objects.count() if Member else 0
        total_books             = f'{_books:,}'
        total_members           = f'{_members:,}'
        recent_libraries = (
            Library.objects.select_related('subscription')
            .annotate(member_count=Count('user__members', distinct=True))
            .order_by('-created_at')[:5]
        )

        growth_labels = []
        growth_values = []
        ref_date = now.date()
        for offset in range(11, -1, -1):
            m = ref_date.month - offset
            y = ref_date.year
            while m <= 0:
                m += 12
                y -= 1
            cnt = Library.objects.filter(created_at__year=y, created_at__month=m).count()
            if cnt > 0:
                has_growth_data = True
            growth_labels.append(f'{month_abbr[m]} {y}')
            growth_values.append(cnt)
        growth_labels_json = json.dumps(growth_labels)
        growth_values_json = json.dumps(growth_values)

    plan_labels_json = '[]'
    plan_values_json = '[]'
    if can_subs:
        active_subs     = AccSub.objects.filter(is_active=True).count()
        expired_subs    = AccSub.objects.filter(is_active=False).count()
        trial_subs      = PlanSubscription.objects.filter(
            status=PlanSubscription.STATUS_TRIAL,
            expiry_date__gte=now.date(),
        ).count()
        plan_dist = list(
            AccSub.objects.filter(is_active=True)
            .values('plan').annotate(count=Count('id')).order_by('-count')
        )
        plan_labels_json = json.dumps([str(p['plan']).replace('_', ' ').title() for p in plan_dist])
        plan_values_json = json.dumps([int(p['count']) for p in plan_dist])
        expiring_soon = (
            AccSub.objects.filter(
                is_active=True,
                expiry_date__range=[now.date(), now.date() + timezone.timedelta(days=7)]
            ).select_related('library').order_by('expiry_date')[:5]
        )

    if can_bill or can_reports or is_su:
        mrr_val = Decimal('0')
        for plan in Plan.objects.filter(is_active=True, is_draft=False):
            mrr_val += plan.mrr
        mrr = f'{mrr_val:,.2f}'

        total_paid = (
            BillingTransaction.objects
            .filter(status=BillingTransaction.STATUS_PAID)
            .aggregate(t=Sum('amount'))['t'] or Decimal('0')
        )
        total_refunded = (
            BillingTransaction.objects
            .filter(status=BillingTransaction.STATUS_REFUNDED)
            .aggregate(t=Sum('amount'))['t'] or Decimal('0')
        )
        platform_revenue = f'{(total_paid - total_refunded):,.2f}'
        paid_tx_count = BillingTransaction.objects.filter(status=BillingTransaction.STATUS_PAID).count()
        failed_tx_count = BillingTransaction.objects.filter(status=BillingTransaction.STATUS_FAILED).count()
        unpaid_invoices_count = Invoice.objects.filter(
            status__in=[Invoice.STATUS_UNPAID, Invoice.STATUS_OVERDUE]
        ).count()

        # Compute validated last-12-months net revenue from BillingTransaction
        rev_labels = []
        rev_values = []
        ref_date = now.date()
        has_valid_tx = False
        for offset in range(11, -1, -1):
            m = ref_date.month - offset
            y = ref_date.year
            while m <= 0:
                m += 12
                y -= 1
            gross = (
                BillingTransaction.objects
                .filter(created_at__year=y, created_at__month=m, status=BillingTransaction.STATUS_PAID)
                .aggregate(t=Sum('amount'))['t'] or Decimal('0')
            )
            refunds = (
                BillingTransaction.objects
                .filter(created_at__year=y, created_at__month=m, status=BillingTransaction.STATUS_REFUNDED)
                .aggregate(t=Sum('amount'))['t'] or Decimal('0')
            )
            if gross > 0 or refunds > 0:
                has_valid_tx = True
            rev_labels.append(f'{month_abbr[m]} {y}')
            rev_values.append(float(gross - refunds))

        has_revenue_data = has_valid_tx
        revenue_labels_json = json.dumps(rev_labels)
        revenue_values_json = json.dumps(rev_values)

    if can_bill:
        recent_transactions = (
            BillingTransaction.objects.select_related('library').order_by('-created_at')[:5]
        )

    if is_su:
        recent_activities = (
            ActivityLog.objects.select_related('user', 'library').order_by('-created_at')[:6]
        )

    context = {
        'requesting_staff':        requesting_staff,
        # superuser & permission-scoped platform metrics
        'total_libraries':         total_libraries,
        'active_libraries':        active_libraries,
        'inactive_libraries':      inactive_libraries,
        'pending_setup_libraries': pending_setup_libraries,
        'active_subs':             active_subs,
        'trial_subs':              trial_subs,
        'expired_subs':            expired_subs,
        'total_books':             total_books,
        'total_members':           total_members,
        'mrr':                     mrr,
        'platform_revenue':        platform_revenue,
        'paid_tx_count':           paid_tx_count,
        'failed_tx_count':         failed_tx_count,
        'unpaid_invoices_count':   unpaid_invoices_count,
        'unread_enquiries_count':  unread_enquiries_count,
        'has_revenue_data':        has_revenue_data,
        'revenue_labels_json':     revenue_labels_json,
        'revenue_values_json':     revenue_values_json,
        'has_growth_data':         has_growth_data,
        'growth_labels_json':      growth_labels_json,
        'growth_values_json':      growth_values_json,
        'plan_dist':               plan_dist,
        'plan_labels_json':        plan_labels_json,
        'plan_values_json':        plan_values_json,
        'expiring_soon':           expiring_soon,
        'recent_libraries':        recent_libraries,
        'recent_transactions':     recent_transactions,
        'recent_activities':       recent_activities,
        # personal tasks
        'my_task_stats':       my_task_stats,
        'my_recent_tasks':     my_recent_tasks,
        # manager
        'managed_staff_count': managed_staff_count,
        'managed_task_stats':  managed_task_stats,
    }
    return render(request, 'superuser/dashboard/dashboard.html', context)


@superuser_view
def notifications_feed(request):
    """Return current platform alerts for the company-admin notification menu."""
    today = timezone.localdate()
    week_ago = timezone.now() - timezone.timedelta(days=7)
    staff = _get_requesting_staff(request)
    is_su = request.user.is_superuser
    can_libraries = is_su or (staff and staff.has_perm_flag('can_view_libraries'))
    can_subscriptions = is_su or (staff and staff.has_perm_flag('can_view_subscriptions'))
    can_billing = is_su or (staff and staff.has_perm_flag('can_view_billing'))
    items = []

    if can_libraries:
        for library in _get_library_model().objects.filter(created_at__gte=week_ago).order_by('-created_at')[:5]:
            items.append({
                'title': 'New library registered',
                'detail': library.library_name,
                'url': reverse('superuser:library_detail', args=[library.pk]),
                'timestamp': library.created_at.isoformat(),
            })

    if can_subscriptions:
        Subscription = _get_acc_subscription_model()
        for subscription in Subscription.objects.filter(
            is_active=True,
            expiry_date__gte=today,
            expiry_date__lte=today + timezone.timedelta(days=7),
        ).select_related('library').order_by('expiry_date')[:5]:
            items.append({
                'title': 'Subscription expiring soon',
                'detail': f'{subscription.library.library_name} · {subscription.expiry_date:%d %b %Y}',
                'url': reverse('superuser:subscription_detail', args=[subscription.pk]),
                'timestamp': subscription.expiry_date.isoformat(),
            })

    if can_billing or (staff and staff.has_perm_flag('can_manage_plans')) or is_su:
        for log_entry in ActivityLog.objects.filter(
            model_name='Plan',
            action__in=('plan_created', 'plan_updated'),
            created_at__gte=week_ago,
        ).order_by('-created_at')[:5]:
            items.append({
                'title': 'Subscription plan created' if log_entry.action == 'plan_created' else 'Subscription plan updated',
                'detail': log_entry.notes or f'Plan #{log_entry.object_id}',
                'url': reverse('superuser:plans_list'),
                'timestamp': log_entry.created_at.isoformat(),
            })

    if can_billing:
        for payment in BillingTransaction.objects.filter(
            status=BillingTransaction.STATUS_FAILED,
            created_at__gte=week_ago,
        ).select_related('library').order_by('-created_at')[:5]:
            items.append({
                'title': 'Payment failed',
                'detail': f'{payment.library_name or payment.library.library_name} · {payment.reference}',
                'url': reverse('superuser:transaction_detail', args=[payment.pk]),
                'timestamp': payment.created_at.isoformat(),
            })

    if is_su:
        try:
            from core.models import SystemErrorLog
            for err in SystemErrorLog.objects.filter(
                severity=SystemErrorLog.SEVERITY_CRITICAL,
                status__in=(SystemErrorLog.STATUS_NEW, SystemErrorLog.STATUS_INVESTIGATING),
            ).order_by('-created_at')[:5]:
                items.append({
                    'title': f'Critical error ({err.status_code})',
                    'detail': f'{err.error_id} · {err.error_type}',
                    'url': reverse('superuser:error_monitoring_detail', args=[err.pk]),
                    'timestamp': err.created_at.isoformat(),
                })
        except Exception:
            pass

    if can_libraries or can_billing:
        try:
            from finance.models import ExpenseDeletionRequest
            for del_req in ExpenseDeletionRequest.objects.filter(
                status=ExpenseDeletionRequest.STATUS_PENDING,
            ).select_related('library').order_by('-created_at')[:5]:
                items.append({
                    'title': 'Expense deletion request',
                    'detail': f'{del_req.library.library_name} · ₹{del_req.expense_amount}',
                    'url': reverse('superuser:expense_deletion_requests'),
                    'timestamp': del_req.created_at.isoformat(),
                })
        except Exception:
            pass

    items.sort(key=lambda item: item['timestamp'], reverse=True)
    items = items[:10]
    return JsonResponse({'items': items, 'count': len(items)})


@superuser_view
@staff_permission_required('can_view_libraries')
def expense_deletion_requests(request):
    """Company queue to review written reasons and approve/reject Expense deletions."""
    from finance.models import ExpenseDeletionRequest

    status_filter = (request.GET.get('status') or 'pending').strip()
    search = (request.GET.get('q') or '').strip()

    qs = ExpenseDeletionRequest.objects.select_related('library', 'expense')
    if status_filter in (
        ExpenseDeletionRequest.STATUS_PENDING,
        ExpenseDeletionRequest.STATUS_APPROVED,
        ExpenseDeletionRequest.STATUS_REJECTED,
    ):
        qs = qs.filter(status=status_filter)
    else:
        status_filter = 'all'

    if search:
        qs = qs.filter(
            Q(library__library_name__icontains=search)
            | Q(library__library_code__icontains=search)
            | Q(expense_description__icontains=search)
            | Q(reason__icontains=search)
            | Q(requested_by__icontains=search)
        )

    counts = {
        'total': ExpenseDeletionRequest.objects.count(),
        'pending': ExpenseDeletionRequest.objects.filter(status=ExpenseDeletionRequest.STATUS_PENDING).count(),
        'approved': ExpenseDeletionRequest.objects.filter(status=ExpenseDeletionRequest.STATUS_APPROVED).count(),
        'rejected': ExpenseDeletionRequest.objects.filter(status=ExpenseDeletionRequest.STATUS_REJECTED).count(),
    }

    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'superuser/libraries/expense_deletions.html', {
        'requests_page': page,
        'status_filter': status_filter,
        'search': search,
        'counts': counts,
    })


@superuser_view
@staff_permission_required('can_manage_libraries')
@require_POST
def expense_deletion_action(request, pk):
    """Company action to approve (permanently delete expense) or reject a deletion request."""
    from finance.models import ExpenseDeletionRequest

    del_req = get_object_or_404(
        ExpenseDeletionRequest.objects.select_related('library', 'expense'),
        pk=pk,
    )
    action = (request.POST.get('action') or '').strip()
    remarks = (request.POST.get('company_remarks') or '').strip()
    reviewer_name = request.user.get_full_name() or request.user.username

    if del_req.status != ExpenseDeletionRequest.STATUS_PENDING:
        messages.info(request, 'This expense deletion request has already been processed.')
        return redirect('superuser:expense_deletion_requests')

    if action == 'approve':
        with dj_tx.atomic():
            if del_req.expense is not None:
                del_req.expense.delete()
            del_req.expense = None
            del_req.status = ExpenseDeletionRequest.STATUS_APPROVED
            del_req.company_remarks = remarks or 'Approved by Company after written review.'
            del_req.reviewed_by = reviewer_name[:150]
            del_req.reviewed_at = timezone.now()
            del_req.save()
            ActivityLog.objects.create(
                model_name='ExpenseDeletionRequest',
                object_id=del_req.pk,
                action='expense_deletion_approved',
                user=request.user,
                library=del_req.library,
                notes=f"Deleted expense '{del_req.expense_description}' (₹{del_req.expense_amount}). Reason: {del_req.reason}",
            )
        try:
            from core.email_service import send_admin_activity_notification_email
            send_admin_activity_notification_email(
                del_req.library,
                subject=f"Expense Deletion Approved — {del_req.expense_description}",
                message=(
                    f"Your written request to delete the expense '{del_req.expense_description}' "
                    f"(₹{del_req.expense_amount} on {del_req.expense_date}) has been approved by the Company "
                    f"and the expense record has been deleted. Remarks: {del_req.company_remarks}"
                ),
            )
        except Exception:
            pass
        messages.success(
            request,
            f"Approved deletion of '{del_req.expense_description}' (₹{del_req.expense_amount}) for {del_req.library.library_name}.",
        )
    elif action == 'reject':
        del_req.status = ExpenseDeletionRequest.STATUS_REJECTED
        del_req.company_remarks = remarks or 'Rejected by Company.'
        del_req.reviewed_by = reviewer_name[:150]
        del_req.reviewed_at = timezone.now()
        del_req.save()
        ActivityLog.objects.create(
            model_name='ExpenseDeletionRequest',
            object_id=del_req.pk,
            action='expense_deletion_rejected',
            user=request.user,
            library=del_req.library,
            notes=f"Rejected deletion of '{del_req.expense_description}' (₹{del_req.expense_amount}). Remarks: {del_req.company_remarks}",
        )
        try:
            from core.email_service import send_admin_activity_notification_email
            send_admin_activity_notification_email(
                del_req.library,
                subject=f"Expense Deletion Rejected — {del_req.expense_description}",
                message=(
                    f"Your request to delete the expense '{del_req.expense_description}' "
                    f"(₹{del_req.expense_amount}) was rejected by the Company. Remarks: {del_req.company_remarks}"
                ),
            )
        except Exception:
            pass
        messages.info(request, f"Rejected deletion request for '{del_req.expense_description}'. Expense retained.")
    else:
        messages.error(request, 'Invalid action.')

    return redirect('superuser:expense_deletion_requests')



# ─────────────────────────────────────────────
#  Libraries
# ─────────────────────────────────────────────

@staff_permission_required('can_view_libraries', 'can_manage_libraries')
def libraries_list(request):
    Library = _get_library_model()
    AccSub  = _get_acc_subscription_model()

    qs   = (
        Library.objects.select_related('subscription', 'user')
        .annotate(member_count=Count('user__members', distinct=True))
        .order_by('-created_at')
    )
    form = LibraryFilterForm(request.GET)

    if form.is_valid():
        cd = form.cleaned_data
        if cd.get('plan'):
            qs = qs.filter(subscription__plan=cd['plan'])
        if cd.get('status'):
            # accounts.Library has no status field; we derive it from subscription
            if cd['status'] == 'active':
                qs = qs.filter(subscription__is_active=True)
            elif cd['status'] == 'expired':
                qs = qs.filter(subscription__is_active=False)
        if cd.get('q'):
            q = cd['q']
            qs = qs.filter(
                Q(library_name__icontains=q) |
                Q(institute_email__icontains=q) |
                Q(library_code__icontains=q)
            )

    paginator = Paginator(qs, 25)
    page      = paginator.get_page(request.GET.get('page', 1))

    return render(request, 'superuser/libraries/libraries_list.html', {
        'libraries': page,
        'form':      form,
        'plans':     Plan.objects.filter(is_active=True, is_draft=False),
    })


@staff_permission_required('can_view_libraries', 'can_manage_libraries')
def library_detail(request, pk):
    Library  = _get_library_model()
    BookCopy = _get_book_copy_model()
    Member   = _get_member_model()

    library = get_object_or_404(
        Library.objects.select_related(
            'user', 'subscription', 'rules', 'member_settings',
            'security', 'notifications', 'appearance'
        ),
        pk=pk
    )

    # Usage stats
    book_count   = BookCopy.objects.filter(book__owner=library.user).count() if BookCopy else 0
    member_count = library.user.members.count() if Member else 0

    # Activity logs for this library
    activity_logs = (
        ActivityLog.objects
        .filter(library=library)
        .order_by('-created_at')[:15]
    )

    # Recent billing transactions
    recent_billing = (
        BillingTransaction.objects
        .filter(library=library)
        .order_by('-created_at')[:5]
    )

    custom_overrides = list(
        LibraryFeatureOverride.objects.filter(library=library)
        .exclude(mode=LibraryFeatureOverride.MODE_INHERIT)
        .select_related('feature')
    )

    context = {
        'library':         library,
        'book_count':      book_count,
        'member_count':    member_count,
        'activity_logs':   activity_logs,
        'recent_billing':  recent_billing,
        'custom_overrides': custom_overrides,
        'override_count':  len(custom_overrides),
    }
    return render(request, 'superuser/libraries/library_detail.html', context)


@staff_permission_required('can_manage_libraries')
def library_suspend(request, pk):
    Library = _get_library_model()
    library = get_object_or_404(Library, pk=pk)
    form    = LibrarySuspendForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        reason = form.cleaned_data.get('reason', '')
        # Deactivate both accounts.Subscription and subscriptions.Subscription
        try:
            sub = library.subscription
            sub.is_active = False
            sub.save(update_fields=['is_active'])
        except Exception:
            pass
        try:
            s_sub = library.subscription_detail
            s_sub.status = s_sub.STATUS_CANCELLED
            s_sub.save(update_fields=['status', 'updated_at'])
        except Exception:
            pass

        ActivityLog.log(
            action='suspended',
            library=library,
            user=request.user,
            notes=reason or 'Library suspended by superuser',
        )
        messages.warning(
            request,
            f'Library "{library.library_name}" ({library.library_code}) has been suspended.'
        )
        return redirect('superuser:library_detail', pk=pk)

    return render(request, 'superuser/libraries/library_suspend.html',
                  {'library': library, 'form': form})


@staff_permission_required('can_manage_libraries')
def library_activate(request, pk):
    Library = _get_library_model()
    library = get_object_or_404(Library, pk=pk)

    if request.method == 'POST':
        try:
            sub = library.subscription
            sub.is_active = True
            # Extend expiry by 30 days from today if already expired
            if sub.expiry_date < timezone.now().date():
                sub.expiry_date = timezone.now().date() + timezone.timedelta(days=30)
            sub.save(update_fields=['is_active', 'expiry_date'])
        except Exception:
            pass
        try:
            s_sub = library.subscription_detail
            s_sub.status = s_sub.STATUS_ACTIVE
            if s_sub.expiry_date < timezone.now().date():
                s_sub.expiry_date = timezone.now().date() + timezone.timedelta(days=30)
            s_sub.save(update_fields=['status', 'expiry_date', 'updated_at'])
        except Exception:
            pass

        ActivityLog.log(
            action='activated',
            library=library,
            user=request.user,
            notes='Library reactivated by superuser',
        )
        messages.success(
            request,
            f'Library "{library.library_name}" has been activated.'
        )
        return redirect('superuser:library_detail', pk=pk)

    return render(request, 'superuser/libraries/library_activate.html', {'library': library})


# ─────────────────────────────────────────────
#  Subscriptions  (accounts.Subscription rows)
# ─────────────────────────────────────────────

@staff_permission_required('can_view_subscriptions', 'can_manage_subscriptions')
def subscriptions_list(request):
    AccSub = _get_acc_subscription_model()

    qs = (
        AccSub.objects
        .select_related('library', 'library__user')
        .order_by('-start_date')
    )
    form = SubscriptionFilterForm(request.GET)

    if form.is_valid():
        cd = form.cleaned_data
        if cd.get('plan'):
            qs = qs.filter(plan=cd['plan'])
        if cd.get('status') == 'active':
            qs = qs.filter(is_active=True)
        elif cd.get('status') == 'expired':
            qs = qs.filter(is_active=False)
        if cd.get('q'):
            q = cd['q']
            qs = qs.filter(
                Q(library__library_name__icontains=q) |
                Q(library__library_code__icontains=q) |
                Q(library__institute_email__icontains=q)
            )

    paginator = Paginator(qs, 25)
    page      = paginator.get_page(request.GET.get('page', 1))

    context = {
        'subscriptions': page,
        'form':          form,
        'plans':         Plan.objects.filter(is_active=True, is_draft=False),
        'today':         timezone.now().date(),
    }
    return render(request, 'superuser/subscriptions/subscriptions_list.html', context)


@staff_permission_required('can_view_subscriptions', 'can_manage_subscriptions')
def subscription_detail(request, pk):
    AccSub  = _get_acc_subscription_model()
    sub     = get_object_or_404(
        AccSub.objects.select_related('library', 'library__user'),
        pk=pk
    )
    invoices      = Invoice.objects.filter(accounts_subscription=sub).order_by('-issued_date')[:10]
    billing_tx    = BillingTransaction.objects.filter(accounts_subscription=sub).order_by('-created_at')[:10]
    activity_logs = ActivityLog.objects.filter(accounts_subscription=sub).order_by('-created_at')[:10]
    plan_def      = Plan.objects.filter(slug=sub.plan).first()

    context = {
        'subscription':  sub,
        'plan_def':      plan_def,
        'invoices':      invoices,
        'transactions':  billing_tx,
        'activity_logs': activity_logs,
    }
    return render(request, 'superuser/subscriptions/subscription_detail.html', context)


@staff_permission_required('can_manage_subscriptions')
def activate_subscription(request, pk):
    AccSub = _get_acc_subscription_model()
    sub    = get_object_or_404(AccSub.objects.select_related('library'), pk=pk)

    if request.method == 'POST':
        sub.is_active = True
        if sub.expiry_date < timezone.now().date():
            sub.expiry_date = timezone.now().date() + timezone.timedelta(days=30)
        sub.save(update_fields=['is_active', 'expiry_date'])
        try:
            s_sub = sub.library.subscription_detail
            s_sub.status = s_sub.STATUS_ACTIVE
            s_sub.expiry_date = sub.expiry_date
            s_sub.save(update_fields=['status', 'expiry_date', 'updated_at'])
        except Exception:
            pass

        ActivityLog.log(
            action='subscription_activated',
            subscription=sub,
            library=sub.library,
            user=request.user,
            notes=f'Subscription #{pk} activated by superuser',
        )
        messages.success(
            request,
            f'Subscription for "{sub.library.library_name}" has been activated.'
        )
        return redirect('superuser:subscription_detail', pk=pk)

    return render(request, 'superuser/subscriptions/activate_subscription.html', {'subscription': sub})


@staff_permission_required('can_manage_subscriptions')
def suspend_subscription(request, pk):
    AccSub = _get_acc_subscription_model()
    sub    = get_object_or_404(AccSub.objects.select_related('library'), pk=pk)
    form   = LibrarySuspendForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        reason = form.cleaned_data.get('reason', '')
        sub.is_active = False
        sub.save(update_fields=['is_active'])
        try:
            s_sub = sub.library.subscription_detail
            s_sub.status = s_sub.STATUS_CANCELLED
            s_sub.save(update_fields=['status', 'updated_at'])
        except Exception:
            pass

        ActivityLog.log(
            action='subscription_suspended',
            subscription=sub,
            library=sub.library,
            user=request.user,
            notes=reason or 'Suspended by superuser',
        )
        messages.warning(
            request,
            f'Subscription for "{sub.library.library_name}" has been suspended.'
        )
        return redirect('superuser:subscription_detail', pk=pk)

    return render(request, 'superuser/subscriptions/suspend_subscription.html',
                  {'subscription': sub, 'form': form})


@staff_permission_required('can_manage_subscriptions')
def cancel_subscription(request, pk):
    """Cancel = deactivate + set expiry to today."""
    AccSub = _get_acc_subscription_model()
    sub    = get_object_or_404(AccSub.objects.select_related('library'), pk=pk)

    if request.method == 'POST':
        reason = request.POST.get('reason', '')
        notes  = request.POST.get('notes', '')
        sub.is_active   = False
        sub.expiry_date = timezone.now().date()
        sub.save(update_fields=['is_active', 'expiry_date'])
        try:
            s_sub = sub.library.subscription_detail
            s_sub.status = s_sub.STATUS_CANCELLED
            s_sub.expiry_date = sub.expiry_date
            s_sub.save(update_fields=['status', 'expiry_date', 'updated_at'])
        except Exception:
            pass

        ActivityLog.log(
            action='subscription_cancelled',
            subscription=sub,
            library=sub.library,
            user=request.user,
            notes=f'{reason} — {notes}'.strip(' —'),
        )
        messages.error(
            request,
            f'Subscription for "{sub.library.library_name}" has been cancelled.'
        )
        return redirect('superuser:subscription_detail', pk=pk)

    return render(request, 'superuser/subscriptions/cancel_subscription.html', {'subscription': sub})


# ─────────────────────────────────────────────
#  Plans
# ─────────────────────────────────────────────

@staff_permission_required('can_manage_plans')
def plans_list(request):
    plans = Plan.objects.order_by('price')
    for plan in plans:
        plan.live_count = plan.active_subscription_count
        plan.live_mrr   = plan.mrr
    return render(request, 'superuser/subscriptions/plans_list.html', {'plans': plans})


def _plan_builder_context(form, plan=None):
    plan_features = Feature.objects.filter(
        is_active=True,
        feature_type__in=(Feature.TYPE_BOOLEAN, Feature.TYPE_CONFIGURABLE),
        implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
    ).exclude(key='staff_limit').exclude(common_configuration__is_enabled=True)
    groups = FeatureGroup.objects.filter(is_active=True).prefetch_related(
        Prefetch('features', queryset=plan_features.order_by('sort_order', 'name'))
    )
    selected = form['selected_features'].value() or []
    selected_features = plan_features.filter(pk__in=selected)
    common_features = CommonFeature.objects.filter(
        is_enabled=True,
        feature__is_active=True,
        feature__implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
    ).select_related('feature', 'feature__group')
    common_ids = set(common_features.values_list('feature_id', flat=True))
    effective_ids = {int(value) for value in selected if str(value).isdigit()} | common_ids
    return {
        'feature_groups': groups,
        'selected_feature_ids': {str(value) for value in selected},
        'selected_features': selected_features,
        'catalog_features': plan_features.count(),
        'common_features': common_features,
        'common_feature_count': common_features.count(),
        'effective_feature_count': len(effective_ids),
        'plan': plan,
    }


@superuser_only
def plan_create(request):
    form = PlanForm(request.POST or None)
    if request.method == 'POST':
        if form.is_valid():
            plan = form.save()                          # ← removed bogus slug auto-gen
            if plan.is_active and not plan.is_draft and (
                plan.is_free or plan.tier == Plan.TIER_FREE or (plan.price is not None and plan.price == 0)
            ):
                from subscriptions.models import assign_free_plan_to_unsubscribed_libraries
                assign_free_plan_to_unsubscribed_libraries(plan)
            ActivityLog.log(
                action='plan_created',
                model_name='Plan',
                object_id=plan.pk,
                user=request.user,
                notes=f'Plan "{plan.name or "Untitled plan"}" ({"Draft" if plan.is_draft else "Published"}) created at ₹{plan.price if plan.price is not None else "0.00"}/mo',
            )
            if form.plan_action == 'draft':
                messages.success(request, f'Plan draft "{plan.name or "Untitled plan"}" created and saved. Publish it when ready for library signups.')
            elif form.plan_action == 'publish':
                messages.success(request, f'Subscription plan "{plan.name}" created and published! Libraries can now subscribe to this plan.')
            else:
                messages.success(request, f'Plan "{plan.name or "Untitled plan"}" created.')
            return redirect('superuser:plans_list')
        else:
            first_errs = []
            for fname, errs in form.errors.items():
                for err in errs:
                    first_errs.append(err)
            summary = first_errs[0] if first_errs else 'Please fix the highlighted errors before saving the plan.'
            messages.error(request, f'Plan could not be created: {summary}')

    context = _plan_builder_context(form)
    context['form'] = form
    return render(request, 'superuser/subscriptions/plan_create.html', context)


@superuser_only
def plan_edit(request, pk):
    plan = get_object_or_404(Plan, pk=pk)
    form = PlanForm(request.POST or None, instance=plan)

    if request.method == 'POST':
        if form.is_valid():
            plan = form.save()
            if plan.is_active and not plan.is_draft and (
                plan.is_free or plan.tier == Plan.TIER_FREE or (plan.price is not None and plan.price == 0)
            ):
                from subscriptions.models import assign_free_plan_to_unsubscribed_libraries
                assign_free_plan_to_unsubscribed_libraries(plan)
            ActivityLog.log(
                action='plan_updated',
                model_name='Plan',
                object_id=plan.pk,
                user=request.user,
                notes=f'Plan "{plan.name}" updated',
            )
            if form.plan_action == 'draft':
                messages.success(request, f'Draft "{plan.name or "Untitled plan"}" saved.')
            elif form.plan_action == 'publish':
                messages.success(request, f'Plan "{plan.name}" published and now live for libraries.')
            else:
                messages.success(request, f'Plan "{plan.name or "Untitled plan"}" updated.')
            return redirect('superuser:plan_edit', pk=plan.pk)
        else:
            first_errs = [err for errs in form.errors.values() for err in errs]
            summary = first_errs[0] if first_errs else 'Please fix the highlighted errors.'
            messages.error(request, f'Plan changes could not be saved: {summary}')

    context = _plan_builder_context(form, plan)
    context['form'] = form
    return render(request, 'superuser/subscriptions/plan_edit.html', context)


@superuser_only
def plan_delete(request, pk):
    plan = get_object_or_404(Plan, pk=pk)

    if request.method == 'POST':
        subscription_count = plan.subscriptions.count()
        payment_count = plan.subscription_payments.count()
        if subscription_count or payment_count:
            messages.error(
                request,
                f'Cannot delete "{plan.name}" because it is referenced by '
                f'{subscription_count} subscription(s) and {payment_count} payment record(s). '
                'Keep the plan to preserve billing history; deactivate it instead.'
            )
            return redirect('superuser:plan_delete', pk=pk)

        # The delete form confirmation is not rendered; related billing records
        # are checked directly above.
        name = plan.name
        try:
            plan.delete()
        except ProtectedError:
            # A subscription or payment may have been created after the checks above.
            messages.error(
                request,
                f'Cannot delete "{name}" because billing records reference it. '
                'The plan and its history were preserved.'
            )
            return redirect('superuser:plan_delete', pk=pk)
        ActivityLog.log(
            action='plan_deleted',
            model_name='Plan',
            object_id=pk,
            user=request.user,
            notes=f'Plan "{name}" deleted',
        )
        messages.success(request, f'Plan "{name}" deleted.')
        return redirect('superuser:plans_list')

    return render(request, 'superuser/subscriptions/plan_delete.html', {
        'plan': plan,
        'subscription_count': plan.subscriptions.count(),
        'payment_count': plan.subscription_payments.count(),
    })


@superuser_only
def feature_catalog(request):
    groups = FeatureGroup.objects.prefetch_related('features__dependencies', 'features__plan_entitlements').order_by('sort_order', 'name')
    return render(request, 'superuser/subscriptions/feature_catalog.html', {
        'feature_groups': groups,
        'feature_count': Feature.objects.count(),
        'active_feature_count': Feature.objects.filter(is_active=True).count(),
    })


@superuser_only
def feature_catalog_edit(request, pk):
    feature = get_object_or_404(Feature, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        description = request.POST.get('description', '').strip()
        status = request.POST.get('implementation_status', '')
        is_active = request.POST.get('is_active') == 'on'
        status_values = {value for value, label in Feature.STATUS_CHOICES}
        affects_access = is_active != feature.is_active or status != feature.implementation_status
        has_live_entitlements = feature.plan_entitlements.filter(
            is_enabled=True, plan__is_active=True,
            plan__subscriptions__status__in=(PlanSubscription.STATUS_ACTIVE, PlanSubscription.STATUS_TRIAL),
            plan__subscriptions__expiry_date__gte=timezone.localdate(),
        ).exists()
        if not name or not description or status not in status_values:
            messages.error(request, 'Enter a name, description, and valid implementation status.')
        elif affects_access and has_live_entitlements and request.POST.get('confirm_access_impact') != 'on':
            messages.error(request, 'This change affects active subscriptions. Confirm the access impact before saving.')
        else:
            feature.name = name
            feature.description = description
            feature.implementation_status = status
            feature.is_active = is_active
            feature.save(update_fields=['name', 'description', 'implementation_status', 'is_active', 'updated_at'])
            messages.success(request, f'Feature "{feature.name}" updated.')
            return redirect('superuser:feature_catalog')
    return render(request, 'superuser/subscriptions/feature_catalog_edit.html', {'feature': feature})


@superuser_only
def common_features(request):
    available = Feature.objects.filter(
        is_active=True,
        implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
        feature_type=Feature.TYPE_BOOLEAN,
    ).exclude(key='staff_limit').order_by('group__sort_order', 'sort_order', 'name')
    if request.method == 'POST':
        selected_ids = {int(value) for value in request.POST.getlist('common_features') if value.isdigit()}
        selected = list(available.filter(pk__in=selected_ids))
        selected_set = {feature.pk for feature in selected}
        common_ids = set(CommonFeature.objects.filter(
            is_enabled=True,
            feature__is_active=True,
            feature__implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
        ).values_list('feature_id', flat=True))
        provided_ids = selected_set | common_ids
        problems = []
        for feature in selected:
            missing = list(feature.dependencies.exclude(pk__in=provided_ids).values_list('name', flat=True))
            if missing:
                problems.append(f'{feature.name} requires common features: {", ".join(missing)}.')
        graph = {feature.pk: set(feature.dependencies.values_list('pk', flat=True)) for feature in available}
        visiting, visited = set(), set()
        def has_cycle(node):
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            if any(has_cycle(child) for child in graph.get(node, set())):
                return True
            visiting.remove(node)
            visited.add(node)
            return False
        if any(has_cycle(node) for node in selected_set if node not in visited):
            problems.append('The selected feature dependencies contain a circular requirement. Correct the catalog before saving.')
        if problems:
            for problem in problems:
                messages.error(request, problem)
        else:
            from django.db import transaction
            with transaction.atomic():
                CommonFeature.objects.exclude(feature__in=selected).update(is_enabled=False)
                for feature in available:
                    CommonFeature.objects.update_or_create(
                        feature=feature,
                        defaults={'is_enabled': feature.pk in selected_set},
                    )
            messages.success(request, 'Common features updated. They are inherited by all active subscriptions.')
            return redirect('superuser:common_features')
    selected_ids = set(CommonFeature.objects.filter(is_enabled=True).values_list('feature_id', flat=True))
    return render(request, 'superuser/subscriptions/common_features.html', {
        'feature_groups': FeatureGroup.objects.filter(is_active=True).prefetch_related(
            Prefetch('features', queryset=available)
        ),
        'selected_feature_ids': selected_ids,
    })


@superuser_only
def plan_duplicate(request, pk):
    source = get_object_or_404(Plan, pk=pk)
    from django.utils.text import slugify
    base = slugify(f'{source.name or "custom-plan"}-copy') or 'custom-plan-copy'
    slug = base
    suffix = 2
    while Plan.objects.filter(slug=slug).exists():
        slug = f'{base}-{suffix}'
        suffix += 1
    duplicate = Plan.objects.create(
        name=f'{source.name} Copy'[:80] if source.name else '',
        slug=slug,
        tier=source.tier,
        tagline=source.tagline,
        description=source.description,
        price=source.price,
        billing_cycle=source.billing_cycle,
        duration_days=source.duration_days,
        is_free=source.is_free,
        max_members=source.max_members,
        max_books=source.max_books,
        max_book_copies=source.max_book_copies,
        allow_reports=source.allow_reports,
        allow_export=source.allow_export,
        allow_sms=source.allow_sms,
        allow_email_reminders=source.allow_email_reminders,
        allow_api_access=source.allow_api_access,
        allow_custom_branding=source.allow_custom_branding,
        allow_advance_booking=source.allow_advance_booking,
        allow_student_portal=source.allow_student_portal,
        allow_teacher_portal=source.allow_teacher_portal,
        allow_member_portal=source.allow_member_portal,
        priority_support=source.priority_support,
        is_popular=False,
        is_active=False,
        is_draft=True,
        feature_catalog_managed=source.feature_catalog_managed,
        display_order=source.display_order,
        created_by=request.user,
    )
    PlanEntitlement.objects.bulk_create([
        PlanEntitlement(plan=duplicate, feature=entry.feature, is_enabled=entry.is_enabled, value=entry.value)
        for entry in source.feature_entitlements.all()
    ])
    messages.success(request, f'A draft copy of "{source.name or "Untitled plan"}" was created.')
    return redirect('superuser:plan_edit', pk=duplicate.pk)


@superuser_only
def plan_comparison(request):
    plans = list(Plan.objects.filter(is_draft=False).order_by('display_order', 'price', 'name'))
    features = list(Feature.objects.filter(is_active=True).select_related('group').order_by('group__sort_order', 'sort_order', 'name'))
    entitlements = PlanEntitlement.objects.filter(plan__in=plans, feature__in=features).select_related('feature')
    by_pair = {(entry.plan_id, entry.feature_id): entry for entry in entitlements}
    for feature in features:
        feature.plan_states = []
        for plan in plans:
            entry = by_pair.get((plan.pk, feature.pk))
            if entry is not None:
                state = 'included' if entry.is_enabled else 'excluded'
                value = entry.value.get('limit') if feature.feature_type == Feature.TYPE_LIMIT and isinstance(entry.value, dict) else None
            elif not plan.feature_catalog_managed:
                if feature.legacy_plan_field and feature.legacy_plan_field.startswith('max_'):
                    value = getattr(plan, feature.legacy_plan_field, None)
                    state = 'included'
                elif feature.legacy_plan_field:
                    state = 'included' if bool(getattr(plan, feature.legacy_plan_field, False)) else 'excluded'
                    value = None
                else:
                    state, value = 'included', None
            else:
                state, value = 'excluded', None
            feature.plan_states.append({'state': state, 'value': value})
    return render(request, 'superuser/subscriptions/plan_comparison.html', {
        'plans': plans,
        'feature_groups': FeatureGroup.objects.filter(is_active=True).order_by('sort_order', 'name'),
        'features': features,
    })


@superuser_only
def feature_access_hub(request):
    """Centralized Company Feature Management Hub (Global, Plan-wise, Institution-wise & History)."""
    Library = _get_library_model()
    features = list(
        Feature.objects.exclude(key='staff_limit')
        .select_related('group')
        .prefetch_related('dependencies')
        .order_by('group__sort_order', 'sort_order', 'name')
    )
    groups = list(FeatureGroup.objects.filter(is_active=True).order_by('sort_order', 'name'))
    plans = list(Plan.objects.order_by('display_order', 'price', 'name'))
    entitlements = PlanEntitlement.objects.filter(plan__in=plans, feature__in=features)
    by_pair = {(e.plan_id, e.feature_id): e for e in entitlements}
    common_ids = set(CommonFeature.objects.filter(is_enabled=True).values_list('feature_id', flat=True))

    for feature in features:
        feature.is_common = feature.pk in common_ids
        feature.plan_matrix = []
        for plan in plans:
            entry = by_pair.get((plan.pk, feature.pk))
            if feature.is_common:
                feature.plan_matrix.append({'included': True, 'plan': plan})
            elif entry is not None:
                feature.plan_matrix.append({'included': bool(entry.is_enabled), 'plan': plan})
            elif not plan.feature_catalog_managed and feature.legacy_plan_field:
                feature.plan_matrix.append({'included': bool(getattr(plan, feature.legacy_plan_field, False)), 'plan': plan})
            else:
                feature.plan_matrix.append({'included': False, 'plan': plan})

    libraries = list(
        Library.objects.select_related('subscription_detail__plan', 'user')
        .annotate(
            override_total=Count(
                'feature_overrides',
                filter=~Q(feature_overrides__mode=LibraryFeatureOverride.MODE_INHERIT),
            )
        )
        .order_by('library_name')
    )

    audit_scope = (request.GET.get('scope') or '').strip()
    audit_qs = FeatureAccessAuditLog.objects.select_related('feature', 'library', 'plan', 'actor')
    if audit_scope:
        audit_qs = audit_qs.filter(scope=audit_scope)
    audit_logs = list(audit_qs[:80])

    return render(request, 'superuser/subscriptions/feature_access_hub.html', {
        'feature_groups': groups,
        'features': features,
        'plans': plans,
        'libraries': libraries,
        'audit_logs': audit_logs,
        'audit_scope': audit_scope,
        'active_tab': request.GET.get('tab', 'global'),
        'globally_locked_count': sum(1 for f in features if f.is_globally_locked),
        'globally_disabled_count': sum(1 for f in features if not f.is_active),
        'override_total_count': LibraryFeatureOverride.objects.exclude(mode=LibraryFeatureOverride.MODE_INHERIT).count(),
    })


@superuser_only
@require_POST
def feature_global_action(request, pk):
    """Apply Global Enable/Disable or Global Lock/Unlock (Priority 1) and audit-log it."""
    feature = get_object_or_404(Feature, pk=pk)
    action = (request.POST.get('action') or '').strip()
    reason = (request.POST.get('reason') or '').strip()[:255]
    prev_state = f"{'Active' if feature.is_active else 'Disabled'} / {'Locked' if feature.is_globally_locked else 'Unlocked'}"

    if action == 'disable':
        feature.is_active = False
        if reason:
            feature.global_lock_reason = reason
        feature.save(update_fields=['is_active', 'global_lock_reason', 'updated_at'])
        audit_action = 'global_disabled'
        messages.warning(request, f'"{feature.name}" is now globally DISABLED for all libraries.')
    elif action == 'enable':
        feature.is_active = True
        feature.is_globally_locked = False
        feature.global_lock_reason = ''
        feature.save(update_fields=['is_active', 'is_globally_locked', 'global_lock_reason', 'updated_at'])
        audit_action = 'global_enabled'
        messages.success(request, f'"{feature.name}" is now globally ENABLED & UNLOCKED.')
    elif action == 'lock':
        feature.is_globally_locked = True
        if reason:
            feature.global_lock_reason = reason
        feature.save(update_fields=['is_globally_locked', 'global_lock_reason', 'updated_at'])
        audit_action = 'global_locked'
        messages.warning(request, f'"{feature.name}" is now globally LOCKED across all plans & institutions.')
    elif action == 'unlock':
        feature.is_globally_locked = False
        feature.global_lock_reason = ''
        feature.save(update_fields=['is_globally_locked', 'global_lock_reason', 'updated_at'])
        audit_action = 'global_unlocked'
        messages.success(request, f'"{feature.name}" is now globally UNLOCKED.')
    else:
        messages.error(request, 'Invalid global feature action.')
        return redirect('superuser:feature_access_hub')

    new_state = f"{'Active' if feature.is_active else 'Disabled'} / {'Locked' if feature.is_globally_locked else 'Unlocked'}"
    FeatureAccessAuditLog.objects.create(
        scope=FeatureAccessAuditLog.SCOPE_GLOBAL,
        feature=feature,
        actor=request.user,
        action=audit_action,
        previous_state=prev_state,
        new_state=new_state,
        reason=reason,
    )
    ActivityLog.log(
        action=audit_action,
        model_name='Feature',
        object_id=feature.pk,
        user=request.user,
        notes=f'{feature.key}: {prev_state} -> {new_state}' + (f' ({reason})' if reason else ''),
    )
    return redirect('superuser:feature_access_hub')


@superuser_only
def library_feature_controls(request, pk):
    """Per-Institution Feature Access Matrix & Custom Override Editor (Priority 2)."""
    Library = _get_library_model()
    library = get_object_or_404(Library.objects.select_related('user', 'subscription_detail__plan'), pk=pk)
    from subscriptions.features import evaluate_library_feature, get_active_plan, sync_library_feature_settings

    if request.method == 'POST':
        valid_modes = {m for m, _ in LibraryFeatureOverride.MODE_CHOICES}
        features_all = list(Feature.objects.exclude(key='staff_limit'))
        reason = (request.POST.get('reason') or '').strip()[:255]
        changed = 0
        with dj_tx.atomic():
            for feature in features_all:
                field_name = f'override_{feature.pk}'
                if field_name not in request.POST:
                    continue
                new_mode = (request.POST.get(field_name) or LibraryFeatureOverride.MODE_INHERIT).strip()
                if new_mode not in valid_modes:
                    continue
                existing = LibraryFeatureOverride.objects.filter(library=library, feature=feature).first()
                old_mode = existing.mode if existing else LibraryFeatureOverride.MODE_INHERIT
                if new_mode == LibraryFeatureOverride.MODE_INHERIT:
                    if existing is not None:
                        existing.delete()
                        changed += 1
                else:
                    if existing is None or existing.mode != new_mode or (reason and existing.reason != reason):
                        LibraryFeatureOverride.objects.update_or_create(
                            library=library,
                            feature=feature,
                            defaults={
                                'mode': new_mode,
                                'reason': reason,
                                'updated_by': request.user,
                            },
                        )
                        changed += 1
                    else:
                        continue
                if old_mode != new_mode:
                    FeatureAccessAuditLog.objects.create(
                        scope=FeatureAccessAuditLog.SCOPE_OVERRIDE,
                        feature=feature,
                        library=library,
                        actor=request.user,
                        action=f'override_{new_mode}',
                        previous_state=old_mode,
                        new_state=new_mode,
                        reason=reason or f'Company override updated for {library.library_name}',
                    )
        sync_library_feature_settings(library)
        if changed:
            ActivityLog.log(
                action='library_feature_overrides_updated',
                library=library,
                user=request.user,
                notes=f'{changed} feature override(s) updated for {library.library_name}.',
            )
            messages.success(request, f'Updated {changed} custom feature access rule(s) for "{library.library_name}".')
        else:
            messages.info(request, 'No feature override changes were detected.')
        return redirect('superuser:library_feature_controls', pk=library.pk)

    active_plan = get_active_plan(library)
    overrides = {
        ov.feature_id: ov
        for ov in LibraryFeatureOverride.objects.filter(library=library)
    }
    features = list(
        Feature.objects.exclude(key='staff_limit')
        .select_related('group')
        .order_by('group__sort_order', 'sort_order', 'name')
    )
    groups_map = {}
    groups_ordered = []
    for feature in features:
        ev = evaluate_library_feature(library, feature.key)
        ov = overrides.get(feature.pk)
        row = {
            'feature': feature,
            'eval': ev,
            'override_mode': ov.mode if ov else LibraryFeatureOverride.MODE_INHERIT,
            'override_reason': ov.reason if ov else '',
        }
        if feature.group_id not in groups_map:
            groups_map[feature.group_id] = {'group': feature.group, 'rows': []}
            groups_ordered.append(groups_map[feature.group_id])
        groups_map[feature.group_id]['rows'].append(row)

    recent_audits = list(
        FeatureAccessAuditLog.objects.filter(library=library)
        .select_related('feature', 'actor')[:25]
    )
    return render(request, 'superuser/libraries/library_feature_controls.html', {
        'library': library,
        'active_plan': active_plan,
        'feature_groups': groups_ordered,
        'override_choices': LibraryFeatureOverride.MODE_CHOICES,
        'recent_audits': recent_audits,
    })


# ─────────────────────────────────────────────
#  Billing Transactions
# ─────────────────────────────────────────────

@staff_permission_required('can_view_billing', 'can_manage_billing')
def transactions_list(request):
    qs   = BillingTransaction.objects.select_related('library').order_by('-created_at')
    form = BillingTransactionFilterForm(request.GET)

    if form.is_valid():
        cd = form.cleaned_data
        if cd.get('status'):
            qs = qs.filter(status=cd['status'])
        if cd.get('type'):
            qs = qs.filter(type=cd['type'])
        if cd.get('q'):
            q = cd['q']
            qs = qs.filter(
                Q(reference__icontains=q) |
                Q(library__library_name__icontains=q) |
                Q(library__library_code__icontains=q)
            )

    now = timezone.now()
    month_qs = BillingTransaction.objects.filter(
        created_at__year=now.year, created_at__month=now.month
    )
    paid_this_month = (
        month_qs.filter(status=BillingTransaction.STATUS_PAID)
                .aggregate(t=Sum('amount'))['t'] or Decimal('0')
    )

    paginator = Paginator(qs, 30)
    page      = paginator.get_page(request.GET.get('page', 1))

    context = {
        'transactions':    page,
        'form':            form,
        'paid_this_month': f'{paid_this_month:,.2f}',
        'pending_count':   month_qs.filter(status=BillingTransaction.STATUS_PENDING).count(),
        'failed_count':    month_qs.filter(status=BillingTransaction.STATUS_FAILED).count(),
        'refunded_count':  month_qs.filter(status=BillingTransaction.STATUS_REFUNDED).count(),
    }
    return render(request, 'superuser/billing/transactions_list.html', context)


@staff_permission_required('can_view_billing', 'can_manage_billing')
def transaction_detail(request, pk):
    tx = get_object_or_404(
        BillingTransaction.objects.select_related('library', 'invoice', 'accounts_subscription'),
        pk=pk
    )
    related = (
        BillingTransaction.objects
        .filter(library=tx.library)
        .exclude(pk=pk)
        .order_by('-created_at')[:5]
    )
    return render(request, 'superuser/billing/transaction_detail.html', {
        'transaction':          tx,
        'related_transactions': related,
    })


@staff_permission_required('can_manage_billing')
@require_POST
def transaction_retry(request, pk):
    tx = get_object_or_404(BillingTransaction, pk=pk)
    if tx.status != BillingTransaction.STATUS_FAILED:
        messages.error(request, 'Only failed transactions can be retried.')
        return redirect('superuser:transaction_detail', pk=pk)
    tx.status = BillingTransaction.STATUS_PENDING
    tx.save(update_fields=['status', 'updated_at'])
    messages.info(request, f'Transaction {tx.reference} queued for retry.')
    return redirect('superuser:transaction_detail', pk=pk)


# ─────────────────────────────────────────────
#  Invoices
# ─────────────────────────────────────────────

@staff_permission_required('can_view_billing', 'can_manage_billing')
def invoices(request):
    qs   = Invoice.objects.select_related('library').order_by('-issued_date')
    form = InvoiceFilterForm(request.GET)

    if form.is_valid():
        cd = form.cleaned_data
        if cd.get('status'):
            qs = qs.filter(status=cd['status'])
        if cd.get('q'):
            q = cd['q']
            qs = qs.filter(
                Q(number__icontains=q) |
                Q(library__library_name__icontains=q) |
                Q(library__library_code__icontains=q)
            )

    paginator = Paginator(qs, 30)
    page      = paginator.get_page(request.GET.get('page', 1))

    from finance.razorpay_config import get_razorpay_credentials
    creds = get_razorpay_credentials(platform_only=True)

    return render(request, 'superuser/billing/invoices.html', {
        'invoices':       page,
        'form':           form,
        'razorpay_ready': creds.is_configured(),
    })


@staff_permission_required('can_manage_billing')
@require_POST
def invoice_mark_cash_paid(request, pk):
    from .invoice_service import settle_invoice_payment

    invoice = get_object_or_404(Invoice.objects.select_related('library'), pk=pk)
    if invoice.status not in (Invoice.STATUS_UNPAID, Invoice.STATUS_OVERDUE):
        messages.warning(request, f'Invoice {invoice.number} is already {invoice.get_status_display().lower()}.')
        return redirect('superuser:invoices')

    settle_invoice_payment(
        invoice,
        method='cash',
        actor=request.user,
        notes=f'Cash payment recorded by {request.user.get_full_name() or request.user.username}',
    )
    messages.success(request, f'Invoice {invoice.number} marked Paid in Cash (₹{invoice.total}).')
    return redirect('superuser:invoices')


@staff_permission_required('can_manage_billing')
@require_POST
def invoice_razorpay_order(request, pk):
    from .invoice_service import create_invoice_razorpay_order
    from finance.razorpay_service import RazorpayVerificationError

    invoice = get_object_or_404(Invoice.objects.select_related('library'), pk=pk)
    try:
        payload = create_invoice_razorpay_order(invoice)
        return JsonResponse(payload)
    except RazorpayVerificationError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        return JsonResponse({'error': 'Could not initiate Razorpay order for invoice.'}, status=502)


@staff_permission_required('can_manage_billing')
@require_POST
def invoice_razorpay_verify(request, pk):
    from .invoice_service import verify_and_settle_invoice_razorpay
    from finance.razorpay_service import RazorpayVerificationError

    invoice = get_object_or_404(Invoice.objects.select_related('library'), pk=pk)
    order_id = (request.POST.get('razorpay_order_id') or '').strip()
    payment_id = (request.POST.get('razorpay_payment_id') or '').strip()
    signature = (request.POST.get('razorpay_signature') or '').strip()
    if not (order_id and payment_id and signature):
        messages.error(request, 'Missing Razorpay verification details.')
        return redirect('superuser:invoices')

    try:
        verify_and_settle_invoice_razorpay(
            invoice,
            order_id=order_id,
            payment_id=payment_id,
            signature=signature,
            actor=request.user,
        )
        messages.success(request, f'Invoice {invoice.number} paid via Razorpay ({payment_id}).')
    except RazorpayVerificationError as exc:
        messages.error(request, str(exc))
    except Exception:
        messages.error(request, 'Razorpay verification failed for this invoice.')
    return redirect('superuser:invoices')


@staff_permission_required('can_manage_billing')
@require_POST
def invoice_remind(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related('library'), pk=pk)
    if invoice.status not in (Invoice.STATUS_UNPAID, Invoice.STATUS_OVERDUE):
        messages.warning(request, f'Invoice {invoice.number} is {invoice.get_status_display().lower()} — reminder not sent.')
        return redirect('superuser:invoices')
    allowed, _ = check_rate_limit(f'invoice_remind:{invoice.pk}', limit=1, window_seconds=3600)
    if not allowed:
        messages.warning(request, f'A reminder for invoice {invoice.number} was already sent recently. Please wait an hour.')
        return redirect('superuser:invoices')
    sent = False
    recipient = getattr(invoice.library, 'institute_email', '') if invoice.library_id else ''
    if recipient:
        try:
            from core.email_service import send_basic_email, build_html_email
            from django.utils.html import escape
            subj = f"Payment Reminder — Invoice {invoice.number}"
            plain = (
                f"Hello {invoice.library.library_name},\n\n"
                f"This is a reminder for Invoice {invoice.number} (Amount: ₹{invoice.total}, Due: {invoice.due_date}).\n"
                f"Please settle the invoice at your earliest convenience."
            )
            html = build_html_email(
                "Invoice Payment Reminder",
                f"<p>Hello <strong>{escape(invoice.library.library_name)}</strong>,</p>"
                f"<p>Reminder for Invoice <strong>{escape(invoice.number)}</strong> — Amount: <strong>₹{invoice.total}</strong>, Due: <strong>{invoice.due_date}</strong>.</p>"
            )
            sent = bool(send_basic_email(subj, plain, html, recipient))
        except Exception:
            sent = False
    ActivityLog.log(
        action='invoice_reminder_sent' if sent else 'invoice_reminder_failed',
        user=request.user,
        model_name='Invoice',
        object_id=invoice.pk,
        notes=f'Reminder attempted for {invoice.number} ({recipient or "no email"})',
    )
    if sent:
        messages.success(request, f'Payment reminder queued for invoice {invoice.number}.')
    else:
        messages.warning(request, f'Reminder logged for invoice {invoice.number} (email delivery unavailable).')
    return redirect('superuser:invoices')


# ─────────────────────────────────────────────
#  Revenue Report
# ─────────────────────────────────────────────

@staff_permission_required('can_view_reports')
def revenue_report(request):
    now  = timezone.now()
    try:
        year = int(request.GET.get('year', now.year))
    except (TypeError, ValueError):
        year = now.year
    year = max(2020, min(now.year + 1, year))

    monthly_data = []
    cumulative   = Decimal('0')

    for month in range(1, 13):
        gross = (
            BillingTransaction.objects
            .filter(created_at__year=year, created_at__month=month,
                    status=BillingTransaction.STATUS_PAID)
            .aggregate(t=Sum('amount'))['t'] or Decimal('0')
        )
        refunds = (
            BillingTransaction.objects
            .filter(created_at__year=year, created_at__month=month,
                    status=BillingTransaction.STATUS_REFUNDED)
            .aggregate(t=Sum('amount'))['t'] or Decimal('0')
        )
        net = gross - refunds
        cumulative += net

        AccSub = _get_acc_subscription_model()
        new_subs = AccSub.objects.filter(
            start_date__year=year, start_date__month=month
        ).count()

        prev_net = monthly_data[-1]['net_raw'] if monthly_data else Decimal('0')
        growth   = round(float((net - prev_net) / prev_net * 100), 1) if prev_net else 0

        monthly_data.append({
            'month':         f'{month_abbr[month]} {year}',
            'new_subs':      new_subs,
            'gross':         f'{gross:,.2f}',
            'gross_raw':     float(gross),
            'refunds':       f'{refunds:,.2f}',
            'refunds_raw':   float(refunds),
            'net':           f'{net:,.2f}',
            'net_raw':       net,
            'net_float':     float(net),
            'cumulative':    f'{cumulative:,.2f}',
            'growth':        growth,
        })

    # Plan breakdown
    plans = Plan.objects.filter(is_active=True, is_draft=False).order_by('price')
    total_mrr_val = sum(p.mrr for p in plans)
    total_mrr_div = total_mrr_val or Decimal('1')  # safe divisor — avoids ZeroDivisionError
    plan_revenue = []
    for p in plans:
        mrr  = p.mrr
        ytd  = (
            BillingTransaction.objects
            .filter(plan_name=p.slug,
                    status=BillingTransaction.STATUS_PAID,
                    created_at__year=year)
            .aggregate(t=Sum('amount'))['t'] or Decimal('0')
        )
        plan_revenue.append({
            'name':        p.name,
            'active_subs': p.active_subscription_count,
            'price':       f'{p.price:,.2f}',
            'mrr':         f'{mrr:,.2f}',
            'mrr_raw':     float(mrr),
            'percent':     round(float(mrr / total_mrr_div * 100), 1),
            'ytd':         f'{ytd:,.2f}',
        })

    AccSub        = _get_acc_subscription_model()
    total_active  = AccSub.objects.filter(is_active=True).count()
    avg_revenue   = round(float(total_mrr_val) / total_active, 2) if total_active else 0

    has_revenue_data = any(r['gross_raw'] > 0 or r['refunds_raw'] > 0 for r in monthly_data)
    has_plan_revenue = any(p['mrr_raw'] > 0 for p in plan_revenue)
    has_new_subs     = any(r['new_subs'] > 0 for r in monthly_data)

    context = {
        'mrr':                 f'{total_mrr_val:,.0f}',
        'arr':                 f'{total_mrr_val * 12:,.0f}',
        'avg_revenue':         f'{avg_revenue:,.2f}',
        'churn_rate':          '—',
        'monthly_data':        monthly_data,
        'plan_revenue':        plan_revenue,
        'year':                year,
        'years':               list(range(now.year, now.year - 4, -1)),
        'has_revenue_data':    has_revenue_data,
        'has_plan_revenue':    has_plan_revenue,
        'has_new_subs':        has_new_subs,
        'monthly_labels_json': json.dumps([r['month'] for r in monthly_data]),
        'monthly_values_json': json.dumps([r['net_float'] for r in monthly_data]),
        'plan_labels_json':    json.dumps([p['name'] for p in plan_revenue]),
        'plan_values_json':    json.dumps([p['mrr_raw'] for p in plan_revenue]),
        'new_subs_values_json': json.dumps([r['new_subs'] for r in monthly_data]),
    }
    return render(request, 'superuser/analytics/revenue_report.html', context)


# ─────────────────────────────────────────────
#  Usage Overview
# ─────────────────────────────────────────────

@staff_permission_required('can_view_reports')
def usage_overview(request):
    Library  = _get_library_model()
    AccSub   = _get_acc_subscription_model()
    BookCopy = _get_book_copy_model()
    Member   = _get_member_model()

    libraries       = Library.objects.select_related('subscription').all()
    total_libraries = libraries.count()
    total_patrons   = Member.objects.count() if Member else 0
    total_books     = BookCopy.objects.count() if BookCopy else 0

    # Top 5 libraries by member count
    top_libraries = []
    if Member:
        top_lib_ids = (
            Member.objects
            .values('owner')
            .annotate(cnt=Count('id'))
            .order_by('-cnt')[:5]
        )
        for row in top_lib_ids:
            try:
                lib = Library.objects.select_related('subscription').get(user_id=row['owner'])
                top_libraries.append({
                    'pk':           lib.pk,
                    'name':         lib.library_name,
                    'code':         lib.library_code,
                    'patron_count': row['cnt'],
                    'plan':         lib.subscription.plan if hasattr(lib, 'subscription') else '—',
                })
            except Exception:
                pass

    # Subscriptions expiring soon
    expiring = (
        AccSub.objects
        .filter(
            is_active=True,
            expiry_date__gte=timezone.now().date(),
            expiry_date__lte=timezone.now().date() + timezone.timedelta(days=14)
        )
        .select_related('library')
        .order_by('expiry_date')[:10]
    )

    context = {
        'total_libraries': total_libraries,
        'total_patrons':   f'{total_patrons:,}',
        'total_books':     f'{total_books:,}',
        'top_libraries':   top_libraries,
        'expiring':        expiring,
        'today':           timezone.now().date(),
    }
    return render(request, 'superuser/analytics/usage_overview.html', context)

# ─────────────────────────────────────────────
#  Settings
# ─────────────────────────────────────────────

_SETTINGS_KEY = 'superuser_platform_settings'

def _load_settings():
    return cache.get(_SETTINGS_KEY) or {}

def _save_settings(data):
    existing = _load_settings()
    existing.update(data)
    cache.set(_SETTINGS_KEY, existing, timeout=None)
    return existing


@superuser_only
def settings_view(request):
    return render(request, 'superuser/dashboard/settings.html', {
        'settings': _load_settings(),
    })


@superuser_only
@require_POST
def settings_save(request, section):
    """Handle POST for any settings section."""
    if section == 'purge_logs':
        count, _ = ActivityLog.objects.all().delete()
        messages.success(request, f'Purged {count} activity log entries.')
        return redirect('superuser:settings')

    if section == 'mark_overdue':
        updated = 0
        for inv in Invoice.objects.filter(status=Invoice.STATUS_UNPAID):
            if inv.due_date < timezone.now().date():
                inv.status = Invoice.STATUS_OVERDUE
                inv.save(update_fields=['status', 'updated_at'])
                updated += 1
        messages.success(request, f'Marked {updated} invoice(s) as overdue.')
        return redirect('superuser:settings')

    section_booleans = {
        'general':       ['allow_registrations', 'allow_trials', 'maintenance_mode'],
        'features':      ['allow_registrations', 'allow_trials', 'maintenance_mode'],
        'plans':         ['auto_activate_on_payment'],
        'billing':       ['auto_invoice_email', 'auto_payment_reminder', 'auto_activate_on_payment'],
        'notifications': ['notify_new_library', 'notify_expiry_7d', 'notify_failed_payment', 'notify_weekly_digest'],
        'security':      ['require_staff'],
    }
    allowed_keys = {
        'site_name', 'support_email', 'timezone', 'currency', 'default_trial_days',
        'grace_period_days', 'tax_rate', 'invoice_prefix', 'notify_emails', 'payment_gateway',
        'allow_registrations', 'allow_trials', 'maintenance_mode',
        'auto_invoice_email', 'auto_payment_reminder', 'auto_activate_on_payment',
        'notify_new_library', 'notify_expiry_7d', 'notify_failed_payment', 'notify_weekly_digest',
        'require_staff', 'max_login_attempts', 'session_timeout_hours',
    }
    data = {}
    for key, value in request.POST.items():
        if key in allowed_keys:
            if key == 'payment_gateway' and value not in ('razorpay', 'cash'):
                value = 'razorpay'
            data[key] = value

    # Only toggle booleans belonging to this section (preserve other tabs' settings)
    for field in section_booleans.get(section, []):
        data[field] = (field in request.POST)

    _save_settings(data)
    messages.success(request, f'{section.replace("_", " ").title()} settings saved.')
    ActivityLog.log(
        action=f'settings_updated_{section}',
        user=request.user,
        model_name='Settings',
        notes=f'Section "{section}" updated',
    )
    return redirect('superuser:settings')


# ─────────────────────────────────────────────
#  App Branding, Version, Logo & Content CMS (Main Admin / Superuser Only)
# ─────────────────────────────────────────────

@superuser_only
def branding_cms(request):
    """
    Full-control CMS for the Main Admin (Superuser) to customize application
    name, version, logo, footer, and page section text across the platform.
    """
    from core.models import SiteSettings, DEFAULT_FEATURE_ITEMS

    cfg = SiteSettings.get_solo()
    features = cfg.get_features_list()

    if request.method == 'POST':
        section = request.POST.get('cms_section', 'branding')

        if section == 'branding':
            cfg.site_name = request.POST.get('site_name', '').strip() or cfg.site_name
            cfg.site_tagline = request.POST.get('site_tagline', '').strip() or cfg.site_tagline
            cfg.company_name = request.POST.get('company_name', '').strip() or cfg.company_name
            cfg.app_version = request.POST.get('app_version', '').strip() or cfg.app_version
            cfg.footer_login_label = request.POST.get('footer_login_label', '').strip() or cfg.footer_login_label
            cfg.footer_description = request.POST.get('footer_description', '').strip() or cfg.footer_description
            cfg.footer_credits = request.POST.get('footer_credits', '').strip()

            if request.POST.get('reset_logo') == 'on':
                cfg.site_logo = None
                cfg.site_logo_mime = ''
            elif 'site_logo' in request.FILES:
                try:
                    raw_logo, canonical_mime = validate_uploaded_image(
                        request.FILES['site_logo'],
                        max_bytes=2 * 1024 * 1024,
                        allowed_mimes=('image/jpeg', 'image/png', 'image/webp'),
                    )
                    cfg.site_logo = raw_logo
                    cfg.site_logo_mime = canonical_mime
                except ValueError as img_err:
                    messages.error(request, str(img_err))
                    return redirect('superuser:branding_cms')

            cfg.save()
            ActivityLog.log(
                action='site_branding_updated',
                user=request.user,
                model_name='SiteSettings',
                object_id=cfg.pk,
                notes=f'Updated branding (name={cfg.site_name}, version={cfg.app_version})',
            )
            messages.success(request, 'Application name, version, and logo updated successfully.')

        elif section == 'home':
            cfg.hero_title = request.POST.get('hero_title', '').strip() or cfg.hero_title
            cfg.hero_subtitle = request.POST.get('hero_subtitle', '').strip() or cfg.hero_subtitle
            cfg.features_title = request.POST.get('features_title', '').strip() or cfg.features_title
            cfg.portals_title = request.POST.get('portals_title', '').strip() or cfg.portals_title
            cfg.cta_title = request.POST.get('cta_title', '').strip() or cfg.cta_title
            cfg.cta_subtitle = request.POST.get('cta_subtitle', '').strip() or cfg.cta_subtitle
            cfg.cta_button_text = request.POST.get('cta_button_text', '').strip() or cfg.cta_button_text

            updated_features = []
            base_defaults = DEFAULT_FEATURE_ITEMS
            for idx in range(6):
                fallback = base_defaults[idx] if idx < len(base_defaults) else {'icon': '✨', 'title': '', 'description': ''}
                updated_features.append({
                    'icon': request.POST.get(f'feature_icon_{idx}', '').strip() or fallback['icon'],
                    'title': request.POST.get(f'feature_title_{idx}', '').strip() or fallback['title'],
                    'description': request.POST.get(f'feature_desc_{idx}', '').strip() or fallback['description'],
                })
            cfg.features_items = updated_features
            cfg.save()
            ActivityLog.log(
                action='site_home_content_updated',
                user=request.user,
                model_name='SiteSettings',
                object_id=cfg.pk,
                notes='Updated home page section content',
            )
            messages.success(request, 'Home page sections updated successfully.')

        elif section == 'pages':
            cfg.about_header_title = request.POST.get('about_header_title', '').strip() or cfg.about_header_title
            cfg.about_header_subtitle = request.POST.get('about_header_subtitle', '').strip() or cfg.about_header_subtitle
            cfg.about_mission_text = request.POST.get('about_mission_text', '').strip()
            cfg.about_story_text = request.POST.get('about_story_text', '').strip()
            cfg.contact_header_title = request.POST.get('contact_header_title', '').strip() or cfg.contact_header_title
            cfg.contact_header_subtitle = request.POST.get('contact_header_subtitle', '').strip() or cfg.contact_header_subtitle
            cfg.support_email = request.POST.get('support_email', '').strip() or cfg.support_email
            cfg.support_phone = request.POST.get('support_phone', '').strip() or cfg.support_phone
            cfg.office_address = request.POST.get('office_address', '').strip() or cfg.office_address
            cfg.business_hours = request.POST.get('business_hours', '').strip() or cfg.business_hours
            cfg.save()
            ActivityLog.log(
                action='site_pages_content_updated',
                user=request.user,
                model_name='SiteSettings',
                object_id=cfg.pk,
                notes='Updated About & Contact page sections',
            )
            messages.success(request, 'About & Contact section content updated successfully.')

        return redirect('superuser:branding_cms')

    return render(request, 'superuser/dashboard/branding_cms.html', {
        'cfg': cfg,
        'features': features,
    })


# ─────────────────────────────────────────────
#  Technical & System Health (CTO / Technical Staff + Superuser)
# ─────────────────────────────────────────────

@staff_permission_required('can_view_technical')
def technical_overview(request):
    """Technical diagnostics & system health view (CTO / technical scope only)."""
    import sys
    import django
    from django.conf import settings as dj_settings
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    Library = _get_library_model()
    BookCopy = _get_book_copy_model()
    Member = _get_member_model()
    User = get_user_model()

    db_cfg = dj_settings.DATABASES.get('default', {})
    try:
        applied_migrations = MigrationRecorder.Migration.objects.count()
    except Exception:
        applied_migrations = 0

    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
        db_ok = True
    except Exception:
        db_ok = False

    table_counts = {
        'Users': User.objects.count(),
        'Libraries': Library.objects.count(),
        'Members': Member.objects.count() if Member else 0,
        'Book Copies': BookCopy.objects.count() if BookCopy else 0,
        'Staff Members': StaffMember.objects.count(),
        'OTP Records': OTPVerification.objects.count(),
    }

    recent_logs = ActivityLog.objects.select_related('user').order_by('-created_at')[:15]
    is_su = request.user.is_superuser

    return render(request, 'superuser/dashboard/technical_overview.html', {
        'python_version': sys.version.split()[0],
        'django_version': django.get_version(),
        'debug_mode': dj_settings.DEBUG if is_su else False,
        'allowed_hosts': ', '.join(dj_settings.ALLOWED_HOSTS) if is_su else '(restricted)',
        'db_engine': db_cfg.get('ENGINE', '').split('.')[-1],
        'db_ok': db_ok,
        'applied_migrations': applied_migrations,
        'email_backend': dj_settings.EMAIL_BACKEND.split('.')[-1],
        'email_host': (getattr(dj_settings, 'EMAIL_HOST', '') or 'Not configured') if is_su else 'Configured',
        'table_counts': table_counts,
        'recent_logs': recent_logs,
    })


# ─────────────────────────────────────────────
#  Staff Hierarchy Views
# ─────────────────────────────────────────────


# ── Staff List ────────────────────────────────────────────

def _assignable_roles_for(requesting_staff):
    """
    Return active StaffRoles assignable to staff members.
    The Main CEO / Superuser account IS already Founder / Main Admin, so
    `founder-main-admin` is never needed as an extra StaffMember account.
    `co-founder-director` remains assignable by the Superuser and IS counted as Staff.
    """
    if requesting_staff:
        return requesting_staff.get_manageable_roles().exclude(slug=StaffMember.FOUNDER_ROLE_SLUG)
    return StaffRole.objects.filter(is_active=True).exclude(slug=StaffMember.FOUNDER_ROLE_SLUG)


def _apply_staff_media_uploads(request, member=None, *, allow_remove=False):
    """
    Validate & extract photo and ID proof fields from POST/FILES.
    Returns `(updates_dict, error_message_or_None)`.
    """
    valid_id_types = {choice[0] for choice in StaffMember.ID_PROOF_TYPE_CHOICES}
    raw_id_type = request.POST.get('id_proof_type', '').strip()
    id_type = raw_id_type if raw_id_type in valid_id_types else ('' if allow_remove or member is None else member.id_proof_type)
    id_number = request.POST.get('id_proof_number', '').strip()[:60]

    updates = {
        'id_proof_type': id_type,
        'id_proof_number': id_number,
    }

    if allow_remove and request.POST.get('remove_photo') == '1':
        updates['photo'] = None
        updates['photo_mime'] = ''

    if 'photo' in request.FILES:
        try:
            raw_photo, photo_mime = validate_uploaded_image(
                request.FILES['photo'],
                max_bytes=5 * 1024 * 1024,
                allowed_mimes=('image/jpeg', 'image/png', 'image/webp'),
            )
            updates['photo'] = raw_photo
            updates['photo_mime'] = photo_mime
        except ValueError as img_err:
            return None, str(img_err)

    if allow_remove and request.POST.get('remove_id_proof') == '1':
        updates['id_proof_file'] = None
        updates['id_proof_mime'] = ''
        updates['id_proof_filename'] = ''

    if 'id_proof_file' in request.FILES:
        id_file = request.FILES['id_proof_file']
        raw_name = os.path.basename(id_file.name or 'id_proof')
        ext = os.path.splitext(raw_name)[1].lower()
        try:
            if ext == '.pdf' or id_file.content_type == 'application/pdf':
                raw_id, id_mime = validate_uploaded_pdf(id_file, max_bytes=10 * 1024 * 1024)
            else:
                raw_id, id_mime = validate_uploaded_image(
                    id_file,
                    max_bytes=10 * 1024 * 1024,
                    allowed_mimes=('image/jpeg', 'image/png', 'image/webp'),
                )
            updates['id_proof_file'] = raw_id
            updates['id_proof_mime'] = id_mime
            updates['id_proof_filename'] = sanitize_filename(raw_name, default='id_proof')
        except ValueError as doc_err:
            return None, f'ID proof invalid: {doc_err}'

    return updates, None


@staff_permission_required('can_view_staff', 'can_manage_staff')
def staff_list(request):
    ensure_default_staff_roles(only_if_empty=True)
    requesting_staff = _get_requesting_staff(request)
    User = get_user_model()
    founder_accounts = User.objects.filter(is_superuser=True).order_by('date_joined')

    qs = StaffMember.objects.select_related(
        'user', 'primary_role', 'added_by', 'added_by__user'
    ).prefetch_related('secondary_roles').order_by('primary_role__level', 'user__first_name')

    # Non-superuser staff: only see staff they added or at lower levels
    if requesting_staff:
        qs = qs.filter(primary_role__level__gt=requesting_staff.hierarchy_level)

    # Filters
    dept   = request.GET.get('dept', '')
    status = request.GET.get('status', '')
    q      = request.GET.get('q', '')

    if dept:
        qs = qs.filter(primary_role__department=dept)
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(
            Q(user__first_name__icontains=q) |
            Q(user__last_name__icontains=q)  |
            Q(user__username__icontains=q)   |
            Q(user__email__icontains=q)      |
            Q(employee_id__icontains=q)      |
            Q(primary_role__name__icontains=q)
        )

    paginator = Paginator(qs, 20)
    page      = paginator.get_page(request.GET.get('page', 1))

    assignable_roles = _assignable_roles_for(requesting_staff)

    # Stats scoped to visible queryset
    stats_base = StaffMember.objects.filter(
        primary_role__level__gt=requesting_staff.hierarchy_level
    ) if requesting_staff else StaffMember.objects.all()
    total      = stats_base.count()
    active     = stats_base.filter(status=StaffMember.STATUS_ACTIVE).count()
    by_dept    = (stats_base
                  .values('primary_role__department')
                  .annotate(cnt=Count('id'))
                  .order_by('-cnt'))

    return render(request, 'superuser/staff/staff_list.html', {
        'founder_accounts': founder_accounts,
        'staff_members':    page,
        'assignable_roles': assignable_roles,
        'roles':            StaffRole.objects.filter(is_active=True),
        'total_staff':      total,
        'active_staff':     active,
        'by_dept':          by_dept,
        'requesting_staff': requesting_staff,
        'dept_filter':      dept,
        'status_filter':    status,
        'q':                q,
        'dept_choices':     StaffRole.DEPT_CHOICES,
        'status_choices':   StaffMember.STATUS_CHOICES,
    })


@superuser_view
def staff_photo(request, pk):
    """Serve stored StaffMember photo binary image with hierarchy/permission checks."""
    from django.http import HttpResponse, HttpResponseForbidden, Http404

    requesting_staff = _get_requesting_staff(request)
    member = get_object_or_404(StaffMember.objects.select_related('primary_role'), pk=pk)
    if requesting_staff and requesting_staff.pk != member.pk:
        if not requesting_staff.has_perm_flag('can_view_staff') or member.hierarchy_level <= requesting_staff.hierarchy_level:
            return HttpResponseForbidden('Permission denied.')
    if not member.photo:
        raise Http404('No photo uploaded.')
    resp = HttpResponse(bytes(member.photo), content_type=member.photo_mime or 'image/png')
    resp['Cache-Control'] = 'private, max-age=300'
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp


@superuser_view
def staff_id_proof(request, pk):
    """Serve or download stored StaffMember ID proof document with strict access check."""
    from django.http import HttpResponse, HttpResponseForbidden, Http404

    requesting_staff = _get_requesting_staff(request)
    member = get_object_or_404(StaffMember.objects.select_related('primary_role'), pk=pk)
    if requesting_staff and requesting_staff.pk != member.pk:
        if not requesting_staff.has_perm_flag('can_view_staff') or member.hierarchy_level <= requesting_staff.hierarchy_level:
            return HttpResponseForbidden('Permission denied.')
    if not member.id_proof_file:
        raise Http404('No ID proof uploaded.')
    disposition = 'attachment' if request.GET.get('download') == '1' else 'inline'
    safe_name = sanitize_filename(member.id_proof_filename or f'{member.employee_id}_id_proof', default='id_proof')
    resp = HttpResponse(bytes(member.id_proof_file), content_type=member.id_proof_mime or 'application/octet-stream')
    resp['Content-Disposition'] = f'{disposition}; filename="{safe_name}"'
    resp['Cache-Control'] = 'private, no-store'
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp


# ── Staff Detail ──────────────────────────────────────────

@superuser_view
def staff_detail(request, pk):
    requesting_staff = _get_requesting_staff(request)
    member = get_object_or_404(
        StaffMember.objects.select_related('user', 'primary_role', 'added_by__user')
                           .prefetch_related('secondary_roles'),
        pk=pk
    )

    # Non-superuser can view their own profile, or subordinate profiles if granted staff view permission
    if requesting_staff and requesting_staff.pk != member.pk:
        if not requesting_staff.has_perm_flag('can_view_staff') or member.hierarchy_level <= requesting_staff.hierarchy_level:
            messages.error(request, "You do not have permission to view this profile.")
            return redirect('superuser:dashboard')

    tasks     = StaffTask.objects.filter(assigned_to=member).order_by('-created_at')[:20]
    added_staff = StaffMember.objects.filter(added_by=member).select_related('user', 'primary_role')

    task_stats = {
        'total':       tasks.count(),
        'todo':        StaffTask.objects.filter(assigned_to=member, status=StaffTask.STATUS_TODO).count(),
        'in_progress': StaffTask.objects.filter(assigned_to=member, status=StaffTask.STATUS_IN_PROGRESS).count(),
        'done':        StaffTask.objects.filter(assigned_to=member, status=StaffTask.STATUS_DONE).count(),
        'overdue':     sum(1 for t in StaffTask.objects.filter(assigned_to=member) if t.is_overdue),
    }

    return render(request, 'superuser/staff/staff_detail.html', {
        'member':           member,
        'tasks':            tasks,
        'added_staff':      added_staff,
        'task_stats':       task_stats,
        'requesting_staff': requesting_staff,
        'roles':            StaffRole.objects.filter(is_active=True),
    })


# ── Add Staff ─────────────────────────────────────────────

@staff_permission_required('can_manage_staff')
def staff_add(request):
    ensure_default_staff_roles(only_if_empty=True)
    requesting_staff = _get_requesting_staff(request)

    assignable_roles = list(_assignable_roles_for(requesting_staff))
    for _r in assignable_roles:
        _r.permissions_json = json.dumps(_r.permissions or {})

    base_ctx = {
        'assignable_roles': assignable_roles,
        'requesting_staff': requesting_staff,
        'id_proof_types':   StaffMember.ID_PROOF_TYPE_CHOICES,
    }

    if request.method == 'POST':
        # Validate target role level
        role_id = request.POST.get('primary_role')
        try:
            role = StaffRole.objects.get(pk=role_id)
            if role.slug == StaffMember.FOUNDER_ROLE_SLUG:
                messages.error(
                    request,
                    'The Main CEO / Superuser account already serves as Founder / Main Admin — '
                    'no extra staff account is needed. Select Co-Founder / Director to add a co-founder.',
                )
                return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})
            _assert_can_manage_staff(request, target_level=role.level)
        except StaffRole.DoesNotExist:
            messages.error(request, 'Invalid role selected.')
            return redirect('superuser:staff_add')
        except PermissionError as e:
            messages.error(request, str(e))
            return redirect('superuser:staff_add')

        # ── Collect form fields (Employee ID is always auto-generated) ──
        email       = request.POST.get('email', '').strip()
        first_name  = request.POST.get('first_name', '').strip()
        last_name   = request.POST.get('last_name', '').strip()

        media_updates, media_err = _apply_staff_media_uploads(request, allow_remove=False)
        if media_err:
            messages.error(request, media_err)
            return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})

        # ── Basic validation ──────────────────────────────────────
        User = get_user_model()
        if not email:
            messages.error(request, 'Email address is required.')
            return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})

        if not is_valid_email(email):
            messages.error(request, f'"{email}" is not a valid email address.')
            return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})

        if User.objects.filter(email__iexact=email).exists():
            messages.error(request, f'A user with email "{email}" already exists.')
            return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})

        employee_id = _generate_unique_employee_id(User)
        if not employee_id:
            messages.error(request, 'Could not generate a unique Employee ID right now. Please try again.')
            return render(request, 'superuser/staff/staff_add.html', {**base_ctx, 'post': request.POST})

        # ── Passwordless OTP auth — no password needed ─────────────
        password = None

        with dj_tx.atomic():
            if request.user.is_superuser:
                can_access_portal = (request.POST.get('can_access_portal') == 'on')
                access_permissions = _extract_permissions_from_post(request.POST)
            else:
                can_access_portal = False
                access_permissions = {}

            user = User.objects.create_user(
                username=employee_id, email=email.lower(),
                password=password,
                first_name=first_name, last_name=last_name,
                is_staff=False,
            )

            secondary_ids = request.POST.getlist('secondary_roles')
            joined_raw = request.POST.get('joined_date', '').strip()
            try:
                joined_dt = _date.fromisoformat(joined_raw) if joined_raw else timezone.now().date()
            except ValueError:
                joined_dt = timezone.now().date()

            member = StaffMember.objects.create(
                user=user,
                employee_id=employee_id,
                primary_role=role,
                added_by=requesting_staff,
                phone=request.POST.get('phone', ''),
                bio=request.POST.get('bio', ''),
                notes=request.POST.get('notes', ''),
                joined_date=joined_dt,
                can_access_portal=can_access_portal,
                access_permissions=access_permissions,
                **media_updates,
            )
            if secondary_ids:
                allowed_sec_qs = _assignable_roles_for(requesting_staff)
                sec_roles = allowed_sec_qs.filter(pk__in=secondary_ids)
                member.secondary_roles.set(sec_roles)

        ActivityLog.log(
            action='staff_added',
            user=request.user,
            model_name='StaffMember',
            object_id=member.pk,
            notes=f'Added {member.full_name} ({member.employee_id}) as {role.name}',
        )

        # ── Send onboarding email with Employee ID ────────────────
        if _EMAIL_AVAILABLE:
            added_by_name = (
                requesting_staff.full_name if requesting_staff else 'Superuser'
            )
            email_sent = send_staff_credentials_email(
                staff_member=member,
                username=member.employee_id,
                password='',
                added_by_name=added_by_name,
            )
            if email_sent:
                messages.success(
                    request,
                    f'Staff member "{member.full_name}" added and credentials '
                    f'emailed to {member.email}.'
                )
            else:
                messages.warning(
                    request,
                    f'Staff member "{member.full_name}" added, but credentials '
                    f'email could not be sent (no email address on record).'
                )
        else:
            messages.success(request, f'Staff member "{member.full_name}" added successfully.')

        return redirect('superuser:staff_detail', pk=member.pk)

    return render(request, 'superuser/staff/staff_add.html', {
        **base_ctx,
        'post': {},
    })


# ── Edit Staff ────────────────────────────────────────────

@staff_permission_required('can_manage_staff')
def staff_edit(request, pk):
    requesting_staff = _get_requesting_staff(request)
    member = get_object_or_404(StaffMember.objects.select_related('user', 'primary_role'), pk=pk)

    try:
        _assert_can_manage_staff(request, target_level=member.hierarchy_level)
    except PermissionError as e:
        messages.error(request, str(e))
        return redirect('superuser:staff_list')

    assignable_roles = _assignable_roles_for(requesting_staff)

    if request.method == 'POST':
        role_id = request.POST.get('primary_role')
        try:
            role = StaffRole.objects.get(pk=role_id)
            if role.slug == StaffMember.FOUNDER_ROLE_SLUG:
                raise PermissionError(
                    'Founder / Main Admin belongs to the Main CEO Superuser account. '
                    'Select Co-Founder / Director for a co-founder staff member.'
                )
            _assert_can_manage_staff(request, target_level=role.level)
        except (StaffRole.DoesNotExist, PermissionError) as e:
            messages.error(request, str(e))
            return redirect('superuser:staff_edit', pk=pk)

        media_updates, media_err = _apply_staff_media_uploads(request, member=member, allow_remove=True)
        if media_err:
            messages.error(request, media_err)
            return redirect('superuser:staff_edit', pk=pk)

        u = member.user
        new_email = request.POST.get('email', u.email).strip().lower()
        if not new_email or not is_valid_email(new_email):
            messages.error(request, 'Please provide a valid email address.')
            return redirect('superuser:staff_edit', pk=pk)
        User = get_user_model()
        if User.objects.exclude(pk=u.pk).filter(email__iexact=new_email).exists():
            messages.error(request, f'Another user with email "{new_email}" already exists.')
            return redirect('superuser:staff_edit', pk=pk)

        raw_status = request.POST.get('status', member.status)
        valid_statuses = {c[0] for c in StaffMember.STATUS_CHOICES}
        if raw_status not in valid_statuses:
            messages.error(request, 'Invalid staff status.')
            return redirect('superuser:staff_edit', pk=pk)

        joined_raw = request.POST.get('joined_date', '').strip()
        joined_dt = member.joined_date
        if joined_raw:
            try:
                joined_dt = _date.fromisoformat(joined_raw)
            except ValueError:
                messages.error(request, 'Invalid joined date format (use YYYY-MM-DD).')
                return redirect('superuser:staff_edit', pk=pk)

        with dj_tx.atomic():
            u.first_name = request.POST.get('first_name', u.first_name).strip()
            u.last_name  = request.POST.get('last_name', u.last_name).strip()
            u.email      = new_email
            u.is_active  = (raw_status == StaffMember.STATUS_ACTIVE)

            if request.user.is_superuser:
                member.can_access_portal = (request.POST.get('can_access_portal') == 'on')
                member.access_permissions = _extract_permissions_from_post(request.POST)
                u.is_staff = False  # Company staff authenticate via OTP at /staff/login/, not Django /admin/

            u.save()

            member.primary_role = role
            member.phone        = request.POST.get('phone', member.phone).strip()
            member.bio          = request.POST.get('bio', member.bio)
            member.notes        = request.POST.get('notes', member.notes)
            member.status       = raw_status
            member.joined_date  = joined_dt
            for field_name, val in media_updates.items():
                setattr(member, field_name, val)
            member.save()

            secondary_ids = request.POST.getlist('secondary_roles')
            allowed_sec_qs = _assignable_roles_for(requesting_staff)
            member.secondary_roles.set(allowed_sec_qs.filter(pk__in=secondary_ids))

        ActivityLog.log(
            action='staff_updated',
            user=request.user,
            model_name='StaffMember',
            object_id=member.pk,
            notes=f'Updated {member.full_name}',
        )

        messages.success(request, f'"{member.full_name}" updated.')
        return redirect('superuser:staff_detail', pk=pk)

    return render(request, 'superuser/staff/staff_edit.html', {
        'member':           member,
        'assignable_roles': assignable_roles,
        'requesting_staff': requesting_staff,
        'status_choices':   StaffMember.STATUS_CHOICES,
        'id_proof_types':   StaffMember.ID_PROOF_TYPE_CHOICES,
    })


# ── Deactivate / Remove Staff ─────────────────────────────

@superuser_only
@require_POST
def staff_access_update(request, pk):
    """Superuser-only endpoint to enable/disable staff portal access and set granular permissions."""
    member = get_object_or_404(StaffMember.objects.select_related('user'), pk=pk)
    mode = request.POST.get('mode', 'permissions')

    if mode == 'toggle':
        member.can_access_portal = not member.can_access_portal
        member.user.is_staff = False
        member.user.save(update_fields=['is_staff'])
        member.save(update_fields=['can_access_portal', 'updated_at'])
        state_label = 'enabled' if member.can_access_portal else 'revoked'
        ActivityLog.log(
            action='staff_access_toggled',
            user=request.user,
            model_name='StaffMember',
            object_id=member.pk,
            notes=f'Portal access {state_label} for {member.full_name}',
        )
        messages.success(request, f'Portal access {state_label} for "{member.full_name}".')
        next_url = _safe_superuser_next(request.POST.get('next'))
        if next_url:
            return redirect(next_url)
        return redirect('superuser:staff_detail', pk=pk)

    member.can_access_portal = (request.POST.get('can_access_portal') == 'on')
    member.access_permissions = _extract_permissions_from_post(request.POST)
    member.user.is_staff = False
    member.user.save(update_fields=['is_staff'])
    member.save(update_fields=['can_access_portal', 'access_permissions', 'updated_at'])

    ActivityLog.log(
        action='staff_access_updated',
        user=request.user,
        model_name='StaffMember',
        object_id=member.pk,
        notes=f'Updated access permissions for {member.full_name} (portal={member.can_access_portal})',
    )
    messages.success(request, f'Access permissions updated for "{member.full_name}".')
    return redirect('superuser:staff_detail', pk=pk)


@staff_permission_required('can_manage_staff')
@require_POST
def staff_deactivate(request, pk):
    requesting_staff = _get_requesting_staff(request)
    member = get_object_or_404(StaffMember, pk=pk)

    try:
        _assert_can_manage_staff(request, target_level=member.hierarchy_level)
    except PermissionError as e:
        messages.error(request, str(e))
        return redirect('superuser:staff_detail', pk=pk)

    member.status = StaffMember.STATUS_INACTIVE
    member.user.is_active = False
    member.user.save(update_fields=['is_active'])
    member.save(update_fields=['status', 'updated_at'])

    ActivityLog.log(
        action='staff_deactivated',
        user=request.user,
        model_name='StaffMember',
        object_id=member.pk,
        notes=f'Deactivated {member.full_name}',
    )
    messages.warning(request, f'"{member.full_name}" has been deactivated.')
    return redirect('superuser:staff_list')


# ── Roles CRUD ────────────────────────────────────────────

@superuser_only
def roles_list(request):
    """Only true superuser manages roles."""
    ensure_default_staff_roles(only_if_empty=True)
    roles = list(StaffRole.objects.annotate(
        primary_count=Count('primary_staff', distinct=True),
        secondary_count=Count('secondary_staff', distinct=True),
    ).order_by('level', 'name'))
    for role in roles:
        role.permissions_json = json.dumps(role.permissions or {})
        role.is_default_blueprint = role.slug in DEFAULT_STAFF_ROLE_SLUGS
        role.enabled_perm_count = sum(1 for v in (role.permissions or {}).values() if v)
    User = get_user_model()
    return render(request, 'superuser/staff/roles_list.html', {
        'roles': roles,
        'dept_choices': StaffRole.DEPT_CHOICES,
        'superuser_count': User.objects.filter(is_superuser=True).count(),
    })


@superuser_only
@require_POST
def roles_seed_defaults(request):
    """Restore any missing default blueprint roles without modifying existing custom roles."""
    created = ensure_default_staff_roles(only_if_empty=False)
    if created:
        ActivityLog.log(
            action='roles_defaults_restored',
            user=request.user,
            model_name='StaffRole',
            notes=f'Restored {created} default blueprint role(s).',
        )
        messages.success(request, f'Restored {created} default role(s) from the blueprint.')
    else:
        messages.info(request, 'All default blueprint roles are already present.')
    return redirect('superuser:roles_list')


@superuser_only
@require_POST
def role_save(request, pk=None):
    """Create or update a role. Superuser only."""
    if not request.user.is_superuser:
        messages.error(request, 'Only superusers can manage roles.')
        return redirect('superuser:roles_list')

    if pk:
        role = get_object_or_404(StaffRole, pk=pk)
    else:
        role = StaffRole()

    role.name       = request.POST.get('name', '').strip()
    if not role.name:
        messages.error(request, 'Role name is required.')
        return redirect('superuser:roles_list')
    dept = request.POST.get('department', 'tech').strip()
    valid_depts = {c[0] for c in StaffRole.DEPT_CHOICES}
    if dept not in valid_depts:
        messages.error(request, 'Invalid department selected.')
        return redirect('superuser:roles_list')
    role.department = dept
    try:
        role.level = max(0, int(request.POST.get('level', 10)))
    except (TypeError, ValueError):
        role.level = 10
    role.description = request.POST.get('description', '')
    role.is_active  = request.POST.get('is_active') == 'on'

    perms_dict = {key: (request.POST.get(f'perm_{key}') == 'on') for key in STAFF_PERMISSION_KEYS}
    if not any(perms_dict.values()):
        perms_raw = request.POST.get('permissions', '{}')
        try:
            parsed = json.loads(perms_raw)
            if isinstance(parsed, dict) and parsed:
                perms_dict = {key: bool(parsed.get(key)) for key in STAFF_PERMISSION_KEYS}
        except Exception:
            pass
    role.permissions = perms_dict

    from django.utils.text import slugify as dj_slugify
    from django.db import IntegrityError as DjIntegrityError
    if not pk:
        base_slug = dj_slugify(role.name) or 'custom-role'
        candidate = base_slug[:55]
        suffix = 2
        while StaffRole.objects.filter(slug=candidate).exists():
            candidate = f'{base_slug[:50]}-{suffix}'
            suffix += 1
        role.slug = candidate

    try:
        role.save()
        messages.success(request, f'Role "{role.name}" saved.')
    except DjIntegrityError:
        messages.error(request, f'A role named "{role.name}" already exists.')
    return redirect('superuser:roles_list')


@superuser_only
@require_POST
def role_delete(request, pk):
    if not request.user.is_superuser:
        messages.error(request, 'Only superusers can delete roles.')
        return redirect('superuser:roles_list')
    role = get_object_or_404(StaffRole, pk=pk)
    if role.primary_staff.exists() or role.secondary_staff.exists():
        messages.error(request, f'Cannot delete "{role.name}" — staff members still hold this role.')
        return redirect('superuser:roles_list')
    role_name = role.name
    role.delete()
    ActivityLog.log(
        action='role_deleted',
        user=request.user,
        model_name='StaffRole',
        notes=f'Deleted role "{role_name}"',
    )
    messages.success(request, f'Role "{role_name}" deleted.')
    return redirect('superuser:roles_list')


# ── Task Management ───────────────────────────────────────

@staff_permission_required('can_view_tasks', 'can_manage_tasks')
def tasks_list(request):
    requesting_staff = _get_requesting_staff(request)

    qs = StaffTask.objects.select_related(
        'assigned_to__user', 'assigned_to__primary_role', 'assigned_by'
    ).order_by('-created_at')

    # Non-superuser: see only tasks assigned to staff they manage + their own
    if requesting_staff:
        manageable_ids = StaffMember.objects.filter(
            primary_role__level__gt=requesting_staff.hierarchy_level
        ).values_list('id', flat=True)
        qs = qs.filter(
            Q(assigned_to__in=manageable_ids) | Q(assigned_to=requesting_staff)
        )

    status_f   = request.GET.get('status', '')
    priority_f = request.GET.get('priority', '')
    assignee_f = request.GET.get('assignee', '')
    q          = request.GET.get('q', '')

    if status_f:
        qs = qs.filter(status=status_f)
    if priority_f:
        qs = qs.filter(priority=priority_f)
    if assignee_f:
        try:
            qs = qs.filter(assigned_to_id=int(assignee_f))
        except (TypeError, ValueError):
            pass
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))

    paginator = Paginator(qs, 25)
    page      = paginator.get_page(request.GET.get('page', 1))

    if requesting_staff:
        assignable_staff = StaffMember.objects.filter(
            primary_role__level__gt=requesting_staff.hierarchy_level
        ).select_related('user', 'primary_role')
    else:
        assignable_staff = StaffMember.objects.filter(
            status=StaffMember.STATUS_ACTIVE
        ).select_related('user', 'primary_role')

    # Quick stats
    all_tasks = StaffTask.objects.all() if not requesting_staff else \
                StaffTask.objects.filter(assigned_to__primary_role__level__gt=requesting_staff.hierarchy_level)

    stats = {
        'todo':        all_tasks.filter(status=StaffTask.STATUS_TODO).count(),
        'in_progress': all_tasks.filter(status=StaffTask.STATUS_IN_PROGRESS).count(),
        'review':      all_tasks.filter(status=StaffTask.STATUS_REVIEW).count(),
        'done':        all_tasks.filter(status=StaffTask.STATUS_DONE).count(),
        'overdue':     sum(1 for t in all_tasks if t.is_overdue),
    }

    return render(request, 'superuser/staff/tasks_list.html', {
        'tasks':           page,
        'stats':           stats,
        'assignable_staff': assignable_staff,
        'status_choices':  StaffTask.STATUS_CHOICES,
        'priority_choices': StaffTask.PRIORITY_CHOICES,
        'category_choices': StaffTask.CATEGORY_CHOICES,
        'status_f':        status_f,
        'priority_f':      priority_f,
        'assignee_f':      assignee_f,
        'q':               q,
        'requesting_staff': requesting_staff,
    })


@staff_permission_required('can_manage_tasks')
@require_POST
def task_save(request, pk=None):
    requesting_staff = _get_requesting_staff(request)

    if pk:
        task = get_object_or_404(StaffTask.objects.select_related('assigned_to__primary_role'), pk=pk)
        if requesting_staff and task.assigned_to_id != requesting_staff.pk and task.assigned_to.hierarchy_level <= requesting_staff.hierarchy_level:
            messages.error(request, 'You do not have permission to edit this task.')
            return redirect('superuser:tasks_list')
    else:
        task = StaffTask()

    assignee_id = request.POST.get('assigned_to')
    try:
        assignee = StaffMember.objects.select_related('primary_role').get(pk=assignee_id)
    except (StaffMember.DoesNotExist, TypeError, ValueError):
        messages.error(request, 'Invalid assignee.')
        return redirect('superuser:tasks_list')

    # Verify hierarchy permission using can_manage_tasks (not can_manage_staff)
    if requesting_staff and assignee.pk != requesting_staff.pk and assignee.hierarchy_level <= requesting_staff.hierarchy_level:
        messages.error(request, 'You cannot assign tasks to this staff member.')
        return redirect('superuser:tasks_list')

    title = request.POST.get('title', '').strip()
    if not title:
        messages.error(request, 'Task title is required.')
        return redirect('superuser:tasks_list')

    category = request.POST.get('category', 'other')
    priority = request.POST.get('priority', StaffTask.PRIORITY_MEDIUM)
    status = request.POST.get('status', StaffTask.STATUS_TODO)
    if category not in dict(StaffTask.CATEGORY_CHOICES):
        category = 'other'
    if priority not in dict(StaffTask.PRIORITY_CHOICES):
        priority = StaffTask.PRIORITY_MEDIUM
    if status not in dict(StaffTask.STATUS_CHOICES):
        status = StaffTask.STATUS_TODO

    due_raw = request.POST.get('due_date', '').strip()
    due_val = None
    if due_raw:
        try:
            due_val = _date.fromisoformat(due_raw)
        except ValueError:
            messages.error(request, 'Invalid due date format (use YYYY-MM-DD).')
            return redirect('superuser:tasks_list')

    task.title       = title[:200]
    task.description = request.POST.get('description', '')
    task.category    = category
    task.priority    = priority
    task.status      = status
    task.assigned_to = assignee
    task.assigned_by = request.user
    task.notes       = request.POST.get('notes', '')
    task.due_date    = due_val
    task.save()

    messages.success(request, f'Task "{task.title}" saved.')
    return redirect('superuser:tasks_list')


@staff_permission_required('can_view_tasks', 'can_manage_tasks')
@require_POST
def task_status_update(request, pk):
    """Quick AJAX-friendly status update."""
    requesting_staff = _get_requesting_staff(request)
    task = get_object_or_404(StaffTask.objects.select_related('assigned_to__primary_role'), pk=pk)
    can_manage = request.user.is_superuser or (requesting_staff and requesting_staff.has_perm_flag('can_manage_tasks'))
    if requesting_staff and task.assigned_to_id != requesting_staff.pk:
        if not can_manage or task.assigned_to.hierarchy_level <= requesting_staff.hierarchy_level:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': 'Permission denied.'}, status=403)
            messages.error(request, 'You do not have permission to update this task.')
            return redirect('superuser:tasks_list')
    new_status = request.POST.get('status')
    if new_status in dict(StaffTask.STATUS_CHOICES):
        task.status = new_status
        task.save(update_fields=['status', 'updated_at', 'started_at', 'completed_at'])
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': True, 'status': task.get_status_display()})
    return redirect('superuser:tasks_list')


@staff_permission_required('can_manage_tasks')
@require_POST
def task_delete(request, pk):
    requesting_staff = _get_requesting_staff(request)
    task = get_object_or_404(StaffTask.objects.select_related('assigned_to__primary_role'), pk=pk)
    if requesting_staff and task.assigned_to.hierarchy_level <= requesting_staff.hierarchy_level:
        messages.error(request, 'You do not have permission to delete this task.')
        return redirect('superuser:tasks_list')
    task.delete()
    messages.success(request, 'Task deleted.')
    return redirect('superuser:tasks_list')


@superuser_only
def error_monitoring_list(request):
    """Centralized Superuser Error Monitoring Dashboard."""
    from datetime import date as _date
    from django.core.paginator import Paginator
    from core.models import SystemErrorLog

    Library = _get_library_model()
    qs = SystemErrorLog.objects.select_related('library', 'user', 'resolved_by').all()

    code_filter = (request.GET.get('code') or '').strip()
    date_from = (request.GET.get('date_from') or '').strip()
    date_to = (request.GET.get('date_to') or '').strip()
    module_filter = (request.GET.get('module') or '').strip()
    library_filter = (request.GET.get('library') or '').strip()
    severity_filter = (request.GET.get('severity') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()
    q = (request.GET.get('q') or '').strip()

    if code_filter == '4xx':
        qs = qs.filter(status_code__gte=400, status_code__lt=500)
    elif code_filter == '5xx':
        qs = qs.filter(status_code__gte=500, status_code__lt=600)
    elif code_filter.isdigit():
        qs = qs.filter(status_code=int(code_filter))

    if date_from:
        try:
            qs = qs.filter(created_at__date__gte=_date.fromisoformat(date_from))
        except ValueError:
            pass
    if date_to:
        try:
            qs = qs.filter(created_at__date__lte=_date.fromisoformat(date_to))
        except ValueError:
            pass
    if module_filter:
        qs = qs.filter(module=module_filter)
    if library_filter.isdigit():
        qs = qs.filter(library_id=int(library_filter))
    if severity_filter:
        qs = qs.filter(severity=severity_filter)
    if status_filter:
        qs = qs.filter(status=status_filter)
    if q:
        qs = qs.filter(
            Q(error_id__icontains=q)
            | Q(error_type__icontains=q)
            | Q(message__icontains=q)
            | Q(url__icontains=q)
            | Q(request_id__icontains=q)
        )

    today = timezone.localdate()
    all_errors = SystemErrorLog.objects
    stats = {
        'total': all_errors.count(),
        'errors_4xx': all_errors.filter(status_code__gte=400, status_code__lt=500).count(),
        'errors_5xx': all_errors.filter(status_code__gte=500).count(),
        'today': all_errors.filter(created_at__date=today).count(),
        'unresolved': all_errors.filter(
            status__in=(SystemErrorLog.STATUS_NEW, SystemErrorLog.STATUS_INVESTIGATING)
        ).count(),
        'critical': all_errors.filter(
            severity=SystemErrorLog.SEVERITY_CRITICAL,
            status__in=(SystemErrorLog.STATUS_NEW, SystemErrorLog.STATUS_INVESTIGATING),
        ).count(),
    }

    paginator = Paginator(qs.order_by('-created_at'), 25)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    modules = list(
        SystemErrorLog.objects.exclude(module='')
        .values_list('module', flat=True)
        .distinct()
        .order_by('module')
    )
    libraries = Library.objects.order_by('library_name').only('id', 'library_name')

    return render(request, 'superuser/errors/list.html', {
        'stats': stats,
        'errors': page_obj,
        'page_obj': page_obj,
        'modules': modules,
        'libraries': libraries,
        'severity_choices': SystemErrorLog.SEVERITY_CHOICES,
        'status_choices': SystemErrorLog.STATUS_CHOICES,
        'filters': {
            'code': code_filter,
            'date_from': date_from,
            'date_to': date_to,
            'module': module_filter,
            'library': library_filter,
            'severity': severity_filter,
            'status': status_filter,
            'q': q,
        },
    })


@superuser_only
def error_monitoring_detail(request, pk):
    """Inspect a logged error, related history, and update resolution status/notes."""
    from core.models import SystemErrorLog

    entry = get_object_or_404(
        SystemErrorLog.objects.select_related('library', 'user', 'resolved_by'),
        pk=pk,
    )

    if request.method == 'POST':
        new_status = (request.POST.get('status') or '').strip()
        notes = (request.POST.get('resolution_notes') or '').strip()
        valid_statuses = dict(SystemErrorLog.STATUS_CHOICES)
        if new_status in valid_statuses:
            entry.status = new_status
            entry.resolution_notes = notes
            if new_status in (SystemErrorLog.STATUS_RESOLVED, SystemErrorLog.STATUS_IGNORED):
                entry.resolved_by = request.user
                entry.resolved_at = timezone.now()
            else:
                entry.resolved_by = None
                entry.resolved_at = None
            entry.save(update_fields=[
                'status', 'resolution_notes', 'resolved_by', 'resolved_at', 'updated_at'
            ])
            ActivityLog.log(
                action='error_status_updated',
                model_name='SystemErrorLog',
                object_id=entry.pk,
                user=request.user,
                notes=f'{entry.error_id} marked {new_status}',
            )
            messages.success(request, f'{entry.error_id} updated to {entry.get_status_display()}.')
        return redirect('superuser:error_monitoring_detail', pk=entry.pk)

    related_history = (
        SystemErrorLog.objects.filter(error_type=entry.error_type, module=entry.module)
        .exclude(pk=entry.pk)
        .order_by('-created_at')[:10]
    )
    return render(request, 'superuser/errors/detail.html', {
        'entry': entry,
        'related_history': related_history,
        'status_choices': SystemErrorLog.STATUS_CHOICES,
    })
