"""Streamlit Pre-Invoice Contract-to-Billing Finance Control Workbench.

Run locally with:
    streamlit run app.py
"""

from __future__ import annotations

from collections import defaultdict
import csv
import io
import os
import re
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st

from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.extraction_records import extraction_to_record
from contract_billing.pdf_evidence import render_highlighted_pdf_page
from contract_billing.review_store import (
    ControlReviewStore,
    ZERO,
    classify_family_exposure,
)

STATUS_LABELS: dict[str, str] = {
    "blocked_evidence": "Evidence blocked",
    "open_exceptions": "Open exceptions",
    "held_for_remediation": "Billing hold",
    "pending_approval": "Pending approval",
    "ready_for_release": "Ready for release",
    "released_to_billing": "Released to billing",
}

STATUS_BADGE_COLORS: dict[str, str] = {
    "blocked_evidence": "red",
    "open_exceptions": "orange",
    "held_for_remediation": "red",
    "pending_approval": "violet",
    "ready_for_release": "blue",
    "released_to_billing": "green",
}

DOCUMENT_TYPE_LABELS: dict[str, str] = {
    "order_form": "Order form",
    "amendment": "Amendment",
    "renewal": "Renewal",
    "termination": "Termination",
}

EXPOSURE_STATE_LABELS: dict[str, str] = {
    "confirmed_zero": "Confirmed zero exposure",
    "quantified": "Quantified exposure",
    "partially_quantified": "Partially quantified",
    "unquantified": "Unquantified exposure",
    "comparison_blocked": "Comparison blocked — insufficient evidence",
}

CATEGORY_LABELS: dict[str, str] = {
    "evidence_gate_hold": "Evidence verification",
    "recurring_mismatch": "Recurring charge variance",
    "one_time_mismatch": "One-time item variance",
    "term_ambiguity_review": "Contract term review",
}

FIELD_LABELS: dict[str, str] = {
    "unit_price": "Unit price",
    "quantity": "Quantity",
    "billing_frequency": "Billing frequency",
    "discount_percent": "Discount percentage",
    "discount_end_date": "Discount end date",
    "currency": "Billing currency",
    "coverage": "Billing coverage",
    "customer_name": "Customer entity",
    "service_start_date": "Service start date",
    "term_end_date": "Term end date",
    "effective_date": "Effective date",
    "termination_date": "Termination date",
    "one_time.coverage": "One-time billing item",
    "one_time.amount": "One-time amount",
    "one_time.currency": "One-time currency",
    "schema_parse": "Document extraction format",
}

EXPOSURE_BASIS_LABELS: dict[str, str] = {
    "segment_accrual": "Full-term segment accrual",
    "first_period_cadence": "First-period billing timing comparison",
    "one_time_amount": "One-time fee or credit comparison",
    "unknown": "Unquantified — pending term confirmation",
}

PROVENANCE_LABELS: dict[str, str] = {
    "explicit": "Verified on PDF",
    "inherited": "Carried forward from governing term",
    "derived": "Derived from contract dates",
    "unverified_quote": "Pending PDF verification",
    "unknown": "Requires review",
}

SCHEDULE_STATUS_LABELS: dict[str, str] = {
    "matched": "Matched",
    "amount_mismatch": "Amount discrepancy",
    "missing_configured": "Missing in billing setup",
    "unexpected_configured": "Unexpected in billing setup",
    "unscheduled_expected": "Pending schedule confirmation",
}

STATUS_PRIORITY: dict[str, int] = {
    "blocked_evidence": 0,
    "open_exceptions": 1,
    "held_for_remediation": 2,
    "pending_approval": 3,
    "ready_for_release": 4,
    "released_to_billing": 5,
}

DISPOSITION_LABELS: dict[str, str] = {
    "pending": "Pending review",
    "hold_billing_fix_setup": "Place on billing hold — request setup fix",
    "remediated_verified": "Remediated & verified via snapshot",
    "accept_variance_exception": "Accept variance exception",
    "confirmed_contract_term": "Confirm contract term",
}


def _fmt_currency_amount(
    amount: str | Decimal | None, currency: str | None = "USD"
) -> str:
    if amount is None or amount == "":
        return "Unquantified"
    dec = Decimal(str(amount))
    sym = "€" if currency == "EUR" else "$"
    sign = "-" if dec < 0 else ""
    return f"{sign}{sym}{abs(dec):,.2f}"


def _fmt_money(amount: str | Decimal | None, currency: str | None = "USD") -> str:
    if amount is None or amount == "":
        return "Unquantified"
    dec = Decimal(str(amount))
    sym = "€" if currency == "EUR" else "$"
    sign = "-" if dec < 0 else ""
    return f"{sign}{sym}{abs(dec):,.2f} {currency or ''}".strip()


def _fmt_signed_variance(
    amount: str | Decimal | None, currency: str | None = "USD"
) -> str:
    if amount is None or amount == "":
        return "Unquantified"
    dec = Decimal(str(amount))
    sym = "€" if currency == "EUR" else "$"
    if dec > 0:
        return f"+{sym}{dec:,.2f} (Overbilling)"
    if dec < 0:
        return f"-{sym}{abs(dec):,.2f} (Underbilling)"
    return f"{sym}0.00"


def _family_exposure_label(fam: dict) -> str:
    """Return a concise human-readable financial exposure state label for a family."""
    state = classify_family_exposure(fam)
    if state == "quantified":
        charge_exp = Decimal(str(fam.get("charge_exposure", "0.00")))
        cadence_exp = Decimal(str(fam.get("cadence_exposure", "0.00")))
        if charge_exp == ZERO and cadence_exp > ZERO:
            return "Quantified exposure (1st-period cadence)"
    elif state == "partially_quantified":
        unquant_n = int(fam.get("unquantified_finding_count", 0))
        suffix = "item" if unquant_n == 1 else "items"
        return f"Partially quantified (+{unquant_n} unquantified {suffix})"
    return EXPOSURE_STATE_LABELS[state]


def _family_exposure_summary_text(fam: dict) -> str:
    """Format family exposure for compact selectors without misrepresenting unknown states as zero."""
    state = classify_family_exposure(fam)
    curr = fam["currency"]
    charge_exp = Decimal(str(fam.get("charge_exposure", "0.00")))
    cadence_exp = Decimal(str(fam.get("cadence_exposure", "0.00")))

    if state == "comparison_blocked":
        return EXPOSURE_STATE_LABELS["comparison_blocked"]
    if state == "unquantified":
        return EXPOSURE_STATE_LABELS["unquantified"]
    if state == "confirmed_zero":
        return f"Confirmed zero ({_fmt_money(ZERO, curr)})"

    if charge_exp > ZERO and cadence_exp > ZERO:
        amt_text = (
            f"{_fmt_money(charge_exp, curr)} + "
            f"{_fmt_money(cadence_exp, curr)} cadence"
        )
    elif charge_exp > ZERO:
        amt_text = _fmt_money(charge_exp, curr)
    else:
        amt_text = f"{_fmt_money(cadence_exp, curr)} (1st-period cadence)"

    if state == "partially_quantified":
        return f"{amt_text} · partial (unquantified items remain)"
    return amt_text


def _family_numeric_amounts(
    fam: dict,
) -> tuple[float | None, float | None, float | None]:
    """Return numeric (charge_exposure, net_variance, cadence_exposure) for table sorting.

    Returns ``None`` (rendered blank rather than ``0.00``) whenever comparison
    has not been completed or an unquantified finding prevents confirming zero.
    """
    state = classify_family_exposure(fam)
    if state in ("comparison_blocked", "unquantified"):
        return None, None, None

    charge_exp = Decimal(str(fam.get("charge_exposure", "0.00")))
    net_var = Decimal(str(fam.get("net_charge_variance", "0.00")))
    cadence_exp = Decimal(str(fam.get("cadence_exposure", "0.00")))

    if state == "confirmed_zero":
        return 0.0, 0.0, 0.0

    if state == "quantified":
        return float(charge_exp), float(net_var), float(cadence_exp)

    # partially_quantified: preserve valid quantified amounts, leave unconfirmed zeros blank.
    charge_num = float(charge_exp) if charge_exp > ZERO else None
    net_num = (
        float(net_var) if (charge_exp > ZERO or net_var != ZERO) else None
    )
    cadence_num = float(cadence_exp) if cadence_exp > ZERO else None
    return charge_num, net_num, cadence_num


def _exception_state_badge(ex: dict) -> str:
    p_state = ex["pipeline_state"]
    if p_state == "resolved_by_remediation":
        return "Remediated (snapshot)"
    if p_state == "resolved_by_override":
        return "Resolved (contract review)"
    if ex.get("approval_status") == "pending_approval":
        return "Pending 2nd-person approval"
    if ex.get("approval_status") == "approved":
        return "Variance approved"
    short_disp = {
        "pending": "Pending review",
        "hold_billing_fix_setup": "Billing hold",
        "remediated_verified": "Remediated (snapshot)",
        "accept_variance_exception": "Variance accepted",
        "confirmed_contract_term": "Contract term confirmed",
    }
    return short_disp.get(
        ex["disposition"],
        DISPOSITION_LABELS.get(ex["disposition"], ex["disposition"]),
    )


def _exception_badge_color(ex: dict) -> str:
    p_state = ex["pipeline_state"]
    if p_state in ("resolved_by_remediation", "resolved_by_override"):
        return "green"
    if ex.get("approval_status") == "approved":
        return "blue"
    if ex.get("approval_status") == "pending_approval":
        return "violet"
    if (
        ex["disposition"]
        in ("accept_variance_exception", "confirmed_contract_term")
        and int(ex.get("approval_required") or 0) == 0
    ):
        return "blue"
    if ex["disposition"] == "hold_billing_fix_setup":
        return "red"
    return "orange"


def _humanize_field_name(field_name: str) -> str:
    if not field_name:
        return "Contract field"
    m_item = re.fullmatch(r"line_items\[(\d+)\]\.([a-zA-Z0-9_]+)", field_name)
    if m_item:
        idx = int(m_item.group(1)) + 1
        sub = m_item.group(2)
        base = FIELD_LABELS.get(sub, sub.replace("_", " ").capitalize())
        return f"{base} (line item {idx})"
    m_ot = re.fullmatch(
        r"one_time_charges\[(\d+)\]\.([a-zA-Z0-9_]+)", field_name
    )
    if m_ot:
        idx = int(m_ot.group(1)) + 1
        sub = m_ot.group(2)
        return f"One-time {sub.replace('_', ' ')} (item {idx})"
    return FIELD_LABELS.get(
        field_name, field_name.replace(".", " ").replace("_", " ").capitalize()
    )


