"""Streamlit Pre-Invoice Contract-to-Billing Finance Control Workbench.

Run locally with:
    streamlit run app.py
"""

from __future__ import annotations

from collections import defaultdict
import csv
import io
import json
import os
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st

from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.extraction_records import extraction_to_record
from contract_billing.pdf_evidence import render_highlighted_pdf_page
from contract_billing.review_store import ControlReviewStore

STATUS_LABELS: dict[str, str] = {
    "blocked_evidence": "Blocked — Evidence Gate",
    "open_exceptions": "Open Exceptions",
    "held_for_remediation": "Billing Hold — Setup Fix Pending",
    "ready_for_release": "Ready for Controller Sign-Off",
    "released_to_billing": "Released to Billing",
}

STATUS_PRIORITY: dict[str, int] = {
    "blocked_evidence": 0,
    "open_exceptions": 1,
    "held_for_remediation": 2,
    "ready_for_release": 3,
    "released_to_billing": 4,
}

DISPOSITION_LABELS: dict[str, str] = {
    "pending": "Pending Review",
    "hold_billing_fix_setup": "Confirm Setup Error — Hold Billing & Issue Fix Ticket",
    "remediated_verified": "Setup Corrected & Verified Against Contract",
    "accept_variance_exception": "Approved Commercial Exception",
    "confirmed_contract_term": "Confirmed Contract Term / Evidence",
}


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
        return "Needs Term Resolution"
    dec = Decimal(str(amount))
    sym = "€" if currency == "EUR" else "$"
    if dec > 0:
        return f"+{sym}{dec:,.2f} (Overbilling)"
    if dec < 0:
        return f"-{sym}{abs(dec):,.2f} (Underbilling)"
    return f"{sym}0.00"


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


def _render_sidebar(store: ControlReviewStore) -> tuple[str, str, str, str]:
    st.sidebar.markdown("## Pre-Invoice Billing Control")
    st.sidebar.caption(
        "Verify contract evidence, resolve setup exceptions, and record "
        "auditable billing release sign-offs."
    )

    reviewer = st.sidebar.text_input(
        "Controller / Reviewer Name",
        value=st.session_state.get("reviewer_name", ""),
        placeholder="e.g. J. Alvarez (RevOps)",
        help="Required to record exception decisions, overrides, and billing release sign-offs.",
    )
    st.session_state["reviewer_name"] = reviewer

    st.sidebar.divider()
    st.sidebar.markdown("### Queue Filters")
    queue_filter = st.sidebar.selectbox(
        "Control Gate Status",
        options=[
            "action_needed",
            "all",
            "blocked_evidence",
            "open_exceptions",
            "held_for_remediation",
            "ready_for_release",
            "released_to_billing",
        ],
        format_func=lambda k: (
            "Action Needed (Blocked + Open + Hold)"
            if k == "action_needed"
            else ("All Families (48)" if k == "all" else STATUS_LABELS[k])
        ),
    )
    currency_filter = st.sidebar.selectbox(
        "Currency", options=["ALL", "USD", "EUR"]
    )
    search_query = st.sidebar.text_input(
        "Search Family or Customer", placeholder="e.g. F008 or Sagebrush"
    )

    st.sidebar.divider()
    if st.sidebar.button("Re-sync Extractions & Setup", width="stretch"):
        synced = store.sync_all_families(actor=reviewer.strip() or "system")
        st.sidebar.success(f"Synced {synced} families (decisions preserved).")
        st.rerun()

    st.sidebar.caption(f"SQLite Ledger: `{store.db_path}`")
    return reviewer, queue_filter, currency_filter, search_query


