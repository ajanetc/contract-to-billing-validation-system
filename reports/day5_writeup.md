# AI Contract-to-Billing Control System — Technical & Control Design Write-Up

## 1. Problem Statement: Preventative Pre-Invoice Billing Control

In B2B SaaS finance operations, contract terms agreed in executed PDFs (order forms, mid-term amendments, renewals, and termination notices) are frequently keyed or synced into the billing system with manual setup errors: wrong seat counts, stale pre-amendment prices, missed introductory discount expirations, billing on signature date instead of a relative start offset, billing quarterly instead of annually, or dropping one-time migration credits.

Once an inaccurate invoice goes out, remediation requires credit memos, re-invoicing, customer disputes, and delayed cash collection. This system implements a **preventative pre-invoice internal control**: every contract family must pass automated contract-to-setup reconciliation—or receive documented controller adjudication—before being released to billing.

> **Synthetic Benchmark Scope:** All contracts, customers ("Ledgerline Software"), and billing configurations in `data/` are deterministically generated from seed `20261121` (`125` PDFs across `48` contract families in English and Spanish). Evaluation results measure system behavior on this synthetic benchmark, not production performance claims.

---

## 2. System Architecture: Separating LLM Perception from Deterministic Accounting

A core architectural rule governs the pipeline: **the LLM reads text and cites evidence; deterministic Python performs all date math, contract inheritance, schedule accrual, and money arithmetic.**

```
Contract PDFs (EN / ES)
   │
   ▼  [pdf_reader.py + extractor.py / runner.py]
1. Evidenced Extraction (Claude claude-sonnet-4-6)
   Every extracted value carries {value, verbatim quote, 1-based page}.
   Unstated discounts stay null; relative starts extract integer day offsets.
   │
   ▼  [validate_extraction.py + check_evidence.py]
2. Schema, Relative-Date & Verbatim Quote Gate
   Resolves effective_date + N days in Python; verifies every quote appears
   on its stated PDF page before allowing automated approval.
   │
   ▼  [reconstruction.py + discount_dates.py + term_context.py + term_frequency.py]
3. Effective-Dated Family Reconstruction
   Applies Order Form -> Amendments -> Renewals -> Terminations in order.
   Tracks explicit, inherited, derived, and unknown provenance per field.
   │
   ▼  [comparison.py + one_time_comparison.py + schedule_adapter.py + exposure.py]
4. Multi-Layer Setup Reconciliation & Exact Decimal Variance
   Compares reconstructed terms & anniversary-cycle prorated schedules against
   billing_setup.csv and billing_one_time_items.csv (Decimal only, ROUND_HALF_UP).
   │
   ▼  [review_store.py + pdf_evidence.py + app.py]
5. Pre-Invoice Finance Control Workbench (Streamlit + SQLite)
   Presents exceptions alongside highlighted PDF pages, captures controller
   decisions/overrides, recomputes exposure live, and enforces an append-only
   SQLite audit ledger before authorizing release to billing.
```

### Key Guardrails
- **Exact Money & Anniversary-Cycle Proration Rules (`money.py`, `schedule.py`):** Floats, booleans, and sub-cent inputs are rejected. Full unsplit billing cycles (monthly, quarterly, or annual) equal `quantity × unit_price × cycle_months` (less active discount); split or terminated cycles prorate by `active_days ÷ cycle_days` over the natural unclipped cycle and round once per billing line (`ROUND_HALF_UP`).
- **No Silent Zero Discounts:** When a narrative order form or amendment does not state a discount, the LLM extracts `null` (`unknown`), never assuming `0%`. Amendments automatically inherit prior active discounts in `reconstruction.py` until their derived `discount_end_date`.
- **Cadence vs. Charge Variance Separation (`exposure.py`):** Full-segment over/under-billing (`segment_accrual` + `one_time_amount`) is reported separately from isolated `first_period_cadence` timing differences (computed at expected price/quantity) so cash-timing mismatches are never conflated with lifetime contract overcharges.