def _parse_one_time_exception_parts(ex: dict) -> tuple[str, str, str] | None:
    parts = (ex.get("exception_key") or "").split("|")
    if len(parts) >= 5 and (
        ex.get("category") == "one_time_mismatch"
        or (ex.get("field_name") or "").startswith("one_time.")
    ):
        kind = parts[2]
        ot_field = parts[-1]
        description = "|".join(parts[3:-1])
        return kind, description, ot_field
    return None


def _humanize_exception_title(ex: dict) -> str:
    cat = ex["category"]
    field = ex.get("field_name") or ""
    sku_prefix = f"{ex['sku']} · " if ex.get("sku") else ""
    period_suffix = (
        f" ({ex['period_start']} to {ex['period_end']})"
        if ex.get("period_start") and ex.get("period_end")
        else ""
    )

    if cat == "evidence_gate_hold":
        if field == "schema_parse":
            return f"Document format review ({ex.get('doc_id') or 'Contract'})"
        return (
            f"Unverified contract quote — {_humanize_field_name(field)} "
            f"({ex.get('doc_id') or 'Contract'})"
        )

    if cat == "recurring_mismatch":
        if field == "coverage":
            exp_v = ex.get("expected_value")
            cfg_v = (
                ex.get("original_configured_value")
                if ex.get("pipeline_state") == "resolved_by_remediation"
                else ex.get("configured_value")
            )
            if exp_v == "present" and cfg_v == "missing":
                return f"{sku_prefix}Missing billing item{period_suffix}"
            if exp_v == "missing" and cfg_v == "present":
                return f"{sku_prefix}Unexpected billing item{period_suffix}"
            return f"{sku_prefix}Billing coverage discrepancy{period_suffix}"
        if field == "customer_name":
            return "Customer entity mismatch"
        return f"{sku_prefix}{_humanize_field_name(field)} mismatch{period_suffix}"

    if cat == "one_time_mismatch":
        ot_parts = _parse_one_time_exception_parts(ex)
        if ot_parts:
            kind, desc, ot_field = ot_parts
            kind_lbl = "one-time credit" if kind == "credit" else "one-time fee"
            exp_v = ex.get("expected_value")
            cfg_v = (
                ex.get("original_configured_value")
                if ex.get("pipeline_state") == "resolved_by_remediation"
                else ex.get("configured_value")
            )
            if ot_field == "coverage":
                if exp_v == "present" and cfg_v == "missing":
                    return f"Missing {kind_lbl} — {desc}"
                if exp_v == "missing" and cfg_v == "present":
                    return f"Unexpected {kind_lbl} — {desc}"
            return (
                f"{kind_lbl.capitalize()} {ot_field.replace('_', ' ')} "
                f"mismatch — {desc}"
            )
        return "One-time billing item discrepancy"

    # term_ambiguity_review
    if (ex.get("exception_key") or "").endswith("|amendment_billing_frequency"):
        return f"Confirm amendment billing frequency ({ex.get('doc_id') or 'Amendment'})"
    if field == "discount_percent":
        return f"{sku_prefix}Confirm contractual discount percentage{period_suffix}"
    return (
        f"{sku_prefix}Confirm {_humanize_field_name(field).lower()}"
        f"{period_suffix}"
    )


def _find_matching_exposure(ex: dict, bundle):
    """Locate the live FindingExposure from bundle.report when available."""
    if bundle is None or getattr(bundle, "report", None) is None:
        return None
    rep = bundle.report
    field = ex.get("field_name") or ""
    if ex["category"] == "recurring_mismatch" or (
        ex["category"] == "term_ambiguity_review" and ex.get("sku")
    ):
        for f, f_exp in zip(rep.recurring_findings, rep.recurring_exposures):
            if (
                f.sku == ex.get("sku")
                and f.field == field
                and f.start_date.isoformat() == ex.get("period_start")
                and f.end_date.isoformat() == ex.get("period_end")
            ):
                return f_exp
        return None

    ot_parts = _parse_one_time_exception_parts(ex)
    if ot_parts:
        kind, desc, ot_field = ot_parts
        for ot_f, ot_exp in zip(rep.one_time_findings, rep.one_time_exposures):
            if (
                ot_f.kind == kind
                and ot_f.description == desc
                and ot_f.field == ot_field
            ):
                return ot_exp
    return None


def _format_raw_field_value(
    raw: str | None,
    field_name: str,
    currency: str | None,
    side: str,
    ex: dict | None = None,
    finding_exp=None,
) -> str:
    if raw is None or raw == "":
        return "—"
    if raw == "unstated (null)":
        return "Not stated in contract"
    if raw == "Unchanged order-form cadence (null)":
        return "Unchanged from order form"

    if ex is not None and ex.get("category") == "evidence_gate_hold":
        cleaned = str(raw).replace("\\n", " / ").replace("\n", " / ")
        cleaned = re.sub(r"^Page (\d+): ['\"](.*)['\"]$", r'Page \1: "\2"', cleaned)
        return cleaned

    if field_name == "unit_price":
        try:
            return f"{_fmt_currency_amount(Decimal(str(raw)), currency)} / month"
        except Exception:
            return str(raw)

    if field_name == "quantity":
        try:
            n = int(str(raw))
            return f"{n} {'unit' if n == 1 else 'units'}"
        except Exception:
            return str(raw)

    if field_name == "discount_percent":
        try:
            dec = Decimal(str(raw))
            txt = (
                "0"
                if dec == ZERO
                else str(dec.normalize() if dec == dec.to_integral() else dec)
            )
            return f"{txt}%"
        except Exception:
            return str(raw)

    if field_name == "billing_frequency":
        return str(raw).strip().capitalize()

    if field_name == "coverage":
        if raw == "present":
            return (
                "Active in contract"
                if side == "contract"
                else "Active in billing setup"
            )
        if raw == "missing":
            return (
                "No active coverage"
                if side == "contract"
                else "Not configured"
            )
        return str(raw)

    if field_name == "one_time.coverage":
        ot_parts = _parse_one_time_exception_parts(ex) if ex else None
        kind = ot_parts[0] if ot_parts else "item"
        if (
            finding_exp is not None
            and finding_exp.expected_amount is not None
            and raw == "present"
            and side == "contract"
        ):
            amt_txt = _fmt_currency_amount(
                abs(finding_exp.expected_amount), currency
            )
            return f"{amt_txt} {kind}"
        if (
            ex is not None
            and raw == "present"
            and side == "contract"
            and ex.get("exposure_amount") not in (None, "")
        ):
            amt_txt = _fmt_currency_amount(
                abs(Decimal(str(ex["exposure_amount"]))), currency
            )
            return f"{amt_txt} {kind}"
        if raw == "present":
            return (
                f"Required {kind}"
                if side == "contract"
                else f"Configured {kind}"
            )
        if raw == "missing":
            return (
                "Not in contract"
                if side == "contract"
                else "Not configured"
            )
        return str(raw)

    if field_name == "one_time.amount":
        try:
            return _fmt_currency_amount(Decimal(str(raw)), currency)
        except Exception:
            return str(raw)

    return str(raw)


def _format_exception_value(
    ex: dict, side: str, finding_exp=None
) -> str:
    field_name = ex.get("field_name") or ""
    curr = ex.get("currency") or "USD"
    if side == "contract":
        return _format_raw_field_value(
            ex.get("expected_value"),
            field_name,
            curr,
            "contract",
            ex=ex,
            finding_exp=finding_exp,
        )

    if (
        ex.get("pipeline_state") == "resolved_by_remediation"
        and ex.get("corrected_configured_value") is not None
    ):
        corr = _format_raw_field_value(
            ex.get("corrected_configured_value"),
            field_name,
            curr,
            "configured",
            ex=ex,
            finding_exp=finding_exp,
        )
        return f"{corr} (remediated)"

    raw_cfg = (
        ex.get("configured_value")
        if ex.get("configured_value") is not None
        else ex.get("original_configured_value")
    )
    return _format_raw_field_value(
        raw_cfg,
        field_name,
        curr,
        "configured",
        ex=ex,
        finding_exp=finding_exp,
    )


def _format_exception_variance_cell(ex: dict) -> str:
    """Format compact Modeled variance cell distinguishing timing from over/underbilling."""
    cat = ex["category"]
    if cat == "evidence_gate_hold":
        return "Comparison blocked"
    if cat == "term_ambiguity_review":
        return "Pending term review"

    raw_var = ex.get("variance_amount")
    basis = ex.get("exposure_basis")
    if raw_var in (None, "") or basis == "unknown":
        return "Unquantified"

    dec = Decimal(str(raw_var))
    sym = "€" if ex.get("currency") == "EUR" else "$"

    if basis == "first_period_cadence":
        if dec > ZERO:
            return f"+{sym}{dec:,.2f} (1st-period timing)"
        if dec < ZERO:
            return f"-{sym}{abs(dec):,.2f} (1st-period timing)"
        return f"{sym}0.00 (No timing impact)"

    if dec > ZERO:
        return f"+{sym}{dec:,.2f} (Overbilling)"
    if dec < ZERO:
        return f"-{sym}{abs(dec):,.2f} (Underbilling)"
    return f"{sym}0.00"


