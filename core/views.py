# core/views.py

from django.shortcuts import render
from django.contrib import messages
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.conf import settings


# ─────────────────────────────────────────────────────────────────────────────
# Contact form fields and their validation rules
# ─────────────────────────────────────────────────────────────────────────────

SUBJECT_CHOICES = {
    "general", "sales", "support", "feature", "bug", "partnership"
}

def _validate_contact_form(data: dict) -> dict:
    """
    Validate all contact form fields.
    Returns a dict of field -> error message for any invalid fields.
    """
    errors = {}

    name = data.get("name", "").strip()
    if not name:
        errors["name"] = "Full name is required."
    elif len(name) < 2:
        errors["name"] = "Name must be at least 2 characters."

    email = data.get("email", "").strip()
    if not email:
        errors["email"] = "Email address is required."
    else:
        try:
            validate_email(email)
        except ValidationError:
            errors["email"] = "Enter a valid email address."

    phone = data.get("phone", "").strip()
    if phone and not all(c in "+0123456789 -(). " for c in phone):
        errors["phone"] = "Enter a valid phone number."

    subject = data.get("subject", "").strip()
    if not subject:
        errors["subject"] = "Please select a subject."
    elif subject not in SUBJECT_CHOICES:
        errors["subject"] = "Invalid subject selected."

    message = data.get("message", "").strip()
    if not message:
        errors["message"] = "Message cannot be empty."
    elif len(message) < 10:
        errors["message"] = "Message must be at least 10 characters."

    return errors


def _save_contact_submission(data: dict) -> None:
    """
    Persist a contact submission for review in the Company Access enquiries inbox.
    """
    from core.models import ContactMessage
    return ContactMessage.objects.create(
        name=data["name"].strip(),
        email=data["email"].strip(),
        phone=data.get("phone", "").strip(),
        organization=data.get("organization", "").strip(),
        subject=data.get("subject", "").strip(),
        message=data["message"].strip(),
    )



def _get_home_stats() -> dict:
    """
    Query live counts from the database for the home page stats section.

    Returns a dict with:
        total_books      – total BookCopy records (physical copies) across all libraries
        total_libraries  – total registered Library instances
        total_members    – total Member records across all libraries

    Each value is formatted with commas (e.g. "10,000+") and falls back
    gracefully to "—" if the app/model is not yet installed.
    """
    stats = {
        "total_books":     "—",
        "total_libraries": "—",
        "total_members":   "—",
    }

    # ── Book count — physical copies (books_bookcopy table) ──────────
    # BookCopy has one row per physical copy (available/borrowed/lost/damaged)
    # This gives the true "books managed" count, not just unique titles.
    try:
        from books.models import BookCopy
        count = BookCopy.objects.count()
        stats["total_books"] = f"{count:,}+"
    except Exception:
        pass

    # ── Library count (accounts.Library) ─────────────────────────────
    try:
        from accounts.models import Library
        count = Library.objects.count()
        stats["total_libraries"] = f"{count:,}+"
    except Exception:
        pass

    # ── Member count — all roles (student + teacher + general) ───────
    # Member.ROLE_CHOICES = "student", "teacher", "general"
    try:
        from members.models import Member
        count = Member.objects.count()  # all roles combined
        stats["total_members"] = f"{count:,}+"
    except Exception:
        try:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            count = User.objects.filter(library__isnull=False).count()
            stats["total_members"] = f"{count:,}+"
        except Exception:
            pass

    return stats

def _get_active_plan():
    try:
        from subscriptions.models import Plan
        return Plan.objects.filter(is_active=True, is_draft=False).order_by("display_order", "price")
    except Exception:
        return []
def home(request):
    stats = _get_home_stats()
    return render(request, 'core/home.html', {"stats": stats})


def about(request):
    return render(request, 'core/about.html')


def features(request):
    return render(request, 'core/features.html')


def pricing(request):
    plans = _get_active_plan()
    return render(request, 'core/pricing.html',{"plans":plans})


def faq(request):
    return render(request, 'core/faq.html')


