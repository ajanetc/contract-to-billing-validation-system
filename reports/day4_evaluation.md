# Day 4 Evaluation Report (Synthetic Benchmark)

- **Model:** `claude-sonnet-4-6`
- **Prompt revision:** `relative-and-discount-v2`
- **Prompt A documents evaluated:** `125` of `125`
- **Prompt B documents evaluated:** `5` of `125`

> All contracts, customers, and billing setups are synthetic. Results below reflect an experimental evaluation on saved responses, not production claims.

## 1. Prompt A Extraction Accuracy (95% Wilson Ranges)

- **Schema parse rate:** `125/125`
- **Documents with 100% quotes verified on stated PDF page:** `111/125`
- **Record-level anomalies (missing / unexpected / ambiguous):** `0 / 0 / 0`
- **Overall field accuracy (including answer-key `0` discount placeholders):** 94.8% [93.8%, 95.7%] (1970/2077)
- **Explicitly evidenced field accuracy:** 99.3% [98.8%, 99.6%] (1970/1984)
- **Total tokens & estimated API cost:** `326,150` in / `98,029` out (`$2.4487`)
- **Mean latency (`elapsed_seconds`):** `7.93s` across `108` timed calls

> *Scoring note:* `applicable_fields` equals non-null ground-truth fields plus any spurious non-null predictions on absent clauses (e.g., 14 amendment `billing_frequency` hallucinations expand `billing_frequency` from `65` to `79`). Wilson 95% intervals treat field trials as i.i.d. approximations across documents.

### By Document Type
| Document Type | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `amendment` | 89.1% [86.4%, 91.3%] (564/633) |
| `order_form` | 97.3% [96.1%, 98.1%] (967/994) |
| `renewal` | 96.8% [94.4%, 98.2%] (335/346) |
| `termination` | 100.0% [96.4%, 100.0%] (104/104) |

### By Layout
| Layout | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `fine_print` | 92.8% [89.7%, 95.0%] (346/373) |
| `multi_page` | 98.2% [96.8%, 99.1%] (563/573) |
| `narrative` | 91.5% [89.1%, 93.4%] (614/671) |
| `table` | 97.2% [95.2%, 98.3%] (447/460) |

### By Language
| Language | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `en` | 94.7% [93.6%, 95.7%] (1619/1709) |
| `es` | 95.4% [92.7%, 97.1%] (351/368) |

### By Field
| Field | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `billing_frequency` | 82.3% [72.4%, 89.1%] (65/79) |
| `currency` | 100.0% [97.0%, 100.0%] (125/125) |
| `customer_name` | 100.0% [97.0%, 100.0%] (125/125) |
| `document_number` | 100.0% [97.0%, 100.0%] (125/125) |
| `document_type` | 100.0% [97.0%, 100.0%] (125/125) |
| `effective_date` | 100.0% [97.0%, 100.0%] (125/125) |
| `language` | 100.0% [97.0%, 100.0%] (125/125) |
| `line_items.description` | 100.0% [97.9%, 100.0%] (180/180) |
| `line_items.discount_months` | 100.0% [85.7%, 100.0%] (23/23) |
| `line_items.discount_percent` | 48.3% [41.1%, 55.6%] (87/180) |
| `line_items.quantity` | 100.0% [97.9%, 100.0%] (180/180) |
| `line_items.sku` | 100.0% [97.9%, 100.0%] (180/180) |
| `line_items.unit_price` | 100.0% [97.9%, 100.0%] (180/180) |
| `one_time_charges.amount` | 100.0% [90.1%, 100.0%] (35/35) |
| `one_time_charges.description` | 100.0% [90.1%, 100.0%] (35/35) |
| `one_time_charges.kind` | 100.0% [90.1%, 100.0%] (35/35) |
| `references_document` | 100.0% [95.2%, 100.0%] (77/77) |
| `service_start_date` | 100.0% [94.4%, 100.0%] (65/65) |
| `term_end_date` | 100.0% [94.4%, 100.0%] (65/65) |
| `termination_date` | 100.0% [77.2%, 100.0%] (13/13) |

## 2. Prompt A vs. Prompt B (Paired Documents)

Paired documents (`N = 5`): `AMD-0002-01`, `OF-2025-0001`, `OF-2025-0003`, `OF-2025-0004`, `OF-2025-0005`

| Metric | Prompt A | Prompt B |
|---|---|---|
| Parse passed | `5/5` | `5/5` |
| All quotes verified | `4/5` | `4/5` |
| Overall field accuracy | 95.5% [89.0%, 98.2%] (85/89) | 95.5% [89.0%, 98.2%] (85/89) |
| Explicit field accuracy | 100.0% [95.7%, 100.0%] (85/85) | 100.0% [95.7%, 100.0%] (85/85) |
| Record anomalies (missing / unexpected / ambiguous) | `0 / 0 / 0` | `0 / 0 / 0` |
| Mean input / output tokens | `2601.0 / 849.0` | `2660.0 / 853.2` |
| Estimated cost (USD) | `$0.1026` | `$0.1039` |
| Mean elapsed seconds | `not recorded in earlier cache` | `not recorded in earlier cache` |

