"""Streamlit Pre-Invoice Contract-to-Billing Finance Control Workbench.

Run locally with:
    streamlit run app.py
"""

from __future__ import annotations

from collections import defaultdict
import csv
import io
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
    "pending_approval": "Pending 2nd-Person Variance Approval",
    "ready_for_release": "Ready for Controller Sign-Off",
    "released_to_billing": "Released to Billing",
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
    "pending": "Pending Review",
    "hold_billing_fix_setup": "Confirm Setup Error — Hold Billing & Issue Fix Ticket",
    "remediated_verified": "Setup Corrected & Verified via Snapshot",
    "accept_variance_exception": "Request / Approve Commercial Variance Exception",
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


def _exception_state_badge(ex: dict) -> str:
    p_state = ex["pipeline_state"]
    if p_state == "resolved_by_remediation":
        return "Verified Remediated (Snapshot)"
    if p_state == "resolved_by_override":
        return "Resolved (Contract Override)"
    if ex.get("approval_status") == "pending_approval":
        return "Pending 2nd-Person Approval"
    if ex.get("approval_status") == "approved":
        return "Variance Approved (2-Person)"
    return DISPOSITION_LABELS.get(ex["disposition"], ex["disposition"])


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
    st.sidebar.markdown("### Navigation")
    nav_labels = {
        "overview": "Overview",
        "review_queue": "Review queue",
        "audit_history": "Audit history",
    }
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
    )
    currency_filter = st.sidebar.selectbox(
        "Currency", options=["ALL", "USD", "EUR"]
    )

    st.sidebar.divider()
    st.sidebar.markdown("### Reviewer")
    reviewer = st.sidebar.text_input(
        "Reviewer name",
        value=st.session_state.get("reviewer_name", ""),
        placeholder="e.g. J. Alvarez",
        help="Required to record exception decisions, variance approvals, overrides, and billing release sign-offs.",
    )
    st.session_state["reviewer_name"] = reviewer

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
    exposure = summary["open_exposure_by_currency"]
    controlled = summary["controlled_exposure_by_currency"]

    st.subheader("Portfolio overview")
    st.caption(f"{summary['total_families']} contract families in active snapshot")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "Evidence blocked",
        counts.get("blocked_evidence", 0),
        help="Families held prior to comparison due to an unverified PDF quote.",
    )
    c2.metric(
        "Open exceptions",
        counts.get("open_exceptions", 0),
        help="Families with pending billing mismatches or term ambiguities.",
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
        "Open exposure · USD",
        f"${exposure.get('USD', Decimal('0.00')):,.2f}",
        help=f"Quantified open USD exposure (${controlled.get('USD', Decimal('0.00')):,.2f} controlled).",
    )
    c8.metric(
        "Open exposure · EUR",
        f"€{exposure.get('EUR', Decimal('0.00')):,.2f}",
        help=f"Quantified open EUR exposure (€{controlled.get('EUR', Decimal('0.00')):,.2f} controlled).",
    )


def _unresolved_count(fam: dict) -> int:
    return (
        fam["open_blocker_count"]
        + fam["open_mismatch_count"]
        + fam["open_review_count"]
        + fam.get("held_remediation_count", 0)
        + fam.get("pending_approval_count", 0)
    )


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
            f["family_id"],
        )
    )
    return filtered


