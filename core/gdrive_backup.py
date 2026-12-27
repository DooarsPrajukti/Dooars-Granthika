"""
core/gdrive_backup.py
─────────────────────
Per-user Google Drive OAuth2 & automated backup service for Dooars Granthika.

• Eligible roles: Library Admins, Students, Teachers, and General Members.
• Excluded roles: Superusers and Company Staff (handled by server-side DB backups).
• Folder naming:
    - Library Admin:  "Dooars-Granthika - <Institution / Library Name>"
    - Member Portal:  "Dooars-Granthika - <Member Full Name> (<Member ID>)"
• Uploads readable individual files (CSV, JSON, PDF) plus a full backup ZIP
  using Google Drive API v3 (`drive.file` scope) via `requests`.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import sys
import threading
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import GoogleDriveBackupConnection
from core.security import safe_spreadsheet_cell, sanitize_filename

logger = logging.getLogger("core.gdrive_backup")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
GOOGLE_DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
GOOGLE_DRIVE_SCOPES = "openid email https://www.googleapis.com/auth/drive.file"


# ─────────────────────────────────────────────────────────────────────────────
# Eligibility & Folder Naming
# ─────────────────────────────────────────────────────────────────────────────

def is_drive_backup_eligible(user) -> bool:
    """Only Library Admins and Portal Members (Student/Teacher/General) are eligible."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or hasattr(user, "staff_profile"):
        return False
    return hasattr(user, "library") or hasattr(user, "member_profile")


def _clean_folder_segment(raw: str, fallback: str) -> str:
    cleaned = " ".join((raw or "").replace("/", "-").replace("\\", "-").split())
    return (cleaned[:95] if cleaned else fallback)


def get_target_drive_folder_name(user) -> str:
    """
    Build the required Google Drive folder name:
      - Admin:  "Dooars-Granthika - <Institution or Library Name>"
      - Member: "Dooars-Granthika - <Member Full Name> (<Member ID>)"
    """
    if hasattr(user, "library"):
        lib = user.library
        inst = (getattr(lib, "library_name", "") or getattr(lib, "institute_name", "") or "").strip()
        if getattr(lib, "institute_name", "").strip() and getattr(lib, "library_name", "").strip():
            inst = lib.library_name.strip()
        seg = _clean_folder_segment(inst, user.username)
        return f"Dooars-Granthika - {seg}"

    if hasattr(user, "member_profile"):
        m = user.member_profile
        full_name = _clean_folder_segment(m.full_name, user.username)
        mid = _clean_folder_segment(m.member_id, "")
        if mid:
            return f"Dooars-Granthika - {full_name} ({mid})"
        return f"Dooars-Granthika - {full_name}"

    return f"Dooars-Granthika - {_clean_folder_segment(user.username, 'User')}"


# ─────────────────────────────────────────────────────────────────────────────
# Serialization Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _json_bytes(obj) -> bytes:
    def _default(v):
        if isinstance(v, Decimal):
            return str(v)
        if hasattr(v, "isoformat"):
            return v.isoformat()
        return str(v)

    return json.dumps(obj, indent=2, ensure_ascii=False, default=_default).encode("utf-8")


