"""
members/id_card.py
──────────────────
ReportLab-based CMYK Print-Ready A5 Landscape Foldable Library Membership Card generator.
Produces:
  - Side A: Outside Design (Back Cover on Left + Center Fold + Front Cover on Right)
  - Side B: Inside Design (Member Information & Barcode on Left + Center Fold + Photo & QR on Right)
  - Combined Duplex PDF (Page 1 = Side A Outside, Page 2 = Side B Inside)
  - HTML Complete Preview Context (Front Cover, Back Cover, Inside Left, Inside Right & Folded Mockup)

Specifications:
  - Exact A5 Landscape Dimensions: 210mm x 148mm (595.28 x 419.53 pt)
  - Optional 3mm Press Bleed (216mm x 154mm with TrimBox / Crop Marks / Center Fold Marks)
  - DeviceCMYK Color Mode (Forest Green, Dark Green, Cream, Subtle Gold, White — customizable per Library)
  - 300-DPI rasterized Library Logo, Member Photo, QR Verification Code & Code128 Barcode
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
import re
from datetime import date
from xml.sax.saxutils import escape as _xml_escape

from django.conf import settings
from django.urls import reverse

from reportlab.lib import colors
from reportlab.lib.pagesizes import A5, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Image as RLImage,
    KeepInFrame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Frame,
    BaseDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from core.code_images import make_code128_png_bytes, make_qr_png_bytes
from core.security import sanitize_filename

A5_LANDSCAPE_W, A5_LANDSCAPE_H = landscape(A5)  # 210mm x 148mm (595.28 x 419.53 pt)
BLEED_SIZE = 3 * mm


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
    """Return the dynamic online verification URL embedded in the QR code."""
    sig = compute_member_card_signature(member)
    path = reverse("members:verify_card", args=[member.pk, sig])
    if request is not None:
        return request.build_absolute_uri(path)
    base_url = (getattr(settings, "SITE_URL", "") or "").strip().rstrip("/")
    return f"{base_url}{path}" if base_url else path


def _rgb_hex_to_cmyk(hex_color: str) -> tuple[float, float, float, float] | None:
    """Convert `#RRGGBB` string to printable DeviceCMYK `(c, m, y, k)` tuple."""
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", (hex_color or "").strip())
    if not match:
        return None
    val = match.group(1)
    r, g, b = (int(val[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    k = 1.0 - max(r, g, b)
    if k >= 0.999:
        return (0.0, 0.0, 0.0, 1.0)
    c = (1.0 - r - k) / (1.0 - k)
    m = (1.0 - g - k) / (1.0 - k)
    y = (1.0 - b - k) / (1.0 - k)
    return (round(c, 3), round(m, 3), round(y, 3), round(k, 3))


def _resolve_card_palette(library=None) -> dict:
    """
    Build the Forest Green + Dark Green + Cream + Subtle Gold CMYK & CSS palette,
    honoring per-library `AppearanceSettings.primary_color` when customized.
    """
    palette = {
        # Print CMYK colors
        "forest": colors.CMYKColor(0.76, 0.00, 0.45, 0.67),       # #14532D
        "dark_green": colors.CMYKColor(0.81, 0.00, 0.39, 0.77),   # #0B3B24
        "cream": colors.CMYKColor(0.00, 0.02, 0.06, 0.02),        # #FAF6EC
        "cream_deep": colors.CMYKColor(0.01, 0.03, 0.09, 0.04),   # #F2ECE0
        "gold": colors.CMYKColor(0.00, 0.20, 0.85, 0.21),         # #C9A227
        "gold_soft": colors.CMYKColor(0.00, 0.06, 0.22, 0.05),    # #F2E9CF
        "pale_tint": colors.CMYKColor(0.06, 0.00, 0.04, 0.03),    # #ECF4EE
        "white": colors.CMYKColor(0.0, 0.0, 0.0, 0.0),
        "ink": colors.CMYKColor(0.40, 0.00, 0.22, 0.87),          # #132019
        "muted": colors.CMYKColor(0.20, 0.00, 0.12, 0.54),        # #4B5E53
        "border": colors.CMYKColor(0.14, 0.00, 0.09, 0.18),       # #B3C2B8
        "motif": colors.CMYKColor(0.12, 0.00, 0.07, 0.08),        # ultra-light book motif
        "fold_line": colors.CMYKColor(0.15, 0.00, 0.08, 0.32),
        "status_active": colors.CMYKColor(0.76, 0.00, 0.62, 0.50),
        "status_inactive": colors.CMYKColor(0.00, 0.85, 0.85, 0.28),
        # HTML/CSS mirror hex values for interactive web preview
        "hex_forest": "#14532D",
        "hex_dark": "#0B3B24",
        "hex_cream": "#FAF6EC",
        "hex_gold": "#C9A227",
        "hex_pale": "#ECF4EE",
        "hex_ink": "#132019",
        "hex_muted": "#4B5E53",
        "hex_border": "#B3C2B8",
    }

    custom_hex = ""
    try:
        custom_hex = (getattr(getattr(library, "appearance", None), "primary_color", "") or "").strip()
    except Exception:
        custom_hex = ""

    # Customize accent when the library chose a deliberate non-default brand color
    if (
        custom_hex
        and re.fullmatch(r"#[0-9a-fA-F]{6}", custom_hex)
        and custom_hex.lower() not in ("#2563eb", "#14532d", "#0b3b24")
    ):
        cmyk = _rgb_hex_to_cmyk(custom_hex)
        if cmyk:
            c, m, y, k = cmyk
            # Guarantee deep printable contrast for headers & borders
            base_k = max(k, 0.48)
            dark_k = min(0.88, max(k + 0.22, 0.68))
            palette["forest"] = colors.CMYKColor(c, m, y, round(base_k, 3))
            palette["dark_green"] = colors.CMYKColor(c, m, y, round(dark_k, 3))
            palette["pale_tint"] = colors.CMYKColor(round(c * 0.08, 3), round(m * 0.08, 3), round(y * 0.08, 3), 0.03)
            palette["motif"] = colors.CMYKColor(round(c * 0.14, 3), round(m * 0.14, 3), round(y * 0.14, 3), 0.07)
            palette["hex_forest"] = custom_hex.upper()
            # Darken CSS hex safely for preview contrast
            r, g, b = (max(12, int(int(custom_hex[i:i + 2], 16) * 0.68)) for i in (1, 3, 5))
            palette["hex_dark"] = f"#{r:02X}{g:02X}{b:02X}"

    return palette


def _safe_png_bytes(raw, target_px: int = 500) -> bytes | None:
    """Validate and optimize image bytes at 300 DPI for crisp print and compact email size."""
    if not raw:
        return None
    from PIL import Image as PILImage

    try:
        with PILImage.open(io.BytesIO(bytes(raw))) as im:
            im.load()
            im.thumbnail((target_px, target_px), PILImage.Resampling.LANCZOS)
            out = io.BytesIO()
            has_alpha = (
                im.mode in ("RGBA", "LA")
                or (im.mode == "P" and "transparency" in im.info)
            )
            if has_alpha:
                im = im.convert("RGBA")
                im.save(out, format="PNG", optimize=True, dpi=(300, 300))
            else:
                if im.mode != "RGB":
                    im = im.convert("RGB")
                im.save(out, format="JPEG", quality=88, optimize=True, dpi=(300, 300))
            return out.getvalue()
    except Exception:
        return None


def _safe_circular_png_bytes(
    raw,
    target_px: int = 420,
    *,
    ring_rgb: tuple[int, int, int] = (201, 162, 39),
    fill_rgb: tuple[int, int, int] = (255, 255, 255),
    fallback_initials: str = "",
    fallback_bg_rgb: tuple[int, int, int] = (20, 83, 45),
    fallback_fg_rgb: tuple[int, int, int] = (250, 246, 236),
) -> bytes | None:
    """
    Render a logo into a razor-sharp circular 300-DPI PNG with an anti-aliased
    circular frame ring (never square). Falls back cleanly to a circular monogram
    badge when raw image bytes are absent or unreadable.
    """
    from PIL import Image as PILImage, ImageDraw, ImageFont

    render_sz = max(256, int(target_px) * 2)
    ring_w = max(8, int(render_sz * 0.032))

    # Attempt to load real uploaded/static logo onto a clean circular canvas
    logo_im = None
    if raw:
        try:
            with PILImage.open(io.BytesIO(bytes(raw))) as src:
                src.load()
                if src.mode != "RGBA":
                    src = src.convert("RGBA")
                logo_im = src.copy()
        except Exception:
            logo_im = None

    canvas_im = PILImage.new(
        "RGBA",
        (render_sz, render_sz),
        (fallback_bg_rgb if logo_im is None else fill_rgb) + (255,),
    )

    if logo_im is not None:
        # Fit logo comfortably inside the circle without clipping logo corners
        inner_box = int(render_sz * 0.78)
        logo_im.thumbnail((inner_box, inner_box), PILImage.Resampling.LANCZOS)
        paste_x = (render_sz - logo_im.width) // 2
        paste_y = (render_sz - logo_im.height) // 2
        canvas_im.paste(logo_im, (paste_x, paste_y), logo_im)
    elif fallback_initials:
        draw_txt = ImageDraw.Draw(canvas_im)
        font_size = int(render_sz * 0.36)
        try:
            font = ImageFont.truetype("arialbd.ttf", font_size)
        except Exception:
            try:
                font = ImageFont.truetype("DejaVuSans-Bold.ttf", font_size)
            except Exception:
                font = ImageFont.load_default()
        draw_txt.text(
            (render_sz / 2, render_sz / 2),
            fallback_initials[:3].upper(),
            fill=fallback_fg_rgb + (255,),
            font=font,
            anchor="mm",
        )
    else:
        return None

    # Apply smooth circular alpha mask + crisp circular ring border
    mask = PILImage.new("L", (render_sz, render_sz), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((0, 0, render_sz - 1, render_sz - 1), fill=255)

    out_im = PILImage.new("RGBA", (render_sz, render_sz), (0, 0, 0, 0))
    out_im.paste(canvas_im, (0, 0), mask)

    ring_draw = ImageDraw.Draw(out_im)
    inset = ring_w // 2
    ring_draw.ellipse(
        (inset, inset, render_sz - 1 - inset, render_sz - 1 - inset),
        outline=ring_rgb + (255,),
        width=ring_w,
    )

    final_im = out_im.resize((target_px, target_px), PILImage.Resampling.LANCZOS)
    buf = io.BytesIO()
    final_im.save(buf, format="PNG", optimize=True, dpi=(300, 300))
    return buf.getvalue()


def _resolve_dooars_granthika_logo_bytes(site_cfg=None) -> bytes | None:
    """Return uploaded SiteSettings logo or fallback to static Dooars Granthika logo2.png."""
    try:
        if site_cfg is None:
            from core.models import SiteSettings
            site_cfg = SiteSettings.get_solo()
        if getattr(site_cfg, "site_logo", None):
            return bytes(site_cfg.site_logo)
    except Exception:
        pass
    static_logo_path = os.path.join(settings.BASE_DIR, "static", "assets", "img", "logo2.png")
    try:
        with open(static_logo_path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _extract_card_context(member, library=None, verify_url: str | None = None, request=None) -> dict:
    """Collect all dynamic library, application, member (17 fields), and 300-DPI visual assets."""
    if library is None:
        try:
            library = getattr(getattr(member, "owner", None), "library", None)
        except Exception:
            library = None

    # Site / Application branding (secondary attribution)
    app_name = "Dooars Granthika"
    company_name = "Dooars Prajukti"
    app_tagline = "Smart Library Management System"
    site_cfg = None
    try:
        from core.models import SiteSettings
        site_cfg = SiteSettings.get_solo()
        app_name = (site_cfg.site_name or app_name).strip()
        company_name = (site_cfg.company_name or company_name).strip()
        app_tagline = (site_cfg.site_tagline or app_tagline).strip()
    except Exception:
        pass
    app_logo_raw = _resolve_dooars_granthika_logo_bytes(site_cfg)

    base_site_url = (getattr(settings, "SITE_URL", "") or "").strip().rstrip("/")
    if not base_site_url and request is not None:
        try:
            base_site_url = f"{request.scheme}://{request.get_host()}"
        except Exception:
            base_site_url = ""
    app_website = base_site_url or "https://dooarsgranthika.in"

    # Library branding (primary identity)
    lib_name = (getattr(library, "library_name", None) or "Dooars Granthika Library").strip()
    lib_code = (getattr(library, "library_code", None) or "").strip()
    institute_name = (getattr(library, "institute_name", None) or "").strip()
    lib_email = (getattr(library, "institute_email", None) or "").strip() or "Not Provided"
    lib_phone = (getattr(library, "phone_number", None) or "").strip() or "Not Provided"
    address_parts = [
        str(getattr(library, field, "") or "").strip()
        for field in ("address", "district", "state", "country")
    ]
    lib_address = ", ".join(part for part in address_parts if part) or "India"
    lib_short_location = ", ".join(
        p for p in (
            str(getattr(library, "district", "") or "").strip(),
            str(getattr(library, "state", "") or "").strip(),
        ) if p
    ) or lib_address

    if lib_code:
        try:
            portal_dir_path = reverse("portal:member_self_register_library", args=[lib_code])
            lib_website = f"{base_site_url}{portal_dir_path}" if base_site_url else app_website
        except Exception:
            lib_website = app_website
    else:
        lib_website = app_website

    is_academic = bool(getattr(library, "is_academic_institution", False))
    lib_tagline = (
        "Empowering Academic Excellence, Research & Lifelong Reading"
        if is_academic
        else "Empowering Community Knowledge, Reading & Lifelong Learning"
    )

    # All 17 Member Information Fields
    today_date = date.today()
    issued_date_str = today_date.strftime("%d %b %Y")
    joined_date_str = (
        member.date_joined.strftime("%d %b %Y")
        if getattr(member, "date_joined", None)
        else issued_date_str
    )
    valid_from_str = (
        member.membership_valid_from.strftime("%d %b %Y")
        if getattr(member, "membership_valid_from", None)
        else joined_date_str
    )
    valid_until_str = (
        member.membership_expires_at.strftime("%d %b %Y")
        if getattr(member, "membership_expires_at", None)
        else "Permanent"
    )
    dob_str = (
        member.date_of_birth.strftime("%d %b %Y")
        if getattr(member, "date_of_birth", None)
        else "Not Provided"
    )
    gender_str = (
        member.get_gender_display()
        if hasattr(member, "get_gender_display") and getattr(member, "gender", None)
        else "Not Provided"
    )
    status_label = (
        member.get_status_display()
        if hasattr(member, "get_status_display")
        else str(getattr(member, "status", "Active")).title()
    )
    clearance_label = (
        member.get_clearance_status_display()
        if hasattr(member, "get_clearance_status_display")
        else "Pending"
    )
    role_display = (
        member.get_role_display()
        if hasattr(member, "get_role_display")
        else str(getattr(member, "role", "General Member")).title()
    )

    # Area Classification & Govt ID fields
    app_rec = getattr(member, "application_record", None)
    govt_id_type = ""
    if getattr(member, "govt_id_type", ""):
        govt_id_type = member.get_govt_id_type_display()
    elif app_rec and getattr(app_rec, "id_type", ""):
        govt_id_type = app_rec.get_id_type_display()
    elif getattr(member, "role", "") in ("student", "teacher"):
        govt_id_type = "Institutional ID"
    govt_id_type = govt_id_type or "Not Provided"

    govt_id_number = (getattr(member, "roll_number", "") or "").strip() or "Not Provided"

    area_classification = ""
    m_area = re.match(r"^\[([^\]]+)\]", (getattr(member, "academic_notes", "") or "").strip())
    if m_area:
        area_classification = m_area.group(1).strip()
    elif getattr(member, "role", "") in ("student", "teacher"):
        area_classification = "Academic / Campus"
    else:
        area_classification = "Standard Member"

    # Extra academic / occupation context when available
    role_extra_line = ""
    if getattr(member, "role", "") == "student":
        parts = [
            getattr(x, "name", str(x))
            for x in (getattr(member, "department", None), getattr(member, "course", None), getattr(member, "year", None), getattr(member, "semester", None))
            if x
        ]
        role_extra_line = " · ".join(parts)
    elif getattr(member, "role", "") == "teacher":
        dept = getattr(member, "department", None)
        desig = getattr(member, "specialization", None)
        parts = [p for p in (getattr(dept, "name", str(dept)) if dept else "", desig or "") if p]
        role_extra_line = " · ".join(parts)
    else:
        role_extra_line = (getattr(member, "specialization", "") or "").strip()

    addr_text = (getattr(member, "address", "") or "").strip() or "On file at library"
    resolved_verify_url = (verify_url or build_member_card_verify_url(member, request=request)).strip()

    # 300-DPI Print-Quality Assets (both Library & Company logos strictly circular)
    lib_initials = "".join(w[0].upper() for w in lib_name.split()[:2]) or "LB"
    qr_png = make_qr_png_bytes(resolved_verify_url, box_size=12, border=2)
    bc_png = make_code128_png_bytes(member.member_id, module_height=14, module_width=0.38, quiet_zone=2.5)
    photo_png = _safe_png_bytes(getattr(member, "photo", None), target_px=900)
    lib_logo_png = _safe_circular_png_bytes(
        getattr(library, "library_logo", None),
        target_px=720,
        ring_rgb=(201, 162, 39),
        fallback_initials=lib_initials,
    )
    app_logo_png = _safe_circular_png_bytes(
        app_logo_raw,
        target_px=480,
        ring_rgb=(20, 83, 45),
        fallback_initials="DG",
    )

    palette = _resolve_card_palette(library)

    # Structured 17 Member Info fields (Order & exact labels aligned to design spec)
    member_fields_17 = [
        ("Member Name", getattr(member, "full_name", "") or "—"),
        ("Membership ID", getattr(member, "member_id", "") or "—"),
        ("Membership Status", status_label),
        ("Phone Number", getattr(member, "phone", "") or "Not Provided"),
        ("Email Address", getattr(member, "email", "") or "Not Provided"),
        ("Gender", gender_str),
        ("Date of Birth", dob_str),
        ("Member Type", f"{role_display}" + (f" ({role_extra_line})" if role_extra_line else "")),
        ("Issued Date", issued_date_str),
        ("Joined Date", joined_date_str),
        ("Valid From", valid_from_str),
        ("Valid Until", valid_until_str),
        ("Clearance Status", clearance_label),
        ("Area Classification", area_classification),
        ("Government ID Type", govt_id_type),
        ("Government ID Number", govt_id_number),
        ("Registered Address", addr_text),
    ]

    return {
        "member": member,
        "library": library,
        "palette": palette,
        "lib_name": lib_name,
        "lib_code": lib_code,
        "institute_name": institute_name,
        "lib_address": lib_address,
        "lib_short_location": lib_short_location,
        "lib_phone": lib_phone,
        "lib_email": lib_email,
        "lib_website": lib_website,
        "lib_tagline": lib_tagline,
        "app_name": app_name,
        "company_name": company_name,
        "app_tagline": app_tagline,
        "app_website": app_website,
        "member_fields_17": member_fields_17,
        "status_label": status_label,
        "is_active_member": getattr(member, "status", "") == "active",
        "role_display": role_display,
        "role_extra_line": role_extra_line,
        "issued_date": issued_date_str,
        "joined_date": joined_date_str,
        "valid_from": valid_from_str,
        "valid_until": valid_until_str,
        "clearance_label": clearance_label,
        "area_classification": area_classification,
        "govt_id_type": govt_id_type,
        "govt_id_number": govt_id_number,
        "registered_address": addr_text,
        "verify_url": resolved_verify_url,
        "qr_png": qr_png,
        "bc_png": bc_png,
        "photo_png": photo_png,
        "lib_logo_png": lib_logo_png,
        "app_logo_png": app_logo_png,
    }


def _make_rl_image(png_bytes: bytes | None, max_w: float, max_h: float):
    if not png_bytes:
        return None
    try:
        img = RLImage(io.BytesIO(png_bytes))
        img._restrictSize(max_w, max_h)
        img.hAlign = "CENTER"
        return img
    except Exception:
        return None


def _draw_open_book_motif(canvas_obj, cx: float, cy: float, scale: float, stroke_color, fill_color):
    """Draw a subtle decorative open-book + radiating bookmark illustration in pure CMYK vector paths."""
    canvas_obj.saveState()
    canvas_obj.translate(cx, cy)
    canvas_obj.scale(scale, scale)
    canvas_obj.setStrokeColor(stroke_color)
    canvas_obj.setFillColor(fill_color)
    canvas_obj.setLineWidth(0.75)

    # Left page curve
    p_left = canvas_obj.beginPath()
    p_left.moveTo(0, -10)
    p_left.curveTo(-12, -7, -24, -10, -34, -6)
    p_left.lineTo(-34, 18)
    p_left.curveTo(-22, 14, -11, 17, 0, 12)
    p_left.close()
    canvas_obj.drawPath(p_left, stroke=1, fill=1)

    # Right page curve
    p_right = canvas_obj.beginPath()
    p_right.moveTo(0, -10)
    p_right.curveTo(12, -7, 24, -10, 34, -6)
    p_right.lineTo(34, 18)
    p_right.curveTo(22, 14, 11, 17, 0, 12)
    p_right.close()
    canvas_obj.drawPath(p_right, stroke=1, fill=1)

    # Inner page ruling lines
    canvas_obj.setLineWidth(0.4)
    for dy in (-2, 4, 10):
        canvas_obj.line(-28, dy, -7, dy + 1.5)
        canvas_obj.line(7, dy + 1.5, 28, dy)

    # Knowledge sunrise arc above book
    canvas_obj.setLineWidth(0.6)
    canvas_obj.arc(-14, 12, 14, 34, startAng=0, extent=180)
    canvas_obj.restoreState()


def _draw_sheet_background_and_guides(canvas_obj, palette: dict, *, bleed: bool, is_outside: bool, lib_name: str):
    """
    Paint Cream sheet bleed, CMYK TrimBox/BleedBox, crop marks (when bleed=True),
    subtle vector library book motifs, and exact Center Folding Line at half width.
    """
    trim_w, trim_h = A5_LANDSCAPE_W, A5_LANDSCAPE_H
    pad = BLEED_SIZE if bleed else 0.0
    full_w = trim_w + 2 * pad
    full_h = trim_h + 2 * pad
    center_x = full_w / 2.0

    canvas_obj.saveState()

    # Set real PDF TrimBox & BleedBox boxes on page
    if hasattr(canvas_obj, "setTrimBox"):
        canvas_obj.setTrimBox((pad, pad, pad + trim_w, pad + trim_h))
    if bleed and hasattr(canvas_obj, "setBleedBox"):
        canvas_obj.setBleedBox((0, 0, full_w, full_h))

    # Full-sheet Cream base background (extends smoothly into 3mm bleed)
    canvas_obj.setFillColor(palette["cream"])
    canvas_obj.rect(0, 0, full_w, full_h, stroke=0, fill=1)

    # Subtle Vector Library Illustrations & Ultra-Subtle Dooars Granthika Corner Watermark
    if is_outside:
        # Front Cover (Right Half) watermark book illustration
        _draw_open_book_motif(
            canvas_obj,
            cx=pad + 157.5 * mm,
            cy=pad + 42 * mm,
            scale=1.55,
            stroke_color=palette["motif"],
            fill_color=palette["cream"],
        )
        # Back Cover (Left Half) smaller book motif
        _draw_open_book_motif(
            canvas_obj,
            cx=pad + 52.5 * mm,
            cy=pad + 48 * mm,
            scale=1.15,
            stroke_color=palette["motif"],
            fill_color=palette["cream"],
        )
    else:
        # Subtle book motif near bottom corners of inside spread
        _draw_open_book_motif(
            canvas_obj,
            cx=pad + 52.5 * mm,
            cy=pad + 122 * mm,
            scale=0.85,
            stroke_color=palette["motif"],
            fill_color=palette["cream"],
        )
        _draw_open_book_motif(
            canvas_obj,
            cx=pad + 157.5 * mm,
            cy=pad + 122 * mm,
            scale=0.85,
            stroke_color=palette["motif"],
            fill_color=palette["cream"],
        )

    # Center Vertical Folding Line right at x = 105mm (inside trim area)
    canvas_obj.setStrokeColor(palette["fold_line"])
    canvas_obj.setLineWidth(0.6)
    canvas_obj.setDash(4, 3)
    canvas_obj.line(center_x, pad + 3 * mm, center_x, pad + trim_h - 3 * mm)

    # Crisp Fold Alignment Ticks at top & bottom trim edge
    canvas_obj.setDash()
    canvas_obj.setStrokeColor(palette["dark_green"])
    canvas_obj.setLineWidth(0.85)
    canvas_obj.line(center_x, 0.5 * mm, center_x, pad + 3.2 * mm)
    canvas_obj.line(center_x, pad + trim_h - 3.2 * mm, center_x, full_h - 0.5 * mm)

    # Rotated fold instruction in spine gutter
    canvas_obj.saveState()
    canvas_obj.translate(center_x - 1.1 * mm, full_h / 2.0)
    canvas_obj.rotate(90)
    canvas_obj.setFont("Helvetica-Bold", 5.0)
    canvas_obj.setFillColor(palette["fold_line"])
    canvas_obj.drawCentredString(0, 0, "CENTER FOLD LINE")
    canvas_obj.restoreState()

    # Corner Print Crop Marks when +3mm Press Bleed is active
    if bleed:
        canvas_obj.setStrokeColor(palette["ink"])
        canvas_obj.setLineWidth(0.5)
        mark = 2.4 * mm
        corners = [
            (pad, pad, -1, -1),
            (pad + trim_w, pad, 1, -1),
            (pad, pad + trim_h, -1, 1),
            (pad + trim_w, pad + trim_h, 1, 1),
        ]
        for cx_pt, cy_pt, dx, dy in corners:
            canvas_obj.line(cx_pt + dx * 0.5 * mm, cy_pt, cx_pt + dx * mark, cy_pt)
            canvas_obj.line(cx_pt, cy_pt + dy * 0.5 * mm, cx_pt, cy_pt + dy * mark)

    canvas_obj.restoreState()


def _build_outside_spread_flowable(ctx: dict) -> Table:
    """Build Side A (Outside Design): Left = Back Cover, Right = Front Cover."""
    from reportlab.lib.enums import TA_CENTER, TA_LEFT

    styles = getSampleStyleSheet()
    p = ctx["palette"]
    esc = lambda v: _xml_escape(str(v or ""))

    panel_w = 95 * mm
    gutter_w = 10 * mm
    inner_w = 89 * mm
    panel_h = 137.8 * mm

    # Styles
    cover_tag_style = ParagraphStyle(
        "OutTag", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.8, leading=9, textColor=p["gold"], alignment=TA_CENTER,
    )
    cover_title_style = ParagraphStyle(
        "OutTitle", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=14, leading=17, textColor=p["dark_green"], alignment=TA_CENTER,
    )
    cover_inst_style = ParagraphStyle(
        "OutInst", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=p["forest"], alignment=TA_CENTER,
    )
    cover_addr_style = ParagraphStyle(
        "OutAddr", parent=styles["Normal"],
        fontName="Helvetica", fontSize=7.4, leading=10, textColor=p["muted"], alignment=TA_CENTER,
    )
    cover_tagline_style = ParagraphStyle(
        "OutTagline", parent=styles["Normal"],
        fontName="Helvetica-Oblique", fontSize=7.6, leading=10.5, textColor=p["forest"], alignment=TA_CENTER,
    )
    ribbon_style = ParagraphStyle(
        "OutRibbon", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=9.2, leading=12, textColor=p["white"], alignment=TA_CENTER,
    )
    ribbon_sub_style = ParagraphStyle(
        "OutRibbonSub", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.5, leading=8.5, textColor=p["gold_soft"], alignment=TA_CENTER,
    )
    tiny_brand_style = ParagraphStyle(
        "OutTinyBrand", parent=styles["Normal"],
        fontName="Helvetica", fontSize=6.2, leading=8.5, textColor=p["muted"], alignment=TA_CENTER,
    )

    back_hdr_style = ParagraphStyle(
        "BackHdr", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=8.2, leading=10.5, textColor=p["white"], alignment=TA_CENTER,
    )
    back_sec_style = ParagraphStyle(
        "BackSec", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.2, leading=9.5, textColor=p["forest"], alignment=TA_LEFT,
    )
    back_lbl_style = ParagraphStyle(
        "BackLbl", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.2, leading=8.2, textColor=p["muted"], alignment=TA_LEFT,
    )
    back_val_style = ParagraphStyle(
        "BackVal", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.2, leading=9.5, textColor=p["ink"], alignment=TA_LEFT,
    )
    back_note_style = ParagraphStyle(
        "BackNote", parent=styles["Normal"],
        fontName="Helvetica", fontSize=6.6, leading=9, textColor=p["ink"], alignment=TA_LEFT,
    )
    app_title_style = ParagraphStyle(
        "BackAppTitle", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.0, leading=9.2, textColor=p["dark_green"], alignment=TA_LEFT,
    )
    app_sub_style = ParagraphStyle(
        "BackAppSub", parent=styles["Normal"],
        fontName="Helvetica", fontSize=6.3, leading=8.4, textColor=p["muted"], alignment=TA_LEFT,
    )
    init_style = ParagraphStyle(
        "OutInit", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=p["gold_soft"], alignment=TA_CENTER,
    )
    app_init_style = ParagraphStyle(
        "AppInit", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=p["white"], alignment=TA_CENTER,
    )

    # ── LEFT HALF OF SIDE A: BACK COVER ──────────────────────────────────────
    back_banner = Table(
        [[Paragraph("LIBRARY DIRECTORY &amp; CARD INFORMATION", back_hdr_style)]],
        colWidths=[inner_w],
    )
    back_banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["dark_green"]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, -1), 1.5, p["gold"]),
    ]))

    def back_row(label, value):
        return [
            Paragraph(esc(label.upper()), back_lbl_style),
            Paragraph(esc(value), back_val_style),
        ]

    lib_rows = [
        back_row("Library Name", ctx["lib_name"]),
        back_row("Library Code", ctx["lib_code"] or "Registered"),
        back_row("Address", ctx["lib_address"]),
        back_row("Contact No.", ctx["lib_phone"]),
        back_row("Official Email", ctx["lib_email"]),
        back_row("Website", ctx["lib_website"]),
    ]
    lib_table = Table(lib_rows, colWidths=[25 * mm, 64 * mm])
    lib_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.7, p["forest"]),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, p["border"]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]))

    care_box = Table(
        [
            [Paragraph("CARD CUSTODY &amp; RETURN INSTRUCTIONS", back_sec_style)],
            [Paragraph(
                "This membership credential remains the property of the issuing library. "
                "Please present it at the circulation desk for borrowing/returning books. "
                "If found, kindly return it to the Library Administrator at the address listed above.",
                back_note_style,
            )],
        ],
        colWidths=[inner_w],
    )
    care_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["pale_tint"]),
        ("BOX", (0, 0), (-1, -1), 0.6, p["border"]),
        ("LINEBEFORE", (0, 0), (0, -1), 2.2, p["forest"]),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    app_logo_flow = _make_rl_image(ctx["app_logo_png"], 11 * mm, 11 * mm)
    if app_logo_flow is None:
        app_logo_flow = Paragraph("<b>DG</b>", app_init_style)

    app_text_block = [
        Paragraph(f"Powered by <b>{esc(ctx['app_name'])}</b>", app_title_style),
        Paragraph(f"Developed by <b>{esc(ctx['company_name'])}</b>", app_sub_style),
        Paragraph(f"Platform Website: {esc(ctx['app_website'])}", app_sub_style),
    ]
    app_card = Table([[app_logo_flow, app_text_block]], colWidths=[14 * mm, inner_w - 14 * mm])
    app_card.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.6, p["gold"]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]))

    back_cover_flow = Table(
        [
            [back_banner],
            [[Paragraph("ISSUING LIBRARY DETAILS", back_sec_style), Spacer(1, 1.4 * mm), lib_table]],
            [care_box],
            [[Paragraph("DIGITAL PLATFORM ATTRIBUTION", back_sec_style), Spacer(1, 1.2 * mm), app_card]],
        ],
        colWidths=[inner_w],
        rowHeights=[10 * mm, 59 * mm, 30 * mm, 32.4 * mm],
    )
    back_cover_flow.setStyle(TableStyle([
        ("VALIGN", (0, 0), (0, 0), "TOP"),
        ("VALIGN", (0, 1), (0, 2), "MIDDLE"),
        ("VALIGN", (0, 3), (0, 3), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    # ── RIGHT HALF OF SIDE A: FRONT COVER (Library Branding First, Vertically Centered!) ──
    top_ornament = Table(
        [[Paragraph("OFFICIAL LIBRARY CREDENTIAL", cover_tag_style)]],
        colWidths=[inner_w],
    )
    top_ornament.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["dark_green"]),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LINEBELOW", (0, 0), (-1, -1), 1.5, p["gold"]),
    ]))

    lib_logo = _make_rl_image(ctx["lib_logo_png"], 29 * mm, 29 * mm)
    if lib_logo is None:
        lib_logo = Paragraph(esc(ctx["lib_name"][:2].upper()), init_style)

    cover_ribbon = Table(
        [
            [Paragraph("LIBRARY MEMBERSHIP CARD", ribbon_style)],
            [Paragraph(f"MEMBER PASSBOOK &middot; {esc(ctx['role_display'].upper())} EDITION", ribbon_sub_style)],
        ],
        colWidths=[inner_w],
    )
    cover_ribbon.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["forest"]),
        ("BOX", (0, 0), (-1, -1), 1.0, p["gold"]),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
    ]))

    identity_blocks = [
        Paragraph(esc(ctx["lib_name"].upper()), cover_title_style),
    ]
    if ctx["institute_name"] and ctx["institute_name"].lower() != ctx["lib_name"].lower():
        identity_blocks.append(Spacer(1, 0.8 * mm))
        identity_blocks.append(Paragraph(esc(ctx["institute_name"]), cover_inst_style))
    identity_blocks.append(Spacer(1, 1.4 * mm))
    identity_blocks.append(Paragraph(esc(ctx["lib_address"]), cover_addr_style))
    identity_blocks.append(Spacer(1, 2.2 * mm))
    identity_blocks.append(HRFlowable(width="48%", thickness=0.8, color=p["gold"], hAlign="CENTER"))
    identity_blocks.append(Spacer(1, 2.0 * mm))
    identity_blocks.append(Paragraph(f"&ldquo;{esc(ctx['lib_tagline'])}&rdquo;", cover_tagline_style))

    front_center_hero = [
        lib_logo,
        Spacer(1, 4.5 * mm),
        *identity_blocks,
        Spacer(1, 5.5 * mm),
        cover_ribbon,
    ]

    front_app_logo = _make_rl_image(ctx["app_logo_png"], 6.0 * mm, 6.0 * mm)
    if front_app_logo is not None:
        front_bottom_credit = Table(
            [[front_app_logo, Paragraph(f"Powered by <b>{esc(ctx['app_name'])}</b>", ParagraphStyle("OutTinyLeft", parent=tiny_brand_style, alignment=TA_LEFT))]],
            colWidths=[8 * mm, 46 * mm],
        )
        front_bottom_credit.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (0, 0), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 1),
            ("RIGHTPADDING", (0, 0), (-1, -1), 1),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        front_bottom_credit.hAlign = "CENTER"
    else:
        front_bottom_credit = Paragraph(f"Powered by {esc(ctx['app_name'])}", tiny_brand_style)

    front_cover_flow = Table(
        [
            [top_ornament],
            [front_center_hero],
            [front_bottom_credit],
        ],
        colWidths=[inner_w],
        rowHeights=[10 * mm, 105.4 * mm, 16 * mm],
    )
    front_cover_flow.setStyle(TableStyle([
        ("VALIGN", (0, 0), (0, 0), "TOP"),
        ("VALIGN", (0, 1), (0, 1), "MIDDLE"),
        ("VALIGN", (0, 2), (0, 2), "BOTTOM"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    spread = Table(
        [[back_cover_flow, "", front_cover_flow]],
        colWidths=[panel_w, gutter_w, panel_w],
        rowHeights=[panel_h],
    )
    spread.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, 0), p["white"]),
        ("BACKGROUND", (2, 0), (2, 0), p["cream"]),
        ("BOX", (0, 0), (0, 0), 1.6, p["forest"]),
        ("BOX", (2, 0), (2, 0), 1.6, p["forest"]),
        ("LINEBELOW", (0, 0), (0, 0), 2.2, p["gold"]),
        ("LINEBELOW", (2, 0), (2, 0), 2.2, p["gold"]),
        ("LEFTPADDING", (0, 0), (0, 0), 3 * mm),
        ("RIGHTPADDING", (0, 0), (0, 0), 3 * mm),
        ("TOPPADDING", (0, 0), (0, 0), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (0, 0), 3 * mm),
        ("LEFTPADDING", (2, 0), (2, 0), 3 * mm),
        ("RIGHTPADDING", (2, 0), (2, 0), 3 * mm),
        ("TOPPADDING", (2, 0), (2, 0), 3 * mm),
        ("BOTTOMPADDING", (2, 0), (2, 0), 3 * mm),
        ("LEFTPADDING", (1, 0), (1, 0), 0),
        ("RIGHTPADDING", (1, 0), (1, 0), 0),
        ("TOPPADDING", (1, 0), (1, 0), 0),
        ("BOTTOMPADDING", (1, 0), (1, 0), 0),
    ]))
    return spread


def _build_inside_spread_flowable(ctx: dict) -> Table:
    """
    Build Side B (Inside Design):
      Left Panel  = Circular Library Logo + Member Photo + all 17 Member Information fields
      Right Panel = Barcode TOP + Verification Instructions + Dynamic QR BOTTOM + Authority + Company Logo
    """
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

    styles = getSampleStyleSheet()
    p = ctx["palette"]
    member = ctx["member"]
    esc = lambda v: _xml_escape(str(v or ""))

    panel_w = 95 * mm
    gutter_w = 10 * mm
    inner_w = 89 * mm
    panel_h = 137.8 * mm

    hdr_style = ParagraphStyle(
        "InHdr", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.6, leading=10, textColor=p["white"], alignment=TA_CENTER,
    )
    lib_mini_style = ParagraphStyle(
        "InLibMini", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.8, leading=8.8, textColor=p["gold_soft"], alignment=TA_CENTER,
    )
    lbl_style = ParagraphStyle(
        "InLbl", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=5.5, leading=7.2, textColor=p["muted"], alignment=TA_LEFT,
    )
    val_style = ParagraphStyle(
        "InVal", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.8, leading=8.8, textColor=p["ink"], alignment=TA_LEFT,
    )
    val_active_style = ParagraphStyle(
        "InValAct", parent=val_style, textColor=p["status_active"],
    )
    val_inactive_style = ParagraphStyle(
        "InValInact", parent=val_style, textColor=p["status_inactive"],
    )
    bc_lbl_style = ParagraphStyle(
        "InBcLbl", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=5.9, leading=7.8, textColor=p["forest"], alignment=TA_CENTER,
    )
    bc_id_style = ParagraphStyle(
        "InBcId", parent=styles["Normal"],
        fontName="Courier-Bold", fontSize=11, leading=13, textColor=p["dark_green"], alignment=TA_CENTER,
    )
    caption_style = ParagraphStyle(
        "InCaption", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.8, leading=9, textColor=p["dark_green"], alignment=TA_CENTER,
    )
    sub_cap_style = ParagraphStyle(
        "InSubCap", parent=styles["Normal"],
        fontName="Helvetica", fontSize=6.0, leading=8, textColor=p["muted"], alignment=TA_CENTER,
    )
    sec_style = ParagraphStyle(
        "InSec", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=7.0, leading=9.2, textColor=p["forest"], alignment=TA_LEFT,
    )
    rule_style = ParagraphStyle(
        "InRule", parent=styles["Normal"],
        fontName="Helvetica", fontSize=6.4, leading=8.6, textColor=p["ink"], alignment=TA_LEFT,
    )
    sign_style = ParagraphStyle(
        "InSign", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=6.4, leading=8.5, textColor=p["dark_green"], alignment=TA_CENTER,
    )
    seal_style = ParagraphStyle(
        "InSeal", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=5.8, leading=7.8, textColor=p["muted"], alignment=TA_CENTER,
    )
    footer_style = ParagraphStyle(
        "InFooter", parent=styles["Normal"],
        fontName="Helvetica", fontSize=5.8, leading=7.8, textColor=p["muted"], alignment=TA_CENTER,
    )
    init_style = ParagraphStyle(
        "InInit", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=p["white"], alignment=TA_CENTER,
    )

    # ── INSIDE LEFT PANEL: Circular Library Logo + 17 Member Fields + Barcode ──
    inside_lib_logo = _make_rl_image(ctx["lib_logo_png"], 8.5 * mm, 8.5 * mm)
    left_banner_title = [
        Paragraph("MEMBER INFORMATION &amp; CREDENTIALS", hdr_style),
        Paragraph(esc(ctx["lib_name"]), lib_mini_style),
    ]
    if inside_lib_logo is not None:
        left_banner = Table(
            [[inside_lib_logo, left_banner_title]],
            colWidths=[11 * mm, inner_w - 11 * mm],
        )
        left_banner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), p["dark_green"]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (0, 0), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("LINEBELOW", (0, 0), (-1, -1), 1.4, p["gold"]),
        ]))
    else:
        left_banner = Table(
            [
                [Paragraph("MEMBER INFORMATION &amp; CREDENTIALS", hdr_style)],
                [Paragraph(esc(ctx["lib_name"]), lib_mini_style)],
            ],
            colWidths=[inner_w],
        )
        left_banner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), p["dark_green"]),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LINEBELOW", (0, 0), (-1, -1), 1.4, p["gold"]),
        ]))

    def field_cell(label: str, value: str):
        v_style = val_style
        if label == "Membership Status":
            v_style = val_active_style if ctx["is_active_member"] else val_inactive_style
        return [
            Paragraph(esc(label.upper()), lbl_style),
            Paragraph(esc(value), v_style),
        ]

    # Put Member Photo right alongside core member information on Inside Left Panel
    photo_flow = _make_rl_image(ctx["photo_png"], 21 * mm, 26 * mm)
    if photo_flow is None:
        initial = (getattr(member, "full_name", "M") or "M")[:1].upper()
        photo_flow = Table(
            [[Paragraph(esc(initial), init_style)]],
            colWidths=[20 * mm], rowHeights=[24 * mm],
        )
        photo_flow.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), p["forest"]),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))

    photo_card = Table(
        [
            [photo_flow],
            [Paragraph("<b>Member Photo</b>", caption_style)],
        ],
        colWidths=[25 * mm],
    )
    photo_card.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.8, p["forest"]),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))

    fields = ctx["member_fields_17"]
    # Core 4 fields sit right beside Member Photo (Member Name, Membership ID, Status, Member Type)
    fields_by_key = dict(fields)
    core_keys = ("Member Name", "Membership ID", "Membership Status", "Member Type")
    core_rows = [
        [
            field_cell("Member Name", fields_by_key["Member Name"]),
            field_cell("Membership ID", fields_by_key["Membership ID"]),
        ],
        [
            field_cell("Membership Status", fields_by_key["Membership Status"]),
            field_cell("Member Type", fields_by_key["Member Type"]),
        ],
    ]
    core_grid = Table(core_rows, colWidths=[31 * mm, 31 * mm])
    core_grid.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.7, p["forest"]),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, p["border"]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    photo_identity_row = Table(
        [[photo_card, core_grid]],
        colWidths=[27 * mm, 62 * mm],
    )
    photo_identity_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    # Remaining 12 paired fields + full-width Registered Address
    remaining_paired = [
        (k, v) for k, v in fields[:-1]
        if k not in core_keys
    ]
    addr_label, addr_val = fields[-1]

    info_rows = []
    for idx in range(0, len(remaining_paired), 2):
        k1, v1 = remaining_paired[idx]
        if idx + 1 < len(remaining_paired):
            k2, v2 = remaining_paired[idx + 1]
            info_rows.append([field_cell(k1, v1), field_cell(k2, v2)])
        else:
            info_rows.append([field_cell(k1, v1), Paragraph("", val_style)])

    addr_row_idx = len(info_rows)
    info_rows.append([field_cell(addr_label, addr_val[:140]), ""])

    info_grid = Table(info_rows, colWidths=[44.5 * mm, 44.5 * mm])
    info_grid.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.7, p["forest"]),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, p["border"]),
        ("SPAN", (0, addr_row_idx), (1, addr_row_idx)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
    ]))

    inside_left_flow = Table(
        [
            [left_banner],
            [photo_identity_row],
            [info_grid],
        ],
        colWidths=[inner_w],
        rowHeights=[12 * mm, 36 * mm, 83.4 * mm],
    )
    inside_left_flow.setStyle(TableStyle([
        ("VALIGN", (0, 0), (0, 0), "TOP"),
        ("VALIGN", (0, 1), (0, 1), "MIDDLE"),
        ("VALIGN", (0, 2), (0, 2), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    # ── INSIDE RIGHT PANEL: Barcode TOP + Verification Instructions + QR BOTTOM + Company Logo ─
    right_banner = Table(
        [
            [Paragraph("BARCODE, VERIFICATION QR &amp; RULES", hdr_style)],
            [Paragraph("VALIDATED DIGITAL MEMBERSHIP CREDENTIAL", lib_mini_style)],
        ],
        colWidths=[inner_w],
    )
    right_banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["dark_green"]),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, -1), 1.4, p["gold"]),
    ]))

    # TOP: Scannable Code128 Barcode + Human-readable Member ID
    barcode_img = _make_rl_image(ctx["bc_png"], 80 * mm, 10.5 * mm)
    barcode_rows = [[Paragraph("MEMBER IDENTIFICATION NUMBER &amp; CIRCULATION BARCODE", bc_lbl_style)]]
    if barcode_img is not None:
        barcode_rows.append([barcode_img])
    barcode_rows.append([Paragraph(esc(member.member_id), bc_id_style)])

    barcode_box = Table(barcode_rows, colWidths=[inner_w])
    barcode_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.9, p["forest"]),
        ("LINEABOVE", (0, 0), (-1, 0), 1.8, p["gold"]),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))

    # MIDDLE: Verification & Usage Rules
    rules_box = Table(
        [
            [Paragraph("MEMBERSHIP VERIFICATION &amp; INSTRUCTIONS", sec_style)],
            [Paragraph("<b>1. Online Verification:</b> Scan the QR Code below to open the live verification portal and confirm card authenticity.", rule_style)],
            [Paragraph("<b>2. Circulation Desk:</b> Present this Membership Card / Barcode every time while issuing or returning library books.", rule_style)],
            [Paragraph("<b>3. Loss or Damage:</b> This card is strictly non-transferable. Report loss immediately to the Library Administrator.", rule_style)],
            [Paragraph("<b>4. Card Rules:</b> Fold gently along the center spine; tampering, lamination damage, or alteration invalidates the card.", rule_style)],
        ],
        colWidths=[inner_w],
    )
    rules_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.7, p["border"]),
        ("LINEBEFORE", (0, 0), (0, -1), 2.2, p["forest"]),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
    ]))

    # BOTTOM: Dynamic Verification QR (Left) + Official Seal & Authorized Librarian (Right)
    qr_img = _make_rl_image(ctx["qr_png"], 24 * mm, 24 * mm)
    qr_card = Table(
        [
            [Paragraph("<b>Verification QR</b>", caption_style)],
            [qr_img if qr_img is not None else Paragraph("QR", caption_style)],
            [Paragraph("Scan to verify online", sub_cap_style)],
        ],
        colWidths=[35 * mm],
    )
    qr_card.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.8, p["forest"]),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))

    seal_box = Table(
        [
            [Paragraph("OFFICIAL<br/>LIBRARY SEAL", seal_style)],
        ],
        colWidths=[48 * mm],
        rowHeights=[12 * mm],
    )
    seal_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
        ("BOX", (0, 0), (-1, -1), 0.7, p["gold"]),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))

    right_authority_stack = [
        seal_box,
        Spacer(1, 5.5 * mm),
        HRFlowable(width="92%", thickness=0.7, color=p["dark_green"], hAlign="CENTER"),
        Spacer(1, 0.8 * mm),
        Paragraph("Authorized Librarian", sign_style),
        Paragraph(f"Issuing Authority &middot; {esc(ctx['lib_name'])}", sub_cap_style),
    ]

    qr_and_authority_row = Table(
        [[qr_card, right_authority_stack]],
        colWidths=[37 * mm, 52 * mm],
    )
    qr_and_authority_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    inside_app_logo = _make_rl_image(ctx["app_logo_png"], 6.5 * mm, 6.5 * mm)
    footer_note = Paragraph(
        f"Powered by <b>{esc(ctx['app_name'])}</b> &middot; {esc(ctx['company_name'])} &middot; Fold along center spine",
        ParagraphStyle("InFooterLeft", parent=footer_style, alignment=TA_LEFT),
    )
    if inside_app_logo is not None:
        inside_company_footer = Table(
            [[inside_app_logo, footer_note]],
            colWidths=[8.5 * mm, inner_w - 8.5 * mm],
        )
        inside_company_footer.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), p["white"]),
            ("BOX", (0, 0), (-1, -1), 0.5, p["border"]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (0, 0), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
    else:
        inside_company_footer = Paragraph(
            f"Powered by {esc(ctx['app_name'])} &middot; Fold along center spine to form A6 Library Booklet",
            footer_style,
        )

    inside_right_flow = Table(
        [
            [right_banner],
            [barcode_box],
            [rules_box],
            [qr_and_authority_row],
            [inside_company_footer],
        ],
        colWidths=[inner_w],
        rowHeights=[11 * mm, 26 * mm, 38 * mm, 44.4 * mm, 12 * mm],
    )
    inside_right_flow.setStyle(TableStyle([
        ("VALIGN", (0, 0), (0, 0), "TOP"),
        ("VALIGN", (0, 1), (0, 3), "MIDDLE"),
        ("VALIGN", (0, 4), (0, 4), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    spread = Table(
        [[inside_left_flow, "", inside_right_flow]],
        colWidths=[panel_w, gutter_w, panel_w],
        rowHeights=[panel_h],
    )
    spread.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, 0), p["cream"]),
        ("BACKGROUND", (2, 0), (2, 0), p["cream"]),
        ("BOX", (0, 0), (0, 0), 1.6, p["forest"]),
        ("BOX", (2, 0), (2, 0), 1.6, p["forest"]),
        ("LINEBELOW", (0, 0), (0, 0), 2.2, p["gold"]),
        ("LINEBELOW", (2, 0), (2, 0), 2.2, p["gold"]),
        ("LEFTPADDING", (0, 0), (0, 0), 3 * mm),
        ("RIGHTPADDING", (0, 0), (0, 0), 3 * mm),
        ("TOPPADDING", (0, 0), (0, 0), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (0, 0), 3 * mm),
        ("LEFTPADDING", (2, 0), (2, 0), 3 * mm),
        ("RIGHTPADDING", (2, 0), (2, 0), 3 * mm),
        ("TOPPADDING", (2, 0), (2, 0), 3 * mm),
        ("BOTTOMPADDING", (2, 0), (2, 0), 3 * mm),
        ("LEFTPADDING", (1, 0), (1, 0), 0),
        ("RIGHTPADDING", (1, 0), (1, 0), 0),
        ("TOPPADDING", (1, 0), (1, 0), 0),
        ("BOTTOMPADDING", (1, 0), (1, 0), 0),
    ]))
    return spread


def _render_a5_pages(
    ctx: dict,
    *,
    sides: tuple[str, ...],
    bleed: bool = False,
) -> bytes:
    """Render one or both A5 Landscape sides ('outside', 'inside') into CMYK print-ready PDF bytes."""
    pad = BLEED_SIZE if bleed else 0.0
    pagesize = (A5_LANDSCAPE_W + 2 * pad, A5_LANDSCAPE_H + 2 * pad)
    margin = 5 * mm + pad
    frame_w = pagesize[0] - 2 * margin
    frame_h = pagesize[1] - 2 * margin

    palette = ctx["palette"]
    lib_name = ctx["lib_name"]

    def make_on_page(is_outside: bool):
        def _on_page(canvas_obj, doc):
            _draw_sheet_background_and_guides(
                canvas_obj,
                palette,
                bleed=bleed,
                is_outside=is_outside,
                lib_name=lib_name,
            )
        return _on_page

    page_templates = []
    for side_key in sides:
        is_outside = (side_key == "outside")
        frame = Frame(
            margin,
            margin,
            frame_w,
            frame_h,
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
            id=f"frame_{side_key}",
        )
        page_templates.append(
            PageTemplate(id=side_key, frames=[frame], onPage=make_on_page(is_outside))
        )

    buffer = io.BytesIO()
    doc = BaseDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        pageTemplates=page_templates,
        title=f"Membership Card A5 - {ctx['member'].member_id}",
        author=lib_name,
    )

    story = []
    for idx, side_key in enumerate(sides):
        if idx > 0:
            story.append(NextPageTemplate(side_key))
            story.append(PageBreak())
        spread = (
            _build_outside_spread_flowable(ctx)
            if side_key == "outside"
            else _build_inside_spread_flowable(ctx)
        )
        story.append(
            KeepInFrame(
                frame_w,
                frame_h,
                [spread],
                mode="shrink",
                hAlign="CENTER",
                vAlign="MIDDLE",
            )
        )

    doc.build(story)
    return buffer.getvalue()


def build_member_outside_a5_pdf(
    member,
    library=None,
    verify_url: str | None = None,
    *,
    request=None,
    bleed: bool = False,
) -> tuple[bytes, str]:
    """Generate Side A (Outside Design: Back Cover + Front Cover) A5 Landscape PDF."""
    ctx = _extract_card_context(member, library=library, verify_url=verify_url, request=request)
    pdf_bytes = _render_a5_pages(ctx, sides=("outside",), bleed=bleed)
    suffix = "_press_bleed" if bleed else ""
    filename = sanitize_filename(
        f"membership_card_A5_outside_{member.member_id}{suffix}.pdf",
        default="membership_card_A5_outside.pdf",
    )
    return pdf_bytes, filename


def build_member_inside_a5_pdf(
    member,
    library=None,
    verify_url: str | None = None,
    *,
    request=None,
    bleed: bool = False,
) -> tuple[bytes, str]:
    """Generate Side B (Inside Design: 17 Member Fields + Barcode + Photo + Verification QR) PDF."""
    ctx = _extract_card_context(member, library=library, verify_url=verify_url, request=request)
    pdf_bytes = _render_a5_pages(ctx, sides=("inside",), bleed=bleed)
    suffix = "_press_bleed" if bleed else ""
    filename = sanitize_filename(
        f"membership_card_A5_{member.member_id}{suffix}.pdf",
        default="membership_card_A5.pdf",
    )
    return pdf_bytes, filename


def build_member_duplex_a5_pdf(
    member,
    library=None,
    verify_url: str | None = None,
    *,
    request=None,
    bleed: bool = False,
) -> tuple[bytes, str]:
    """Generate 2-page Print-Ready Duplex PDF (Page 1 = Outside Design, Page 2 = Inside Design)."""
    ctx = _extract_card_context(member, library=library, verify_url=verify_url, request=request)
    pdf_bytes = _render_a5_pages(ctx, sides=("outside", "inside"), bleed=bleed)
    suffix = "_press_bleed" if bleed else ""
    filename = sanitize_filename(
        f"membership_card_A5_duplex_{member.member_id}{suffix}.pdf",
        default="membership_card_A5_duplex.pdf",
    )
    return pdf_bytes, filename


def build_member_membership_a5_pdf(
    member,
    library=None,
    verify_url: str | None = None,
    *,
    side: str = "inside",
    bleed: bool = False,
    request=None,
) -> tuple[bytes, str]:
    """
    Generate Print-Ready A5 Landscape Foldable Library Membership Card PDF.
      - side='inside'  (default): 1-page Side B Inside Design (all 17 fields, Barcode, Photo, QR)
      - side='outside'          : 1-page Side A Outside Design (Front Cover & Back Cover)
      - side='duplex'           : 2-page Duplex PDF (Side A Outside + Side B Inside)
    """
    side_norm = (side or "inside").strip().lower()
    if side_norm == "outside":
        return build_member_outside_a5_pdf(
            member, library=library, verify_url=verify_url, request=request, bleed=bleed
        )
    if side_norm == "duplex":
        return build_member_duplex_a5_pdf(
            member, library=library, verify_url=verify_url, request=request, bleed=bleed
        )
    return build_member_inside_a5_pdf(
        member, library=library, verify_url=verify_url, request=request, bleed=bleed
    )


def build_member_id_card_pdf(
    member,
    library=None,
    verify_url: str | None = None,
    *,
    side: str = "inside",
    bleed: bool = False,
    request=None,
) -> tuple[bytes, str]:
    """Alias dispatching to `build_member_membership_a5_pdf`."""
    return build_member_membership_a5_pdf(
        member,
        library=library,
        verify_url=verify_url,
        side=side,
        bleed=bleed,
        request=request,
    )


def _to_data_uri(png_bytes: bytes | None) -> str:
    if not png_bytes:
        return ""
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")


def build_member_card_preview_context(
    member,
    *,
    library=None,
    verify_url: str | None = None,
    request=None,
) -> dict:
    """
    Return template context for the interactive Complete Preview Studio:
      - Front Cover, Back Cover, Inside Left Panel, Inside Right Panel, and Folded Card Mockup.
    """
    ctx = _extract_card_context(member, library=library, verify_url=verify_url, request=request)
    lib_initials = "".join(w[0].upper() for w in ctx["lib_name"].split()[:2]) or "LB"
    member_initial = (getattr(member, "full_name", "M") or "M")[:1].upper()
    return {
        **ctx,
        "lib_initials": lib_initials,
        "member_initial": member_initial,
        "photo_data_uri": _to_data_uri(ctx["photo_png"]),
        "lib_logo_data_uri": _to_data_uri(ctx["lib_logo_png"]),
        "app_logo_data_uri": _to_data_uri(ctx["app_logo_png"]),
        "qr_data_uri": _to_data_uri(ctx["qr_png"]),
        "barcode_data_uri": _to_data_uri(ctx["bc_png"]),
    }
