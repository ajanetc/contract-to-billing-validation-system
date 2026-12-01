"""Unit, state-machine, and headless Streamlit UI tests for the Day 5 control workflow."""

from __future__ import annotations

import ast
import csv
import hashlib
import shutil
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from contract_billing.pdf_evidence import render_highlighted_pdf_page
from contract_billing.review_store import ControlReviewStore

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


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
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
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
    assert summary["status_counts"]["released_to_billing"] == 0


def test_full_exception_to_release_control_lifecycle_and_resync_persistence(tmp_path):
    store = ControlReviewStore(
        db_path=tmp_path / "control.db",
        data_dir="data",
        results_dir=None,
    )
    store.sync_all_families(family_ids=["F003", "F008"])

    # Clean family F003 starts directly in ready_for_release.
    f003 = store.get_family("F003")
    assert f003["control_status"] == "ready_for_release"

    # F008 starts in open_exceptions with $7,792.00 exposure across 2 mismatches (S0028 + missing credit).
    f008 = store.get_family("F008")
    assert f008["control_status"] == "open_exceptions"
    assert f008["charge_exposure"] == "7792.00"
    assert f008["open_mismatch_count"] == 2

    # Release gate must reject sign-off while exceptions are pending.
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release("F008", "J. Controller", "Premature release")

    f008_exceptions = store.list_exceptions(family_id="F008")
    assert len(f008_exceptions) == 2
    assert all(len(ex["evidence"]) >= 1 for ex in f008_exceptions)
    assert any(ex["setup_target_id"] == "S0028" for ex in f008_exceptions)

    # Step 1: Reviewer confirms setup errors and places billing on hold with ticket BILL-901.
    for ex in f008_exceptions:
        store.record_exception_decision(
            exception_key=ex["exception_key"],
            disposition="hold_billing_fix_setup",
            reviewer="M. Chen",
            decision_note="Verified contract vs. setup discrepancy; ticketed Billing Ops.",
            remediation_ticket="BILL-901",
        )

    held = store.get_family("F008")
    assert held["control_status"] == "held_for_remediation"

    # Release gate must still block while held_for_remediation!
    with pytest.raises(ValueError, match="Cannot release F008"):
        store.sign_off_family_release("F008", "J. Controller", "Still awaiting fix")

    # Re-syncing must preserve reviewer decisions and remediation tickets.
    store.sync_all_families(family_ids=["F008"])
    persisted = store.list_exceptions(family_id="F008")
    assert all(ex["disposition"] == "hold_billing_fix_setup" for ex in persisted)
    assert all(ex["remediation_ticket"] == "BILL-901" for ex in persisted)

    # Step 2: Billing Ops fixes setup; reviewer marks both remediated_verified.
    for ex in persisted:
        store.record_exception_decision(
            exception_key=ex["exception_key"],
            disposition="remediated_verified",
            reviewer="M. Chen",
            decision_note="Confirmed S0028 price updated to $4,410.00 and $2,500 credit added.",
            remediation_ticket="BILL-901",
        )

    ready = store.get_family("F008")
    assert ready["control_status"] == "ready_for_release"

    # Step 3: Controller authorizes release to billing, then tests revocation.
    released = store.sign_off_family_release(
        "F008", "A. Patel (Controller)", "All exceptions remediated and verified."
    )
    assert released["control_status"] == "released_to_billing"
    assert released["released_by"] == "A. Patel (Controller)"

    revoked = store.revoke_family_release(
        "F008", "A. Patel (Controller)", "Re-opening for spot audit."
    )
    assert revoked["control_status"] == "ready_for_release"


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
        for ex in store.list_exceptions(family_id="F005", include_resolved_by_override=False)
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

    # Pre-seed a focused 2-family DB so headless UI test runs in ~1s while exercising full app.py.
    seed_store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    seed_store.sync_all_families(family_ids=["F003", "F008"])

    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    assert not at.exception

    # Enter controller identity in sidebar and filter directly to F008.
    at.sidebar.text_input[0].set_value("E. Rivera (Controller)")
    at.sidebar.text_input[1].set_value("F008")
    at.run()
    assert not at.exception

    # Fill the review decision rationale on F008's active exception and submit.
    assert len(at.text_area) >= 1
    at.text_area[0].set_value(
        "Confirmed RNW-0008-01 p.2 states $4,410.00 vs. configured $4,851.00; holding billing."
    )
    submit_btns = [b for b in at.button if "Save Review Decision" in b.label]
    assert len(submit_btns) == 1
    submit_btns[0].click()
    at.run()
    assert not at.exception

    # Verify the decision and audit event were persisted to SQLite.
    store = ControlReviewStore(db_path=db_file, data_dir="data", results_dir=None)
    decided = [
        ex
        for ex in store.list_exceptions(family_id="F008")
        if ex["reviewer"] == "E. Rivera (Controller)"
    ]
    assert len(decided) == 1
    assert decided[0]["disposition"] == "hold_billing_fix_setup"
    audit_actors = [e["actor"] for e in store.list_audit_events(family_id="F008")]
    assert "E. Rivera (Controller)" in audit_actors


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
        ex for ex in store.list_exceptions(family_id="F008") if ex["field_name"] == "currency"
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
        at.sidebar.text_input[1].set_value(fid)
        at.run()
        assert not at.exception, f"Streamlit UI raised exception on {fid}: {at.exception}"
