"""Tests for expected and configured billing schedule generation and reconciliation."""

import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from contract_billing.billing.schedule import TermWindow
from contract_billing.billing.schedule_adapter import (
    build_configured_schedule,
    build_expected_schedule,
    compare_recurring_schedules,
)
from contract_billing.discount_dates import EvidenceSource, SourcedDate
from contract_billing.reconstruction import (
    ReconstructedTerm,
    SourcedValue,
    reconstruct_family,
)
from contract_billing.schemas import BillingFrequency, ScheduleLine

from conftest import answer_key_family

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _load_csv(name: str) -> list[dict]:
    with (DATA_DIR / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _sourced(val, doc="OF-1", quote="q", page=1):
    return SourcedValue(
        value=val,
        status="explicit",
        source_document=doc,
        quote=quote,
        page=page,
    )


def _order_record(
    doc_id="OF-1",
    family_id="F1",
    start="2026-01-01",
    end="2026-12-31",
    freq="monthly",
    freq_quote="Monthly",
    currency="USD",
    currency_quote="USD",
):
    return {
        "doc_id": doc_id,
        "family_id": family_id,
        "fields": {
            "document_type": "order_form",
            "customer_name": "Acme Corp",
            "document_number": doc_id,
            "effective_date": start,
            "service_start_date": start,
            "term_end_date": end,
            "billing_frequency": freq,
            "currency": currency,
            "line_items": [{"sku": "SKU-1", "description": "Core Seat"}],
            "one_time_charges": [],
        },
        "evidence": [
            {"field": "billing_frequency", "text": freq_quote, "page": 1},
            {"field": "currency", "text": currency_quote, "page": 1},
        ],
    }


def _setup_row(**overrides) -> dict:
    row = {
        "setup_id": "S0001",
        "family_id": "F1",
        "customer_name": "Acme Corp",
        "sku": "SKU-1",
        "quantity": "10",
        "unit_price": "100.00",
        "discount_percent": "0",
        "discount_end_date": "",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "billing_frequency": "monthly",
        "currency": "USD",
    }
    row.update(overrides)
    return row


def test_configured_schedule_matches_expected_schedule_csv_across_all_clean_families():
    setup_rows = _load_csv("billing_setup.csv")
    one_time_rows = _load_csv("billing_one_time_items.csv")
    expected_schedule = _load_csv("expected_schedule.csv")
    planted_errors = _load_csv("planted_errors.csv")

    error_families = {r["family_id"] for r in planted_errors}
    all_families = sorted({r["family_id"] for r in setup_rows})
    clean_families = [fid for fid in all_families if fid not in error_families]
    assert len(clean_families) == 22

    setup_by_fam = defaultdict(list)
    for r in setup_rows:
        setup_by_fam[r["family_id"]].append(r)

    ot_by_fam = defaultdict(list)
    for r in one_time_rows:
        ot_by_fam[r["family_id"]].append(r)

    sched_by_fam = defaultdict(list)
    for r in expected_schedule:
        sched_by_fam[r["family_id"]].append(r)

    for fid in clean_families:
        docs = answer_key_family(fid)
        order = next(d for d in docs if d["fields"]["document_type"] == "order_form")
        trm = next((d for d in docs if d["fields"]["document_type"] == "termination"), None)
        rnw = next((d for d in docs if d["fields"]["document_type"] == "renewal"), None)

        w1_end = (
            date.fromisoformat(trm["fields"]["termination_date"])
            if trm
            else date.fromisoformat(order["fields"]["term_end_date"])
        )
        ref_windows = [
            TermWindow(
                family_id=fid,
                term_document=order["doc_id"],
                start=date.fromisoformat(order["fields"]["service_start_date"]),
                end=w1_end,
                billing_frequency=BillingFrequency(order["fields"]["billing_frequency"]),
                currency=order["fields"]["currency"],
            )
        ]
        if rnw:
            ref_windows.append(
                TermWindow(
                    family_id=fid,
                    term_document=rnw["doc_id"],
                    start=date.fromisoformat(rnw["fields"]["service_start_date"]),
                    end=date.fromisoformat(rnw["fields"]["term_end_date"]),
                    billing_frequency=BillingFrequency(rnw["fields"]["billing_frequency"]),
                    currency=rnw["fields"]["currency"],
                )
            )

        simulated = build_configured_schedule(
            setup_by_fam[fid],
            one_time_rows=ot_by_fam[fid],
            reference_windows=ref_windows,
            include_one_time=True,
        )
        sim_tuples = sorted(
            (
                ln.period_start.isoformat(),
                ln.period_end.isoformat(),
                ln.charge_type,
                ln.sku or "",
                f"{ln.amount:.2f}",
                ln.currency,
            )
            for ln in simulated
        )
        exp_tuples = sorted(
            (
                r["period_start"],
                r["period_end"],
                r["charge_type"],
                r["sku"],
                r["amount"],
                r["currency"],
            )
            for r in sched_by_fam[fid]
        )
        assert sim_tuples == exp_tuples, f"Mismatch on clean family {fid}"


def test_positive_discount_with_unknown_end_date_blocks_schedule_without_silent_zero():
    term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 3, 31),
        quantity=_sourced(10),
        unit_price=_sourced(Decimal("100.00")),
        discount_percent=_sourced(Decimal("20")),
        discount_end_date=SourcedDate(value=None, status="unknown"),
    )
    record = _order_record(end="2026-03-31", freq="quarterly", freq_quote="Quarterly")

    expected = build_expected_schedule([term], [record])
    configured = build_configured_schedule(
        [
            _setup_row(
                end_date="2026-03-31",
                billing_frequency="quarterly",
                discount_percent="20",
                discount_end_date="2026-03-31",
            )
        ],
        reference_windows=expected.windows,
    )
    findings = compare_recurring_schedules(expected, configured)

    assert expected.lines == ()
    assert len(expected.unscheduled_segments) == 1
    assert "discount_end_date" in expected.unscheduled_segments[0].reason
    assert not expected.is_complete
    assert len(findings) == 1
    assert findings[0].status == "needs_review"