def contact(request):
    if request.method == "POST":
        data = {
            "name":         request.POST.get("name", ""),
            "email":        request.POST.get("email", ""),
            "phone":        request.POST.get("phone", ""),
            "organization": request.POST.get("organization", ""),
            "subject":      request.POST.get("subject", ""),
            "message":      request.POST.get("message", ""),
        }

        errors = _validate_contact_form(data)

        if errors:
            # Re-render form with errors and pre-filled values
            return render(request, "core/contact.html", {
                "errors":    errors,
                "form_data": data,
            })

        try:
            _save_contact_submission(data)
        except Exception:
            import logging
            logging.getLogger("core.views").exception("Could not save contact enquiry")
            return render(request, "core/contact.html", {
                "errors": {"form": "We couldn't save your message right now. Please try again."},
                "form_data": data,
            }, status=500)

        messages.success(
            request,
            "Your enquiry has been received. Our team will review it and get back to you."
        )

        return render(request, "core/contact.html", {"form_submitted": True})

    # GET — render blank form
    return render(request, "core/contact.html")


def privacy(request):
    return render(request, 'core/privacy.html')


def terms(request):
    return render(request, 'core/terms.html')


def site_logo_view(request):
    """Serve uploaded custom application logo or fallback to static logo2.png."""
    import os
    from django.http import HttpResponse
    from .models import SiteSettings

    try:
        cfg = SiteSettings.get_solo()
        if cfg.site_logo:
            resp = HttpResponse(bytes(cfg.site_logo), content_type=cfg.site_logo_mime or "image/png")
            resp["Cache-Control"] = "no-cache, must-revalidate"
            resp["X-Content-Type-Options"] = "nosniff"
            return resp
    except Exception:
        pass

    default_path = os.path.join(settings.BASE_DIR, "static", "assets", "img", "logo2.png")
    with open(default_path, "rb") as f:
        resp = HttpResponse(f.read(), content_type="image/png")
        resp["Cache-Control"] = "no-cache, must-revalidate"
        resp["X-Content-Type-Options"] = "nosniff"
        return resp


# ─────────────────────────────────────────────────────────────────────────────
# Google Drive Personal & Institutional Backup Views
# ─────────────────────────────────────────────────────────────────────────────

def _gdrive_return_url(request) -> str:
    if hasattr(request.user, "member_profile"):
        from django.urls import reverse
        return reverse("portal:drive_backup")
    from django.urls import reverse
    return reverse("accounts:settings")