def _render_portfolio_strip(summary: dict) -> None:
    counts = summary["status_counts"]
    open_exp = summary["open_exposure_by_currency"]
    ctrl_exp = summary["controlled_exposure_by_currency"]

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(
        "Blocked (Evidence Gate)",
        counts.get("blocked_evidence", 0),
        help="Families held prior to comparison due to an unverified PDF quote.",
    )
    c2.metric(
        "Open Exceptions",
        counts.get("open_exceptions", 0),
        help="Families with pending billing mismatches or actionable term ambiguities.",
    )
    c3.metric(
        "Held for Setup Fix",
        counts.get("held_for_remediation", 0),
        help="Families where setup errors are confirmed and billing is held pending remediation.",
    )
    c4.metric(
        "Ready / Released",
        f"{counts.get('ready_for_release', 0)} / {counts.get('released_to_billing', 0)}",
        help="Ready for controller sign-off vs. formally released to invoicing.",
    )
    c5.metric(
        "Open Quantified Exposure",
        f"${open_exp.get('USD', Decimal('0.00')):,.2f}",
        delta=f"€{open_exp.get('EUR', Decimal('0.00')):,.2f} EUR open | "
        f"${ctrl_exp.get('USD', Decimal('0.00')):,.0f} + €{ctrl_exp.get('EUR', Decimal('0.00')):,.0f} controlled",
        delta_color="off",
    )


def _select_family(
    families: list[dict],
    queue_filter: str,
    currency_filter: str,
    search_query: str,
) -> dict | None:
    filtered = []
    q = search_query.strip().lower()
    for fam in families:
        if queue_filter == "action_needed":
            if fam["control_status"] not in (
                "blocked_evidence",
                "open_exceptions",
                "held_for_remediation",
            ):
                continue
        elif queue_filter != "all" and fam["control_status"] != queue_filter:
            continue

        if currency_filter != "ALL" and fam["currency"] != currency_filter:
            continue

        if q and q not in fam["family_id"].lower() and q not in fam["customer_name"].lower():
            continue

        filtered.append(fam)

    filtered.sort(
        key=lambda f: (
            STATUS_PRIORITY.get(f["control_status"], 9),
            -Decimal(f["charge_exposure"]),
            f["family_id"],
        )
    )

    if not filtered:
        st.info("No contract families match the current sidebar filters.")
        return None

    def _fam_label(fam: dict) -> str:
        open_total = (
            fam["open_blocker_count"]
            + fam["open_mismatch_count"]
            + fam["open_review_count"]
        )
        exp_str = _fmt_money(fam["charge_exposure"], fam["currency"])
        return (
            f"{fam['family_id']} — {fam['customer_name']} | "
            f"{STATUS_LABELS[fam['control_status']]} | "
            f"Open: {open_total} | Exposure: {exp_str}"
        )

    options = [f["family_id"] for f in filtered]
    by_id = {f["family_id"]: f for f in filtered}
    default_idx = 0
    prev_selected = st.session_state.get("selected_family_id")
    if prev_selected in by_id:
        default_idx = options.index(prev_selected)

    chosen_id = st.selectbox(
        f"Contract Family Control Queue ({len(filtered)} shown)",
        options=options,
        index=default_idx,
        format_func=lambda fid: _fam_label(by_id[fid]),
    )
    st.session_state["selected_family_id"] = chosen_id
    return by_id[chosen_id]