def test_unknown_year_one_discount_still_schedules_and_reconciles_renewal():
    y1_term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 8, 31),
        quantity=_sourced(1, doc="OF-1"),
        unit_price=_sourced(Decimal("4200.00"), doc="OF-1"),
        discount_percent=SourcedValue(value=None, status="unknown"),
        discount_end_date=SourcedDate(value=None, status="unknown"),
    )
    y2_term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 8, 31),
        quantity=_sourced(1, doc="RNW-1"),
        unit_price=_sourced(Decimal("4410.00"), doc="RNW-1"),
        discount_percent=_sourced(Decimal("0"), doc="RNW-1"),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    of_rec = _order_record(
        doc_id="OF-1",
        start="2025-09-01",
        end="2026-08-31",
        freq="quarterly",
        freq_quote="Quarterly",
    )
    rnw_rec = {
        "doc_id": "RNW-1",
        "family_id": "F1",
        "fields": {
            "document_type": "renewal",
            "customer_name": "Acme Corp",
            "document_number": "RNW-1",
            "references_document": "OF-1",
            "effective_date": "2026-09-01",
            "service_start_date": "2026-09-01",
            "term_end_date": "2027-08-31",
            "billing_frequency": "annual",
            "currency": "USD",
            "line_items": [{"sku": "SKU-1", "description": "Core Seat"}],
            "one_time_charges": [],
        },
        "evidence": [
            {"field": "billing_frequency", "text": "Annually", "page": 1},
            {"field": "currency", "text": "USD", "page": 1},
        ],
    }

    expected = build_expected_schedule([y1_term, y2_term], [of_rec, rnw_rec])
    configured = build_configured_schedule(
        [
            _setup_row(
                setup_id="S1",
                quantity="1",
                unit_price="4200.00",
                start_date="2025-09-01",
                end_date="2026-08-31",
                billing_frequency="quarterly",
            ),
            _setup_row(
                setup_id="S2",
                quantity="1",
                unit_price="4851.00",
                start_date="2026-09-01",
                end_date="2027-08-31",
                billing_frequency="annual",
            ),
        ],
        reference_windows=expected.windows,
    )
    findings = compare_recurring_schedules(expected, configured)

    assert len(expected.lines) == 1
    assert expected.lines[0].amount == Decimal("52920.00")
    assert len(expected.unscheduled_segments) == 4

    mismatches = [f for f in findings if f.status == "mismatch"]
    reviews = [f for f in findings if f.status == "needs_review"]
    assert len(mismatches) == 1
    assert mismatches[0].period_start == date(2026, 9, 1)
    assert mismatches[0].expected_amount == Decimal("52920.00")
    assert mismatches[0].actual_amount == Decimal("58212.00")
    assert mismatches[0].variance == Decimal("5292.00")
    assert len(reviews) == 4


