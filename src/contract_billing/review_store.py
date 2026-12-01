"""SQLite persistence and state machine for the pre-invoice billing control workflow.

Implements an operational finance control loop without reading benchmark ground truth
(``answer_key.json``, ``expected_terms.csv``, ``expected_schedule.csv``, or
``planted_errors.csv``):
1. Identify contract-to-billing exceptions (evidence-gate holds, recurring/one-time
   setup mismatches, and actionable term ambiguities).
2. Attach supporting verbatim PDF quotes, page numbers, and setup row IDs.
3. Record structured reviewer dispositions and document-level adjudications
   (verifying table quotes, clearing spurious amendment frequencies, or confirming
   unstated narrative 0% discounts) that live-recompute family validation & exposure.
4. Preserve every state transition in an append-only SQLite audit log enforced by
   database triggers.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from .billing.family_validation import (
    FamilyValidationReport,
    validate_family_extractions,
)
from .check_evidence import check_document_evidence
from .pdf_evidence import (
    EvidenceCitation,
    citations_for_one_time_finding,
    citations_for_recurring_finding,
)
from .pdf_reader import read_pdf_pages
from .prompts import PROMPT_REVISION
from .schemas import DocumentType, Evidenced, ExtractedDocument
from .validate_extraction import parse_saved_extraction

ZERO = Decimal("0.00")

ControlStatus = Literal[
    "blocked_evidence",
    "open_exceptions",
    "held_for_remediation",
    "ready_for_release",
    "released_to_billing",
]

ExceptionCategory = Literal[
    "evidence_gate_hold",
    "recurring_mismatch",
    "one_time_mismatch",
    "term_ambiguity_review",
]

Disposition = Literal[
    "pending",
    "hold_billing_fix_setup",
    "remediated_verified",
    "accept_variance_exception",
    "confirmed_contract_term",
]

VALID_DISPOSITIONS: frozenset[str] = frozenset(
    {
        "pending",
        "hold_billing_fix_setup",
        "remediated_verified",
        "accept_variance_exception",
        "confirmed_contract_term",
    }
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS families (
    family_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    currency TEXT NOT NULL,
    document_ids_json TEXT NOT NULL,
    control_status TEXT NOT NULL,
    charge_exposure TEXT NOT NULL,
    net_charge_variance TEXT NOT NULL,
    cadence_exposure TEXT NOT NULL,
    open_blocker_count INTEGER NOT NULL,
    open_mismatch_count INTEGER NOT NULL,
    open_review_count INTEGER NOT NULL,
    resolved_exception_count INTEGER NOT NULL,
    released_by TEXT,
    released_at TEXT,
    release_note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_overrides (
    override_id INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    field_path TEXT NOT NULL,
    previous_value_json TEXT NOT NULL,
    new_value_json TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    rationale TEXT NOT NULL,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_key TEXT PRIMARY KEY,
    family_id TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    doc_id TEXT,
    sku TEXT,
    field_name TEXT NOT NULL,
    period_start TEXT,
    period_end TEXT,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    expected_value TEXT,
    configured_value TEXT,
    setup_target_id TEXT,
    variance_amount TEXT,
    exposure_amount TEXT,
    exposure_basis TEXT,
    currency TEXT,
    evidence_json TEXT NOT NULL,
    pipeline_state TEXT NOT NULL,
    disposition TEXT NOT NULL DEFAULT 'pending',
    reviewer TEXT,
    decision_note TEXT,
    remediation_ticket TEXT,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    family_id TEXT NOT NULL,
    exception_key TEXT,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    before_state_json TEXT,
    after_state_json TEXT,
    rationale TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS prevent_audit_events_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only and cannot be modified');
END;

CREATE TRIGGER IF NOT EXISTS prevent_audit_events_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only and cannot be deleted');
END;
"""