---

## 3. Benchmark Results & Engineering Takeaways (`N = 125` PDFs, `48` Families)

Full tables live in `reports/day4_evaluation.md`.

### 3.1 Extraction Accuracy & Cost (`claude-sonnet-4-6`, Prompt A)
- **Schema parse & record integrity:** `125/125` (`100%`) valid schema parses; `0` missing, unexpected, or duplicate/ambiguous line items; total batch cost **`$2.45`** (`mean 7.93s/doc`).
- **Explicitly evidenced field accuracy:** **`99.3%`** `[98.8%, 99.6%]` (`1970/1984`). Every header date, SKU, quantity, unit price, discount duration, termination cut-off, and one-time fee/credit achieved **`100.0%`** accuracy across English and Spanish, multi-page layouts, European number formatting (`1.425,00 €`), and conflicting order summaries.
- **Only two LLM failure modes occurred across all 125 PDFs:**
  1. **Cross-cell table quoting (`14/125` PDFs, `18` quotes):** Quoting `"Discount\nNone"` across column header + cell, which fails strict contiguous PDF substring matching and holds `13` families at the evidence gate.
  2. **Amendment cadence hallucination (`14/125` PDFs):** Extracting `billing_frequency = "monthly"` on amendments from unit-rate text (`"per unit per month"`, `"por unidad / mes"`). Deterministic context checks (`term_context.py`, `term_frequency.py`, `schedule_adapter.py`) catch all 14 cases and route post-amendment cadence to review rather than trusting the hallucinated value.
- **Prompt A vs. Prompt B (`N = 5` pilot check):** Appending generic reminders (read every page, check Spanish formats and old-vs-new values) produced identical accuracy (`85/85` explicit fields, `4/5` quote verification) at slightly higher token cost—confirming that schema constraints + deterministic Python checks carried the real reliability gains.

### 3.2 End-to-End Planted Error Detection (`31` Planted Errors, `0` False Alarms)
 across all `48` families (`$114,207.62` USD and `€60,122.61` EUR true setup variance):

| Mode | Errors Caught (`Cause Identified`) | Routed to Review (Evidence Gate) | Silently Missed | False Alarms | Families Sent to Review | Quantified Variance |
|---|---:|---:|---:|---:|---:|---|
| **Automatic** (`mismatch` only) | **`22/31`** *(100% of unblocked errors)* | `9` *(in `13` quote-held families)* | **`0`** | **`0`** | `0/48` | `$69,416.49` + `€5,817.84` |
| **Simulated Perfect Review** | **`22/31`** | `9` | **`0`** | **`0`** | **`25/48`** (`52.1%`) | **`$114,207.62` + `€60,122.61`** (`100%`) |

### 3.3 Why Domain-Invariant Routing Beats Naive ML Confidence Here
In a 5-fold `StratifiedGroupKFold` (grouped by `family_id`) routing experiment (`routing.py`) scored against non-circular `answer_key.json` labels:
- `LogisticRegression` achieved `1.000` F1 (`11.2%` review rate) only because all 14 true value errors in this synthetic run shared one linearly separable signature (`is_amendment` + `extracted_has_frequency`).
- In production, an ML router trained on historical errors would miss novel failure modes and ignore unverified evidence quotes on value-accurate extractions. The deterministic **`rule_domain_invariants`** control gate (`100%` recall on value errors + holding the `14` unverified-quote documents, `22.4%` document review rate) enforces auditability without overfitting to a single error mode.

---

## 4. Finance Control Workflow (`app.py` + `review_store.py` + `pdf_evidence.py`)

Rather than displaying a static list of mismatches, the Streamlit + SQLite application models an operational **four-step pre-invoice control loop** without reading any benchmark ground-truth files:

