"""Printable payment receipts (A5 PDF) for parents."""
import re
from pathlib import Path
from typing import Optional

import config
from database.connection import db

_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
         "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _words_below_1000(n: int) -> str:
    parts = []
    if n >= 100:
        parts.append(f"{_ONES[n // 100]} hundred")
        n %= 100
        if n:
            parts.append("and")
    if n >= 20:
        parts.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n:
        parts.append(_ONES[n])
    return " ".join(parts)


def amount_in_words(amount: float) -> str:
    """85000.5 -> 'Eighty-five thousand kwacha and fifty tambala only'."""
    total_tambala = int(round(float(amount) * 100))
    kwacha, tambala = divmod(total_tambala, 100)
    if kwacha == 0:
        words = "zero"
    else:
        chunks = []
        for value, label in ((1_000_000_000, "billion"), (1_000_000, "million"), (1_000, "thousand"), (1, "")):
            if kwacha >= value:
                count, kwacha = divmod(kwacha, value)
                chunks.append(f"{_words_below_1000(count)} {label}".strip())
        words = " ".join(chunks)
    text = f"{words} kwacha"
    if tambala:
        text += f" and {_words_below_1000(tambala)} tambala"
    return text[0].upper() + text[1:] + " only"


def _receipt_data(fee_id: int) -> Optional[dict]:
    rows = db.execute_query(
        """
        SELECT sf.*, s.student_code, CONCAT(s.first_name, ' ', s.last_name) AS student_name,
               s.class, s.parent_name, ft.fee_name, ft.term, ft.academic_year
        FROM student_fees sf
        JOIN students s ON s.student_id = sf.student_id
        JOIN fee_types ft ON ft.fee_type_id = sf.fee_type_id
        WHERE sf.fee_id = %s
        """, (fee_id,), fetch=True)
    return rows[0] if rows else None


def generate_receipt(fee_id: int, output_path=None) -> Path:
    """Write the receipt PDF for a payment and return its path."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from models.finance import FinancialManager
    from utils.helpers import format_currency

    data = _receipt_data(fee_id)
    if not data:
        raise ValueError("That payment no longer exists (it may have been voided).")
    receipt_no = data.get('receipt_number') or f"PAY-{fee_id}"
    if output_path is None:
        folder = Path(config.Config.PATHS['reports']) / "receipts"
        folder.mkdir(parents=True, exist_ok=True)
        output_path = folder / f"{re.sub(r'[^A-Za-z0-9_-]+', '_', receipt_no)}.pdf"
    output_path = Path(output_path)

    term = config.Config.normalize_term_name(data.get('term'))
    balance_row = FinancialManager.get_student_balance(int(data['student_id']), data.get('academic_year'), term=term)
    balance = float(balance_row.get('balance') or 0)

    styles = getSampleStyleSheet()
    small = ParagraphStyle('small', parent=styles['Normal'], fontSize=8, leading=10, textColor=colors.grey)
    centre = ParagraphStyle('centre', parent=styles['Normal'], alignment=1, fontSize=9, leading=11)
    title = ParagraphStyle('title', parent=styles['Title'], fontSize=15, spaceAfter=2)

    story = []
    logo = Path(config.Config.PATHS['assets']) / "logo" / "Hope Academy Logo.png"
    if logo.exists():
        story.append(Image(str(logo), width=18 * mm, height=18 * mm))
    story.append(Paragraph(config.Config.SCHOOL_NAME, title))
    contact = " | ".join(x for x in (config.Config.SCHOOL_ADDRESS, config.Config.SCHOOL_PHONE,
                                     config.Config.SCHOOL_EMAIL) if x)
    story.append(Paragraph(contact, centre))
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("<b>OFFICIAL RECEIPT</b>", ParagraphStyle('h', parent=centre, fontSize=12)))
    story.append(Spacer(1, 3 * mm))

    pay_date = data.get('payment_date')
    pay_date = pay_date.strftime('%d %B %Y') if hasattr(pay_date, 'strftime') else str(pay_date)
    rows = [
        ["Receipt No:", receipt_no],
        ["Date:", pay_date],
        ["Received from:", data.get('parent_name') or "Parent / guardian"],
        ["Pupil:", f"{data['student_name']} ({data.get('student_code') or ''})"],
        ["Class:", data.get('class') or ""],
        ["Payment for:", f"{data['fee_name']} - {term} {data.get('academic_year') or ''}"],
        ["Amount:", format_currency(float(data['amount_paid']))],
        ["In words:", Paragraph(amount_in_words(float(data['amount_paid'])), styles['Normal'])],
        ["Paid by:", data.get('payment_method') or "Cash"],
    ]
    if (data.get('description') or '').strip():
        rows.append(["Note:", Paragraph(data['description'], styles['Normal'])])
    rows.append(["Balance for the term:",
                 format_currency(balance) if balance > 0 else
                 ("Fully paid" if balance == 0 else f"In credit: {format_currency(-balance)}")])
    table = Table(rows, colWidths=[32 * mm, 88 * mm])
    table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 9.5),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LINEBELOW', (0, 0), (-1, -1), 0.25, colors.lightgrey),
        ('BACKGROUND', (0, 6), (-1, 6), colors.whitesmoke),
        ('FONTNAME', (1, 6), (1, 6), 'Helvetica-Bold'),
        ('FONTSIZE', (1, 6), (1, 6), 12),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    story.append(table)
    story.append(Spacer(1, 12 * mm))

    received_by = getattr(config.Config, 'CURRENT_USER', None) or ""
    signature = Table([["Received by:", received_by or "_" * 28], ["Signature:", "_" * 28]],
                      colWidths=[32 * mm, 88 * mm])
    signature.setStyle(TableStyle([('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
                                   ('FONTSIZE', (0, 0), (-1, -1), 9.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
    story.append(signature)
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("Thank you. Please keep this receipt as proof of payment.", centre))
    story.append(Paragraph(f"Printed from the {config.Config.APP_NAME}", small))

    doc = SimpleDocTemplate(str(output_path), pagesize=A5, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=10 * mm, bottomMargin=10 * mm,
                            title=f"Receipt {receipt_no}", author=config.Config.SCHOOL_NAME)
    doc.build(story)
    return output_path


def open_file(path) -> None:
    """Open a file with the system's default program (the PDF viewer, which can print)."""
    import os
    import subprocess
    import sys
    if sys.platform.startswith("win"):
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
