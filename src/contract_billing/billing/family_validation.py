"""Validate a complete contract family from extracted documents against billing setup."""

from dataclasses import dataclass

from ..check_evidence import check_document_evidence
from ..extraction_records import extraction_to_record
from ..reconstruction import ReconstructedTerm, reconstruct_family
from ..schemas import DocumentType, ExtractedDocument, ScheduleLine
from .comparison import ComparisonResult, compare_billing_setup
from .exposure import (
    FamilyExposureSummary,
    FindingExposure,
    estimate_one_time_exposures,
    estimate_recurring_exposures,
    summarize_family_exposure,
)
from .one_time_comparison import (
    OneTimeFinding,
    compare_extracted_one_time_items,
)
from .reconstruction_adapter import reconstructed_terms_to_rows
from .schedule_adapter import (
    ExpectedScheduleResult,
    ScheduleFinding,
    build_configured_schedule,
    build_expected_schedule,
    compare_recurring_schedules,
)
from .term_context import extract_billing_context
from .term_frequency import frequency_for_term

ALL_RECURRING_FIELDS = (
    "quantity",
    "unit_price",
    "billing_frequency",
    "discount_percent",
    "discount_end_date",
)


@dataclass(frozen=True)
class FamilyValidationReport:
    family_id: str
    document_ids: tuple[str, ...]
    evidence_checks: dict[str, list[dict]]
    terms: list[ReconstructedTerm]
    recurring_rows: list[dict]
    checked_recurring_fields: tuple[str, ...]
    skipped_recurring_fields: tuple[str, ...]
    recurring_findings: list[ComparisonResult]
    one_time_findings: list[OneTimeFinding]
    recurring_exposures: tuple[FindingExposure, ...]
    one_time_exposures: tuple[FindingExposure, ...]
    exposure_summary: FamilyExposureSummary
    expected_schedule: ExpectedScheduleResult
    configured_recurring_schedule: tuple[ScheduleLine, ...]
    schedule_findings: tuple[ScheduleFinding, ...]


def _order_form_customer(extractions: list[ExtractedDocument]) -> str:
    orders = [
        doc for doc in extractions
        if doc.document_type.value == DocumentType.ORDER_FORM
    ]
    if len(orders) != 1:
        raise ValueError("Exactly one extracted order form is required")
    return orders[0].customer_name.value


def _checked_recurring_fields(
    contexts: list,
    setup_rows: list[dict],
) -> tuple[str, ...]:
    currencies = {
        context.currency.value
        for context in contexts
        if context.currency.status == "explicit"
    }
    all_explicit = all(
        context.currency.status == "explicit" for context in contexts
    )

    fields = [
        "quantity",
        "billing_frequency",
        "discount_percent",
        "discount_end_date",
    ]
    if (
        all_explicit
        and len(currencies) == 1
        and all(row.get("currency") == next(iter(currencies)) for row in setup_rows)
    ):
        fields.insert(1, "unit_price")
    return tuple(fields)


