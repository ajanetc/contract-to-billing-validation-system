"""Unit, P0 state-machine, and headless Streamlit UI tests for the Day 5 control workflow."""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import shutil
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from contract_billing.pdf_evidence import render_highlighted_pdf_page
from contract_billing.review_store import ControlReviewStore

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def _rows_to_csv_text(rows: list[dict], fieldnames: list[str]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def test_pdf_highlighting_renders_png_without_mutating_source_pdf():
    # 1. Contiguous quote on RNW-0008-01 page 2.
    rnw_path = Path("data/documents/RNW-0008-01.pdf")
    before_sha = hashlib.sha256(rnw_path.read_bytes()).hexdigest()

    png_bytes, total_pages, matched_rects = render_highlighted_pdf_page(
        rnw_path, page_number=2, quotes=["$4,410.00"], dpi=110
    )
    after_sha = hashlib.sha256(rnw_path.read_bytes()).hexdigest()

    assert before_sha == after_sha
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert total_pages == 2
    assert matched_rects >= 1

    # 2. Multi-line table header + cell quote ("Discount\nNone") on OF-2025-0001 page 2
    #    falls back to per-line search so reviewers still see visual highlights.
    of1_path = Path("data/documents/OF-2025-0001.pdf")
    png2, pages2, rects2 = render_highlighted_pdf_page(
        of1_path, page_number=2, quotes=["Discount\nNone"], dpi=110
    )
    assert png2.startswith(b"\x89PNG\r\n\x1a\n")
    assert pages2 == 2
    assert rects2 >= 2

    with pytest.raises(ValueError, match="out of range"):
        render_highlighted_pdf_page(of1_path, page_number=3)


def test_review_store_never_reads_ground_truth_and_works_from_portable_snapshot(
    tmp_path,
):
    # Parse AST and verify non-docstring string constants never reference ground-truth files.
    src_text = Path("src/contract_billing/review_store.py").read_text(encoding="utf-8")
    tree = ast.parse(src_text)
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
            ):
                docstring_nodes.add(id(node.body[0].value))

    string_literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstring_nodes
    ]
    for forbidden in (
        "answer_key.json",
        "expected_terms.csv",
        "expected_schedule.csv",
        "planted_errors.csv",
    ):
        assert all(forbidden not in s for s in string_literals)

    # Run with results_dir=None so it loads strictly from committed data/saved_extractions_prompt_a.json.
    store = ControlReviewStore(
        db_path=tmp_path / "portable.db",
        data_dir="data",
        results_dir=None,
    )
    synced = store.sync_all_families(actor="test_runner")
    assert synced == 48

    summary = store.portfolio_summary()
    assert summary["total_families"] == 48
    assert summary["status_counts"]["blocked_evidence"] == 13
    assert summary["status_counts"]["pending_approval"] == 0
    assert summary["status_counts"]["released_to_billing"] == 0
    assert summary["active_snapshot"]["snapshot_id"].startswith("SNAP-")
    assert summary["active_snapshot"]["latest_run_id"] == 1