def _humanize_exception_description(ex: dict, finding_exp=None) -> str:
    """Generate a clear financial description free of raw snake_case and enum reprs."""
    cat = ex["category"]
    field = ex.get("field_name") or ""
    curr = ex.get("currency") or "USD"
    sku = ex.get("sku") or "this item"
    doc_id = ex.get("doc_id") or "the contract"
    period_span = (
        f" during {ex['period_start']} to {ex['period_end']}"
        if ex.get("period_start") and ex.get("period_end")
        else ""
    )

    if cat == "evidence_gate_hold":
        if field == "schema_parse":
            return (
                f"Extracted data for {doc_id} could not be parsed cleanly. "
                "Inspect the contract PDF before proceeding."
            )
        return (
            f"The extracted quote for {_humanize_field_name(field).lower()} on {doc_id} "
            "was not matched as a single contiguous line on the cited PDF page "
            "(common in multi-line tables). Verify the highlighted PDF text on the right "
            "to unlock automated billing comparison."
        )

    if cat == "term_ambiguity_review":
        if (ex.get("exception_key") or "").endswith(
            "|amendment_billing_frequency"
        ):
            cits = ex.get("evidence") or []
            quote_txt = (
                cits[0].quote.replace("\n", " / ") if cits else ""
            )
            quote_clause = f' ("{quote_txt}")' if quote_txt else ""
            cfg_freq = _format_raw_field_value(
                ex.get("configured_value"), "billing_frequency", curr, "configured"
            ).lower()
            return (
                f"Amendment {doc_id} includes rate language{quote_clause} that was extracted "
                f"as {cfg_freq} billing. Confirm whether the amendment changed the billing "
                "schedule or simply stated a monthly unit-price rate."
            )
        if field == "discount_percent":
            cfg_disc = _format_raw_field_value(
                ex.get("configured_value"), "discount_percent", curr, "configured"
            )
            return (
                f"Contract document {doc_id} does not explicitly state a discount percentage "
                f"for {sku}{period_span} (billing setup is configured at {cfg_disc}). "
                "Confirm the contractual discount so full-term variance can be calculated."
            )
        return (
            f"Contract {_humanize_field_name(field).lower()} for {sku}{period_span} "
            "requires confirmation before automated variance calculation can complete."
        )

    exp_fmt = _format_raw_field_value(
        ex.get("expected_value"),
        field,
        curr,
        "contract",
        ex=ex,
        finding_exp=finding_exp,
    )
    orig_raw = (
        ex.get("original_configured_value")
        if ex.get("pipeline_state") == "resolved_by_remediation"
        else ex.get("configured_value")
    )
    cfg_fmt = _format_raw_field_value(
        orig_raw,
        field,
        curr,
        "configured",
        ex=ex,
        finding_exp=finding_exp,
    )

    if cat == "recurring_mismatch":
        if field == "coverage":
            if ex.get("expected_value") == "missing" and orig_raw == "present":
                return (
                    f"Billing setup includes an active recurring charge for {sku}"
                    f"{period_span}, where no active contractual coverage applies."
                )
            if ex.get("expected_value") == "present" and orig_raw == "missing":
                return (
                    f"Contract requires active billing for {sku}{period_span}, "
                    "but no matching recurring item is configured in billing setup."
                )
        if field == "customer_name":
            return (
                f"Order form {doc_id} identifies the customer as {exp_fmt}, "
                f"whereas billing setup is configured under {cfg_fmt}."
            )
        if field == "billing_frequency":
            return (
                f"Contract specifies {exp_fmt.lower()} billing for {sku}{period_span}, "
                f"whereas billing setup is configured on a {cfg_fmt.lower()} schedule."
            )
        return (
            f"Contract specifies {_humanize_field_name(field).lower()} of {exp_fmt} "
            f"for {sku}{period_span}, whereas billing setup is configured at {cfg_fmt}."
        )

    # one_time_mismatch
    ot_parts = _parse_one_time_exception_parts(ex)
    if ot_parts:
        kind, desc, ot_field = ot_parts
        kind_lbl = "one-time credit" if kind == "credit" else "one-time fee"
        if ot_field == "coverage":
            if ex.get("expected_value") == "present" and orig_raw == "missing":
                return (
                    f"Contract includes a {kind_lbl} ({desc}) of {exp_fmt} "
                    "that is missing from configured billing items."
                )
            if ex.get("expected_value") == "missing" and orig_raw == "present":
                return (
                    f"Configured billing includes an unexpected {kind_lbl} ({desc}) "
                    "not found in the executed contract."
                )
        return (
            f"Contract specifies {exp_fmt} for {kind_lbl} ({desc}), "
            f"whereas billing setup is configured as {cfg_fmt}."
        )
    return "Discrepancy detected between executed contract and configured billing item."


def _build_exception_impact_summary(
    ex: dict, fam: dict, bundle=None
) -> dict[str, str]:
    """Derive prominent financial impact summary and calculation explanation from underlying data.

    Distinguishes first-period billing timing impact (``first_period_cadence``) from
    full-term contractual overbilling/underbilling, and never invents naive formulas.
    """
    finding_exp = _find_matching_exposure(ex, bundle)
    curr = ex.get("currency") or fam.get("currency") or "USD"
    sym = "€" if curr == "EUR" else "$"
    cat = ex["category"]
    basis = ex.get("exposure_basis")
    raw_var = ex.get("variance_amount")

    if cat == "evidence_gate_hold":
        return {
            "heading": "Modeled financial impact",
            "amount": "Not yet compared",
            "classification": "Comparison blocked by insufficient evidence",
            "explanation": (
                "Automated billing comparison has not completed for this contract family. "
                "Verify the highlighted quote on the PDF to calculate financial exposure."
            ),
        }

    if (
        cat == "term_ambiguity_review"
        or basis == "unknown"
        or raw_var in (None, "")
    ):
        if (ex.get("exception_key") or "").endswith(
            "|amendment_billing_frequency"
        ):
            reason = (
                "Billing schedule alignment cannot be confirmed automatically until you "
                "verify whether the amendment changed billing frequency or quoted a monthly unit rate."
            )
        elif (ex.get("field_name") or "") == "discount_percent":
            reason = (
                "Contractual discount percentage is unstated; confirm the applicable "
                "discount so segment variance can be calculated."
            )
        elif cat in ("recurring_mismatch", "one_time_mismatch"):
            reason = (
                "A billing discrepancy was identified, but an unconfirmed contract term "
                "(such as an unstated discount or mismatched currency) prevents computing exact dollar variance."
            )
        else:
            reason = "Resolve this contract term review to complete variance quantification."
        return {
            "heading": "Modeled financial impact",
            "amount": "Unquantified",
            "classification": "Unquantified exposure",
            "explanation": reason,
        }

    dec = Decimal(str(raw_var))
    if dec > ZERO:
        signed_amt = f"+{sym}{dec:,.2f}"
    elif dec < ZERO:
        signed_amt = f"-{sym}{abs(dec):,.2f}"
    else:
        signed_amt = f"{sym}0.00"

    if basis == "first_period_cadence":
        parts: list[str] = []
        if dec > ZERO:
            parts.append(
                f"Configured first-period charge exceeds the expected contractual charge by {sym}{dec:,.2f}."
            )
        elif dec < ZERO:
            parts.append(
                f"Configured first-period charge is {sym}{abs(dec):,.2f} lower than the expected contractual charge."
            )
        else:
            parts.append(
                "Configured and contractual first-period charges match."
            )

        if (
            finding_exp is not None
            and finding_exp.expected_amount is not None
            and finding_exp.actual_amount is not None
        ):
            exp_freq = str(ex.get("expected_value") or "").strip().lower()
            cfg_freq = str(ex.get("configured_value") or "").strip().lower()
            parts.append(
                f"Derived from the first billing period: contractual {exp_freq} charge of "
                f"{sym}{finding_exp.expected_amount:,.2f} versus configured {cfg_freq} charge of "
                f"{sym}{finding_exp.actual_amount:,.2f}."
            )

        # Only state full-term contractual charges remain unchanged when the completed calculation supports it.
        cmp_done = bool(fam.get("comparison_completed", 0))
        unquant_zero = int(fam.get("unquantified_finding_count", 0)) == 0
        fam_charge = Decimal(str(fam.get("charge_exposure", "0.00")))
        fam_net = Decimal(str(fam.get("net_charge_variance", "0.00")))
        rep = getattr(bundle, "report", None) if bundle is not None else None
        report_clean = rep is None or (
            rep.status == "evaluated" and not rep.skipped_recurring_fields
        )

        if (
            cmp_done
            and unquant_zero
            and fam_charge == ZERO
            and fam_net == ZERO
            and report_clean
        ):
            parts.append(
                f"Total contractual charges across the full term remain unchanged ({sym}0.00 full-term charge variance)."
            )
        elif fam_charge > ZERO:
            parts.append(
                f"This measures first-period billing timing only and is kept separate from the family's {sym}{fam_charge:,.2f} full-term charge exposure."
            )
        elif not cmp_done or not unquant_zero or not report_clean:
            parts.append(
                "This measures first-period billing timing only; full-term charge impact cannot be confirmed unchanged while other items remain unquantified."
            )

        return {
            "heading": "First-period billing timing impact",
            "amount": signed_amt,
            "classification": "First-period billing timing difference",
            "explanation": " ".join(parts),
        }

    # segment_accrual or one_time_amount (full-term charge variance)
    direction = (
        "Potential overbilling"
        if dec > ZERO
        else ("Potential underbilling" if dec < ZERO else "No charge variance")
    )
    heading = (
        "Modeled full-term variance"
        if basis == "segment_accrual"
        else "Modeled one-time variance"
    )

    if (
        finding_exp is not None
        and finding_exp.expected_amount is not None
        and finding_exp.actual_amount is not None
    ):
        if basis == "segment_accrual":
            span = (
                f" across {ex['period_start']} to {ex['period_end']}"
                if ex.get("period_start") and ex.get("period_end")
                else ""
            )
            if dec > ZERO:
                expl = (
                    f"Configured billing accrues {sym}{finding_exp.actual_amount:,.2f} versus "
                    f"{sym}{finding_exp.expected_amount:,.2f} expected under the contract{span}, "
                    f"resulting in {sym}{dec:,.2f} of potential overbilling."
                )
            elif dec < ZERO:
                expl = (
                    f"Configured billing accrues {sym}{finding_exp.actual_amount:,.2f} versus "
                    f"{sym}{finding_exp.expected_amount:,.2f} expected under the contract{span}, "
                    f"resulting in {sym}{abs(dec):,.2f} of potential underbilling."
                )
            else:
                expl = f"Configured and contractual accrued charges both equal {sym}{finding_exp.expected_amount:,.2f}{span}."
        else:
            exp_net = _fmt_currency_amount(finding_exp.expected_amount, curr)
            act_net = _fmt_currency_amount(finding_exp.actual_amount, curr)
            if dec > ZERO:
                expl = (
                    f"Configured billing ({act_net}) exceeds the contractual net item ({exp_net}) "
                    f"by {sym}{dec:,.2f}, resulting in potential overbilling."
                )
            elif dec < ZERO:
                expl = (
                    f"Configured billing ({act_net}) is {sym}{abs(dec):,.2f} lower than the contractual "
                    f"net item ({exp_net}), resulting in potential underbilling."
                )
            else:
                expl = f"Configured and contractual one-time amounts match ({exp_net})."
    else:
        if dec > ZERO:
            expl = f"Modeled discrepancy of {sym}{dec:,.2f} in potential overbilling."
        elif dec < ZERO:
            expl = f"Modeled discrepancy of {sym}{abs(dec):,.2f} in potential underbilling."
        else:
            expl = "No modeled charge variance."

    return {
        "heading": heading,
        "amount": signed_amt,
        "classification": direction,
        "explanation": expl,
    }


def _get_store() -> ControlReviewStore:
    db_path = os.environ.get(
        "CONTRACT_BILLING_DB_PATH", "results/control_reviews.db"
    )
    data_dir = os.environ.get("CONTRACT_BILLING_DATA_DIR", "data")
    results_dir = os.environ.get(
        "CONTRACT_BILLING_RESULTS_DIR", "results/extractions"
    )
    store = ControlReviewStore(
        db_path=db_path,
        data_dir=data_dir,
        results_dir=results_dir if Path(results_dir).exists() else None,
    )
    if not store.list_families():
        store.sync_all_families(actor="system")
    return store


