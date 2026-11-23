
# F003 contract-to-billing pilot review

## Scope

Compared saved Prompt A extractions for OF-2025-0003 and AMD-0003-01
with F003 billing setup rows. Family selection used the synthetic
document inventory; contract terms came from the saved extractions
and PDF review, not the answer-key terms.

## Evidence checks

- Order form: 16 of 16 extracted quotes found on their stated pages.
- Amendment: 13 of 13 extracted quotes found on their stated pages.
- Quote presence does not independently prove that a value or its
  interpretation is correct.

## Actual setup comparison

- API-10K: quantity and unit-price segments matched the setup.
  The amendment changes the price from $456.00 to $410.40 per unit
  per month, effective April 30, 2026 (amendment, page 2).
- SEAT-STD: quantity and unit price matched the setup.
- Coverage: no mismatch was reported.
- Discounts: unknown in the extraction; the setup records zero.
  Review is required rather than assuming zero.
- Frequency: annual billing was manually observed in the order form,
  but was not automatically compared by this pilot report.
- Service credit: the extracted and configured amounts are $250.
  The configured April 30 charge date needs review because the
  extracted charge has no charge-date field.

## In-memory sensitivity check

A simulated setup retained the old $456.00 API price after the
amendment. The comparison reported a mismatch against the expected
$410.40 price for April 30–November 30, 2026, citing the amendment,
page 2. This was a simulation; the billing setup file was not changed.

## Limitations

This is an exploratory one-family prototype, not authorization to bill.
The family was selected from the synthetic dataset. It does not yet
automatically validate frequency, credit timing, semantic support for
quotes, or financial impact.
