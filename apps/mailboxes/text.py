"""Plain readable text from an email."""

import re

from django.utils.html import strip_tags

# Where the copy of earlier mail that replies carry begins.
QUOTED = re.compile(r"(?m)^(On [^\n]{0,200}(\n[^\n]{0,200})?wrote:[ \t]*$|-{2,} ?Original Message ?-{2,}|From: [^\n]+\n(Sent|Date): )")


def plain_text(msg) -> str:
    text = msg.body_text.strip()
    if not text:
        html = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", msg.body_html)
        text = strip_tags(re.sub(r"(?i)<(br|/p|/div|/tr|/li)[^>]*>", "\n", html)).strip()
    return text.replace("\r\n", "\n")


def new_text(msg) -> str:
    """Only what this email adds: the quoted history is left out, since the conversation already shows it."""
    text = plain_text(msg)
    found = QUOTED.search(text)
    head = text[: found.start()] if found else text
    head = "\n".join(line for line in head.split("\n") if not line.startswith(">")).strip()
    return head or text
