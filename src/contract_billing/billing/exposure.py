"""Modeled billing-setup variance estimation using schedule accrual rules.

Amounts represent potential setup variance (configured minus expected) under the
synthetic schedule rules—not actual issued invoices, receivables, or payments.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from ..money import round_money, to_money
from ..schemas import BillingFrequency, EffectiveTerm
from .comparison import ComparisonResult, SUPPORTED_FREQUENCIES
from .one_time_comparison import OneTimeFinding
from .schedule import (
    TermWindow,
    billing_period_cycles,
    period_recurring_amount,
    recurring_amount,
)

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class FindingExposure:
    finding_kind: Literal["recurring", "one_time"]
    currency: str | None
    expected_amount: Decimal | None
    actual_amount: Decimal | None
    variance: Decimal | None  # configured - expected (+ higher configured, - lower configured)
    exposure: Decimal | None  # abs(variance)
    basis: Literal[
        "segment_accrual",
        "first_period_cadence",
        "one_time_amount",
        "unknown",
    ]
    note: str = ""


@dataclass(frozen=True)
class FamilyExposureSummary:
    charge_exposure_by_currency: dict[str, Decimal]
    net_charge_variance_by_currency: dict[str, Decimal]
    cadence_exposure_by_currency: dict[str, Decimal]
    net_cadence_variance_by_currency: dict[str, Decimal]
    quantified_finding_count: int
    unresolved_finding_count: int
    skipped_recurring_fields: tuple[str, ...] = ()

    @property
    def is_complete(self) -> bool:
        return (
            self.unresolved_finding_count == 0
            and not self.skipped_recurring_fields
        )


def _unknown_exposure(
    finding_kind: Literal["recurring", "one_time"],
    currency: str | None,
    note: str,
) -> FindingExposure:
    return FindingExposure(
        finding_kind=finding_kind,
        currency=currency,
        expected_amount=None,
        actual_amount=None,
        variance=None,
        exposure=None,
        basis="unknown",
        note=note,
    )


def _parse_optional_date(raw) -> date | None:
    if raw is None or raw == "":
        return None
    if type(raw) is date:
        return raw
    return date.fromisoformat(str(raw))


def _row_matches_range(
    row: dict, family_id: str, sku: str, start: date, end: date
) -> bool:
    if row.get("family_id") != family_id or row.get("sku") != sku:
        return False
    row_start = _parse_optional_date(row.get("start_date"))
    row_end = _parse_optional_date(row.get("end_date"))
    return (
        row_start is not None
        and row_end is not None
        and row_start <= start
        and row_end >= end
    )


def _row_to_effective_term(
    row: dict,
    start: date,
    end: date,
    currency: str,
) -> EffectiveTerm | None:
    raw_qty = row.get("quantity")
    raw_price = row.get("unit_price")
    raw_disc = row.get("discount_percent")

    if raw_qty in (None, "") or raw_price in (None, ""):
        return None

    if raw_disc in (None, ""):
        return None

    if isinstance(raw_qty, (bool, float)):
        raise ValueError("Quantity must not be a float or boolean")

    if isinstance(raw_disc, (bool, float)):
        raise ValueError("Discount percentage must not be a float or boolean")

    discount_percent = Decimal(str(raw_disc))
    discount_end = _parse_optional_date(row.get("discount_end_date"))
    if discount_percent > 0 and discount_end is None:
        return None

    raw_freq = row.get("billing_frequency")
    freq = (
        BillingFrequency(raw_freq)
        if raw_freq in SUPPORTED_FREQUENCIES
        else BillingFrequency.MONTHLY
    )

    return EffectiveTerm(
        family_id=row["family_id"],
        customer_name=row.get("customer_name") or "Unknown",
        sku=row["sku"],
        description=row.get("description") or row["sku"],
        quantity=int(raw_qty),
        unit_price=to_money(raw_price),
        discount_percent=discount_percent,
        discount_end_date=discount_end,
        start_date=start,
        end_date=end,
        billing_frequency=freq,
        currency=currency,
        source_document="exposure",
    )


def _find_reference_window(
    reference_windows: list[TermWindow] | tuple[TermWindow, ...],
    family_id: str,
    freq: BillingFrequency,
    currency: str,
    start: date,
    end: date,
) -> TermWindow | None:
    for ref_w in reference_windows:
        if (
            ref_w.family_id == family_id
            and ref_w.billing_frequency == freq
            and ref_w.currency == currency
            and ref_w.start <= start
            and end <= ref_w.end
        ):
            return ref_w
    return None


def _accrued_amount(
    row: dict,
    start: date,
    end: date,
    currency: str,
    reference_windows: list[TermWindow] | tuple[TermWindow, ...] = (),
) -> Decimal | None:
    term = _row_to_effective_term(row, start, end, currency)
    if term is None:
        return None

    raw_freq = row.get("billing_frequency")
    if raw_freq in SUPPORTED_FREQUENCIES:
        freq_enum = BillingFrequency(raw_freq)
        ref_w = _find_reference_window(
            reference_windows, term.family_id, freq_enum, currency, start, end
        )
        if ref_w is not None:
            return sum(
                (
                    round_money(period_recurring_amount([term], bp))
                    for bp in billing_period_cycles(ref_w)
                    if bp.end >= start and bp.start <= end
                ),
                ZERO,
            )

        window = TermWindow(
            family_id=term.family_id,
            term_document="exposure",
            start=start,
            end=end,
            billing_frequency=freq_enum,
            currency=currency,
        )
        return sum(
            (
                round_money(period_recurring_amount([term], bp))
                for bp in billing_period_cycles(window)
            ),
            ZERO,
        )

    return round_money(recurring_amount([term], start, end))


def _first_period_amount(
    row: dict,
    start: date,
    end: date,
    currency: str,
    reference_windows: list[TermWindow] | tuple[TermWindow, ...] = (),
) -> Decimal | None:
    raw_freq = row.get("billing_frequency")
    if raw_freq not in SUPPORTED_FREQUENCIES:
        return None

    term = _row_to_effective_term(row, start, end, currency)
    if term is None:
        return None

    freq_enum = BillingFrequency(raw_freq)
    ref_w = _find_reference_window(
        reference_windows, term.family_id, freq_enum, currency, start, end
    )
    if ref_w is not None:
        periods = [
            bp
            for bp in billing_period_cycles(ref_w)
            if bp.end >= start and bp.start <= end
        ]
    else:
        window = TermWindow(
            family_id=term.family_id,
            term_document="exposure",
            start=start,
            end=end,
            billing_frequency=freq_enum,
            currency=currency,
        )
        periods = billing_period_cycles(window)

    if not periods:
        return ZERO
    return round_money(period_recurring_amount([term], periods[0]))


def _resolve_currency(
    expected_row: dict | None,
    configured_row: dict | None,
    default_currency: str | None,
) -> str | None:
    def _clean(value):
        return value.strip() if isinstance(value, str) and value.strip() else None

    exp_currency = (
        _clean(expected_row.get("currency")) or _clean(default_currency)
        if expected_row is not None
        else None
    )
    act_currency = (
        _clean(configured_row.get("currency")) or _clean(default_currency)
        if configured_row is not None
        else None
    )

    if expected_row is not None and configured_row is not None:
        if exp_currency is None or act_currency is None or exp_currency != act_currency:
            return None
        return exp_currency

    if expected_row is not None:
        return exp_currency

    if configured_row is not None:
        if (
            default_currency is not None
            and act_currency is not None
            and _clean(default_currency) != act_currency
        ):
            return None
        return act_currency

    return None


def estimate_recurring_exposures(
    findings: list[ComparisonResult],
    expected_rows: list[dict],
    configured_rows: list[dict],
    default_currency: str | None = None,
    reference_windows: list[TermWindow] | tuple[TermWindow, ...] = (),
) -> list[FindingExposure]:
    """Compute dollar exposure for each recurring comparison finding."""
    exposures: list[FindingExposure] = []

    for finding in findings:
        exp_matches = [
            r for r in expected_rows
            if _row_matches_range(
                r,
                finding.family_id,
                finding.sku,
                finding.start_date,
                finding.end_date,
            )
        ]
        act_matches = [
            r for r in configured_rows
            if _row_matches_range(
                r,
                finding.family_id,
                finding.sku,
                finding.start_date,
                finding.end_date,
            )
        ]

        if len(exp_matches) > 1 or len(act_matches) > 1:
            exposures.append(
                _unknown_exposure(
                    "recurring",
                    default_currency,
                    "Multiple overlapping rows in segment",
                )
            )
            continue

        exp_row = exp_matches[0] if exp_matches else None
        act_row = act_matches[0] if act_matches else None
        currency = _resolve_currency(exp_row, act_row, default_currency)

        if finding.status == "needs_review":
            exposures.append(
                _unknown_exposure(
                    "recurring",
                    currency,
                    f"{finding.field} requires review before computing exposure",
                )
            )
            continue

        if finding.field == "currency":
            exposures.append(
                _unknown_exposure(
                    "recurring",
                    None,
                    "Currency differs across expected and configured rows; cannot compute single-currency variance",
                )
            )
            continue

        if currency is None:
            exposures.append(
                _unknown_exposure(
                    "recurring",
                    None,
                    "Currency is unknown or inconsistent across rows",
                )
            )
            continue

        if finding.field == "billing_frequency":
            if exp_row is None or act_row is None:
                exposures.append(
                    _unknown_exposure(
                        "recurring",
                        currency,
                        "Missing row for frequency cadence comparison",
                    )
                )
                continue

            cadence_act_row = {
                **exp_row,
                "billing_frequency": act_row.get("billing_frequency"),
            }
            exp_first = _first_period_amount(
                exp_row,
                finding.start_date,
                finding.end_date,
                currency,
                reference_windows=reference_windows,
            )
            act_first = _first_period_amount(
                cadence_act_row,
                finding.start_date,
                finding.end_date,
                currency,
                reference_windows=reference_windows,
            )
            if exp_first is None or act_first is None:
                exposures.append(
                    _unknown_exposure(
                        "recurring",
                        currency,
                        "Incomplete pricing terms for cadence exposure",
                    )
                )
                continue

            variance = act_first - exp_first
            exposures.append(
                FindingExposure(
                    finding_kind="recurring",
                    currency=currency,
                    expected_amount=exp_first,
                    actual_amount=act_first,
                    variance=variance,
                    exposure=abs(variance),
                    basis="first_period_cadence",
                    note="Modeled first-period charge difference under configured vs. expected cadence",
                )
            )
            continue

        expected_amount = (
            ZERO
            if exp_row is None
            else _accrued_amount(
                exp_row,
                finding.start_date,
                finding.end_date,
                currency,
                reference_windows=reference_windows,
            )
        )
        actual_amount = (
            ZERO
            if act_row is None
            else _accrued_amount(
                act_row,
                finding.start_date,
                finding.end_date,
                currency,
                reference_windows=reference_windows,
            )
        )

        if expected_amount is None or actual_amount is None:
            exposures.append(
                _unknown_exposure(
                    "recurring",
                    currency,
                    "Incomplete pricing or discount terms for segment exposure",
                )
            )
            continue

        variance = actual_amount - expected_amount
        exposures.append(
            FindingExposure(
                finding_kind="recurring",
                currency=currency,
                expected_amount=expected_amount,
                actual_amount=actual_amount,
                variance=variance,
                exposure=abs(variance),
                basis="segment_accrual",
            )
        )

    return exposures


def _signed_one_time(kind: str, amount) -> Decimal:
    amt = to_money(amount)
    return -amt if kind == "credit" else amt


def estimate_one_time_exposures(
    findings: list[OneTimeFinding],
    extracted_rows: list[dict],
    configured_rows: list[dict],
) -> list[FindingExposure]:
    """Compute dollar exposure for each one-time item finding."""
    exp_by_key = {}
    for row in extracted_rows:
        key = (row["family_id"], row["kind"], row["description"])
        exp_by_key.setdefault(key, []).append(row)

    act_by_key = {}
    for row in configured_rows:
        key = (row["family_id"], row["kind"], row["description"])
        act_by_key.setdefault(key, []).append(row)

    exposures: list[FindingExposure] = []

    for finding in findings:
        key = (finding.family_id, finding.kind, finding.description)
        exp_matches = exp_by_key.get(key, [])
        act_matches = act_by_key.get(key, [])

        exp_currency = (
            exp_matches[0].get("currency") if len(exp_matches) == 1 else None
        )
        act_currency = (
            act_matches[0].get("currency") if len(act_matches) == 1 else None
        )
        currency = _resolve_currency(
            {"currency": exp_currency} if exp_currency else None,
            {"currency": act_currency} if act_currency else None,
            None,
        )

        if finding.status == "needs_review" or finding.field == "currency":
            exposures.append(
                _unknown_exposure(
                    "one_time",
                    currency,
                    finding.reason or f"{finding.field} requires review",
                )
            )
            continue

        if len(exp_matches) > 1 or len(act_matches) > 1:
            exposures.append(
                _unknown_exposure(
                    "one_time",
                    currency,
                    "Multiple items share the same description",
                )
            )
            continue

        if currency is None:
            exposures.append(
                _unknown_exposure(
                    "one_time",
                    None,
                    "Currency is unknown or inconsistent",
                )
            )
            continue

        expected_amount = (
            _signed_one_time(finding.kind, exp_matches[0]["amount"])
            if exp_matches
            else ZERO
        )
        actual_amount = (
            _signed_one_time(finding.kind, act_matches[0]["amount"])
            if act_matches
            else ZERO
        )
        variance = actual_amount - expected_amount
        exposures.append(
            FindingExposure(
                finding_kind="one_time",
                currency=currency,
                expected_amount=expected_amount,
                actual_amount=actual_amount,
                variance=variance,
                exposure=abs(variance),
                basis="one_time_amount",
            )
        )

    return exposures


def summarize_family_exposure(
    recurring_findings: list[ComparisonResult],
    recurring_exposures: list[FindingExposure] | tuple[FindingExposure, ...],
    one_time_findings: list[OneTimeFinding],
    one_time_exposures: list[FindingExposure] | tuple[FindingExposure, ...],
    skipped_recurring_fields: tuple[str, ...] = (),
) -> FamilyExposureSummary:
    """Summarize modeled charge variance, cadence variance, and unresolved counts.

    Charge variance (segment_accrual + one_time_amount) and first-period cadence
    variance (first_period_cadence) are kept separate because they measure
    different economic quantities. Recurring segments are deduplicated within
    each category by (currency, sku, start_date, end_date).
    """
    if len(recurring_findings) != len(recurring_exposures):
        raise ValueError("Recurring findings and exposures must have equal length")
    if len(one_time_findings) != len(one_time_exposures):
        raise ValueError("One-time findings and exposures must have equal length")

    charge_gross: dict[str, Decimal] = {}
    charge_net: dict[str, Decimal] = {}
    cadence_gross: dict[str, Decimal] = {}
    cadence_net: dict[str, Decimal] = {}

    seen_charge_segments: set[tuple] = set()
    seen_cadence_segments: set[tuple] = set()

    quantified_count = 0
    unresolved_count = 0

    for finding, exp in zip(recurring_findings, recurring_exposures):
        if (
            exp.basis == "unknown"
            or exp.exposure is None
            or exp.variance is None
            or exp.currency is None
        ):
            unresolved_count += 1
            continue

        quantified_count += 1
        seg_key = (
            exp.currency,
            finding.sku,
            finding.start_date,
            finding.end_date,
        )

        if exp.basis == "segment_accrual":
            if seg_key in seen_charge_segments:
                continue
            seen_charge_segments.add(seg_key)
            charge_gross[exp.currency] = (
                charge_gross.get(exp.currency, ZERO) + exp.exposure
            )
            charge_net[exp.currency] = (
                charge_net.get(exp.currency, ZERO) + exp.variance
            )
        elif exp.basis == "first_period_cadence":
            if seg_key in seen_cadence_segments:
                continue
            seen_cadence_segments.add(seg_key)
            cadence_gross[exp.currency] = (
                cadence_gross.get(exp.currency, ZERO) + exp.exposure
            )
            cadence_net[exp.currency] = (
                cadence_net.get(exp.currency, ZERO) + exp.variance
            )

    for _, exp in zip(one_time_findings, one_time_exposures):
        if (
            exp.basis == "unknown"
            or exp.exposure is None
            or exp.variance is None
            or exp.currency is None
        ):
            unresolved_count += 1
            continue

        quantified_count += 1
        charge_gross[exp.currency] = (
            charge_gross.get(exp.currency, ZERO) + exp.exposure
        )
        charge_net[exp.currency] = (
            charge_net.get(exp.currency, ZERO) + exp.variance
        )

    return FamilyExposureSummary(
        charge_exposure_by_currency=charge_gross,
        net_charge_variance_by_currency=charge_net,
        cadence_exposure_by_currency=cadence_gross,
        net_cadence_variance_by_currency=cadence_net,
        quantified_finding_count=quantified_count,
        unresolved_finding_count=unresolved_count,
        skipped_recurring_fields=tuple(skipped_recurring_fields),
    )
