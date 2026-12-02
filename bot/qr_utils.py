"""Dynamic QR code image generator for Binance Agent Wallet Connect links."""

from __future__ import annotations

import io

import qrcode
from aiogram.types import BufferedInputFile


def generate_qr_png_bytes(data: str) -> bytes:
    """Generate a crisp, scannable PNG QR code in memory."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0b0e11", back_color="#ffffff")

    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def generate_qr_input_file(url: str, filename: str = "binance_wallet_connect_qr.png") -> BufferedInputFile:
    """Build an aiogram BufferedInputFile containing the QR code PNG."""
    return BufferedInputFile(file=generate_qr_png_bytes(url), filename=filename)
