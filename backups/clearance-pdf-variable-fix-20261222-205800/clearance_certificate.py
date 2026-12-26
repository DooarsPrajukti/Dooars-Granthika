"""
members/clearance_certificate.py
─────────────────────────────────
ReportLab-based library clearance certificate generator.

Ported from the standalone LibNexa desktop script (Library_clearence.py) to
work directly with the Django Member model and the multi-tenant Library model.

Usage (from views.py):
    from .clearance_certificate import build_clearance_pdf

    buf, filename = build_clearance_pdf(member, library)
    response = HttpResponse(buf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response

Dependencies:
    pip install reportlab

If ReportLab is not installed the function raises ImportError — the calling
view should catch this and fall back gracefully.
"""

import io
import os
import sys
from datetime import datetime

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT, TA_LEFT
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer,
    HRFlowable, Table, TableStyle,
)


# ──────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ──────────────────────────────────────────────────────────────────────────────

def _resource_path(relative_path: str) -> str:
    """Resolve project static assets reliably in Django and packaged builds."""
    if hasattr(sys, "_MEIPASS"):
        candidates = [
            os.path.join(sys._MEIPASS, relative_path),
            os.path.join(sys._MEIPASS, "static", relative_path),
        ]
    else:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates = [
            os.path.join(project_root, "static", relative_path),
            os.path.join(project_root, relative_path),
            os.path.join(project_root, "staticfiles", relative_path),
        ]

    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return candidates[0]


def _add_footer(canvas, doc):
    """Draw the application logo as a subtle page watermark and footer brand."""
    from reportlab.lib.utils import ImageReader
    from PIL import Image as PILImage

    page_width, page_height = A4
    logo_path = _resource_path("assets/img/logo2.png")

    canvas.saveState()
    try:
        if os.path.isfile(logo_path):
            # Prepare a translucent copy for the page background.
            with PILImage.open(logo_path) as source:
                watermark = source.convert("RGBA")
                watermark.thumbnail((1100, 1100))
                alpha = watermark.getchannel("A")
                watermark.putalpha(alpha.point(lambda value: int(value * 0.075)))

                watermark_buffer = io.BytesIO()
                watermark.save(watermark_buffer, format="PNG")
                watermark_buffer.seek(0)

            reader = ImageReader(watermark_buffer)
            image_width, image_height = reader.getSize()

            max_width = 4.65 * inch
            max_height = 4.65 * inch
            scale = min(max_width / image_width, max_height / image_height)

            draw_width = image_width * scale
            draw_height = image_height * scale
            x = (page_width - draw_width) / 2
            y = (page_height - draw_height) / 2

            canvas.drawImage(
                reader,
                x, y,
                width=draw_width,
                height=draw_height,
                mask="auto",
            )

            # Small application identity in the bottom-right footer.
            footer_width = 27
            footer_y = 0.20 * inch
            text = "Dooars Granthika"
            spacing = 4
            right_margin = 0.42 * inch

            canvas.setFont("Helvetica-Bold", 8.5)
            text_width = canvas.stringWidth(text, "Helvetica-Bold", 8.5)
            logo_x = page_width - footer_width - spacing - text_width - right_margin
            text_x = logo_x + footer_width + spacing
            text_y = footer_y + footer_width / 2.5

            canvas.drawImage(
                logo_path,
                logo_x,
                footer_y,
                width=footer_width,
                height=footer_width,
                preserveAspectRatio=True,
                mask="auto",
            )
            canvas.setFillColor(colors.HexColor("#64748b"))
            canvas.drawString(text_x, text_y, text)

    except Exception as exc:
        # Branding must never prevent certificate generation.
        print(f"[clearance_certificate] watermark/footer warning: {exc}")
    finally:
        canvas.restoreState()


def _image_flowable(raw, width, height):
    """Safely convert stored BinaryField image bytes into a ReportLab image."""
    if not raw:
        return None

    try:
        from PIL import Image as PILImage
        from reportlab.platypus import Image as RLImage

        image_bytes = bytes(raw)
        with PILImage.open(io.BytesIO(image_bytes)) as source:
            source.load()
            converted = source.convert(
                "RGBA" if "A" in source.getbands() else "RGB"
            )
            output = io.BytesIO()
            converted.save(output, format="PNG")
            output.seek(0)

        flowable = RLImage(
            output,
            width=width,
            height=height,
            kind="proportional",
        )
        flowable.hAlign = "CENTER"
        return flowable

    except Exception as exc:
        print(f"[clearance_certificate] image warning: {exc}")
        return None