def test_row_level_frequency_mismatch_flags_misaligned_schedule_periods():
    term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        quantity=_sourced(1),
        unit_price=_sourced(Decimal("1000.00")),
        discount_percent=_sourced(Decimal("0")),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    expected = build_expected_schedule([term], [_order_record()])
    configured = build_configured_schedule(
        [_setup_row(quantity="1", unit_price="1000.00", billing_frequency="annual")],
        reference_windows=expected.windows,
    )
    findings = compare_recurring_schedules(expected, configured)

    assert len(expected.lines) == 12
    assert len(configured) == 1
    assert all(f.status == "mismatch" for f in findings)
    assert len(findings) == 13  # 12 missing monthly periods + 1 misaligned annual period


def test_post_termination_configured_schedule_periods_are_flagged():
    docs = [
        d
        for d in answer_key_family("F010")
        if d["fields"]["document_type"] in ("order_form", "termination")
    ]
    terms = reconstruct_family(docs)
    expected = build_expected_schedule(terms, docs)

    trm = next(d for d in docs if d["fields"]["document_type"] == "termination")
    term_cutoff = date.fromisoformat(trm["fields"]["termination_date"])
    assert all(ln.period_end <= term_cutoff for ln in expected.lines)

    order = next(d for d in docs if d["fields"]["document_type"] == "order_form")
    orig_end = order["fields"]["term_end_date"]
    sku = terms[0].sku
    configured = build_configured_schedule(
        [
            _setup_row(
                family_id="F010",
                sku=sku,
                quantity=str(terms[0].quantity.value),
                unit_price=str(terms[0].unit_price.value),
                start_date=order["fields"]["service_start_date"],
                end_date=orig_end,
                billing_frequency=order["fields"]["billing_frequency"],
                currency=order["fields"]["currency"],
            )
        ],
        reference_windows=expected.windows,
    )
    findings = compare_recurring_schedules(expected, configured)

    post_term_mismatches = [
        f for f in findings
        if f.sku == sku and f.status == "mismatch" and f.period_end > term_cutoff
    ]
    assert post_term_mismatches


def test_amendment_with_unverified_frequency_quote_blocks_only_affected_periods():
    term_pre = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2025, 7, 15),
        end_date=date(2025, 11, 30),
        quantity=_sourced(1),
        unit_price=_sourced(Decimal("1000.00")),
        discount_percent=_sourced(Decimal("0")),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    term_post = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2025, 12, 1),
        end_date=date(2026, 7, 14),
        quantity=_sourced(2, doc="AMD-1"),
        unit_price=_sourced(Decimal("1000.00"), doc="AMD-1"),
        discount_percent=SourcedValue(
            value=Decimal("0"), status="inherited", source_document="OF-1", quote="None", page=1
        ),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    of_rec = _order_record(
        start="2025-07-15",
        end="2026-07-14",
        freq="quarterly",
        freq_quote="Quarterly",
    )
    amd_rec = {
        "doc_id": "AMD-1",
        "family_id": "F1",
        "fields": {
            "document_type": "amendment",
            "customer_name": "Acme Corp",
            "document_number": "AMD-1",
            "references_document": "OF-1",
            "effective_date": "2025-12-01",
            "billing_frequency": "monthly",  # unverified hallucination
            "currency": "USD",
            "line_items": [],
            "one_time_charges": [],
        },
        "evidence": [
            {"field": "billing_frequency", "text": "per unit / month", "page": 1},
            {"field": "currency", "text": "USD", "page": 1},
        ],
    }

    expected = build_expected_schedule([term_pre, term_post], [of_rec, amd_rec])

    # Q1 (Jul 15 - Oct 14) is unaffected and scheduled; Q2-Q4 are held as unscheduled.
    assert len(expected.lines) == 1
    assert (expected.lines[0].period_start, expected.lines[0].period_end) == (
        date(2025, 7, 15),
        date(2025, 10, 14),
    )
    assert expected.lines[0].amount == Decimal("3000.00")
    assert len(expected.unscheduled_segments) == 3


