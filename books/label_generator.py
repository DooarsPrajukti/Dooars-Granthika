"""A4 PDF generator for paired copy-number and book-information stickers."""

from __future__ import annotations

import io
import math
import os
import re
import tempfile

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from core.code_images import make_code128_png_bytes
from core.security import sanitize_filename


PAGE_W, PAGE_H = A4
PAGE_MARGIN = 8 * mm
LABEL_GAP = 2 * mm
PAIR_GAP = 2 * mm
COPY_STICKER_SIZE_MM = (28.0, 25.0)
BOOK_STICKER_SIZE_MM = (65.0, 25.0)

NAVY = colors.HexColor("#17365d")
TEAL = colors.HexColor("#1496a5")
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
    """Return fixed-size paired sticker positions for A4 without scaling."""
    if copy_count < 1:
        raise ValueError("Select at least one physical book to generate labels.")
    available_width = PAGE_W - 2 * PAGE_MARGIN
    available_height = PAGE_H - 2 * PAGE_MARGIN
    copy_width, copy_height = (value * mm for value in COPY_STICKER_SIZE_MM)
    book_width = BOOK_STICKER_SIZE_MM[0] * mm
    pair_width = copy_width + PAIR_GAP + book_width
    columns = int((available_width + LABEL_GAP) // (pair_width + LABEL_GAP))
    rows = int((available_height + LABEL_GAP) // (copy_height + LABEL_GAP))
    capacity = columns * rows
    grid_width = columns * pair_width + (columns - 1) * LABEL_GAP
    grid_height = rows * copy_height + (rows - 1) * LABEL_GAP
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
        x = grid_left + column * (pair_width + LABEL_GAP)
        y = grid_top - sticker_height - row * (sticker_height + LABEL_GAP)
        positions.append((x, y))
    return positions


def _fit_text(pdf, text, x, y, max_width, *, font, size, minimum=4.5, color=NAVY):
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


def _draw_image(pdf, image_bytes, x, y, box_width, box_height):
    image = ImageReader(io.BytesIO(image_bytes))
    source_width, source_height = image.getSize()
    scale = min(box_width / source_width, box_height / source_height)
    width = source_width * scale
    height = source_height * scale
    pdf.drawImage(
        image,
        x + (box_width - width) / 2,
        y + (box_height - height) / 2,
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
    pdf.setFillColor(colors.white)
    pdf.circle(x + size / 2, y + size / 2, size / 2 - 0.4, stroke=1, fill=1)
    pdf.setFillColor(NAVY)
    pdf.setFont("Helvetica-Bold", max(4.0, size / mm * 0.65))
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
    pdf.setLineWidth(0.6)
    pdf.setStrokeColor(TEAL)
    pdf.setFillColor(colors.white)
    pdf.roundRect(x, y, width, height, 1.8 * mm, stroke=1, fill=1)
    pdf.setFillColor(TEAL)
    pdf.roundRect(x, y + height - 2.2 * mm, width, 2.2 * mm, 1.8 * mm, stroke=0, fill=1)
    pdf.setFillColor(NAVY)
    pdf.setFont(font, 8)
    pdf.drawCentredString(x + width / 2, y + height - 8.5 * mm, "COPY NO.")
    number = f"{values['copy_number']:03d}"
    pdf.setFont("Helvetica-Bold", 21)
    number_size = 21
    while pdfmetrics.stringWidth(number, "Helvetica-Bold", number_size) > width - 4 * mm:
        number_size -= 1
        pdf.setFont("Helvetica-Bold", number_size)
    pdf.drawCentredString(x + width / 2, y + 5.0 * mm, number)


def _draw_book_sticker(pdf, copy_obj, x, y, width, height, *, library_name, library_logo, font):
    values = _copy_values(copy_obj)
    pdf.setLineWidth(0.6)
    pdf.setStrokeColor(TEAL)
    pdf.setFillColor(colors.white)
    pdf.roundRect(x, y, width, height, 1.8 * mm, stroke=1, fill=1)
    pad = 2.2 * mm
    content_width = width - 2 * pad
    logo_size = 4.5 * mm
    logo_x = x + pad + 5.5 * mm
    _draw_logo(pdf, library_logo, logo_x, y + height - 5.3 * mm, logo_size, font)
    pdf.setFillColor(TEAL)
    pdf.setFont("Helvetica", 3.5)
    pdf.drawCentredString(logo_x + logo_size / 2, y + height - 6.8 * mm,
                          "Powered by Dooars Granthika")
    _fit_text(pdf, library_name or "Dooars Granthika", logo_x + logo_size + 1.2 * mm,
              y + height - 3.8 * mm,
              content_width - (logo_x - (x + pad)) - logo_size - 1.2 * mm,
              font=font, size=7.0, minimum=5.0, color=NAVY)
    pdf.setStrokeColor(TEAL)
    pdf.setLineWidth(0.35)
    pdf.line(x + pad, y + height - 5.0 * mm, x + width - pad, y + height - 5.0 * mm)
    for index, (label, value) in enumerate((
        ("TITLE", values["title"]),
        ("AUTHOR", values["author"]),
        ("SUBJECT", values["subject"]),
        ("SHELF / COPY ID", f"{values['shelf']} · {values['copy_id']}"),
    )):
        _fit_text(pdf, f"{label}: {value}", x + pad, y + height - (9.3 + index * 2.0) * mm,
                  content_width, font=font, size=6.0 if index == 0 else 5.6,
                  minimum=4.2, color=NAVY if index == 0 else MUTED)

    barcode = make_code128_png_bytes(
        values["copy_id"], module_height=6.5, module_width=0.28,
        quiet_zone=1.0,
    )
    barcode_y = y + 0.45 * mm
    barcode_h = 8.8 * mm
    _draw_image(pdf, barcode, x + pad, barcode_y, content_width, barcode_h)


def build_book_labels_pdf(
    copies,
    *,
    library_name: str = "Dooars Granthika",
    library_logo=None,
    filename_hint: str = "book_labels",
) -> tuple[bytes, str]:
    """Build an A4 PDF with paired copy-number and information stickers per copy."""
    copies_list = list(copies)
    if not copies_list:
        raise ValueError("No physical copies found to generate labels.")
    layout = calculate_label_layout(len(copies_list))
    copy_width, copy_height = (value * mm for value in COPY_STICKER_SIZE_MM)
    book_width, book_height = (value * mm for value in BOOK_STICKER_SIZE_MM)
    pair_positions = _pair_positions(layout, copy_height)
    font = _register_unicode_font()

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, pageCompression=1)
    pdf.setTitle("Dooars Granthika Paired Book Stickers")
    pdf.setSubject(
        f"A4 portrait; {layout['page_capacity']} sticker pairs per page; "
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
