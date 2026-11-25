# Day 4 Evaluation Report (Synthetic Benchmark)

- **Model:** `claude-sonnet-4-6`
- **Prompt revision:** `relative-and-discount-v2`
- **Prompt A documents evaluated:** `17` of `125`
- **Prompt B documents evaluated:** `5` of `125`

> All contracts, customers, and billing setups are synthetic. Results below reflect an experimental evaluation on saved responses, not production claims.

## 1. Prompt A Extraction Accuracy (95% Wilson Ranges)

- **Schema parse rate:** `17/17`
- **Documents with 100% quotes verified on stated PDF page:** `16/17`
- **Overall field accuracy (including answer-key `0` discount placeholders):** 94.9% [91.8%, 96.9%] (281/296)
- **Explicitly evidenced field accuracy:** 99.7% [98.0%, 99.9%] (281/282)

### By Document Type
| Document Type | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `amendment` | 90.4% [79.4%, 95.8%] (47/52) |
| `order_form` | 94.0% [89.4%, 96.7%] (158/168) |
| `renewal` | 100.0% [94.0%, 100.0%] (60/60) |
| `termination` | 100.0% [80.6%, 100.0%] (16/16) |

### By Layout
| Layout | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `fine_print` | 100.0% [67.6%, 100.0%] (8/8) |
| `multi_page` | 98.0% [93.1%, 99.5%] (99/101) |
| `narrative` | 93.4% [88.5%, 96.3%] (155/166) |
| `table` | 90.5% [71.1%, 97.4%] (19/21) |

### By Language
| Language | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `en` | 94.4% [89.7%, 97.0%] (152/161) |
| `es` | 95.6% [90.6%, 98.0%] (129/135) |

### By Field
| Field | Accuracy [95% CI] (Correct / Applicable) |
|---|---|
| `billing_frequency` | 91.7% [64.6%, 98.5%] (11/12) |
| `currency` | 100.0% [81.6%, 100.0%] (17/17) |
| `customer_name` | 100.0% [81.6%, 100.0%] (17/17) |
| `document_number` | 100.0% [81.6%, 100.0%] (17/17) |
| `document_type` | 100.0% [81.6%, 100.0%] (17/17) |
| `effective_date` | 100.0% [81.6%, 100.0%] (17/17) |
| `language` | 100.0% [81.6%, 100.0%] (17/17) |
| `line_items.description` | 100.0% [87.1%, 100.0%] (26/26) |
| `line_items.discount_months` | 100.0% [51.0%, 100.0%] (4/4) |
| `line_items.discount_percent` | 46.2% [28.8%, 64.5%] (12/26) |
| `line_items.quantity` | 100.0% [87.1%, 100.0%] (26/26) |
| `line_items.sku` | 100.0% [87.1%, 100.0%] (26/26) |
| `line_items.unit_price` | 100.0% [87.1%, 100.0%] (26/26) |
| `one_time_charges.amount` | 100.0% [56.5%, 100.0%] (5/5) |
| `one_time_charges.description` | 100.0% [56.5%, 100.0%] (5/5) |
| `one_time_charges.kind` | 100.0% [56.5%, 100.0%] (5/5) |
| `references_document` | 100.0% [70.1%, 100.0%] (9/9) |
| `service_start_date` | 100.0% [74.1%, 100.0%] (11/11) |
| `term_end_date` | 100.0% [74.1%, 100.0%] (11/11) |
| `termination_date` | 100.0% [34.2%, 100.0%] (2/2) |

## 2. Prompt A vs. Prompt B (Paired Documents)

Paired documents (`N = 5`): `AMD-0002-01`, `OF-2025-0001`, `OF-2025-0003`, `OF-2025-0004`, `OF-2025-0005`

| Metric | Prompt A | Prompt B |
|---|---|---|
| Parse passed | `5/5` | `5/5` |
| All quotes verified | `4/5` | `4/5` |
| Overall field accuracy | 95.5% [89.0%, 98.2%] (85/89) | 95.5% [89.0%, 98.2%] (85/89) |
| Explicit field accuracy | 100.0% [95.7%, 100.0%] (85/85) | 100.0% [95.7%, 100.0%] (85/85) |
| Mean input / output tokens | `2601.0 / 849.0` | `2660.0 / 853.2` |
| Estimated cost (USD) | `$0.1026` | `$0.1039` |
| Mean elapsed seconds | `not recorded in earlier cache` | `not recorded in earlier cache` |

## 3. End-to-End Test: True Terms vs. AI-Extracted Terms

- **Complete families evaluated (`N = 6`):** `F003`, `F005`, `F008`, `F014`, `F018`, `F039`
- **Blocked families (evidence/parse gate):** `none`
- **True planted errors in evaluated families (`5`):** `E002`, `E003`, `E028`, `E007`, `E023`
- **True modeled charge variance:** `{'EUR': Decimal('13419.07'), 'USD': Decimal('7792.00')}`

| Mode | Planted Errors Caught | Missed Errors | False Alarms | Families Sent to Review | Quantified Charge Variance | Unquantified / Missed Variance |
|---|---:|---|---:|---:|---|---|
| **Without human review** *(auto-mismatch only)* | `5/5` | `none` | `0` | `0/6` | `{'USD': Decimal('7792.00'), 'EUR': Decimal('2177.34')}` | `{'EUR': Decimal('11241.73')}` |
| **With human review** *(reviewing incomplete/blocked)* | `5/5` | `none` | `0` | `6/6` | `{'USD': Decimal('7792.00'), 'EUR': Decimal('13419.07')}` | `none` |

## 4. Review Routing Experiment (Rule Baseline vs. Logistic Regression)

- **Dataset:** `17` documents across `9` families (`4` documents with an extraction error, missing quote, or underived active discount).
- **Cross-validation:** `4`-fold `GroupKFold` grouped by `family_id` (Experimental out-of-fold evaluation grouped by family_id (synthetic benchmark; not a production claim).)

| Router | Precision | Recall (% Errors Caught) | F1 | % Sent to Review | TP / FP / TN / FN |
|---|---:|---:|---:|---:|---|
| `rule_focused_baseline` | `100.0%` | `100.0%` | `1.000` | `23.5%` | `4 / 0 / 13 / 0` |
| `rule_conservative_baseline` | `36.4%` | `100.0%` | `0.533` | `64.7%` | `4 / 7 / 6 / 0` |
| `logistic_regression_4fold_group_cv` | `100.0%` | `50.0%` | `0.667` | `11.8%` | `2 / 0 / 13 / 2` |

## 5. Observed Failure Patterns & Proposed Fixes

- **Unstated narrative/amendment discount returned as null vs. answer-key 0 placeholder** (`14` occurrence(s) across `AMD-0002-01`, `AMD-0003-01`, `AMD-0005-01`, `AMD-0039-01`, `OF-2025-0003`, `OF-2025-0004`, `OF-2025-0008`, `OF-2025-0014`, `OF-2026-0018`, `OF-2026-0039`): Expected conservative behavior: keep null -> needs_review rather than assuming 0%.
- **Extracted quote spans table header + cell or does not match contiguous PDF text** (`1` occurrence(s) across `OF-2025-0001`): Prompt guidance to quote only cell value text (e.g. 'None'), not column header + cell.
- **Verbatim PDF quote exists, but extracted field misinterprets clause meaning** (`1` occurrence(s) across `AMD-0005-01`): Enforce token/window context checks (e.g. term_context.py rejecting 'por unidad / mes' as billing cadence).
