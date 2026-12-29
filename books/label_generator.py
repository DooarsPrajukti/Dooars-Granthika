"""A4 Landscape PDF generator for paired copy-number and large book-information stickers."""

from __future__ import annotations

import io
import math
import os
import re
import tempfile

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from core.code_images import make_code128_png_bytes
from core.security import sanitize_filename


PAGE_W, PAGE_H = landscape(A4)  # 297 x 210 mm
PAGE_MARGIN_X = 7.5 * mm
PAGE_MARGIN_Y = 5.5 * mm
COL_GAP = 6 * mm
ROW_GAP = 3.5 * mm
PAIR_GAP = 2.5 * mm
COPY_STICKER_SIZE_MM = (27.0, 37.0)
BOOK_STICKER_SIZE_MM = (108.0, 37.0)

NAVY = colors.HexColor("#17365d")
TEAL = colors.HexColor("#1496a5")
TEAL_DARK = colors.HexColor("#0e7490")
TEAL_TINT = colors.HexColor("#ecfeff")
BORDER_LIGHT = colors.HexColor("#cbd5e1")
MUTED = colors.HexColor("#526579")


def _register_unicode_font() -> str:
    """Use an installed Unicode font when available; Helvetica remains the fallback."""
    name = "DGLabelUnicode"
    if name in pdfmetrics.getRegisteredFontNames():
        return name

    candidates = [
        "C:/Windows/Fonts/Nirmala.ttf",
        "C:/Windows/Fonts/Nirmala.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansBengali-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            if path.lower().endswith(".ttc"):
                from fontTools.ttLib import TTCollection

                collection = TTCollection(path)
                with tempfile.NamedTemporaryFile(suffix=".ttf", delete=False) as temp_file:
                    temp_path = temp_file.name
                try:
                    collection.fonts[0].save(temp_path)
                    pdfmetrics.registerFont(TTFont(name, temp_path, validate=0))
                finally:
                    os.unlink(temp_path)
            else:
                pdfmetrics.registerFont(TTFont(name, path, validate=0))
            return name
        except Exception:
            continue
    return "Helvetica"


def calculate_label_layout(copy_count: int) -> dict:
    """Return fixed-size paired sticker positions for A4 Landscape (max 10 pairs per page)."""
    if copy_count < 1:
        raise ValueError("Select at least one physical book to generate labels.")
    available_width = PAGE_W - 2 * PAGE_MARGIN_X
    available_height = PAGE_H - 2 * PAGE_MARGIN_Y
    copy_width, copy_height = (value * mm for value in COPY_STICKER_SIZE_MM)
    book_width = BOOK_STICKER_SIZE_MM[0] * mm
    pair_width = copy_width + PAIR_GAP + book_width
    columns = int((available_width + COL_GAP) // (pair_width + COL_GAP))
    rows = int((available_height + ROW_GAP) // (copy_height + ROW_GAP))
    capacity = min(10, columns * rows)
    grid_width = columns * pair_width + (columns - 1) * COL_GAP
    grid_height = rows * copy_height + (rows - 1) * ROW_GAP
    return {
        "copy_count": copy_count,
        "page_capacity": capacity,
        "page_count": math.ceil(copy_count / capacity),
        "columns": columns,
        "rows": rows,
        "grid_width": grid_width,
        "grid_height": grid_height,
        "copy_size_mm": COPY_STICKER_SIZE_MM,
        "book_size_mm": BOOK_STICKER_SIZE_MM,
        "pair_size_mm": (pair_width / mm, copy_height / mm),
    }


def _pair_positions(layout, sticker_height):
    grid_left = (PAGE_W - layout["grid_width"]) / 2
    grid_top = (PAGE_H + layout["grid_height"]) / 2
    positions = []
    pair_width = layout["pair_size_mm"][0] * mm
    for index in range(layout["page_capacity"]):
        row, column = divmod(index, layout["columns"])
        x = grid_left + column * (pair_width + COL_GAP)
        y = grid_top - sticker_height - row * (sticker_height + ROW_GAP)
        positions.append((x, y))
    return positions


def _fit_text(pdf, text, x, y, max_width, *, font, size, minimum=5.0, color=NAVY):
    value = " ".join(str(text or "").split())
    pdf.setFillColor(color)
    pdf.setFont(font, size)
    while value and pdfmetrics.stringWidth(value, font, size) > max_width and size > minimum:
        size -= 0.25
        pdf.setFont(font, size)
    if value and pdfmetrics.stringWidth(value, font, size) > max_width:
        suffix = "..."
        while value and pdfmetrics.stringWidth(value + suffix, font, size) > max_width:
            value = value[:-1]
        value = value.rstrip() + suffix
    pdf.drawString(x, y, value)


def _draw_top_band(pdf, x, y, width, height, band_height, radius):
    """Draw a cleanly rounded top accent strip without bottom-corner artifacts."""
    pdf.saveState()
    path = pdf.beginPath()
    path.roundRect(x, y, width, height, radius)
    pdf.clipPath(path, stroke=0, fill=0)
    pdf.setFillColor(TEAL)
    pdf.rect(x, y + height - band_height, width, band_height, stroke=0, fill=1)
    pdf.restoreState()


def _draw_image(pdf, image_bytes, x, y, box_width, box_height, *, preserve_aspect: bool = True):
    image = ImageReader(io.BytesIO(image_bytes))
    source_width, source_height = image.getSize()
    if preserve_aspect:
        scale = min(box_width / source_width, box_height / source_height)
        width = source_width * scale
        height = source_height * scale
        draw_x = x + (box_width - width) / 2
        draw_y = y + (box_height - height) / 2
    else:
        width = box_width
        height = box_height
        draw_x = x
        draw_y = y
    pdf.drawImage(
        image,
        draw_x,
        draw_y,
        width=width,
        height=height,
        mask="auto",
    )


def _draw_logo(pdf, logo, x, y, size, font):
    if logo:
        try:
            _draw_image(pdf, bytes(logo), x, y, size, size)
            return
        except Exception:
            pass
    pdf.setLineWidth(0.55)
    pdf.setStrokeColor(TEAL)
    pdf.setFillColor(TEAL_TINT)
    pdf.circle(x + size / 2, y + size / 2, size / 2 - 0.3, stroke=1, fill=1)
    pdf.setFillColor(TEAL_DARK)
    pdf.setFont("Helvetica-Bold", max(4.5, size / mm * 0.85))
    pdf.drawCentredString(x + size / 2, y + size * 0.34, "DG")


def _copy_values(copy_obj):
    book = copy_obj.book
    category = book.category
    return {
        "book": book,
        "title": book.title or "Untitled",
        "author": book.author or "Not specified",
        "subject": category.name if category else "Uncategorised",
        "subject_code": _subject_code(category.name if category else ""),
        "shelf": book.shelf_location or "Not assigned",
        "copy_number": int(copy_obj.copy_number or 0),
        "copy_id": copy_obj.copy_id,
    }


def _subject_code(subject):
    words = [word for word in re.split(r"\s+", str(subject or "").strip()) if word]
    if len(words) > 1:
        code = "".join(word[0] for word in words if word[0].isalnum())
    else:
        code = "".join(character for character in str(subject or "") if character.isalnum())[:4]
    return (code or "GEN").upper()[:6]


def _draw_copy_sticker(pdf, copy_obj, x, y, width, height, *, font):
    values = _copy_values(copy_obj)
    radius = 1.8 * mm
    pdf.setLineWidth(0.75)
    pdf.setStrokeColor(TEAL)
    pdf.setFillColor(colors.white)
    pdf.roundRect(x, y, width, height, radius, stroke=1, fill=1)
    _draw_top_band(pdf, x, y, width, height, 2.0 * mm, radius)

    # Header label
    pdf.setFillColor(TEAL_DARK)
    pdf.setFont("Helvetica-Bold", 7.2)
    pdf.drawCentredString(x + width / 2, y + height - 6.8 * mm, "COPY NO.")

    pdf.setStrokeColor(BORDER_LIGHT)
    pdf.setLineWidth(0.4)
    pdf.line(x + 2.5 * mm, y + height - 8.6 * mm, x + width - 2.5 * mm, y + height - 8.6 * mm)

    # Prominent copy number in the middle
    number = f"{values['copy_number']:03d}"
    number_size = 20
    pdf.setFillColor(NAVY)
    pdf.setFont("Helvetica-Bold", number_size)
    while pdfmetrics.stringWidth(number, "Helvetica-Bold", number_size) > width - 4 * mm and number_size > 11:
        number_size -= 1
        pdf.setFont("Helvetica-Bold", number_size)
    pdf.drawCentredString(x + width / 2, y + 16.0 * mm, number)

    # Subject code pill
    pill_w = width - 5.0 * mm
    pill_h = 4.6 * mm
    pill_x = x + 2.5 * mm
    pill_y = y + 7.2 * mm
    pdf.setFillColor(TEAL_TINT)
    pdf.setStrokeColor(TEAL)
    pdf.setLineWidth(0.45)
    pdf.roundRect(pill_x, pill_y, pill_w, pill_h, 1.2 * mm, stroke=1, fill=1)
    pdf.setFillColor(TEAL_DARK)
    pdf.setFont("Helvetica-Bold", 6.5)
    pdf.drawCentredString(x + width / 2, pill_y + 1.4 * mm, values["subject_code"])

    # Short copy ID tail at bottom
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 5.2)
    pdf.drawCentredString(x + width / 2, y + 2.6 * mm, values["copy_id"][-8:])


def _draw_book_sticker(pdf, copy_obj, x, y, width, height, *, library_name, library_logo, font):
    values = _copy_values(copy_obj)
    radius = 1.8 * mm
    pdf.setLineWidth(0.75)
    pdf.setStrokeColor(TEAL)
    pdf.setFillColor(colors.white)
    pdf.roundRect(x, y, width, height, radius, stroke=1, fill=1)
    _draw_top_band(pdf, x, y, width, height, 2.0 * mm, radius)

    pad = 2.0 * mm
    content_width = width - 2 * pad  # 104.0 mm wide

    # Header band: Logo on left, Library Name beside it, Powered by tagline on far right
    logo_size = 5.0 * mm
    logo_x = x + pad
    logo_y = y + height - 7.3 * mm
    _draw_logo(pdf, library_logo, logo_x, logo_y, logo_size, font)

    tagline = "Powered by Dooars Granthika"
    tagline_font = "Helvetica"
    tagline_size = 5.2
    tagline_w = pdfmetrics.stringWidth(tagline, tagline_font, tagline_size)
    pdf.setFillColor(TEAL_DARK)
    pdf.setFont(tagline_font, tagline_size)
    pdf.drawRightString(x + width - pad, y + height - 5.6 * mm, tagline)

    lib_text_x = logo_x + logo_size + 1.8 * mm
    lib_max_w = max(25 * mm, content_width - logo_size - 1.8 * mm - tagline_w - 3.0 * mm)
    _fit_text(
        pdf,
        library_name or "Dooars Granthika",
        lib_text_x,
        y + height - 5.7 * mm,
        lib_max_w,
        font=font,
        size=8.0,
        minimum=5.8,
        color=NAVY,
    )

    pdf.setStrokeColor(BORDER_LIGHT)
    pdf.setLineWidth(0.45)
    pdf.line(x + pad, y + height - 8.0 * mm, x + width - pad, y + height - 8.0 * mm)

    # Metadata rows: 104.0 mm span with clean 2.85 mm spacing
    rows = (
        ("TITLE", values["title"], 7.2, 5.2, NAVY),
        ("AUTHOR", values["author"], 6.5, 5.0, MUTED),
        ("SUBJECT", values["subject"], 6.3, 4.9, MUTED),
        ("SHELF / ID", f"{values['shelf']}   |   {values['copy_id']}", 6.3, 4.9, NAVY),
    )
    first_row_y = y + height - 10.7 * mm
    for index, (label, val, size, minimum, color) in enumerate(rows):
        row_y = first_row_y - index * 2.85 * mm
        _fit_text(
            pdf,
            f"{label}: {val}",
            x + pad,
            row_y,
            content_width,
            font=font,
            size=size,
            minimum=minimum,
            color=color,
        )

    # Full-width, tall, wide-bar Code 128 barcode for reliable distance scanning
    box_x = x + pad
    box_y = y + 1.2 * mm
    box_h = 15.6 * mm
    pdf.setFillColor(colors.white)
    pdf.setStrokeColor(BORDER_LIGHT)
    pdf.setLineWidth(0.45)
    pdf.roundRect(box_x, box_y, content_width, box_h, 1.2 * mm, stroke=1, fill=1)

    barcode = make_code128_png_bytes(
        values["copy_id"],
        module_height=11.5,
        module_width=0.60,
        quiet_zone=2.5,
    )
    barcode_pad_x = 0.8 * mm
    barcode_img_y = box_y + 4.1 * mm
    barcode_img_h = box_h - 4.7 * mm
    _draw_image(
        pdf,
        barcode,
        box_x + barcode_pad_x,
        barcode_img_y,
        content_width - 2 * barcode_pad_x,
        barcode_img_h,
        preserve_aspect=False,
    )

    # Crisp human-readable Copy ID beneath the barcode
    pdf.setFillColor(NAVY)
    pdf.setFont("Helvetica-Bold", 7.4)
    pdf.drawCentredString(x + width / 2, box_y + 1.2 * mm, values["copy_id"])


def build_book_labels_pdf(
    copies,
    *,
    library_name: str = "Dooars Granthika",
    library_logo=None,
    filename_hint: str = "book_labels",
) -> tuple[bytes, str]:
    """Build an A4 Landscape PDF with paired copy-number and large information stickers (up to 10/page)."""
    copies_list = list(copies)
    if not copies_list:
        raise ValueError("No physical copies found to generate labels.")
    layout = calculate_label_layout(len(copies_list))
    copy_width, copy_height = (value * mm for value in COPY_STICKER_SIZE_MM)
    book_width, book_height = (value * mm for value in BOOK_STICKER_SIZE_MM)
    pair_positions = _pair_positions(layout, copy_height)
    font = _register_unicode_font()

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(PAGE_W, PAGE_H), pageCompression=1)
    pdf.setTitle("Dooars Granthika Paired Book Stickers")
    pdf.setSubject(
        f"A4 landscape; {layout['page_capacity']} sticker pairs per page; "
        f"copy {COPY_STICKER_SIZE_MM[0]:g}x{COPY_STICKER_SIZE_MM[1]:g} mm; "
        f"book {BOOK_STICKER_SIZE_MM[0]:g}x{BOOK_STICKER_SIZE_MM[1]:g} mm; print at 100%."
    )

    capacity = layout["page_capacity"]
    for page_start in range(0, len(copies_list), capacity):
        if page_start:
            pdf.showPage()
        page_copies = copies_list[page_start:page_start + capacity]
        for index, copy_obj in enumerate(page_copies):
            x, y = pair_positions[index]
            _draw_copy_sticker(pdf, copy_obj, x, y, copy_width, copy_height, font=font)
            _draw_book_sticker(
                pdf, copy_obj, x + copy_width + PAIR_GAP, y, book_width, book_height,
                library_name=library_name, library_logo=library_logo, font=font,
            )

    pdf.save()
    filename = sanitize_filename(f"{filename_hint}_paired_stickers.pdf", default="book_paired_stickers.pdf")
    return buffer.getvalue(), filename
