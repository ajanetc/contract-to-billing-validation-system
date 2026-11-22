import pytest

from contract_billing.result_store import (
    load_result,
    make_run_id,
    save_result,
)


def test_same_request_has_same_run_id():
    assert make_run_id("model", "prompt") == make_run_id("model", "prompt")


def test_changed_request_has_different_run_id():
    original = make_run_id("model", "prompt")

    assert original != make_run_id("other-model", "prompt")
    assert original != make_run_id("model", "changed prompt")


def test_saves_and_loads_result(tmp_path):
    path = tmp_path / "results" / "result.json"
    result = {"response": "example", "input_tokens": 123}

    assert load_result(path) is None
    save_result(path, result)
    assert load_result(path) == result


def test_does_not_overwrite_existing_result(tmp_path):
    path = tmp_path / "result.json"
    save_result(path, {"response": "first"})

    with pytest.raises(FileExistsError):
        save_result(path, {"response": "second"})

    assert load_result(path) == {"response": "first"}