def _render_overview_table(
    families: list[dict],
    queue_filter: str,
    currency_filter: str,
    search_query: str,
) -> None:
    st.subheader("Contract families")
    filtered = _filter_families(
        families, queue_filter, currency_filter, search_query
    )
    if not filtered:
        st.info("No contract families match the current sidebar filters.")
        return

    rows = [
        {
            "Family": fam["family_id"],
            "Customer": fam["customer_name"],
            "Status": STATUS_LABELS[fam["control_status"]],
            "Currency": fam["currency"],
            "Unresolved": _unresolved_count(fam),
            "Open exposure": _fmt_money(
                fam["charge_exposure"], fam["currency"]
            ),
            "Net variance": _fmt_signed_variance(
                fam["net_charge_variance"], fam["currency"]
            ),
        }
        for fam in filtered
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)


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
        st.info("No contract families match the current sidebar filters.")
        return None

    def _fam_label(fam: dict) -> str:
        open_total = _unresolved_count(fam)
        exp_str = _fmt_money(fam["charge_exposure"], fam["currency"])
        return (
            f"{fam['family_id']} — {fam['customer_name']} | "
            f"{STATUS_LABELS[fam['control_status']]} | "
            f"Unresolved: {open_total} | Exposure: {exp_str}"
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
            st.markdown(
                f"**Contract Chain:** {docs_summary} &nbsp;|&nbsp; "
                f"**Snapshot:** `{fam['current_snapshot_id']}` (`Run #{fam['current_run_id']}`)"
            )
            st.markdown(
                f"**Modeled Charge Exposure:** {_fmt_money(fam['charge_exposure'], fam['currency'])} "
                f"&nbsp;|&nbsp; **Net Variance:** {_fmt_signed_variance(fam['net_charge_variance'], fam['currency'])} "
                f"&nbsp;|&nbsp; **1st-Period Cadence Exposure:** {_fmt_money(fam['cadence_exposure'], fam['currency'])}"
            )

        with col_gate:
            if status == "ready_for_release":
                st.success(
                    "All control checks, snapshot remediations & approvals are complete. Ready for release."
                )
                with st.form(key=f"release_form_{fam['family_id']}"):
                    release_note = st.text_input(
                        "Controller Sign-Off Note",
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
                    f"**Released to Billing** by **{fam['released_by']}** "
                    f"at `{fam['released_at']}` "
                    f"(Snapshot `{fam.get('released_snapshot_id')}`, Run `#{fam.get('released_run_id')}`)\n\n"
                    f"> {fam['release_note']}"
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

            elif status == "pending_approval":
                st.warning(
                    f"**Awaiting Second-Person Approval:** `{fam.get('pending_approval_count', 0)}` "
                    f"accepted variance(s) meet or exceed `${store.approval_threshold:,.2f}` "
                    "(or carry unquantified exposure). A separate controller/approver must "
                    "approve below before release."
                )
            else:
                st.warning(
                    f"**Invoicing Blocked:** `{fam['open_blocker_count']}` evidence blocker(s), "
                    f"`{fam['open_mismatch_count']}` open mismatch(es), "
                    f"`{fam['open_review_count']}` term review(s), "
                    f"`{fam.get('held_remediation_count', 0)}` setup hold(s). "
                    "Resolve exceptions or import a corrected setup snapshot before release."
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
        st.success(
            "Zero control exceptions detected on this contract family. "
            "All PDF quotes verified on stated pages and configured billing rows match reconstructed contract terms."
        )
        return

    summary_rows = []
    for ex in exceptions:
        summary_rows.append(
            {
                "State": _exception_state_badge(ex),
                "Category": ex["category"],
                "Original Row": ex.get("original_setup_target_id")
                or ex.get("setup_target_id")
                or "—",
                "Exception": ex["title"],
                "Contract Expected": ex["expected_value"] or "—",
                "Original Setup": ex.get("original_configured_value")
                or ex.get("configured_value")
                or "—",
                "Corrected Setup": ex.get("corrected_configured_value") or "—",
                "Variance": _fmt_signed_variance(
                    ex["variance_amount"], ex["currency"]
                )
                if ex["category"] in ("recurring_mismatch", "one_time_mismatch")
                else "—",
                "Reviewer": ex["reviewer"] or "—",
                "Approver": ex.get("approved_by") or "—",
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
    state_key = f"selected_ex_{fam['family_id']}"
    prev_ex = st.session_state.get(state_key)
    default_ex_idx = ex_keys.index(prev_ex) if prev_ex in ex_by_key else 0

    chosen_ex_key = st.selectbox(
        "Select Exception to Inspect Evidence & Record Decision",
        options=ex_keys,
        index=default_ex_idx,
        format_func=lambda k: (
            f"[{_exception_state_badge(ex_by_key[k]).upper()}] "
            f"{ex_by_key[k]['title']}"
        ),
    )
    st.session_state[state_key] = chosen_ex_key
    ex = ex_by_key[chosen_ex_key]

    left_col, right_col = st.columns([5, 6], gap="large")

    with left_col:
        with st.container(border=True):
            st.markdown(f"#### Exception Detail: {ex['title']}")
            st.write(ex["detail"])

            m1, m2 = st.columns(2)
            m1.markdown(f"**Contract Expected:** `{ex['expected_value'] or '—'}`")
            orig_row = ex.get("original_setup_target_id") or ex.get("setup_target_id") or "N/A"
            orig_val = ex.get("original_configured_value") or ex.get("configured_value") or "—"
            m2.markdown(
                f"**Original Setup (`{orig_row}` @ `{ex['detected_snapshot_id']}`, "
                f"Run `#{ex['detected_run_id']}`):** `{orig_val}`"
            )

            if (
                ex["pipeline_state"] == "active"
                and ex.get("configured_value") != ex.get("original_configured_value")
            ):
                st.caption(
                    f"Current active snapshot (`{ex['last_seen_snapshot_id']}`, "
                    f"Run `#{ex['last_seen_run_id']}`): "
                    f"`{ex.get('setup_target_id') or 'N/A'}` = `{ex.get('configured_value') or '—'}`"
                )

            if ex["pipeline_state"] == "resolved_by_remediation":
                st.success(
                    f"**Snapshot Remediation Verified:** "
                    f"`{orig_row}` (`{orig_val}`) → "
                    f"`{ex.get('corrected_setup_target_id') or 'N/A'}` "
                    f"(`{ex.get('corrected_configured_value') or '—'}`) "
                    f"in snapshot `{ex.get('resolved_snapshot_id')}` "
                    f"(Run `#{ex.get('resolved_run_id')}`)."
                )

            if ex["category"] in ("recurring_mismatch", "one_time_mismatch"):
                v1, v2 = st.columns(2)
                v1.markdown(
                    f"**Modeled Variance:** {_fmt_signed_variance(ex['variance_amount'], ex['currency'])}"
                )
                v2.markdown(f"**Calculation Basis:** `{ex['exposure_basis']}`")

            if ex["decided_at"]:
                st.info(
                    f"**Recorded Outcome:** `{_exception_state_badge(ex)}` "
                    f"by **{ex['reviewer'] or 'system'}** at `{ex['decided_at']}`"
                    + (
                        f" | Ticket: `{ex['remediation_ticket']}`"
                        if ex["remediation_ticket"]
                        else ""
                    )
                    + (f"\n\n> {ex['decision_note']}" if ex.get("decision_note") else "")
                )

            if ex.get("approved_at"):
                st.info(
                    f"**Second-Person Approval (`{ex['approval_status']}`):** "
                    f"by **{ex['approved_by']}** at `{ex['approved_at']}`\n\n"
                    f"> {ex['approval_note']}"
                )

            st.divider()
            st.markdown("#### Record Control Decision")

            # 1. Already resolved via refreshed setup snapshot
            if ex["pipeline_state"] == "resolved_by_remediation":
                st.caption(
                    "This setup mismatch was resolved by a refreshed setup snapshot. "
                    "You may optionally attach or update a Billing Ops ticket/verification note."
                )
                with st.form(key=f"rem_note_form_{ex['exception_key']}"):
                    ticket = st.text_input(
                        "Remediation Ticket / Billing Ops Ref",
                        value=ex["remediation_ticket"] or "",
                        placeholder="e.g. BILL-2041",
                    )
                    note = st.text_area(
                        "Verification Note (Required)",
                        value=ex["decision_note"] or "",
                        placeholder="Verified snapshot diff against executed contract.",
                    )
                    if st.form_submit_button(
                        "Record Verification Note", width="stretch"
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
                st.caption(
                    "Resolved via structured contract adjudication (`document_overrides`)."
                )

            # 3. Contextual Evidence-Gate Adjudication
            elif (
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

            # 5. Active Setup Mismatches & General Reviews
            else:
                st.caption(
                    "Note: Setup mismatches cannot be manually marked remediated; "
                    "place on Billing Hold and import a corrected setup snapshot in the sidebar "
                    "to verify remediation automatically. Commercial variance waivers "
                    f"`>= ${store.approval_threshold:,.2f}` (or unquantified) require second-person approval."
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

                if ex.get("approval_status") == "pending_approval":
                    st.divider()
                    st.markdown("##### Second-Person Variance Approval")
                    st.caption(
                        f"Submitted by **{ex['reviewer']}**. Must be approved by a distinct "
                        "controller/approver (`approver != reviewer`)."
                    )
                    with st.form(key=f"var_approve_form_{ex['exception_key']}"):
                        app_note = st.text_area(
                            "Approver Rationale (Required)",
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
    st.caption(
        f"Reconciled against active setup snapshot `{bundle.snapshot_id}` (Run `#{bundle.run_id}`)."
    )
    if bundle.report is None:
        st.warning(
            "Family reconstruction and schedule reconciliation are held until the "
            "unverified PDF quote on Tab 1 is adjudicated."
        )
        st.markdown("##### Configured Billing Setup Rows (Active Snapshot)")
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
        st.markdown("#### Configured Recurring Setup (Active Snapshot)")
        if bundle.configured_recurring_rows:
            st.dataframe(
                pd.DataFrame(bundle.configured_recurring_rows),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No configured recurring setup rows for this family.")
    with col_cfg2:
        st.markdown("#### Configured One-Time Items (Active Snapshot)")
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
            "1. Exception Review & Evidence Workbench",
            "2. Reconstructed Terms, Setup & Schedule",
        ]
    )
    with tab1:
        _render_exception_workbench(store, selected_fam, bundle, reviewer)
    with tab2:
        _render_reconciliation_tab(bundle)


if __name__ == "__main__":
    main()