def _require_gdrive_eligible(request):
    from django.shortcuts import redirect
    from core.gdrive_backup import is_drive_backup_eligible

    if not is_drive_backup_eligible(request.user):
        messages.error(request, "Google Drive backup is available only for Library Admins, Students, Teachers, and Members.")
        if request.user.is_superuser or hasattr(request.user, "staff_profile"):
            return redirect("superuser:dashboard")
        return redirect("home")
    return None


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
def gdrive_connect(request):
    """Redirect eligible user to Google OAuth2 consent screen (drive.file scope)."""
    import secrets
    from django.shortcuts import redirect
    from core.gdrive_backup import build_google_authorize_url, oauth_is_configured
    from core.security import is_safe_redirect_url

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    nxt = (request.GET.get("next") or "").strip()
    return_url = nxt if is_safe_redirect_url(request, nxt) else _gdrive_return_url(request)

    if not oauth_is_configured():
        messages.error(
            request,
            "Google Drive OAuth is not configured yet. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env (or download your Backup ZIP directly).",
        )
        return redirect(return_url)

    state = secrets.token_urlsafe(24)
    request.session["gdrive_oauth_state"] = state
    request.session["gdrive_oauth_next"] = return_url
    return redirect(build_google_authorize_url(request, request.user, state))


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
def gdrive_callback(request):
    """OAuth2 callback: verify state, save encrypted tokens, create folder, and sync initial backup."""
    from datetime import timedelta
    from django.shortcuts import redirect
    from django.utils import timezone
    from core.gdrive_backup import (
        exchange_google_code,
        get_target_drive_folder_name,
        resolve_redirect_uri,
        sync_user_backup_to_drive,
    )
    from core.models import GoogleDriveBackupConnection
    from core.security import is_safe_redirect_url

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    raw_next = request.session.pop("gdrive_oauth_next", "")
    return_url = raw_next if is_safe_redirect_url(request, raw_next) else _gdrive_return_url(request)

    expected_state = request.session.pop("gdrive_oauth_state", "")
    got_state = (request.GET.get("state") or "").strip()
    if not expected_state or not got_state or expected_state != got_state:
        messages.error(request, "Invalid Google Drive OAuth state. Please try connecting again.")
        return redirect(return_url)

    if request.GET.get("error"):
        messages.warning(request, f"Google Drive connection cancelled: {request.GET.get('error')}")
        return redirect(return_url)

    code = (request.GET.get("code") or "").strip()
    if not code:
        messages.error(request, "Missing Google authorization code.")
        return redirect(return_url)

    try:
        tokens = exchange_google_code(code, resolve_redirect_uri(request))
        access_tok = tokens.get("access_token") or ""
        refresh_tok = tokens.get("refresh_token") or ""
        expires_in = int(tokens.get("expires_in") or 3600)
        google_email = tokens.get("email") or ""

        conn, _ = GoogleDriveBackupConnection.objects.get_or_create(user=request.user)
        if access_tok:
            conn.access_token = access_tok
        if refresh_tok:
            conn.refresh_token = refresh_tok
        if google_email:
            conn.google_email = google_email
        conn.token_expires_at = timezone.now() + timedelta(seconds=expires_in)
        conn.drive_folder_name = get_target_drive_folder_name(request.user)
        conn.save()

        ok, msg = sync_user_backup_to_drive(request.user)
        if ok:
            messages.success(request, f"Google Drive connected! {msg}")
        else:
            messages.warning(request, f"Google Drive connected, but initial sync reported: {msg}")
    except Exception as exc:
        messages.error(request, f"Could not connect Google Drive: {exc}")

    return redirect(return_url)


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
@__import__("django.views.decorators.http", fromlist=["require_POST"]).require_POST
def gdrive_sync_now(request):
    """Trigger an immediate backup upload to the user's Google Drive folder."""
    from django.shortcuts import redirect
    from core.gdrive_backup import sync_user_backup_to_drive

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    ok, msg = sync_user_backup_to_drive(request.user)
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect(_gdrive_return_url(request))


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
@__import__("django.views.decorators.http", fromlist=["require_POST"]).require_POST
def gdrive_toggle_auto(request):
    """Toggle auto_sync_enabled for the user's Google Drive backup."""
    from django.shortcuts import redirect
    from core.models import GoogleDriveBackupConnection

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    conn = GoogleDriveBackupConnection.objects.filter(user=request.user).first()
    if conn:
        conn.auto_sync_enabled = not conn.auto_sync_enabled
        conn.save(update_fields=["auto_sync_enabled", "updated_at"])
        state_lbl = "enabled" if conn.auto_sync_enabled else "paused"
        messages.success(request, f"Google Drive auto-sync {state_lbl}.")
    return redirect(_gdrive_return_url(request))


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
@__import__("django.views.decorators.http", fromlist=["require_POST"]).require_POST
def gdrive_disconnect(request):
    """Disconnect Google Drive backup for the current user."""
    from django.shortcuts import redirect
    from core.models import GoogleDriveBackupConnection

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    GoogleDriveBackupConnection.objects.filter(user=request.user).delete()
    messages.info(request, "Google Drive backup disconnected. Existing files in your Drive remain safe.")
    return redirect(_gdrive_return_url(request))


@__import__("django.contrib.auth.decorators", fromlist=["login_required"]).login_required
def gdrive_download_zip(request):
    """Download the exact backup ZIP archive locally (for Admin or Portal Member)."""
    from django.http import HttpResponse
    from core.gdrive_backup import build_backup_zip_for_user

    guard = _require_gdrive_eligible(request)
    if guard:
        return guard

    zip_bytes, zip_name = build_backup_zip_for_user(request.user)
    resp = HttpResponse(zip_bytes, content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="{zip_name}"'
    return resp
