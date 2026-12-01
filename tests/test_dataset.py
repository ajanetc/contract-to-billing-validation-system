"""Checks on the generated dataset: determinism, coverage, evidence, and answer-key consistency."""
import csv
import functools
import hashlib
import json
import tempfile
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf

from contract_billing.dates import add_months
from contract_billing.generation.dataset import build_dataset, norm
from contract_billing.schemas import ContractDocument

SEED = 20261121


@functools.lru_cache(maxsize=None)
def dataset(seed: int = SEED) -> Path:
    out = Path(tempfile.mkdtemp(prefix=f"cb_{seed}_"))
    build_dataset(out, seed=seed)
    return out


def key():
    return json.loads((dataset() / "answer_key.json").read_text(encoding="utf-8"))


def rows(name):
    with (dataset() / name).open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(folder).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def test_generation_is_deterministic():
    other = Path(tempfile.mkdtemp(prefix="cb_again_"))
    build_dataset(other, seed=SEED)
    assert _digest(other) == _digest(dataset())


def test_size_language_mix_and_coverage():
    docs = key()["documents"]
    assert 110 <= len(docs) <= 135
    es = sum(d["fields"]["language"] == "es" for d in docs) / len(docs)
    assert 0.15 <= es <= 0.20
    assert {d["layout"] for d in docs} == {"table", "narrative", "fine_print", "multi_page"}
    assert {d["fields"]["document_type"] for d in docs} == {"order_form", "amendment", "renewal", "termination"}
    hard = Counter(h for d in docs for h in d["hard_cases"])
    for case in ["european_number_format", "numeric_or_alternate_date_format", "relative_service_start",
                 "multiple_products", "discount_in_words", "amendment_states_old_and_new_values",
                 "notice_date_vs_termination_date", "one_time_next_to_recurring", "conflicting_summary_value",
                 "terms_in_fine_print", "pricing_on_page_2"]:
        assert hard[case] >= 5, (case, hard[case])


def test_every_document_validates_and_pdf_exists():
    for d in key()["documents"]:
        ContractDocument.model_validate(d["fields"])
        assert (dataset() / d["file"]).exists()


def _required_fields(f: dict) -> set[str]:
    req = {"document_type", "customer_name", "document_number", "effective_date", "currency"}
    for name in ("references_document", "service_start_date", "term_end_date", "billing_frequency", "termination_date"):
        if f[name]:
            req.add(name)
    for i, li in enumerate(f["line_items"]):
        req |= {f"line_items[{i}].{x}" for x in ("sku", "description", "quantity", "unit_price")}
        if Decimal(li["discount_percent"]):
            req.add(f"line_items[{i}].discount_percent")
        if li["discount_months"]:
            req.add(f"line_items[{i}].discount_months")
    for j, _ in enumerate(f["one_time_charges"]):
        req |= {f"one_time_charges[{j}].amount", f"one_time_charges[{j}].description"}
    return req


def test_every_billing_field_has_evidence_on_its_page():
    for d in key()["documents"]:
        assert _required_fields(d["fields"]) <= {e["field"] for e in d["evidence"]}, d["doc_id"]
        with pymupdf.open(dataset() / d["file"]) as pdf:
            pages = [norm(p.get_text()) for p in pdf]
        for e in d["evidence"]:
            assert norm(e["text"]) in pages[e["page"] - 1], (d["doc_id"], e)


def test_pricing_on_page_2_for_multi_page():
    for d in key()["documents"]:
        if d["layout"] == "multi_page" and d["fields"]["line_items"]:
            pages = {e["page"] for e in d["evidence"] if e["field"].endswith(".unit_price")}
            assert pages == {2}, d["doc_id"]


def test_conflict_summary_quantity_is_not_the_answer():
    for d in key()["documents"]:
        if d["conflict"]:
            sku, stale = d["conflict"]["sku"], d["conflict"]["stale_quantity_in_summary"]
            i = next(i for i, li in enumerate(d["fields"]["line_items"]) if li["sku"] == sku)
            true_q = d["fields"]["line_items"][i]["quantity"]
            assert stale != true_q
            ev = [e for e in d["evidence"] if e["field"] == f"line_items[{i}].quantity"]
            assert ev and all(e["text"] == str(true_q) for e in ev)


