"""Check whether a quoted passage appears on the stated PDF page."""


def quote_is_on_page(quote: str, page_number: int, pages: list[dict]) -> bool:
    """Allow differences in whitespace, but require matching words."""
    if not quote or not quote.strip() or page_number < 1:
        return False

    normalized_quote = " ".join(quote.split())

    for page in pages:
        if page["page"] == page_number:
            normalized_text = " ".join(page["text"].split())
            return normalized_quote in normalized_text

    return False