"""SQLite persistence and state machine for the pre-invoice billing control workflow.

Implements an operational finance control loop without reading benchmark ground truth
(``answer_key.json``, ``expected_terms.csv``, ``expected_schedule.csv``, or
``planted_errors.csv``):
1. Identify contract-to-billing exceptions (evidence-gate holds, recurring/one-time
   setup mismatches, and actionable term ambiguities) tied to content-addressed
   billing setup snapshots and reconciliation run IDs.
2. Attach supporting verbatim PDF quotes, page numbers, and immutable original vs.
   verified corrected setup values and row IDs.
3. Enforce preventative financial controls:
   - ``remediated_verified`` cannot be self-attested while a mismatch remains active;
     it is earned only when a refreshed billing setup snapshot resolves the mismatch.
   - Accepted variances or unresolved exceptions at or above the materiality threshold
     (or with unknown exposure) require separate second-person approval (``approver != reviewer``).
   - ``sign_off_family_release`` blocks duplicate release sign-offs and binds releases
     to the verified ``snapshot_id`` and ``run_id``.
4. Preserve every state transition in an append-only SQLite audit log enforced by
   database triggers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal, Sequence

from .billing.family_validation import (
    FamilyValidationReport,
    validate_family_extractions,
)
from .check_evidence import check_document_evidence
from .money import to_money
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
DEFAULT_APPROVAL_THRESHOLD = Decimal("1000.00")

REQUIRED_SETUP_COLUMNS: frozenset[str] = frozenset(
    {
        "setup_id",
        "family_id",
        "customer_name",
        "sku",
        "quantity",
        "unit_price",
        "discount_percent",
        "discount_end_date",
        "start_date",
        "end_date",
        "billing_frequency",
        "currency",
    }
)

REQUIRED_ONE_TIME_COLUMNS: frozenset[str] = frozenset(
    {
        "item_id",
        "family_id",
        "kind",
        "amount",
        "charge_date",
        "description",
        "currency",
    }
)

ControlStatus = Literal[
    "blocked_evidence",
    "open_exceptions",
    "held_for_remediation",
    "pending_approval",
    "ready_for_release",
    "released_to_billing",
]

ExceptionCategory = Literal[
    "evidence_gate_hold",
    "recurring_mismatch",
    "one_time_mismatch",
    "term_ambiguity_review",
]

PipelineState = Literal[
    "active",
    "resolved_by_remediation",
    "resolved_by_override",
]

Disposition = Literal[
    "pending",
    "hold_billing_fix_setup",
    "remediated_verified",
    "accept_variance_exception",
    "confirmed_contract_term",
]

ApprovalStatus = Literal[
    "not_required",
    "pending_approval",
    "approved",
    "rejected",
]

ExposureState = Literal[
    "confirmed_zero",
    "quantified",
    "partially_quantified",
    "unquantified",
    "comparison_blocked",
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
CREATE TABLE IF NOT EXISTS setup_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    setup_sha256 TEXT NOT NULL,
    one_time_sha256 TEXT NOT NULL,
    source_label TEXT NOT NULL,
    recurring_row_count INTEGER NOT NULL,
    one_time_row_count INTEGER NOT NULL,
    recurring_rows_json TEXT NOT NULL,
    one_time_rows_json TEXT NOT NULL,
    imported_by TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id TEXT NOT NULL REFERENCES setup_snapshots(snapshot_id),
    triggered_by TEXT NOT NULL,
    trigger_type TEXT NOT NULL,
    families_evaluated INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS families (
    family_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    currency TEXT NOT NULL,
    document_ids_json TEXT NOT NULL,
    control_status TEXT NOT NULL,
    current_snapshot_id TEXT NOT NULL REFERENCES setup_snapshots(snapshot_id),
    current_run_id INTEGER NOT NULL REFERENCES reconciliation_runs(run_id),
    charge_exposure TEXT NOT NULL,
    net_charge_variance TEXT NOT NULL,
    cadence_exposure TEXT NOT NULL,
    comparison_completed INTEGER NOT NULL DEFAULT 1,
    unquantified_finding_count INTEGER NOT NULL DEFAULT 0,
    open_blocker_count INTEGER NOT NULL,
    open_mismatch_count INTEGER NOT NULL,
    open_review_count INTEGER NOT NULL,
    held_remediation_count INTEGER NOT NULL,
    pending_approval_count INTEGER NOT NULL,
    resolved_exception_count INTEGER NOT NULL,
    released_by TEXT,
    released_at TEXT,
    release_note TEXT,
    released_snapshot_id TEXT REFERENCES setup_snapshots(snapshot_id),
    released_run_id INTEGER REFERENCES reconciliation_runs(run_id),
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
    original_configured_value TEXT,
    original_setup_target_id TEXT,
    detected_snapshot_id TEXT NOT NULL REFERENCES setup_snapshots(snapshot_id),
    detected_run_id INTEGER NOT NULL REFERENCES reconciliation_runs(run_id),
    configured_value TEXT,
    setup_target_id TEXT,
    last_seen_snapshot_id TEXT NOT NULL REFERENCES setup_snapshots(snapshot_id),
    last_seen_run_id INTEGER NOT NULL REFERENCES reconciliation_runs(run_id),
    corrected_configured_value TEXT,
    corrected_setup_target_id TEXT,
    resolved_snapshot_id TEXT REFERENCES setup_snapshots(snapshot_id),
    resolved_run_id INTEGER REFERENCES reconciliation_runs(run_id),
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
    decided_at TEXT,
    approval_required INTEGER NOT NULL DEFAULT 0,
    approval_status TEXT NOT NULL DEFAULT 'not_required',
    approved_by TEXT,
    approval_note TEXT,
    approved_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    family_id TEXT NOT NULL,
    exception_key TEXT,
    snapshot_id TEXT REFERENCES setup_snapshots(snapshot_id),
    run_id INTEGER REFERENCES reconciliation_runs(run_id),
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
    snapshot_id: str
    run_id: int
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


def _coerce_threshold(raw: Decimal | str | int | None) -> Decimal:
    if raw is None:
        env_raw = os.environ.get("CONTRACT_BILLING_APPROVAL_THRESHOLD")
        if env_raw is not None and env_raw.strip():
            raw = env_raw.strip()
        else:
            return DEFAULT_APPROVAL_THRESHOLD
    if isinstance(raw, (bool, float)):
        raise ValueError("approval_threshold must not be a float or boolean")
    threshold = to_money(raw)
    if threshold < ZERO:
        raise ValueError("approval_threshold must be non-negative")
    return threshold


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


def _parse_csv_text(
    csv_text: str, required_columns: frozenset[str], label: str
) -> list[dict]:
    reader = csv.DictReader(io.StringIO(csv_text))
    if reader.fieldnames is None:
        raise ValueError(f"{label} CSV is empty or missing a header row")
    missing = sorted(required_columns - set(reader.fieldnames))
    if missing:
        raise ValueError(
            f"{label} CSV is missing required column(s): {', '.join(missing)}"
        )
    return [dict(row) for row in reader]


def _compute_snapshot_hashes(
    setup_rows: list[dict], ot_rows: list[dict]
) -> tuple[str, str, str]:
    setup_canon = json.dumps(
        setup_rows, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    ot_canon = json.dumps(
        ot_rows, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    setup_sha = hashlib.sha256(setup_canon).hexdigest()
    ot_sha = hashlib.sha256(ot_canon).hexdigest()
    combined = hashlib.sha256(f"{setup_sha}:{ot_sha}".encode("utf-8")).hexdigest()
    return f"SNAP-{combined[:12]}", setup_sha, ot_sha


def _requires_variance_approval(ex_row: dict, threshold: Decimal) -> bool:
    """Return True when accepting/waiving an exception requires second-person sign-off."""
    if ex_row.get("exposure_basis") == "unknown":
        return True
    exp_raw = ex_row.get("exposure_amount")
    if exp_raw in (None, ""):
        return True
    exp_abs = abs(Decimal(str(exp_raw)))
    var_raw = ex_row.get("variance_amount")
    var_abs = (
        abs(Decimal(str(var_raw)))
        if var_raw not in (None, "")
        else ZERO
    )
    return max(exp_abs, var_abs) >= threshold


def classify_family_exposure(fam: dict) -> ExposureState:
    """Classify family financial exposure strictly from underlying calculation state.

    Never infers unknown exposure merely from ``control_status``; instead inspects
    whether billing comparison executed (``comparison_completed``), whether any
    findings or skipped checks left unquantified items
    (``unquantified_finding_count``), and the calculated ``Decimal`` exposure
    totals (``charge_exposure`` and ``cadence_exposure``).
    """
    if "comparison_completed" in fam and fam["comparison_completed"] is not None:
        completed = bool(fam["comparison_completed"])
    else:
        completed = int(fam.get("open_blocker_count", 0)) == 0

    if not completed:
        return "comparison_blocked"

    charge_exp = Decimal(str(fam.get("charge_exposure", "0.00")))
    cadence_exp = Decimal(str(fam.get("cadence_exposure", "0.00")))
    unquant_count = int(fam.get("unquantified_finding_count", 0))
    has_quantified = charge_exp > ZERO or cadence_exp > ZERO

    if has_quantified and unquant_count > 0:
        return "partially_quantified"
    if has_quantified:
        return "quantified"
    if unquant_count > 0:
        return "unquantified"
    return "confirmed_zero"


def _format_setup_field_value(raw_row: dict, field_name: str) -> str | None:
    raw = raw_row.get(field_name)
    if raw is None or str(raw).strip() == "":
        return None
    text = str(raw).strip()
    if field_name == "quantity":
        return str(int(text))
    if field_name == "unit_price":
        return str(to_money(text))
    if field_name == "currency":
        return text.upper()
    if field_name == "billing_frequency":
        return text
    if field_name == "discount_percent":
        dec = Decimal(text)
        return "0" if dec == ZERO else str(dec.normalize() if dec == dec.to_integral() else dec)
    if field_name == "discount_end_date":
        return date.fromisoformat(text).isoformat()
    return text


def _resolve_remediated_values(
    prev: dict,
    fam_setup: list[dict],
    fam_ot: list[dict],
) -> tuple[str | None, str | None]:
    """Extract verified corrected setup value and target row ID from the clean snapshot."""
    category = prev["category"]
    field_name = prev["field_name"]

    if category == "recurring_mismatch" or category == "term_ambiguity_review":
        if field_name == "customer_name":
            customers = sorted(
                {r["customer_name"].strip() for r in fam_setup if r.get("customer_name")}
            )
            ids = [r["setup_id"] for r in fam_setup if r.get("setup_id")]
            return (
                ", ".join(customers) if customers else None,
                ", ".join(ids) if ids else None,
            )

        if not prev.get("period_start") or not prev.get("period_end"):
            return None, None

        start = date.fromisoformat(prev["period_start"])
        end = date.fromisoformat(prev["period_end"])
        matching = [
            r
            for r in fam_setup
            if r.get("sku") == prev.get("sku")
            and _overlaps_iso(start, end, r.get("start_date"), r.get("end_date"))
        ]
        if field_name == "coverage":
            if matching:
                return "present", ", ".join(r["setup_id"] for r in matching)
            return "missing", "removed"

        if not matching:
            return None, "removed"

        target_ids = ", ".join(r["setup_id"] for r in matching if r.get("setup_id"))
        formatted_vals = [
            _format_setup_field_value(r, field_name) for r in matching
        ]
        unique_vals = list(dict.fromkeys(v for v in formatted_vals if v is not None))
        corrected_val = (
            ", ".join(unique_vals)
            if unique_vals
            else (None if field_name == "discount_end_date" else formatted_vals[0])
        )
        return corrected_val, target_ids or None

    if category == "one_time_mismatch":
        parts = prev["exception_key"].split("|")
        # Format: {family_id}|one_time_mismatch|{kind}|{description}|{field}
        if len(parts) >= 5:
            kind = parts[2]
            ot_field = parts[-1]
            description = "|".join(parts[3:-1])
        else:
            return None, None

        matching_ot = [
            r
            for r in fam_ot
            if r.get("kind", "").strip() == kind
            and r.get("description", "").strip() == description
        ]
        if ot_field == "coverage":
            if matching_ot:
                return "present", ", ".join(r["item_id"] for r in matching_ot)
            return "missing", "removed"

        if not matching_ot:
            return None, "removed"

        r0 = matching_ot[0]
        target_ids = ", ".join(r["item_id"] for r in matching_ot if r.get("item_id"))
        if ot_field == "amount":
            amt = to_money(r0["amount"])
            signed = -amt if kind == "credit" else amt
            return str(signed), target_ids or None
        if ot_field == "currency":
            return r0["currency"].strip().upper(), target_ids or None

    return None, None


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
        approval_threshold: Decimal | str | int | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir)
        self.results_dir = Path(results_dir) if results_dir is not None else None
        self.snapshot_path = (
            Path(snapshot_path) if snapshot_path is not None else None
        )
        self.approval_threshold: Decimal = _coerce_threshold(approval_threshold)

        self._pages_cache: dict[str, list[dict]] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            has_families = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='families'"
            ).fetchone()
            if has_families is not None:
                fam_cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(families)").fetchall()
                }
                if "current_snapshot_id" not in fam_cols:
                    # Legacy pre-P0 DB without snapshot lineage: if no human decisions exist,
                    # rebuild cleanly on the P0 schema; otherwise raise an explicit migration error.
                    non_init_events = conn.execute(
                        "SELECT COUNT(*) AS n FROM audit_events WHERE event_type != 'portfolio_ingested'"
                    ).fetchone()["n"]
                    if non_init_events == 0:
                        conn.executescript(
                            """
                            DROP TABLE IF EXISTS audit_events;
                            DROP TABLE IF EXISTS exceptions;
                            DROP TABLE IF EXISTS document_overrides;
                            DROP TABLE IF EXISTS families;
                            """
                        )
                    else:
                        raise RuntimeError(
                            f"Database {self.db_path} uses legacy pre-snapshot schema with "
                            f"{non_init_events} recorded decision(s); archive or specify a new db_path."
                        )
            conn.executescript(SCHEMA_SQL)
            post_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(families)").fetchall()
            }
            migrated_exposure_cols = False
            if "comparison_completed" not in post_cols:
                conn.execute(
                    "ALTER TABLE families ADD COLUMN comparison_completed INTEGER NOT NULL DEFAULT 1"
                )
                migrated_exposure_cols = True
            if "unquantified_finding_count" not in post_cols:
                conn.execute(
                    "ALTER TABLE families ADD COLUMN unquantified_finding_count INTEGER NOT NULL DEFAULT 0"
                )
                migrated_exposure_cols = True
            if migrated_exposure_cols:
                conn.execute(
                    """
                    UPDATE families
                    SET comparison_completed = CASE
                            WHEN EXISTS (
                                SELECT 1 FROM exceptions e
                                WHERE e.family_id = families.family_id
                                  AND e.pipeline_state = 'active'
                                  AND e.category = 'evidence_gate_hold'
                            ) THEN 0
                            ELSE 1
                        END,
                        unquantified_finding_count = CASE
                            WHEN EXISTS (
                                SELECT 1 FROM exceptions e
                                WHERE e.family_id = families.family_id
                                  AND e.pipeline_state = 'active'
                                  AND e.category = 'evidence_gate_hold'
                            ) THEN 0
                            ELSE (
                                SELECT COUNT(*) FROM exceptions e
                                WHERE e.family_id = families.family_id
                                  AND e.pipeline_state = 'active'
                                  AND e.category != 'evidence_gate_hold'
                                  AND (
                                      e.exposure_basis = 'unknown'
                                      OR e.exposure_amount IS NULL
                                      OR e.exposure_amount = ''
                                  )
                            )
                        END
                    """
                )
        finally:
            conn.close()

    def _load_documents_index(self) -> dict[str, list[dict]]:
        docs_by_family: dict[str, list[dict]] = defaultdict(list)
        with (self.data_dir / "documents_index.csv").open(
            newline="", encoding="utf-8"
        ) as fh:
            for row in csv.DictReader(fh):
                docs_by_family[row["family_id"]].append(row)
        return docs_by_family

    def _load_disk_setup_rows(self) -> tuple[list[dict], list[dict], str]:
        setup_path = self.data_dir / "billing_setup.csv"
        ot_path = self.data_dir / "billing_one_time_items.csv"
        setup_rows = _parse_csv_text(
            setup_path.read_text(encoding="utf-8"),
            REQUIRED_SETUP_COLUMNS,
            str(setup_path),
        )
        ot_rows = _parse_csv_text(
            ot_path.read_text(encoding="utf-8"),
            REQUIRED_ONE_TIME_COLUMNS,
            str(ot_path),
        )
        label = f"{setup_path.name} + {ot_path.name}"
        return setup_rows, ot_rows, label

    def _latest_run_and_snapshot_in_tx(
        self, conn: sqlite3.Connection
    ) -> tuple[dict, dict] | None:
        run_row = conn.execute(
            "SELECT * FROM reconciliation_runs ORDER BY run_id DESC LIMIT 1"
        ).fetchone()
        if run_row is None:
            return None
        snap_row = conn.execute(
            "SELECT * FROM setup_snapshots WHERE snapshot_id = ?",
            (run_row["snapshot_id"],),
        ).fetchone()
        if snap_row is None:
            return None
        return dict(run_row), dict(snap_row)

    def _register_snapshot_and_run_in_tx(
        self,
        conn: sqlite3.Connection,
        setup_rows: list[dict],
        ot_rows: list[dict],
        source_label: str,
        actor: str,
        trigger_type: str,
        families_evaluated: int,
    ) -> tuple[str, int, str | None]:
        prev_pair = self._latest_run_and_snapshot_in_tx(conn)
        prev_snapshot_id = prev_pair[1]["snapshot_id"] if prev_pair else None

        snap_id, setup_sha, ot_sha = _compute_snapshot_hashes(setup_rows, ot_rows)
        now = _utc_now_iso()

        conn.execute(
            """
            INSERT INTO setup_snapshots (
                snapshot_id, setup_sha256, one_time_sha256, source_label,
                recurring_row_count, one_time_row_count,
                recurring_rows_json, one_time_rows_json,
                imported_by, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_id) DO NOTHING
            """,
            (
                snap_id,
                setup_sha,
                ot_sha,
                source_label,
                len(setup_rows),
                len(ot_rows),
                json.dumps(setup_rows),
                json.dumps(ot_rows),
                actor,
                now,
            ),
        )
        cur = conn.execute(
            """
            INSERT INTO reconciliation_runs (
                snapshot_id, triggered_by, trigger_type, families_evaluated, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (snap_id, actor, trigger_type, families_evaluated, now),
        )
        run_id = int(cur.lastrowid)
        return snap_id, run_id, prev_snapshot_id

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
        family_ids: Sequence[str] | None = None,
        *,
        use_active_snapshot: bool = False,
    ) -> int:
        """Ingest or refresh complete contract families while preserving valid decisions."""
        actor_clean = _require_non_empty(actor, "Actor")
        docs_by_family = self._load_documents_index()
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

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing_count = conn.execute(
                "SELECT COUNT(*) AS n FROM families"
            ).fetchone()["n"]
            latest_pair = self._latest_run_and_snapshot_in_tx(conn)

            if use_active_snapshot and latest_pair is not None:
                snap_dict = latest_pair[1]
                setup_rows = json.loads(snap_dict["recurring_rows_json"])
                ot_rows = json.loads(snap_dict["one_time_rows_json"])
                source_label = snap_dict["source_label"]
            else:
                setup_rows, ot_rows, source_label = self._load_disk_setup_rows()

            cand_snap_id, _, _ = _compute_snapshot_hashes(setup_rows, ot_rows)
            prev_snap_id = latest_pair[1]["snapshot_id"] if latest_pair else None

            if existing_count == 0:
                trigger_type = "initial_ingest"
            elif prev_snap_id is not None and cand_snap_id != prev_snap_id:
                trigger_type = "snapshot_import"
            else:
                trigger_type = "manual_resync"

            snap_id, run_id, prev_snap_id = self._register_snapshot_and_run_in_tx(
                conn=conn,
                setup_rows=setup_rows,
                ot_rows=ot_rows,
                source_label=source_label,
                actor=actor_clean,
                trigger_type=trigger_type,
                families_evaluated=len(selected),
            )

            remediated_all: list[str] = []
            for fid in selected:
                rem = self._recompute_family_in_tx(
                    conn=conn,
                    family_id=fid,
                    drows=docs_by_family[fid],
                    saved_by_doc=saved_by_doc,
                    all_setup_rows=setup_rows,
                    all_ot_rows=ot_rows,
                    current_snapshot_id=snap_id,
                    current_run_id=run_id,
                    actor=actor_clean,
                )
                remediated_all.extend(rem)

            now = _utc_now_iso()
            if existing_count == 0 and selected:
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        created_at, family_id, exception_key, snapshot_id, run_id,
                        event_type, actor, before_state_json, after_state_json, rationale
                    ) VALUES (?, 'PORTFOLIO', NULL, ?, ?, 'portfolio_ingested', ?, NULL, ?, ?)
                    """,
                    (
                        now,
                        snap_id,
                        run_id,
                        actor_clean,
                        json.dumps(
                            {
                                "families_synced": len(selected),
                                "snapshot_id": snap_id,
                                "run_id": run_id,
                            }
                        ),
                        f"Initialized pre-invoice billing control queue across {len(selected)} contract families ({snap_id}).",
                    ),
                )
            elif prev_snap_id is not None and snap_id != prev_snap_id:
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        created_at, family_id, exception_key, snapshot_id, run_id,
                        event_type, actor, before_state_json, after_state_json, rationale
                    ) VALUES (?, 'PORTFOLIO', NULL, ?, ?, 'setup_snapshot_imported', ?, ?, ?, ?)
                    """,
                    (
                        now,
                        snap_id,
                        run_id,
                        actor_clean,
                        json.dumps({"snapshot_id": prev_snap_id}),
                        json.dumps(
                            {
                                "snapshot_id": snap_id,
                                "run_id": run_id,
                                "families_synced": len(selected),
                                "remediated_count": len(remediated_all),
                            }
                        ),
                        f"Imported refreshed billing setup snapshot {snap_id} (run #{run_id}).",
                    ),
                )

            conn.execute("COMMIT")
            return len(selected)
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def import_setup_snapshot(
        self,
        setup_csv_path: str | Path | None = None,
        one_time_csv_path: str | Path | None = None,
        *,
        setup_csv_text: str | None = None,
        one_time_csv_text: str | None = None,
        actor: str = "system",
        source_label: str | None = None,
        family_ids: Sequence[str] | None = None,
    ) -> dict:
        """Import a refreshed billing setup snapshot and re-run contract-to-setup reconciliation."""
        actor_clean = _require_non_empty(actor, "Actor / importer name")
        if setup_csv_path is not None and setup_csv_text is not None:
            raise ValueError("Provide either setup_csv_path or setup_csv_text, not both")
        if one_time_csv_path is not None and one_time_csv_text is not None:
            raise ValueError(
                "Provide either one_time_csv_path or one_time_csv_text, not both"
            )

        docs_by_family = self._load_documents_index()
        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            latest_pair = self._latest_run_and_snapshot_in_tx(conn)
            prev_snap_dict = latest_pair[1] if latest_pair else None

            neither_explicit = (
                setup_csv_path is None
                and setup_csv_text is None
                and one_time_csv_path is None
                and one_time_csv_text is None
            )

            label_parts: list[str] = []
            if neither_explicit:
                setup_rows, ot_rows, default_label = self._load_disk_setup_rows()
                resolved_label = source_label or default_label
            else:
                if setup_csv_text is not None:
                    setup_rows = _parse_csv_text(
                        setup_csv_text, REQUIRED_SETUP_COLUMNS, "billing_setup"
                    )
                    label_parts.append("uploaded:billing_setup.csv")
                elif setup_csv_path is not None:
                    p = Path(setup_csv_path)
                    setup_rows = _parse_csv_text(
                        p.read_text(encoding="utf-8"), REQUIRED_SETUP_COLUMNS, str(p)
                    )
                    label_parts.append(p.name)
                elif prev_snap_dict is not None:
                    setup_rows = json.loads(prev_snap_dict["recurring_rows_json"])
                    label_parts.append("retained:billing_setup")
                else:
                    setup_rows, _, _ = self._load_disk_setup_rows()
                    label_parts.append("billing_setup.csv")

                if one_time_csv_text is not None:
                    ot_rows = _parse_csv_text(
                        one_time_csv_text,
                        REQUIRED_ONE_TIME_COLUMNS,
                        "billing_one_time_items",
                    )
                    label_parts.append("uploaded:billing_one_time_items.csv")
                elif one_time_csv_path is not None:
                    p_ot = Path(one_time_csv_path)
                    ot_rows = _parse_csv_text(
                        p_ot.read_text(encoding="utf-8"),
                        REQUIRED_ONE_TIME_COLUMNS,
                        str(p_ot),
                    )
                    label_parts.append(p_ot.name)
                elif prev_snap_dict is not None:
                    ot_rows = json.loads(prev_snap_dict["one_time_rows_json"])
                    label_parts.append("retained:billing_one_time_items")
                else:
                    _, ot_rows, _ = self._load_disk_setup_rows()
                    label_parts.append("billing_one_time_items.csv")

                resolved_label = source_label or " + ".join(label_parts)

            if family_ids is not None:
                selected = sorted(family_ids)
            else:
                existing_fams = [
                    r["family_id"]
                    for r in conn.execute(
                        "SELECT family_id FROM families ORDER BY family_id ASC"
                    ).fetchall()
                ]
                selected = (
                    existing_fams
                    if existing_fams
                    else sorted(
                        fid
                        for fid, drows in docs_by_family.items()
                        if all(d["doc_id"] in saved_by_doc for d in drows)
                    )
                )

            snap_id, run_id, prev_snap_id = self._register_snapshot_and_run_in_tx(
                conn=conn,
                setup_rows=setup_rows,
                ot_rows=ot_rows,
                source_label=resolved_label,
                actor=actor_clean,
                trigger_type="snapshot_import",
                families_evaluated=len(selected),
            )

            remediated_keys: list[str] = []
            for fid in selected:
                rem = self._recompute_family_in_tx(
                    conn=conn,
                    family_id=fid,
                    drows=docs_by_family[fid],
                    saved_by_doc=saved_by_doc,
                    all_setup_rows=setup_rows,
                    all_ot_rows=ot_rows,
                    current_snapshot_id=snap_id,
                    current_run_id=run_id,
                    actor=actor_clean,
                )
                remediated_keys.extend(rem)

            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, 'PORTFOLIO', NULL, ?, ?, 'setup_snapshot_imported', ?, ?, ?, ?)
                """,
                (
                    _utc_now_iso(),
                    snap_id,
                    run_id,
                    actor_clean,
                    json.dumps({"snapshot_id": prev_snap_id}),
                    json.dumps(
                        {
                            "snapshot_id": snap_id,
                            "run_id": run_id,
                            "source_label": resolved_label,
                            "families_synced": len(selected),
                            "remediated_count": len(remediated_keys),
                        }
                    ),
                    f"Imported setup snapshot {snap_id} ({resolved_label}); reconciled {len(selected)} families.",
                ),
            )
            conn.execute("COMMIT")
            return {
                "snapshot_id": snap_id,
                "previous_snapshot_id": prev_snap_id,
                "snapshot_changed": snap_id != prev_snap_id,
                "run_id": run_id,
                "families_synced": len(selected),
                "remediated_exceptions": remediated_keys,
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def build_family_runtime_bundle(self, family_id: str) -> FamilyRuntimeBundle:
        """Reconstruct live runtime objects for UI tables and PDF highlighting."""
        docs_by_family = self._load_documents_index()
        if family_id not in docs_by_family:
            raise ValueError(f"Unknown family_id: {family_id}")

        conn = self._connect()
        try:
            overrides = self._active_overrides_for_family(conn, family_id)
            latest_pair = self._latest_run_and_snapshot_in_tx(conn)
        finally:
            conn.close()

        if latest_pair is not None:
            run_dict, snap_dict = latest_pair
            setup_rows = json.loads(snap_dict["recurring_rows_json"])
            ot_rows = json.loads(snap_dict["one_time_rows_json"])
            snap_id = snap_dict["snapshot_id"]
            run_id = int(run_dict["run_id"])
        else:
            setup_rows, ot_rows, _ = self._load_disk_setup_rows()
            snap_id, _, _ = _compute_snapshot_hashes(setup_rows, ot_rows)
            run_id = 0

        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )
        drows = docs_by_family[family_id]
        doc_ids = [d["doc_id"] for d in drows]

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
            snapshot_id=snap_id,
            run_id=run_id,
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
        current_snapshot_id: str,
        current_run_id: int,
        actor: str = "system",
    ) -> list[str]:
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
        existing_fam_row = conn.execute(
            "SELECT * FROM families WHERE family_id = ?", (family_id,)
        ).fetchone()
        existing_fam = dict(existing_fam_row) if existing_fam_row else None

        generated: dict[str, dict] = {}
        extractions: dict[str, ExtractedDocument] = {}
        pages_by_doc: dict[str, list[dict]] = {}
        evidence_checks: dict[str, list[dict]] = {}
        parse_or_quote_blocked = False
        report: FamilyValidationReport | None = None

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
                target_id = (
                    ", ".join(matching_setup_ids) if matching_setup_ids else "missing"
                )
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
                        actionable = (
                            f.actual is not None
                            and f.expected is None
                            and any(
                                r["sku"] == f.sku
                                and Decimal(str(r.get("discount_percent") or 0)) > 0
                                and r.get("discount_end_date") in (None, "")
                                for r in report.recurring_rows
                            )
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
                                    and any(
                                        li.sku.value == f.sku
                                        for li in w_ext.line_items
                                    )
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
                            "expected_value": _fmt_val(f.expected)
                            or "unstated (null)",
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
                    if r["kind"] == ot_f.kind
                    and r["description"] == ot_f.description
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
                        else (
                            "variance"
                            if ot_f.status == "mismatch"
                            else "review_hold"
                        )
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

        now = _utc_now_iso()
        remediated_keys: list[str] = []

        # Upsert active exceptions while preserving immutable initial setup values
        # and enforcing regression / approval rules.
        for ex_key, payload in generated.items():
            prev = existing_ex_rows.get(ex_key)
            disposition = prev["disposition"] if prev else "pending"
            approval_required = int(prev["approval_required"]) if prev else 0
            approval_status = prev["approval_status"] if prev else "not_required"
            approved_by = prev["approved_by"] if prev else None
            approval_note = prev["approval_note"] if prev else None
            approved_at = prev["approved_at"] if prev else None

            # Regression handling: if a previously resolved exception re-appears in a later snapshot
            # or after reverting an override, reopen it and log a regression audit event.
            if prev and prev["pipeline_state"] in (
                "resolved_by_override",
                "resolved_by_remediation",
            ):
                was_remediation = (
                    prev["pipeline_state"] == "resolved_by_remediation"
                )
                disposition = (
                    "hold_billing_fix_setup"
                    if was_remediation and prev.get("remediation_ticket")
                    else "pending"
                )
                approval_required = 0
                approval_status = "not_required"
                approved_by = approval_note = approved_at = None
                if was_remediation:
                    conn.execute(
                        """
                        INSERT INTO audit_events (
                            created_at, family_id, exception_key, snapshot_id, run_id,
                            event_type, actor, before_state_json, after_state_json, rationale
                        ) VALUES (?, ?, ?, ?, ?, 'exception_reopened_by_snapshot', ?, ?, ?, ?)
                        """,
                        (
                            now,
                            family_id,
                            ex_key,
                            current_snapshot_id,
                            current_run_id,
                            actor,
                            json.dumps(
                                {
                                    "pipeline_state": prev["pipeline_state"],
                                    "disposition": prev["disposition"],
                                    "resolved_snapshot_id": prev["resolved_snapshot_id"],
                                    "corrected_configured_value": prev[
                                        "corrected_configured_value"
                                    ],
                                }
                            ),
                            json.dumps(
                                {
                                    "pipeline_state": "active",
                                    "disposition": disposition,
                                    "configured_value": payload["configured_value"],
                                    "setup_target_id": payload["setup_target_id"],
                                }
                            ),
                            f"Exception re-appeared in snapshot {current_snapshot_id} (configured={payload['configured_value']!r}).",
                        ),
                    )

            # Defense-in-depth: an active exception can NEVER hold disposition='remediated_verified'.
            if disposition == "remediated_verified":
                disposition = "hold_billing_fix_setup"

            # Re-evaluate threshold requirement if variance changed under a new snapshot/override
            # while disposition is accept_variance_exception.
            if disposition == "accept_variance_exception":
                still_needs = _requires_variance_approval(
                    payload, self.approval_threshold
                )
                if still_needs and not approval_required:
                    approval_required = 1
                    approval_status = "pending_approval"
                    approved_by = approval_note = approved_at = None
                elif (
                    prev
                    and prev.get("configured_value") != payload["configured_value"]
                    and approval_status == "approved"
                ):
                    # Configured value changed to a different wrong amount; prior approval no longer applies.
                    approval_required = 1 if still_needs else 0
                    approval_status = (
                        "pending_approval" if still_needs else "not_required"
                    )
                    approved_by = approval_note = approved_at = None

            conn.execute(
                """
                INSERT INTO exceptions (
                    exception_key, family_id, category, severity, doc_id, sku,
                    field_name, period_start, period_end, title, detail,
                    expected_value,
                    original_configured_value, original_setup_target_id,
                    detected_snapshot_id, detected_run_id,
                    configured_value, setup_target_id,
                    last_seen_snapshot_id, last_seen_run_id,
                    corrected_configured_value, corrected_setup_target_id,
                    resolved_snapshot_id, resolved_run_id,
                    variance_amount, exposure_amount, exposure_basis, currency,
                    evidence_json, pipeline_state, disposition, reviewer,
                    decision_note, remediation_ticket, decided_at,
                    approval_required, approval_status, approved_by, approval_note, approved_at
                ) VALUES (
                    :exception_key, :family_id, :category, :severity, :doc_id, :sku,
                    :field_name, :period_start, :period_end, :title, :detail,
                    :expected_value,
                    :original_configured_value, :original_setup_target_id,
                    :detected_snapshot_id, :detected_run_id,
                    :configured_value, :setup_target_id,
                    :last_seen_snapshot_id, :last_seen_run_id,
                    NULL, NULL, NULL, NULL,
                    :variance_amount, :exposure_amount, :exposure_basis, :currency,
                    :evidence_json, 'active', :disposition, :reviewer,
                    :decision_note, :remediation_ticket, :decided_at,
                    :approval_required, :approval_status, :approved_by, :approval_note, :approved_at
                )
                ON CONFLICT(exception_key) DO UPDATE SET
                    severity = excluded.severity,
                    title = excluded.title,
                    detail = excluded.detail,
                    expected_value = excluded.expected_value,
                    configured_value = excluded.configured_value,
                    setup_target_id = excluded.setup_target_id,
                    last_seen_snapshot_id = excluded.last_seen_snapshot_id,
                    last_seen_run_id = excluded.last_seen_run_id,
                    corrected_configured_value = NULL,
                    corrected_setup_target_id = NULL,
                    resolved_snapshot_id = NULL,
                    resolved_run_id = NULL,
                    variance_amount = excluded.variance_amount,
                    exposure_amount = excluded.exposure_amount,
                    exposure_basis = excluded.exposure_basis,
                    currency = excluded.currency,
                    evidence_json = excluded.evidence_json,
                    pipeline_state = 'active',
                    disposition = excluded.disposition,
                    approval_required = excluded.approval_required,
                    approval_status = excluded.approval_status,
                    approved_by = excluded.approved_by,
                    approval_note = excluded.approval_note,
                    approved_at = excluded.approved_at
                """,
                {
                    **payload,
                    "original_configured_value": (
                        prev["original_configured_value"]
                        if prev
                        else payload["configured_value"]
                    ),
                    "original_setup_target_id": (
                        prev["original_setup_target_id"]
                        if prev
                        else payload["setup_target_id"]
                    ),
                    "detected_snapshot_id": (
                        prev["detected_snapshot_id"]
                        if prev
                        else current_snapshot_id
                    ),
                    "detected_run_id": (
                        prev["detected_run_id"] if prev else current_run_id
                    ),
                    "last_seen_snapshot_id": current_snapshot_id,
                    "last_seen_run_id": current_run_id,
                    "disposition": disposition,
                    "reviewer": prev["reviewer"] if prev else None,
                    "decision_note": prev["decision_note"] if prev else None,
                    "remediation_ticket": (
                        prev["remediation_ticket"] if prev else None
                    ),
                    "decided_at": prev["decided_at"] if prev else None,
                    "approval_required": approval_required,
                    "approval_status": approval_status,
                    "approved_by": approved_by,
                    "approval_note": approval_note,
                    "approved_at": approved_at,
                },
            )

        # Transition previously active exceptions that are no longer generated.
        for ex_key, prev in existing_ex_rows.items():
            if ex_key in generated or prev["pipeline_state"] != "active":
                continue

            snapshot_changed = current_snapshot_id != prev["last_seen_snapshot_id"]

            # Guard against false remediation when comparison of that field was skipped
            # (e.g., family hit customer_mismatch or unit_price was skipped due to currency flip).
            field_was_evaluated = not parse_or_quote_blocked and report is not None
            if field_was_evaluated and report is not None:
                if prev["field_name"] == "customer_name":
                    field_was_evaluated = (
                        report.status != "customer_mismatch" and bool(fam_setup)
                    )
                elif report.status == "customer_mismatch":
                    field_was_evaluated = False
                elif prev["category"] == "recurring_mismatch" and (
                    prev["field_name"] in report.skipped_recurring_fields
                ):
                    field_was_evaluated = False
                elif prev["category"] == "one_time_mismatch":
                    parts = ex_key.split("|")
                    if len(parts) >= 5 and parts[-1] == "amount":
                        prefix = "|".join(parts[:-1]) + "|"
                        if any(
                            k.startswith(prefix)
                            and k.endswith(("|currency", "|coverage"))
                            for k in generated
                        ):
                            field_was_evaluated = False

            if not field_was_evaluated:
                # Keep exception active because upstream blocker prevented evaluating this field.
                continue

            if snapshot_changed and prev["category"] in (
                "recurring_mismatch",
                "one_time_mismatch",
                "term_ambiguity_review",
            ):
                corrected_val, corrected_target = _resolve_remediated_values(
                    prev, fam_setup, fam_ot
                )
                conn.execute(
                    """
                    UPDATE exceptions
                    SET pipeline_state = 'resolved_by_remediation',
                        disposition = 'remediated_verified',
                        corrected_configured_value = ?,
                        corrected_setup_target_id = ?,
                        resolved_snapshot_id = ?,
                        resolved_run_id = ?,
                        decided_at = COALESCE(decided_at, ?),
                        approval_required = 0,
                        approval_status = 'not_required'
                    WHERE exception_key = ?
                    """,
                    (
                        corrected_val,
                        corrected_target,
                        current_snapshot_id,
                        current_run_id,
                        now,
                        ex_key,
                    ),
                )
                remediated_keys.append(ex_key)
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        created_at, family_id, exception_key, snapshot_id, run_id,
                        event_type, actor, before_state_json, after_state_json, rationale
                    ) VALUES (?, ?, ?, ?, ?, 'exception_remediated_verified', ?, ?, ?, ?)
                    """,
                    (
                        now,
                        family_id,
                        ex_key,
                        current_snapshot_id,
                        current_run_id,
                        actor,
                        json.dumps(
                            {
                                "pipeline_state": prev["pipeline_state"],
                                "disposition": prev["disposition"],
                                "original_configured_value": prev[
                                    "original_configured_value"
                                ],
                                "original_setup_target_id": prev[
                                    "original_setup_target_id"
                                ],
                                "detected_snapshot_id": prev["detected_snapshot_id"],
                                "detected_run_id": prev["detected_run_id"],
                            }
                        ),
                        json.dumps(
                            {
                                "pipeline_state": "resolved_by_remediation",
                                "disposition": "remediated_verified",
                                "corrected_configured_value": corrected_val,
                                "corrected_setup_target_id": corrected_target,
                                "resolved_snapshot_id": current_snapshot_id,
                                "resolved_run_id": current_run_id,
                            }
                        ),
                        (
                            f"Refreshed setup snapshot {current_snapshot_id} (run #{current_run_id}) "
                            f"confirmed mismatch resolved: {prev['original_setup_target_id']}="
                            f"{prev['original_configured_value']!r} -> "
                            f"{corrected_target}={corrected_val!r}."
                        ),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE exceptions
                    SET pipeline_state = 'resolved_by_override',
                        disposition = CASE
                            WHEN disposition = 'pending' THEN 'confirmed_contract_term'
                            ELSE disposition
                        END,
                        resolved_snapshot_id = ?,
                        resolved_run_id = ?,
                        approval_required = 0,
                        approval_status = 'not_required'
                    WHERE exception_key = ?
                    """,
                    (current_snapshot_id, current_run_id, ex_key),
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
            and r["disposition"] != "hold_billing_fix_setup"
        )
        open_mismatches = sum(
            1
            for r in active_rows
            if r["category"] in ("recurring_mismatch", "one_time_mismatch")
            and r["disposition"]
            not in ("hold_billing_fix_setup", "accept_variance_exception")
        )
        open_reviews = sum(
            1
            for r in active_rows
            if r["category"] == "term_ambiguity_review"
            and r["disposition"]
            not in (
                "hold_billing_fix_setup",
                "accept_variance_exception",
                "confirmed_contract_term",
            )
        )
        held_remediation = sum(
            1
            for r in active_rows
            if r["disposition"] == "hold_billing_fix_setup"
        )
        pending_approvals = sum(
            1
            for r in active_rows
            if r["disposition"]
            in ("accept_variance_exception", "confirmed_contract_term")
            and int(r["approval_required"]) == 1
            and r["approval_status"] != "approved"
        )
        resolved_count = sum(
            1
            for r in final_ex_rows
            if r["pipeline_state"]
            in ("resolved_by_override", "resolved_by_remediation")
            or (
                r["pipeline_state"] == "active"
                and r["disposition"]
                in ("accept_variance_exception", "confirmed_contract_term")
                and (
                    int(r["approval_required"]) == 0
                    or r["approval_status"] == "approved"
                )
            )
        )

        released_by = existing_fam["released_by"] if existing_fam else None
        released_at = existing_fam["released_at"] if existing_fam else None
        release_note = existing_fam["release_note"] if existing_fam else None
        released_snap = (
            existing_fam["released_snapshot_id"] if existing_fam else None
        )
        released_run = existing_fam["released_run_id"] if existing_fam else None

        if open_blockers > 0:
            control_status: ControlStatus = "blocked_evidence"
        elif (open_mismatches + open_reviews) > 0:
            control_status = "open_exceptions"
        elif held_remediation > 0:
            control_status = "held_for_remediation"
        elif pending_approvals > 0:
            control_status = "pending_approval"
        elif released_by:
            control_status = "released_to_billing"
        else:
            control_status = "ready_for_release"

        if control_status != "released_to_billing" and released_by is not None:
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, NULL, ?, ?, 'family_release_invalidated', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    current_snapshot_id,
                    current_run_id,
                    actor,
                    json.dumps(
                        {
                            "control_status": "released_to_billing",
                            "released_by": released_by,
                            "released_snapshot_id": released_snap,
                            "released_run_id": released_run,
                        }
                    ),
                    json.dumps(
                        {
                            "control_status": control_status,
                            "current_snapshot_id": current_snapshot_id,
                            "current_run_id": current_run_id,
                        }
                    ),
                    (
                        f"Billing release invalidated under snapshot {current_snapshot_id} "
                        f"(run #{current_run_id}) due to active control exceptions ({control_status})."
                    ),
                ),
            )
            released_by = released_at = release_note = released_snap = released_run = (
                None
            )

        comparison_completed = 0 if parse_or_quote_blocked else 1
        if not comparison_completed or report is None:
            unquantified_finding_count = 0
        else:
            active_unquantified = sum(
                1
                for r in active_rows
                if r["category"] != "evidence_gate_hold"
                and (
                    r.get("exposure_basis") == "unknown"
                    or r.get("exposure_amount") in (None, "")
                )
            )
            skipped_or_halted = (
                1
                if report.status == "customer_mismatch"
                else len(report.skipped_recurring_fields)
            )
            unquantified_finding_count = max(
                active_unquantified, skipped_or_halted
            )

        conn.execute(
            """
            INSERT INTO families (
                family_id, customer_name, currency, document_ids_json,
                control_status, current_snapshot_id, current_run_id,
                charge_exposure, net_charge_variance, cadence_exposure,
                comparison_completed, unquantified_finding_count,
                open_blocker_count, open_mismatch_count, open_review_count,
                held_remediation_count, pending_approval_count, resolved_exception_count,
                released_by, released_at, release_note,
                released_snapshot_id, released_run_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(family_id) DO UPDATE SET
                customer_name = excluded.customer_name,
                currency = excluded.currency,
                document_ids_json = excluded.document_ids_json,
                control_status = excluded.control_status,
                current_snapshot_id = excluded.current_snapshot_id,
                current_run_id = excluded.current_run_id,
                charge_exposure = excluded.charge_exposure,
                net_charge_variance = excluded.net_charge_variance,
                cadence_exposure = excluded.cadence_exposure,
                comparison_completed = excluded.comparison_completed,
                unquantified_finding_count = excluded.unquantified_finding_count,
                open_blocker_count = excluded.open_blocker_count,
                open_mismatch_count = excluded.open_mismatch_count,
                open_review_count = excluded.open_review_count,
                held_remediation_count = excluded.held_remediation_count,
                pending_approval_count = excluded.pending_approval_count,
                resolved_exception_count = excluded.resolved_exception_count,
                released_by = excluded.released_by,
                released_at = excluded.released_at,
                release_note = excluded.release_note,
                released_snapshot_id = excluded.released_snapshot_id,
                released_run_id = excluded.released_run_id,
                updated_at = excluded.updated_at
            """,
            (
                family_id,
                customer_name,
                currency,
                json.dumps(doc_ids),
                control_status,
                current_snapshot_id,
                current_run_id,
                f"{charge_exp:.2f}",
                f"{net_variance:.2f}",
                f"{cadence_exp:.2f}",
                comparison_completed,
                unquantified_finding_count,
                open_blockers,
                open_mismatches,
                open_reviews,
                held_remediation,
                pending_approvals,
                resolved_count,
                released_by,
                released_at,
                release_note,
                released_snap,
                released_run,
                now,
            ),
        )
        return remediated_keys

    def _refresh_single_family_in_tx(
        self,
        conn: sqlite3.Connection,
        family_id: str,
        actor: str,
        create_override_run: bool = False,
    ) -> tuple[dict, str, int]:
        docs_by_family = self._load_documents_index()
        saved_by_doc = load_operational_extractions(
            data_dir=self.data_dir,
            results_dir=self.results_dir,
            snapshot_path=self.snapshot_path,
        )
        latest_pair = self._latest_run_and_snapshot_in_tx(conn)
        if latest_pair is None:
            setup_rows, ot_rows, label = self._load_disk_setup_rows()
            snap_id, run_id, _ = self._register_snapshot_and_run_in_tx(
                conn=conn,
                setup_rows=setup_rows,
                ot_rows=ot_rows,
                source_label=label,
                actor=actor,
                trigger_type="initial_ingest",
                families_evaluated=1,
            )
        else:
            run_dict, snap_dict = latest_pair
            setup_rows = json.loads(snap_dict["recurring_rows_json"])
            ot_rows = json.loads(snap_dict["one_time_rows_json"])
            snap_id = snap_dict["snapshot_id"]
            if create_override_run:
                cur = conn.execute(
                    """
                    INSERT INTO reconciliation_runs (
                        snapshot_id, triggered_by, trigger_type, families_evaluated, created_at
                    ) VALUES (?, ?, 'document_override', 1, ?)
                    """,
                    (snap_id, actor, _utc_now_iso()),
                )
                run_id = int(cur.lastrowid)
            else:
                run_id = int(run_dict["run_id"])

        self._recompute_family_in_tx(
            conn=conn,
            family_id=family_id,
            drows=docs_by_family[family_id],
            saved_by_doc=saved_by_doc,
            all_setup_rows=setup_rows,
            all_ot_rows=ot_rows,
            current_snapshot_id=snap_id,
            current_run_id=run_id,
            actor=actor,
        )
        updated = self._row_to_family_dict(
            conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
        )
        return updated, snap_id, run_id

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

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_key = ?",
                (exception_key,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown exception_key: {exception_key}")

            before = dict(row)
            family_id = before["family_id"]
            p_state = before["pipeline_state"]
            category = before["category"]

            # 1. Prevent unverified self-attested remediation.
            if disposition == "remediated_verified":
                if p_state != "resolved_by_remediation":
                    raise ValueError(
                        f"Cannot mark {exception_key!r} as 'remediated_verified' while "
                        f"mismatch is still active in snapshot {before['last_seen_snapshot_id']} "
                        f"(expected={before['expected_value']!r}, "
                        f"configured={before['configured_value']!r} on {before['setup_target_id']!r}). "
                        "Import a corrected billing setup snapshot and re-run comparison first."
                    )

            elif p_state != "active":
                raise ValueError(
                    f"Cannot change disposition of {exception_key!r} to {disposition!r}: "
                    f"exception is already {p_state!r}."
                )

            # 2. Prevent bypassing remediation or variance approval via confirmed_contract_term
            #    or accepting variance on unverified PDF quotes.
            if disposition == "confirmed_contract_term" and category in (
                "recurring_mismatch",
                "one_time_mismatch",
                "evidence_gate_hold",
            ):
                raise ValueError(
                    f"Disposition 'confirmed_contract_term' is not valid on {category!r}; "
                    "hold billing for setup remediation, accept a commercial variance exception, "
                    "or verify contract quote via adjudicate_document_override."
                )

            if disposition == "accept_variance_exception" and category == "evidence_gate_hold":
                raise ValueError(
                    "Cannot accept variance on an unverified PDF quote; adjudicate the PDF quote "
                    "first so automated billing comparison can run."
                )

            # 3. Determine materiality / separate-approval requirement.
            approval_required = 0
            approval_status: ApprovalStatus = "not_required"
            if p_state == "active" and disposition in (
                "accept_variance_exception",
                "confirmed_contract_term",
            ):
                if _requires_variance_approval(before, self.approval_threshold):
                    approval_required = 1
                    approval_status = "pending_approval"

            now = _utc_now_iso()
            ticket = remediation_ticket.strip() or None

            conn.execute(
                """
                UPDATE exceptions
                SET disposition = ?,
                    reviewer = ?,
                    decision_note = ?,
                    remediation_ticket = ?,
                    decided_at = ?,
                    approval_required = ?,
                    approval_status = ?,
                    approved_by = NULL,
                    approval_note = NULL,
                    approved_at = NULL
                WHERE exception_key = ?
                """,
                (
                    disposition,
                    actor,
                    note,
                    ticket,
                    now,
                    approval_required,
                    approval_status,
                    exception_key,
                ),
            )
            after_ex = dict(
                conn.execute(
                    "SELECT * FROM exceptions WHERE exception_key = ?",
                    (exception_key,),
                ).fetchone()
            )
            updated_fam, snap_id, run_id = self._refresh_single_family_in_tx(
                conn, family_id, actor=actor, create_override_run=False
            )

            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, ?, ?, ?, 'exception_dispositioned', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    exception_key,
                    snap_id,
                    run_id,
                    actor,
                    json.dumps(
                        {
                            "disposition": before["disposition"],
                            "approval_status": before["approval_status"],
                            "remediation_ticket": before["remediation_ticket"],
                        }
                    ),
                    json.dumps(
                        {
                            "disposition": after_ex["disposition"],
                            "approval_required": after_ex["approval_required"],
                            "approval_status": after_ex["approval_status"],
                            "remediation_ticket": after_ex["remediation_ticket"],
                            "family_control_status": updated_fam["control_status"],
                        }
                    ),
                    note,
                ),
            )
            conn.execute("COMMIT")
            return updated_fam
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def approve_exception_variance(
        self,
        exception_key: str,
        approver: str,
        approval_note: str,
        decision: Literal["approved", "rejected"] = "approved",
    ) -> dict:
        """Record second-person controller approval or rejection for an above-threshold variance."""
        actor = _require_non_empty(approver, "Approver name")
        note = _require_non_empty(approval_note, "Approval rationale")
        if decision not in ("approved", "rejected"):
            raise ValueError(f"Unsupported approval decision: {decision!r}")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_key = ?",
                (exception_key,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown exception_key: {exception_key}")

            before = dict(row)
            if (
                before["pipeline_state"] != "active"
                or int(before["approval_required"]) != 1
                or before["approval_status"] != "pending_approval"
            ):
                raise ValueError(
                    f"Exception {exception_key!r} is not awaiting variance approval "
                    f"(pipeline_state={before['pipeline_state']!r}, "
                    f"approval_status={before['approval_status']!r})."
                )

            submitter = (before.get("reviewer") or "").strip()
            if decision == "approved" and submitter and actor.lower() == submitter.lower():
                raise ValueError(
                    f"Segregation-of-duties violation: variance approver ({actor!r}) "
                    f"must be a separate person from the submitting reviewer ({submitter!r})."
                )

            now = _utc_now_iso()
            family_id = before["family_id"]

            if decision == "approved":
                new_disp = before["disposition"]
                new_app_status: ApprovalStatus = "approved"
                event_type = "exception_variance_approved"
            else:
                new_disp = "hold_billing_fix_setup"
                new_app_status = "rejected"
                event_type = "exception_variance_rejected"

            conn.execute(
                """
                UPDATE exceptions
                SET disposition = ?,
                    approval_status = ?,
                    approved_by = ?,
                    approval_note = ?,
                    approved_at = ?
                WHERE exception_key = ?
                """,
                (new_disp, new_app_status, actor, note, now, exception_key),
            )
            updated_fam, snap_id, run_id = self._refresh_single_family_in_tx(
                conn, family_id, actor=actor, create_override_run=False
            )

            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    exception_key,
                    snap_id,
                    run_id,
                    event_type,
                    actor,
                    json.dumps(
                        {
                            "disposition": before["disposition"],
                            "approval_status": before["approval_status"],
                            "reviewer": before["reviewer"],
                            "exposure_amount": before["exposure_amount"],
                            "exposure_basis": before["exposure_basis"],
                        }
                    ),
                    json.dumps(
                        {
                            "disposition": new_disp,
                            "approval_status": new_app_status,
                            "approved_by": actor,
                            "family_control_status": updated_fam["control_status"],
                        }
                    ),
                    note,
                ),
            )
            conn.execute("COMMIT")
            return updated_fam
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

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

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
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
                        decided_at = ?,
                        approval_required = 0,
                        approval_status = 'not_required'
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

            after_fam, snap_id, run_id = self._refresh_single_family_in_tx(
                conn, family_id, actor=actor, create_override_run=True
            )
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    exception_key,
                    snap_id,
                    run_id,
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
            conn.execute("COMMIT")
            return after_fam
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def sign_off_family_release(
        self,
        family_id: str,
        reviewer: str,
        release_note: str,
    ) -> dict:
        """Authorize a family for billing strictly once when ready_for_release."""
        actor = _require_non_empty(reviewer, "Controller / reviewer name")
        note = _require_non_empty(release_note, "Release sign-off note")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            fam = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
            if fam is None:
                raise ValueError(f"Unknown family_id: {family_id}")

            before = dict(fam)
            if before["control_status"] == "released_to_billing":
                raise ValueError(
                    f"Family {family_id} is already released_to_billing "
                    f"(released by {before['released_by']!r} at {before['released_at']} "
                    f"on snapshot {before['released_snapshot_id']}). "
                    "Revoke the existing release explicitly before re-authorizing."
                )

            if before["control_status"] != "ready_for_release":
                raise ValueError(
                    f"Cannot release {family_id} while control_status is "
                    f"{before['control_status']!r}; resolve open exceptions, "
                    "remediation holds, and pending variance approvals first."
                )

            if (
                int(before["open_blocker_count"])
                + int(before["open_mismatch_count"])
                + int(before["open_review_count"])
                + int(before["held_remediation_count"])
                + int(before["pending_approval_count"])
            ) > 0:
                raise ValueError(
                    f"Cannot release {family_id}: unresolved control counts remain."
                )

            snap_id = before["current_snapshot_id"]
            run_id = int(before["current_run_id"])
            now = _utc_now_iso()

            conn.execute(
                """
                UPDATE families
                SET control_status = 'released_to_billing',
                    released_by = ?,
                    released_at = ?,
                    release_note = ?,
                    released_snapshot_id = ?,
                    released_run_id = ?,
                    updated_at = ?
                WHERE family_id = ?
                """,
                (actor, now, note, snap_id, run_id, now, family_id),
            )
            after = self._row_to_family_dict(
                conn.execute(
                    "SELECT * FROM families WHERE family_id = ?", (family_id,)
                ).fetchone()
            )
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, NULL, ?, ?, 'family_released_to_billing', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    snap_id,
                    run_id,
                    actor,
                    json.dumps({"control_status": before["control_status"]}),
                    json.dumps(
                        {
                            "control_status": after["control_status"],
                            "released_by": actor,
                            "released_at": now,
                            "released_snapshot_id": snap_id,
                            "released_run_id": run_id,
                        }
                    ),
                    note,
                ),
            )
            conn.execute("COMMIT")
            return after
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def revoke_family_release(
        self,
        family_id: str,
        reviewer: str,
        rationale: str,
    ) -> dict:
        """Re-open a released family back to ready_for_release with an audit record."""
        actor = _require_non_empty(reviewer, "Reviewer name")
        reason = _require_non_empty(rationale, "Revocation rationale")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            fam = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
            if fam is None:
                raise ValueError(f"Unknown family_id: {family_id}")
            before = dict(fam)
            if before["control_status"] != "released_to_billing":
                raise ValueError(
                    f"Cannot revoke release for {family_id}: current status is "
                    f"{before['control_status']!r}, not 'released_to_billing'."
                )
            now = _utc_now_iso()
            conn.execute(
                """
                UPDATE families
                SET released_by = NULL,
                    released_at = NULL,
                    release_note = NULL,
                    released_snapshot_id = NULL,
                    released_run_id = NULL,
                    updated_at = ?
                WHERE family_id = ?
                """,
                (now, family_id),
            )
            after, snap_id, run_id = self._refresh_single_family_in_tx(
                conn, family_id, actor=actor, create_override_run=False
            )
            conn.execute(
                """
                INSERT INTO audit_events (
                    created_at, family_id, exception_key, snapshot_id, run_id,
                    event_type, actor, before_state_json, after_state_json, rationale
                ) VALUES (?, ?, NULL, ?, ?, 'family_release_revoked', ?, ?, ?, ?)
                """,
                (
                    now,
                    family_id,
                    snap_id,
                    run_id,
                    actor,
                    json.dumps(
                        {
                            "control_status": before["control_status"],
                            "released_by": before["released_by"],
                            "released_snapshot_id": before["released_snapshot_id"],
                        }
                    ),
                    json.dumps({"control_status": after["control_status"]}),
                    reason,
                ),
            )
            conn.execute("COMMIT")
            return after
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Query Helpers for UI & Reporting
    # ------------------------------------------------------------------

    def get_active_snapshot(self) -> dict | None:
        conn = self._connect()
        try:
            pair = self._latest_run_and_snapshot_in_tx(conn)
        finally:
            conn.close()
        if pair is None:
            return None
        run_dict, snap_dict = pair
        return {
            "snapshot_id": snap_dict["snapshot_id"],
            "setup_sha256": snap_dict["setup_sha256"],
            "one_time_sha256": snap_dict["one_time_sha256"],
            "source_label": snap_dict["source_label"],
            "recurring_row_count": snap_dict["recurring_row_count"],
            "one_time_row_count": snap_dict["one_time_row_count"],
            "imported_by": snap_dict["imported_by"],
            "imported_at": snap_dict["imported_at"],
            "latest_run_id": run_dict["run_id"],
            "latest_trigger_type": run_dict["trigger_type"],
        }

    def list_snapshots(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT snapshot_id, setup_sha256, one_time_sha256, source_label,
                       recurring_row_count, one_time_row_count, imported_by, imported_at
                FROM setup_snapshots
                ORDER BY imported_at DESC
                """
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def list_reconciliation_runs(self, limit: int = 100) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM reconciliation_runs
                ORDER BY run_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_family_dict(row: sqlite3.Row) -> dict:
        item = dict(row)
        item["comparison_completed"] = int(item.get("comparison_completed", 1))
        item["unquantified_finding_count"] = int(
            item.get("unquantified_finding_count", 0)
        )
        item["exposure_state"] = classify_family_exposure(item)
        return item

    def list_families(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM families ORDER BY family_id ASC"
            ).fetchall()
        finally:
            conn.close()
        return [self._row_to_family_dict(r) for r in rows]

    def get_family(self, family_id: str) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM families WHERE family_id = ?", (family_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ValueError(f"Unknown family_id: {family_id}")
        return self._row_to_family_dict(row)

    def list_exceptions(
        self,
        family_id: str | None = None,
        include_resolved_by_override: bool = True,
        include_resolved_by_remediation: bool = True,
    ) -> list[dict]:
        query = "SELECT * FROM exceptions"
        clauses: list[str] = []
        params: list[object] = []
        if family_id is not None:
            clauses.append("family_id = ?")
            params.append(family_id)
        excluded_states: list[str] = []
        if not include_resolved_by_override:
            excluded_states.append("resolved_by_override")
        if not include_resolved_by_remediation:
            excluded_states.append("resolved_by_remediation")
        if excluded_states:
            placeholders = ", ".join("?" for _ in excluded_states)
            clauses.append(f"pipeline_state NOT IN ({placeholders})")
            params.extend(excluded_states)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += """
            ORDER BY
                CASE pipeline_state
                    WHEN 'active' THEN 0
                    WHEN 'resolved_by_remediation' THEN 1
                    ELSE 2
                END,
                CASE disposition
                    WHEN 'pending' THEN 0
                    WHEN 'hold_billing_fix_setup' THEN 1
                    WHEN 'accept_variance_exception' THEN 2
                    ELSE 3
                END,
                CASE category
                    WHEN 'evidence_gate_hold' THEN 0
                    WHEN 'recurring_mismatch' THEN 1
                    WHEN 'one_time_mismatch' THEN 2
                    ELSE 3
                END,
                exception_key ASC
        """
        conn = self._connect()
        try:
            rows = conn.execute(query, tuple(params)).fetchall()
        finally:
            conn.close()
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
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(query, tuple(params)).fetchall()]
        finally:
            conn.close()

    def list_audit_events(
        self, family_id: str | None = None, limit: int = 500
    ) -> list[dict]:
        conn = self._connect()
        try:
            if family_id is not None:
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
                rows = conn.execute(
                    """
                    SELECT * FROM audit_events
                    ORDER BY event_id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def portfolio_summary(self) -> dict:
        families = self.list_families()
        status_counts: dict[str, int] = {
            "blocked_evidence": 0,
            "open_exceptions": 0,
            "held_for_remediation": 0,
            "pending_approval": 0,
            "ready_for_release": 0,
            "released_to_billing": 0,
        }
        exposure_state_counts: dict[str, int] = {
            "confirmed_zero": 0,
            "quantified": 0,
            "partially_quantified": 0,
            "unquantified": 0,
            "comparison_blocked": 0,
        }
        open_exposure: dict[str, Decimal] = {"USD": ZERO, "EUR": ZERO}
        controlled_exposure: dict[str, Decimal] = {"USD": ZERO, "EUR": ZERO}

        for fam in families:
            st = fam["control_status"]
            status_counts[st] = status_counts.get(st, 0) + 1
            exp_state = fam.get("exposure_state") or classify_family_exposure(fam)
            exposure_state_counts[exp_state] = (
                exposure_state_counts.get(exp_state, 0) + 1
            )
            curr = fam["currency"]
            exp = Decimal(fam["charge_exposure"])
            if st in ("open_exceptions", "blocked_evidence", "pending_approval"):
                open_exposure[curr] = open_exposure.get(curr, ZERO) + exp
            else:
                controlled_exposure[curr] = (
                    controlled_exposure.get(curr, ZERO) + exp
                )

        return {
            "total_families": len(families),
            "status_counts": status_counts,
            "exposure_state_counts": exposure_state_counts,
            "open_exposure_by_currency": open_exposure,
            "controlled_exposure_by_currency": controlled_exposure,
            "active_snapshot": self.get_active_snapshot(),
            "approval_threshold": f"{self.approval_threshold:.2f}",
        }
