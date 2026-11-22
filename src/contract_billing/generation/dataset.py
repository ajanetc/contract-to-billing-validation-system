"""Write the full synthetic dataset: PDFs, answer key, expected terms/schedule, billing setup."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pymupdf

from ..billing.schedule import build_schedule
from .billing_setup import build_billing_setup
from .families import generate_families
from .render import render_document

GENERATOR_VERSION = "1.0"


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise ValueError(f"no rows for {path.name}")
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _dump(model) -> dict:
    return {k: ("" if v is None else v) for k, v in model.model_dump(mode="json").items()}


def build_dataset(out_dir: Path, seed: int = 20261121, n_families: int = 48) -> dict:
    out_dir = Path(out_dir)
    pdf_dir = out_dir / "documents"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    for old in pdf_dir.glob("*.pdf"):
        old.unlink()

    families = generate_families(seed=seed, n_families=n_families)
    docs_out, index_rows = [], []
    for fam in families:
        for g in fam.documents:
            path = pdf_dir / f"{g.doc_id}.pdf"
            spans = render_document(g, path)
            with pymupdf.open(path) as pdf:
                pages = [norm(p.get_text()) for p in pdf]
            evidence = []
            for sp in spans:
                page = next((p for p in sp.pages if norm(sp.text) in pages[p - 1]), None)
                if page is None:
                    raise RuntimeError(f"{g.doc_id}: evidence for {sp.field} not found in PDF: {sp.text!r}")
                evidence.append({"field": sp.field, "text": sp.text, "page": page})
            evidence.sort(key=lambda e: e["field"])
            docs_out.append({
                "doc_id": g.doc_id, "family_id": g.family_id, "file": f"documents/{g.doc_id}.pdf",
                "layout": g.layout, "date_style": g.date_style, "pages": len(pages),
                "hard_cases": g.hard_cases,
                "conflict": None if not g.conflict else {"sku": g.conflict[0], "stale_quantity_in_summary": g.conflict[1]},
                "fields": g.contract.model_dump(mode="json"),
                "evidence": evidence,
            })
            c = g.contract
            index_rows.append({"doc_id": g.doc_id, "family_id": g.family_id, "document_type": c.document_type.value,
                               "language": c.language.value, "layout": g.layout, "pages": len(pages),
                               "file": f"documents/{g.doc_id}.pdf", "hard_cases": ";".join(g.hard_cases)})

    terms = [t for f in families for t in f.terms]
    schedule = [line for f in families for line in build_schedule(f.windows, f.terms, f.one_time)]
    setup, items, errors = build_billing_setup(families, seed)

    answer_key = {
        "meta": {"generator_version": GENERATOR_VERSION, "seed": seed, "n_families": n_families,
                 "n_documents": len(docs_out),
                 "note": "Fully synthetic. Fictional vendor (Ledgerline Software) and customers."},
        "families": [{"family_id": f.family_id, "customer_name": f.customer_name, "language": f.language.value,
                      "currency": f.currency, "terminated": f.terminated,
                      "documents": [d.doc_id for d in f.documents]} for f in families],
        "documents": docs_out,
    }
    (out_dir / "answer_key.json").write_text(json.dumps(answer_key, indent=2, ensure_ascii=False), encoding="utf-8")
    _write_csv(out_dir / "documents_index.csv", index_rows)
    _write_csv(out_dir / "expected_terms.csv", [_dump(t) for t in terms])
    _write_csv(out_dir / "expected_schedule.csv", [_dump(s) for s in schedule])
    _write_csv(out_dir / "billing_setup.csv", [_dump(r) for r in setup])
    _write_csv(out_dir / "billing_one_time_items.csv", [_dump(i) for i in items])
    _write_csv(out_dir / "planted_errors.csv", [_dump(e) for e in errors])
    return {"documents": len(docs_out), "families": len(families), "terms": len(terms),
            "schedule_lines": len(schedule), "setup_rows": len(setup), "one_time_items": len(items),
            "planted_errors": len(errors)}
