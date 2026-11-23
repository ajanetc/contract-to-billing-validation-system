import pytest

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