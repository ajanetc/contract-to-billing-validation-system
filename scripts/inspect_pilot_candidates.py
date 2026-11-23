"""Read-only inspection of candidate families for a second pilot.

Reads only:
- data/documents_index.csv
- data/billing_setup.csv
- results/extractions/*.json

It does not call any API, write files, or read benchmark files
(answer key, expected terms, expected schedule, planted errors).

Usage:
    python scripts/inspect_pilot_candidates.py            # compact list
    python scripts/inspect_pilot_candidates.py F005 F012  # details
"""

import argparse
import csv
import dataclasses
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_f003_pilot as report  # noqa: E402

INDEX_PATH = Path("data/documents_index.csv")
SETUP_PATH = Path("data/billing_setup.csv")
EXTRACTIONS_DIR = Path("results/extractions")
CANDIDATE_TYPES = {"renewal", "termination"}
DATE_WORDS = ("date", "start", "end", "effective", "term")


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def saved_response_settings():
    """Map each document ID to the settings of its saved responses."""
    settings = defaultdict(list)
    for path in sorted(EXTRACTIONS_DIR.glob("*.json")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            print(f"Unreadable saved response: {path.name} ({error})")
            continue
        settings[result.get("document_id")].append(
            (
                result.get("model"),
                result.get("prompt_revision"),
                result.get("prompt_version"),
            )
        )
    return settings


def to_plain(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    return obj


def short(value, limit=120):
    if isinstance(value, dict) and "value" in value:
        text = repr(value["value"])
        page = value.get("page")
        if page is not None:
            text = f"{text} (page {page})"
    else:
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def summarize_extraction(extracted):
    data = to_plain(extracted)
    if not isinstance(data, dict):
        print("      (could not list extracted fields)")
        return

    unknown = []
    for name, value in data.items():
        if isinstance(value, list):
            print(f"      {name}: {len(value)} item(s)")
            continue
        inner = value.get("value") if isinstance(value, dict) else value
        if inner is None:
            unknown.append(name)
        elif any(word in name.lower() for word in DATE_WORDS):
            print(f"      {name}: {short(value)}")

    print(f"      Unknown/empty top-level fields: {', '.join(unknown) or 'none'}")


def check_document(doc_id, family_id):
    """Return (load_status, convert_status, extracted_or_None)."""
    try:
        _path, extracted = report.load_saved_extraction(doc_id)
    except Exception as error:  # report every failure; do not stop
        return f"failed: {error}", "not run", None

    try:
        report.reconstruction_record(doc_id, extracted, family_id)
    except Exception as error:
        return "passed", f"failed: {error}", extracted

    return "passed", "passed", extracted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family_ids", nargs="*", help="Families to show in detail")
    args = parser.parse_args()

    families = defaultdict(list)
    for row in read_csv(INDEX_PATH):
        families[row["family_id"]].append(row)

    candidates = sorted(
        family_id
        for family_id, rows in families.items()
        if any(row["document_type"] in CANDIDATE_TYPES for row in rows)
    )
    selected = args.family_ids or candidates
    details = bool(args.family_ids)

    setup_rows = read_csv(SETUP_PATH)
    setup_has_family = bool(setup_rows) and "family_id" in setup_rows[0]
    settings = saved_response_settings()
    report_settings = (report.MODEL, report.REVISION, report.VERSION)

    print("Report settings: model={}, revision={}, version={}".format(*report_settings))
    print(f"Candidate families with a renewal or termination: {len(candidates)}")
    print("Document order below is the index row order.\n")

    summary = []
    for family_id in selected:
        rows = families.get(family_id)
        if not rows:
            print(f"=== {family_id}: not in the index ===\n")
            continue

        types = " -> ".join(row["document_type"] for row in rows)
        print(f"=== {family_id}: {types} ===")
        if setup_has_family:
            count = sum(1 for row in setup_rows if row["family_id"] == family_id)
            print(f"  Billing setup rows: {count}")

        family_ok = True
        for row in rows:
            doc_id = row["doc_id"]
            available = settings.get(doc_id, [])
            matching = available.count(report_settings)
            load_status, convert_status, extracted = check_document(doc_id, family_id)
            if convert_status != "passed":
                family_ok = False

            print(
                f"  {doc_id} | {row['document_type']} | {row['language']} | "
                f"saved={matching} | load={load_status} | convert={convert_status}"
            )
            if details:
                print(f"    Hard cases: {row['hard_cases'] or 'none'}")
                others = sorted({s for s in available if s != report_settings}, key=str)
                print(f"    Saved responses with other settings: {others or 'none'}")
                if extracted is not None:
                    summarize_extraction(extracted)

        summary.append((family_id, len(rows), family_ok))
        print()

    print("=== Summary ===")
    for family_id, count, ok in summary:
        status = "all documents load and convert" if ok else "NOT ready"
        print(f"{family_id}: {count} document(s) - {status}")


if __name__ == "__main__":
    main()