def _csv_bytes(headers: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([safe_spreadsheet_cell(c) for c in row])
    return buf.getvalue().encode("utf-8-sig")


def _zip_files(files: list[tuple[str, str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, _mime, data in files:
            zf.writestr(fname, data)
    return buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# Backup Payload Builders
# ─────────────────────────────────────────────────────────────────────────────

def build_admin_backup_files(library) -> list[tuple[str, str, bytes]]:
    """Build complete institutional backup files (CSV, JSON, and full ZIP) for Library Admin."""
    from books.models import Book, StockAudit
    from finance.models import BookPurchase, Expense, Fine, Payment, Vendor
    from members.models import (
        Member,
        MemberApplication,
        MemberRegistrationRequest,
        MemberRenewalRequest,
    )
    from transactions.models import Transaction

    owner = library.user
    exported_at = timezone.now().isoformat()

    # 1. Library Profile
    profile_data = {
        "exported_at": exported_at,
        "library_code": library.library_code,
        "library_name": library.library_name,
        "institute_name": library.institute_name,
        "institute_type": library.institute_type,
        "institute_email": library.institute_email,
        "phone_number": library.phone_number,
        "address": library.address,
        "district": library.district,
        "state": library.state,
        "country": library.country,
    }

    # 2. Books & Copies
    books = list(Book.objects.filter(owner=owner).select_related("category").prefetch_related("copies"))
    book_rows = []
    book_json = []
    for b in books:
        copies_data = [
            {"copy_id": c.copy_id, "copy_number": c.copy_number, "status": c.status}
            for c in b.copies.all()
        ]
        cat_name = b.category.name if b.category else ""
        book_rows.append([
            b.title, b.author, b.isbn, cat_name, b.publisher,
            b.publication_year or "", b.language, b.edition,
            b.shelf_location, b.copy_count, b.available_copy_count,
            str(b.price) if b.price is not None else "",
        ])
        book_json.append({
            "title": b.title, "author": b.author, "isbn": b.isbn, "category": cat_name,
            "publisher": b.publisher, "publication_year": b.publication_year,
            "language": b.language, "edition": b.edition, "shelf_location": b.shelf_location,
            "price": b.price, "copies": copies_data,
        })

    # 3. Members / Registrations
    members = list(
        Member.objects.filter(owner=owner)
        .select_related("department", "course", "year", "semester")
        .order_by("member_id")
    )
    mem_rows = []
    mem_json = []
    for m in members:
        dept = m.department.name if m.department else ""
        course = m.course.name if m.course else ""
        yr = m.year.name if m.year else ""
        sem = m.semester.name if m.semester else ""
        mem_rows.append([
            m.member_id, m.full_name, m.get_role_display(), m.email, m.phone,
            m.date_of_birth.isoformat() if m.date_of_birth else "",
            m.get_gender_display(), dept, course, yr, sem,
            m.roll_number or "", m.admission_year or "", m.status, m.clearance_status,
            m.date_joined.strftime("%Y-%m-%d") if m.date_joined else "",
        ])
        mem_json.append({
            "member_id": m.member_id, "full_name": m.full_name, "role": m.role,
            "email": m.email, "phone": m.phone, "date_of_birth": m.date_of_birth,
            "gender": m.gender, "department": dept, "course": course, "year": yr,
            "semester": sem, "roll_number": m.roll_number, "admission_year": m.admission_year,
            "status": m.status, "clearance_status": m.clearance_status,
            "clearance_date": m.clearance_date, "retired_at": m.retired_at,
            "date_joined": m.date_joined,
        })

    # 4. Transactions
    txns = list(
        Transaction.objects.for_library(library)
        .select_related("member", "book", "book_copy")
        .order_by("-issue_date", "-created_at")
    )
    txn_rows = []
    txn_json = []
    for t in txns:
        copy_id = t.book_copy.copy_id if t.book_copy else ""
        txn_rows.append([
            t.transaction_id, t.member.member_id, t.member.full_name,
            t.book.title, copy_id, t.issue_date, t.due_date,
            t.return_date or "", t.status, t.renewal_count,
            str(t.fine_amount), "Yes" if t.fine_paid else "No",
        ])
        txn_json.append({
            "transaction_id": t.transaction_id, "member_id": t.member.member_id,
            "member_name": t.member.full_name, "book_title": t.book.title,
            "copy_id": copy_id, "issue_date": t.issue_date, "due_date": t.due_date,
            "return_date": t.return_date, "lost_date": t.lost_date, "status": t.status,
            "renewal_count": t.renewal_count, "fine_amount": t.fine_amount,
            "damage_charge": t.damage_charge, "fine_paid": t.fine_paid,
        })

    # 5. Finance Ledger (Fines, Payments, Expenses, Vendors, Purchases)
    fines = list(Fine.objects.for_library(library).select_related("transaction"))
    payments = list(Payment.objects.filter(library=library).select_related("fine"))
    expenses = list(Expense.objects.filter(library=library))
    vendors = list(Vendor.objects.filter(library=library))
    purchases = list(BookPurchase.objects.filter(library=library).select_related("vendor"))

    fin_rows = []
    for p in payments:
        fin_rows.append([
            "Payment", p.receipt_number, p.transaction_date.strftime("%Y-%m-%d"),
            p.member_name, p.get_method_display(), p.status, str(p.amount),
        ])
    for e in expenses:
        fin_rows.append([
            "Expense", e.get_category_display() or "General", e.date.isoformat(),
            e.description, "Expense", "recorded", str(e.amount),
        ])
    fin_json = {
        "fines": [
            {
                "fine_id": f.fine_id, "fine_type": f.fine_type, "amount": f.amount,
                "status": f.status, "member_id": f.member_id_snapshot,
                "member_name": f.member_name, "book_title": f.book_title,
                "paid_date": f.paid_date,
            }
            for f in fines
        ],
        "payments": [
            {
                "receipt_number": p.receipt_number, "amount": p.amount,
                "method": p.method, "status": p.status, "date": p.transaction_date,
                "member_name": p.member_name, "gateway_payment_id": p.gateway_payment_id,
            }
            for p in payments
        ],
        "expenses": [
            {
                "date": e.date, "description": e.description, "category": e.category,
                "amount": e.amount, "recorded_by": e.recorded_by,
            }
            for e in expenses
        ],
        "vendors": [{"name": v.name, "phone": v.phone, "email": v.email, "gstin": v.gstin} for v in vendors],
        "book_purchases": [
            {
                "title": bp.title_snapshot, "vendor": bp.vendor.name if bp.vendor else "",
                "invoice": bp.invoice_number, "date": bp.purchase_date,
                "quantity": bp.quantity, "total_amount": bp.total_amount,
                "payment_status": bp.payment_status,
            }
            for bp in purchases
        ],
    }

    # 6. Audits & Clearances
    audits = list(StockAudit.objects.filter(owner=owner).order_by("-started_at")[:25])
    audit_json = {
        "stock_audits": [
            {
                "title": a.title, "shelf_filter": a.shelf_filter, "status": a.status,
                "total_items": a.total_items, "verified_count": a.verified_count,
                "missing_count": a.missing_count, "started_at": a.started_at,
                "completed_at": a.completed_at,
            }
            for a in audits
        ],
        "cleared_members": [
            {
                "member_id": m.member_id, "full_name": m.full_name,
                "clearance_date": m.clearance_date, "status": m.status,
            }
            for m in members if m.clearance_status == "cleared"
        ],
    }

    base_files = [
        ("library_profile.json", "application/json", _json_bytes(profile_data)),
        ("books_catalog.csv", "text/csv", _csv_bytes(
            ["Title", "Author", "ISBN", "Category", "Publisher", "Year", "Language", "Edition", "Shelf", "Total Copies", "Available", "Price"],
            book_rows,
        )),
        ("books_catalog.json", "application/json", _json_bytes(book_json)),
        ("members_directory.csv", "text/csv", _csv_bytes(
            ["Member ID", "Full Name", "Role", "Email", "Phone", "DOB", "Gender", "Department", "Course", "Year", "Semester", "Roll/Emp ID", "Admission Year", "Status", "Clearance", "Joined"],
            mem_rows,
        )),
        ("members_directory.json", "application/json", _json_bytes(mem_json)),
        ("transactions_history.csv", "text/csv", _csv_bytes(
            ["Transaction ID", "Member ID", "Member Name", "Book Title", "Copy ID", "Issue Date", "Due Date", "Return Date", "Status", "Renewals", "Fine", "Fine Paid"],
            txn_rows,
        )),
        ("transactions_history.json", "application/json", _json_bytes(txn_json)),
        ("finance_ledger.csv", "text/csv", _csv_bytes(
            ["Entry Type", "Reference", "Date", "Description / Member", "Method / Category", "Status", "Amount"],
            fin_rows,
        )),
        ("finance_ledger.json", "application/json", _json_bytes(fin_json)),
        ("stock_audits_and_clearances.json", "application/json", _json_bytes(audit_json)),
        ("registrations_and_applications.json", "application/json", _json_bytes({
            "self_registrations": [
                {
                    "request_code": r.request_code,
                    "full_name": r.full_name,
                    "email": r.email,
                    "phone": r.phone,
                    "status": r.status,
                    "payment_status": r.payment_status,
                    "fee_amount": r.fee_amount,
                    "created_at": r.created_at,
                }
                for r in MemberRegistrationRequest.objects.filter(library=library).order_by("-created_at")
            ],
            "member_applications": [
                {
                    "application_number": a.application_number,
                    "category": a.category,
                    "full_name": a.full_name,
                    "email": a.email,
                    "phone": a.phone,
                    "status": a.status,
                    "submitted_at": a.submitted_at,
                }
                for a in MemberApplication.objects.filter(library=library).order_by("-submitted_at")
            ],
            "renewal_requests": [
                {
                    "request_code": rn.request_code,
                    "member_id": rn.member.member_id if rn.member_id else "",
                    "billing_months": rn.billing_months,
                    "fee_amount": rn.fee_amount,
                    "payment_status": rn.payment_status,
                    "status": rn.status,
                    "created_at": rn.created_at,
                }
                for rn in MemberRenewalRequest.objects.filter(library=library).select_related("member").order_by("-created_at")
            ],
        })),
    ]

    zip_name = sanitize_filename(
        f"Dooars-Granthika_Admin_Backup_{date.today():%Y%m%d}.zip",
        default="admin_backup.zip",
    )
    base_files.append((zip_name, "application/zip", _zip_files(base_files)))
    return base_files


def build_member_backup_files(member, library) -> list[tuple[str, str, bytes]]:
    """Build personal backup files (Registration, Transactions, Fines, ID Card, Clearance PDF, ZIP)."""
    from finance.models import Fine, Payment
    from portal.models import BookAcquisitionRequest, BookPreBooking, BookReview, ClearanceRequest
    from transactions.models import Transaction

    reg_data = {
        "exported_at": timezone.now().isoformat(),
        "library_name": library.library_name,
        "institute_name": library.institute_name,
        "member_id": member.member_id,
        "full_name": member.full_name,
        "role": member.get_role_display(),
        "email": member.email,
        "phone": member.phone,
        "date_of_birth": member.date_of_birth,
        "gender": member.get_gender_display(),
        "address": member.address,
        "department": member.department.name if member.department else "",
        "course": member.course.name if member.course else "",
        "year": member.year.name if member.year else "",
        "semester": member.semester.name if member.semester else "",
        "roll_or_employee_id": member.roll_number,
        "admission_year": member.admission_year,
        "status": member.status,
        "clearance_status": member.clearance_status,
        "clearance_date": member.clearance_date,
        "date_joined": member.date_joined,
    }

    txns = list(
        Transaction.objects.for_library(library)
        .filter(member=member)
        .select_related("book", "book_copy")
        .order_by("-issue_date", "-created_at")
    )
    txn_rows = []
    txn_json = []
    for t in txns:
        copy_id = t.book_copy.copy_id if t.book_copy else ""
        txn_rows.append([
            t.transaction_id, t.book.title, t.book.author, copy_id,
            t.issue_date, t.due_date, t.return_date or "", t.status,
            t.renewal_count, str(t.fine_amount), "Yes" if t.fine_paid else "No",
        ])
        txn_json.append({
            "transaction_id": t.transaction_id, "book_title": t.book.title,
            "author": t.book.author, "copy_id": copy_id,
            "issue_date": t.issue_date, "due_date": t.due_date,
            "return_date": t.return_date, "status": t.status,
            "renewal_count": t.renewal_count, "fine_amount": t.fine_amount,
            "fine_paid": t.fine_paid,
        })

    fines = list(Fine.objects.for_library(library).filter(transaction__member=member))
    payments = list(Payment.objects.filter(library=library, fine__transaction__member=member))
    fine_rows = []
    for f in fines:
        fine_rows.append([
            "Fine", f.fine_id, f.book_title, f.get_fine_type_display(),
            f.status, str(f.amount), f.paid_date or "",
        ])
    for p in payments:
        fine_rows.append([
            "Payment", p.receipt_number, p.book_title, p.get_method_display(),
            p.status, str(p.amount), p.transaction_date.strftime("%Y-%m-%d"),
        ])

    activity_json = {
        "prebookings": [
            {
                "book": pb.book.title, "status": pb.status,
                "created_at": pb.created_at, "expires_at": pb.expires_at,
            }
            for pb in BookPreBooking.objects.filter(library=library, member=member).select_related("book")
        ],
        "clearance_requests": [
            {
                "reason": cr.reason, "status": cr.status,
                "notes": cr.notes, "created_at": cr.created_at,
            }
            for cr in ClearanceRequest.objects.filter(library=library, member=member)
        ],
        "book_requests": [
            {
                "title": br.title, "author": br.author,
                "status": br.status, "admin_note": br.admin_note,
            }
            for br in BookAcquisitionRequest.objects.filter(library=library, member=member)
        ],
        "reviews": [
            {"book": rv.book.title, "rating": rv.rating, "review_text": rv.review_text}
            for rv in BookReview.objects.filter(library=library, member=member).select_related("book")
        ],
    }

    files: list[tuple[str, str, bytes]] = [
        ("registration_profile.json", "application/json", _json_bytes(reg_data)),
        ("transactions_and_loans.csv", "text/csv", _csv_bytes(
            ["Transaction ID", "Book Title", "Author", "Copy ID", "Issue Date", "Due Date", "Return Date", "Status", "Renewals", "Fine", "Fine Paid"],
            txn_rows,
        )),
        ("transactions_and_loans.json", "application/json", _json_bytes(txn_json)),
        ("fines_and_payments.csv", "text/csv", _csv_bytes(
            ["Record Type", "Reference / ID", "Book", "Type / Method", "Status", "Amount", "Date"],
            fine_rows,
        )),
        ("prebookings_and_requests.json", "application/json", _json_bytes(activity_json)),
    ]

    try:
        from members.id_card import build_member_card_asset, resolve_requested_card_type
        _, card_allowed, _ = resolve_requested_card_type(library, None)
        if card_allowed:
            card_bytes, card_filename, card_mime = build_member_card_asset(member, library=library)
            ext = ".png" if card_mime == "image/png" or card_filename.lower().endswith(".png") else ".pdf"
            files.append((f"library_id_card{ext}", card_mime, card_bytes))
    except Exception:
        pass

    if member.clearance_status == "cleared":
        try:
            from members.clearance_certificate import build_clearance_pdf
            clr_pdf, _ = build_clearance_pdf(member, library=library)
            files.append(("clearance_certificate.pdf", "application/pdf", clr_pdf))
        except Exception:
            pass

    zip_name = sanitize_filename(
        f"Dooars-Granthika_{member.member_id}_Backup_{date.today():%Y%m%d}.zip",
        default="member_backup.zip",
    )
    files.append((zip_name, "application/zip", _zip_files(files)))
    return files


def build_backup_files_for_user(user) -> list[tuple[str, str, bytes]]:
    """Return the backup file list for either a Library Admin or a Portal Member."""
    if hasattr(user, "library"):
        return build_admin_backup_files(user.library)
    if hasattr(user, "member_profile"):
        member = user.member_profile
        return build_member_backup_files(member, member.owner.library)
    raise ValueError("User is not eligible for personal/library Google Drive backup.")


def build_backup_zip_for_user(user) -> tuple[bytes, str]:
    """Return (zip_bytes, zip_filename) for direct download or backup."""
    files = build_backup_files_for_user(user)
    zip_entry = files[-1]
    return zip_entry[2], zip_entry[0]


# ─────────────────────────────────────────────────────────────────────────────
# Google OAuth2 & Drive API v3 Client
# ─────────────────────────────────────────────────────────────────────────────

def oauth_is_configured() -> bool:
    return bool(
        getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "")
        and getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "")
    )


def resolve_redirect_uri(request) -> str:
    configured = getattr(settings, "GOOGLE_OAUTH_REDIRECT_URI", "").strip()
    if configured:
        return configured
    return request.build_absolute_uri(reverse("gdrive_callback"))


def build_google_authorize_url(request, user, state: str) -> str:
    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": resolve_redirect_uri(request),
        "response_type": "code",
        "scope": GOOGLE_DRIVE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    hint_email = (getattr(user, "email", "") or "").strip()
    if not hint_email and hasattr(user, "member_profile"):
        hint_email = (user.member_profile.email or "").strip()
    if not hint_email and hasattr(user, "library"):
        hint_email = (user.library.institute_email or "").strip()
    if hint_email:
        params["login_hint"] = hint_email
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_google_code(code: str, redirect_uri: str) -> dict:
    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    resp.raise_for_status()
    tokens = resp.json()
    access_token = tokens.get("access_token", "")
    google_email = ""
    if access_token:
        try:
            ui = requests.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=15,
            )
            if ui.ok:
                google_email = (ui.json().get("email") or "").strip()
        except Exception:
            pass
    tokens["email"] = google_email
    return tokens


def ensure_valid_access_token(conn: GoogleDriveBackupConnection) -> str:
    now = timezone.now()
    if conn.access_token and conn.token_expires_at and conn.token_expires_at > now + timedelta(minutes=2):
        return conn.access_token

    if not conn.refresh_token:
        if conn.access_token:
            return conn.access_token
        raise RuntimeError("Google Drive refresh token is missing. Please reconnect Google Drive.")

    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "refresh_token": conn.refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    new_access = data.get("access_token") or ""
    if not new_access:
        raise RuntimeError("Google OAuth token refresh did not return an access token.")
    expires_in = int(data.get("expires_in") or 3600)
    conn.access_token = new_access
    conn.token_expires_at = now + timedelta(seconds=expires_in)
    conn.save(update_fields=["_access_token_enc", "token_expires_at", "updated_at"])
    return new_access


def ensure_drive_folder(access_token: str, folder_name: str, existing_folder_id: str = "") -> str:
    headers = {"Authorization": f"Bearer {access_token}"}

    if existing_folder_id:
        check = requests.get(
            f"{GOOGLE_DRIVE_FILES_URL}/{existing_folder_id}",
            headers=headers,
            params={"fields": "id,name,trashed"},
            timeout=15,
        )
        if check.ok and not check.json().get("trashed"):
            if check.json().get("name") != folder_name:
                requests.patch(
                    f"{GOOGLE_DRIVE_FILES_URL}/{existing_folder_id}",
                    headers={**headers, "Content-Type": "application/json"},
                    json={"name": folder_name},
                    timeout=15,
                )
            return existing_folder_id

    safe_q_name = folder_name.replace("'", "\\'")
    search = requests.get(
        GOOGLE_DRIVE_FILES_URL,
        headers=headers,
        params={
            "q": f"name = '{safe_q_name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
            "fields": "files(id, name)",
            "pageSize": 1,
        },
        timeout=15,
    )
    if search.ok:
        found = search.json().get("files") or []
        if found:
            return found[0]["id"]

    created = requests.post(
        GOOGLE_DRIVE_FILES_URL,
        headers={**headers, "Content-Type": "application/json"},
        json={
            "name": folder_name,
            "mimeType": "application/vnd.google-apps.folder",
        },
        timeout=15,
    )
    created.raise_for_status()
    return created.json()["id"]


def _multipart_body(metadata: dict, mime_type: str, content: bytes) -> tuple[bytes, str]:
    boundary = "dg_drive_boundary_7f9a2b"
    meta_bytes = json.dumps(metadata).encode("utf-8")
    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta_bytes + (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/related; boundary={boundary}"


def upsert_drive_file(
    access_token: str,
    folder_id: str,
    filename: str,
    mime_type: str,
    content_bytes: bytes,
) -> str:
    headers = {"Authorization": f"Bearer {access_token}"}
    safe_q_name = filename.replace("'", "\\'")
    search = requests.get(
        GOOGLE_DRIVE_FILES_URL,
        headers=headers,
        params={
            "q": f"name = '{safe_q_name}' and '{folder_id}' in parents and trashed = false",
            "fields": "files(id, name)",
            "pageSize": 1,
        },
        timeout=15,
    )
    existing_id = ""
    if search.ok:
        files = search.json().get("files") or []
        if files:
            existing_id = files[0]["id"]

    if existing_id:
        body, ctype = _multipart_body({"name": filename}, mime_type, content_bytes)
        resp = requests.patch(
            f"{GOOGLE_DRIVE_UPLOAD_URL}/{existing_id}",
            headers={**headers, "Content-Type": ctype},
            params={"uploadType": "multipart"},
            data=body,
            timeout=30,
        )
    else:
        body, ctype = _multipart_body({"name": filename, "parents": [folder_id]}, mime_type, content_bytes)
        resp = requests.post(
            GOOGLE_DRIVE_UPLOAD_URL,
            headers={**headers, "Content-Type": ctype},
            params={"uploadType": "multipart"},
            data=body,
            timeout=30,
        )
    resp.raise_for_status()
    return resp.json().get("id", existing_id)


def sync_user_backup_to_drive(user) -> tuple[bool, str]:
    """
    Create/reuse the user's "Dooars-Granthika - <Institution/Name>" Google Drive
    folder and upload all backup files into it.
    """
    if not is_drive_backup_eligible(user):
        return False, "Google Drive backup is only for Library Admins, Students, Teachers, and Members."

    conn = GoogleDriveBackupConnection.objects.filter(user=user).first()
    if not conn or not conn.is_connected:
        return False, "Google Drive is not connected for this account."

    folder_name = get_target_drive_folder_name(user)
    try:
        access_token = ensure_valid_access_token(conn)
        folder_id = ensure_drive_folder(access_token, folder_name, existing_folder_id=conn.drive_folder_id)
        files = build_backup_files_for_user(user)
        uploaded = 0
        for fname, mime, raw in files:
            upsert_drive_file(access_token, folder_id, fname, mime, raw)
            uploaded += 1

        conn.drive_folder_id = folder_id
        conn.drive_folder_name = folder_name
        conn.last_synced_at = timezone.now()
        conn.last_sync_status = GoogleDriveBackupConnection.SYNC_SUCCESS
        conn.last_sync_message = f"Synced {uploaded} file(s) to '{folder_name}'."
        conn.save(update_fields=[
            "drive_folder_id", "drive_folder_name",
            "last_synced_at", "last_sync_status", "last_sync_message", "updated_at",
        ])
        return True, conn.last_sync_message
    except Exception as exc:
        logger.warning("Google Drive backup sync failed for user %s: %s", user.pk, exc)
        conn.drive_folder_name = folder_name
        conn.last_sync_status = GoogleDriveBackupConnection.SYNC_FAILED
        conn.last_sync_message = str(exc)[:500]
        conn.save(update_fields=["drive_folder_name", "last_sync_status", "last_sync_message", "updated_at"])
        return False, f"Google Drive sync failed: {exc}"


def trigger_auto_drive_backup(user) -> None:
    """
    Fire-and-forget background sync when a transaction/registration/payment occurs
    (only if the user has connected Google Drive, auto_sync_enabled=True, and
    not running inside unit tests).
    """
    if not user or not getattr(settings, "ENABLE_AUTO_DRIVE_BACKUP", True):
        return
    if "test" in sys.argv:
        return
    if not is_drive_backup_eligible(user):
        return

    try:
        conn = GoogleDriveBackupConnection.objects.filter(
            user=user, auto_sync_enabled=True
        ).first()
        if not conn or not conn.is_connected:
            return
    except Exception:
        return

    throttle_key = f"gdrive_auto_sync:{user.pk}"
    if cache.get(throttle_key):
        return
    cache.set(throttle_key, 1, timeout=30)

    user_pk = user.pk

    def _worker():
        from django.contrib.auth import get_user_model
        from django.db import close_old_connections
        try:
            u = get_user_model().objects.filter(pk=user_pk).first()
            if u:
                sync_user_backup_to_drive(u)
        finally:
            close_old_connections()

    threading.Thread(target=_worker, name=f"gdrive-sync-{user_pk}", daemon=True).start()