def _render_family_release_banner(
    store: ControlReviewStore,
    fam: dict,
    bundle,
    reviewer: str,
) -> None:
    status = fam["control_status"]
    docs_summary = " → ".join(
        f"{d['doc_id']} ({d['document_type']}, {d['language'].upper()})"
        for d in bundle.document_rows
    )

    with st.container(border=True):
        col_info, col_gate = st.columns([3, 2])
        with col_info:
            st.markdown(
                f"### {fam['family_id']}: {fam['customer_name']} "
                f"(`{STATUS_LABELS[status]}`)"
            )
            st.markdown(f"**Contract Chain:** {docs_summary}")
            st.markdown(
                f"**Modeled Charge Exposure:** {_fmt_money(fam['charge_exposure'], fam['currency'])} "
                f"&nbsp;|&nbsp; **Net Variance:** {_fmt_signed_variance(fam['net_charge_variance'], fam['currency'])} "
                f"&nbsp;|&nbsp; **1st-Period Cadence Exposure:** {_fmt_money(fam['cadence_exposure'], fam['currency'])}"
            )

        with col_gate:
            if status == "ready_for_release":
                st.success(
                    "All control checks & exceptions are resolved. Ready for pre-invoice release."
                )
                with st.form(key=f"release_form_{fam['family_id']}"):
                    release_note = st.text_input(
                        "Controller Sign-Off Note",
                        placeholder="e.g. Verified contract terms and setup; approved for invoicing.",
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
                    f"**Released to Billing** by **{fam['released_by']}** "
                    f"at `{fam['released_at']}`\n\n> {fam['release_note']}"
                )
                with st.expander("Re-open / Revoke Billing Release"):
                    revoke_reason = st.text_input(
                        "Revocation Reason",
                        key=f"revoke_reason_{fam['family_id']}",
                        placeholder="Reason for re-opening control review",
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
                st.warning(
                    f"**Invoicing Blocked:** `{fam['open_blocker_count']}` evidence blocker(s), "
                    f"`{fam['open_mismatch_count']}` open mismatch(es), "
                    f"`{fam['open_review_count']}` term review(s). "
                    "Disposition all active exceptions below before release."
                )


def _render_exception_workbench(
    store: ControlReviewStore,
    fam: dict,
    bundle,
    reviewer: str,
) -> None:
    exceptions = store.list_exceptions(
        family_id=fam["family_id"], include_resolved_by_override=True
    )
    if not exceptions:
        st.success(
            "Zero control exceptions detected on this contract family. "
            "All PDF quotes verified on stated pages and configured billing rows match reconstructed contract terms."
        )
        return

    summary_rows = []
    for ex in exceptions:
        summary_rows.append(
            {
                "State": (
                    "Resolved (Override)"
                    if ex["pipeline_state"] == "resolved_by_override"
                    else DISPOSITION_LABELS.get(ex["disposition"], ex["disposition"])
                ),
                "Category": ex["category"],
                "Setup Row": ex["setup_target_id"] or "—",
                "Exception": ex["title"],
                "Contract Expected": ex["expected_value"] or "—",
                "Billing Configured": ex["configured_value"] or "—",
                "Variance": _fmt_signed_variance(
                    ex["variance_amount"], ex["currency"]
                )
                if ex["category"] in ("recurring_mismatch", "one_time_mismatch")
                else "—",
                "Reviewer": ex["reviewer"] or "—",
                "Ticket": ex["remediation_ticket"] or "—",
            }
        )
    st.dataframe(
        pd.DataFrame(summary_rows),
        width="stretch",
        hide_index=True,
    )

    ex_by_key = {ex["exception_key"]: ex for ex in exceptions}
    ex_keys = list(ex_by_key.keys())

    chosen_ex_key = st.selectbox(
        "Select Exception to Inspect Evidence & Record Decision",
        options=ex_keys,
        format_func=lambda k: (
            f"[{'RESOLVED' if ex_by_key[k]['pipeline_state'] == 'resolved_by_override' else ex_by_key[k]['disposition'].upper()}] "
            f"{ex_by_key[k]['title']}"
        ),
    )
    ex = ex_by_key[chosen_ex_key]

    left_col, right_col = st.columns([5, 6], gap="large")

    with left_col:
        with st.container(border=True):
            st.markdown(f"#### Exception Detail: {ex['title']}")
            st.write(ex["detail"])

            m1, m2 = st.columns(2)
            m1.markdown(f"**Contract Expected:** `{ex['expected_value'] or '—'}`")
            m2.markdown(
                f"**Billing Configured (`{ex['setup_target_id'] or 'N/A'}`):** "
                f"`{ex['configured_value'] or '—'}`"
            )

            if ex["category"] in ("recurring_mismatch", "one_time_mismatch"):
                v1, v2 = st.columns(2)
                v1.markdown(
                    f"**Modeled Variance:** {_fmt_signed_variance(ex['variance_amount'], ex['currency'])}"
                )
                v2.markdown(f"**Calculation Basis:** `{ex['exposure_basis']}`")

            if ex["decided_at"]:
                st.info(
                    f"**Recorded Outcome:** `{DISPOSITION_LABELS.get(ex['disposition'], ex['disposition'])}` "
                    f"by **{ex['reviewer']}** at `{ex['decided_at']}`"
                    + (
                        f" | Ticket: `{ex['remediation_ticket']}`"
                        if ex["remediation_ticket"]
                        else ""
                    )
                    + f"\n\n> {ex['decision_note']}"
                )

            st.divider()
            st.markdown("#### Record Control Decision")

            # 1. Contextual Evidence-Gate Adjudication
            if (
                ex["category"] == "evidence_gate_hold"
                and ex["pipeline_state"] == "active"
                and ex["field_name"] != "schema_parse"
            ):
                st.caption(
                    "Inspect the highlighted PDF page on the right. If the quoted value "
                    "is visually present on the page (e.g. split across table header + cell), "
                    "verify it below to unlock automated billing comparison for this family."
                )
                with st.form(key=f"verify_quote_form_{ex['exception_key']}"):
                    rationale = st.text_area(
                        "Verification Note (Required)",
                        placeholder=(
                            f"Verified on {ex['doc_id']} page: table cell value matches "
                            "extracted field despite header/cell line break."
                        ),
                    )
                    c_btn1, c_btn2 = st.columns(2)
                    verify_clicked = c_btn1.form_submit_button(
                        "Verify Quote on PDF & Run Billing Check",
                        type="primary",
                        width="stretch",
                    )
                    hold_clicked = c_btn2.form_submit_button(
                        "Reject Quote — Hold Billing",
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

            # 2. Contextual Term-Ambiguity Adjudication (Amendment Cadence or Unstated 0% Discount)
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
                    "Confirm Amendment Did Not Change Cadence (Clear Unit-Rate Quote)"
                    if is_amd_freq
                    else f"Confirm {ex['doc_id']} States No Discount (0%) & Recompute Variance"
                )
                with st.form(key=f"term_override_form_{ex['exception_key']}"):
                    rationale = st.text_area(
                        "Contract Review Rationale (Required)",
                        value=ex["decision_note"] or "",
                        placeholder=(
                            "Reviewed PDF clause: quote refers to monthly unit price rate, "
                            "not billing frequency; original order-form cadence governs."
                            if is_amd_freq
                            else f"Reviewed {ex['doc_id']} pricing language: no discount granted on {ex['sku']} (0%)."
                        ),
                    )
                    c_b1, c_b2 = st.columns(2)
                    apply_override = c_b1.form_submit_button(
                        action_label,
                        type="primary",
                        width="stretch",
                    )
                    hold_btn = c_b2.form_submit_button(
                        "Escalate / Hold Billing",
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
                                "Applied contract determination and recomputed family validation.",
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

            # 3. Standard Exception Disposition Form (Setup Mismatches & General Reviews)
            else:
                disp_options = [
                    "hold_billing_fix_setup",
                    "remediated_verified",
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
                        "Remediation Ticket / Billing Ops Ref (Optional)",
                        value=ex["remediation_ticket"] or "",
                        placeholder="e.g. BILL-2041",
                    )
                    note = st.text_area(
                        "Reviewer Decision Rationale (Required)",
                        value=ex["decision_note"] or "",
                        placeholder=(
                            f"e.g. Confirmed setup row {ex['setup_target_id']} disagrees with "
                            f"{ex['doc_id']}; ticket issued to Billing Ops prior to first invoice."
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
                            st.toast("Saved review decision to SQLite ledger.", icon="✅")
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

    with right_col:
        with st.container(border=True):
            st.markdown("#### Supporting Contract Evidence & PDF Page")
            citations = ex["evidence"]
            if citations:
                cit_rows = [
                    {
                        "Document": c.document_id,
                        "Field": c.field,
                        "Page": c.page,
                        "Provenance": c.status,
                        "Verbatim Quote": c.quote,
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
            "Family reconstruction and schedule reconciliation are held until the "
            "unverified PDF quote on Tab 1 is adjudicated."
        )
        st.markdown("##### Configured Billing Setup Rows (`billing_setup.csv`)")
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

    st.markdown("#### Reconstructed Effective-Dated Contract Terms (with Provenance)")
    term_rows = []
    for term in rep.terms:
        freq = frequency_for_term(term, records)
        term_rows.append(
            {
                "SKU": term.sku,
                "Start": term.start_date.isoformat(),
                "End": term.end_date.isoformat(),
                "Qty": f"{term.quantity.value} ({term.quantity.status}: {term.quantity.source_document})",
                "Monthly Unit Price": f"{term.unit_price.value} ({term.unit_price.status}: {term.unit_price.source_document})",
                "Discount %": (
                    f"{term.discount_percent.value}% ({term.discount_percent.status})"
                    if term.discount_percent.value is not None
                    else "unstated (unknown)"
                ),
                "Discount End": (
                    f"{term.discount_end_date.value} ({term.discount_end_date.status})"
                    if term.discount_end_date.value
                    else term.discount_end_date.status
                ),
                "Billing Frequency": (
                    f"{freq.value} ({freq.status})"
                    if freq.value
                    else f"unknown ({freq.reason})"
                ),
            }
        )
    st.dataframe(pd.DataFrame(term_rows), width="stretch", hide_index=True)

    col_cfg1, col_cfg2 = st.columns([3, 2])
    with col_cfg1:
        st.markdown("#### Configured Recurring Setup (`billing_setup.csv`)")
        if bundle.configured_recurring_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_recurring_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured recurring setup rows for this family.")
    with col_cfg2:
        st.markdown("#### Configured One-Time Items (`billing_one_time_items.csv`)")
        if bundle.configured_one_time_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_one_time_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured one-time items for this family.")

    st.markdown("#### Period-by-Period Schedule Reconciliation (`schedule_adapter.py`)")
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
                "Status": sf.status if sf is not None else "matched",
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


def _render_audit_tab(store: ControlReviewStore, family_id: str) -> None:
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
    events = store.list_audit_events(
        family_id=family_id if scope == "selected_family" else None
    )
    overrides = store.list_overrides(
        family_id=family_id if scope == "selected_family" else None
    )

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

    if overrides:
        st.markdown("#### Active Contract Adjudications (`document_overrides`)")
        st.dataframe(
            pd.DataFrame(overrides), width="stretch", hide_index=True
        )


def main() -> None:
    st.set_page_config(
        page_title="Contract-to-Billing Control Workbench",
        layout="wide",
    )
    st.title("Pre-Invoice Contract-to-Billing Control System")
    st.caption(
        "Identify billing setup exceptions before first invoice, inspect verbatim "
        "contract PDF evidence, record controller decisions, and preserve an immutable SQLite audit trail."
    )

    store = _get_store()
    reviewer, queue_filter, currency_filter, search_query = _render_sidebar(store)
    _render_portfolio_strip(store.portfolio_summary())

    st.divider()
    selected_fam = _select_family(
        store.list_families(), queue_filter, currency_filter, search_query
    )
    if selected_fam is None:
        return

    bundle = store.build_family_runtime_bundle(selected_fam["family_id"])
    _render_family_release_banner(store, selected_fam, bundle, reviewer)

    tab1, tab2, tab3 = st.tabs(
        [
            "1. Exception Review & Evidence Workbench",
            "2. Reconstructed Terms, Setup & Schedule",
            "3. Immutable Audit Trail & Export",
        ]
    )
    with tab1:
        _render_exception_workbench(store, selected_fam, bundle, reviewer)
    with tab2:
        _render_reconciliation_tab(bundle)
    with tab3:
        _render_audit_tab(store, selected_fam["family_id"])


if __name__ == "__main__":
    main()