def _rows_to_csv_bytes(rows: list[dict]) -> bytes:
    if not rows:
        return b""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _render_sidebar(
    store: ControlReviewStore,
) -> tuple[str, str, str, str, str]:
    nav_labels = {
        "overview": "Overview",
        "review_queue": "Review queue",
        "audit_history": "Audit history",
    }
    st.session_state.setdefault("sidebar_nav_page", "overview")
    st.session_state.setdefault("filter_search_query", "")
    st.session_state.setdefault("filter_review_status", "action_needed")
    st.session_state.setdefault("filter_currency", "ALL")
    st.session_state.setdefault("reviewer_name", "")

    pending_page = st.session_state.pop("_pending_nav_page", None)
    if pending_page in nav_labels:
        st.session_state["sidebar_nav_page"] = pending_page

    st.sidebar.markdown("### Navigation")
    page = st.sidebar.radio(
        "Navigation",
        options=["overview", "review_queue", "audit_history"],
        format_func=lambda k: nav_labels[k],
        label_visibility="collapsed",
        key="sidebar_nav_page",
    )

    st.sidebar.divider()
    st.sidebar.markdown("### Filters")
    search_query = st.sidebar.text_input(
        "Search customer",
        placeholder="e.g. Sagebrush or F008",
        help="Filter by customer name or contract family ID.",
        key="filter_search_query",
    )
    queue_filter = st.sidebar.selectbox(
        "Review status",
        options=[
            "action_needed",
            "all",
            "blocked_evidence",
            "open_exceptions",
            "held_for_remediation",
            "pending_approval",
            "ready_for_release",
            "released_to_billing",
        ],
        format_func=lambda k: (
            "Action needed"
            if k == "action_needed"
            else ("All families" if k == "all" else STATUS_LABELS[k])
        ),
        key="filter_review_status",
    )
    currency_filter = st.sidebar.selectbox(
        "Currency",
        options=["ALL", "USD", "EUR"],
        key="filter_currency",
    )

    st.sidebar.divider()
    st.sidebar.markdown("### Reviewer")
    reviewer = st.sidebar.text_input(
        "Reviewer name",
        placeholder="e.g. J. Alvarez",
        help="Required to record exception decisions, variance approvals, overrides, and billing release sign-offs.",
        key="reviewer_name",
    )

    st.sidebar.divider()
    st.sidebar.markdown("### System")
    if st.sidebar.button("Refresh data", width="stretch"):
        synced = store.sync_all_families(
            actor=reviewer.strip() or "system", use_active_snapshot=True
        )
        st.sidebar.success(f"Refreshed {synced} families against active snapshot.")
        st.rerun()

    with st.sidebar.expander("Import setup snapshot"):
        up_setup = st.file_uploader(
            "Updated billing_setup.csv",
            type=["csv"],
            key="upload_billing_setup_csv",
        )
        up_ot = st.file_uploader(
            "Updated billing_one_time_items.csv",
            type=["csv"],
            key="upload_one_time_csv",
        )
        if st.button(
            "Import snapshot & re-run",
            type="primary",
            width="stretch",
        ):
            try:
                setup_txt = (
                    up_setup.getvalue().decode("utf-8")
                    if up_setup is not None
                    else None
                )
                ot_txt = (
                    up_ot.getvalue().decode("utf-8")
                    if up_ot is not None
                    else None
                )
                res = store.import_setup_snapshot(
                    setup_csv_text=setup_txt,
                    one_time_csv_text=ot_txt,
                    actor=reviewer.strip() or "system",
                )
                rem_n = len(res["remediated_exceptions"])
                st.sidebar.success(
                    f"Imported `{res['snapshot_id']}` (Run #{res['run_id']}); "
                    f"verified {rem_n} remediated mismatch(es)."
                )
                st.rerun()
            except ValueError as err:
                st.sidebar.error(str(err))

    with st.sidebar.expander("System information"):
        active_snap = store.get_active_snapshot()
        if active_snap:
            st.caption(
                f"**Active snapshot:** `{active_snap['snapshot_id']}` "
                f"(Run `#{active_snap['latest_run_id']}`)\n\n"
                f"**Source:** `{active_snap['source_label']}`\n\n"
                f"**Approval threshold:** `${store.approval_threshold:,.2f}`"
            )
        st.caption(f"**SQLite database:** `{store.db_path}`")

    return page, reviewer, queue_filter, currency_filter, search_query


def _render_portfolio_strip(summary: dict) -> None:
    counts = summary["status_counts"]
    exp_counts = summary.get("exposure_state_counts", {})
    exposure = summary["open_exposure_by_currency"]
    controlled = summary["controlled_exposure_by_currency"]

    blocked_cmp = exp_counts.get(
        "comparison_blocked", counts.get("blocked_evidence", 0)
    )
    unquant_fams = exp_counts.get("unquantified", 0) + exp_counts.get(
        "partially_quantified", 0
    )

    st.subheader("Portfolio-wide summary")
    st.caption(
        f"Unfiltered totals across all {summary['total_families']} contract families in active snapshot "
        f"({blocked_cmp} blocked prior to billing comparison · {unquant_fams} with unquantified items not yet included in exposure totals)."
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "Evidence blocked",
        counts.get("blocked_evidence", 0),
        help="Families held prior to billing comparison due to an unverified contract quote.",
    )
    c2.metric(
        "Open exceptions",
        counts.get("open_exceptions", 0),
        help="Families with pending billing variances or contract term reviews.",
    )
    c3.metric(
        "Billing holds",
        counts.get("held_for_remediation", 0),
        help="Families held pending a corrected billing setup snapshot.",
    )
    c4.metric(
        "Pending approval",
        counts.get("pending_approval", 0),
        help="Accepted variances awaiting second-person controller approval.",
    )

    c5, c6, c7, c8 = st.columns(4)
    c5.metric(
        "Ready for release",
        counts.get("ready_for_release", 0),
        help="All checks, remediations, and approvals complete.",
    )
    c6.metric(
        "Released",
        counts.get("released_to_billing", 0),
        help="Formally signed off and released to invoicing.",
    )
    c7.metric(
        "Quantified open exposure · USD",
        f"${exposure.get('USD', Decimal('0.00')):,.2f}",
        help=(
            f"Quantified open USD charge exposure (${controlled.get('USD', Decimal('0.00')):,.2f} controlled). "
            "Excludes unquantified items and families blocked prior to comparison."
        ),
    )
    c8.metric(
        "Quantified open exposure · EUR",
        f"€{exposure.get('EUR', Decimal('0.00')):,.2f}",
        help=(
            f"Quantified open EUR charge exposure (€{controlled.get('EUR', Decimal('0.00')):,.2f} controlled). "
            "Excludes unquantified items and families blocked prior to comparison."
        ),
    )


def _unresolved_count(fam: dict) -> int:
    return (
        fam["open_blocker_count"]
        + fam["open_mismatch_count"]
        + fam["open_review_count"]
        + fam.get("held_remediation_count", 0)
        + fam.get("pending_approval_count", 0)
    )


