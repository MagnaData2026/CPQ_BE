"""The quote as a PDF. Everything here is customer-facing: costs and margins must never be passed in.

The built-in Helvetica font covers Latin text only.
"""

from datetime import timedelta
from html import escape
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ACCENTS = {"classic": "#1f2a44", "modern": "#4f3ff0", "bold": "#e8590c", "minimal": "#111114"}


def render(quote, rules, rows, summary, validity: str, stamp: str = "") -> bytes:
    accent = colors.HexColor(ACCENTS.get(quote.template, ACCENTS["modern"]))
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9.5, leading=13)
    bold = ParagraphStyle("bold", parent=base, fontName="Helvetica-Bold")
    right = ParagraphStyle("right", parent=base, alignment=2)
    title = ParagraphStyle("title", parent=right, fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=accent)
    name = ParagraphStyle("name", parent=bold, fontSize=15, leading=19)

    def p(text: str, style=base) -> Paragraph:
        return Paragraph(escape(text, quote=False).replace("\n", "<br/>"), style)

    brand = [p(quote.company.name, name)]
    if rules.logo:
        data = bytes(rules.logo)
        width, height = ImageReader(BytesIO(data)).getSize()
        scale = min(45 * mm / width, 20 * mm / height)
        brand.insert(0, Image(BytesIO(data), width=width * scale, height=height * scale, hAlign="LEFT"))

    issued = quote.sent_at or timezone.now()
    meta = [
        p("QUOTE", title),
        p(f"{quote.code} · version {quote.version}", right),
        p(f"Date: {issued:%d %b %Y}", right),
        p(f"Valid until: {issued + timedelta(days=quote.valid_days):%d %b %Y}", right),
    ]
    width = A4[0] - 36 * mm
    header = Table([[brand, meta]], colWidths=[width * 0.55, width * 0.45])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 2, accent)]))
    story = [header, Spacer(1, 7 * mm), p("PREPARED FOR", bold)]
    story += [p(t) for t in (quote.customer_name, quote.customer_company, quote.customer_email, quote.delivery_address) if t]
    story.append(Spacer(1, 6 * mm))

    head_style = ParagraphStyle("head", parent=bold, textColor=colors.white)
    head_right = ParagraphStyle("headr", parent=head_style, alignment=2)
    data = [[p("Item", head_style), p("Qty", head_right), p("Unit price", head_right), p("Amount", head_right)]]
    data += [[p(n), p(q, right), p(price, right), p(amount, right)] for n, q, price, amount in rows]
    items = Table(data, colWidths=[width * 0.52, width * 0.12, width * 0.18, width * 0.18], repeatRows=1)
    items.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), accent),
                ("LINEBELOW", (0, 1), (-1, -1), 0.5, colors.HexColor("#dddde2")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story += [items, Spacer(1, 4 * mm)]

    totals = [[p(label, right), p(value, right)] for label, value in summary]
    total_style = ParagraphStyle("total", parent=bold, fontSize=12, leading=16, alignment=2)
    totals.append([p("Total", total_style), p(f"{quote.currency} {quote.total:,.2f}", total_style)])
    box = Table(totals, colWidths=[width * 0.25, width * 0.22], hAlign="RIGHT")
    box.setStyle(TableStyle([("LINEABOVE", (0, -1), (-1, -1), 1.5, accent)]))
    story += [box, Spacer(1, 7 * mm), p(validity)]
    if quote.note:
        story += [Spacer(1, 4 * mm), p(quote.note)]
    if quote.terms:
        story += [Spacer(1, 6 * mm), p("TERMS AND CONDITIONS", bold), p(quote.terms)]

    def mark(canvas, _doc):
        if stamp:
            canvas.saveState()
            canvas.setFillColor(colors.Color(0.8, 0.1, 0.1, alpha=0.18))
            canvas.setFont("Helvetica-Bold", 54)
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(45)
            canvas.drawCentredString(0, 0, stamp)
            canvas.restoreState()

    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    doc.build(story, onFirstPage=mark, onLaterPages=mark)
    return out.getvalue()
