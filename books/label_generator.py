"""
books/label_generator.py
────────────────────────
ReportLab-based A4 printable Barcode + QR sticker-sheet PDF generator for BookCopy records.
"""

from __future__ import annotations

import io
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Table, TableStyle

from core.code_images import make_code128_png_bytes, make_qr_png_bytes
from core.security import sanitize_filename


def build_book_labels_pdf(copies, *, library_name: str = "Dooars Granthika", filename_hint: str = "book_labels") -> tuple[bytes, str]:
    """
    Build an A4 3-column printable sticker sheet PDF for *copies* (iterable of BookCopy).
    Each label includes Library name, Book title, Shelf location, Code128 barcode, QR code, and Copy ID.
    Returns ``(pdf_bytes, filename)``.
    """
    copies_list = list(copies)
    if not copies_list:
        raise ValueError("No physical copies found to generate labels.")

    styles = getSampleStyleSheet()
    lib_style = ParagraphStyle(
        "LabelLib",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=6.5,
        leading=8,
        textColor=colors.HexColor("#1e3a8a"),
    )
    title_style = ParagraphStyle(
        "LabelTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#111827"),
    )
    meta_style = ParagraphStyle(
        "LabelMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=6.5,
        leading=8,
        textColor=colors.HexColor("#4b5563"),
    )
    id_style = ParagraphStyle(
        "LabelCode",
        parent=styles["Normal"],
        fontName="Courier-Bold",
        fontSize=7.5,
        leading=9,
        textColor=colors.HexColor("#111827"),
    )

    cols = 3
    cell_w = 62 * mm
    lib_short = (library_name or "Dooars Granthika").strip()[:32]

    def _build_label_cell(copy_obj):
        book = copy_obj.book
        title = (book.title or "").strip()
        if len(title) > 42:
            title = title[:39] + "..."
        shelf = (book.shelf_location or "").strip()
        meta_parts = []
        if shelf:
            meta_parts.append(f"Shelf: {shelf}")
        if copy_obj.copy_number:
            meta_parts.append(f"Copy #{copy_obj.copy_number}")
        meta_text = " · ".join(meta_parts) or "Library Copy"

        qr_png = make_qr_png_bytes(copy_obj.copy_id, box_size=4, border=1)
        bc_png = make_code128_png_bytes(copy_obj.copy_id, module_height=6.5, module_width=0.22, quiet_zone=0.8)

        qr_img = RLImage(io.BytesIO(qr_png), width=14 * mm, height=14 * mm)
        bc_img = RLImage(io.BytesIO(bc_png), width=38 * mm, height=7 * mm)

        left_stack = [
            Paragraph(_xml_escape(lib_short), lib_style),
            Paragraph(_xml_escape(title), title_style),
            Paragraph(_xml_escape(meta_text), meta_style),
            bc_img,
            Paragraph(_xml_escape(copy_obj.copy_id), id_style),
        ]

        inner = Table([[left_stack, qr_img]], colWidths=[42 * mm, 16 * mm])
        inner.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, 0), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        return inner

    rows = []
    current_row = []
    for c in copies_list:
        current_row.append(_build_label_cell(c))
        if len(current_row) == cols:
            rows.append(current_row)
            current_row = []
    if current_row:
        while len(current_row) < cols:
            current_row.append("")
        rows.append(current_row)

    grid = Table(rows, colWidths=[cell_w] * cols, repeatRows=0)
    grid.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
    )
    doc.build([grid])
    buf.seek(0)
    fname = sanitize_filename(f"{filename_hint}_labels.pdf", default="book_labels.pdf")
    return buf.read(), fname