def test_month_end_clamping_preserved_for_jan_31_start():
    term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 31),
        end_date=date(2026, 4, 29),
        quantity=_sourced(1),
        unit_price=_sourced(Decimal("300.00")),
        discount_percent=_sourced(Decimal("20")),
        discount_end_date=SourcedDate(
            value=date(2026, 4, 29),
            status="derived",
            sources=(EvidenceSource("OF-1", "term_end_date", "2026-04-29", 1),),
        ),
    )
    rec = _order_record(start="2026-01-31", end="2026-04-29")
    expected = build_expected_schedule([term], [rec])

    periods = [(ln.period_start, ln.period_end) for ln in expected.lines]
    assert periods == [
        (date(2026, 1, 31), date(2026, 2, 27)),
        (date(2026, 2, 28), date(2026, 3, 30)),
        (date(2026, 3, 31), date(2026, 4, 29)),
    ]


def test_duplicate_configured_lines_same_currency_emits_summed_mismatch():
    term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        quantity=_sourced(1),
        unit_price=_sourced(Decimal("1000.00")),
        discount_percent=_sourced(Decimal("0")),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    expected = build_expected_schedule([term], [_order_record(end="2026-01-31")])

    dup_cfg = [
        ScheduleLine(
            family_id="F1",
            term_document="S1",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("1000.00"),
            currency="USD",
        ),
        ScheduleLine(
            family_id="F1",
            term_document="S2",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("500.00"),
            currency="USD",
        ),
        # Duplicate outside contracted dates (Feb 2026)
        ScheduleLine(
            family_id="F1",
            term_document="S1",
            period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("400.00"),
            currency="USD",
        ),
        ScheduleLine(
            family_id="F1",
            term_document="S2",
            period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("300.00"),
            currency="USD",
        ),
    ]

    findings = compare_recurring_schedules(expected, dup_cfg)
    assert len(findings) == 2

    jan, feb = findings
    assert jan.status == "mismatch"
    assert jan.expected_amount == Decimal("1000.00")
    assert jan.actual_amount == Decimal("1500.00")
    assert jan.variance == Decimal("500.00")
    assert jan.currency == "USD"
    assert jan.reason == "Duplicate configured billing lines (2 lines) for the same period"

    assert feb.status == "mismatch"
    assert feb.expected_amount == Decimal("0.00")
    assert feb.actual_amount == Decimal("700.00")
    assert feb.variance == Decimal("700.00")
    assert feb.currency == "USD"
    assert feb.reason == "Duplicate configured billing lines (2 lines) for the same period"


def test_duplicate_configured_lines_mixed_currency_emits_needs_review():
    term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        quantity=_sourced(1),
        unit_price=_sourced(Decimal("1000.00")),
        discount_percent=_sourced(Decimal("0")),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    expected = build_expected_schedule([term], [_order_record(end="2026-01-31")])

    mixed_cfg = [
        ScheduleLine(
            family_id="F1",
            term_document="S1",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("600.00"),
            currency="USD",
        ),
        ScheduleLine(
            family_id="F1",
            term_document="S2",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            charge_type="recurring",
            sku="SKU-1",
            description="Core Seat",
            amount=Decimal("400.00"),
            currency="EUR",
        ),
    ]

    findings = compare_recurring_schedules(expected, mixed_cfg)
    assert len(findings) == 1
    assert findings[0].status == "needs_review"
    assert findings[0].actual_amount is None
    assert findings[0].variance is None
    assert findings[0].currency is None
    assert findings[0].reason == "Duplicate configured billing lines (2 lines) for the same period"


