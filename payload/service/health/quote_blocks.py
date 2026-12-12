"""Per-item blocks for the consumer HTML sanitizer, never agent replies."""
import re


def quote(lines):
    """Match kit_life._day_pin_quote: defuse tags, let sanitizer escape entities."""
    body = re.sub(r"<(?=[/A-Za-z])", "<\u2060", "\n".join(lines))
    return "<blockquote>" + body + "</blockquote>"


def provider_rows(lines):
    """One block per quoted provider row; preserve headings and wording."""
    return [quote([line[2:]]) if line.startswith("> ") else line for line in lines]
