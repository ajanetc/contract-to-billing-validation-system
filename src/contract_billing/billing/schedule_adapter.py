"""Build expected and configured billing schedules using schedule.py.

Segments with unknown discounts, unknown positive-discount end dates, or
unestablished window currency/frequency are recorded as UnscheduledSegment
entries rather than silently assuming 0% discount or guessing billing cadence.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from ..money import to_money
from ..reconstruction import ReconstructedTerm
from ..schemas import BillingFrequency, EffectiveTerm, ScheduleLine
from .comparison import SUPPORTED_FREQUENCIES
from .schedule import OneTimeEvent, TermWindow, billing_periods, build_schedule
from .term_context import extract_billing_context

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class UnscheduledSegment:
    family_id: str
    term_document: str
    sku: str
    period_start: date
    period_end: date
    reason: str


@dataclass(frozen=True)
class ExpectedScheduleResult:
    windows: tuple[TermWindow, ...]
    lines: tuple[ScheduleLine, ...]
    unscheduled_segments: tuple[UnscheduledSegment, ...]
    unscheduled_one_time_count: int = 0

    @property
    def is_complete(self) -> bool:
        return (
            not self.unscheduled_segments
            and self.unscheduled_one_time_count == 0
        )


@dataclass(frozen=True)
class ScheduleFinding:
    family_id: str
    sku: str
    period_start: date
    period_end: date
    status: Literal["mismatch", "needs_review"]
    expected_amount: Decimal | None
    actual_amount: Decimal | None
    variance: Decimal | None  # actual - expected
    currency: str | None
    reason: str = ""


def _parse_date(raw, label: str) -> date:
    if type(raw) is date:
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Missing or invalid {label}")
    return date.fromisoformat(raw.strip())


def _parse_optional_date(raw, label: str) -> date | None:
    if raw is None or raw == "":
        return None
    return _parse_date(raw, label)


def _segment_block_reason(term: ReconstructedTerm) -> str | None:
    if term.quantity.value is None or term.unit_price.value is None:
        return "quantity or unit_price is unknown"
    if term.discount_percent.status == "unknown" or term.discount_percent.value is None:
        return "discount_percent is unknown"
    if (
        term.discount_percent.value > 0
        and (
            term.discount_end_date.status != "derived"
            or term.discount_end_date.value is None
        )
    ):
        return "discount_end_date is unknown for positive discount"
    return None


def _reconstructed_to_effective_term(
    term: ReconstructedTerm,
    customer_name: str,
    billing_frequency: BillingFrequency,
    currency: str,
) -> EffectiveTerm:
    discount_val = term.discount_percent.value
    assert discount_val is not None
    discount_end = (
        term.discount_end_date.value if discount_val > 0 else None
    )
    return EffectiveTerm(
        family_id=term.family_id,
        customer_name=customer_name,
        sku=term.sku,
        description=term.sku,
        quantity=int(term.quantity.value),  # type: ignore[arg-type]
        unit_price=to_money(term.unit_price.value),  # type: ignore[arg-type]
        discount_percent=Decimal(str(discount_val)),
        discount_end_date=discount_end,
        start_date=term.start_date,
        end_date=term.end_date,
        billing_frequency=billing_frequency,
        currency=currency,
        source_document=term.unit_price.source_document or "reconstructed",
    )


def _sku_descriptions_from_records(records: list[dict]) -> dict[str, str]:
    descriptions: dict[str, str] = {}
    for doc in records:
        for item in doc.get("fields", {}).get("line_items", []):
            sku = item.get("sku")
            desc = item.get("description")
            if isinstance(sku, str) and isinstance(desc, str) and desc.strip():
                descriptions.setdefault(sku, desc.strip())
    return descriptions


def _amendment_frequency_conflict_date(
    amendments: list[dict],
    order_frequency: str,
    window_start: date,
    window_end: date,
    doc_type: str = "order_form",
) -> date | None:
    conflict_dates: list[date] = []
    for amd in amendments:
        fields = amd.get("fields", {})
        has_freq_evidence = any(
            isinstance(entry, dict) and entry.get("field") == "billing_frequency"
            for entry in amd.get("evidence", [])
        )
        if fields.get("billing_frequency") is None and not has_freq_evidence:
            continue
        eff = _parse_date(fields.get("effective_date"), "effective_date")
        if eff > window_end:
            continue
        if doc_type == "renewal" and eff < window_start:
            continue
        amd_context = extract_billing_context(amd)
        if (
            amd_context.billing_frequency.status != "explicit"
            or amd_context.billing_frequency.value != order_frequency
        ):
            conflict_dates.append(max(window_start, eff))
    return min(conflict_dates) if conflict_dates else None


def build_expected_schedule(
    terms: list[ReconstructedTerm],
    records: list[dict],
    customer_name: str | None = None,
) -> ExpectedScheduleResult:
    """Build period-level ExpectedScheduleResult from reconstructed terms and records."""
    if not records:
        raise ValueError("At least one document record is required")

    orders = [
        doc for doc in records
        if doc.get("fields", {}).get("document_type") == "order_form"
    ]
    if len(orders) != 1:
        raise ValueError("Exactly one order_form record is required")

    order = orders[0]
    family_id = order["family_id"]
    resolved_customer = (
        customer_name
        or order.get("fields", {}).get("customer_name")
        or "Unknown"
    )
    descriptions = _sku_descriptions_from_records(records)

    terminations = [
        doc for doc in records
        if doc.get("fields", {}).get("document_type") == "termination"
    ]
    if len(terminations) > 1:
        raise ValueError("Multiple termination records are not supported")
    termination_date = (
        _parse_date(
            terminations[0]["fields"].get("termination_date"),
            "termination_date",
        )
        if terminations
        else None
    )

    amendments = [
        doc for doc in records
        if doc.get("fields", {}).get("document_type") == "amendment"
    ]
    renewals = sorted(
        (
            doc for doc in records
            if doc.get("fields", {}).get("document_type") == "renewal"
        ),
        key=lambda d: d["fields"]["service_start_date"],
    )

    unscheduled_one_time = sum(
        len(doc.get("fields", {}).get("one_time_charges", []))
        for doc in records
    )

    raw_windows: list[tuple[dict, date, date]] = []
    order_start = _parse_date(
        order["fields"].get("service_start_date"), "service_start_date"
    )
    order_end = _parse_date(
        order["fields"].get("term_end_date"), "term_end_date"
    )
    if termination_date is not None:
        order_end = min(order_end, termination_date)
    raw_windows.append((order, order_start, order_end))

    for rnw in renewals:
        rnw_start = _parse_date(
            rnw["fields"].get("service_start_date"), "service_start_date"
        )
        rnw_end = _parse_date(
            rnw["fields"].get("term_end_date"), "term_end_date"
        )
        if termination_date is not None:
            if rnw_start > termination_date:
                continue
            rnw_end = min(rnw_end, termination_date)
        raw_windows.append((rnw, rnw_start, rnw_end))

    windows: list[TermWindow] = []
    lines: list[ScheduleLine] = []
    unscheduled: list[UnscheduledSegment] = []

    for win_doc, w_start, w_end in raw_windows:
        doc_id = win_doc["doc_id"]
        doc_type = win_doc["fields"]["document_type"]
        ctx = extract_billing_context(win_doc)

        overlapping_terms = [
            t for t in terms if t.start_date <= w_end and t.end_date >= w_start
        ]

        if (
            ctx.currency.status != "explicit"
            or ctx.currency.value is None
            or ctx.billing_frequency.status != "explicit"
            or ctx.billing_frequency.value is None
        ):
            missing_parts = []
            if ctx.currency.status != "explicit":
                missing_parts.append("currency")
            if ctx.billing_frequency.status != "explicit":
                missing_parts.append("billing_frequency")
            reason = (
                f"Window {' and '.join(missing_parts)} not explicitly established"
            )
            for sku in sorted({t.sku for t in overlapping_terms}):
                sku_segs = [t for t in overlapping_terms if t.sku == sku]
                unscheduled.append(
                    UnscheduledSegment(
                        family_id=family_id,
                        term_document=doc_id,
                        sku=sku,
                        period_start=max(w_start, min(t.start_date for t in sku_segs)),
                        period_end=min(w_end, max(t.end_date for t in sku_segs)),
                        reason=reason,
                    )
                )
            continue

        freq_enum = BillingFrequency(ctx.billing_frequency.value)
        currency = ctx.currency.value
        window = TermWindow(
            family_id=family_id,
            term_document=doc_id,
            start=w_start,
            end=w_end,
            billing_frequency=freq_enum,
            currency=currency,
        )
        windows.append(window)

        amd_conflict_date = (
            _amendment_frequency_conflict_date(
                amendments,
                ctx.billing_frequency.value,
                w_start,
                w_end,
                doc_type,
            )
            if doc_type in ("order_form", "renewal")
            else None
        )

        periods = billing_periods(window)
        blocked_keys: set[tuple[date, date, str]] = set()

        for p_start, p_end in periods:
            active = [
                t for t in overlapping_terms
                if t.start_date <= p_end and t.end_date >= p_start
            ]
            for sku in sorted({t.sku for t in active}):
                sku_terms = [t for t in active if t.sku == sku]
                reason = None
                if (
                    amd_conflict_date is not None
                    and p_end >= amd_conflict_date
                ):
                    reason = (
                        "Amendment contains unverified or conflicting "
                        "billing_frequency"
                    )
                else:
                    for seg in sku_terms:
                        seg_reason = _segment_block_reason(seg)
                        if seg_reason is not None:
                            reason = seg_reason
                            break

                if reason is not None:
                    blocked_keys.add((p_start, p_end, sku))
                    unscheduled.append(
                        UnscheduledSegment(
                            family_id=family_id,
                            term_document=doc_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            reason=reason,
                        )
                    )

        valid_effective_terms = []
        for seg in overlapping_terms:
            if _segment_block_reason(seg) is not None:
                continue
            eff_term = _reconstructed_to_effective_term(
                seg, resolved_customer, freq_enum, currency
            )
            if seg.sku in descriptions:
                eff_term = eff_term.model_copy(
                    update={"description": descriptions[seg.sku]}
                )
            valid_effective_terms.append(eff_term)

        if valid_effective_terms:
            for line in build_schedule([window], valid_effective_terms):
                if (line.period_start, line.period_end, line.sku) not in blocked_keys:
                    lines.append(line)

    return ExpectedScheduleResult(
        windows=tuple(windows),
        lines=tuple(lines),
        unscheduled_segments=tuple(unscheduled),
        unscheduled_one_time_count=unscheduled_one_time,
    )


def _setup_row_to_effective_term(row: dict) -> EffectiveTerm:
    family_id = row.get("family_id")
    sku = row.get("sku")
    raw_freq = row.get("billing_frequency")
    raw_currency = row.get("currency")

    if not isinstance(family_id, str) or not family_id.strip():
        raise ValueError("Missing family_id in setup row")
    if not isinstance(sku, str) or not sku.strip():
        raise ValueError("Missing sku in setup row")
    if raw_freq not in SUPPORTED_FREQUENCIES:
        raise ValueError(f"Unsupported billing_frequency in setup row: {raw_freq!r}")
    if not isinstance(raw_currency, str) or not raw_currency.strip():
        raise ValueError("Missing currency in setup row")

    start = _parse_date(row.get("start_date"), "start_date")
    end = _parse_date(row.get("end_date"), "end_date")
    if start > end:
        raise ValueError("Configured start_date is after end_date")

    raw_qty = row.get("quantity")
    if isinstance(raw_qty, (bool, float)) or raw_qty in (None, ""):
        raise ValueError("Invalid quantity in setup row")
    quantity = int(raw_qty)

    raw_disc = row.get("discount_percent")
    if isinstance(raw_disc, (bool, float)) or raw_disc in (None, ""):
        raise ValueError("Invalid discount_percent in setup row")
    discount_percent = Decimal(str(raw_disc))
    discount_end = _parse_optional_date(
        row.get("discount_end_date"), "discount_end_date"
    )
    if discount_percent > 0 and discount_end is None:
        raise ValueError(
            f"Positive configured discount requires discount_end_date for {sku}"
        )

    return EffectiveTerm(
        family_id=family_id.strip(),
        customer_name=(row.get("customer_name") or "Unknown").strip(),
        sku=sku.strip(),
        description=(row.get("description") or sku).strip(),
        quantity=quantity,
        unit_price=to_money(row.get("unit_price")),
        discount_percent=discount_percent,
        discount_end_date=discount_end,
        start_date=start,
        end_date=end,
        billing_frequency=BillingFrequency(raw_freq),
        currency=raw_currency.strip().upper(),
        source_document=str(row.get("setup_id") or "configured"),
    )


def build_configured_schedule(
    setup_rows: list[dict],
    one_time_rows: list[dict] | tuple[dict, ...] = (),
    reference_windows: list[TermWindow] | tuple[TermWindow, ...] = (),
    include_one_time: bool = False,
) -> tuple[ScheduleLine, ...]:
    """Simulate ScheduleLine entries from billing_setup rows using schedule.py."""
    if not setup_rows:
        return ()

    terms_by_sku: dict[str, list[EffectiveTerm]] = defaultdict(list)
    for row in setup_rows:
        eff_term = _setup_row_to_effective_term(row)
        terms_by_sku[eff_term.sku].append(eff_term)

    window_starts = {w.start for w in reference_windows}
    recurring_lines: list[ScheduleLine] = []

    for sku in sorted(terms_by_sku):
        sku_terms = sorted(terms_by_sku[sku], key=lambda t: t.start_date)
        spans: list[tuple[date, date, BillingFrequency, str, list[EffectiveTerm]]] = []

        for t in sku_terms:
            if (
                spans
                and spans[-1][1] + timedelta(days=1) == t.start_date
                and spans[-1][2] == t.billing_frequency
                and spans[-1][3] == t.currency
                and t.start_date not in window_starts
            ):
                prev_s, _, prev_freq, prev_curr, prev_list = spans[-1]
                spans[-1] = (prev_s, t.end_date, prev_freq, prev_curr, prev_list + [t])
            else:
                spans.append(
                    (t.start_date, t.end_date, t.billing_frequency, t.currency, [t])
                )

        for sp_start, sp_end, freq, currency, span_terms in spans:
            anchor_doc = "configured"
            anchor_start, anchor_end = sp_start, sp_end
            for ref_w in reference_windows:
                if (
                    ref_w.billing_frequency == freq
                    and ref_w.currency == currency
                    and ref_w.start <= sp_start
                    and sp_end <= ref_w.end
                ):
                    anchor_doc = ref_w.term_document
                    anchor_start, anchor_end = ref_w.start, ref_w.end
                    break

            sim_window = TermWindow(
                family_id=span_terms[0].family_id,
                term_document=anchor_doc,
                start=anchor_start,
                end=anchor_end,
                billing_frequency=freq,
                currency=currency,
            )
            for line in build_schedule([sim_window], span_terms):
                if line.period_end >= sp_start and line.period_start <= sp_end:
                    recurring_lines.append(line)

    if include_one_time and one_time_rows:
        for item in one_time_rows:
            kind = str(item["kind"]).strip()
            amount = to_money(item["amount"])
            charge_date = _parse_date(item.get("charge_date"), "charge_date")
            currency = str(item["currency"]).strip().upper()
            description = str(item["description"]).strip()
            family_id = str(item["family_id"]).strip()
            ev = OneTimeEvent(
                kind=kind,
                amount=amount,
                charge_date=charge_date,
                description=description,
            )

            placed = False
            for ref_w in reference_windows:
                if ref_w.currency == currency and ref_w.start <= charge_date <= ref_w.end:
                    ot_lines = build_schedule([ref_w], [], [ev])
                    if ot_lines:
                        recurring_lines.extend(ot_lines)
                        placed = True
                        break
            if not placed:
                fallback_w = TermWindow(
                    family_id=family_id,
                    term_document=str(item.get("item_id") or "configured"),
                    start=charge_date,
                    end=charge_date,
                    billing_frequency=BillingFrequency.MONTHLY,
                    currency=currency,
                )
                recurring_lines.extend(build_schedule([fallback_w], [], [ev]))

    recurring_lines.sort(
        key=lambda ln: (
            ln.period_start,
            ln.period_end,
            0 if ln.charge_type == "recurring" else 1,
            ln.sku or "",
            ln.description,
        )
    )
    return tuple(recurring_lines)


def _overlaps(s1: date, e1: date, s2: date, e2: date) -> bool:
    return s1 <= e2 and s2 <= e1


def _is_covered_by_ranges(
    start: date, end: date, ranges: list[tuple[date, date]]
) -> bool:
    """Return True if every day in [start, end] is covered by the union of ranges."""
    overlapping = sorted(
        (max(start, r_s), min(end, r_e))
        for r_s, r_e in ranges
        if _overlaps(start, end, r_s, r_e)
    )
    if not overlapping or overlapping[0][0] > start:
        return False
    cursor = overlapping[0][1]
    for r_s, r_e in overlapping[1:]:
        if r_s > cursor + timedelta(days=1):
            return False
        if r_e > cursor:
            cursor = r_e
    return cursor >= end


def compare_recurring_schedules(
    expected: ExpectedScheduleResult,
    configured_lines: list[ScheduleLine] | tuple[ScheduleLine, ...],
) -> list[ScheduleFinding]:
    """Reconcile expected recurring ScheduleLine entries against configured lines."""
    exp_by_sku: dict[str, dict[tuple[date, date], list[ScheduleLine]]] = (
        defaultdict(lambda: defaultdict(list))
    )
    for ln in expected.lines:
        if ln.charge_type == "recurring" and ln.sku is not None:
            exp_by_sku[ln.sku][(ln.period_start, ln.period_end)].append(ln)

    unsched_by_sku: dict[str, dict[tuple[date, date], UnscheduledSegment]] = defaultdict(dict)
    for seg in expected.unscheduled_segments:
        unsched_by_sku[seg.sku][(seg.period_start, seg.period_end)] = seg

    cfg_by_sku: dict[str, dict[tuple[date, date], list[ScheduleLine]]] = (
        defaultdict(lambda: defaultdict(list))
    )
    family_id_fallback = (
        expected.windows[0].family_id
        if expected.windows
        else (
            expected.unscheduled_segments[0].family_id
            if expected.unscheduled_segments
            else (configured_lines[0].family_id if configured_lines else "unknown")
        )
    )
    for ln in configured_lines:
        if ln.charge_type == "recurring" and ln.sku is not None:
            cfg_by_sku[ln.sku][(ln.period_start, ln.period_end)].append(ln)

    all_skus = sorted(set(exp_by_sku) | set(unsched_by_sku) | set(cfg_by_sku))
    findings: list[ScheduleFinding] = []

    for sku in all_skus:
        exp_map = exp_by_sku[sku]
        unsched_map = unsched_by_sku[sku]
        cfg_map = cfg_by_sku[sku]

        contracted_ranges = list(exp_map.keys()) + list(unsched_map.keys())
        unsched_ranges = list(unsched_map.keys())

        matched_cfg_keys: set[tuple[date, date]] = set()

        for key in sorted(set(exp_map) | set(unsched_map)):
            p_start, p_end = key
            if key in exp_map:
                exp_lines = exp_map[key]
                exp_ln = exp_lines[0]
                if len(exp_lines) > 1:
                    if key in cfg_map:
                        matched_cfg_keys.add(key)
                    findings.append(
                        ScheduleFinding(
                            family_id=exp_ln.family_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            status="needs_review",
                            expected_amount=None,
                            actual_amount=None,
                            variance=None,
                            currency=None,
                            reason=(
                                f"Duplicate expected billing lines "
                                f"({len(exp_lines)} lines) for the same period"
                            ),
                        )
                    )
                    continue

                if key in cfg_map:
                    matched_cfg_keys.add(key)
                    cfg_lines = cfg_map[key]
                    if len(cfg_lines) > 1:
                        dup_reason = (
                            f"Duplicate configured billing lines "
                            f"({len(cfg_lines)} lines) for the same period"
                        )
                        cfg_currencies = {ln.currency for ln in cfg_lines}
                        if cfg_currencies == {exp_ln.currency}:
                            total_actual = sum(
                                (ln.amount for ln in cfg_lines), ZERO
                            )
                            findings.append(
                                ScheduleFinding(
                                    family_id=exp_ln.family_id,
                                    sku=sku,
                                    period_start=p_start,
                                    period_end=p_end,
                                    status="mismatch",
                                    expected_amount=exp_ln.amount,
                                    actual_amount=total_actual,
                                    variance=total_actual - exp_ln.amount,
                                    currency=exp_ln.currency,
                                    reason=dup_reason,
                                )
                            )
                        else:
                            findings.append(
                                ScheduleFinding(
                                    family_id=exp_ln.family_id,
                                    sku=sku,
                                    period_start=p_start,
                                    period_end=p_end,
                                    status="needs_review",
                                    expected_amount=exp_ln.amount,
                                    actual_amount=None,
                                    variance=None,
                                    currency=None,
                                    reason=dup_reason,
                                )
                            )
                        continue

                    cfg_ln = cfg_lines[0]
                    if exp_ln.currency != cfg_ln.currency:
                        findings.append(
                            ScheduleFinding(
                                family_id=exp_ln.family_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="mismatch",
                                expected_amount=exp_ln.amount,
                                actual_amount=cfg_ln.amount,
                                variance=None,
                                currency=None,
                                reason=(
                                    f"Currency mismatch ({exp_ln.currency} vs. "
                                    f"{cfg_ln.currency})"
                                ),
                            )
                        )
                    elif exp_ln.amount != cfg_ln.amount:
                        findings.append(
                            ScheduleFinding(
                                family_id=exp_ln.family_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="mismatch",
                                expected_amount=exp_ln.amount,
                                actual_amount=cfg_ln.amount,
                                variance=cfg_ln.amount - exp_ln.amount,
                                currency=exp_ln.currency,
                                reason="Period charge differs from expected schedule",
                            )
                        )
                else:
                    findings.append(
                        ScheduleFinding(
                            family_id=exp_ln.family_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            status="mismatch",
                            expected_amount=exp_ln.amount,
                            actual_amount=ZERO,
                            variance=-exp_ln.amount,
                            currency=exp_ln.currency,
                            reason=(
                                "Expected billing period missing or misaligned "
                                "in configured schedule"
                            ),
                        )
                    )
            else:
                seg = unsched_map[key]
                if key in cfg_map:
                    matched_cfg_keys.add(key)
                    cfg_lines = cfg_map[key]
                    if len(cfg_lines) > 1:
                        dup_reason = (
                            f"Duplicate configured billing lines "
                            f"({len(cfg_lines)} lines) for the same period"
                        )
                        cfg_currencies = {ln.currency for ln in cfg_lines}
                        if len(cfg_currencies) == 1:
                            single_curr = next(iter(cfg_currencies))
                            total_actual = sum(
                                (ln.amount for ln in cfg_lines), ZERO
                            )
                        else:
                            single_curr = None
                            total_actual = None
                        findings.append(
                            ScheduleFinding(
                                family_id=seg.family_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="needs_review",
                                expected_amount=None,
                                actual_amount=total_actual,
                                variance=None,
                                currency=single_curr,
                                reason=dup_reason,
                            )
                        )
                    else:
                        cfg_ln = cfg_lines[0]
                        findings.append(
                            ScheduleFinding(
                                family_id=seg.family_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="needs_review",
                                expected_amount=None,
                                actual_amount=cfg_ln.amount,
                                variance=None,
                                currency=cfg_ln.currency,
                                reason=seg.reason,
                            )
                        )
                else:
                    overlapping_cfg = [
                        cfg_k for cfg_k in cfg_map
                        if _overlaps(p_start, p_end, cfg_k[0], cfg_k[1])
                    ]
                    if not overlapping_cfg:
                        findings.append(
                            ScheduleFinding(
                                family_id=seg.family_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="mismatch",
                                expected_amount=None,
                                actual_amount=ZERO,
                                variance=None,
                                currency=None,
                                reason=(
                                    "No configured billing period covers "
                                    "expected segment"
                                ),
                            )
                        )

        for key in sorted(cfg_map):
            if key in matched_cfg_keys:
                continue
            p_start, p_end = key
            cfg_lines = cfg_map[key]
            cfg_ln = cfg_lines[0]
            fam_id = cfg_ln.family_id or family_id_fallback
            overlaps_unsched = [
                seg for (u_s, u_e), seg in unsched_map.items()
                if _overlaps(p_start, p_end, u_s, u_e)
            ]
            covered_by_contract = _is_covered_by_ranges(
                p_start, p_end, contracted_ranges
            )
            covered_by_unsched = _is_covered_by_ranges(
                p_start, p_end, unsched_ranges
            )

            if len(cfg_lines) > 1:
                dup_reason = (
                    f"Duplicate configured billing lines "
                    f"({len(cfg_lines)} lines) for the same period"
                )
                cfg_currencies = {ln.currency for ln in cfg_lines}
                overlapping_exp_currencies = {
                    ln.currency
                    for (e_s, e_e), lns in exp_map.items()
                    if _overlaps(p_start, p_end, e_s, e_e)
                    for ln in lns
                }
                if len(cfg_currencies) > 1 or (
                    overlapping_exp_currencies
                    and overlapping_exp_currencies != cfg_currencies
                ):
                    findings.append(
                        ScheduleFinding(
                            family_id=fam_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            status="needs_review",
                            expected_amount=None,
                            actual_amount=None,
                            variance=None,
                            currency=None,
                            reason=dup_reason,
                        )
                    )
                else:
                    single_curr = next(iter(cfg_currencies))
                    total_actual = sum((ln.amount for ln in cfg_lines), ZERO)
                    if not covered_by_contract and not overlaps_unsched and not any(
                        _overlaps(p_start, p_end, e_s, e_e) for e_s, e_e in exp_map
                    ):
                        findings.append(
                            ScheduleFinding(
                                family_id=fam_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="mismatch",
                                expected_amount=ZERO,
                                actual_amount=total_actual,
                                variance=total_actual,
                                currency=single_curr,
                                reason=dup_reason,
                            )
                        )
                    elif covered_by_unsched and overlaps_unsched:
                        findings.append(
                            ScheduleFinding(
                                family_id=fam_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="needs_review",
                                expected_amount=None,
                                actual_amount=total_actual,
                                variance=None,
                                currency=single_curr,
                                reason=dup_reason,
                            )
                        )
                    else:
                        findings.append(
                            ScheduleFinding(
                                family_id=fam_id,
                                sku=sku,
                                period_start=p_start,
                                period_end=p_end,
                                status="mismatch",
                                expected_amount=None,
                                actual_amount=total_actual,
                                variance=None,
                                currency=single_curr,
                                reason=dup_reason,
                            )
                        )
                continue

            if not covered_by_contract:
                if not overlaps_unsched and not any(
                    _overlaps(p_start, p_end, e_s, e_e) for e_s, e_e in exp_map
                ):
                    findings.append(
                        ScheduleFinding(
                            family_id=fam_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            status="mismatch",
                            expected_amount=ZERO,
                            actual_amount=cfg_ln.amount,
                            variance=cfg_ln.amount,
                            currency=cfg_ln.currency,
                            reason=(
                                "Configured billing period outside contracted "
                                "service dates"
                            ),
                        )
                    )
                else:
                    findings.append(
                        ScheduleFinding(
                            family_id=fam_id,
                            sku=sku,
                            period_start=p_start,
                            period_end=p_end,
                            status="mismatch",
                            expected_amount=None,
                            actual_amount=cfg_ln.amount,
                            variance=None,
                            currency=cfg_ln.currency,
                            reason=(
                                "Configured billing period starts before or "
                                "extends beyond contracted service dates"
                            ),
                        )
                    )
            elif covered_by_unsched and overlaps_unsched:
                findings.append(
                    ScheduleFinding(
                        family_id=fam_id,
                        sku=sku,
                        period_start=p_start,
                        period_end=p_end,
                        status="needs_review",
                        expected_amount=None,
                        actual_amount=cfg_ln.amount,
                        variance=None,
                        currency=cfg_ln.currency,
                        reason=overlaps_unsched[0].reason,
                    )
                )
            else:
                findings.append(
                    ScheduleFinding(
                        family_id=fam_id,
                        sku=sku,
                        period_start=p_start,
                        period_end=p_end,
                        status="mismatch",
                        expected_amount=None,
                        actual_amount=cfg_ln.amount,
                        variance=None,
                        currency=cfg_ln.currency,
                        reason=(
                            "Configured billing period boundaries do not "
                            "align with expected schedule"
                        ),
                    )
                )

    findings.sort(key=lambda f: (f.sku, f.period_start, f.period_end, f.status))
    return findings