def validate_family_extractions(
    family_id: str,
    document_ids: list[str] | tuple[str, ...],
    extractions_by_doc: dict[str, ExtractedDocument],
    pages_by_doc: dict[str, list[dict]],
    configured_recurring_rows: list[dict],
    configured_one_time_rows: list[dict] = (),
    require_verified_evidence: bool = True,
) -> FamilyValidationReport:
    """Reconstruct terms from extracted documents and compare against setup."""
    if not document_ids:
        raise ValueError("At least one document ID is required")

    if len(document_ids) != len(set(document_ids)):
        raise ValueError("Duplicate document IDs")

    family_setup_rows = [
        row for row in configured_recurring_rows
        if row.get("family_id") == family_id
    ]
    if not family_setup_rows:
        raise ValueError(f"No billing setup rows found for {family_id}")

    family_one_time_rows = [
        row for row in configured_one_time_rows
        if row.get("family_id") == family_id
    ]

    evidence_checks: dict[str, list[dict]] = {}
    records: list[dict] = []
    extractions: list[ExtractedDocument] = []
    contexts = []
    extracted_one_time: list[dict] = []

    for document_id in document_ids:
        if document_id not in extractions_by_doc:
            raise ValueError(f"Missing extracted document for {document_id}")
        if document_id not in pages_by_doc:
            raise ValueError(f"Missing PDF pages for {document_id}")

        extracted = extractions_by_doc[document_id]
        pages = pages_by_doc[document_id]

        checks = check_document_evidence(extracted, pages)
        evidence_checks[document_id] = checks

        if require_verified_evidence:
            missing = [check for check in checks if not check["quote_found"]]
            if not checks or missing:
                raise ValueError(
                    f"Evidence check failed for {document_id}: "
                    f"{len(missing)} quote(s) not found on stated page"
                )

        record = extraction_to_record(
            extracted,
            document_id=document_id,
            family_id=family_id,
        )
        context = extract_billing_context(record)

        records.append(record)
        extractions.append(extracted)
        contexts.append(context)

        doc_currency = (
            context.currency.value
            if context.currency.status == "explicit"
            else None
        )
        for charge in extracted.one_time_charges:
            extracted_one_time.append(
                {
                    "family_id": family_id,
                    "kind": charge.kind.value,
                    "description": charge.description.value,
                    "amount": charge.amount.value,
                    "currency": doc_currency,
                }
            )

    customer = _order_form_customer(extractions)
    if any(row.get("customer_name") != customer for row in family_setup_rows):
        raise ValueError("Billing setup customer does not match the order form")

    terms = reconstruct_family(records)
    expected_rows = reconstructed_terms_to_rows(terms)

    for term, row in zip(terms, expected_rows):
        freq = frequency_for_term(term, records)
        row["billing_frequency"] = (
            freq.value if freq.status == "explicit" else None
        )

    checked_fields = _checked_recurring_fields(contexts, family_setup_rows)
    skipped_fields = tuple(
        field for field in ALL_RECURRING_FIELDS if field not in checked_fields
    )
    recurring_findings = compare_billing_setup(
        expected_rows,
        family_setup_rows,
        fields=checked_fields,
    )
    one_time_findings = compare_extracted_one_time_items(
        extracted_one_time,
        family_one_time_rows,
    )

    explicit_currencies = {
        context.currency.value
        for context in contexts
        if context.currency.status == "explicit"
    }
    default_currency = (
        next(iter(explicit_currencies))
        if len(explicit_currencies) == 1
        and all(c.currency.status == "explicit" for c in contexts)
        else None
    )

    recurring_exposures = estimate_recurring_exposures(
        recurring_findings,
        expected_rows,
        family_setup_rows,
        default_currency=default_currency,
    )
    one_time_exposures = estimate_one_time_exposures(
        one_time_findings,
        extracted_one_time,
        family_one_time_rows,
    )
    exposure_summary = summarize_family_exposure(
        recurring_findings,
        recurring_exposures,
        one_time_findings,
        one_time_exposures,
        skipped_recurring_fields=skipped_fields,
    )

    expected_schedule = build_expected_schedule(
        terms,
        records,
        customer_name=customer,
    )
    configured_recurring_schedule = build_configured_schedule(
        family_setup_rows,
        reference_windows=expected_schedule.windows,
        include_one_time=False,
    )
    schedule_findings = compare_recurring_schedules(
        expected_schedule,
        configured_recurring_schedule,
    )

    return FamilyValidationReport(
        family_id=family_id,
        document_ids=tuple(document_ids),
        evidence_checks=evidence_checks,
        terms=terms,
        recurring_rows=expected_rows,
        checked_recurring_fields=checked_fields,
        skipped_recurring_fields=skipped_fields,
        recurring_findings=recurring_findings,
        one_time_findings=one_time_findings,
        recurring_exposures=tuple(recurring_exposures),
        one_time_exposures=tuple(one_time_exposures),
        exposure_summary=exposure_summary,
        expected_schedule=expected_schedule,
        configured_recurring_schedule=configured_recurring_schedule,
        schedule_findings=tuple(schedule_findings),
    )
