# AI Contract-to-Billing Control System

Catch billing setup errors **before the first invoice goes out**.

This project reads SaaS contract PDFs (English and Spanish), extracts the billing terms with an LLM (with a quote and page number for every value), turns them into effective-dated terms and an expected billing schedule, and compares that against how the billing system is set up. Each mismatch is flagged with its dollar impact.

> All data is synthetic. "Ledgerline Software" and every customer name are made up.

## Status

| Day | Scope | Status |
|---|---|---|
| 1 | Data formats, money/date rules, expected-schedule engine, synthetic contract PDFs + answer key + billing setup with planted errors, tests | ✅ Done |
| 2 | LLM extraction with evidence (quote + page), extraction accuracy eval | ⏳ Next |
| 3 | Effective-dated terms from AI output, billing-setup checks with $ exposure | |
| 4 | End-to-end test (correct terms vs AI terms), review-routing model | |
| 5 | Streamlit + SQLite review app, write-up | |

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
  money.py, dates.py        # exact money, EN/ES amount parsing, month math
  schemas.py                # ContractDocument (answer key + AI target), evidence-wrapped extraction format
  billing/schedule.py       # expected billing schedule engine
  generation/               # synthetic families, PDF rendering, billing setup with planted errors
scripts/generate_dataset.py
tests/                      # hand-worked schedule examples, dataset integrity, determinism
```

## Tests (28)

- Hand-worked schedule examples (proration, mid-year amendment with discount, discount ending mid-quarter, termination cut-off, one-time items)
- Money and date rules (float/sub-cent rejection, EN vs ES parsing, month-end clamping)
- Dataset checks: same seed → byte-identical output; every document validates; every billing field's evidence text is actually on the recorded PDF page; the stale summary value is never the answer; term segments don't overlap; full months equal quantity × price; every planted error shows up in the setup and every other row matches the truth.