def _cert_number(member_id: str, institution_name: str, role: str) -> str:
    """
    Generate a certificate number in the same format as the original:
        <INST_SHORT>/<PREFIX>/<YEAR>/<SERIAL>

    Uses the member_id's trailing 4 characters as the serial component so
    each certificate is deterministic (no DB sequence needed).
    """
    short   = institution_name[:3].upper() if institution_name else "LIB"
    prefix  = "LIBT" if role == "teacher" else "LIB"
    year    = datetime.now().year
    serial  = (member_id or "0001")[-4:].upper()
    return f"{short}/{prefix}/{year}/{serial}"


from xml.sax.saxutils import escape as _xml_escape
from core.security import sanitize_filename

def _student_body(
    member_name: str,
    member_id: str,
    department: str,
    institution_name: str,
    purpose: str,
    show_dues_line: bool = True,
) -> str:
    """
    Certificate body paragraph for Student / General members.
    `show_dues_line` mirrors the original `Payment Functionality` toggle.
    """
    dues_line = (
        "As per the library records, there are no dues pending against his/her name.<br/><br/>"
        if show_dues_line else ""
    )
    e = lambda v: _xml_escape(str(v or ""))
    return (
        f"This is to certify that Mr./Ms. <b>{e(member_name)}</b>, "
        f"Registration No.: <b>{e(member_id)}</b>, a member of <b>{e(department)}</b> "
        f"at <b>{e(institution_name)}</b>, has returned all the books and other library "
        f"materials borrowed from the {e(institution_name)} Library.<br/><br/>"
        f"{dues_line}"
        f"This certificate is issued upon request for the purpose of <b>{e(purpose)}</b>.<br/><br/>"
        f"We wish him/her success in future endeavors."
    )


def _teacher_body(
    member_name: str,
    member_id: str,
    department: str,
    designation: str,
    institution_name: str,
    purpose: str,
) -> str:
    """
    Certificate body paragraph for Teacher / Faculty members.
    Mirrors TeacherBodytext() in the original.
    """
    e = lambda v: _xml_escape(str(v or ""))
    return (
        f"This is to certify that Mr./Ms. <b>{e(member_name)}</b>, "
        f"Employee ID: <b>{e(member_id)}</b>, working as <b>{e(designation)}</b> "
        f"in the <b>{e(department)}</b> department of <b>{e(institution_name)}</b>, "
        f"has returned all the books and other library materials borrowed from "
        f"the {e(institution_name)} Library.<br/><br/>"
        f"As per the library records, there are no dues pending against his/her name.<br/><br/>"
        f"This certificate is issued upon request for the purpose of <b>{e(purpose)}</b>.<br/><br/>"
        f"We wish him/her success in future endeavors."
    )


# ──────────────────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────────────────

def compute_clearance_signature(member) -> str:
    """Compute a deterministic HMAC-SHA256 verification signature for a cleared member."""
    import hashlib
    import hmac
    from django.conf import settings

    cdate = member.clearance_date.date().isoformat() if getattr(member, "clearance_date", None) else ""
    payload = f"{member.pk}:{member.member_id}:{cdate}".encode("utf-8")
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).hexdigest()[:16]


