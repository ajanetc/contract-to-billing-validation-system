"""Send a contract extraction request to Claude."""

from contract_billing.prompts import build_prompt

MAX_OUTPUT_TOKENS = 4096

def request_extraction(client, pages: list[dict], version: str, model: str):
    """Send one request and return the complete API response."""
    prompt = build_prompt(pages, version)

    return client.messages.create(
        model=model,
        max_tokens=MAX_OUTPUT_TOKENS,
        messages=[
            {"role": "user", "content": prompt},
        ],
    )