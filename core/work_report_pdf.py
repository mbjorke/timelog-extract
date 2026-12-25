"""The work report a freelancer hands over with an invoice: days, what was done, hours, sum.

It is not an invoice, and says so: number, VAT, due date and bank account belong to
the accounting system that makes the invoice.
"""

from __future__ import annotations

import io
import re
import unicodedata
from datetime import date
from html import escape
from typing import Any, Dict, List

from core.invoiced_time import Invoiced

_WORDS: Dict[str, Dict[str, Any]] = {
    "sv": {
        "title": "Tidsunderlag", "day": "Datum", "work": "Arbete", "hours": "Timmar", "amount": "Belopp",
        "sum": "Summa", "rate": "per timme", "vat": "Alla belopp är utan moms.",
        "not_invoice": "Det här är ett underlag, inte en faktura. Betala inte på det.", "file": "tidsunderlag",
        "months": "jan feb mars apr maj juni juli aug sep okt nov dec".split(), "page": "Sida",
    },
    "en": {
        "title": "Work report", "day": "Date", "work": "Work", "hours": "Hours", "amount": "Amount",
        "sum": "Total", "rate": "per hour", "vat": "All amounts exclude VAT.",
        "not_invoice": "This is a work report, not an invoice. Do not pay from it.", "file": "work-report",
        "months": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), "page": "Page",
    },
}
LANGUAGES = tuple(_WORDS)


def _printable(text: str) -> str:
    """The PDF's built-in font covers Western European letters; the rest becomes a question mark."""
    return unicodedata.normalize("NFC", text).encode("cp1252", "replace").decode("cp1252")


def _number(value: float, language: str, decimals: int = 2) -> str:
    whole, _, part = f"{value:,.{decimals}f}".partition(".")
    if language == "sv":
        return whole.replace(",", "\u00a0") + ("," + part if part else "")
    return whole + ("." + part if part else "")


def _hours(value: float, language: str) -> str:
    return _number(value, language, 2 if round(value * 100) % 10 else 1)


def _day(iso: str, language: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {_WORDS[language]['months'][d.month - 1]}"


def _period(report: Invoiced, language: str) -> str:
    days = sorted(r.day for r in report.rows)
    first, last = days[0], days[-1]
    if first == last:
        return f"{_day(last, language)} {last[:4]}"
    year = "" if first[:4] == last[:4] else f" {first[:4]}"
    return f"{_day(first, language)}{year} – {_day(last, language)} {last[:4]}"


def report_filename(report: Invoiced, language: str) -> str:
    plain = unicodedata.normalize("NFKD", report.customer_name or report.customer).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:60].rstrip("-")
    days = sorted(r.day for r in report.rows)
    span = days[0] if days[0] == days[-1] else f"{days[0]}_{days[-1]}"
    return "-".join(p for p in (_WORDS[language]["file"], slug, span) if p) + ".pdf"


def render_work_report(report: Invoiced, language: str = "sv") -> bytes:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    words = _WORDS[language]
    navy, muted, line = HexColor("#0d1f3c"), HexColor("#526077"), HexColor("#d8dee8")
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=14, textColor=navy)
    right = ParagraphStyle("right", parent=body, alignment=TA_RIGHT)
    small = ParagraphStyle("small", parent=body, fontSize=9, leading=13, textColor=muted)
    small_right = ParagraphStyle("small_right", parent=small, alignment=TA_RIGHT)
    bold = ParagraphStyle("bold", parent=body, fontName="Helvetica-Bold", fontSize=12, leading=16)
    bold_right = ParagraphStyle("bold_right", parent=bold, alignment=TA_RIGHT)

    def p(text: str, style: ParagraphStyle) -> Paragraph:
        return Paragraph(escape(_printable(text)), style)

    rates = {r.rate for r in report.rows}
    rate = next(iter(rates)) if len(rates) == 1 else None
    priced = report.total is not None
    sub = _period(report, language)
    if rate is not None:
        sub += f", {_number(rate, language, 2 if rate % 1 else 0)} € {words['rate']}"

    table: List[List[Any]] = [
        [p(words["day"], small), p(words["work"], small), p(words["hours"], small_right), p(words["amount"] if priced else "", small_right)]
    ]
    for r in sorted(report.rows, key=lambda row: (row.day, row.project)):
        amount = f"{_number(r.amount, language)} €" if priced and r.amount is not None else ""
        table.append([p(_day(r.day, language), body), p(r.text or r.project, body), p(_hours(r.hours, language), right), p(amount, right)])
    total = f"{_number(report.total, language)} €" if report.total is not None else ""
    table.append([p(words["sum"], bold), "", p(_hours(report.hours, language), bold_right), p(total, bold_right)])

    grid = Table(table, colWidths=[20 * mm, 92 * mm, 22 * mm, 36 * mm], repeatRows=1)
    grid.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (0, -1), 0), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, line),
        ("LINEABOVE", (0, -1), (-1, -1), 1.4, navy),
    ]))

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(muted)
        canvas.drawString(20 * mm, 14 * mm, words["not_invoice"])
        canvas.drawRightString(A4[0] - 20 * mm, 14 * mm, f"{words['page']} {doc.page}")
        canvas.restoreState()

    name = report.customer_name or report.customer
    out = io.BytesIO()
    SimpleDocTemplate(
        # The page frame adds 6 pt of its own, which would push the text in from the table.
        out, pagesize=A4, leftMargin=20 * mm - 6, rightMargin=20 * mm - 6, topMargin=22 * mm, bottomMargin=24 * mm,
        title=f"{words['title']} {name}", author="",
    ).build(
        [
            p(words["title"], ParagraphStyle("kicker", parent=body, textColor=muted, fontSize=11)),
            p(name, ParagraphStyle("title", parent=body, fontName="Helvetica-Bold", fontSize=24, leading=30)),
            Spacer(1, 2 * mm), p(sub, body), Spacer(1, 9 * mm), grid,
            *([Spacer(1, 3 * mm), p(words["vat"], small)] if priced else []),
        ],
        onFirstPage=footer, onLaterPages=footer,
    )
    return out.getvalue()
