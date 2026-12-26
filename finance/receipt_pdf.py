"""Single-page, print-ready PDF generation for payment receipts."""

from __future__ import annotations

import io
from decimal import Decimal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    KeepInFrame,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


INK = colors.HexColor("#172033")
BLUE = colors.HexColor("#1D4ED8")
MUTED = colors.HexColor("#64748B")
RULE = colors.HexColor("#E2E8F0")
PALE = colors.HexColor("#F8FAFC")
GREEN = colors.HexColor("#15803D")


def _money(value) -> str:
    try:
        return f"Rs. {Decimal(str(value or 0)):,.2f}"
    except Exception:
        return "Rs. 0.00"


def _p(value, style):
    return Paragraph(escape(str(value or "—")), style)


def build_payment_receipt_pdf(*, payment, library, fines=()) -> bytes:
    """Create a compact A4 receipt that is constrained to exactly one page."""
    styles = getSampleStyleSheet()
    library_style = ParagraphStyle(
        "ReceiptLibrary", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=16, leading=19, textColor=INK,
    )
    subtitle_style = ParagraphStyle(
        "ReceiptSubtitle", parent=styles["Normal"], fontSize=8, leading=10,
        textColor=MUTED,
    )
    title_style = ParagraphStyle(
        "ReceiptTitle", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=19, leading=22, textColor=BLUE, alignment=TA_RIGHT,
    )
    label_style = ParagraphStyle(
        "ReceiptLabel", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=7.5, leading=9.5, textColor=MUTED,
    )
    value_style = ParagraphStyle(
        "ReceiptValue", parent=styles["Normal"], fontName="Helvetica",
        fontSize=9, leading=12, textColor=INK, wordWrap="CJK",
    )
    amount_style = ParagraphStyle(
        "ReceiptAmount", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=23, leading=27, textColor=INK, alignment=TA_CENTER,
    )
    section_style = ParagraphStyle(
        "ReceiptSection", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=9, leading=11, textColor=BLUE,
    )
    small_style = ParagraphStyle(
        "ReceiptSmall", parent=styles["Normal"], fontSize=7.5, leading=10,
        textColor=MUTED,
    )
    right_style = ParagraphStyle(
        "ReceiptRight", parent=value_style, alignment=TA_RIGHT,
    )

    width, height = A4
    usable_width = width - 24 * mm
    usable_height = height - 24 * mm
    story = []

    raw_logo = getattr(library, "library_logo", None) or getattr(library, "logo", None)
    logo_cell = _p("DG", ParagraphStyle(
        "ReceiptLogoText", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=16, textColor=BLUE, alignment=TA_CENTER,
    ))
    if raw_logo:
        try:
            logo_stream = io.BytesIO(bytes(raw_logo))
            logo_stream.seek(0)
            logo_cell = Image(logo_stream, width=17 * mm, height=17 * mm, kind="proportional")
        except Exception:
            pass

    lib_name = getattr(library, "library_name", "") or "Dooars Granthika"
    header = Table(
        [[logo_cell, [_p(lib_name, library_style), _p("LIBRARY PAYMENT RECEIPT", subtitle_style)], _p("PAYMENT\nRECEIPT", title_style)]],
        colWidths=[22 * mm, usable_width - 58 * mm, 36 * mm],
    )
    header.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 0), (-1, -1), 1.3, BLUE),
    ]))
    story.extend([header, Spacer(1, 5 * mm)])

    receipt_no = (
        getattr(payment, "receipt_number", "")
        or getattr(payment, "gateway_payment_id", "")
        or f"DG-RCT-{payment.pk:08d}"
    )
    transaction_date = getattr(payment, "transaction_date", None)
    if transaction_date:
        try:
            from django.utils import timezone
            transaction_date = timezone.localtime(transaction_date).strftime("%d %b %Y, %I:%M %p")
        except Exception:
            transaction_date = transaction_date.strftime("%d %b %Y, %I:%M %p")
    else:
        transaction_date = "—"
    status = getattr(payment, "get_status_display", lambda: str(getattr(payment, "status", "")))()
    summary = Table(
        [[_p(f"Receipt No.  {receipt_no}", value_style), _p(f"Date  {transaction_date}", right_style)],
         [_p(f"Status  {status}", value_style), _p(f"Method  {getattr(payment, 'get_method_display', lambda: payment.method)()}", right_style)]],
        colWidths=[usable_width / 2, usable_width / 2],
    )
    summary.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PALE),
        ("BOX", (0, 0), (-1, -1), .6, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([summary, Spacer(1, 5 * mm)])

    story.append(Paragraph(_money(payment.amount), amount_style))
    story.append(Spacer(1, 4 * mm))

    member_name = getattr(payment, "member_name", "") or "—"
    member_id = getattr(payment, "member_id_snapshot", "") or "—"
    book_title = getattr(payment, "book_title", "") or "—"
    detail_rows = [
        [_p("MEMBER", label_style), _p(member_name, value_style), _p("MEMBER ID", label_style), _p(member_id, value_style)],
        [_p("BOOK", label_style), _p(book_title, value_style), _p("TRANSACTION", label_style), _p(getattr(payment, "transaction_id_snapshot", ""), value_style)],
        [_p("FINE ID", label_style), _p(getattr(payment, "fine_id_snapshot", ""), value_style), _p("COLLECTED BY", label_style), _p(getattr(payment, "collected_by", ""), value_style)],
    ]
    details = Table(detail_rows, colWidths=[21 * mm, usable_width * .34, 25 * mm, usable_width * .32])
    details.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), .35, RULE),
        ("BACKGROUND", (0, 0), (0, -1), PALE),
        ("BACKGROUND", (2, 0), (2, -1), PALE),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([details, Spacer(1, 5 * mm)])

    fine_rows = list(fines or ())
    if fine_rows:
        story.append(Paragraph("FINE BREAKDOWN", section_style))
        breakdown = [[_p("Fine type", label_style), _p("Book", label_style), _p("Amount", label_style)]]
        for fine in fine_rows:
            fine_type = getattr(fine, "get_fine_type_display", lambda: getattr(fine, "fine_type", "Fine"))()
            breakdown.append([
                _p(fine_type, value_style),
                _p(getattr(fine, "book_title", "") or getattr(getattr(getattr(fine, "transaction", None), "book", None), "title", "—"), value_style),
                _p(_money(getattr(fine, "amount", 0)), right_style),
            ])
        table = Table(breakdown, colWidths=[usable_width * .27, usable_width * .53, usable_width * .20], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PALE),
            ("LINEBELOW", (0, 0), (-1, 0), .7, RULE),
            ("LINEBELOW", (0, 1), (-1, -1), .3, RULE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.extend([table, Spacer(1, 4 * mm)])

    total = Table([[_p("TOTAL PAID", section_style), _p(_money(payment.amount), ParagraphStyle(
        "ReceiptTotal", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=14, leading=17, textColor=GREEN, alignment=TA_RIGHT,
    ))]], colWidths=[usable_width / 2, usable_width / 2])
    total.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F0FDF4")),
        ("BOX", (0, 0), (-1, -1), .8, colors.HexColor("#86EFAC")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    story.extend([total, Spacer(1, 7 * mm), _p("This is a computer-generated receipt. No signature required.", small_style)])

    content = KeepInFrame(usable_width, usable_height, story, mode="shrink", hAlign="LEFT", vAlign="TOP")
    output = io.BytesIO()
    doc = SimpleDocTemplate(
        output,
        pagesize=A4,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f"Payment Receipt {receipt_no}",
        author=lib_name,
        pageCompression=1,
    )
    doc.build([content])
    return output.getvalue()