1. **Identify & Prioritize Control Exceptions (`ControlReviewStore`):**
   - Classifies every family into one of six release-gate states: `blocked_evidence`, `open_exceptions`, `held_for_remediation`, `pending_approval`, `ready_for_release`, or `released_to_billing`, tied to content-addressed `setup_snapshots` (`SNAP-...`) and `reconciliation_runs`.
   - Surfaces specific setup row targets (`S00xx`, `T00xx`, or `missing`), modeled over/under-billing dollar variance, and calculation basis.
2. **Present Verbatim & Visual Contract Evidence (`pdf_evidence.py`):**
   - Links each exception to its exact `{document_id, field, page, status, quote}` provenance chain and renders an in-memory PNG preview of the contract PDF page with translucent highlight boxes around the quoted text (falling back to line-by-line highlighting for multi-line table quotes like `"Discount\nNone"` without modifying the PDF on disk).
3. **Enforce Snapshot-Proven Remediation, Two-Person Variance Approval & Single-Release Locks:**
   - **Evidence-Gate Adjudication (e.g., `F013`):** Verifying `AMD-0013-01`'s table quote on the PDF page unlocks automated validation for `F013` and immediately surfaces two hidden setup errors (`S0044` missed amendment quantity + `S0045` price mismatch).
   - **Contract Term Adjudication (e.g., `F034`, `F005`):** Confirming `RNW-0034-01` grants no unstated discount (`0%`) on `PLT-CORE` live-recomputes `F034`'s exposure from `€1,152.00` to `€37,746.00`; clearing `AMD-0005-01`'s `"por unidad / mes"` unit-rate quote resolves the post-amendment cadence hold.
   - **Snapshot-Verified Remediation (e.g., `F008`):** Reviewers place confirmed errors (`S0028` renewal price overcharge + missing `$2,500` credit) on **`hold_billing_fix_setup`** with a Billing Ops ticket ID. Self-attested `remediated_verified` is rejected while the mismatch remains active: Billing Ops must update the setup and import a refreshed snapshot (`import_setup_snapshot`), which re-runs comparison, confirms `0.00` variance, preserves `{original_configured_value, original_setup_target_id, detected_snapshot_id}` alongside `{corrected_configured_value, corrected_setup_target_id, resolved_snapshot_id}`, and only then transitions `F008` to `ready_for_release`.
   - **Materiality & Duplicate-Release Guards:** Commercial variance waivers (`accept_variance_exception`) at or above `$1,000.00` (or with `unknown` exposure) enter `pending_approval` and require a separate approver (`approver != reviewer`). `sign_off_family_release` blocks duplicate release actions and automatically invalidates prior releases (with a `family_release_invalidated` audit event) if a subsequent snapshot introduces a regression.
4. **Preserve Outcomes in an Immutable Audit Ledger (`audit_events`):**
   - Every snapshot import, override, disposition, variance approval, and release sign-off records `actor`, UTC timestamp, `snapshot_id`, `run_id`, `before_state_json`, `after_state_json`, and mandatory rationale. SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers enforce append-only immutability at the database layer, with one-click CSV export for audit binders.

---

## 5. Limitations & Production Roadmap

1. **Clean Digital PDFs vs. Real Document Noise:** Synthetic PDFs have clean text layers. Real-world enterprise contracts include scanned wet-ink signatures, redlines, side letters, and Master Subscription Agreements (MSAs) where governing payment or renewal terms sit outside the order form.
2. **Pricing Model Coverage:** The schedule engine models fixed per-unit recurring subscriptions with percentage discounts and flat one-time fees/credits. Tiered/volume pricing, usage/overage metering, ramps, and multi-currency FX conversion are outside current scope.
3. **One-Time Charge Timing:** `ExtractedOneTimeCharge` captures `kind`, `amount`, and `description`, leaving exact contractual `charge_date` timing to human review rather than period-level schedule placement.
4. **Authentication & ERP Integration:** Reviewer identity in Streamlit is currently self-declared text input backed by local SQLite. A production deployment would enforce SSO authentication, role-based segregation of duties (preparer vs. approver), and direct read/write webhooks to Stripe, NetSuite, or Zuora.
