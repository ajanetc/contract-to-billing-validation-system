"""Validate a complete contract family from extracted documents against billing setup."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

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
from .term_context import BillingContext, extract_billing_context
from .term_frequency import frequency_for_term

ALL_RECURRING_FIELDS = (
    "quantity",
    "unit_price",
    "currency",
    "billing_frequency",
    "discount_percent",
    "discount_end_date",
)

FamilyValidationStatus = Literal[
    "evaluated",
    "blocked_evidence",
    "missing_setup",
    "customer_mismatch",
]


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
    status: FamilyValidationStatus = "evaluated"
    status_reason: str = ""


def _empty_exposure_summary() -> FamilyExposureSummary:
    return FamilyExposureSummary(
        charge_exposure_by_currency={},
        net_charge_variance_by_currency={},
        cadence_exposure_by_currency={},
        net_cadence_variance_by_currency={},
        quantified_finding_count=0,
        unresolved_finding_count=0,
        skipped_recurring_fields=(),
    )


def _empty_expected_schedule() -> ExpectedScheduleResult:
    return ExpectedScheduleResult(
        windows=(),
        lines=(),
        unscheduled_segments=(),
        unscheduled_one_time_count=0,
    )


def _order_form_customer(extractions: list[ExtractedDocument]) -> str:
    orders = [
        doc for doc in extractions
        if doc.document_type.value == DocumentType.ORDER_FORM
    ]
    if len(orders) != 1:
        raise ValueError("Exactly one extracted order form is required")
    return orders[0].customer_name.value


def _checked_recurring_fields(
    contexts: list[BillingContext],
    setup_rows: list[dict],
) -> tuple[str, ...]:
    currencies = {
        context.currency.value
        for context in contexts
        if context.currency.status == "explicit"
    }
    all_explicit = bool(contexts) and all(
        context.currency.status == "explicit" for context in contexts
    )

    fields = [
        "quantity",
        "currency",
        "billing_frequency",
        "discount_percent",
        "discount_end_date",
    ]
    if (
        all_explicit
        and len(currencies) == 1
        and all(
            (
                row.get("currency").strip().upper()
                if isinstance(row.get("currency"), str)
                else row.get("currency")
            )
            == next(iter(currencies))
            for row in setup_rows
        )
    ):
        fields.insert(1, "unit_price")
    return tuple(fields)


def _currency_for_term(
    term: ReconstructedTerm,
    records: list[dict],
    contexts_by_doc: dict[str, BillingContext],
) -> str | None:
    terminations = [
        doc
        for doc in records
        if doc.get("fields", {}).get("document_type") == "termination"
    ]
    term_cutoff: date | None = None
    if len(terminations) == 1:
        raw_td = terminations[0].get("fields", {}).get("termination_date")
        if isinstance(raw_td, str) and raw_td.strip():
            term_cutoff = date.fromisoformat(raw_td.strip())

    windows: list[tuple[date, date, dict]] = []
    for doc in records:
        dtype = doc.get("fields", {}).get("document_type")
        if dtype not in ("order_form", "renewal"):
            continue
        raw_s = doc.get("fields", {}).get("service_start_date")
        raw_e = doc.get("fields", {}).get("term_end_date")
        if not isinstance(raw_s, str) or not isinstance(raw_e, str):
            return None
        w_s = date.fromisoformat(raw_s.strip())
        w_e = date.fromisoformat(raw_e.strip())
        if term_cutoff is not None:
            if w_s > term_cutoff:
                continue
            w_e = min(w_e, term_cutoff)
        windows.append((w_s, w_e, doc))

    matching = [
        (w_s, w_e, doc)
        for w_s, w_e, doc in windows
        if w_s <= term.start_date and term.end_date <= w_e
    ]
    if len(matching) != 1:
        return None

    w_start, _, win_doc = matching[0]
    win_type = win_doc["fields"]["document_type"]
    win_ctx = contexts_by_doc[win_doc["doc_id"]]
    if win_ctx.currency.status != "explicit" or win_ctx.currency.value is None:
        return None

    for doc in records:
        if doc.get("fields", {}).get("document_type") != "amendment":
            continue
        raw_eff = doc.get("fields", {}).get("effective_date")
        if not isinstance(raw_eff, str) or not raw_eff.strip():
            return None
        eff = date.fromisoformat(raw_eff.strip())
        relevant = win_type == "order_form" or eff >= w_start
        if relevant and eff <= term.end_date:
            amd_ctx = contexts_by_doc[doc["doc_id"]]
            if (
                amd_ctx.currency.status != "explicit"
                or amd_ctx.currency.value != win_ctx.currency.value
            ):
                return None

    return win_ctx.currency.value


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

    for document_id in document_ids:
        if document_id not in extractions_by_doc:
            raise ValueError(f"Missing extracted document for {document_id}")
        if document_id not in pages_by_doc:
            raise ValueError(f"Missing PDF pages for {document_id}")

    extractions = [extractions_by_doc[doc_id] for doc_id in document_ids]
    customer = _order_form_customer(extractions)

    evidence_checks: dict[str, list[dict]] = {}
    failed_evidence_docs: list[str] = []
    for document_id in document_ids:
        extracted = extractions_by_doc[document_id]
        pages = pages_by_doc[document_id]
        checks = check_document_evidence(extracted, pages)
        evidence_checks[document_id] = checks
        if require_verified_evidence:
            missing = [check for check in checks if not check["quote_found"]]
            if not checks or missing:
                failed_evidence_docs.append(
                    f"Evidence check failed for {document_id}: "
                    f"{len(missing)} quote(s) not found on stated page"
                )

    if require_verified_evidence and failed_evidence_docs:
        return FamilyValidationReport(
            family_id=family_id,
            document_ids=tuple(document_ids),
            evidence_checks=evidence_checks,
            terms=[],
            recurring_rows=[],
            checked_recurring_fields=(),
            skipped_recurring_fields=(),
            recurring_findings=[],
            one_time_findings=[],
            recurring_exposures=(),
            one_time_exposures=(),
            exposure_summary=_empty_exposure_summary(),
            expected_schedule=_empty_expected_schedule(),
            configured_recurring_schedule=(),
            schedule_findings=(),
            status="blocked_evidence",
            status_reason="; ".join(failed_evidence_docs),
        )

    family_setup_rows = [
        row for row in configured_recurring_rows
        if row.get("family_id") == family_id
    ]
    family_one_time_rows = [
        row for row in configured_one_time_rows
        if row.get("family_id") == family_id
    ]

    records: list[dict] = []
    contexts: list[BillingContext] = []
    contexts_by_doc: dict[str, BillingContext] = {}
    extracted_one_time: list[dict] = []

    for document_id, extracted in zip(document_ids, extractions):
        record = extraction_to_record(
            extracted,
            document_id=document_id,
            family_id=family_id,
        )
        context = extract_billing_context(record)

        records.append(record)
        contexts.append(context)
        contexts_by_doc[document_id] = context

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

    terms = reconstruct_family(records)

    mismatched_customers = sorted(
        {
            str(row.get("customer_name"))
            for row in family_setup_rows
            if row.get("customer_name") != customer
        }
    )
    if mismatched_customers:
        return FamilyValidationReport(
            family_id=family_id,
            document_ids=tuple(document_ids),
            evidence_checks=evidence_checks,
            terms=terms,
            recurring_rows=[],
            checked_recurring_fields=(),
            skipped_recurring_fields=(),
            recurring_findings=[],
            one_time_findings=[],
            recurring_exposures=(),
            one_time_exposures=(),
            exposure_summary=_empty_exposure_summary(),
            expected_schedule=_empty_expected_schedule(),
            configured_recurring_schedule=(),
            schedule_findings=(),
            status="customer_mismatch",
            status_reason=(
                f"Billing setup customer {mismatched_customers[0]!r} does not "
                f"match order form customer {customer!r}"
            ),
        )

    expected_rows = reconstructed_terms_to_rows(terms)

    for term, row in zip(terms, expected_rows):
        freq = frequency_for_term(term, records)
        row["billing_frequency"] = (
            freq.value if freq.status in ("explicit", "inherited") else None
        )
        row["currency"] = _currency_for_term(term, records, contexts_by_doc)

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

    expected_schedule = build_expected_schedule(
        terms,
        records,
        customer_name=customer,
    )

    recurring_exposures = estimate_recurring_exposures(
        recurring_findings,
        expected_rows,
        family_setup_rows,
        default_currency=default_currency,
        reference_windows=expected_schedule.windows,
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

    configured_recurring_schedule = build_configured_schedule(
        family_setup_rows,
        reference_windows=expected_schedule.windows,
        include_one_time=False,
    )
    schedule_findings = compare_recurring_schedules(
        expected_schedule,
        configured_recurring_schedule,
    )

    if not family_setup_rows:
        report_status: FamilyValidationStatus = "missing_setup"
        report_reason = f"No billing setup rows found for {family_id}"
    else:
        report_status = "evaluated"
        report_reason = ""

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
        status=report_status,
        status_reason=report_reason,
    )