def test_amendment_frequency_conflict_checked_on_renewal_windows_but_pre_renewal_ignored():
    y1_term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        quantity=_sourced(1, doc="OF-1"),
        unit_price=_sourced(Decimal("1000.00"), doc="OF-1"),
        discount_percent=_sourced(Decimal("0"), doc="OF-1"),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    y2_term = ReconstructedTerm(
        family_id="F1",
        sku="SKU-1",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        quantity=_sourced(1, doc="RNW-1"),
        unit_price=_sourced(Decimal("1000.00"), doc="RNW-1"),
        discount_percent=_sourced(Decimal("0"), doc="RNW-1"),
        discount_end_date=SourcedDate(value=None, status="not_applicable"),
    )
    of_rec = _order_record(
        doc_id="OF-1",
        start="2025-01-01",
        end="2025-12-31",
        freq="quarterly",
        freq_quote="Quarterly",
    )
    rnw_rec = {
        "doc_id": "RNW-1",
        "family_id": "F1",
        "fields": {
            "document_type": "renewal",
            "customer_name": "Acme Corp",
            "document_number": "RNW-1",
            "references_document": "OF-1",
            "effective_date": "2026-01-01",
            "service_start_date": "2026-01-01",
            "term_end_date": "2026-12-31",
            "billing_frequency": "quarterly",
            "currency": "USD",
            "line_items": [{"sku": "SKU-1", "description": "Core Seat"}],
            "one_time_charges": [],
        },
        "evidence": [
            {"field": "billing_frequency", "text": "Quarterly", "page": 1},
            {"field": "currency", "text": "USD", "page": 1},
        ],
    }
    amd_pre_rnw = {
        "doc_id": "AMD-1",
        "family_id": "F1",
        "fields": {
            "document_type": "amendment",
            "customer_name": "Acme Corp",
            "document_number": "AMD-1",
            "references_document": "OF-1",
            "effective_date": "2025-08-01",
            "billing_frequency": "monthly",
            "currency": "USD",
            "line_items": [],
            "one_time_charges": [],
        },
        "evidence": [
            {"field": "billing_frequency", "text": "per unit / month", "page": 1},
            {"field": "currency", "text": "USD", "page": 1},
        ],
    }

    # Case 1: Pre-renewal amendment blocks OF-1 Q3-Q4, while RNW-1 starts clean (all 4 quarters scheduled).
    res_pre_only = build_expected_schedule(
        [y1_term, y2_term], [of_rec, rnw_rec, amd_pre_rnw]
    )
    rnw_lines_pre = [ln for ln in res_pre_only.lines if ln.term_document == "RNW-1"]
    assert len(rnw_lines_pre) == 4
    assert not [u for u in res_pre_only.unscheduled_segments if u.term_document == "RNW-1"]

    # Case 2: Amendment during renewal window (2026-05-15) blocks RNW-1 Q2-Q4 while keeping RNW-1 Q1 scheduled.
    amd_in_rnw = {
        **amd_pre_rnw,
        "doc_id": "AMD-2",
        "fields": {
            **amd_pre_rnw["fields"],
            "document_number": "AMD-2",
            "effective_date": "2026-05-15",
        },
    }
    res_with_rnw_amd = build_expected_schedule(
        [y1_term, y2_term], [of_rec, rnw_rec, amd_pre_rnw, amd_in_rnw]
    )
    rnw_lines = [ln for ln in res_with_rnw_amd.lines if ln.term_document == "RNW-1"]
    rnw_unsched = [
        u for u in res_with_rnw_amd.unscheduled_segments if u.term_document == "RNW-1"
    ]
    assert len(rnw_lines) == 1
    assert (rnw_lines[0].period_start, rnw_lines[0].period_end) == (
        date(2026, 1, 1),
        date(2026, 3, 31),
    )
    assert len(rnw_unsched) == 3
    assert all("billing_frequency" in u.reason for u in rnw_unsched)