## 3. End-to-End Test: True Terms vs. AI-Extracted Terms

- **Complete families evaluated (`N = 48`):** `F001`, `F002`, `F003`, `F004`, `F005`, `F006`, `F007`, `F008`, `F009`, `F010`, `F011`, `F012`, `F013`, `F014`, `F015`, `F016`, `F017`, `F018`, `F019`, `F020`, `F021`, `F022`, `F023`, `F024`, `F025`, `F026`, `F027`, `F028`, `F029`, `F030`, `F031`, `F032`, `F033`, `F034`, `F035`, `F036`, `F037`, `F038`, `F039`, `F040`, `F041`, `F042`, `F043`, `F044`, `F045`, `F046`, `F047`, `F048`
- **Blocked families (evidence/parse gate, `13`):** `{'F001': 'ValueError: Evidence check failed for OF-2025-0001: 1 quote(s) not found on stated page', 'F006': 'ValueError: Evidence check failed for AMD-0006-01: 2 quote(s) not found on stated page', 'F011': 'ValueError: Evidence check failed for OF-2025-0011: 2 quote(s) not found on stated page', 'F012': 'ValueError: Evidence check failed for AMD-0012-01: 1 quote(s) not found on stated page', 'F013': 'ValueError: Evidence check failed for AMD-0013-01: 1 quote(s) not found on stated page', 'F022': 'ValueError: Evidence check failed for AMD-0022-02: 2 quote(s) not found on stated page', 'F023': 'ValueError: Evidence check failed for AMD-0023-01: 1 quote(s) not found on stated page', 'F024': 'ValueError: Evidence check failed for RNW-0024-01: 1 quote(s) not found on stated page', 'F029': 'ValueError: Evidence check failed for AMD-0029-01: 2 quote(s) not found on stated page', 'F030': 'ValueError: Evidence check failed for AMD-0030-01: 1 quote(s) not found on stated page', 'F037': 'ValueError: Evidence check failed for AMD-0037-02: 1 quote(s) not found on stated page', 'F043': 'ValueError: Evidence check failed for OF-2025-0043: 1 quote(s) not found on stated page', 'F048': 'ValueError: Evidence check failed for OF-2025-0048: 1 quote(s) not found on stated page'}`
- **True planted errors in evaluated families (`31`):** `E001`, `E002`, `E003`, `E028`, `E029`, `E004`, `E005`, `E006`, `E030`, `E007`, `E008`, `E009`, `E010`, `E011`, `E012`, `E013`, `E014`, `E015`, `E016`, `E017`, `E031`, `E018`, `E019`, `E020`, `E021`, `E022`, `E023`, `E024`, `E025`, `E026`, `E027`
- **True modeled charge variance:** `{'EUR': Decimal('60226.65'), 'USD': Decimal('114227.52')}`

| Mode | Cause Identified (`Caught`) | Cause Unidentified | Routed to Review (Not Auto-Detected) | Silently Missed | False Alarms | Families Sent to Review | Quantified Charge Variance | Gross Family Variance Gap |
|---|---:|---:|---:|---:|---:|---:|---|---|
| **Automatic** *(mismatch findings only)* | `19/31` | `0` | `9` (`['E004', 'E005', 'E006', 'E011', 'E012', 'E016', 'E020', 'E021', 'E025']`) | `3` (`['E001', 'E010', 'E027']`) | `0` | `0/48` | `{'USD': Decimal('66565.35'), 'EUR': Decimal('2177.34')}` | `{'EUR': Decimal('58049.31'), 'USD': Decimal('47662.17')}` |
| **Simulated perfect review** *(mismatch + needs_review; reference recovery on reviewed families)* | `22/31` | `0` | `9` (`['E004', 'E005', 'E006', 'E011', 'E012', 'E016', 'E020', 'E021', 'E025']`) | `0` (`none`) | `0` | `39/48` | `{'EUR': Decimal('60226.65'), 'USD': Decimal('114227.52')}` | `none` |

## 4. Review Routing Experiment (Rule Baselines vs. StratifiedGroupKFold Logistic Regression)