def test_p0_f008_remediation_requires_refreshed_setup_snapshot_and_blocks_duplicate_release(
    tmp_path,
):
    """Explicit P0 verification covering Tests 1–4 and immutable before/after provenance."""
    store = ControlReviewStore(
        db_path=tmp_path / "p0_f008.db",
        data_dir="data",
        results_dir=None,
    )
    store.sync_all_families(actor="system", family_ids=["F003", "F008"])
    initial_snap = store.get_active_snapshot()
    assert initial_snap is not None
    snap_1 = initial_snap["snapshot_id"]

    # Clean family F003 starts directly in ready_for_release.
    assert store.get_family("F003")["control_status"] == "ready_for_release"

    # F008 starts in open_exceptions with $7,792.00 exposure across 2 mismatches (S0028 + missing credit).
    f008 = store.get_family("F008")
    assert f008["control_status"] == "open_exceptions"
    assert f008["charge_exposure"] == "7792.00"
    assert f008["open_mismatch_count"] == 2

    f008_exceptions = store.list_exceptions(family_id="F008")
    assert len(f008_exceptions) == 2
    price_ex = next(ex for ex in f008_exceptions if ex["setup_target_id"] == "S0028")
    credit_ex = next(
        ex for ex in f008_exceptions if ex["category"] == "one_time_mismatch"
    )

    # ------------------------------------------------------------------
    # TEST 1: Mark an unresolved F008 mismatch as remediated without changing
    #         the setup file -> rejected, and F008 MUST remain blocked.
    # ------------------------------------------------------------------
    with pytest.raises(ValueError, match="remediated_verified"):
        store.record_exception_decision(
            exception_key=price_ex["exception_key"],
            disposition="remediated_verified",
            reviewer="M. Chen",
            decision_note="Claiming fixed without updating billing_setup.csv.",
            remediation_ticket="BILL-901",
        )

    # Also ensure confirmed_contract_term cannot be abused as a setup-mismatch backdoor.
    with pytest.raises(ValueError, match="confirmed_contract_term"):
        store.record_exception_decision(
            exception_key=price_ex["exception_key"],
            disposition="confirmed_contract_term",
            reviewer="M. Chen",
            decision_note="Trying to bypass setup fix.",
        )

    assert store.get_family("F008")["control_status"] == "open_exceptions"
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release("F008", "A. Patel (Controller)", "Premature")

    # Reviewer places both confirmed setup errors on billing hold (BILL-901).
    for ex in f008_exceptions:
        store.record_exception_decision(
            exception_key=ex["exception_key"],
            disposition="hold_billing_fix_setup",
            reviewer="M. Chen",
            decision_note="Confirmed discrepancy; held pending Billing Ops fix.",
            remediation_ticket="BILL-901",
        )
    assert store.get_family("F008")["control_status"] == "held_for_remediation"

    # Re-importing the UNCHANGED setup files must NOT unlock remediation or release.
    unchanged_import = store.import_setup_snapshot(actor="M. Chen")
    assert unchanged_import["snapshot_changed"] is False
    assert unchanged_import["remediated_exceptions"] == []
    with pytest.raises(ValueError, match="remediated_verified"):
        store.record_exception_decision(
            exception_key=price_ex["exception_key"],
            disposition="remediated_verified",
            reviewer="M. Chen",
            decision_note="Still unchanged setup.",
        )
    assert store.get_family("F008")["control_status"] == "held_for_remediation"
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release("F008", "A. Patel (Controller)", "Still held")

    # ------------------------------------------------------------------
    # TEST 2: Correct the setup rows and re-import.
    #   2a) Partial fix (S0028 fixed, credit still missing): S0028 resolves,
    #       but F008 remains blocked until ALL mismatches are resolved!
    # ------------------------------------------------------------------
    with Path("data/billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        setup_rows = list(csv.DictReader(fh))
        setup_fields = list(setup_rows[0].keys())

    fixed_setup_rows = [
        {**r, "unit_price": "4410.00"} if r["setup_id"] == "S0028" else r
        for r in setup_rows
    ]
    partial_import = store.import_setup_snapshot(
        setup_csv_text=_rows_to_csv_text(fixed_setup_rows, setup_fields),
        actor="Billing Ops",
    )
    assert partial_import["snapshot_changed"] is True
    assert partial_import["remediated_exceptions"] == [price_ex["exception_key"]]
    # Still held because the $2,500 migration credit is still missing!
    f008_partial = store.get_family("F008")
    assert f008_partial["control_status"] == "held_for_remediation"
    assert f008_partial["charge_exposure"] == "2500.00"
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release(
            "F008", "A. Patel (Controller)", "Credit still missing"
        )

    #   2b) Fix the missing $2,500 Migration credit (T0007) and re-import.
    with Path("data/billing_one_time_items.csv").open(
        newline="", encoding="utf-8"
    ) as fh:
        ot_rows = list(csv.DictReader(fh))
        ot_fields = list(ot_rows[0].keys())

    fixed_ot_rows = [
        *ot_rows,
        {
            "item_id": "T0007",
            "family_id": "F008",
            "kind": "credit",
            "amount": "2500.00",
            "charge_date": "2025-09-01",
            "description": "Migration credit",
            "currency": "USD",
        },
    ]
    full_import = store.import_setup_snapshot(
        one_time_csv_text=_rows_to_csv_text(fixed_ot_rows, ot_fields),
        actor="Billing Ops",
    )
    assert full_import["snapshot_changed"] is True
    assert full_import["remediated_exceptions"] == [credit_ex["exception_key"]]

    # Verify preserved original value, corrected value, row IDs, and snapshot/run lineage.
    resolved_exs = {
        ex["exception_key"]: ex for ex in store.list_exceptions(family_id="F008")
    }
    p_after = resolved_exs[price_ex["exception_key"]]
    assert p_after["pipeline_state"] == "resolved_by_remediation"
    assert p_after["disposition"] == "remediated_verified"
    assert p_after["original_setup_target_id"] == "S0028"
    assert p_after["original_configured_value"] == "4851.00"
    assert p_after["corrected_setup_target_id"] == "S0028"
    assert p_after["corrected_configured_value"] == "4410.00"
    assert p_after["detected_snapshot_id"] == snap_1
    assert p_after["resolved_snapshot_id"] == partial_import["snapshot_id"]
    assert p_after["resolved_run_id"] == partial_import["run_id"]
    assert p_after["remediation_ticket"] == "BILL-901"

    c_after = resolved_exs[credit_ex["exception_key"]]
    assert c_after["pipeline_state"] == "resolved_by_remediation"
    assert c_after["disposition"] == "remediated_verified"
    assert c_after["original_setup_target_id"] == "missing"
    assert c_after["original_configured_value"] == "missing"
    assert c_after["corrected_setup_target_id"] == "T0007"
    assert c_after["corrected_configured_value"] == "present"
    assert c_after["detected_snapshot_id"] == snap_1
    assert c_after["resolved_snapshot_id"] == full_import["snapshot_id"]
    assert c_after["resolved_run_id"] == full_import["run_id"]

    # ------------------------------------------------------------------
    # TEST 3: Only NOW does F008 become eligible for release!
    # ------------------------------------------------------------------
    f008_ready = store.get_family("F008")
    assert f008_ready["control_status"] == "ready_for_release"
    assert f008_ready["charge_exposure"] == "0.00"

    released = store.sign_off_family_release(
        "F008",
        "A. Patel (Controller)",
        "Verified S0028 price fix and T0007 credit in refreshed snapshot.",
    )
    assert released["control_status"] == "released_to_billing"
    assert released["released_by"] == "A. Patel (Controller)"
    assert released["released_snapshot_id"] == full_import["snapshot_id"]
    assert released["released_run_id"] == full_import["run_id"]

    # ------------------------------------------------------------------
    # TEST 4: Releasing the same family twice MUST NOT generate duplicate
    #         release actions or overwrite the initial release sign-off.
    # ------------------------------------------------------------------
    with pytest.raises(ValueError, match="already released_to_billing"):
        store.sign_off_family_release(
            "F008",
            "Second Approver",
            "Duplicate release attempt",
        )

    release_events = [
        e
        for e in store.list_audit_events(family_id="F008")
        if e["event_type"] == "family_released_to_billing"
    ]
    assert len(release_events) == 1
    assert store.get_family("F008")["released_by"] == "A. Patel (Controller)"

    # Explicit revocation is audited and re-opens ready_for_release cleanly.
    revoked = store.revoke_family_release(
        "F008", "A. Patel (Controller)", "Re-opening for spot check."
    )
    assert revoked["control_status"] == "ready_for_release"


def test_p0_disk_setup_edit_and_resync_also_verifies_remediation(tmp_path):
    """Editing billing_setup.csv on disk and calling sync_all_families() also triggers snapshot remediation."""
    data_copy = tmp_path / "data"
    data_copy.mkdir()
    (data_copy / "documents").symlink_to(Path("data/documents").resolve())
    for fname in (
        "documents_index.csv",
        "billing_setup.csv",
        "billing_one_time_items.csv",
        "saved_extractions_prompt_a.json",
    ):
        shutil.copy2(Path("data") / fname, data_copy / fname)

    store = ControlReviewStore(
        db_path=tmp_path / "disk_sync.db", data_dir=data_copy, results_dir=None
    )
    store.sync_all_families(actor="system", family_ids=["F027"])
    assert store.get_family("F027")["control_status"] == "open_exceptions"

    # Fix F027's planted error (S0095 start_date 2026-03-01 -> 2026-03-31 relative start) on disk!
    with (data_copy / "billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
        fields = list(rows[0].keys())
    for r in rows:
        if r["setup_id"] == "S0095":
            r["start_date"] = "2026-03-31"
    with (data_copy / "billing_setup.csv").open(
        "w", newline="", encoding="utf-8"
    ) as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    store.sync_all_families(actor="Billing Ops", family_ids=["F027"])
    f027 = store.get_family("F027")
    assert f027["control_status"] == "ready_for_release"
    assert f027["charge_exposure"] == "0.00"
    assert all(
        ex["pipeline_state"] == "resolved_by_remediation"
        and ex["disposition"] == "remediated_verified"
        for ex in store.list_exceptions(family_id="F027")
    )


def test_p0_materiality_threshold_and_two_person_variance_approval(tmp_path):
    """Variances >= threshold or with unknown exposure require a separate approver."""
    store = ControlReviewStore(
        db_path=tmp_path / "sod.db",
        data_dir="data",
        results_dir=None,
        approval_threshold=Decimal("1000.00"),
    )
    store.sync_all_families(actor="system", family_ids=["F005", "F008", "F027"])

    # 1. Sub-threshold variance on F027 ($198.10 < $1,000.00): single reviewer suffices.
    f027_exs = store.list_exceptions(family_id="F027")
    assert len(f027_exs) == 1
    assert f027_exs[0]["exposure_amount"] == "198.10"
    f027_after = store.record_exception_decision(
        exception_key=f027_exs[0]["exception_key"],
        disposition="accept_variance_exception",
        reviewer="M. Chen",
        decision_note="Immaterial relative-start rounding concession (< $1,000).",
    )
    assert f027_after["control_status"] == "ready_for_release"
    assert store.list_exceptions(family_id="F027")[0]["approval_required"] == 0

    # 2. Above-threshold variances on F008 ($5,292.00 and $2,500.00 >= $1,000.00):
    for ex in store.list_exceptions(family_id="F008"):
        store.record_exception_decision(
            exception_key=ex["exception_key"],
            disposition="accept_variance_exception",
            reviewer="M. Chen",
            decision_note="Commercial variance waiver requested.",
        )

    f008_pending = store.get_family("F008")
    assert f008_pending["control_status"] == "pending_approval"
    assert f008_pending["pending_approval_count"] == 2

    # Release must remain blocked while pending second-person approval.
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release("F008", "A. Patel", "Blocked by pending approval")

    f008_exs = store.list_exceptions(family_id="F008")
    # Same-person approval (case-insensitive) MUST fail segregation of duties!
    with pytest.raises(ValueError, match="Segregation-of-duties"):
        store.approve_exception_variance(
            exception_key=f008_exs[0]["exception_key"],
            approver="m. chen",
            approval_note="Trying to approve my own variance waiver.",
        )

    # Rejection by controller returns item to hold_billing_fix_setup (held_for_remediation).
    rejected_fam = store.approve_exception_variance(
        exception_key=f008_exs[0]["exception_key"],
        approver="A. Patel (Controller)",
        approval_note="Rejected: Billing Ops must fix renewal unit price.",
        decision="rejected",
    )
    assert rejected_fam["control_status"] == "held_for_remediation"

    # Re-submit waiver and approve both items as a distinct controller.
    store.record_exception_decision(
        exception_key=f008_exs[0]["exception_key"],
        disposition="accept_variance_exception",
        reviewer="M. Chen",
        decision_note="Re-submitted with signed CFO exception memo.",
    )
    for ex in store.list_exceptions(family_id="F008"):
        store.approve_exception_variance(
            exception_key=ex["exception_key"],
            approver="A. Patel (Controller)",
            approval_note="Approved per signed CFO commercial memo.",
            decision="approved",
        )

    f008_approved = store.get_family("F008")
    assert f008_approved["control_status"] == "ready_for_release"
    assert f008_approved["pending_approval_count"] == 0

    # 3. Unknown-exposure mismatch on F005 is treated as above-threshold (never $0).
    f005_qty = next(
        ex
        for ex in store.list_exceptions(family_id="F005")
        if ex["category"] == "recurring_mismatch"
    )
    assert f005_qty["exposure_basis"] == "unknown"
    store.record_exception_decision(
        exception_key=f005_qty["exception_key"],
        disposition="accept_variance_exception",
        reviewer="M. Chen",
        decision_note="Attempting waiver while discount is still unknown.",
    )
    f005_qty_after = next(
        ex
        for ex in store.list_exceptions(family_id="F005")
        if ex["exception_key"] == f005_qty["exception_key"]
    )
    assert f005_qty_after["approval_required"] == 1
    assert f005_qty_after["approval_status"] == "pending_approval"


def test_p0_post_release_snapshot_regression_and_skipped_field_guard(tmp_path):
    """Snapshot regression invalidates prior release; customer mismatch never falsely remediates fields."""
    store = ControlReviewStore(
        db_path=tmp_path / "regression.db", data_dir="data", results_dir=None
    )
    store.sync_all_families(actor="system", family_ids=["F003", "F008"])

    # Release clean F003 on snapshot 1.
    store.sign_off_family_release(
        "F003", "A. Patel (Controller)", "Clean setup verified."
    )
    assert store.get_family("F003")["control_status"] == "released_to_billing"

    with Path("data/billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        setup_rows = list(csv.DictReader(fh))
        setup_fields = list(setup_rows[0].keys())

    # Snapshot 2: Introduce a price error on F003 (S0008) AND corrupt F008's customer_name.
    regressed_rows = []
    for r in setup_rows:
        if r["setup_id"] == "S0008":
            regressed_rows.append({**r, "unit_price": "999.00"})
        elif r["family_id"] == "F008":
            regressed_rows.append({**r, "customer_name": "Wrong Customer LLC"})
        else:
            regressed_rows.append(r)

    store.import_setup_snapshot(
        setup_csv_text=_rows_to_csv_text(regressed_rows, setup_fields),
        actor="Billing Sync Job",
    )

    # 1. F003's release MUST be automatically invalidated and logged in audit_events!
    f003_after = store.get_family("F003")
    assert f003_after["control_status"] == "open_exceptions"
    assert f003_after["released_by"] is None
    assert f003_after["released_snapshot_id"] is None
    f003_events = [e["event_type"] for e in store.list_audit_events(family_id="F003")]
    assert "family_release_invalidated" in f003_events

    # 2. F008's original unit_price and one-time credit mismatches MUST NOT be falsely marked
    #    resolved_by_remediation just because customer_mismatch skipped field comparison!
    f008_exs = store.list_exceptions(family_id="F008")
    assert all(ex["pipeline_state"] == "active" for ex in f008_exs)
    assert all(ex["disposition"] != "remediated_verified" for ex in f008_exs)


def test_adjudicating_evidence_quote_and_unstated_discount_recomputes_validation(
    tmp_path,
):
    store = ControlReviewStore(
        db_path=tmp_path / "adjudicate.db",
        data_dir="data",
        results_dir=None,
    )
    store.sync_all_families(family_ids=["F005", "F013", "F034"])

    # 1. F013 is initially blocked by 1 unverified quote on AMD-0013-01.
    f013_before = store.get_family("F013")
    assert f013_before["control_status"] == "blocked_evidence"
    assert f013_before["open_mismatch_count"] == 0

    blocker = store.list_exceptions(family_id="F013")[0]
    assert blocker["category"] == "evidence_gate_hold"
    assert blocker["doc_id"] == "AMD-0013-01"

    f013_after = store.adjudicate_document_override(
        family_id="F013",
        doc_id=blocker["doc_id"],
        action_type="verify_evidence_quote",
        field_path=blocker["field_name"],
        reviewer="S. Gomez",
        rationale="Verified table cell quote visually on AMD-0013-01 page 1.",
        exception_key=blocker["exception_key"],
    )
    # Unlocking the evidence gate immediately surfaces both hidden billing setup errors!
    assert f013_after["control_status"] == "open_exceptions"
    assert f013_after["open_blocker_count"] == 0
    assert f013_after["open_mismatch_count"] == 2
    blocker_after = next(
        ex
        for ex in store.list_exceptions(family_id="F013")
        if ex["exception_key"] == blocker["exception_key"]
    )
    assert blocker_after["pipeline_state"] == "resolved_by_override"

    # 2. F034 starts with €1,152.00 quantified exposure because RNW-0034-01 PLT-CORE
    #    has an unstated null discount alongside a 1 vs. 3 quantity mismatch (€36,594.00).
    f034_before = store.get_family("F034")
    assert f034_before["charge_exposure"] == "1152.00"
    disc_review = next(
        ex
        for ex in store.list_exceptions(family_id="F034")
        if ex["category"] == "term_ambiguity_review" and ex["sku"] == "PLT-CORE"
    )
    assert disc_review["doc_id"] == "RNW-0034-01"

    f034_after = store.adjudicate_document_override(
        family_id="F034",
        doc_id="RNW-0034-01",
        action_type="confirm_zero_discount",
        field_path="PLT-CORE",
        reviewer="S. Gomez",
        rationale="Confirmed RNW-0034-01 narrative text grants no discount on PLT-CORE (0%).",
        exception_key=disc_review["exception_key"],
    )
    assert f034_after["charge_exposure"] == "37746.00"

    # 3. F005 has AMD-0005-01 hallucinating billing_frequency from "por unidad / mes"
    #    AND added SKU SSO-ADD with an unstated 0% discount alongside its quantity mismatch.
    amd_freq_ex = next(
        ex
        for ex in store.list_exceptions(family_id="F005")
        if ex["exception_key"].endswith("|amendment_billing_frequency")
    )
    store.adjudicate_document_override(
        family_id="F005",
        doc_id="AMD-0005-01",
        action_type="clear_amendment_frequency",
        field_path="billing_frequency",
        reviewer="S. Gomez",
        rationale="Quote 'por unidad / mes' is unit price rate, not billing cadence.",
        exception_key=amd_freq_ex["exception_key"],
    )
    sso_disc_ex = next(
        ex
        for ex in store.list_exceptions(
            family_id="F005", include_resolved_by_override=False
        )
        if ex["category"] == "term_ambiguity_review" and ex["sku"] == "SSO-ADD"
    )
    f005_after = store.adjudicate_document_override(
        family_id="F005",
        doc_id="AMD-0005-01",
        action_type="confirm_zero_discount",
        field_path="SSO-ADD",
        reviewer="S. Gomez",
        rationale="Added product SSO-ADD on AMD-0005-01 has no discount (0%).",
        exception_key=sso_disc_ex["exception_key"],
    )
    assert f005_after["open_review_count"] == 0
    assert f005_after["open_mismatch_count"] == 1
    assert f005_after["charge_exposure"] != "0.00"


def test_audit_events_ledger_is_append_only_and_rejects_blank_inputs(tmp_path):
    db_file = tmp_path / "immutable.db"
    store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    store.sync_all_families(family_ids=["F008"])

    ex = store.list_exceptions(family_id="F008")[0]
    with pytest.raises(ValueError, match="Reviewer name is required"):
        store.record_exception_decision(
            ex["exception_key"], "hold_billing_fix_setup", "  ", "Some note"
        )
    with pytest.raises(ValueError, match="Decision rationale is required"):
        store.record_exception_decision(
            ex["exception_key"], "hold_billing_fix_setup", "Reviewer", ""
        )

    events = store.list_audit_events()
    assert len(events) >= 1

    with sqlite3.connect(str(db_file)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE audit_events SET actor = 'tampered' WHERE event_id = ?",
                (events[0]["event_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM audit_events WHERE event_id = ?",
                (events[0]["event_id"],),
            )


def test_streamlit_control_workbench_headless_workflow(tmp_path, monkeypatch):
    db_file = tmp_path / "ui_test.db"
    monkeypatch.setenv("CONTRACT_BILLING_DB_PATH", str(db_file))

    seed_store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    seed_store.sync_all_families(family_ids=["F003", "F008"])

    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    assert not at.exception

    # Verify Audit history renders cleanly even before a family is selected.
    at.sidebar.radio[0].set_value("audit_history")
    at.run()
    assert not at.exception

    # Switch to Review queue, filter to F008, and enter reviewer identity in sidebar.
    at.sidebar.radio[0].set_value("review_queue")
    at.sidebar.text_input[0].set_value("F008")
    at.sidebar.text_input[1].set_value("E. Rivera (RevOps)")
    at.run()
    assert not at.exception

    # Verify active setup mismatch dropdown does NOT offer self-attested remediated_verified!
    disp_selects = [s for s in at.selectbox if s.label == "Control Disposition"]
    assert len(disp_selects) == 1
    assert "remediated_verified" not in disp_selects[0].options
    assert "confirmed_contract_term" not in disp_selects[0].options

    # Submit an above-threshold variance waiver as E. Rivera -> renders 2nd-person approval form!
    disp_selects[0].set_value("accept_variance_exception")
    at.text_area[0].set_value(
        "Requesting commercial variance waiver on F008 discrepancy."
    )
    submit_btns = [b for b in at.button if "Save Review Decision" in b.label]
    assert len(submit_btns) == 1
    submit_btns[0].click()
    at.run()
    assert not at.exception

    # Switch sidebar user to a distinct Controller and approve the variance in the UI!
    at.sidebar.text_input[1].set_value("A. Patel (Controller)")
    at.run()
    assert not at.exception

    approve_btns = [b for b in at.button if "Approve Variance Exception" in b.label]
    assert len(approve_btns) == 1
    at.text_area[-1].set_value("Approved per signed CFO variance memo.")
    approve_btns[0].click()
    at.run()
    assert not at.exception

    store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    approved = [
        ex
        for ex in store.list_exceptions(family_id="F008")
        if ex["approval_status"] == "approved"
    ]
    assert len(approved) == 1
    assert approved[0]["reviewer"] == "E. Rivera (RevOps)"
    assert approved[0]["approved_by"] == "A. Patel (Controller)"


def test_day5_control_store_and_ui_handle_missing_setup_customer_mismatch_and_currency_flip(
    tmp_path, monkeypatch
):
    data_copy = tmp_path / "data"
    data_copy.mkdir()
    (data_copy / "documents").symlink_to(Path("data/documents").resolve())
    for fname in (
        "documents_index.csv",
        "billing_one_time_items.csv",
        "saved_extractions_prompt_a.json",
    ):
        shutil.copy2(Path("data") / fname, data_copy / fname)

    with Path("data/billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        orig_rows = list(csv.DictReader(fh))
        fieldnames = list(orig_rows[0].keys())

    # Mutate setup rows:
    # - Drop F004 completely (missing_setup -> full USD revenue leakage, open_exceptions)
    # - Change customer_name on F003 (customer_mismatch -> open_exceptions, NEVER ready_for_release)
    # - Flip currency on F008 to EUR (first-class currency mismatch -> open_exceptions)
    mutated_rows = []
    for row in orig_rows:
        if row["family_id"] == "F004":
            continue
        if row["family_id"] == "F003":
            mutated_rows.append({**row, "customer_name": "Wrong Entity Corp."})
        elif row["family_id"] == "F008":
            mutated_rows.append({**row, "currency": "EUR"})
        else:
            mutated_rows.append(row)

    with (data_copy / "billing_setup.csv").open(
        "w", newline="", encoding="utf-8"
    ) as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(mutated_rows)

    db_file = tmp_path / "edge_cases.db"
    store = ControlReviewStore(
        db_path=db_file, data_dir=data_copy, results_dir=None
    )
    store.sync_all_families(family_ids=["F003", "F004", "F008"])

    # 1. F003 customer_mismatch is blocked from release with an active customer_name exception.
    f003 = store.get_family("F003")
    assert f003["control_status"] == "open_exceptions"
    f003_ex = store.list_exceptions(family_id="F003")
    assert len(f003_ex) == 1
    assert f003_ex[0]["field_name"] == "customer_name"
    assert f003_ex[0]["expected_value"] == "Starling Foods Co."
    assert f003_ex[0]["configured_value"] == "Wrong Entity Corp."
    assert len(f003_ex[0]["evidence"]) == 1

    # 2. F004 missing_setup flags coverage mismatches and preserves contract customer/currency.
    f004 = store.get_family("F004")
    assert f004["control_status"] == "open_exceptions"
    assert f004["customer_name"] == "Zephyr Manufacturing Inc."
    assert f004["currency"] == "USD"
    f004_ex = store.list_exceptions(family_id="F004")
    assert any(
        ex["field_name"] == "coverage" and ex["setup_target_id"] == "missing"
        for ex in f004_ex
    )

    # 3. F008 currency flip surfaces first-class currency mismatch exceptions with PDF quotes.
    f008 = store.get_family("F008")
    assert f008["control_status"] == "open_exceptions"
    f008_curr_ex = [
        ex
        for ex in store.list_exceptions(family_id="F008")
        if ex["field_name"] == "currency"
    ]
    assert len(f008_curr_ex) == 4
    assert all(
        ex["expected_value"] == "USD"
        and ex["configured_value"] == "EUR"
        and len(ex["evidence"]) >= 1
        for ex in f008_curr_ex
    )

    # 4. Headless Streamlit UI renders all three edge-case families cleanly without exceptions.
    monkeypatch.setenv("CONTRACT_BILLING_DB_PATH", str(db_file))
    monkeypatch.setenv("CONTRACT_BILLING_DATA_DIR", str(data_copy))
    monkeypatch.setenv("CONTRACT_BILLING_RESULTS_DIR", str(tmp_path / "no_results"))
    for fid in ("F003", "F004", "F008"):
        at = AppTest.from_file(APP_PATH, default_timeout=30)
        at.run()
        assert not at.exception
        at.sidebar.radio[0].set_value("review_queue")
        at.sidebar.text_input[0].set_value(fid)
        at.run()
        assert not at.exception, (
            f"Streamlit UI raised exception on {fid}: {at.exception}"
        )


def test_phase1_exposure_state_distinctions_and_calculation_state_checks(tmp_path):
    """Verify confirmed zero, quantified, partially quantified, unquantified, and comparison-blocked states."""
    import pandas as pd

    from app import (
        _build_currency_overview_df,
        _family_exposure_label,
        _family_exposure_summary_text,
        _family_numeric_amounts,
    )
    from contract_billing.review_store import classify_family_exposure

    db_file = tmp_path / "phase1_states.db"
    store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    store.sync_all_families(
        actor="system",
        family_ids=["F001", "F002", "F003", "F005", "F008", "F013", "F034"],
    )

    # 1. Comparison blocked by insufficient evidence (F001, F013): never presented as $0.00.
    f001 = store.get_family("F001")
    assert f001["comparison_completed"] == 0
    assert f001["exposure_state"] == "comparison_blocked"
    assert _family_numeric_amounts(f001) == (None, None, None)
    assert "insufficient evidence" in _family_exposure_label(f001).lower()
    assert "$0.00" not in _family_exposure_summary_text(f001)

    # Rejecting F001's quote moves control_status to held_for_remediation,
    # yet comparison_completed remains 0 -> still comparison_blocked!
    f001_ex = store.list_exceptions(family_id="F001")[0]
    f001_held = store.record_exception_decision(
        exception_key=f001_ex["exception_key"],
        disposition="hold_billing_fix_setup",
        reviewer="S. Gomez",
        decision_note="Holding billing until quote discrepancy is resolved.",
    )
    assert f001_held["control_status"] == "held_for_remediation"
    assert f001_held["comparison_completed"] == 0
    assert f001_held["exposure_state"] == "comparison_blocked"
    assert _family_numeric_amounts(f001_held) == (None, None, None)

    # 2. Confirmed zero exposure (F003): comparison completed, 0 unquantified items, $0.00 amounts.
    f003 = store.get_family("F003")
    assert f003["comparison_completed"] == 1
    assert f003["unquantified_finding_count"] == 0
    assert f003["exposure_state"] == "confirmed_zero"
    assert _family_numeric_amounts(f003) == (0.0, 0.0, 0.0)
    assert _family_exposure_label(f003) == "Confirmed zero exposure"

    # 3. Quantified financial exposure: charge variance (F008) & cadence-only variance (F002).
    f008 = store.get_family("F008")
    assert f008["comparison_completed"] == 1
    assert f008["unquantified_finding_count"] == 0
    assert f008["exposure_state"] == "quantified"
    assert _family_numeric_amounts(f008) == (7792.0, 7792.0, 0.0)
    assert _family_exposure_label(f008) == "Quantified exposure"

    # F002 has $0.00 full-term charge variance but $2,821.50 quantified 1st-period cadence variance.
    f002 = store.get_family("F002")
    assert f002["comparison_completed"] == 1
    assert f002["unquantified_finding_count"] == 0
    assert f002["exposure_state"] == "quantified"
    assert _family_numeric_amounts(f002) == (0.0, 0.0, 2821.5)
    assert "cadence" in _family_exposure_label(f002).lower()

    # 4. Unquantified exposure (F005): comparison completed, 0.00 stored, unquantified items > 0.
    f005 = store.get_family("F005")
    assert f005["comparison_completed"] == 1
    assert f005["unquantified_finding_count"] > 0
    assert f005["exposure_state"] == "unquantified"
    assert _family_numeric_amounts(f005) == (None, None, None)
    assert _family_exposure_label(f005) == "Unquantified exposure"
    assert "€0.00" not in _family_exposure_summary_text(f005)

    # 5. Partially quantified exposure (F034): preserves valid €1,152.00 amount while flagging unquantified items.
    f034 = store.get_family("F034")
    assert f034["comparison_completed"] == 1
    assert f034["unquantified_finding_count"] == 2
    assert f034["exposure_state"] == "partially_quantified"
    assert _family_numeric_amounts(f034) == (1152.0, 1152.0, None)
    assert "partially quantified" in _family_exposure_label(f034).lower()
    assert "€1,152.00" in _family_exposure_summary_text(f034)

    # Unlocking F013's evidence quote transitions comparison_blocked -> unquantified
    # (narrative OF-2025-0013 has unstated discount_percent=None on mismatched SKUs),
    # and confirming 0% discount then transitions unquantified -> quantified!
    f013_blocker = store.list_exceptions(family_id="F013")[0]
    f013_unlocked = store.adjudicate_document_override(
        family_id="F013",
        doc_id=f013_blocker["doc_id"],
        action_type="verify_evidence_quote",
        field_path=f013_blocker["field_name"],
        reviewer="S. Gomez",
        rationale="Verified multi-line quote on PDF.",
        exception_key=f013_blocker["exception_key"],
    )
    assert f013_unlocked["comparison_completed"] == 1
    assert f013_unlocked["exposure_state"] == "unquantified"

    for disc_ex in [
        ex
        for ex in store.list_exceptions(
            family_id="F013", include_resolved_by_override=False
        )
        if ex["category"] == "term_ambiguity_review"
        and ex["field_name"] == "discount_percent"
    ]:
        f013_unlocked = store.adjudicate_document_override(
            family_id="F013",
            doc_id=disc_ex["doc_id"],
            action_type="confirm_zero_discount",
            field_path=disc_ex["sku"],
            reviewer="S. Gomez",
            rationale="Confirmed OF-2025-0013 narrative grants no discount (0%).",
            exception_key=disc_ex["exception_key"],
        )
    assert f013_unlocked["exposure_state"] == "quantified"
    assert Decimal(f013_unlocked["charge_exposure"]) > Decimal("0.00")

    # 6. Never infer unknown exposure solely from blocked control_status when calculation state is present.
    assert (
        classify_family_exposure(
            {
                "control_status": "blocked_evidence",
                "comparison_completed": 1,
                "unquantified_finding_count": 0,
                "charge_exposure": "1500.00",
                "cadence_exposure": "0.00",
            }
        )
        == "quantified"
    )
    assert (
        classify_family_exposure(
            {
                "control_status": "held_for_remediation",
                "comparison_completed": 1,
                "unquantified_finding_count": 0,
                "charge_exposure": "0.00",
                "cadence_exposure": "0.00",
            }
        )
        == "confirmed_zero"
    )

    # 7. Overview DataFrame keeps NaN for blocked/unquantified and 0.0 for confirmed zero.
    usd_df = _build_currency_overview_df([f001_held, f003, f008])
    assert usd_df["Charge exposure"].dtype == "float64"
    assert pd.isna(usd_df.loc[usd_df["Family"] == "F001", "Charge exposure"].iloc[0])
    assert usd_df.loc[usd_df["Family"] == "F003", "Charge exposure"].iloc[0] == 0.0
    assert usd_df.loc[usd_df["Family"] == "F008", "Charge exposure"].iloc[0] == 7792.0

    # 8. Opening a pre-migration SQLite DB without exposure-state columns backfills accurately.
    legacy_db = tmp_path / "legacy_pre_phase1.db"
    shutil.copy2(db_file, legacy_db)
    with sqlite3.connect(str(legacy_db)) as conn:
        conn.execute(
            "UPDATE families SET comparison_completed = 1, unquantified_finding_count = 0"
        )
        # Drop the two new columns via SQLite 3.35+ ALTER TABLE DROP COLUMN to simulate pre-Phase-1 DB.
        conn.execute("ALTER TABLE families DROP COLUMN comparison_completed")
        conn.execute("ALTER TABLE families DROP COLUMN unquantified_finding_count")

    migrated_store = ControlReviewStore(
        db_path=legacy_db, data_dir="data", results_dir=None
    )
    assert migrated_store.get_family("F001")["exposure_state"] == "comparison_blocked"
    assert migrated_store.get_family("F003")["exposure_state"] == "confirmed_zero"
    assert migrated_store.get_family("F005")["exposure_state"] == "unquantified"
    assert migrated_store.get_family("F008")["exposure_state"] == "quantified"
    assert migrated_store.get_family("F034")["exposure_state"] == "partially_quantified"


def test_phase2_overview_usability_currency_separation_sorting_and_navigation_persistence(
    tmp_path, monkeypatch
):
    """Verify Overview counts, USD/EUR separation, numeric sorting, and stateful navigation to Review queue."""
    import pandas as pd

    db_file = tmp_path / "phase2_overview.db"
    monkeypatch.setenv("CONTRACT_BILLING_DB_PATH", str(db_file))

    seed_store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    seed_store.sync_all_families(
        family_ids=[
            "F001",  # USD blocked_evidence
            "F002",  # USD cadence quantified ($2,821.50)
            "F003",  # USD confirmed_zero ($0.00)
            "F005",  # EUR unquantified
            "F006",  # EUR blocked_evidence
            "F008",  # USD quantified (+$7,792.00)
            "F018",  # EUR quantified (+€2,177.34)
            "F034",  # EUR partially_quantified (+€1,152.00)
            "F047",  # USD quantified (-$1,440.00 net variance)
        ]
    )

    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    assert not at.exception

    # Default view is Overview with portfolio-wide summary + filtered contract families.
    subheaders = [s.value for s in at.subheader]
    assert "Portfolio-wide summary" in subheaders
    assert "Filtered contract families" in subheaders

    captions_text = "\n".join(c.value for c in at.caption)
    # 8 of 9 seeded families need action (F003 is ready_for_release): 4 USD + 4 EUR.
    assert "Showing 8 of 9 portfolio contract families" in captions_text
    assert "4 of 5 USD" in captions_text
    assert "4 of 4 EUR" in captions_text

    # Separate USD and EUR tables are rendered with float64 numeric columns.
    assert len(at.dataframe) == 2
    usd_df = at.dataframe[0].value
    eur_df = at.dataframe[1].value
    assert set(usd_df["Family"]) == {"F001", "F002", "F008", "F047"}
    assert set(eur_df["Family"]) == {"F005", "F006", "F018", "F034"}

    for df in (usd_df, eur_df):
        for num_col in ("Charge exposure", "Net variance", "1st-period cadence"):
            assert str(df[num_col].dtype) == "float64"

    # Blocked & unquantified rows are NaN (never 0.0), while quantified amounts sort numerically.
    assert pd.isna(usd_df.loc[usd_df["Family"] == "F001", "Charge exposure"].iloc[0])
    assert pd.isna(eur_df.loc[eur_df["Family"] == "F005", "Charge exposure"].iloc[0])
    assert pd.isna(eur_df.loc[eur_df["Family"] == "F006", "Charge exposure"].iloc[0])
    assert eur_df.loc[eur_df["Family"] == "F034", "Charge exposure"].iloc[0] == 1152.0
    assert usd_df.loc[usd_df["Family"] == "F047", "Net variance"].iloc[0] == -1440.0

    usd_sorted_by_net = usd_df.sort_values("Net variance", na_position="last")
    assert list(usd_sorted_by_net["Family"]) == ["F047", "F002", "F008", "F001"]

    # Concise financial status labels replace technical pipeline terms.
    assert set(usd_df["Review status"]).issubset(
        {"Evidence blocked", "Open exceptions", "Billing hold", "Pending approval", "Ready for release", "Released to billing"}
    )

    # Set reviewer, filter to Open exceptions + EUR, select F034 on Overview, and navigate directly to Review queue.
    at.sidebar.text_input[1].set_value("J. Alvarez")
    at.sidebar.selectbox[0].set_value("open_exceptions")
    at.sidebar.selectbox[1].set_value("EUR")
    at.run()
    assert not at.exception

    # Only EUR dataframe renders when filtered to EUR (3 of 9 portfolio / 3 of 4 EUR).
    assert len(at.dataframe) == 1
    filtered_captions = "\n".join(c.value for c in at.caption)
    assert "Showing 3 of 9 portfolio contract families" in filtered_captions

    overview_picker = [
        s for s in at.selectbox if "open in Review queue" in s.label
    ][0]
    overview_picker.set_value("F034")
    at.run()
    assert not at.exception

    open_btn = [b for b in at.button if b.label == "Open in Review queue"][0]
    open_btn.click()
    at.run()
    assert not at.exception

    # Verify navigation switched to Review queue and preserved selected family, filters, currency, and reviewer!
    assert at.sidebar.radio[0].value == "review_queue"
    assert at.sidebar.text_input[1].value == "J. Alvarez"
    assert at.sidebar.selectbox[0].value == "open_exceptions"
    assert at.sidebar.selectbox[1].value == "EUR"

    queue_picker = [
        s for s in at.selectbox if s.label.startswith("Contract family (")
    ][0]
    assert queue_picker.value == "F034"
    markdown_blob = "\n".join(m.value for m in at.markdown)
    assert "F034:" in markdown_blob
    assert "Partially quantified" in markdown_blob


def test_steps11_12_timing_vs_full_term_variance_warnings_and_humanized_labels(
    tmp_path,
):
    """Verify timing-only vs full-term over/underbilling, multi-discrepancy isolation, and zero-omitting warnings."""
    from app import (
        _build_exception_impact_summary,
        _build_family_gate_message,
        _format_exception_value,
        _format_exception_variance_cell,
        _format_family_selector_option,
        _humanize_exception_description,
        _humanize_exception_title,
        _status_badge_markdown,
    )

    store = ControlReviewStore(
        db_path=tmp_path / "steps11_12.db",
        data_dir="data",
        results_dir=None,
    )
    target_fams = [
        "F001",
        "F002",
        "F003",
        "F005",
        "F008",
        "F013",
        "F020",
        "F021",
        "F026",
        "F034",
    ]
    store.sync_all_families(actor="system", family_ids=target_fams)

    # 1. Timing-only discrepancies (F002 & F020): never labeled generic Overbilling/Underbilling,
    #    never combined with full-term charge exposure, and explicitly note unchanged full-term charges.
    for fid in ("F002", "F020"):
        fam = store.get_family(fid)
        bundle = store.build_family_runtime_bundle(fid)
        exs = store.list_exceptions(family_id=fid)
        assert len(exs) == 1
        ex = exs[0]
        assert ex["exposure_basis"] == "first_period_cadence"
        assert Decimal(fam["charge_exposure"]) == Decimal("0.00")
        assert Decimal(fam["cadence_exposure"]) > Decimal("0.00")

        cell_txt = _format_exception_variance_cell(ex)
        assert "1st-period timing" in cell_txt
        assert "Overbilling" not in cell_txt
        assert "Underbilling" not in cell_txt

        impact = _build_exception_impact_summary(ex, fam, bundle)
        assert impact["heading"] == "First-period billing timing impact"
        assert "timing" in impact["classification"].lower()
        assert "overbilling" not in impact["classification"].lower()
        assert "Configured first-period charge exceeds the expected contractual charge" in impact["explanation"]
        assert "Total contractual charges across the full term remain unchanged" in impact["explanation"]

    # 2. Multi-discrepancy family (simultaneous cadence + full-term charge error on F008):
    #    first-period cadence exposure is NOT double-counted into charge_exposure, and
    #    timing impact does NOT falsely state full-term charges remain unchanged!
    with Path("data/billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        setup_rows = list(csv.DictReader(fh))
        setup_fields = list(setup_rows[0].keys())
    multi_rows = [
        {**r, "billing_frequency": "quarterly"}
        if r["setup_id"] == "S0028"
        else r
        for r in setup_rows
    ]
    multi_store = ControlReviewStore(
        db_path=tmp_path / "multi_disc.db",
        data_dir="data",
        results_dir=None,
    )
    multi_store.sync_all_families(actor="system", family_ids=["F008"])
    multi_store.import_setup_snapshot(
        setup_csv_text=_rows_to_csv_text(multi_rows, setup_fields),
        actor="test",
    )
    f008_multi = multi_store.get_family("F008")
    f008_multi_bundle = multi_store.build_family_runtime_bundle("F008")
    # Full-term charge exposure remains $7,792.00 ($5,292 price + $2,500 credit), NOT combined with cadence!
    assert Decimal(f008_multi["charge_exposure"]) == Decimal("7792.00")
    assert Decimal(f008_multi["cadence_exposure"]) > Decimal("0.00")
    cad_ex = next(
        e
        for e in multi_store.list_exceptions(family_id="F008")
        if e["exposure_basis"] == "first_period_cadence"
    )
    multi_impact = _build_exception_impact_summary(
        cad_ex, f008_multi, f008_multi_bundle
    )
    assert "remain unchanged" not in multi_impact["explanation"]
    assert "kept separate" in multi_impact["explanation"]

    # Also verify unquantified siblings prevent claiming full-term charges are unchanged.
    unquant_impact = _build_exception_impact_summary(
        cad_ex,
        {
            **f008_multi,
            "charge_exposure": "0.00",
            "net_charge_variance": "0.00",
            "unquantified_finding_count": 1,
        },
        None,
    )
    assert "remain unchanged" not in unquant_impact["explanation"]
    assert "unquantified" in unquant_impact["explanation"].lower()

    # 3. Full-term financial discrepancies retain Overbilling / Underbilling classification.
    f008 = store.get_family("F008")
    f008_bundle = store.build_family_runtime_bundle("F008")
    for ex in store.list_exceptions(family_id="F008"):
        assert "Overbilling" in _format_exception_variance_cell(ex)
        imp = _build_exception_impact_summary(ex, f008, f008_bundle)
        assert imp["classification"] == "Potential overbilling"

    f021 = store.get_family("F021")
    f021_bundle = store.build_family_runtime_bundle("F021")
    f021_ex = store.list_exceptions(family_id="F021")[0]
    assert "Underbilling" in _format_exception_variance_cell(f021_ex)
    assert (
        _build_exception_impact_summary(f021_ex, f021, f021_bundle)[
            "classification"
        ]
        == "Potential underbilling"
    )

    # 4. Warning messages omit zero-count categories and use grammatical singular/plural forms.
    msg_f001 = _build_family_gate_message(store.get_family("F001"))
    assert "1 unverified contract quote" in msg_f001
    assert "0 " not in msg_f001 and "(s)" not in msg_f001

    msg_f002 = _build_family_gate_message(store.get_family("F002"))
    assert msg_f002 == "Release blocked — Resolve 1 open billing discrepancy before release."

    msg_f008 = _build_family_gate_message(f008)
    assert msg_f008 == "Release blocked — Resolve 2 open billing discrepancies before release."

    msg_f005 = _build_family_gate_message(store.get_family("F005"))
    assert "1 open billing discrepancy and 2 contract term reviews" in msg_f005
    assert "0 " not in msg_f005

    # 5. Customer selector, status badge colors, and humanized titles/descriptions free of snake_case.
    for fid in target_fams:
        fam = store.get_family(fid)
        sel_txt = _format_family_selector_option(fam)
        assert fam["family_id"] in sel_txt and fam["customer_name"] in sel_txt
        assert "Confirmed zero" not in sel_txt and "Partially quantified" not in sel_txt

        badge_md = _status_badge_markdown(fam["control_status"])
        if fam["control_status"] != "released_to_billing":
            assert ":green-badge[" not in badge_md

        bundle = store.build_family_runtime_bundle(fid)
        for ex in store.list_exceptions(family_id=fid):
            title = _humanize_exception_title(ex)
            desc = _humanize_exception_description(ex)
            c_val = _format_exception_value(ex, "contract")
            b_val = _format_exception_value(ex, "configured")
            for text in (title, desc, c_val, b_val):
                assert "unit_price" not in text
                assert "billing_frequency" not in text
                assert "discount_percent" not in text
                assert "line_items[" not in text
                assert "one_time." not in text
                assert "<BillingFrequency" not in text

    f026_titles = [
        _humanize_exception_title(e)
        for e in store.list_exceptions(family_id="F026")
    ]
    assert all("Unexpected billing item" in t for t in f026_titles)


def test_steps11_12_headless_ui_across_key_families(tmp_path, monkeypatch):
    """Verify headless Streamlit rendering, 5-column exception table, tabs, and customer switching."""
    db_file = tmp_path / "ui_steps11_12.db"
    monkeypatch.setenv("CONTRACT_BILLING_DB_PATH", str(db_file))

    fids = ["F001", "F002", "F003", "F005", "F008", "F013", "F020", "F034"]
    seed_store = ControlReviewStore(
        db_path=db_file, data_dir="data", results_dir=None
    )
    seed_store.sync_all_families(family_ids=fids)

    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    assert not at.exception

    # Navigate from Overview directly to F008 in Review queue with "all" filter enabled.
    at.sidebar.selectbox[0].set_value("all")
    at.sidebar.text_input[1].set_value("E. Rivera")
    at.run()
    assert not at.exception

    overview_picker = [
        s for s in at.selectbox if "open in Review queue" in s.label
    ][0]
    overview_picker.set_value("F008")
    at.run()
    open_btn = [b for b in at.button if b.label == "Open in Review queue"][0]
    open_btn.click()
    at.run()
    assert not at.exception

    # Verify shortened customer review tabs.
    assert [t.label for t in at.tabs] == [
        "Exceptions & evidence",
        "Billing reconciliation",
    ]

    # Verify F008 renders compact 5-column exception table without raw snake_case columns.
    ex_df_f008 = at.dataframe[0].value
    assert list(ex_df_f008.columns) == [
        "Issue",
        "Contract value",
        "Configured billing value",
        "Modeled variance",
        "Review status",
    ]
    assert len(ex_df_f008) == 2
    assert all("Overbilling" in v for v in ex_df_f008["Modeled variance"])

    # Cycle through every requested verification family in Review queue and confirm clean render.
    for fid in fids:
        queue_picker = [
            s for s in at.selectbox if s.label.startswith("Contract family (")
        ][0]
        queue_picker.set_value(fid)
        at.run()
        assert not at.exception, f"UI error on {fid}: {at.exception}"
        if fid in ("F002", "F020"):
            timing_df = at.dataframe[0].value
            assert "1st-period timing" in timing_df["Modeled variance"].iloc[0]
            assert "Overbilling" not in timing_df["Modeled variance"].iloc[0]
