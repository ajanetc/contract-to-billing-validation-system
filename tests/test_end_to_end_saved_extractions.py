import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from contract_billing.billing.family_validation import (
    validate_family_extractions,
)
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.billing.schedule_adapter import build_expected_schedule
from contract_billing.billing.term_context import extract_billing_context
from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.extraction_records import extraction_to_record
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.reconstruction import reconstruct_family
from contract_billing.validate_extraction import parse_saved_extraction

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "extractions"
DATA_DIR = PROJECT_ROOT / "data"


def _load_csv(name):
    with (DATA_DIR / name).open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _load_fixture_extraction(doc_id):
    payload = json.loads(
        (FIXTURES_DIR / f"{doc_id}.json").read_text(encoding="utf-8")
    )
    return parse_saved_extraction(payload)


def _load_pages(doc_id):
    return read_pdf_pages(DATA_DIR / "documents" / f"{doc_id}.pdf")


def test_f008_end_to_end_detects_planted_price_and_missing_credit():
    doc_ids = ("OF-2025-0008", "RNW-0008-01")
    extractions = {doc_id: _load_fixture_extraction(doc_id) for doc_id in doc_ids}
    pages = {doc_id: _load_pages(doc_id) for doc_id in doc_ids}

    report = validate_family_extractions(
        family_id="F008",
        document_ids=doc_ids,
        extractions_by_doc=extractions,
        pages_by_doc=pages,
        configured_recurring_rows=_load_csv("billing_setup.csv"),
        configured_one_time_rows=_load_csv("billing_one_time_items.csv"),
    )

    assert "unit_price" in report.checked_recurring_fields
    assert "billing_frequency" in report.checked_recurring_fields

    recurring_mismatches = [
        finding for finding in report.recurring_findings
        if finding.status == "mismatch"
    ]
    assert len(recurring_mismatches) == 1
    price_error = recurring_mismatches[0]
    assert price_error.sku == "PLT-ENT"
    assert price_error.start_date == date(2026, 9, 1)
    assert price_error.end_date == date(2027, 8, 31)
    assert price_error.field == "unit_price"
    assert price_error.expected == Decimal("4410.00")
    assert price_error.actual == Decimal("4851.00")

    recurring_reviews = [
        finding for finding in report.recurring_findings
        if finding.status == "needs_review"
    ]
    assert {finding.field for finding in recurring_reviews} == {
        "discount_percent",
        "discount_end_date",
    }
    assert all(
        finding.start_date == date(2025, 9, 1)
        for finding in recurring_reviews
    )

    one_time_mismatches = [
        finding for finding in report.one_time_findings
        if finding.status == "mismatch"
    ]
    assert len(one_time_mismatches) == 1
    missing_credit = one_time_mismatches[0]
    assert missing_credit.kind == "credit"
    assert missing_credit.description == "Migration credit"
    assert missing_credit.field == "coverage"
    assert missing_credit.expected == "present"
    assert missing_credit.actual == "missing"

    one_time_reviews = [
        finding for finding in report.one_time_findings
        if finding.status == "needs_review"
    ]
    assert len(one_time_reviews) == 1
    assert one_time_reviews[0].description == "Onboarding fee"
    assert one_time_reviews[0].field == "charge_date"
    assert one_time_reviews[0].actual == date(2025, 9, 1)

    # Modeled setup variance: E003 (+$5,292.00) + E028 (+$2,500.00).
    price_idx = report.recurring_findings.index(price_error)
    assert report.recurring_exposures[price_idx].variance == Decimal("5292.00")
    assert report.recurring_exposures[price_idx].exposure == Decimal("5292.00")

    credit_idx = report.one_time_findings.index(missing_credit)
    assert report.one_time_exposures[credit_idx].variance == Decimal("2500.00")
    assert report.one_time_exposures[credit_idx].exposure == Decimal("2500.00")

    summary = report.exposure_summary
    assert summary.charge_exposure_by_currency == {"USD": Decimal("7792.00")}
    assert summary.net_charge_variance_by_currency == {"USD": Decimal("7792.00")}
    assert summary.cadence_exposure_by_currency == {}
    assert summary.quantified_finding_count == 2
    assert summary.unresolved_finding_count == 5
    assert summary.skipped_recurring_fields == ()
    assert not summary.is_complete

    # Expected & configured recurring schedules reconciled via schedule.py.
    assert len(report.expected_schedule.lines) == 2
    assert len(report.expected_schedule.unscheduled_segments) == 8
    assert report.expected_schedule.unscheduled_one_time_count == 2
    assert not report.expected_schedule.is_complete

    sched_mismatches = [
        f for f in report.schedule_findings if f.status == "mismatch"
    ]
    assert len(sched_mismatches) == 1
    assert sched_mismatches[0].sku == "PLT-ENT"
    assert sched_mismatches[0].period_start == date(2026, 9, 1)
    assert sched_mismatches[0].period_end == date(2027, 8, 31)
    assert sched_mismatches[0].expected_amount == Decimal("52920.00")
    assert sched_mismatches[0].actual_amount == Decimal("58212.00")
    assert sched_mismatches[0].variance == Decimal("5292.00")