def _count_phrase(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _join_clauses(parts: list[str]) -> str:
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return f"{', '.join(parts[:-1])}, and {parts[-1]}"


def _format_family_selector_option(fam: dict) -> str:
    """Concise selector label prioritizing family ID, customer name, and unresolved count."""
    open_total = _unresolved_count(fam)
    if open_total > 0:
        issue_txt = _count_phrase(
            open_total, "unresolved issue", "unresolved issues"
        )
        return f"{fam['family_id']} — {fam['customer_name']} · {issue_txt}"
    if fam["control_status"] == "released_to_billing":
        return f"{fam['family_id']} — {fam['customer_name']} · Released"
    return f"{fam['family_id']} — {fam['customer_name']}"


def _status_badge_markdown(status: str) -> str:
    color = STATUS_BADGE_COLORS.get(status, "gray")
    label = STATUS_LABELS.get(status, status)
    return f":{color}-badge[{label}]"


def _build_family_gate_message(fam: dict) -> str:
    """Build a concise, dynamic reviewer action message omitting zero-count categories."""
    status = fam["control_status"]
    blockers = int(fam.get("open_blocker_count", 0))
    mismatches = int(fam.get("open_mismatch_count", 0))
    reviews = int(fam.get("open_review_count", 0))
    holds = int(fam.get("held_remediation_count", 0))
    approvals = int(fam.get("pending_approval_count", 0))

    if status == "ready_for_release":
        return "Ready for release — All billing checks, remediations, and approvals are complete."

    if status == "released_to_billing":
        released_by = fam.get("released_by") or "controller"
        return f"Released to billing — Authorized by {released_by}."

    if status == "blocked_evidence":
        quote_phrase = _count_phrase(
            blockers, "unverified contract quote", "unverified contract quotes"
        )
        return f"Billing blocked — Verify {quote_phrase} to complete billing comparison."

    if status == "pending_approval":
        app_phrase = _count_phrase(
            approvals, "accepted variance", "accepted variances"
        )
        return f"Pending approval — A distinct controller must approve {app_phrase} before release."

    if status == "held_for_remediation":
        if classify_family_exposure(fam) == "comparison_blocked":
            hold_phrase = _count_phrase(
                holds, "contract evidence hold", "contract evidence holds"
            )
            return f"Billing hold — Resolve {hold_phrase} before billing comparison and release."
        parts = []
        if holds > 0:
            parts.append(
                _count_phrase(holds, "held billing item", "held billing items")
            )
        if approvals > 0:
            parts.append(
                _count_phrase(
                    approvals,
                    "pending variance approval",
                    "pending variance approvals",
                )
            )
        target = _join_clauses(parts) or "held billing setup items"
        return f"Billing hold — Import a corrected setup snapshot to verify {target} before release."

    # open_exceptions: list only categories with non-zero counts.
    parts = []
    if blockers > 0:
        parts.append(
            _count_phrase(
                blockers,
                "unverified contract quote",
                "unverified contract quotes",
            )
        )
    if mismatches > 0:
        parts.append(
            _count_phrase(
                mismatches,
                "open billing discrepancy",
                "open billing discrepancies",
            )
        )
    if reviews > 0:
        parts.append(
            _count_phrase(
                reviews, "contract term review", "contract term reviews"
            )
        )
    if holds > 0:
        parts.append(
            _count_phrase(holds, "billing hold", "billing holds")
        )
    if approvals > 0:
        parts.append(
            _count_phrase(
                approvals,
                "pending variance approval",
                "pending variance approvals",
            )
        )
    summary = _join_clauses(parts) or "open discrepancies"
    return f"Release blocked — Resolve {summary} before release."


def _filter_families(
    families: list[dict],
    queue_filter: str,
    currency_filter: str,
    search_query: str,
) -> list[dict]:
    filtered = []
    q = search_query.strip().lower()
    for fam in families:
        if queue_filter == "action_needed":
            if fam["control_status"] not in (
                "blocked_evidence",
                "open_exceptions",
                "held_for_remediation",
                "pending_approval",
            ):
                continue
        elif queue_filter != "all" and fam["control_status"] != queue_filter:
            continue

        if currency_filter != "ALL" and fam["currency"] != currency_filter:
            continue

        if (
            q
            and q not in fam["family_id"].lower()
            and q not in fam["customer_name"].lower()
        ):
            continue

        filtered.append(fam)

    filtered.sort(
        key=lambda f: (
            STATUS_PRIORITY.get(f["control_status"], 9),
            -Decimal(f["charge_exposure"]),
            -Decimal(f.get("cadence_exposure", "0.00")),
            f["family_id"],
        )
    )
    return filtered


def _extract_selected_row_index(df_state: object) -> int | None:
    if not isinstance(df_state, dict):
        return None
    selection = df_state.get("selection")
    if not isinstance(selection, dict):
        return None
    rows = selection.get("rows")
    if isinstance(rows, list) and rows and isinstance(rows[0], int):
        return rows[0]
    return None


def _build_currency_overview_df(currency_families: list[dict]) -> pd.DataFrame:
    """Build a single-currency overview DataFrame with numeric float64 columns for sorting."""
    columns = [
        "Family",
        "Customer",
        "Review status",
        "Exposure status",
        "Open items",
        "Charge exposure",
        "Net variance",
        "1st-period cadence",
    ]
    rows = []
    for fam in currency_families:
        charge_num, net_num, cadence_num = _family_numeric_amounts(fam)
        rows.append(
            {
                "Family": fam["family_id"],
                "Customer": fam["customer_name"],
                "Review status": STATUS_LABELS[fam["control_status"]],
                "Exposure status": _family_exposure_label(fam),
                "Open items": int(_unresolved_count(fam)),
                "Charge exposure": charge_num,
                "Net variance": net_num,
                "1st-period cadence": cadence_num,
            }
        )
    df = pd.DataFrame(rows, columns=columns)
    df["Open items"] = pd.to_numeric(df["Open items"], errors="coerce").fillna(0).astype("int64")
    for num_col in ("Charge exposure", "Net variance", "1st-period cadence"):
        df[num_col] = pd.to_numeric(df[num_col], errors="coerce").astype(
            "float64"
        )
    return df


def _overview_column_config(currency: str) -> dict:
    sym = "€" if currency == "EUR" else "$"
    return {
        "Family": st.column_config.TextColumn("Family", width="small"),
        "Customer": st.column_config.TextColumn("Customer", width="medium"),
        "Review status": st.column_config.TextColumn(
            "Review status", width="medium"
        ),
        "Exposure status": st.column_config.TextColumn(
            "Exposure status", width="large"
        ),
        "Open items": st.column_config.NumberColumn(
            "Open items", format="%d", width="small"
        ),
        "Charge exposure": st.column_config.NumberColumn(
            f"Charge exposure ({currency})",
            format=f"{sym}%,.2f",
            help="Quantified contract-term charge variance. Blank when comparison is blocked or exposure is unquantified.",
        ),
        "Net variance": st.column_config.NumberColumn(
            f"Net variance ({currency})",
            format=f"{sym}%,.2f",
            help="Configured minus expected charges (+ overbilling, - underbilling). Blank when unquantified or blocked.",
        ),
        "1st-period cadence": st.column_config.NumberColumn(
            f"1st-period cadence ({currency})",
            format=f"{sym}%,.2f",
            help="First-invoice timing difference from billing frequency mismatches. Blank when unquantified or blocked.",
        ),
    }


def _render_overview_table(
    families: list[dict],
    queue_filter: str,
    currency_filter: str,
    search_query: str,
) -> None:
    total_count = len(families)
    usd_total = sum(1 for f in families if f["currency"] == "USD")
    eur_total = sum(1 for f in families if f["currency"] == "EUR")

    filtered = _filter_families(
        families, queue_filter, currency_filter, search_query
    )
    usd_filtered = [f for f in filtered if f["currency"] == "USD"]
    eur_filtered = [f for f in filtered if f["currency"] == "EUR"]

    st.subheader("Filtered contract families")
    if currency_filter == "ALL":
        st.caption(
            f"Showing {len(filtered)} of {total_count} portfolio contract families matching active filters "
            f"({len(usd_filtered)} of {usd_total} USD · {len(eur_filtered)} of {eur_total} EUR)."
        )
    else:
        curr_total = usd_total if currency_filter == "USD" else eur_total
        st.caption(
            f"Showing {len(filtered)} of {total_count} portfolio contract families "
            f"({len(filtered)} of {curr_total} {currency_filter} families matching active filters)."
        )

    if not filtered:
        st.info("No contract families match the active sidebar filters.")
        return

    # Sync single-row dataframe clicks with the active contract family selection.
    for curr_code, curr_list, df_key, prev_key in (
        ("USD", usd_filtered, "overview_df_usd", "_prev_overview_row_usd"),
        ("EUR", eur_filtered, "overview_df_eur", "_prev_overview_row_eur"),
    ):
        row_idx = _extract_selected_row_index(st.session_state.get(df_key))
        prev_idx = st.session_state.get(prev_key)
        if row_idx != prev_idx:
            st.session_state[prev_key] = row_idx
            if row_idx is not None and 0 <= row_idx < len(curr_list):
                clicked_fid = curr_list[row_idx]["family_id"]
                st.session_state["selected_family_id"] = clicked_fid
                st.session_state["overview_family_select"] = clicked_fid

    filtered_ids = [f["family_id"] for f in filtered]
    by_id = {f["family_id"]: f for f in filtered}
    prev_selected = st.session_state.get("selected_family_id")
    default_fid = (
        prev_selected if prev_selected in by_id else filtered_ids[0]
    )
    if st.session_state.get("overview_family_select") not in by_id:
        st.session_state["overview_family_select"] = default_fid

    col_pick, col_nav = st.columns([3, 1], vertical_alignment="bottom")
    chosen_fid = col_pick.selectbox(
        "Select contract family to open in Review queue",
        options=filtered_ids,
        format_func=lambda fid: _format_family_selector_option(by_id[fid]),
        key="overview_family_select",
    )
    st.session_state["selected_family_id"] = chosen_fid

    if col_nav.button(
        "Open in Review queue",
        type="primary",
        width="stretch",
        key="overview_open_review_queue_btn",
    ):
        st.session_state["selected_family_id"] = chosen_fid
        st.session_state["_sync_queue_selection"] = True
        st.session_state["_pending_nav_page"] = "review_queue"
        st.rerun()

    if currency_filter in ("ALL", "USD") and usd_filtered:
        st.markdown(
            f"#### USD contract families ({len(usd_filtered)} of {usd_total})"
        )
        st.dataframe(
            _build_currency_overview_df(usd_filtered),
            width="stretch",
            hide_index=True,
            column_config=_overview_column_config("USD"),
            on_select="rerun",
            selection_mode="single-row",
            key="overview_df_usd",
        )

    if currency_filter in ("ALL", "EUR") and eur_filtered:
        st.markdown(
            f"#### EUR contract families ({len(eur_filtered)} of {eur_total})"
        )
        st.dataframe(
            _build_currency_overview_df(eur_filtered),
            width="stretch",
            hide_index=True,
            column_config=_overview_column_config("EUR"),
            on_select="rerun",
            selection_mode="single-row",
            key="overview_df_eur",
        )


def _select_family(
    families: list[dict],
    queue_filter: str,
    currency_filter: str,
    search_query: str,
) -> dict | None:
    filtered = _filter_families(
        families, queue_filter, currency_filter, search_query
    )
    if not filtered:
        st.info("No contract families match the active sidebar filters.")
        return None

    options = [f["family_id"] for f in filtered]
    by_id = {f["family_id"]: f for f in filtered}
    prev_selected = st.session_state.get("selected_family_id")
    initial_id = prev_selected if prev_selected in by_id else options[0]
    if (
        st.session_state.get("_sync_queue_selection")
        or st.session_state.get("review_queue_family_select") not in by_id
    ):
        st.session_state["review_queue_family_select"] = initial_id
        st.session_state.pop("_sync_queue_selection", None)

    chosen_id = st.selectbox(
        f"Contract family ({len(filtered)} of {len(families)} shown)",
        options=options,
        format_func=lambda fid: _format_family_selector_option(by_id[fid]),
        key="review_queue_family_select",
    )
    st.session_state["selected_family_id"] = chosen_id
    return by_id[chosen_id]


def _render_family_financial_metrics(fam: dict) -> None:
    """Render non-redundant family financial measurements based on calculation state."""
    exp_state = classify_family_exposure(fam)
    curr = fam["currency"]
    charge_dec = Decimal(str(fam.get("charge_exposure", "0.00")))
    net_dec = Decimal(str(fam.get("net_charge_variance", "0.00")))
    cad_dec = Decimal(str(fam.get("cadence_exposure", "0.00")))
    unquant_n = int(fam.get("unquantified_finding_count", 0))

    if exp_state == "comparison_blocked":
        m1, m2 = st.columns(2)
        m1.metric("Assessment completeness", "Comparison blocked")
        m2.metric("Financial exposure", "Not yet compared")
        return

    if exp_state == "unquantified":
        m1, m2 = st.columns(2)
        m1.metric("Assessment completeness", "Unquantified exposure")
        m2.metric(
            "Items pending term confirmation",
            _count_phrase(unquant_n, "item", "items"),
        )
        return

    if exp_state == "confirmed_zero":
        m1, m2 = st.columns(2)
        m1.metric(
            "Full-term charge exposure",
            _fmt_currency_amount(ZERO, curr),
        )
        m2.metric("Assessment completeness", "Confirmed zero exposure")
        return

    if exp_state == "partially_quantified":
        metrics: list[tuple[str, str]] = []
        if charge_dec > ZERO:
            metrics.append(
                (
                    "Quantified full-term exposure",
                    _fmt_currency_amount(charge_dec, curr),
                )
            )
            metrics.append(
                (
                    "Quantified net variance",
                    _fmt_signed_variance(net_dec, curr),
                )
            )
        if cad_dec > ZERO:
            metrics.append(
                (
                    "First-period billing timing impact",
                    _fmt_currency_amount(cad_dec, curr),
                )
            )
        metrics.append(
            (
                "Assessment completeness",
                f"Partially quantified ({_count_phrase(unquant_n, 'unquantified item', 'unquantified items')})",
            )
        )
        cols = st.columns(len(metrics))
        for col, (lbl, val) in zip(cols, metrics):
            col.metric(lbl, val)
        st.markdown(
            "*Partially quantified — confirm unstated contract terms below to complete full-term exposure.*"
        )
        return

    # exp_state == "quantified"
    if charge_dec == ZERO and cad_dec > ZERO:
        # Timing-only discrepancy (e.g., F002, F020): contrast first-period timing vs unchanged full-term total.
        m1, m2, m3 = st.columns(3)
        m1.metric(
            "First-period billing timing impact",
            _fmt_currency_amount(cad_dec, curr),
        )
        m2.metric(
            "Full-term charge exposure",
            f"{_fmt_currency_amount(ZERO, curr)} (Unchanged)",
        )
        m3.metric("Assessment completeness", "Complete (timing only)")
        return

    if charge_dec > ZERO and cad_dec == ZERO:
        m1, m2, m3 = st.columns(3)
        m1.metric(
            "Full-term charge exposure",
            _fmt_currency_amount(charge_dec, curr),
        )
        m2.metric(
            "Net charge variance",
            _fmt_signed_variance(net_dec, curr),
        )
        m3.metric("Assessment completeness", "Complete")
        return

    m1, m2, m3, m4 = st.columns(4)
    m1.metric(
        "Full-term charge exposure",
        _fmt_currency_amount(charge_dec, curr),
    )
    m2.metric(
        "Net charge variance",
        _fmt_signed_variance(net_dec, curr),
    )
    m3.metric(
        "First-period billing timing impact",
        _fmt_currency_amount(cad_dec, curr),
    )
    m4.metric("Assessment completeness", "Complete")


def _render_family_release_banner(
    store: ControlReviewStore,
    fam: dict,
    bundle,
    reviewer: str,
) -> None:
    status = fam["control_status"]
    open_total = _unresolved_count(fam)
    unresolved_txt = (
        "No unresolved findings"
        if open_total == 0
        else _count_phrase(
            open_total, "unresolved finding", "unresolved findings"
        )
    )
    gate_msg = _build_family_gate_message(fam)

    with st.container(border=True):
        col_info, col_gate = st.columns([3, 2], gap="large")
        with col_info:
            st.markdown(f"### {fam['customer_name']}")
            st.markdown(
                f"{_status_badge_markdown(status)} &nbsp;·&nbsp; "
                f"**{fam['family_id']}:** {fam['currency']} &nbsp;·&nbsp; "
                f"**{unresolved_txt}**"
            )
            _render_family_financial_metrics(fam)

        with col_gate:
            if status == "ready_for_release":
                st.info(gate_msg)
                with st.form(key=f"release_form_{fam['family_id']}"):
                    release_note = st.text_input(
                        "Controller sign-off note",
                        placeholder="e.g. Verified contract terms and setup snapshot; approved for invoicing.",
                    )
                    submitted = st.form_submit_button(
                        "Authorize & Release Family to Billing",
                        type="primary",
                        width="stretch",
                    )
                    if submitted:
                        try:
                            store.sign_off_family_release(
                                family_id=fam["family_id"],
                                reviewer=reviewer,
                                release_note=release_note,
                            )
                            st.toast(
                                f"Released {fam['family_id']} to billing.",
                                icon="✅",
                            )
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))

            elif status == "released_to_billing":
                st.success(
                    f"{gate_msg}\n\n> {fam['release_note']}"
                    if fam.get("release_note")
                    else gate_msg
                )
                with st.expander("Revoke billing release"):
                    revoke_reason = st.text_input(
                        "Revocation reason",
                        key=f"revoke_reason_{fam['family_id']}",
                        placeholder="Reason for reopening billing review",
                    )
                    if st.button(
                        "Revoke Billing Release",
                        key=f"revoke_btn_{fam['family_id']}",
                    ):
                        try:
                            store.revoke_family_release(
                                fam["family_id"], reviewer, revoke_reason
                            )
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
            else:
                st.warning(gate_msg)

        with st.expander("Technical & calculation details"):
            docs_chain = " → ".join(
                f"{d['doc_id']} ({DOCUMENT_TYPE_LABELS.get(d['document_type'], d['document_type'])}, {d['language'].upper()})"
                for d in bundle.document_rows
            )
            t1, t2 = st.columns(2)
            with t1:
                st.caption(
                    f"**Contract document chain:** {docs_chain}\n\n"
                    f"**Active setup snapshot:** `{fam['current_snapshot_id']}` "
                    f"(Reconciliation run `#{fam['current_run_id']}`)\n\n"
                    f"**SQLite database:** `{store.db_path}`"
                )
                if fam.get("released_at"):
                    st.caption(
                        f"**Release record:** `{fam.get('released_by')}` at `{fam['released_at']}` "
                        f"(Snapshot `{fam.get('released_snapshot_id')}`, Run `#{fam.get('released_run_id')}`)"
                    )
            with t2:
                skipped_txt = (
                    ", ".join(bundle.report.skipped_recurring_fields)
                    if bundle.report is not None
                    and bundle.report.skipped_recurring_fields
                    else "None"
                )
                st.caption(
                    f"**Assessment state:** `{classify_family_exposure(fam)}` "
                    f"(`comparison_completed={bool(fam.get('comparison_completed', 1))}`, "
                    f"`unquantified_finding_count={fam.get('unquantified_finding_count', 0)}`)\n\n"
                    f"**Raw Decimal totals ({fam['currency']}):** "
                    f"full-term charge exposure `{fam['charge_exposure']}` · "
                    f"net charge variance `{fam['net_charge_variance']}` · "
                    f"first-period cadence exposure `{fam['cadence_exposure']}`\n\n"
                    f"**Approval threshold:** `${store.approval_threshold:,.2f}` · "
                    f"**Skipped recurring fields:** `{skipped_txt}`"
                )


