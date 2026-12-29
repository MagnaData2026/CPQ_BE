"""The quote email designs. Email clients ignore stylesheets and flexbox, so everything is tables with inline styles.

Every value passed in ``ctx`` is plain text; this module does the escaping.
"""

from django.utils.html import escape

SANS = "Helvetica,Arial,sans-serif"
SERIF = "Georgia,'Times New Roman',serif"

# font, page background, header background, header text, accent, table head background, table head text, stripe
THEMES = {
    "classic": (SERIF, "#f4f1ea", "#ffffff", "#1f2a44", "#1f2a44", "#1f2a44", "#ffffff", "#ffffff"),
    "modern": (SANS, "#f2f2f7", "#4f3ff0", "#ffffff", "#4f3ff0", "#eeecff", "#3526d9", "#ffffff"),
    "bold": (SANS, "#ececec", "#111114", "#ffffff", "#e8590c", "#e8590c", "#ffffff", "#fff4ec"),
    "minimal": (SANS, "#ffffff", "#ffffff", "#111114", "#111114", "#ffffff", "#77777f", "#ffffff"),
}
DEFAULT = "modern"
# A plan with a template limit of N may use the first N of these.
ORDER = ("modern", "classic", "minimal", "bold")


def render(name: str, ctx: dict) -> str:
    font, page, head_bg, head_fg, accent, th_bg, th_fg, stripe = THEMES.get(name, THEMES[DEFAULT])
    e = {k: escape(v) for k, v in ctx.items() if isinstance(v, str)}
    pad = "padding:0 32px"
    border = {"classic": f"border-bottom:3px double {accent}", "minimal": "border-bottom:1px solid #111114"}.get(name, "")

    def cell(i: int, extra: str) -> str:
        return f'style="padding:10px 8px;text-align:{"left" if i == 0 else "right"};{extra}"'

    head = "".join(
        f"<th {cell(i, f'background:{th_bg};color:{th_fg};font-size:11px;text-transform:uppercase;letter-spacing:1px')}>{h}</th>"
        for i, h in enumerate(("Item", "Qty", "Price", "Amount"))
    )
    rows = "".join(
        "<tr>"
        + "".join(
            f"<td {cell(i, f'border-bottom:1px solid #e6e6ea;background:{stripe if n % 2 else "#ffffff"}')}>{escape(v)}</td>"
            for i, v in enumerate(row)
        )
        + "</tr>"
        for n, row in enumerate(ctx["rows"])
    )
    total_style = f"background:{accent};color:#ffffff" if name in ("modern", "bold") else f"border-top:2px solid {accent};color:{accent}"
    summary = "".join(
        f'<tr><td style="padding:2px 12px;text-align:right;color:#66666f">{escape(k)}</td>'
        f'<td style="padding:2px 8px;text-align:right">{escape(v)}</td></tr>'
        for k, v in ctx.get("summary", [])
    )
    if summary:
        summary = (
            f'<table role="presentation" align="right" cellpadding="0" cellspacing="0" style="margin-top:12px">{summary}</table>'
            '<div style="clear:both"></div>'
        )
    extras = "".join(f'<p style="margin:0 0 8px">{escape(t)}</p>'.replace("\n", "<br>") for t in ctx["extras"])

    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{page};font-family:{font};'
        f'color:#2b2b33;font-size:14px;line-height:1.5"><tr><td align="center" style="padding:24px 8px">'
        f'<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff">'
        # header
        f'<tr><td style="background:{head_bg};color:{head_fg};padding:28px 32px;{border}">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="color:{head_fg}"><tr>'
        f'<td style="font-size:20px;font-weight:bold">{e["company"]}</td>'
        f'<td align="right"><div style="font-size:26px;letter-spacing:3px">QUOTE</div>'
        f'<div style="font-size:12px">{e["code"]} · {e["date"]}</div></td>'
        f"</tr></table></td></tr>"
        # greeting
        f'<tr><td style="{pad};padding-top:24px"><p style="margin:0 0 8px">{e["greeting"]}</p><p style="margin:0 0 20px">{e["intro"]}</p>'
        f'<div style="font-size:11px;text-transform:uppercase;letter-spacing:1px;color:{accent}">Prepared for</div>'
        f'<p style="margin:4px 0 20px">{"<br>".join(escape(t) for t in ctx["customer"])}</p></td></tr>'
        # items and total
        f'<tr><td style="{pad}"><table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"<tr>{head}</tr>{rows}</table>{summary}"
        f'<table role="presentation" align="right" cellpadding="0" cellspacing="0" style="margin-top:16px"><tr>'
        f'<td style="padding:12px 20px;font-size:18px;font-weight:bold;{total_style}">Total: {e["total"]}</td></tr></table></td></tr>'
        # terms
        f'<tr><td style="{pad};padding-top:24px;padding-bottom:28px;color:#66666f;font-size:13px">{extras}</td></tr>'
        f'<tr><td style="background:{accent};height:4px;font-size:0;line-height:0">&nbsp;</td></tr>'
        f"</table></td></tr></table>"
    )
