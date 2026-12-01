import pytest

from scripts import report_f003_pilot
from scripts.report_f003_pilot import DOCUMENT_IDS, FAMILY_ID, parse_args


def test_no_arguments_selects_original_f003_pilot():
    args = parse_args([])

    assert args.family_id == FAMILY_ID
    assert args.document_ids == list(DOCUMENT_IDS)


def test_explicit_family_and_documents_are_accepted():
    args = parse_args(["F003", "OF-2025-0003", "AMD-0003-01"])

    assert args.family_id == "F003"
    assert args.document_ids == ["OF-2025-0003", "AMD-0003-01"]


def test_explicit_family_requires_document_list():
    with pytest.raises(SystemExit):
        parse_args(["F002"])


def test_duplicate_document_ids_are_rejected():
    with pytest.raises(SystemExit):
        parse_args(["F003", "OF-2025-0003", "OF-2025-0003"])


def test_document_path_is_not_accepted_as_an_id():
    with pytest.raises(SystemExit):
        parse_args(["F003", "../OF-2025-0003"])


def test_pilot_cli_falls_back_to_committed_snapshot_when_results_dir_absent(
    monkeypatch, capsys, tmp_path
):
    missing_dir = str(tmp_path / "missing_results_extractions")
    monkeypatch.setattr(report_f003_pilot, "DEFAULT_RESULTS_DIR", missing_dir)

    report_f003_pilot.main(["--results-dir", missing_dir])
    out = capsys.readouterr().out
    assert "=== F003: saved extraction review ===" in out
    assert "Saved response: data/saved_extractions_prompt_a.json" in out
    assert "Quotes found: 16/16" in out
    assert "Quotes found: 13/13" in out
