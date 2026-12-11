"""Pieces shared by the PDF reports: the school letterhead and a simple table report."""
from datetime import datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import config


def letterhead():
    """Logo, school name and contact line for the top of every report."""
    styles = getSampleStyleSheet()
    name_style = ParagraphStyle("SchoolName", parent=styles["Heading2"], alignment=1, spaceAfter=2)
    contact_style = ParagraphStyle("SchoolContact", parent=styles["Normal"], alignment=1, fontSize=8,
                                   textColor=colors.grey, spaceAfter=10)
    flowables = []
    logo = Path(config.Config.PATHS["assets"]) / "logo" / "Hope Academy Logo.png"
    if logo.exists():
        flowables.append(Image(str(logo), width=0.6 * inch, height=0.6 * inch))
    flowables.append(Paragraph(config.Config.SCHOOL_NAME, name_style))
    contact = " | ".join(x for x in (getattr(config.Config, "SCHOOL_ADDRESS", ""),
                                     getattr(config.Config, "SCHOOL_PHONE", ""),
                                     getattr(config.Config, "SCHOOL_EMAIL", "")) if x)
    if contact:
        flowables.append(Paragraph(contact, contact_style))
    return flowables


def generate_table_report(filename, title, columns, rows, subtitle_lines=(), totals=None,
                          empty_message="No records found.", wide=False):
    """A titled report with one table.

    columns: [(key, heading, width_in_inches, formatter or None)]
    totals:  optional {heading: value} shown above the table.
    """
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(filename, pagesize=landscape(A4) if wide else A4,
                            leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36,
                            title=title, author=config.Config.SCHOOL_NAME)
    story = letterhead()
    story.append(Paragraph(title.upper(), ParagraphStyle("Title", parent=styles["Heading1"], fontSize=15,
                                                         alignment=1, spaceAfter=10)))
    for line in subtitle_lines:
        story.append(Paragraph(line, styles["Normal"]))
    story.append(Paragraph(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", styles["Normal"]))
    story.append(Spacer(1, 12))
    if totals:
        summary = Table([[k, v] for k, v in totals.items()], colWidths=[2.6 * inch, 2.2 * inch])
        summary.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ]))
        story += [summary, Spacer(1, 12)]
    if not rows:
        story.append(Paragraph(empty_message, styles["Normal"]))
    else:
        cell = ParagraphStyle("Cell", parent=styles["Normal"], fontSize=8, leading=10)
        data = [[c[1] for c in columns]]
        for row in rows:
            line = []
            for key, _, _, fmt in columns:
                value = row.get(key)
                text = fmt(value) if fmt else ("" if value is None else str(value))
                line.append(Paragraph(text, cell))
            data.append(line)
        table = Table(data, colWidths=[c[2] * inch for c in columns], repeatRows=1)
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.grey), ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]
        style += [("BACKGROUND", (0, i), (-1, i), colors.whitesmoke) for i in range(2, len(data), 2)]
        table.setStyle(TableStyle(style))
        story.append(table)
    doc.build(story)
