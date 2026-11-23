
# Day 2: Extraction Pilot Findings

Model: claude-sonnet-4-6
Prompt revision: relative-and-discount-v2

## Results reviewed

| Document     | Prompt | Validation | Findings                                                                                                                                                                                          |
| ------------ | ------ | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OF-2025-0001 | A      | Passed     | Applicable document and product-line fields matched the answer key. 12 of 13 quotes found. Discount value was correct, but the quote "Discount\nNone" was not found as continuous text on page 2. |
| OF-2025-0001 | B      | Passed     | Same evaluation as prompt A: applicable fields matched; 12 of 13 quotes found. The discount quote was not found as continuous text.                                                               |
| OF-2025-0003 | A      | Incomplete | Discount was unknown for both products, so conversion was blocked and field scoring was unavailable. The document does not explicitly mention a discount; the answer key records zero.            |
| OF-2025-0003 | B      | Incomplete | Same issue as prompt A: discount unknown for both products, conversion blocked, and field scoring unavailable.                                                                                    |
| OF-2025-0005 | A      | Passed     | Applicable document and product-line fields matched the answer key. 14 of 14 quotes found. Python-derived service start matched the answer key.                                                   |
| OF-2025-0005 | B      | Passed     | Same evaluation as prompt A: applicable fields matched, 14 of 14 quotes found, and the derived service start matched.                                                                             |

## Notes

- A matching answer is not the same as verifiable evidence.
- A missing discount should not automatically be treated as zero.
- The answer key may contain assumptions that are not explicitly supported
  by the document, as seen in OF-2025-0003.
- Incomplete responses must be included when reporting pilot outcomes,
  even when field-level scoring is unavailable.
- These are synthetic pilot results, not a claim of production performance.

## Amendment review: AMD-0002-01

- Prompts A and B both passed validation and found 10 of 10 quotes.
- The evaluator marked the PLT-CORE discount as missing because the AI returned
  unknown while the amendment answer key contains a zero placeholder.
- The amendment does not state a discount. It changes the price from $1,650.00
  to $1,485.00 effective November 1, 2025, and leaves other terms unchanged.
- The original order form, OF-2025-0002, explicitly states a 5% discount for
  the full term. That discount is inherited, not an explicit amendment value.
- Expected monthly recurring charge for one unit: $1,567.50 before the
  amendment and $1,410.75 from its effective date, excluding the onboarding fee.
- The evaluator's missing-discount label should not be counted as an extraction
  error without accounting for inheritance and the answer-key placeholder.

## Order form review: OF-2025-0004

- Prompts A and B both failed conversion because the SSO-ADD discount was
  unknown. Field scoring was unavailable for both responses.
- The document states discounts for API-10K and PLT-CORE, but does not mention
  a discount for SSO-ADD. Unknown must not be silently treated as zero.
- The document includes a $750 onboarding fee. Its extraction was not scored
  because conversion was blocked; its accuracy remains unconfirmed.
