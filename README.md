# AI Contract-to-Billing Control System

[![CI](https://github.com/ajanetc/contract-to-billing-validation-system/actions/workflows/ci.yml/badge.svg)](https://github.com/ajanetc/contract-to-billing-validation-system/actions/workflows/ci.yml)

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
| 5 | Pre-invoice finance control workbench (`Streamlit` + append-only `SQLite` audit ledger + highlighted PDF evidence), technical & control design write-up (`reports/day5_writeup.md`) | ✅ Done |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python scripts/generate_dataset.py      # writes deterministic synthetic PDFs & setup to data/
python scripts/evaluate_day4.py         # reproduces full Day 4 benchmark from saved snapshots
pytest -q                               # runs all 326 unit, E2E, SQLite & headless UI tests
streamlit run app.py                    # launches the Pre-Invoice Billing Control Workbench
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
| `saved_extractions_prompt_a.json`, `saved_extractions_prompt_b.json` | Portable snapshots of the 125 cached `claude-sonnet-4-6` Prompt A responses (plus 5 paired Prompt B pilot responses) so `evaluate_day4.py`, `evaluate_saved.py`, and the Streamlit workbench run out-of-the-box without API keys. |

**Layouts:** key-terms table, narrative paragraphs, terms buried in small-print T&Cs, and two-page documents with pricing on page 2.

**Hard cases on purpose:** European number format, alternate date formats (`03/04/2026` means different things in EN vs ES), service start written as "thirty days after the Effective Date", discounts written in words, amendments that state old and new values ("changes from 100 to 150"), termination notice date vs termination date, one-time fees and credits next to recurring lines, and an order summary that disagrees with the pricing table (the pricing table governs).

**Planted billing setup errors (~15% of setup rows, one per row):** wrong quantity, wrong price, wrong billing frequency, missing discount, discount running too long, wrong start date (e.g. used the signature date instead of the relative start), amendment not applied, termination not applied, and one-time credit missing.

## Billing rules

These are written down so the expected numbers can be checked by hand.

- **Money** is `Decimal` only. Floats and sub-cent amounts are rejected. Calculated amounts are rounded once per billing line, half up.
- **Unit prices** are per unit per month.
- **Billing periods** start on the service start date and repeat every 1, 3 or 12 months. The last period is cut at term end or termination date.
- **Proration** uses anniversary cycles: each full unsplit billing cycle (monthly, quarterly, or annual—including mid-month and month-end clamped starts) equals `quantity × monthly price × cycle_months` (less any active discount). When a cycle is split by a mid-cycle start/amendment, discount expiration, or termination, each segment is prorated by `active_days ÷ cycle_days` over the natural unclipped cycle length. Example: 10 seats at $31/month starting Jan 16 cut on Jan 31 = 16/31 of the 31-day Jan 16–Feb 15 cycle = **$160.00**, while a full Jan 16–Feb 15 cycle bills **$310.00**.
- **Amendments** replace quantity or price from their effective date. They don't restate discounts; an existing discount carries over until its end date. Example: 100 licenses at $20 with 15% off, increased to 150 on July 1 → $1,700/month then $2,550/month.
- **Discounts** apply for the first N months of the term, or the full term if no length is given.
- **Terminations**: service and charges end at the close of the termination date (not the notice date).
- **Renewals** start a new term the day after the old one ends.
- **One-time fees and credits** land in the billing period that contains their date. Credits are negative.
- Out of scope: invoice timing, payments, tax, revenue recognition. (Post-invoice AR work lives in my [AR Automation Toolkit](https://github.com/ajanetc/ar-automation-toolkit).)

## Project layout

```
app.py                          # Streamlit Pre-Invoice Billing Control Workbench
src/contract_billing/
  money.py, dates.py            # exact money, EN/ES amount parsing, month math
  schemas.py                    # ContractDocument + evidence-wrapped ExtractedDocument
  pdf_reader.py, prompts.py     # PDF text extraction and Claude extraction prompts
  pdf_evidence.py               # provenance citation mapping + in-memory PDF page highlighting
  extractor.py, runner.py       # Anthropic extraction runner with fingerprinted JSON cache
  validate_extraction.py        # saved-response parsing, relative-start resolution, strict guards
  review_extraction.py          # parse vs. strict conversion review + PDF quote checking
  extraction_records.py         # ExtractedDocument -> reconstruction record bridge
  reconstruction.py             # effective-dated term segments + inherited discounts
  discount_dates.py             # conservative EN/ES discount end-date derivation
  review_store.py               # SQLite control workflow state machine + append-only audit ledger
  evaluation.py                 # Wilson 95% accuracy intervals, Prompt A/B & E2E truth-vs-AI eval
  routing.py                    # observable-feature rule baselines vs. GroupKFold logistic router
  billing/
    schedule.py                 # expected billing schedule engine
    schedule_adapter.py         # AI/setup schedule builder + period reconciliation
    comparison.py               # recurring term coverage, price, discount, frequency checks
    one_time_comparison.py      # one-time fee/credit checks (schedule + extracted items)
    term_context.py             # evidenced currency and billing-frequency extraction
    term_frequency.py           # evidenced + inherited per-segment billing-frequency assignment
    exposure.py                 # modeled setup variance using schedule accrual rules
    family_validation.py        # end-to-end family validation from extracted documents
  generation/                   # synthetic families, PDF rendering, billing setup with planted errors
reports/                        # pilot reviews, Day 4 benchmark report, Day 5 system write-up
scripts/                        # dataset generation, extraction runner, eval & pilot check scripts
tests/                          # unit, dataset-integrity, saved-extraction E2E, and UI control tests
```

## Pre-Invoice Finance Control Workflow (`app.py` + `review_store.py`)

Design details and full write-up live in `reports/day5_writeup.md`. Rather than listing static mismatches, the workbench implements a four-step preventative finance control loop without reading any ground-truth files:

1. **Identify & Gate Exceptions:** Classifies all 48 contract families into `blocked_evidence`, `open_exceptions`, `held_for_remediation`, `pending_approval`, `ready_for_release`, or `released_to_billing`, linking each finding to its configured row ID (`S00xx` / `T00xx`) and exact `Decimal` variance.
2. **Inspect Highlighted Contract Evidence:** Maps every exception to `{document_id, field, page, quote}` provenance and renders highlighted PDF contract pages in memory (`pdf_evidence.py`) without modifying source PDFs on disk.
3. **Adjudicate, Remediate via Snapshot & Enforce Two-Person Approval:** Reviewers can verify multi-line table quotes to unlock blocked families, clear unit-rate amendment cadence hallucinations, confirm unstated narrative `0%` discounts to quantify variance, and place setup errors on Billing Hold (`hold_billing_fix_setup`). Self-attested remediation is blocked: `remediated_verified` unlocks only when a refreshed setup snapshot (`import_setup_snapshot`) confirms the mismatch is resolved, preserving original vs. corrected values, row IDs, and `snapshot_id` / `run_id`. Accepted variances `>= $1,000.00` (or unquantified) require second-person approval (`approver != reviewer`), and `sign_off_family_release` prevents duplicate releases.
4. **Preserve Outcomes in an Immutable Ledger:** Every snapshot import, decision, approval, override, and release sign-off is stored in SQLite (`results/control_reviews.db`) with `BEFORE UPDATE` / `BEFORE DELETE` triggers enforcing append-only immutability on `audit_events` and one-click CSV export.

## Evaluation Methodology & Limitations

Full benchmark results live in `reports/day4_evaluation.md`. Key measurement design choices and scope boundaries:

- **Synthetic benchmark & pilot progression:** All 125 PDFs (48 contract families) are deterministically generated with clean digital text layers (no OCR noise, scanned signatures, or redlines). Prompt revision `relative-and-discount-v2` was iterated on the Day 2 pilot subset (5–8 PDFs) before running the full 125-document batch, and Prompt B specifically tests explicit reminders for known corpus edge cases (multi-page layouts, amendment old-vs-new values, governing-clause conflicts, Spanish formats).
- **Independent verification (non-circularity):**
  - Because `generate_dataset.py` uses `schedule.py` to build `expected_schedule.csv`, schedule accrual and proration math are verified independently against hand-worked golden examples in `tests/test_schedule_golden.py`.
  - End-to-end evaluation (`evaluation.py`) separates planted billing errors into four mutually exclusive buckets (`detected_cause_identified`, `detected_cause_unidentified`, `routed_to_review_not_detected`, and `missed`) so families blocked by the quote-verification gate are counted as routed to review, never silently credited as caught.
  - Review-routing labels (`y_true` in `routing.py`) are scored strictly against `answer_key.json` field/record ground truth—never from downstream evidence or discount-date guardrails.
- **Single-mode error homogeneity in routing:** Across the 125 saved extractions, all 14 true field-value errors share one failure mode (amendments hallucinating `billing_frequency` from `"per unit / month"`). While 5-fold `StratifiedGroupKFold` `LogisticRegression` separates those 14 cases cleanly via `is_amendment` + `extracted_has_frequency`, deterministic domain/control gates (`rule_domain_invariants_in_sample`) remain the right production control because they catch all 14 value errors *and* hold 14 additional documents with unverified PDF quotes for auditability.
- **Active-field denominators & Wilson intervals:** `applicable_fields` counts non-null ground-truth fields (preserved across parse failures and duplicate-SKU ambiguities) plus any spurious non-null predictions on absent clauses; record-level anomalies (`missing`, `unexpected`, `ambiguous`) are tracked alongside field scores. Wilson 95% confidence intervals treat field trials as i.i.d. approximations across documents.

## Tests (326)

- Hand-worked schedule and golden examples (`tests/test_schedule.py`, `tests/test_schedule_golden.py`: proration, mid-year amendment with inherited discount, discount ending mid-quarter, termination cut-off, one-time items)
- Money and date rules (float/sub-cent rejection, EN vs ES parsing, month-end clamping)
- Dataset checks: same seed → byte-identical output; every document validates; every billing field's evidence text is actually on the recorded PDF page; the stale summary value is never the answer; term segments don't overlap; full unsplit cycles equal months × quantity × price; every planted error shows up in the setup and every other row matches the truth
- Extraction, evidence, reconstruction, billing-comparison, and modeled-variance checks (relative starts, Spanish dates/durations, unknown-discount safeguards, frequency & one-time checks)
- Non-circular Day 4 evaluation, attribution, and stratified review-routing checks (`tests/test_day4_evaluation.py`, `tests/test_evaluation_attribution.py`, `tests/test_routing.py`, `tests/test_record_evaluation.py`)
- End-to-end integration tests using saved Claude responses to synthetic contract PDFs (`F003` and `F008` through `billing_setup.csv` / `billing_one_time_items.csv` comparison, plus Spanish relative-start reconstruction on `OF-2025-0005`) without reading `answer_key.json`
- Day 5 finance control workflow, in-memory PDF quote highlighting, SQLite state machine & append-only audit triggers, and headless Streamlit `AppTest` checks (`tests/test_day5_control_workflow.py`).