@dataclass(frozen=True)
class FamilyRuntimeBundle:
    family_id: str
    document_rows: tuple[dict, ...]
    extractions_by_doc: dict[str, ExtractedDocument]
    pages_by_doc: dict[str, list[dict]]
    evidence_checks: dict[str, list[dict]]
    report: FamilyValidationReport | None
    configured_recurring_rows: tuple[dict, ...]
    configured_one_time_rows: tuple[dict, ...]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _require_non_empty(value: str, label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{label} is required")
    return cleaned


def _fmt_val(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _overlaps_iso(
    a_start: date, a_end: date, b_start_raw: str | None, b_end_raw: str | None
) -> bool:
    if not b_start_raw or not b_end_raw:
        return False
    b_start = date.fromisoformat(b_start_raw)
    b_end = date.fromisoformat(b_end_raw)
    return a_start <= b_end and b_start <= a_end


def load_operational_extractions(
    data_dir: str | Path = "data",
    results_dir: str | Path | None = "results/extractions",
    snapshot_path: str | Path | None = None,
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
) -> dict[str, dict]:
    """Load saved extraction payloads without touching ground-truth files.

    Checks ``results_dir`` first when populated, then merges any missing documents
    from ``data/saved_extractions_prompt_a.json`` (portable committed snapshot) or
    ``tests/fixtures/extractions``.
    """
    data_path = Path(data_dir)
    by_doc: dict[str, dict] = {}

    if results_dir is not None and Path(results_dir).is_dir():
        for path in sorted(Path(results_dir).glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (
                payload.get("model") == model
                and payload.get("prompt_revision") == prompt_revision
                and payload.get("prompt_version") == prompt_version
            ):
                by_doc[payload["document_id"]] = payload

    resolved_snapshot = (
        Path(snapshot_path)
        if snapshot_path is not None
        else data_path / "saved_extractions_prompt_a.json"
    )
    if resolved_snapshot.is_file():
        bundle = json.loads(resolved_snapshot.read_text(encoding="utf-8"))
        if (
            bundle.get("model") == model
            and bundle.get("prompt_revision") == prompt_revision
            and bundle.get("prompt_version") == prompt_version
        ):
            for payload in bundle.get("documents", []):
                by_doc.setdefault(payload["document_id"], payload)

    fixtures_dir = Path("tests/fixtures/extractions")
    if not by_doc and fixtures_dir.is_dir():
        for path in sorted(fixtures_dir.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (
                payload.get("model") == model
                and payload.get("prompt_revision") == prompt_revision
                and payload.get("prompt_version") == prompt_version
            ):
                by_doc.setdefault(payload["document_id"], payload)

    return by_doc


class ControlReviewStore:
    """SQLite-backed operational finance control store."""

    def __init__(
        self,
        db_path: str | Path = "results/control_reviews.db",
        data_dir: str | Path = "data",
        results_dir: str | Path | None = "results/extractions",
        snapshot_path: str | Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir)
        self.results_dir = Path(results_dir) if results_dir is not None else None
        self.snapshot_path = (
            Path(snapshot_path) if snapshot_path is not None else None
        )

        self._pages_cache: dict[str, list[dict]] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _load_index_and_setup(
        self,
    ) -> tuple[dict[str, list[dict]], list[dict], list[dict]]:
        docs_by_family: dict[str, list[dict]] = defaultdict(list)
        with (self.data_dir / "documents_index.csv").open(
            newline="", encoding="utf-8"
        ) as fh:
            for row in csv.DictReader(fh):
                docs_by_family[row["family_id"]].append(row)

        with (self.data_dir / "billing_setup.csv").open(
            newline="", encoding="utf-8"
        ) as fh:
            setup_rows = list(csv.DictReader(fh))

        with (self.data_dir / "billing_one_time_items.csv").open(
            newline="", encoding="utf-8"
        ) as fh:
            ot_rows = list(csv.DictReader(fh))

        return docs_by_family, setup_rows, ot_rows

    def _get_pages(self, rel_file: str) -> list[dict]:
        if rel_file not in self._pages_cache:
            self._pages_cache[rel_file] = read_pdf_pages(self.data_dir / rel_file)
        return self._pages_cache[rel_file]

    def _active_overrides_for_family(
        self, conn: sqlite3.Connection, family_id: str
    ) -> list[dict]:
        rows = conn.execute(
            """
            SELECT * FROM document_overrides
            WHERE family_id = ? AND active = 1
            ORDER BY override_id ASC
            """,
            (family_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _apply_overrides_to_extraction(
        doc_id: str,
        extracted: ExtractedDocument,
        overrides: list[dict],
    ) -> tuple[ExtractedDocument, set[str]]:
        """Apply active reviewer adjudications in memory; return (updated_doc, verified_fields)."""
        verified_quote_fields: set[str] = set()
        updated = extracted

        for ov in overrides:
            if ov["doc_id"] != doc_id:
                continue
            action = ov["action_type"]
            field_path = ov["field_path"]

            if action == "verify_evidence_quote":
                verified_quote_fields.add(field_path)

            elif action == "clear_amendment_frequency":
                if updated.document_type.value == DocumentType.AMENDMENT:
                    updated = updated.model_copy(update={"billing_frequency": None})

            elif action == "confirm_zero_discount":
                new_items = []
                for li in updated.line_items:
                    if li.sku.value == field_path and li.discount_percent is None:
                        new_items.append(
                            li.model_copy(
                                update={
                                    "discount_percent": Evidenced[Decimal](
                                        value=Decimal("0"),
                                        quote=li.unit_price.quote,
                                        page=li.unit_price.page,
                                    )
                                }
                            )
                        )
                    else:
                        new_items.append(li)
                updated = updated.model_copy(update={"line_items": new_items})

        return updated, verified_quote_fields

    def sync_all_families(
        self,
        actor: str = "system",
        family_ids: list[str] | tuple[str, ...] | None = None,
    ) -> int:
        """Ingest or refresh all complete contract families while preserving decisions."""
        docs_by_family, setup_rows, ot_rows = self._load_index_and_setup()
        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )

        if family_ids is None:
            selected = sorted(
                fid
                for fid, drows in docs_by_family.items()
                if all(d["doc_id"] in saved_by_doc for d in drows)
            )
        else:
            selected = sorted(family_ids)

        with self._connect() as conn:
            existing_count = conn.execute(
                "SELECT COUNT(*) AS n FROM families"
            ).fetchone()["n"]
            for fid in selected:
                self._recompute_family_in_tx(
                    conn=conn,
                    family_id=fid,
                    drows=docs_by_family[fid],
                    saved_by_doc=saved_by_doc,
                    all_setup_rows=setup_rows,
                    all_ot_rows=ot_rows,
                )

            if existing_count == 0 and selected:
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        created_at, family_id, exception_key, event_type,
                        actor, before_state_json, after_state_json, rationale
                    ) VALUES (?, ?, NULL, 'portfolio_ingested', ?, NULL, ?, ?)
                    """,
                    (
                        _utc_now_iso(),
                        "PORTFOLIO",
                        actor,
                        json.dumps({"families_synced": len(selected)}),
                        f"Initialized pre-invoice billing control queue across {len(selected)} contract families.",
                    ),
                )

        return len(selected)

    def build_family_runtime_bundle(self, family_id: str) -> FamilyRuntimeBundle:
        """Reconstruct live runtime objects for UI tables and PDF highlighting."""
        docs_by_family, setup_rows, ot_rows = self._load_index_and_setup()
        if family_id not in docs_by_family:
            raise ValueError(f"Unknown family_id: {family_id}")

        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )
        drows = docs_by_family[family_id]
        doc_ids = [d["doc_id"] for d in drows]

        with self._connect() as conn:
            overrides = self._active_overrides_for_family(conn, family_id)

        extractions: dict[str, ExtractedDocument] = {}
        pages_by_doc: dict[str, list[dict]] = {}
        evidence_checks: dict[str, list[dict]] = {}
        unadjudicated_missing = False

        for d in drows:
            doc_id = d["doc_id"]
            pages = self._get_pages(d["file"])
            pages_by_doc[doc_id] = pages
            parsed = parse_saved_extraction(saved_by_doc[doc_id])
            adjusted, verified_fields = self._apply_overrides_to_extraction(
                doc_id, parsed, overrides
            )
            extractions[doc_id] = adjusted
            checks = check_document_evidence(adjusted, pages)
            for c in checks:
                if not c["quote_found"] and c["field"] in verified_fields:
                    c["quote_found"] = True
                    c["adjudicated_by_reviewer"] = True
                elif not c["quote_found"]:
                    unadjudicated_missing = True
            evidence_checks[doc_id] = checks

        report: FamilyValidationReport | None = None
        if not unadjudicated_missing:
            report = validate_family_extractions(
                family_id=family_id,
                document_ids=doc_ids,
                extractions_by_doc=extractions,
                pages_by_doc=pages_by_doc,
                configured_recurring_rows=setup_rows,
                configured_one_time_rows=ot_rows,
                require_verified_evidence=False,
            )

        fam_setup = tuple(r for r in setup_rows if r["family_id"] == family_id)
        fam_ot = tuple(r for r in ot_rows if r["family_id"] == family_id)
        return FamilyRuntimeBundle(
            family_id=family_id,
            document_rows=tuple(drows),
            extractions_by_doc=extractions,
            pages_by_doc=pages_by_doc,
            evidence_checks=evidence_checks,
            report=report,
            configured_recurring_rows=fam_setup,
            configured_one_time_rows=fam_ot,
        )

    def _recompute_family_in_tx(
        self,
        conn: sqlite3.Connection,
        family_id: str,
        drows: list[dict],
        saved_by_doc: dict[str, dict],
        all_setup_rows: list[dict],
        all_ot_rows: list[dict],
    ) -> None:
        fam_setup = [r for r in all_setup_rows if r["family_id"] == family_id]
        fam_ot = [r for r in all_ot_rows if r["family_id"] == family_id]
        customer_name = (
            fam_setup[0]["customer_name"] if fam_setup else "Unknown Customer"
        )
        currency = fam_setup[0]["currency"] if fam_setup else "USD"
        doc_ids = [d["doc_id"] for d in drows]

        overrides = self._active_overrides_for_family(conn, family_id)

        existing_ex_rows = {
            r["exception_key"]: dict(r)
            for r in conn.execute(
                "SELECT * FROM exceptions WHERE family_id = ?", (family_id,)
            ).fetchall()
        }
        existing_fam = conn.execute(
            "SELECT * FROM families WHERE family_id = ?", (family_id,)
        ).fetchone()

        generated: dict[str, dict] = {}
        extractions: dict[str, ExtractedDocument] = {}
        pages_by_doc: dict[str, list[dict]] = {}
        evidence_checks: dict[str, list[dict]] = {}
        parse_or_quote_blocked = False

        for d in drows:
            doc_id = d["doc_id"]
            pages = self._get_pages(d["file"])
            pages_by_doc[doc_id] = pages
            try:
                parsed = parse_saved_extraction(saved_by_doc[doc_id])
            except Exception as exc:
                parse_or_quote_blocked = True
                ex_key = f"{family_id}|evidence_gate_hold|{doc_id}|schema_parse"
                generated[ex_key] = {
                    "exception_key": ex_key,
                    "family_id": family_id,
                    "category": "evidence_gate_hold",
                    "severity": "blocker",
                    "doc_id": doc_id,
                    "sku": None,
                    "field_name": "schema_parse",
                    "period_start": None,
                    "period_end": None,
                    "title": f"{doc_id}: Extraction schema parse failure",
                    "detail": f"{type(exc).__name__}: {exc}",
                    "expected_value": "Valid ExtractedDocument JSON",
                    "configured_value": "Malformed response",
                    "setup_target_id": None,
                    "variance_amount": None,
                    "exposure_amount": None,
                    "exposure_basis": "unknown",
                    "currency": currency,
                    "evidence_json": "[]",
                    "pipeline_state": "active",
                }
                continue

            adjusted, verified_fields = self._apply_overrides_to_extraction(
                doc_id, parsed, overrides
            )
            extractions[doc_id] = adjusted
            raw_checks = check_document_evidence(adjusted, pages)
            evidence_checks[doc_id] = raw_checks

            for c in raw_checks:
                if not c["quote_found"] and c["field"] not in verified_fields:
                    parse_or_quote_blocked = True
                    ex_key = (
                        f"{family_id}|evidence_gate_hold|{doc_id}|{c['field']}"
                    )
                    cit = EvidenceCitation(
                        document_id=doc_id,
                        field=c["field"],
                        quote=c["quote"],
                        page=c["page"],
                        status="unverified_quote",
                        quote_found_on_page=False,
                    )
                    generated[ex_key] = {
                        "exception_key": ex_key,
                        "family_id": family_id,
                        "category": "evidence_gate_hold",
                        "severity": "blocker",
                        "doc_id": doc_id,
                        "sku": None,
                        "field_name": c["field"],
                        "period_start": None,
                        "period_end": None,
                        "title": f"{doc_id}: Unverified PDF quote on {c['field']}",
                        "detail": (
                            f"Quoted text {c['quote']!r} was not matched as contiguous "
                            f"text on page {c['page']} (common on multi-line table cells). "
                            "Inspect the PDF page to verify and unlock family billing validation."
                        ),
                        "expected_value": "Verbatim quote on stated PDF page",
                        "configured_value": f"Page {c['page']}: {c['quote']!r}",
                        "setup_target_id": None,
                        "variance_amount": None,
                        "exposure_amount": None,
                        "exposure_basis": "unknown",
                        "currency": currency,
                        "evidence_json": json.dumps([cit.to_dict()]),
                        "pipeline_state": "active",
                    }

        order_doc_id = next(
            (
                d_id
                for d_id, ext in extractions.items()
                if ext.document_type.value == DocumentType.ORDER_FORM
            ),
            None,
        )
        if order_doc_id is not None:
            order_ext = extractions[order_doc_id]
            customer_name = order_ext.customer_name.value
            if not fam_setup:
                currency = order_ext.currency.value

        charge_exp = ZERO
        net_variance = ZERO
        cadence_exp = ZERO

        if not parse_or_quote_blocked:
            report = validate_family_extractions(
                family_id=family_id,
                document_ids=doc_ids,
                extractions_by_doc=extractions,
                pages_by_doc=pages_by_doc,
                configured_recurring_rows=all_setup_rows,
                configured_one_time_rows=all_ot_rows,
                require_verified_evidence=False,
            )

            if report.status == "customer_mismatch" and order_doc_id is not None:
                order_ext = extractions[order_doc_id]
                bad_customers = ", ".join(
                    sorted(
                        {
                            str(r.get("customer_name"))
                            for r in fam_setup
                            if r.get("customer_name") != order_ext.customer_name.value
                        }
                    )
                )
                bad_targets = ", ".join(
                    r["setup_id"]
                    for r in fam_setup
                    if r.get("customer_name") != order_ext.customer_name.value
                    and r.get("setup_id")
                )
                cit = EvidenceCitation(
                    document_id=order_doc_id,
                    field="customer_name",
                    quote=order_ext.customer_name.quote,
                    page=order_ext.customer_name.page,
                    status="explicit",
                    quote_found_on_page=True,
                )
                ex_key = f"{family_id}|recurring_mismatch|FAMILY|customer_name"
                generated[ex_key] = {
                    "exception_key": ex_key,
                    "family_id": family_id,
                    "category": "recurring_mismatch",
                    "severity": "high_variance",
                    "doc_id": order_doc_id,
                    "sku": None,
                    "field_name": "customer_name",
                    "period_start": None,
                    "period_end": None,
                    "title": f"{order_doc_id}: Billing setup customer_name mismatch",
                    "detail": report.status_reason,
                    "expected_value": order_ext.customer_name.value,
                    "configured_value": bad_customers or "missing",
                    "setup_target_id": bad_targets or None,
                    "variance_amount": None,
                    "exposure_amount": None,
                    "exposure_basis": "unknown",
                    "currency": currency,
                    "evidence_json": json.dumps([cit.to_dict()]),
                    "pipeline_state": "active",
                }

            summary = report.exposure_summary
            charge_exp = sum(summary.charge_exposure_by_currency.values(), ZERO)
            net_variance = sum(
                summary.net_charge_variance_by_currency.values(), ZERO
            )
            cadence_exp = sum(summary.cadence_exposure_by_currency.values(), ZERO)

            # Build helper sets for actionable review filtering.
            from .extraction_records import extraction_to_record

            records = [
                extraction_to_record(
                    extractions[d_id], document_id=d_id, family_id=family_id
                )
                for d_id in doc_ids
            ]

            unquantified_mismatch_segments = {
                (f.sku, f.start_date, f.end_date)
                for f, exp in zip(
                    report.recurring_findings, report.recurring_exposures
                )
                if f.status == "mismatch" and exp.basis == "unknown"
            }
            unscheduled_ranges = [
                (u.sku, u.period_start, u.period_end)
                for u in report.expected_schedule.unscheduled_segments
            ]

            # 1. Surface amendment frequency hallucinations explicitly at document level.
            for d_id in doc_ids:
                ext = extractions[d_id]
                if (
                    ext.document_type.value == DocumentType.AMENDMENT
                    and ext.billing_frequency is not None
                ):
                    ex_key = f"{family_id}|term_ambiguity_review|{d_id}|amendment_billing_frequency"
                    cit = EvidenceCitation(
                        document_id=d_id,
                        field="billing_frequency",
                        quote=ext.billing_frequency.quote,
                        page=ext.billing_frequency.page,
                        status="unknown",
                        quote_found_on_page=True,
                    )
                    generated[ex_key] = {
                        "exception_key": ex_key,
                        "family_id": family_id,
                        "category": "term_ambiguity_review",
                        "severity": "review_hold",
                        "doc_id": d_id,
                        "sku": None,
                        "field_name": "billing_frequency",
                        "period_start": ext.effective_date.value.isoformat(),
                        "period_end": None,
                        "title": f"{d_id}: Amendment states unverified/conflicting billing_frequency",
                        "detail": (
                            f"Amendment {d_id} extracted billing_frequency={ext.billing_frequency.value!r} "
                            f"from quote {ext.billing_frequency.quote!r}. Confirm whether the amendment "
                            "actually changed billing cadence or quoted a monthly unit-price rate."
                        ),
                        "expected_value": "Unchanged order-form cadence (null)",
                        "configured_value": ext.billing_frequency.value,
                        "setup_target_id": None,
                        "variance_amount": None,
                        "exposure_amount": None,
                        "exposure_basis": "unknown",
                        "currency": currency,
                        "evidence_json": json.dumps([cit.to_dict()]),
                        "pipeline_state": "active",
                    }

            # 2. Recurring mismatches & actionable recurring review items.
            for f, exp in zip(
                report.recurring_findings, report.recurring_exposures
            ):
                matching_setup_ids = [
                    r["setup_id"]
                    for r in fam_setup
                    if r["sku"] == f.sku
                    and _overlaps_iso(
                        f.start_date, f.end_date, r["start_date"], r["end_date"]
                    )
                ]
                target_id = ", ".join(matching_setup_ids) if matching_setup_ids else "missing"
                cits = citations_for_recurring_finding(
                    f, report.terms, extractions, records, evidence_checks
                )
                primary_doc = cits[0].document_id if cits else doc_ids[0]

                if f.status == "mismatch":
                    ex_key = (
                        f"{family_id}|recurring_mismatch|{f.sku}|{f.field}|"
                        f"{f.start_date.isoformat()}|{f.end_date.isoformat()}"
                    )
                    sev = (
                        "high_variance"
                        if exp.exposure is not None
                        and exp.exposure >= Decimal("2000.00")
                        else "variance"
                    )
                    generated[ex_key] = {
                        "exception_key": ex_key,
                        "family_id": family_id,
                        "category": "recurring_mismatch",
                        "severity": sev,
                        "doc_id": primary_doc,
                        "sku": f.sku,
                        "field_name": f.field,
                        "period_start": f.start_date.isoformat(),
                        "period_end": f.end_date.isoformat(),
                        "title": (
                            f"{f.sku} ({f.start_date} to {f.end_date}): "
                            f"{f.field} mismatch"
                        ),
                        "detail": (
                            f"Contract requires {f.field}={_fmt_val(f.expected)!r}, "
                            f"but billing setup ({target_id}) is configured as "
                            f"{_fmt_val(f.actual)!r}."
                        ),
                        "expected_value": _fmt_val(f.expected),
                        "configured_value": _fmt_val(f.actual),
                        "setup_target_id": target_id,
                        "variance_amount": _fmt_val(exp.variance),
                        "exposure_amount": _fmt_val(exp.exposure),
                        "exposure_basis": exp.basis,
                        "currency": exp.currency or currency,
                        "evidence_json": json.dumps([c.to_dict() for c in cits]),
                        "pipeline_state": "active",
                    }
                elif f.status == "needs_review":
                    actionable = False
                    if f.field == "billing_frequency":
                        # Skip duplicate segment hold if document-level amendment hold already explains it.
                        has_amd_hold = any(
                            k.endswith("|amendment_billing_frequency")
                            for k in generated
                        )
                        overlaps_unsched = any(
                            sku == f.sku
                            and p_start <= f.end_date
                            and f.start_date <= p_end
                            for sku, p_start, p_end in unscheduled_ranges
                        )
                        actionable = overlaps_unsched and not has_amd_hold
                    elif f.field == "discount_percent":
                        actionable = f.actual not in (
                            Decimal("0"),
                            0,
                            None,
                        ) or (
                            (f.sku, f.start_date, f.end_date)
                            in unquantified_mismatch_segments
                        )
                    elif f.field == "discount_end_date":
                        actionable = f.actual is not None and f.expected is None and any(
                            r["sku"] == f.sku
                            and Decimal(str(r.get("discount_percent") or 0)) > 0
                            and r.get("discount_end_date") in (None, "")
                            for r in report.recurring_rows
                        )
                    else:
                        actionable = True

                    if actionable:
                        gov_doc = primary_doc
                        if f.field == "discount_percent":
                            for d_id in doc_ids:
                                w_ext = extractions[d_id]
                                if (
                                    w_ext.document_type.value
                                    in (DocumentType.ORDER_FORM, DocumentType.RENEWAL)
                                    and w_ext.service_start_date is not None
                                    and w_ext.term_end_date is not None
                                    and w_ext.service_start_date.value <= f.start_date
                                    and f.end_date <= w_ext.term_end_date.value
                                    and any(li.sku.value == f.sku for li in w_ext.line_items)
                                ):
                                    gov_doc = d_id
                                    break

                        ex_key = (
                            f"{family_id}|term_ambiguity_review|{f.sku}|{f.field}|"
                            f"{f.start_date.isoformat()}|{f.end_date.isoformat()}"
                        )
                        generated[ex_key] = {
                            "exception_key": ex_key,
                            "family_id": family_id,
                            "category": "term_ambiguity_review",
                            "severity": "review_hold",
                            "doc_id": gov_doc,
                            "sku": f.sku,
                            "field_name": f.field,
                            "period_start": f.start_date.isoformat(),
                            "period_end": f.end_date.isoformat(),
                            "title": (
                                f"{f.sku} ({f.start_date} to {f.end_date}): "
                                f"Confirm {f.field}"
                            ),
                            "detail": (
                                f"Contract {f.field} is unstated/ambiguous (configured setup "
                                f"{target_id} has {_fmt_val(f.actual)!r}), preventing automatic "
                                "variance quantification on this segment."
                            ),
                            "expected_value": _fmt_val(f.expected) or "unstated (null)",
                            "configured_value": _fmt_val(f.actual),
                            "setup_target_id": target_id,
                            "variance_amount": None,
                            "exposure_amount": None,
                            "exposure_basis": "unknown",
                            "currency": currency,
                            "evidence_json": json.dumps([c.to_dict() for c in cits]),
                            "pipeline_state": "active",
                        }

            # 3. One-time fee/credit mismatches & actionable ambiguities.
            for ot_f, ot_exp in zip(
                report.one_time_findings, report.one_time_exposures
            ):
                if ot_f.status == "needs_review" and ot_f.field == "charge_date":
                    continue

                matching_ot = [
                    r["item_id"]
                    for r in fam_ot
                    if r["kind"] == ot_f.kind and r["description"] == ot_f.description
                ]
                target_id = ", ".join(matching_ot) if matching_ot else "missing"
                cits = citations_for_one_time_finding(
                    ot_f, extractions, evidence_checks
                )
                primary_doc = cits[0].document_id if cits else doc_ids[0]
                cat = (
                    "one_time_mismatch"
                    if ot_f.status == "mismatch"
                    else "term_ambiguity_review"
                )
                ex_key = (
                    f"{family_id}|{cat}|{ot_f.kind}|{ot_f.description}|{ot_f.field}"
                )
                generated[ex_key] = {
                    "exception_key": ex_key,
                    "family_id": family_id,
                    "category": cat,
                    "severity": (
                        "high_variance"
                        if ot_exp.exposure is not None
                        and ot_exp.exposure >= Decimal("1000.00")
                        else ("variance" if ot_f.status == "mismatch" else "review_hold")
                    ),
                    "doc_id": primary_doc,
                    "sku": None,
                    "field_name": f"one_time.{ot_f.field}",
                    "period_start": (
                        ot_f.charge_date.isoformat() if ot_f.charge_date else None
                    ),
                    "period_end": None,
                    "title": (
                        f"One-time {ot_f.kind} ({ot_f.description}): "
                        f"{ot_f.field} {ot_f.status}"
                    ),
                    "detail": (
                        ot_f.reason
                        or f"Contract {ot_f.kind} {ot_f.description!r} expected "
                        f"{_fmt_val(ot_f.expected)!r}, configured {_fmt_val(ot_f.actual)!r}."
                    ),
                    "expected_value": _fmt_val(ot_f.expected),
                    "configured_value": _fmt_val(ot_f.actual),
                    "setup_target_id": target_id,
                    "variance_amount": _fmt_val(ot_exp.variance),
                    "exposure_amount": _fmt_val(ot_exp.exposure),
                    "exposure_basis": ot_exp.basis,
                    "currency": ot_exp.currency or currency,
                    "evidence_json": json.dumps([c.to_dict() for c in cits]),
                    "pipeline_state": "active",
                }

        # Upsert active exceptions while preserving existing reviewer dispositions.
        for ex_key, payload in generated.items():
            prev = existing_ex_rows.get(ex_key)
            disposition = prev["disposition"] if prev else "pending"
            # If an exception was previously resolved_by_override and re-appeared (e.g. override reverted),
            # reset disposition to pending.
            if prev and prev["pipeline_state"] == "resolved_by_override":
                disposition = "pending"

            conn.execute(
                """
                INSERT INTO exceptions (
                    exception_key, family_id, category, severity, doc_id, sku,
                    field_name, period_start, period_end, title, detail,
                    expected_value, configured_value, setup_target_id,
                    variance_amount, exposure_amount, exposure_basis, currency,
                    evidence_json, pipeline_state, disposition, reviewer,
                    decision_note, remediation_ticket, decided_at
                ) VALUES (
                    :exception_key, :family_id, :category, :severity, :doc_id, :sku,
                    :field_name, :period_start, :period_end, :title, :detail,
                    :expected_value, :configured_value, :setup_target_id,
                    :variance_amount, :exposure_amount, :exposure_basis, :currency,
                    :evidence_json, 'active', :disposition, :reviewer,
                    :decision_note, :remediation_ticket, :decided_at
                )
                ON CONFLICT(exception_key) DO UPDATE SET
                    severity = excluded.severity,
                    title = excluded.title,
                    detail = excluded.detail,
                    expected_value = excluded.expected_value,
                    configured_value = excluded.configured_value,
                    setup_target_id = excluded.setup_target_id,
                    variance_amount = excluded.variance_amount,
                    exposure_amount = excluded.exposure_amount,
                    exposure_basis = excluded.exposure_basis,
                    currency = excluded.currency,
                    evidence_json = excluded.evidence_json,
                    pipeline_state = 'active',
                    disposition = excluded.disposition
                """,
                {
                    **payload,
                    "disposition": disposition,
                    "reviewer": prev["reviewer"] if prev else None,
                    "decision_note": prev["decision_note"] if prev else None,
                    "remediation_ticket": (
                        prev["remediation_ticket"] if prev else None
                    ),
                    "decided_at": prev["decided_at"] if prev else None,
                },
            )

        # Mark previously active exceptions that were eliminated by a reviewer override!
        for ex_key, prev in existing_ex_rows.items():
            if ex_key not in generated and prev["pipeline_state"] == "active":
                conn.execute(
                    """
                    UPDATE exceptions
                    SET pipeline_state = 'resolved_by_override',
                        disposition = CASE
                            WHEN disposition = 'pending' THEN 'confirmed_contract_term'
                            ELSE disposition
                        END
                    WHERE exception_key = ?
                    """,
                    (ex_key,),
                )

        # Compute family-level gate counts & control status.
        final_ex_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM exceptions WHERE family_id = ?", (family_id,)
            ).fetchall()
        ]
        active_rows = [
            r for r in final_ex_rows if r["pipeline_state"] == "active"
        ]
        open_blockers = sum(
            1
            for r in active_rows
            if r["category"] == "evidence_gate_hold"
            and r["disposition"] == "pending"
        )
        open_mismatches = sum(
            1
            for r in active_rows
            if r["category"] in ("recurring_mismatch", "one_time_mismatch")
            and r["disposition"] == "pending"
        )
        open_reviews = sum(
            1
            for r in active_rows
            if r["category"] == "term_ambiguity_review"
            and r["disposition"] == "pending"
        )
        held_remediation = sum(
            1
            for r in active_rows
            if r["disposition"] == "hold_billing_fix_setup"
        )
        resolved_count = sum(
            1
            for r in final_ex_rows
            if r["pipeline_state"] == "resolved_by_override"
            or r["disposition"]
            in (
                "remediated_verified",
                "accept_variance_exception",
                "confirmed_contract_term",
            )
        )

        released_by = existing_fam["released_by"] if existing_fam else None
        released_at = existing_fam["released_at"] if existing_fam else None
        release_note = existing_fam["release_note"] if existing_fam else None

        if open_blockers > 0:
            control_status: ControlStatus = "blocked_evidence"
            released_by = released_at = release_note = None
        elif (open_mismatches + open_reviews) > 0:
            control_status = "open_exceptions"
            released_by = released_at = release_note = None
        elif held_remediation > 0:
            control_status = "held_for_remediation"
            released_by = released_at = release_note = None
        elif released_by:
            control_status = "released_to_billing"
        else:
            control_status = "ready_for_release"

        conn.execute(
            """
            INSERT INTO families (
                family_id, customer_name, currency, document_ids_json,
                control_status, charge_exposure, net_charge_variance,
                cadence_exposure, open_blocker_count, open_mismatch_count,
                open_review_count, resolved_exception_count,
                released_by, released_at, release_note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(family_id) DO UPDATE SET
                customer_name = excluded.customer_name,
                currency = excluded.currency,
                document_ids_json = excluded.document_ids_json,
                control_status = excluded.control_status,
                charge_exposure = excluded.charge_exposure,
                net_charge_variance = excluded.net_charge_variance,
                cadence_exposure = excluded.cadence_exposure,
                open_blocker_count = excluded.open_blocker_count,
                open_mismatch_count = excluded.open_mismatch_count,
                open_review_count = excluded.open_review_count,
                resolved_exception_count = excluded.resolved_exception_count,
                released_by = excluded.released_by,
                released_at = excluded.released_at,
                release_note = excluded.release_note,
                updated_at = excluded.updated_at
            """,
            (
                family_id,
                customer_name,
                currency,
                json.dumps(doc_ids),
                control_status,
                f"{charge_exp:.2f}",
                f"{net_variance:.2f}",
                f"{cadence_exp:.2f}",
                open_blockers,
                open_mismatches,
                open_reviews,
                resolved_count,
                released_by,
                released_at,
                release_note,
                _utc_now_iso(),
            ),
        )

    def _refresh_single_family(self, conn: sqlite3.Connection, family_id: str) -> dict:
        docs_by_family, setup_rows, ot_rows = self._load_index_and_setup()
        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )
        self._recompute_family_in_tx(
            conn=conn,
            family_id=family_id,
            drows=docs_by_family[family_id],
            saved_by_doc=saved_by_doc,
            all_setup_rows=setup_rows,
            all_ot_rows=ot_rows,
        )
        return dict(
            conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
        )

    # ------------------------------------------------------------------
    # Reviewer Workflow Actions (Decision + Persistence + Audit Log)
    # ------------------------------------------------------------------

    def record_exception_decision(
        self,
        exception_key: str,
        disposition: Disposition,
        reviewer: str,
        decision_note: str,
        remediation_ticket: str = "",
    ) -> dict:
        """Record a reviewer disposition on an exception and recompute family gate status."""
        actor = _require_non_empty(reviewer, "Reviewer name")
        note = _require_non_empty(decision_note, "Decision rationale")
        if disposition not in VALID_DISPOSITIONS:
            raise ValueError(f"Unsupported disposition: {disposition!r}")

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_key = ?",
                (exception_key,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown exception_key: {exception_key}")

            before = dict(row)
            family_id = before["family_id"]
            now = _utc_now_iso()
            ticket = remediation_ticket.strip() or None

            conn.execute(
                """
                UPDATE exceptions
                SET disposition = ?,
                    reviewer = ?,
                    decision_note = ?,
                    remediation_ticket = ?,
                    decided_at = ?
                WHERE exception_key = ?
                """,
                (disposition, actor, note, ticket, now, exception_key),
            )
            after_ex = dict(
                conn.execute(
                    "SELECT * FROM exceptions WHERE exception_key = ?",
                    (exception_key,),
                ).fetchone()
            )
            updated_fam = self._refresh_single_family(conn, family_id)

            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, event_type,
                    actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, ?, 'exception_dispositioned', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    exception_key,
                    actor,
                    json.dumps(
                        {
                            "disposition": before["disposition"],
                            "remediation_ticket": before["remediation_ticket"],
                        }
                    ),
                    json.dumps(
                        {
                            "disposition": after_ex["disposition"],
                            "remediation_ticket": after_ex["remediation_ticket"],
                            "family_control_status": updated_fam["control_status"],
                        }
                    ),
                    note,
                ),
            )
            return updated_fam

    def adjudicate_document_override(
        self,
        family_id: str,
        doc_id: str,
        action_type: Literal[
            "verify_evidence_quote",
            "clear_amendment_frequency",
            "confirm_zero_discount",
        ],
        field_path: str,
        reviewer: str,
        rationale: str,
        exception_key: str | None = None,
    ) -> dict:
        """Apply a structured contract-evidence adjudication and re-run family validation."""
        actor = _require_non_empty(reviewer, "Reviewer name")
        reason = _require_non_empty(rationale, "Adjudication rationale")
        if action_type not in {
            "verify_evidence_quote",
            "clear_amendment_frequency",
            "confirm_zero_discount",
        }:
            raise ValueError(f"Unsupported action_type: {action_type!r}")

        with self._connect() as conn:
            before_fam = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
            if before_fam is None:
                raise ValueError(f"Unknown family_id: {family_id}")

            now = _utc_now_iso()
            if exception_key:
                conn.execute(
                    """
                    UPDATE exceptions
                    SET disposition = 'confirmed_contract_term',
                        reviewer = ?,
                        decision_note = ?,
                        decided_at = ?
                    WHERE exception_key = ?
                    """,
                    (actor, reason, now, exception_key),
                )

            conn.execute(
                """
                INSERT INTO document_overrides (
                    family_id, doc_id, action_type, field_path,
                    previous_value_json, new_value_json, reviewer, rationale,
                    created_at, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    family_id,
                    doc_id,
                    action_type,
                    field_path,
                    json.dumps({"doc_id": doc_id, "field": field_path}),
                    json.dumps({"action": action_type, "field": field_path}),
                    actor,
                    reason,
                    now,
                ),
            )

            after_fam = self._refresh_single_family(conn, family_id)
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, event_type,
                    actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    exception_key,
                    f"override_{action_type}",
                    actor,
                    json.dumps(
                        {
                            "control_status": before_fam["control_status"],
                            "charge_exposure": before_fam["charge_exposure"],
                            "open_blocker_count": before_fam["open_blocker_count"],
                            "open_mismatch_count": before_fam["open_mismatch_count"],
                        }
                    ),
                    json.dumps(
                        {
                            "doc_id": doc_id,
                            "field_path": field_path,
                            "control_status": after_fam["control_status"],
                            "charge_exposure": after_fam["charge_exposure"],
                            "open_blocker_count": after_fam["open_blocker_count"],
                            "open_mismatch_count": after_fam["open_mismatch_count"],
                        }
                    ),
                    reason,
                ),
            )
            return after_fam

    def sign_off_family_release(
        self,
        family_id: str,
        reviewer: str,
        release_note: str,
    ) -> dict:
        """Authorize a family for billing once all blockers, reviews, and holds are cleared."""
        actor = _require_non_empty(reviewer, "Controller / reviewer name")
        note = _require_non_empty(release_note, "Release sign-off note")

        with self._connect() as conn:
            fam = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
            if fam is None:
                raise ValueError(f"Unknown family_id: {family_id}")

            before = dict(fam)
            if before["control_status"] not in (
                "ready_for_release",
                "released_to_billing",
            ):
                raise ValueError(
                    f"Cannot release {family_id} while control_status is "
                    f"{before['control_status']!r}; resolve open exceptions and "
                    "remediation holds first."
                )

            now = _utc_now_iso()
            conn.execute(
                """
                UPDATE families
                SET control_status = 'released_to_billing',
                    released_by = ?,
                    released_at = ?,
                    release_note = ?,
                    updated_at = ?
                WHERE family_id = ?
                """,
                (actor, now, note, now, family_id),
            )
            after = dict(
                conn.execute(
                    "SELECT * FROM families WHERE family_id = ?", (family_id,)
                ).fetchone()
            )
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, event_type,
                    actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, NULL, 'family_released_to_billing', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    actor,
                    json.dumps({"control_status": before["control_status"]}),
                    json.dumps(
                        {
                            "control_status": after["control_status"],
                            "released_by": actor,
                            "released_at": now,
                        }
                    ),
                    note,
                ),
            )
            return after

    def revoke_family_release(
        self,
        family_id: str,
        reviewer: str,
        rationale: str,
    ) -> dict:
        """Re-open a released family back to ready_for_release with an audit record."""
        actor = _require_non_empty(reviewer, "Reviewer name")
        reason = _require_non_empty(rationale, "Revocation rationale")
        with self._connect() as conn:
            fam = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
            if fam is None:
                raise ValueError(f"Unknown family_id: {family_id}")
            before = dict(fam)
            now = _utc_now_iso()
            conn.execute(
                """
                UPDATE families
                SET released_by = NULL,
                    released_at = NULL,
                    release_note = NULL,
                    updated_at = ?
                WHERE family_id = ?
                """,
                (now, family_id),
            )
            after = self._refresh_single_family(conn, family_id)
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, event_type,
                    actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, NULL, 'family_release_revoked', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    actor,
                    json.dumps({"control_status": before["control_status"]}),
                    json.dumps({"control_status": after["control_status"]}),
                    reason,
                ),
            )
            return after

    # ------------------------------------------------------------------
    # Query Helpers for UI & Reporting
    # ------------------------------------------------------------------

    def list_families(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM families ORDER BY family_id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_family(self, family_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
        if row is None:
            raise ValueError(f"Unknown family_id: {family_id}")
        return dict(row)

    def list_exceptions(
        self,
        family_id: str | None = None,
        include_resolved_by_override: bool = True,
    ) -> list[dict]:
        query = "SELECT * FROM exceptions"
        clauses: list[str] = []
        params: list[object] = []
        if family_id is not None:
            clauses.append("family_id = ?")
            params.append(family_id)
        if not include_resolved_by_override:
            clauses.append("pipeline_state = 'active'")
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += """
            ORDER BY
                CASE pipeline_state WHEN 'active' THEN 0 ELSE 1 END,
                CASE disposition WHEN 'pending' THEN 0 WHEN 'hold_billing_fix_setup' THEN 1 ELSE 2 END,
                CASE category
                    WHEN 'evidence_gate_hold' THEN 0
                    WHEN 'recurring_mismatch' THEN 1
                    WHEN 'one_time_mismatch' THEN 2
                    ELSE 3
                END,
                exception_key ASC
        """
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["evidence"] = [
                EvidenceCitation.from_dict(c)
                for c in json.loads(item["evidence_json"])
            ]
            out.append(item)
        return out

    def list_overrides(
        self, family_id: str | None = None, active_only: bool = True
    ) -> list[dict]:
        query = "SELECT * FROM document_overrides"
        clauses: list[str] = []
        params: list[object] = []
        if family_id is not None:
            clauses.append("family_id = ?")
            params.append(family_id)
        if active_only:
            clauses.append("active = 1")
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY override_id DESC"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(query, tuple(params)).fetchall()]

    def list_audit_events(
        self, family_id: str | None = None, limit: int = 500
    ) -> list[dict]:
        if family_id is not None:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM audit_events
                    WHERE family_id = ?
                    ORDER BY event_id DESC
                    LIMIT ?
                    """,
                    (family_id, limit),
                ).fetchall()
        else:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM audit_events
                    ORDER BY event_id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def portfolio_summary(self) -> dict:
        families = self.list_families()
        status_counts: dict[str, int] = {
            "blocked_evidence": 0,
            "open_exceptions": 0,
            "held_for_remediation": 0,
            "ready_for_release": 0,
            "released_to_billing": 0,
        }
        open_exposure: dict[str, Decimal] = {"USD": ZERO, "EUR": ZERO}
        controlled_exposure: dict[str, Decimal] = {"USD": ZERO, "EUR": ZERO}

        for fam in families:
            st = fam["control_status"]
            status_counts[st] = status_counts.get(st, 0) + 1
            curr = fam["currency"]
            exp = Decimal(fam["charge_exposure"])
            if st in ("open_exceptions", "blocked_evidence"):
                open_exposure[curr] = open_exposure.get(curr, ZERO) + exp
            else:
                controlled_exposure[curr] = (
                    controlled_exposure.get(curr, ZERO) + exp
                )

        return {
            "total_families": len(families),
            "status_counts": status_counts,
            "open_exposure_by_currency": open_exposure,
            "controlled_exposure_by_currency": controlled_exposure,
        }
