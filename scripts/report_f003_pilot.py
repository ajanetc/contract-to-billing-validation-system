"""Exploratory family report using saved extractions, PDFs, and setup rows.

The caller must supply the complete document family. This report does not
create invoices or establish that quotes semantically prove their values.
"""

import argparse
import csv
import json
import re
from pathlib import Path

from contract_billing.billing.family_validation import (
    validate_family_extractions,
)
from contract_billing.evaluation import DEFAULT_RESULTS_DIR, load_saved_by_doc
from contract_billing.extraction_records import extraction_to_record
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.validate_extraction import parse_saved_extraction


# Defaults retain the original F003 pilot and sensitivity-check behavior.
FAMILY_ID = "F003"
DOCUMENT_IDS = ("OF-2025-0003", "AMD-0003-01")
MODEL = "claude-sonnet-4-6"
REVISION = "relative-and-discount-v2"
VERSION = "A"


def _validate_selection(family_id, document_ids):
    if not isinstance(family_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+", family_id
    ):
        raise ValueError("Invalid family ID")

    if not document_ids:
        raise ValueError("At least one document ID is required")

    if len(document_ids) != len(set(document_ids)):
        raise ValueError("Duplicate document IDs")

    for document_id in document_ids:
        if not isinstance(document_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]+", document_id
        ):
            raise ValueError(f"Invalid document ID: {document_id!r}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Review a family using saved extraction responses."
    )
    parser.add_argument(
        "family_id",
        nargs="?",
        help="Family ID; omit all positional arguments for the F003 pilot",
    )
    parser.add_argument(
        "document_ids",
        nargs="*",
        help="All document IDs belonging to the selected family",
    )
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--revision", default=REVISION)
    parser.add_argument("--version", choices=("A", "B"), default=VERSION)
    parser.add_argument(
        "--results-dir",
        default=DEFAULT_RESULTS_DIR,
        help=(
            "Directory containing saved extraction JSON files "
            "(falls back to data/saved_extractions_prompt_{a,b}.json when absent)."
        ),
    )

    args = parser.parse_args(argv)

    if args.family_id is None:
        args.family_id = FAMILY_ID
        args.document_ids = list(DOCUMENT_IDS)
    elif not args.document_ids:
        parser.error("Provide the complete document list for the family")

    try:
        _validate_selection(args.family_id, args.document_ids)
    except ValueError as error:
        parser.error(str(error))

    return args


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def load_saved_extraction(
    document_id,
    model=MODEL,
    revision=REVISION,
    version=VERSION,
    results_dir=DEFAULT_RESULTS_DIR,
):
    matches = []
    results_path = Path(results_dir) if results_dir is not None else None

    if results_path is not None and results_path.is_dir():
        for path in sorted(results_path.glob("*.json")):
            result = json.loads(path.read_text(encoding="utf-8"))

            if (
                result.get("document_id") == document_id
                and result.get("model") == model
                and result.get("prompt_revision") == revision
                and result.get("prompt_version") == version
            ):
                matches.append((path, result))

    if not matches and (
        results_path is None or results_path == Path(DEFAULT_RESULTS_DIR)
    ):
        fallback = load_saved_by_doc(
            results_dir=None,
            model=model,
            prompt_revision=revision,
            prompt_version=version,
        ).get(document_id)
        if fallback is not None:
            snapshot_path = Path("data") / (
                f"saved_extractions_prompt_{version.lower()}.json"
            )
            matches.append((snapshot_path, fallback))

    if len(matches) != 1:
        raise ValueError(
            f"{document_id}: expected one saved response, found {len(matches)}"
        )

    path, result = matches[0]
    extracted = parse_saved_extraction(result)

    if extracted.document_number.value != document_id:
        raise ValueError(f"{document_id}: extracted document number differs")

    return path, extracted


def reconstruction_record(document_id, extracted, family_id=FAMILY_ID):
    return extraction_to_record(
        extracted,
        document_id=document_id,
        family_id=family_id,
    )