def verify_clearance_signature(member, sig: str) -> bool:
    """Verify current and legacy clearance certificate signatures."""
    import hashlib
    import hmac
    from django.conf import settings

    if getattr(member, "clearance_status", "") != "cleared" or not sig:
        return False

    cdate = (
        member.clearance_date.date().isoformat()
        if getattr(member, "clearance_date", None) else ""
    )
    payload = f"{member.pk}:{member.member_id}:{cdate}".encode("utf-8")
    supplied = str(sig).strip()

    for candidate_key in (
        settings.SECRET_KEY,
        getattr(settings, "LEGACY_SECRET_KEY", None),
    ):
        if not candidate_key:
            continue

        expected = hmac.new(
            candidate_key.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()[:16]

        if hmac.compare_digest(expected, supplied):
            return True

    return False

def build_clearance_pdf(member, library=None, verify_url: str | None = None) -> tuple[bytes, str]:
    """
    Generate a library clearance certificate PDF for *member* and return
    ``(pdf_bytes, suggested_filename)``.

    Parameters
    ----------
    member  : members.models.Member
        Must have clearance_status == 'cleared'.
    library : optional Library model instance
        If provided, used for institution name, address, email, etc.
        Falls back to sensible defaults when None.

    Returns
    -------
    pdf_bytes : bytes
    filename  : str   e.g. "clearance_STU-1-20240101120000.pdf"

    Raises
    ------
    ImportError   if ReportLab is not installed.
    ValueError    if the member has not been cleared.
    """

    if member.clearance_status != "cleared":
        raise ValueError(
            f"Member {member.member_id} has not been cleared yet."
        )

    # ── Resolve institution details ───────────────────────────────────────────
    if library is not None:
        institution_name  = getattr(library, "library_name", None) or getattr(library, "name", "Library")
        institution_email = getattr(library, "institute_email", None) or getattr(library, "email", "")
        address           = getattr(library, "address", "")
        district          = getattr(library, "district", "")
        state             = getattr(library, "state", "")
        country           = getattr(library, "country", "India")
    else:
        institution_name  = "Library"
        institution_email = ""
        address = district = state = ""
        country = "India"

    # Build single-line address, skipping empty parts
    addr_parts = [p.title() for p in [address, district, state, country] if p.strip()]
    institution_address = ", ".join(addr_parts) if addr_parts else "India"

    # ── Member details ────────────────────────────────────────────────────────
    dept_name   = member.department.name if member.department else "N/A"
    designation = member.specialization or "Faculty"   # TeacherMemberForm stores designation here
    role        = member.role                           # 'student' | 'teacher' | 'general'

    if role == "teacher":
        if member.status == "retired":
            purpose = "Faculty Retirement Clearance"
        elif member.status == "inactive" and member.inactive_reason_type == "transferred":
            purpose = "Faculty Transfer"
        else:
            purpose = "Faculty Resignation / Transfer / Retirement"
    else:
        purpose_map = {
            "student": "Final Semester Clearance",
            "general": "Library Membership Clearance",
        }
        purpose = purpose_map.get(role, "Library Clearance")

    cert_no    = _cert_number(member.member_id, institution_name, role)
    date_today = datetime.today().strftime("%d/%m/%Y")
    filename   = sanitize_filename(f"clearance_{member.member_id}.pdf", default="clearance.pdf")

    # ── Body text (role-aware) ─────────────────────────────────────────────────
    if role == "teacher":
        body_html = _teacher_body(
            member.full_name, member.member_id, dept_name,
            designation, institution_name, purpose,
        )
    else:
        body_html = _student_body(
            member.full_name, member.member_id, dept_name,
            institution_name, purpose, show_dues_line=True,
        )

    # ── Styles ────────────────────────────────────────────────────────────────
    base_styles  = getSampleStyleSheet()
    center_style = ParagraphStyle(
        "Center", parent=base_styles["Normal"], alignment=TA_CENTER,
    )
    bold_center  = ParagraphStyle(
        "BoldCenter", parent=center_style,
        fontName="Helvetica-Bold", fontSize=14,
    )
    normal_center = ParagraphStyle(
        "NormalCenter", parent=center_style, fontSize=11,
    )
    justify = ParagraphStyle(
        "JustifiedIndented", parent=base_styles["Normal"],
        alignment=TA_JUSTIFY, firstLineIndent=20, fontSize=11, leading=16,
    )
    right_style = ParagraphStyle(
        "RightAligned", parent=base_styles["Normal"],
        alignment=TA_RIGHT, fontSize=11,
    )
    title_style = ParagraphStyle(
        "CertTitle", parent=base_styles["Normal"],
        fontName="Helvetica-Bold", fontSize=13,
        alignment=TA_CENTER, spaceAfter=12,
    )
    small_gray = ParagraphStyle(
        "SmallGray", parent=base_styles["Normal"],
        fontSize=9, textColor=colors.HexColor("#6b7280"),
        alignment=TA_CENTER,
    )

    # ── Build elements list (mirrors original generate_library_clearance_certificate) ──
    # ---- Professional A4 certificate layout ------------------------------
    from reportlab.platypus import Image as RLImage

    base_styles = getSampleStyleSheet()

    navy = colors.HexColor("#17365D")
    blue = colors.HexColor("#245B8F")
    pale_blue = colors.HexColor("#EEF4FA")
    light_gray = colors.HexColor("#F5F7FA")
    border_gray = colors.HexColor("#D6DEE8")
    text_gray = colors.HexColor("#475569")
    green = colors.HexColor("#18794E")

    eyebrow_style = ParagraphStyle(
        "DG_Eyebrow",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=blue,
        alignment=TA_CENTER,
        spaceAfter=4,
    )
    institution_style = ParagraphStyle(
        "DG_Institution",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=19,
        textColor=navy,
        alignment=TA_LEFT,
        spaceAfter=3,
    )
    subinstitution_style = ParagraphStyle(
        "DG_SubInstitution",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=text_gray,
        alignment=TA_LEFT,
    )
    certificate_title_style = ParagraphStyle(
        "DG_CertificateTitle",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=19,
        leading=23,
        textColor=navy,
        alignment=TA_CENTER,
        spaceBefore=7,
        spaceAfter=5,
    )
    subtitle_style = ParagraphStyle(
        "DG_Subtitle",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=11,
        textColor=text_gray,
        alignment=TA_CENTER,
        spaceAfter=12,
    )
    label_style = ParagraphStyle(
        "DG_Label",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=text_gray,
    )
    value_style = ParagraphStyle(
        "DG_Value",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9.5,
        leading=12,
        textColor=navy,
    )
    body_style = ParagraphStyle(
        "DG_Body",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=10.5,
        leading=17,
        textColor=colors.HexColor("#263445"),
        alignment=TA_JUSTIFY,
        firstLineIndent=18,
        spaceAfter=8,
    )
    small_style = ParagraphStyle(
        "DG_Small",
        parent=base_styles["Normal"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=10,
        textColor=text_gray,
    )
    center_small_style = ParagraphStyle(
        "DG_CenterSmall",
        parent=small_style,
        alignment=TA_CENTER,
    )
    signature_style = ParagraphStyle(
        "DG_Signature",
        parent=base_styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        textColor=navy,
        alignment=TA_CENTER,
    )

    # A4 width with 0.65-inch side margins = approximately 6.97 inches.
    content_width = A4[0] - (1.30 * inch)
    elements = []

    # Institution header: actual Library logo from Library.library_logo.
    library_logo = _image_flowable(
        getattr(library, "library_logo", None) if library else None,
        0.92 * inch,
        0.92 * inch,
    )
    if library_logo is None:
        library_logo = Paragraph(
            "<b>LIBRARY</b>",
            ParagraphStyle(
                "DG_NoLogo",
                parent=center_small_style,
                fontName="Helvetica-Bold",
                textColor=blue,
            ),
        )

    institute_secondary = ""
    if library:
        institute_name = getattr(library, "institute_name", "") or ""
        if institute_name and institute_name != institution_name:
            institute_secondary = f"<br/>{_xml_escape(institute_name)}"

    contact_parts = [
        institution_address,
        getattr(library, "phone_number", "") if library else "",
        institution_email,
    ]
    contact_line = "  |  ".join(
        _xml_escape(str(part)) for part in contact_parts if str(part or "").strip()
    )

    institution_block = [
        Paragraph(_xml_escape(institution_name.upper()), institution_style),
        Paragraph(
            f"{_xml_escape(institution_secondary.strip('<br/>'))}" if institute_secondary else
            "Official Library Certificate",
            subinstitution_style,
        ),
        Paragraph(contact_line or "India", subinstitution_style),
    ]

    header_table = Table(
        [[library_logo, institution_block]],
        colWidths=[1.10 * inch, content_width - (1.10 * inch)],
    )
    header_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.8, border_gray),
        ("LINEBELOW", (0, 0), (-1, -1), 2, blue),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    elements += [
        Paragraph("DOOARS GRANTHIKA  |  DIGITAL LIBRARY MANAGEMENT", eyebrow_style),
        header_table,
        Spacer(1, 0.20 * inch),
        Paragraph("LIBRARY CLEARANCE CERTIFICATE", certificate_title_style),
        Paragraph(
            "OFFICIAL CERTIFICATION OF LIBRARY ACCOUNT CLEARANCE",
            subtitle_style,
        ),
    ]

    # Certificate metadata.
    metadata = Table(
        [[
            Paragraph(f"<b>Certificate No.</b><br/>{_xml_escape(cert_no)}", value_style),
            Paragraph(f"<b>Issue Date</b><br/>{_xml_escape(date_today)}", value_style),
        ]],
        colWidths=[content_width / 2, content_width / 2],
    )
    metadata.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), pale_blue),
        ("BOX", (0, 0), (-1, -1), 0.6, border_gray),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, border_gray),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 11),
        ("RIGHTPADDING", (0, 0), (-1, -1), 11),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    elements += [metadata, Spacer(1, 0.20 * inch)]

    # Member photo and verified identity details.
    member_photo = _image_flowable(
        getattr(member, "photo", None),
        0.95 * inch,
        1.12 * inch,
    )
    if member_photo is None:
        member_photo = Paragraph(
            "<b>PHOTO</b><br/>NOT AVAILABLE",
            center_small_style,
        )

    member_values = [
        ("Member Name", member.full_name),
        ("Member ID", member.member_id),
        ("Member Category", member.get_role_display()),
        ("Department", dept_name),
        ("Membership Status", member.get_status_display()),
    ]

    member_rows = []
    for label, value in member_values:
        member_rows.append([
            Paragraph(_xml_escape(label), label_style),
            Paragraph(_xml_escape(value or "N/A"), value_style),
        ])

    identity_table = Table(
        member_rows,
        colWidths=[1.35 * inch, content_width - (1.35 * inch) - (1.20 * inch)],
    )
    identity_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.35, border_gray),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("BACKGROUND", (0, 0), (0, -1), light_gray),
    ]))

    profile_table = Table(
        [[member_photo, identity_table]],
        colWidths=[1.20 * inch, content_width - (1.20 * inch)],
    )
    profile_table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.65, border_gray),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements += [
        Paragraph("MEMBER IDENTIFICATION", eyebrow_style),
        profile_table,
        Spacer(1, 0.22 * inch),
    ]

    # Role-specific certificate declaration.
    elements.append(Paragraph("TO WHOM IT MAY CONCERN", title_style))
    elements.append(Paragraph(body_html.strip(), body_style))
    elements.append(Spacer(1, 0.10 * inch))

    # Clearance confirmation panel.
    clearance_text = (
        "<b>CLEARANCE STATUS: CLEARED</b><br/>"
        "As per the library records, the member's applicable library obligations "
        "have been settled and this certificate is issued by the authorised library."
    )
    clearance_panel = Table(
        [[Paragraph(clearance_text, ParagraphStyle(
            "DG_ClearancePanel",
            parent=body_style,
            alignment=TA_LEFT,
            firstLineIndent=0,
            textColor=green,
            fontSize=9,
            leading=14,
        ))]],
        colWidths=[content_width],
    )
    clearance_panel.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F0F8F3")),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#A8D5B8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    elements += [clearance_panel, Spacer(1, 0.35 * inch)]

    # QR verification block and authorised signature space.
    qr_stack = []
    if verify_url:
        from core.code_images import make_qr_png_bytes
        qr_png = make_qr_png_bytes(verify_url, box_size=5, border=1)
        qr_flowable = RLImage(io.BytesIO(qr_png), width=0.95 * inch, height=0.95 * inch)
        qr_stack = [
            qr_flowable,
            Spacer(1, 0.04 * inch),
            Paragraph("Scan to verify certificate", center_small_style),
        ]
    else:
        qr_stack = [Paragraph("Verification QR unavailable", center_small_style)]

    cleared_by_name = (
        member.cleared_by.get_full_name() or member.cleared_by.username
        if member.cleared_by else "Authorised Library Administrator"
    )
    signature_stack = [
        Spacer(1, 0.30 * inch),
        HRFlowable(width="65%", thickness=0.8, color=navy, hAlign="RIGHT"),
        Paragraph("AUTHORISED SIGNATURE", signature_style),
        Paragraph("Librarian / Library Administrator", center_small_style),
        Paragraph(_xml_escape(cleared_by_name), center_small_style),
        Paragraph(f"Issued by: {_xml_escape(institution_name)}", center_small_style),
    ]

    verification_table = Table(
        [[qr_stack, signature_stack]],
        colWidths=[1.65 * inch, content_width - (1.65 * inch)],
    )
    verification_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements += [
        verification_table,
        Spacer(1, 0.12 * inch),
        HRFlowable(width="100%", thickness=0.5, color=border_gray),
        Spacer(1, 0.06 * inch),
        Paragraph(
            "This is a digitally generated certificate. Verify its authenticity using the QR code. "
            "The application watermark identifies Dooars Granthika; the issuing institution "
            "is identified in the certificate header.",
            center_small_style,
        ),
    ]

    # Render PDF bytes.
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=0.65 * inch,
        rightMargin=0.65 * inch,
        topMargin=0.58 * inch,
        bottomMargin=0.68 * inch,
        title=f"Library Clearance Certificate - {member.member_id}",
        author="Dooars Granthika",
        subject="Official Library Clearance Certificate",
    )
    # Keep the complete certificate inside exactly one A4 page.
    from reportlab.platypus import KeepInFrame

    one_page_content = KeepInFrame(
        doc.width,
        doc.height,
        elements,
        mode="shrink",
        hAlign="CENTER",
        vAlign="MIDDLE",
    )

    doc.build(
        [one_page_content],
        onFirstPage=_add_footer,
        onLaterPages=_add_footer,
    )
    buf.seek(0)
    pdf_bytes = buf.read()

    if not pdf_bytes.startswith(b"%PDF-"):
        raise RuntimeError("Certificate generator did not return a valid PDF.")

    return pdf_bytes, filename