def test_f003_end_to_end_handles_amendment_and_one_time_credit():
    doc_ids = ("OF-2025-0003", "AMD-0003-01")
    extractions = {doc_id: _load_fixture_extraction(doc_id) for doc_id in doc_ids}
    pages = {doc_id: _load_pages(doc_id) for doc_id in doc_ids}

    report = validate_family_extractions(
        family_id="F003",
        document_ids=doc_ids,
        extractions_by_doc=extractions,
        pages_by_doc=pages,
        configured_recurring_rows=_load_csv("billing_setup.csv"),
        configured_one_time_rows=_load_csv("billing_one_time_items.csv"),
    )

    assert not any(
        finding.status == "mismatch"
        for finding in report.recurring_findings
    )
    assert any(
        finding.field == "billing_frequency"
        and finding.status == "needs_review"
        and finding.start_date == date(2026, 4, 30)
        for finding in report.recurring_findings
    )

    assert len(report.one_time_findings) == 1
    credit_review = report.one_time_findings[0]
    assert credit_review.kind == "credit"
    assert credit_review.description == "Service credit"
    assert credit_review.field == "charge_date"
    assert credit_review.status == "needs_review"
    assert credit_review.actual == date(2026, 4, 30)

    summary = report.exposure_summary
    assert summary.charge_exposure_by_currency == {}
    assert summary.cadence_exposure_by_currency == {}
    assert summary.quantified_finding_count == 0
    assert summary.unresolved_finding_count == 9
    assert summary.skipped_recurring_fields == ()
    assert not summary.is_complete

    assert report.expected_schedule.lines == ()
    assert len(report.expected_schedule.unscheduled_segments) == 2
    assert not any(f.status == "mismatch" for f in report.schedule_findings)


def test_family_validation_marks_skipped_unit_price_check_incomplete():
    doc_ids = ("OF-2025-0003", "AMD-0003-01")
    extractions = {doc_id: _load_fixture_extraction(doc_id) for doc_id in doc_ids}
    pages = {doc_id: _load_pages(doc_id) for doc_id in doc_ids}

    # Replace explicit "USD" quote with bare "$" (present on page 1) so
    # currency is not explicitly established while evidence check still passes.
    order = extractions["OF-2025-0003"]
    extractions["OF-2025-0003"] = order.model_copy(
        update={
            "currency": order.currency.model_copy(update={"quote": "$"}),
        }
    )

    report = validate_family_extractions(
        family_id="F003",
        document_ids=doc_ids,
        extractions_by_doc=extractions,
        pages_by_doc=pages,
        configured_recurring_rows=_load_csv("billing_setup.csv"),
        configured_one_time_rows=_load_csv("billing_one_time_items.csv"),
    )

    assert "unit_price" not in report.checked_recurring_fields
    assert report.skipped_recurring_fields == ("unit_price",)
    assert report.exposure_summary.skipped_recurring_fields == ("unit_price",)
    assert not report.exposure_summary.is_complete


def test_spanish_relative_start_order_form_reconstructs_with_sources():
    extracted = _load_fixture_extraction("OF-2025-0005")
    pages = _load_pages("OF-2025-0005")

    from contract_billing.check_evidence import check_document_evidence

    checks = check_document_evidence(extracted, pages)
    assert checks and all(check["quote_found"] for check in checks)

    record = extraction_to_record(
        extracted,
        document_id="OF-2025-0005",
        family_id="F005",
    )
    context = extract_billing_context(record)
    assert context.billing_frequency.status == "explicit"
    assert context.billing_frequency.value == "quarterly"
    assert context.currency.status == "explicit"
    assert context.currency.value == "EUR"

    terms = reconstruct_family([record])
    assert len(terms) == 1
    term = terms[0]
    assert term.start_date == date(2025, 7, 15)
    assert term.end_date == date(2027, 7, 14)
    assert term.discount_percent.value == Decimal("25")
    assert term.discount_end_date.status == "derived"
    assert term.discount_end_date.value == date(2026, 7, 14)

    freq = frequency_for_term(term, [record])
    assert freq.status == "explicit"
    assert freq.value == "quarterly"

    rows = reconstructed_terms_to_rows(terms)
    assert rows[0]["discount_end_date"] == "2026-07-14"

    schedule_result = build_expected_schedule(terms, [record])
    assert schedule_result.is_complete
    assert len(schedule_result.lines) == 8
    assert [ln.amount for ln in schedule_result.lines] == [
        Decimal("8977.50"),
        Decimal("8977.50"),
        Decimal("9022.55"),
        Decimal("8932.45"),
        Decimal("11970.00"),
        Decimal("11970.00"),
        Decimal("12030.06"),
        Decimal("11909.94"),
    ]
    assert sum(ln.amount for ln in schedule_result.lines) == Decimal("83790.00")