def report_family(
    family_id,
    document_ids,
    model,
    revision,
    version,
    results_dir=DEFAULT_RESULTS_DIR,
):
    _validate_selection(family_id, document_ids)

    extractions_by_doc = {}
    pages_by_doc = {}
    paths_by_doc = {}

    print(f"=== {family_id}: saved extraction review ===")
    print("Document list supplied:", ", ".join(document_ids))
    print("The caller must verify that this document list is complete.")

    for document_id in document_ids:
        path, extracted = load_saved_extraction(
            document_id,
            model=model,
            revision=revision,
            version=version,
            results_dir=results_dir,
        )
        pages = read_pdf_pages(
            Path("data/documents") / f"{document_id}.pdf"
        )
        extractions_by_doc[document_id] = extracted
        pages_by_doc[document_id] = pages
        paths_by_doc[document_id] = path

    setup_rows = read_csv(Path("data/billing_setup.csv"))
    configured_items = read_csv(Path("data/billing_one_time_items.csv"))

    report = validate_family_extractions(
        family_id=family_id,
        document_ids=document_ids,
        extractions_by_doc=extractions_by_doc,
        pages_by_doc=pages_by_doc,
        configured_recurring_rows=setup_rows,
        configured_one_time_rows=configured_items,
    )

    for document_id in document_ids:
        checks = report.evidence_checks[document_id]
        missing = [check for check in checks if not check["quote_found"]]
        print(f"\n{document_id}")
        print(f"  Saved response: {paths_by_doc[document_id]}")
        print(f"  Quotes found: {len(checks) - len(missing)}/{len(checks)}")

    print("\n=== Reconstructed recurring terms ===")
    for term in report.terms:
        print(f"\n{term.sku}: {term.start_date} to {term.end_date}")
        print(
            f"  Quantity: {term.quantity.value} / "
            f"{term.quantity.source_document}, page {term.quantity.page}"
        )
        print(f"    Quote: {term.quantity.quote}")
        print(
            f"  Unit price: {term.unit_price.value} / "
            f"{term.unit_price.source_document}, page {term.unit_price.page}"
        )
        print(f"    Quote: {term.unit_price.quote}")
        print(
            f"  Discount: {term.discount_percent.value} "
            f"({term.discount_percent.status})"
        )

    print("\n=== Recurring setup comparison ===")
    print(f"Checked fields: {', '.join(report.checked_recurring_fields)}")
    print("Coverage is also checked.")

    if "unit_price" not in report.checked_recurring_fields:
        print("Unit price: needs review because currency wasn't established")

    print(f"Findings: {len(report.recurring_findings)}")
    for finding, exp in zip(report.recurring_findings, report.recurring_exposures):
        exposure_text = (
            f" / variance={exp.variance:+.2f} {exp.currency}, "
            f"exposure={exp.exposure} {exp.currency} ({exp.basis})"
            if exp.exposure is not None and exp.variance is not None
            else " / variance=unknown"
        )
        print(
            f"  {finding.sku} / {finding.start_date} to "
            f"{finding.end_date} / {finding.field} / {finding.status} / "
            f"expected={finding.expected}, actual={finding.actual}{exposure_text}"
        )

    print("\n=== One-time items ===")
    for document_id in document_ids:
        extracted = extractions_by_doc[document_id]
        for charge in extracted.one_time_charges:
            print(
                f"  Extracted from {document_id}: "
                f"{charge.kind.value} / {charge.description.value} / "
                f"{charge.amount.value}"
            )
            print(
                f"    Amount quote, page {charge.amount.page}: "
                f"{charge.amount.quote}"
            )

    for item in [row for row in configured_items if row["family_id"] == family_id]:
        print(
            f"  Configured: {item['item_id']} / {item['kind']} / "
            f"{item['description']} / {item['amount']} / "
            f"date={item['charge_date']} / {item['currency']}"
        )

    print(f"One-time findings: {len(report.one_time_findings)}")
    for finding, exp in zip(report.one_time_findings, report.one_time_exposures):
        exposure_text = (
            f" / variance={exp.variance:+.2f} {exp.currency}, "
            f"exposure={exp.exposure} {exp.currency} ({exp.basis})"
            if exp.exposure is not None and exp.variance is not None
            else " / variance=unknown"
        )
        print(
            f"  {finding.kind} / {finding.description} / {finding.field} / "
            f"{finding.status} / expected={finding.expected}, "
            f"actual={finding.actual} / reason={finding.reason}{exposure_text}"
        )

    summary = report.exposure_summary
    print("\n=== Modeled billing-setup variance ===")
    if summary.charge_exposure_by_currency:
        qualifier = (
            "complete"
            if summary.is_complete
            else (
                f"incomplete subtotal; excludes {summary.unresolved_finding_count} "
                f"unresolved finding(s)"
                + (
                    f" and skipped {', '.join(summary.skipped_recurring_fields)}"
                    if summary.skipped_recurring_fields
                    else ""
                )
            )
        )
        for currency in sorted(summary.charge_exposure_by_currency):
            gross = summary.charge_exposure_by_currency[currency]
            net = summary.net_charge_variance_by_currency[currency]
            print(
                f"  Charge variance ({currency}): gross={gross}, "
                f"net={net:+.2f} ({qualifier})"
            )
    elif summary.is_complete:
        print(
            "  Charge variance: 0.00 "
            "(complete; 0 unresolved findings, no skipped checks)"
        )
    else:
        print(
            "  Charge variance: no quantified mismatches "
            f"(incomplete; {summary.unresolved_finding_count} unresolved finding(s)"
            + (
                f", skipped {', '.join(summary.skipped_recurring_fields)}"
                if summary.skipped_recurring_fields
                else ""
            )
            + ")"
        )

    if summary.cadence_exposure_by_currency:
        for currency in sorted(summary.cadence_exposure_by_currency):
            gross = summary.cadence_exposure_by_currency[currency]
            net = summary.net_cadence_variance_by_currency[currency]
            print(
                f"  First-period cadence variance ({currency}): "
                f"gross={gross}, net={net:+.2f}"
            )
    else:
        print("  First-period cadence variance: none")

    print(f"  Quantified findings: {summary.quantified_finding_count}")
    print(
        "  Unresolved findings (unknown variance): "
        f"{summary.unresolved_finding_count}"
    )
    print(
        "  Skipped recurring checks: "
        + (
            ", ".join(summary.skipped_recurring_fields)
            if summary.skipped_recurring_fields
            else "none"
        )
    )

    exp_sched = report.expected_schedule
    print("\n=== Expected recurring billing schedule ===")
    print(f"  Quantified schedule lines: {len(exp_sched.lines)}")
    for line in exp_sched.lines[:12]:
        print(
            f"    {line.period_start} to {line.period_end} / {line.sku} / "
            f"{line.amount} {line.currency} ({line.term_document})"
        )
    if len(exp_sched.lines) > 12:
        print(f"    ... ({len(exp_sched.lines) - 12} additional schedule lines)")
    print(
        "  Unscheduled recurring period-SKU segments: "
        f"{len(exp_sched.unscheduled_segments)}"
    )
    print(
        f"  Configured recurring schedule lines: "
        f"{len(report.configured_recurring_schedule)}"
    )
    sched_mismatches = [
        f for f in report.schedule_findings if f.status == "mismatch"
    ]
    sched_reviews = [
        f for f in report.schedule_findings if f.status == "needs_review"
    ]
    print(
        f"  Schedule reconciliation findings: "
        f"{len(sched_mismatches)} mismatch(es), "
        f"{len(sched_reviews)} needs_review"
    )
    for finding in sched_mismatches[:12]:
        var_text = (
            f", variance={finding.variance:+.2f} {finding.currency}"
            if finding.variance is not None and finding.currency is not None
            else ""
        )
        print(
            f"    {finding.sku} / {finding.period_start} to "
            f"{finding.period_end} / expected={finding.expected_amount}, "
            f"actual={finding.actual_amount}{var_text} / {finding.reason}"
        )

    print("\nQuote presence does not prove semantic correctness.")


def main(argv=None):
    args = parse_args(argv)
    report_family(
        args.family_id,
        args.document_ids,
        args.model,
        args.revision,
        args.version,
        results_dir=args.results_dir,
    )


if __name__ == "__main__":
    main()