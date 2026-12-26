"""
members/id_card.py
──────────────────
ReportLab-based Digital Library ID Card PDF generator (printable CR80 front + back).
Includes member photo, details, QR code, and Code128 barcode of member.member_id.
"""

from __future__ import annotations

import hashlib
import hmac
import io
from datetime import date
from xml.sax.saxutils import escape as _xml_escape

from django.conf import settings
from django.urls import reverse

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Image as RLImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from core.code_images import make_code128_png_bytes, make_qr_png_bytes
from core.security import sanitize_filename


def compute_member_card_signature(member) -> str:
    """HMAC-SHA256 verification signature for a member's Digital Membership Card QR."""
    msg = f"member-card-v1:{member.pk}:{member.member_id}".encode("utf-8")
    digest = hmac.new(settings.SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return digest[:24]


def verify_member_card_signature(member, sig: str) -> bool:
    """Verify current and legacy digital membership card signatures."""
    if not member or not sig:
        return False

    supplied = str(sig).strip()

    if hmac.compare_digest(compute_member_card_signature(member), supplied):
        return True

    legacy_key = getattr(settings, "LEGACY_SECRET_KEY", None)
    if not legacy_key:
        return False

    msg = f"member-card-v1:{member.pk}:{member.member_id}".encode("utf-8")
    digest = hmac.new(
        legacy_key.encode("utf-8"), msg, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(digest[:24], supplied)

def build_member_card_verify_url(member, request=None) -> str:
    """Return the verification URL embedded in the Digital Membership Card QR code."""
    sig = compute_member_card_signature(member)
    path = reverse("members:verify_card", args=[member.pk, sig])
    if request is not None:
        return request.build_absolute_uri(path)
    base_url = (getattr(settings, "SITE_URL", "") or "").strip().rstrip("/")
    return f"{base_url}{path}" if base_url else path


def build_member_id_card_pdf(member, library=None, verify_url: str | None = None) -> tuple[bytes, str]:
    """
    Generate a printable PDF Digital Library ID Card (Front + Back panels) for *member*.
    Returns ``(pdf_bytes, filename)``.
    """
    styles = getSampleStyleSheet()
    lib_name = (getattr(library, "library_name", None) or "Dooars Granthika").strip()
    inst_name = (getattr(library, "institute_name", None) or "").strip()
    lib_email = (getattr(library, "institute_email", None) or "").strip()
    addr_parts = [
        p.strip()
        for p in [
            getattr(library, "address", "") or "",
            getattr(library, "district", "") or "",
            getattr(library, "state", "") or "",
        ]
        if p and p.strip()
    ]
    lib_addr = ", ".join(addr_parts) or "India"

    e = lambda v: _xml_escape(str(v or ""))

    hdr_title = ParagraphStyle(
        "CardHdr", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=9.5, leading=11, textColor=colors.white,
    )
    hdr_sub = ParagraphStyle(
        "CardSub", parent=styles["Normal"],
        fontName="Helvetica", fontSize=7, leading=8.5, textColor=colors.HexColor("#dbeafe"),
    )
    name_style = ParagraphStyle(
        "CardName", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=10, leading=12, textColor=colors.HexColor("#0f172a"),
    )
    role_style = ParagraphStyle(
        "CardRole", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#1d4ed8"),
    )
    field_style = ParagraphStyle(
        "CardField", parent=styles["Normal"],
        fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#334155"),
    )
    mono_style = ParagraphStyle(
        "CardMono", parent=styles["Normal"],
        fontName="Courier-Bold", fontSize=8.5, leading=10, alignment=1, textColor=colors.HexColor("#0f172a"),
    )
    back_title = ParagraphStyle(
        "BackTitle", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=8.5, leading=10.5, textColor=colors.HexColor("#1e3a8a"),
    )
    small_muted = ParagraphStyle(
        "SmallMuted", parent=styles["Normal"],
        fontName="Helvetica", fontSize=7, leading=9, textColor=colors.HexColor("#475569"),
    )

    # ── Photo or initial placeholder ─────────────────────────────────────────
    photo_flowable = None
    if getattr(member, "photo", None):
        try:
            raw_photo = bytes(member.photo)
            if raw_photo:
                from PIL import Image as _PILImage
                with _PILImage.open(io.BytesIO(raw_photo)) as _im:
                    _im.verify()
                photo_flowable = RLImage(io.BytesIO(raw_photo), width=20 * mm, height=24 * mm)
        except Exception:
            photo_flowable = None

    if photo_flowable is None:
        initial = (member.full_name or "M")[:1].upper()
        photo_flowable = Table(
            [[Paragraph(f"<b>{e(initial)}</b>", ParagraphStyle(
                "InitAvatar", parent=styles["Normal"], fontSize=18, leading=22,
                alignment=1, textColor=colors.white,
            ))]],
            colWidths=[20 * mm], rowHeights=[24 * mm],
        )
        photo_flowable.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#3b82f6")),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#1d4ed8")),
        ]))

    # ── Front Card (86 mm wide) ──────────────────────────────────────────────
    front_header = Table(
        [[[
            Paragraph(e(lib_name.upper()), hdr_title),
            Paragraph(e(inst_name) if inst_name and inst_name != lib_name else "LIBRARY MEMBER ID CARD", hdr_sub),
        ]]],
        colWidths=[84 * mm],
    )
    front_header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#1e3a8a")),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))

    dept = member.department.name if getattr(member, "department", None) else "General"
    role_disp = member.get_role_display()
    info_lines = [
        Paragraph(e(member.full_name), name_style),
        Paragraph(e(role_disp.upper()), role_style),
        Spacer(1, 2),
        Paragraph(f"<b>ID:</b> {e(member.member_id)}", field_style),
        Paragraph(f"<b>Dept:</b> {e(dept)}", field_style),
        Paragraph(f"<b>Phone:</b> {e(member.phone)}", field_style),
    ]
    if member.roll_number:
        id_lbl = "Emp ID" if member.role == "teacher" else "Roll No"
        info_lines.append(Paragraph(f"<b>{id_lbl}:</b> {e(member.roll_number)}", field_style))
    if getattr(member, "membership_expires_at", None):
        info_lines.append(
            Paragraph(f"<b>Valid Until:</b> {e(member.membership_expires_at.strftime('%d %b %Y'))}", field_style)
        )

    front_body = Table([[photo_flowable, info_lines]], colWidths=[23 * mm, 61 * mm])
    front_body.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    bc_png = make_code128_png_bytes(member.member_id, module_height=6.5, module_width=0.22, quiet_zone=1.0)
    bc_img = RLImage(io.BytesIO(bc_png), width=56 * mm, height=7.5 * mm)
    front_footer = Table(
        [[bc_img], [Paragraph(e(member.member_id), mono_style)]],
        colWidths=[84 * mm],
    )
    front_footer.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    front_card = Table(
        [[front_header], [front_body], [front_footer]],
        colWidths=[84 * mm],
    )
    front_card.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#1e3a8a")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    # ── Back Card (84 mm wide) ───────────────────────────────────────────────
    qr_payload = (verify_url or build_member_card_verify_url(member)).strip()
    qr_png = make_qr_png_bytes(qr_payload, box_size=5, border=1)
    qr_img = RLImage(io.BytesIO(qr_png), width=23 * mm, height=23 * mm)

    joined_str = member.date_joined.strftime("%d %b %Y") if getattr(member, "date_joined", None) else date.today().strftime("%d %b %Y")
    validity_str = (
        member.membership_expires_at.strftime("%d %b %Y")
        if getattr(member, "membership_expires_at", None)
        else "Permanent"
    )
    rules_stack = [
        Paragraph("INSTRUCTIONS", back_title),
        Spacer(1, 2),
        Paragraph("• Scan QR to verify membership & view card details.", small_muted),
        Paragraph("• Non-transferable. Report loss immediately to the library.", small_muted),
        Paragraph(f"• Issued: {e(joined_str)} | Valid Until: {e(validity_str)}", small_muted),
    ]
    back_top = Table([[rules_stack, qr_img]], colWidths=[58 * mm, 26 * mm])
    back_top.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (1, 0), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    back_bottom = Table(
        [[[
            HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#cbd5e1")),
            Spacer(1, 2),
            Paragraph(f"<b>{e(lib_name)}</b>", small_muted),
            Paragraph(e(lib_addr), small_muted),
            Paragraph(f"Email: {e(lib_email)}" if lib_email else "", small_muted),
        ]]],
        colWidths=[84 * mm],
    )
    back_bottom.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))

    back_card = Table([[back_top], [back_bottom]], colWidths=[84 * mm])
    back_card.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#64748b")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    # Side-by-side front & back on A4
    sheet = Table(
        [
            [
                Paragraph("<b>FRONT</b>", small_muted),
                "",
                Paragraph("<b>BACK</b>", small_muted),
            ],
            [front_card, "", back_card],
        ],
        colWidths=[86 * mm, 8 * mm, 86 * mm],
    )
    sheet.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=14 * mm, rightMargin=14 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
    )
    doc.build([
        Paragraph(f"Digital Library ID Card — {e(member.full_name)} ({e(member.member_id)})", styles["Heading3"]),
        Spacer(1, 6 * mm),
        sheet,
    ])
    buf.seek(0)
    filename = sanitize_filename(f"id_card_{member.member_id}.pdf", default="library_id_card.pdf")
    return buf.read(), filename
