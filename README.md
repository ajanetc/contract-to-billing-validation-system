# Contract-to-Billing Validation System

I designed **Billing Control Center** to help SaaS billing teams catch setup errors before invoicing. Reviewers can compare charges with highlighted contract terms, hold billing, and verify corrections.

![Portfolio overview showing quantified USD and EUR exposure and incomplete assessments](assets/screenshots/overview.png)

## Two billing decisions

| Synthetic case | What the system found | What to correct |
|---|---|---|
| **[Sagebrush Energy · F008](assets/screenshots/f008-summary.png)** | A $441 monthly price difference over 12 months plus a missing $2,500 credit would overcharge the customer by **$7,792**. | Correct the unit price and apply the credit. |
| **Meridian Health · F002** | Quarterly billing instead of monthly would charge **$2,821.50 more in the first period**. The full-term total stays the same. | Correct the billing schedule. |

![F008 showing the configured price alongside the highlighted renewal clause](assets/screenshots/f008-evidence.png)

## Benchmark results

Across 125 synthetic English and Spanish PDFs covering 48 contract families, the system **automatically identified 22 of 31 planted billing errors**. The other nine were in contract families routed to manual review and received no credit for automatic detection.

Claude extracts terms with page citations. Python calculates expected charges. The Streamlit interface distinguishes confirmed zero exposure from incomplete assessments, and SQLite records review decisions and approvals.

[Evaluation](reports/day4_evaluation.md) · [Control design](reports/day5_writeup.md) · [Run locally](SETUP.md)
