"""
core/code_images.py
───────────────────
Shared in-memory QR code and Code128 barcode PNG generators for PDF reports,
book copy labels, digital ID cards, and verification certificates.
"""

from __future__ import annotations

import io


def make_qr_png_bytes(payload: str, *, box_size: int = 6, border: int = 1) -> bytes:
    """Return PNG bytes of a QR code encoding *payload*."""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(str(payload or ""))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_code128_png_bytes(
    value: str,
    *,
    module_height: float = 8.0,
    module_width: float = 0.25,
    quiet_zone: float = 1.0,
    write_text: bool = False,
) -> bytes:
    """Return PNG bytes of a Code128 barcode (without embedded text) for *value*."""
    import barcode
    from barcode.writer import ImageWriter

    code = barcode.get("code128", str(value or ""), writer=ImageWriter())
    buf = io.BytesIO()
    code.write(
        buf,
        options={
            "write_text": write_text,
            "module_height": module_height,
            "module_width": module_width,
            "quiet_zone": quiet_zone,
        },
    )
    return buf.getvalue()
