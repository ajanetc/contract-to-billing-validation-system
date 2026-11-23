# Second contract-family pilot: F008

## 1. Family and documents

- Family: F008
- Customer: Sagebrush Energy Services LLC
- Order form: OF-2025-0008
- Renewal: RNW-0008-01

The document index lists these two documents for F008. The renewal
references the order form. All four F008 billing setup rows have
the same customer name.

## 2. Reason for selection

F008 tests a renewal after an order form, including new prices for
two recurring products. Its renewal begins the day after the
original term ends, matching the reconstruction code's contiguous
renewal requirement.

The family also includes a one-time fee and credit, but the pilot
does not automatically compare those items.

## 3. Extraction completeness and validation

Saved version A extractions were generated for both documents
using model `claude-sonnet-4-6` and prompt revision
`relative-and-discount-v2`.

Both responses loaded and converted using the pilot report's
functions.

- Order form: 22 of 22 quotes found on their stated page.
- Renewal: 19 of 19 quotes found on their stated pages.

Quote presence does not by itself prove semantic correctness. The
extracted dates, customer, product quantities and prices were also
reviewed against the supplied document content.

The separate extraction review reported a conversion failure for
the order form because both discounts were unknown. The pilot's
conversion path accepted the extraction while preserving those
unknowns.

## 4. Reconstructed recurring terms

| Product  | Period                   | Quantity | Unit price per month | Discount     |
| -------- | ------------------------ | -------: | -------------------: | ------------ |
| PLT-ENT  | 2025-09-01 to 2026-08-31 |        1 |            $4,200.00 | Unknown      |
| PLT-ENT  | 2026-09-01 to 2027-08-31 |        1 |            $4,410.00 | 0%, explicit |
| SUP-PREM | 2025-09-01 to 2026-08-31 |        1 |              $750.00 | Unknown      |
| SUP-PREM | 2026-09-01 to 2027-08-31 |        1 |              $787.50 | 0%, explicit |

Original-term values came from OF-2025-0008, page 1. Renewal
values came from RNW-0008-01, page 2. The renewal's discount
column says "None"; the original order form does not state a
discount.

The four segments, dates, quantities and prices agree with the
synthetic reference terms. The reference terms record 0% for the
original discounts, but that does not make an unstated contract
discount known.

## 5. Billing comparison

The report compared coverage, quantity, unit price, discount
percentage and discount end date.

- **Mismatch:** PLT-ENT renewal unit price — expected $4,410.00;
  configured $4,851.00.
- **Needs review:** Four original-term discount findings: discount
  percentage and end date for each of the two products.
- **Other checked recurring fields:** No further findings were
  reported.
- **Not automatically compared:** Billing frequency and one-time
  item matching or timing.

The report displayed an extracted $1,500 onboarding fee and a
$2,500 migration credit. It displayed a configured onboarding fee
but no configured credit. It did not automatically flag the
missing credit.

## 6. Benchmark evaluation

The benchmark was inspected only after the report ran.

- **Detected — E003:** PLT-ENT renewal price mismatch. The
  report's expected and configured prices match the planted error.
- **Not automatically evaluated — E028:** $2,500 migration
  credit not applied. One-time matching is not connected to
  extracted items in the pilot.
- **Missed among automatically evaluated planted errors:** None
  identified; E003 was the only listed planted error in the
  pilot's automatically compared recurring fields.
- **False-positive mismatch findings:** None identified among the
  report's mismatch findings.
- **Needs review:** The four original-term discount findings
  reflect missing contract evidence, not confirmed errors.

The reference schedule lists the onboarding fee as $1,500 and the
migration credit as -$2,500 in the period starting 2025-09-01.
The order form says both occur on the service start date.

The synthetic references are useful benchmarks, but they are not
independent real-world validation.

## 7. Known limitations

- One-time items are displayed but not automatically matched to
  the billing setup; charge timing is not automatically resolved.
- Billing frequency is extracted but not automatically compared in
  this report.
- The report cannot prove that the supplied family document list
  is complete; the check relies on the index.
- Quote presence does not prove that a quote supports the
  extracted meaning or that extraction is complete.
- The extraction review's "Format validation passed: False"
  message can also represent a stricter conversion failure caused
  by unknown discounts, rather than a failure to parse the saved
  extraction.
- Financial impact is not calculated.
- This synthetic pilot does not make the system suitable for real
  billing decisions.

## 8. Recommended fixes and next priorities

1. **Connect one-time comparison to extracted items.**

   - Affected term: F008's migration credit.
   - Expected: The workflow should identify an extracted credit
     absent from the billing setup, while routing unsupported
     timing to review.
   - Actual: The report displayed the credit but did not
     automatically flag it.
   - Why it matters: A missing credit can leave a customer
     overbilled.
   - Smallest reasonable next change: Connect extracted one-time
     items to the existing comparison, preserving unknown dates.
   - Regression test: An extracted $2,500 credit with no configured
     match is flagged; an unknown date is not invented.
2. **Compare billing frequency when supported.**

   - Affected terms: F008 changes from quarterly to annual.
   - Expected: Compare evidenced frequency with the setup, or
     route ambiguity to review.
   - Actual: Frequency was not automatically compared.
   - Why it matters: Correct prices can still be billed on the
     wrong cadence.
   - Regression test: An evidenced quarterly-to-annual renewal
     detects an incorrect configured frequency.
3. **Clarify extraction-review reporting.**

   - Affected document: OF-2025-0008.
   - Expected: Distinguish a valid parsed extraction with unknown
     discounts from a schema or formatting failure.
   - Actual: The review printed "Format validation passed: False"
     because conversion rejected unknown discounts, while the
     pilot's parsing and conversion path succeeded.
   - Why it matters: A misleading failure label can obscure
     whether an extraction is usable and cause unnecessary retries.
   - Regression test: A valid extraction with an unknown discount
     reports parsing separately from strict conversion, without
     substituting 0%.

These are recommendations only; no code changes were made for
this pilot.

## 9. Readiness for full schedule integration

**Not yet established.** F008 successfully exercised a renewal and
detected the planted recurring price error. However, the missing
credit was outside the automated comparison, frequency was not
compared, and discount uncertainty required review. Further
validation and a decision about those limitations are needed
before relying on a full schedule integration.
