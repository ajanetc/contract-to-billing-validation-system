# AI Contract-to-Billing Control System

Catch billing setup errors **before the first invoice goes out**.

This project reads SaaS contract PDFs (English and Spanish), extracts the billing terms with an LLM (with a quote and page number for every value), turns them into effective-dated terms and an expected billing schedule, and compares that against how the billing system is set up. Each mismatch is flagged with its dollar impact.

> All data is synthetic. "Ledgerline Software" and every customer name are made up.

## Status

| Day | Scope | Status |
|---|---|---|
| 1 | Data formats, money/date rules, expected-schedule engine, synthetic contract PDFs + answer key + billing setup with planted errors, tests | ✅ Done |
| 2 | LLM extraction with evidence (quote + page), relative-start resolution, evidence & accuracy eval, saved-response runner | ✅ Done (pilot on 8 PDFs) |
| 3 | Effective-dated term reconstruction, recurring/one-time/frequency checks, expected & configured schedule reconciliation (`schedule_adapter.py`), modeled setup variance (`exposure.py`), saved-extraction E2E tests | ✅ Done |
| 4 | Accuracy ranges (Wilson 95% CI), Prompt A vs. B evaluation, E2E attribution (true terms vs. AI terms, automatic vs. simulated review), `StratifiedGroupKFold` review-routing experiment, dry-run batch CLI | ✅ Done (all 125 Prompt A PDFs / 48 families + 5 paired Prompt B PDFs) |
| 5 | Streamlit + SQLite review app, write-up | ⏳ Next |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python scripts/generate_dataset.py      # writes data/
pytest -q
```

## What the dataset contains (`data/`)

Generated from a fixed seed (`20261121`), so it's identical every time.

| File | What it is |
|---|---|
| `documents/*.pdf` | 125 contract PDFs in 48 contract families: order forms, amendments, renewals, terminations. ~18% Spanish (EUR, `1.250,50 €`, Spanish dates). |
| `answer_key.json` | Correct value for every billing field in every document, plus the exact text and page where it appears. |
| `documents_index.csv` | One row per PDF: type, language, layout, page count, hard cases. |
| `expected_terms.csv` | True terms per product per date range, after applying amendments, renewals and terminations in order. |
| `expected_schedule.csv` | What should be charged in each billing period. |
| `billing_setup.csv`, `billing_one_time_items.csv` | The simulated billing-system setup, with planted errors. |
| `planted_errors.csv` | Every planted error: type, row, field, correct value, configured value. |

**Layouts:** key-terms table, narrative paragraphs, terms buried in small-print T&Cs, and two-page documents with pricing on page 2.

**Hard cases on purpose:** European number format, alternate date formats (`03/04/2026` means different things in EN vs ES), service start written as "thirty days after the Effective Date", discounts written in words, amendments that state old and new values ("changes from 100 to 150"), termination notice date vs termination date, one-time fees and credits next to recurring lines, and an order summary that disagrees with the pricing table (the pricing table governs).

**Planted billing setup errors (~15% of setup rows, one per row):** wrong quantity, wrong price, wrong billing frequency, missing discount, discount running too long, wrong start date (e.g. used the signature date instead of the relative start), amendment not applied, termination not applied, and one-time credit missing.

## Billing rules

These are written down so the expected numbers can be checked by hand.

- **Money** is `Decimal` only. Floats and sub-cent amounts are rejected. Calculated amounts are rounded once per billing line, half up.
- **Unit prices** are per unit per month.
- **Billing periods** start on the service start date and repeat every 1, 3 or 12 months. The last period is cut at term end or termination date.
- **Proration** is daily: quantity × monthly price ÷ days in that calendar month, for each day of service. A full calendar month equals exactly quantity × price. Example: 10 seats at $31 starting Jan 16 = 16/31 × $310 = **$160.00**.
- **Amendments** replace quantity or price from their effective date. They don't restate discounts; an existing discount carries over until its end date. Example: 100 licenses at $20 with 15% off, increased to 150 on July 1 → $1,700/month then $2,550/month.
- **Discounts** apply for the first N months of the term, or the full term if no length is given.
- **Terminations**: service and charges end at the close of the termination date (not the notice date).
- **Renewals** start a new term the day after the old one ends.
- **One-time fees and credits** land in the billing period that contains their date. Credits are negative.
- Out of scope: invoice timing, payments, tax, revenue recognition. (Post-invoice AR work lives in my [AR Automation Toolkit](https://github.com/ajanetc/ar-automation-toolkit).)

## Project layout

```
src/contract_billing/
  money.py, dates.py            # exact money, EN/ES amount parsing, month math
  schemas.py                    # ContractDocument + evidence-wrapped ExtractedDocument
  pdf_reader.py, prompts.py     # PDF text extraction and Claude extraction prompts
  extractor.py, runner.py       # Anthropic extraction runner with fingerprinted JSON cache
  validate_extraction.py        # saved-response parsing, relative-start resolution, strict guards
  review_extraction.py          # parse vs. strict conversion review + PDF quote checking
  extraction_records.py         # ExtractedDocument -> reconstruction record bridge
  reconstruction.py             # effective-dated term segments + inherited discounts
  discount_dates.py             # conservative EN/ES discount end-date derivation
  evaluation.py                 # Wilson 95% accuracy intervals, Prompt A/B & E2E truth-vs-AI eval
  routing.py                    # observable-feature rule baselines vs. GroupKFold logistic router
  billing/
    schedule.py                 # expected billing schedule engine
    schedule_adapter.py         # AI/setup schedule builder + period reconciliation
    comparison.py               # recurring term coverage, price, discount, frequency checks
    one_time_comparison.py      # one-time fee/credit checks (schedule + extracted items)
    term_context.py             # evidenced currency and billing-frequency extraction
    term_frequency.py           # conservative per-segment billing-frequency assignment
    exposure.py                 # modeled setup variance using schedule accrual rules
    family_validation.py        # end-to-end family validation from extracted documents
  generation/                   # synthetic families, PDF rendering, billing setup with planted errors
scripts/                        # dataset generation, extraction runner, eval & pilot check scripts
tests/                          # unit, dataset-integrity, and saved-extraction E2E tests
```

## Evaluation Methodology & Limitations

Full benchmark results live in `reports/day4_evaluation.md`. Key measurement design choices and scope boundaries:

- **Synthetic benchmark & pilot progression:** All 125 PDFs (48 contract families) are deterministically generated with clean digital text layers (no OCR noise, scanned signatures, or redlines). Prompt revision `relative-and-discount-v2` was iterated on the Day 2 pilot subset (5–8 PDFs) before running the full 125-document batch, and Prompt B specifically tests explicit reminders for known corpus edge cases (multi-page layouts, amendment old-vs-new values, governing-clause conflicts, Spanish formats).
- **Independent verification (non-circularity):**
  - Because `generate_dataset.py` uses `schedule.py` to build `expected_schedule.csv`, schedule accrual and proration math are verified independently against hand-worked golden examples in `tests/test_schedule_golden.py`.
  - End-to-end evaluation (`evaluation.py`) separates planted billing errors into four mutually exclusive buckets (`detected_cause_identified`, `detected_cause_unidentified`, `routed_to_review_not_detected`, and `missed`) so families blocked by the quote-verification gate are counted as routed to review, never silently credited as caught.
  - Review-routing labels (`y_true` in `routing.py`) are scored strictly against `answer_key.json` field/record ground truth—never from downstream evidence or discount-date guardrails.
- **Single-mode error homogeneity in routing:** Across the 125 saved extractions, all 14 true field-value errors share one failure mode (amendments hallucinating `billing_frequency` from `"per unit / month"`). While 5-fold `StratifiedGroupKFold` `LogisticRegression` separates those 14 cases cleanly via `is_amendment` + `extracted_has_frequency`, deterministic domain/control gates (`rule_domain_invariants_in_sample`) remain the right production control because they catch all 14 value errors *and* hold 34 additional documents with unverified PDF quotes or underived discount end dates for auditability.
- **Active-field denominators & Wilson intervals:** `applicable_fields` counts non-null ground-truth fields (preserved across parse failures and duplicate-SKU ambiguities) plus any spurious non-null predictions on absent clauses; record-level anomalies (`missing`, `unexpected`, `ambiguous`) are tracked alongside field scores. Wilson 95% confidence intervals treat field trials as i.i.d. approximations across documents.

## Tests (282)

- Hand-worked schedule and golden examples (`tests/test_schedule.py`, `tests/test_schedule_golden.py`: proration, mid-year amendment with inherited discount, discount ending mid-quarter, termination cut-off, one-time items)
- Money and date rules (float/sub-cent rejection, EN vs ES parsing, month-end clamping)
- Dataset checks: same seed → byte-identical output; every document validates; every billing field's evidence text is actually on the recorded PDF page; the stale summary value is never the answer; term segments don't overlap; full months equal quantity × price; every planted error shows up in the setup and every other row matches the truth
- Extraction, evidence, reconstruction, billing-comparison, and modeled-variance checks (relative starts, Spanish dates/durations, unknown-discount safeguards, frequency & one-time checks)
- Non-circular Day 4 evaluation, attribution, and stratified review-routing checks (`tests/test_day4_evaluation.py`, `tests/test_evaluation_attribution.py`, `tests/test_routing.py`, `tests/test_record_evaluation.py`)
- End-to-end integration tests using saved Claude responses to synthetic contract PDFs (`F003` and `F008` through `billing_setup.csv` / `billing_one_time_items.csv` comparison, plus Spanish relative-start reconstruction on `OF-2025-0005`) without reading `answer_key.json`.