def test_documents_reference_the_family_order_form():
    by_family = defaultdict(list)
    for d in key()["documents"]:
        by_family[d["family_id"]].append(d["fields"])
    for fam, docs in by_family.items():
        orders = [f for f in docs if f["document_type"] == "order_form"]
        assert len(orders) == 1, fam
        for f in docs:
            if f["document_type"] != "order_form":
                assert f["references_document"] == orders[0]["document_number"]
                assert f["customer_name"] == orders[0]["customer_name"]


def test_term_segments_do_not_overlap():
    segs = defaultdict(list)
    for t in rows("expected_terms.csv"):
        segs[(t["family_id"], t["sku"])].append((date.fromisoformat(t["start_date"]), date.fromisoformat(t["end_date"])))
    for k, v in segs.items():
        v.sort()
        for (s1, e1), (s2, _) in zip(v, v[1:]):
            assert e1 < s2, k
        assert all(s <= e for s, e in v), k


def test_full_unsplit_undiscounted_cycle_equals_months_times_quantity_times_price():
    terms = defaultdict(list)
    for t in rows("expected_terms.csv"):
        terms[(t["family_id"], t["sku"])].append(t)
    freq_months = {"monthly": 1, "quarterly": 3, "annual": 12}
    checked = 0
    mid_month_checked = 0
    for line in rows("expected_schedule.csv"):
        if line["charge_type"] != "recurring":
            continue
        ps, pe = date.fromisoformat(line["period_start"]), date.fromisoformat(line["period_end"])
        covering = [t for t in terms[(line["family_id"], line["sku"])]
                    if date.fromisoformat(t["start_date"]) <= ps and date.fromisoformat(t["end_date"]) >= pe]
        if len(covering) != 1:
            continue
        t = covering[0]
        months = freq_months[t["billing_frequency"]]
        if add_months(ps, months).toordinal() - 1 != pe.toordinal():
            continue
        if Decimal(t["discount_percent"]) and t["discount_end_date"] and date.fromisoformat(t["discount_end_date"]) >= ps:
            continue
        assert Decimal(line["amount"]) == months * int(t["quantity"]) * Decimal(t["unit_price"]), line
        checked += 1
        if ps.day != 1:
            mid_month_checked += 1
    assert checked > 200
    assert mid_month_checked > 50


def test_planted_errors_match_billing_setup_and_clean_rows_match_truth():
    terms, setup = rows("expected_terms.csv"), rows("billing_setup.csv")
    errors = rows("planted_errors.csv")
    assert len(terms) == len(setup)
    row_errors = {e["target_id"]: e for e in errors if e["target_id"].startswith("S")}
    assert 0.12 <= len(row_errors) / len(setup) <= 0.18
    assert len({e["error_type"] for e in errors}) >= 9
    fields = ["quantity", "unit_price", "discount_percent", "discount_end_date", "start_date", "end_date",
              "billing_frequency"]
    for t, s in zip(terms, setup):
        assert (t["family_id"], t["sku"]) == (s["family_id"], s["sku"])
        e = row_errors.get(s["setup_id"])
        for f in fields:
            if e and f == e["field"]:
                assert e["expected"] == t[f] and e["configured"] == s[f] and t[f] != s[f]
            elif e and e["error_type"] == "discount_missing" and f == "discount_end_date":
                assert s[f] == ""  # dropping the discount also drops its end date
            else:
                assert s[f] == t[f], (s["setup_id"], f)


def test_dropped_credits_are_missing_from_one_time_items():
    items = {i["item_id"] for i in rows("billing_one_time_items.csv")}
    dropped = [e for e in rows("planted_errors.csv") if e["error_type"] == "credit_not_applied"]
    assert dropped and all(e["target_id"] not in items and Decimal(e["expected"]) < 0 for e in dropped)