- **Dataset:** `125` documents across `48` families (`14` documents with a true field/record extraction error against `answer_key.json`).
- **Cross-validation:** `5`-fold `StratifiedGroupKFold` grouped by `family_id` (Experimental out-of-fold StratifiedGroupKFold evaluation grouped by family_id on parsed documents against non-circular answer_key.json labels (synthetic benchmark; not a production claim).)
- **Interpretation note:** All `14` true field-value errors in this synthetic batch are a single homogeneous failure mode (amendments hallucinating `billing_frequency`), linearly separable via `is_amendment` + `extracted_has_frequency`. `rule_domain_invariants_in_sample` intentionally also routes `34` value-accurate documents with unverified PDF quotes or underived discount end dates as governance/audit holds (counted here as `FP` against value-only `y_true`).

| Router | Precision | Recall (% Errors Caught) | F1 | % Sent to Review | TP / FP / TN / FN |
|---|---:|---:|---:|---:|---|
| `rule_quote_and_null_baseline` | `18.9%` | `100.0%` | `0.318` | `59.2%` | `14 / 60 / 51 / 0` |
| `logistic_regression_5fold_stratified_group_cv` | `100.0%` | `100.0%` | `1.000` | `11.2%` | `14 / 0 / 111 / 0` |
| `rule_domain_invariants_in_sample` | `29.2%` | `100.0%` | `0.452` | `38.4%` | `14 / 34 / 77 / 0` |

**Top standardized logistic regression coefficients (`|w|`):** `extracted_has_frequency` (`+2.484`), `is_amendment` (`+2.248`), `is_renewal` (`-0.498`), `has_relative_start` (`-0.489`), `page_count` (`-0.474`), `unknown_discount_count` (`+0.469`)

## 5. Observed Failure Patterns & Proposed Fixes

- **Unstated narrative/amendment discount returned as null vs. answer-key 0 placeholder** (`93` occurrence(s) across `AMD-0001-01`, `AMD-0002-01`, `AMD-0002-02`, `AMD-0003-01`, `AMD-0004-01`, `AMD-0004-02`, `AMD-0005-01`, `AMD-0006-01`, `AMD-0006-02`, `AMD-0007-01`, `AMD-0009-01`, `AMD-0010-01`, `AMD-0011-01`, `AMD-0012-01`, `AMD-0013-01`, `AMD-0015-01`, `AMD-0016-01`, `AMD-0019-01`, `AMD-0019-02`, `AMD-0022-01`, `AMD-0022-02`, `AMD-0023-01`, `AMD-0025-01`, `AMD-0026-01`, `AMD-0027-01`, `AMD-0029-01`, `AMD-0030-01`, `AMD-0031-01`, `AMD-0032-01`, `AMD-0033-01`, `AMD-0033-02`, `AMD-0035-01`, `AMD-0037-01`, `AMD-0037-02`, `AMD-0038-01`, `AMD-0039-01`, `AMD-0040-01`, `AMD-0040-02`, `AMD-0043-01`, `AMD-0043-02`, `AMD-0044-01`, `AMD-0044-02`, `AMD-0045-01`, `AMD-0045-02`, `AMD-0046-01`, `AMD-0048-01`, `AMD-0048-02`, `OF-2025-0003`, `OF-2025-0004`, `OF-2025-0007`, `OF-2025-0008`, `OF-2025-0013`, `OF-2025-0014`, `OF-2025-0019`, `OF-2025-0023`, `OF-2025-0028`, `OF-2025-0029`, `OF-2025-0036`, `OF-2025-0045`, `OF-2026-0018`, `OF-2026-0027`, `OF-2026-0037`, `OF-2026-0039`, `RNW-0001-01`, `RNW-0015-01`, `RNW-0016-01`, `RNW-0017-01`, `RNW-0028-01`, `RNW-0034-01`): Expected conservative behavior: keep null -> needs_review rather than assuming 0%.
- **Extracted quote spans table header + cell or does not match contiguous PDF text** (`18` occurrence(s) across `AMD-0006-01`, `AMD-0012-01`, `AMD-0013-01`, `AMD-0022-02`, `AMD-0023-01`, `AMD-0029-01`, `AMD-0030-01`, `AMD-0037-02`, `AMD-0048-02`, `OF-2025-0001`, `OF-2025-0011`, `OF-2025-0043`, `OF-2025-0048`, `RNW-0024-01`): Prompt guidance to quote only cell value text (e.g. 'None'), not column header + cell.
- **Verbatim PDF quote exists, but extracted field misinterprets clause meaning** (`14` occurrence(s) across `AMD-0004-02`, `AMD-0005-01`, `AMD-0006-02`, `AMD-0007-01`, `AMD-0010-01`, `AMD-0015-01`, `AMD-0016-01`, `AMD-0019-01`, `AMD-0019-02`, `AMD-0033-01`, `AMD-0037-01`, `AMD-0038-01`, `AMD-0040-02`, `AMD-0045-01`): Enforce token/window context checks (e.g. term_context.py rejecting 'por unidad / mes' as billing cadence).