def _render_exception_workbench(
    store: ControlReviewStore,
    fam: dict,
    bundle,
    reviewer: str,
) -> None:
    exceptions = store.list_exceptions(
        family_id=fam["family_id"],
        include_resolved_by_override=True,
        include_resolved_by_remediation=True,
    )
    if not exceptions:
        st.info(
            "No billing discrepancies or unverified contract quotes detected on this family. "
            "All contractual quotes are verified and configured billing items match reconstructed terms."
        )
        return

    ex_exposures = {
        ex["exception_key"]: _find_matching_exposure(ex, bundle)
        for ex in exceptions
    }

    summary_rows = []
    for ex in exceptions:
        f_exp = ex_exposures[ex["exception_key"]]
        summary_rows.append(
            {
                "Issue": _humanize_exception_title(ex),
                "Contract value": _format_exception_value(
                    ex, "contract", f_exp
                ),
                "Configured billing value": _format_exception_value(
                    ex, "configured", f_exp
                ),
                "Modeled variance": _format_exception_variance_cell(ex),
                "Review status": _exception_state_badge(ex),
            }
        )

    ex_by_key = {ex["exception_key"]: ex for ex in exceptions}
    ex_keys = list(ex_by_key.keys())
    state_key = f"selected_ex_{fam['family_id']}"
    df_key = f"ex_summary_df_{fam['family_id']}"
    prev_row_key = f"_prev_ex_row_{fam['family_id']}"

    clicked_row = _extract_selected_row_index(st.session_state.get(df_key))
    if clicked_row != st.session_state.get(prev_row_key):
        st.session_state[prev_row_key] = clicked_row
        if clicked_row is not None and 0 <= clicked_row < len(ex_keys):
            st.session_state[state_key] = ex_keys[clicked_row]

    st.dataframe(
        pd.DataFrame(summary_rows),
        width="stretch",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key=df_key,
    )

    prev_ex = st.session_state.get(state_key)
    default_ex_idx = ex_keys.index(prev_ex) if prev_ex in ex_by_key else 0

    chosen_ex_key = st.selectbox(
        "Select exception to review",
        options=ex_keys,
        index=default_ex_idx,
        format_func=lambda k: (
            f"{_humanize_exception_title(ex_by_key[k])} · "
            f"{_exception_state_badge(ex_by_key[k])}"
        ),
    )
    st.session_state[state_key] = chosen_ex_key
    ex = ex_by_key[chosen_ex_key]
    finding_exp = ex_exposures[chosen_ex_key]
    impact = _build_exception_impact_summary(ex, fam, bundle)

    left_col, right_col = st.columns([5, 6], gap="large")

    with left_col:
        with st.container(border=True):
            badge_color = _exception_badge_color(ex)
            badge_txt = _exception_state_badge(ex)
            cat_txt = CATEGORY_LABELS.get(ex["category"], "Review item")
            st.markdown(f"#### {_humanize_exception_title(ex)}")
            st.markdown(
                f":{badge_color}-badge[{badge_txt}] &nbsp;·&nbsp; {cat_txt}"
            )
            st.write(_humanize_exception_description(ex, finding_exp))

            c_exp, c_cfg = st.columns(2)
            with c_exp:
                with st.container(border=True):
                    st.caption("Contract value")
                    st.markdown(
                        f"**{_format_exception_value(ex, 'contract', finding_exp)}**"
                    )
            with c_cfg:
                with st.container(border=True):
                    st.caption("Configured billing value")
                    st.markdown(
                        f"**{_format_exception_value(ex, 'configured', finding_exp)}**"
                    )

            with st.container(border=True):
                st.caption(impact["heading"])
                st.markdown(
                    f"**{impact['amount']}** &nbsp;·&nbsp; {impact['classification']}"
                )
                st.caption(impact["explanation"])

            if ex["pipeline_state"] == "resolved_by_remediation":
                orig_fmt = _format_raw_field_value(
                    ex.get("original_configured_value"),
                    ex.get("field_name") or "",
                    ex.get("currency"),
                    "configured",
                    ex=ex,
                )
                corr_fmt = _format_raw_field_value(
                    ex.get("corrected_configured_value"),
                    ex.get("field_name") or "",
                    ex.get("currency"),
                    "configured",
                    ex=ex,
                )
                st.success(
                    f"Remediated and verified via billing setup snapshot ({orig_fmt} → {corr_fmt})."
                )

            if ex["decided_at"]:
                ticket_part = (
                    f" · Ticket: {ex['remediation_ticket']}"
                    if ex.get("remediation_ticket")
                    else ""
                )
                note_part = (
                    f"\n\n> {ex['decision_note']}"
                    if ex.get("decision_note")
                    else ""
                )
                st.info(
                    f"**Recorded decision:** {_exception_state_badge(ex)} "
                    f"by **{ex['reviewer'] or 'system'}**{ticket_part}{note_part}"
                )

            if ex.get("approved_at"):
                app_label = (
                    "Approved"
                    if ex.get("approval_status") == "approved"
                    else "Rejected"
                )
                st.info(
                    f"**Second-person approval ({app_label}):** "
                    f"by **{ex['approved_by']}**\n\n"
                    f"> {ex['approval_note']}"
                )

            st.divider()
            st.markdown("##### Review decision")

            # 1. Already resolved via refreshed setup snapshot
            if ex["pipeline_state"] == "resolved_by_remediation":
                st.caption(
                    "Resolved by a refreshed billing setup snapshot. "
                    "You may attach or update a ticket reference and verification note."
                )
                with st.form(key=f"rem_note_form_{ex['exception_key']}"):
                    ticket = st.text_input(
                        "Billing ticket reference (optional)",
                        value=ex["remediation_ticket"] or "",
                        placeholder="e.g. BILL-2041",
                    )
                    note = st.text_area(
                        "Verification note",
                        value=ex["decision_note"] or "",
                        placeholder="Confirmed updated billing setup matches executed contract.",
                    )
                    if st.form_submit_button(
                        "Save Verification Note", width="stretch"
                    ):
                        try:
                            store.record_exception_decision(
                                exception_key=ex["exception_key"],
                                disposition="remediated_verified",
                                reviewer=reviewer,
                                decision_note=note,
                                remediation_ticket=ticket,
                            )
                            st.toast("Saved verification note.", icon="✅")
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

            # 2. Already resolved via contract override
            elif ex["pipeline_state"] == "resolved_by_override":
                st.caption("Resolved via contract evidence review.")

            # 3. Contextual Evidence-Gate Adjudication
            elif (
                ex["category"] == "evidence_gate_hold"
                and ex["pipeline_state"] == "active"
                and ex["field_name"] != "schema_parse"
            ):
                st.caption(
                    "Inspect the highlighted PDF page on the right. If the quoted value "
                    "appears on the cited page (such as across a table header and cell), "
                    "verify it below to run billing comparison."
                )
                with st.form(key=f"verify_quote_form_{ex['exception_key']}"):
                    rationale = st.text_area(
                        "Verification note",
                        placeholder=(
                            f"Confirmed on {ex['doc_id']}: table value matches "
                            "contract terms despite multi-line layout."
                        ),
                    )
                    c_btn1, c_btn2 = st.columns(2)
                    verify_clicked = c_btn1.form_submit_button(
                        "Verify quote & run comparison",
                        type="primary",
                        width="stretch",
                    )
                    hold_clicked = c_btn2.form_submit_button(
                        "Place on billing hold",
                        width="stretch",
                    )
                    if verify_clicked:
                        try:
                            store.adjudicate_document_override(
                                family_id=fam["family_id"],
                                doc_id=ex["doc_id"],
                                action_type="verify_evidence_quote",
                                field_path=ex["field_name"],
                                reviewer=reviewer,
                                rationale=rationale,
                                exception_key=ex["exception_key"],
                            )
                            st.toast(
                                f"Verified quote on {ex['doc_id']} and ran billing comparison.",
                                icon="✅",
                            )
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))
                    elif hold_clicked:
                        try:
                            store.record_exception_decision(
                                exception_key=ex["exception_key"],
                                disposition="hold_billing_fix_setup",
                                reviewer=reviewer,
                                decision_note=rationale,
                            )
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

            # 4. Contextual Term-Ambiguity Adjudication (Amendment Cadence or Unstated 0% Discount)
            elif (
                ex["category"] == "term_ambiguity_review"
                and ex["pipeline_state"] == "active"
                and (
                    ex["exception_key"].endswith("|amendment_billing_frequency")
                    or (
                        ex["field_name"] == "discount_percent"
                        and ex["expected_value"] == "unstated (null)"
                    )
                )
            ):
                is_amd_freq = ex["exception_key"].endswith(
                    "|amendment_billing_frequency"
                )
                action_label = (
                    "Confirm order-form billing frequency"
                    if is_amd_freq
                    else "Confirm 0% contractual discount"
                )
                with st.form(key=f"term_override_form_{ex['exception_key']}"):
                    rationale = st.text_area(
                        "Review note",
                        value=ex["decision_note"] or "",
                        placeholder=(
                            "Reviewed contract clause: text states monthly unit rate, "
                            "not a change in billing frequency."
                            if is_amd_freq
                            else f"Reviewed {ex['doc_id']}: no discount granted on {ex['sku']} (0%)."
                        ),
                    )
                    c_b1, c_b2 = st.columns(2)
                    apply_override = c_b1.form_submit_button(
                        action_label,
                        type="primary",
                        width="stretch",
                    )
                    hold_btn = c_b2.form_submit_button(
                        "Place on billing hold",
                        width="stretch",
                    )
                    if apply_override:
                        try:
                            store.adjudicate_document_override(
                                family_id=fam["family_id"],
                                doc_id=ex["doc_id"],
                                action_type=(
                                    "clear_amendment_frequency"
                                    if is_amd_freq
                                    else "confirm_zero_discount"
                                ),
                                field_path=(
                                    "billing_frequency"
                                    if is_amd_freq
                                    else ex["sku"]
                                ),
                                reviewer=reviewer,
                                rationale=rationale,
                                exception_key=ex["exception_key"],
                            )
                            st.toast(
                                "Applied contract determination and updated variance calculation.",
                                icon="✅",
                            )
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))
                    elif hold_btn:
                        try:
                            store.record_exception_decision(
                                exception_key=ex["exception_key"],
                                disposition="hold_billing_fix_setup",
                                reviewer=reviewer,
                                decision_note=rationale,
                            )
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

            # 5. Active Setup Mismatches & General Reviews
            else:
                st.caption(
                    "Billing setup discrepancies cannot be manually marked remediated; "
                    "place on billing hold and import a corrected setup snapshot in the sidebar "
                    "to verify remediation. Variance exceptions of "
                    f"${store.approval_threshold:,.2f} or above (or unquantified) require second-person approval."
                )
                if ex["category"] in ("recurring_mismatch", "one_time_mismatch"):
                    disp_options = [
                        "hold_billing_fix_setup",
                        "accept_variance_exception",
                        "pending",
                    ]
                elif ex["category"] == "evidence_gate_hold":
                    disp_options = [
                        "hold_billing_fix_setup",
                        "pending",
                    ]
                else:
                    disp_options = [
                        "hold_billing_fix_setup",
                        "accept_variance_exception",
                        "confirmed_contract_term",
                        "pending",
                    ]

                curr_disp = (
                    ex["disposition"]
                    if ex["disposition"] in disp_options
                    and ex["disposition"] != "pending"
                    else "hold_billing_fix_setup"
                )
                with st.form(key=f"disp_form_{ex['exception_key']}"):
                    chosen_disp = st.selectbox(
                        "Control Disposition",
                        options=disp_options,
                        index=disp_options.index(curr_disp),
                        format_func=lambda d: DISPOSITION_LABELS[d],
                    )
                    ticket = st.text_input(
                        "Billing ticket reference (optional)",
                        value=ex["remediation_ticket"] or "",
                        placeholder="e.g. BILL-2041",
                    )
                    note = st.text_area(
                        "Decision rationale",
                        value=ex["decision_note"] or "",
                        placeholder=(
                            f"Confirmed configured billing disagrees with {ex['doc_id']}; "
                            "ticket issued to Billing Operations prior to first invoice."
                        ),
                    )
                    save_clicked = st.form_submit_button(
                        "Save Review Decision",
                        type="primary",
                        width="stretch",
                    )
                    if save_clicked:
                        try:
                            store.record_exception_decision(
                                exception_key=ex["exception_key"],
                                disposition=chosen_disp,  # type: ignore[arg-type]
                                reviewer=reviewer,
                                decision_note=note,
                                remediation_ticket=ticket,
                            )
                            st.toast("Saved review decision.", icon="✅")
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

                if ex.get("approval_status") == "pending_approval":
                    st.divider()
                    st.markdown("##### Second-person variance approval")
                    st.caption(
                        f"Submitted by **{ex['reviewer']}**. Must be approved by a distinct controller."
                    )
                    with st.form(key=f"var_approve_form_{ex['exception_key']}"):
                        app_note = st.text_area(
                            "Approver rationale",
                            placeholder="e.g. Approved commercial concession per signed CFO memo.",
                        )
                        ap_c1, ap_c2 = st.columns(2)
                        approve_btn = ap_c1.form_submit_button(
                            "Approve Variance Exception",
                            type="primary",
                            width="stretch",
                        )
                        reject_btn = ap_c2.form_submit_button(
                            "Reject — Return to Billing Hold",
                            width="stretch",
                        )
                        if approve_btn:
                            try:
                                store.approve_exception_variance(
                                    exception_key=ex["exception_key"],
                                    approver=reviewer,
                                    approval_note=app_note,
                                    decision="approved",
                                )
                                st.toast("Approved variance exception.", icon="✅")
                                st.rerun()
                            except ValueError as err:
                                st.error(str(err))
                        elif reject_btn:
                            try:
                                store.approve_exception_variance(
                                    exception_key=ex["exception_key"],
                                    approver=reviewer,
                                    approval_note=app_note,
                                    decision="rejected",
                                )
                                st.toast("Rejected variance; returned to billing hold.", icon="⚠️")
                                st.rerun()
                            except ValueError as err:
                                st.error(str(err))

            with st.expander("Technical & audit metadata"):
                orig_row = (
                    ex.get("original_setup_target_id")
                    or ex.get("setup_target_id")
                    or "—"
                )
                curr_row = ex.get("setup_target_id") or "—"
                corr_row = ex.get("corrected_setup_target_id") or "—"
                basis_raw = ex.get("exposure_basis") or "unknown"
                basis_lbl = EXPOSURE_BASIS_LABELS.get(basis_raw, basis_raw)
                st.caption(
                    f"**Exception key:** `{ex['exception_key']}`\n\n"
                    f"**Technical category / field:** `{ex['category']}` · `{ex['field_name']}` "
                    f"(SKU: `{ex.get('sku') or '—'}`, Document: `{ex.get('doc_id') or '—'}`)\n\n"
                    f"**Pipeline state / disposition:** `{ex['pipeline_state']}` · `{ex['disposition']}` "
                    f"(Approval: `{ex.get('approval_status')}`, required=`{ex.get('approval_required')}`)\n\n"
                    f"**Calculation basis:** {basis_lbl} (`{basis_raw}`) · "
                    f"Raw variance: `{ex.get('variance_amount') or 'None'}` · "
                    f"Raw exposure: `{ex.get('exposure_amount') or 'None'}` `{ex.get('currency') or ''}`\n\n"
                    f"**Setup row lineage:** original row `{orig_row}` (`{ex.get('original_configured_value') or '—'}`) "
                    f"@ `{ex['detected_snapshot_id']}` (Run `#{ex['detected_run_id']}`) → "
                    f"active row `{curr_row}` (`{ex.get('configured_value') or '—'}`) "
                    f"@ `{ex['last_seen_snapshot_id']}` (Run `#{ex['last_seen_run_id']}`)"
                    + (
                        f" → remediated row `{corr_row}` (`{ex.get('corrected_configured_value') or '—'}`) "
                        f"@ `{ex.get('resolved_snapshot_id')}` (Run `#{ex.get('resolved_run_id')}`)"
                        if ex.get("resolved_snapshot_id")
                        else ""
                    )
                    + (
                        f"\n\n**Reviewer / ticket / timestamps:** reviewer=`{ex.get('reviewer') or '—'}` "
                        f"at `{ex.get('decided_at') or '—'}` · ticket=`{ex.get('remediation_ticket') or '—'}` · "
                        f"approver=`{ex.get('approved_by') or '—'}` at `{ex.get('approved_at') or '—'}`"
                    )
                )

    with right_col:
        with st.container(border=True):
            st.markdown("#### Contract evidence & PDF page")
            citations = ex["evidence"]
            if citations:
                cit_rows = [
                    {
                        "Document": c.document_id,
                        "Contract field": _humanize_field_name(c.field),
                        "Page": c.page,
                        "Verification": PROVENANCE_LABELS.get(
                            c.status, c.status.replace("_", " ").capitalize()
                        ),
                        "Quoted text": c.quote,
                    }
                    for c in citations
                ]
                st.dataframe(
                    pd.DataFrame(cit_rows),
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.caption("No direct field quote attached; inspect family documents below.")

            doc_map = {d["doc_id"]: d for d in bundle.document_rows}
            doc_ids = list(doc_map.keys())
            default_doc = (
                citations[0].document_id
                if citations and citations[0].document_id in doc_map
                else (ex["doc_id"] if ex["doc_id"] in doc_map else doc_ids[0])
            )

            p_col1, p_col2 = st.columns([2, 1])
            selected_doc_id = p_col1.selectbox(
                "Contract PDF",
                options=doc_ids,
                index=doc_ids.index(default_doc),
                key=f"pdf_doc_{ex['exception_key']}",
            )
            max_pages = int(doc_map[selected_doc_id]["pages"])
            default_page = (
                citations[0].page
                if citations
                and citations[0].document_id == selected_doc_id
                and 1 <= citations[0].page <= max_pages
                else 1
            )
            selected_page = int(
                p_col2.number_input(
                    f"Page (1–{max_pages})",
                    min_value=1,
                    max_value=max_pages,
                    value=default_page,
                    step=1,
                    key=f"pdf_page_{ex['exception_key']}_{selected_doc_id}",
                )
            )

            quotes_on_page = [
                c.quote
                for c in citations
                if c.document_id == selected_doc_id and c.page == selected_page
            ]
            pdf_file = store.data_dir / doc_map[selected_doc_id]["file"]
            png_bytes, _, highlight_count = render_highlighted_pdf_page(
                pdf_file,
                page_number=selected_page,
                quotes=quotes_on_page,
                dpi=145,
            )
            st.caption(
                f"Viewing `{selected_doc_id}.pdf` (Page {selected_page} of {max_pages}) — "
                f"`{highlight_count}` evidence highlight box(es) rendered."
            )
            st.image(png_bytes, width="stretch")


def _render_reconciliation_tab(bundle) -> None:
    if bundle.report is None:
        st.warning(
            "Contract term reconstruction and schedule reconciliation are held until the "
            "unverified contract quote in Exceptions & evidence is reviewed."
        )
        st.markdown("##### Configured billing setup items")
        if bundle.configured_recurring_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_recurring_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured recurring setup rows for this family.")
        return

    rep = bundle.report
    if rep.status == "customer_mismatch":
        st.error(rep.status_reason)
    elif rep.status == "missing_setup":
        st.warning(rep.status_reason)
    records = [
        extraction_to_record(
            bundle.extractions_by_doc[d["doc_id"]],
            document_id=d["doc_id"],
            family_id=bundle.family_id,
        )
        for d in bundle.document_rows
    ]

    st.markdown("#### Effective-dated contract terms")
    term_rows = []
    for term in rep.terms:
        freq = frequency_for_term(term, records)
        term_rows.append(
            {
                "SKU": term.sku,
                "Start": term.start_date.isoformat(),
                "End": term.end_date.isoformat(),
                "Quantity": f"{term.quantity.value} ({term.quantity.source_document})",
                "Monthly unit price": f"{term.unit_price.value} ({term.unit_price.source_document})",
                "Discount": (
                    f"{term.discount_percent.value}%"
                    if term.discount_percent.value is not None
                    else "Not stated"
                ),
                "Discount end": (
                    str(term.discount_end_date.value)
                    if term.discount_end_date.value
                    else "—"
                ),
                "Billing frequency": (
                    freq.value.capitalize()
                    if freq.value
                    else f"Pending review ({freq.reason})"
                ),
            }
        )
    st.dataframe(pd.DataFrame(term_rows), width="stretch", hide_index=True)

    col_cfg1, col_cfg2 = st.columns([3, 2])
    with col_cfg1:
        st.markdown("#### Configured recurring billing items")
        if bundle.configured_recurring_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_recurring_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured recurring setup rows for this family.")
    with col_cfg2:
        st.markdown("#### Configured one-time items")
        if bundle.configured_one_time_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_one_time_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured one-time items for this family.")

    st.markdown("#### Period-by-period schedule reconciliation")
    exp_map: dict[tuple, list] = defaultdict(list)
    for ln in rep.expected_schedule.lines:
        exp_map[(ln.sku, ln.period_start, ln.period_end)].append(ln)

    cfg_map: dict[tuple, list] = defaultdict(list)
    for ln in rep.configured_recurring_schedule:
        cfg_map[(ln.sku, ln.period_start, ln.period_end)].append(ln)

    finding_map = {
        (sf.sku, sf.period_start, sf.period_end): sf
        for sf in rep.schedule_findings
    }
    all_keys = sorted(set(exp_map) | set(cfg_map) | set(finding_map))
    sched_rows = []
    for key in all_keys:
        sku, p_start, p_end = key
        exp_lns = exp_map.get(key, [])
        cfg_lns = cfg_map.get(key, [])
        sf = finding_map.get(key)
        if not exp_lns:
            exp_str = "Unscheduled"
        elif len(exp_lns) == 1:
            exp_str = f"{exp_lns[0].amount:.2f} {exp_lns[0].currency}"
        else:
            exp_str = " + ".join(f"{ln.amount:.2f} {ln.currency}" for ln in exp_lns)

        if not cfg_lns:
            cfg_str = "Missing"
        elif len(cfg_lns) == 1:
            cfg_str = f"{cfg_lns[0].amount:.2f} {cfg_lns[0].currency}"
        elif len({ln.currency for ln in cfg_lns}) == 1:
            cfg_str = (
                f"{sum(ln.amount for ln in cfg_lns):.2f} {cfg_lns[0].currency} "
                f"({len(cfg_lns)} lines)"
            )
        else:
            cfg_str = " + ".join(f"{ln.amount:.2f} {ln.currency}" for ln in cfg_lns)

        sched_rows.append(
            {
                "SKU": sku,
                "Period Start": p_start.isoformat(),
                "Period End": p_end.isoformat(),
                "Expected Charge": exp_str,
                "Configured Charge": cfg_str,
                "Status": SCHEDULE_STATUS_LABELS.get(
                    sf.status if sf is not None else "matched",
                    (sf.status if sf is not None else "matched")
                    .replace("_", " ")
                    .capitalize(),
                ),
                "Variance": (
                    f"{sf.variance:+.2f}"
                    if sf is not None and sf.variance is not None
                    else ("0.00" if sf is None else "—")
                ),
                "Note": sf.reason if sf is not None else "",
            }
        )
    if sched_rows:
        st.dataframe(
            pd.DataFrame(sched_rows), width="stretch", hide_index=True
        )


def _render_audit_tab(
    store: ControlReviewStore, family_id: str | None = None
) -> None:
    st.subheader("Audit history")
    if family_id:
        scope = st.radio(
            "Audit Ledger Scope",
            options=["selected_family", "full_portfolio"],
            format_func=lambda s: (
                f"Selected Family ({family_id})"
                if s == "selected_family"
                else "Full Portfolio Audit Ledger"
            ),
            horizontal=True,
        )
    else:
        scope = "full_portfolio"
        st.caption("Showing full portfolio audit ledger.")
    events = store.list_audit_events(
        family_id=family_id if scope == "selected_family" else None
    )
    overrides = store.list_overrides(
        family_id=family_id if scope == "selected_family" else None
    )
    snapshots = store.list_snapshots()
    runs = store.list_reconciliation_runs()

    dl1, dl2, _ = st.columns([1, 1, 2])
    dl1.download_button(
        "Download Audit Ledger (CSV)",
        data=_rows_to_csv_bytes(events),
        file_name=f"billing_control_audit_{scope}.csv",
        mime="text/csv",
        width="stretch",
    )
    all_exceptions = store.list_exceptions(
        family_id=family_id if scope == "selected_family" else None
    )
    export_exceptions = [
        {k: v for k, v in ex.items() if k not in ("evidence", "evidence_json")}
        for ex in all_exceptions
    ]
    dl2.download_button(
        "Download Exception Register (CSV)",
        data=_rows_to_csv_bytes(export_exceptions),
        file_name=f"billing_control_exceptions_{scope}.csv",
        mime="text/csv",
        width="stretch",
    )

    st.markdown("#### Append-Only Audit Events (`audit_events`)")
    if events:
        st.dataframe(pd.DataFrame(events), width="stretch", hide_index=True)
    else:
        st.caption("No audit events recorded for this scope yet.")

    s_col1, s_col2 = st.columns(2)
    with s_col1:
        st.markdown("#### Registered Setup Snapshots (`setup_snapshots`)")
        if snapshots:
            st.dataframe(
                pd.DataFrame(snapshots), width="stretch", hide_index=True
            )
    with s_col2:
        st.markdown("#### Reconciliation Runs (`reconciliation_runs`)")
        if runs:
            st.dataframe(pd.DataFrame(runs), width="stretch", hide_index=True)

    if overrides:
        st.markdown("#### Active Contract Adjudications (`document_overrides`)")
        st.dataframe(
            pd.DataFrame(overrides), width="stretch", hide_index=True
        )


def main() -> None:
    st.set_page_config(
        page_title="Billing Control Center",
        layout="wide",
    )
    st.title("Billing Control Center")
    st.caption(
        "Review contract discrepancies and authorize billing and invoicing."
    )

    store = _get_store()
    page, reviewer, queue_filter, currency_filter, search_query = (
        _render_sidebar(store)
    )

    if page == "overview":
        _render_portfolio_strip(store.portfolio_summary())
        st.divider()
        _render_overview_table(
            store.list_families(), queue_filter, currency_filter, search_query
        )
        return

    if page == "audit_history":
        _render_audit_tab(store, st.session_state.get("selected_family_id"))
        return

    st.subheader("Review queue")
    selected_fam = _select_family(
        store.list_families(), queue_filter, currency_filter, search_query
    )
    if selected_fam is None:
        return

    bundle = store.build_family_runtime_bundle(selected_fam["family_id"])
    _render_family_release_banner(store, selected_fam, bundle, reviewer)

    tab1, tab2 = st.tabs(
        [
            "Exceptions & evidence",
            "Billing reconciliation",
        ]
    )
    with tab1:
        _render_exception_workbench(store, selected_fam, bundle, reviewer)
    with tab2:
        _render_reconciliation_tab(bundle)


if __name__ == "__main__":
    main()
