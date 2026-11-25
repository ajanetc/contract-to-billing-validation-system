import pytest

from contract_billing.runner import run_extraction


class FakeResponse:
    def model_dump(self, mode):
        assert mode == "json"
        return {
            "content": [{"type": "text", "text": "example response"}],
            "usage": {"input_tokens": 100, "output_tokens": 50},
        }


class FakeMessages:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    def create(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("Simulated request failure")
        return FakeResponse()


class FakeClient:
    def __init__(self, fail=False):
        self.messages = FakeMessages(fail=fail)


PAGES = [{"page": 1, "text": "Synthetic contract."}]


def test_saves_response_and_usage(tmp_path):
    client = FakeClient()

    result, was_cached = run_extraction(
        client, PAGES, "DOC-1", "A", "test-model", tmp_path
    )

    assert not was_cached
    assert result["response"]["usage"]["input_tokens"] == 100
    assert isinstance(result["elapsed_seconds"], float)
    assert result["elapsed_seconds"] >= 0.0
    assert client.messages.calls == 1
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert not list(tmp_path.glob("*.pending"))


def test_reuses_saved_result_without_another_request(tmp_path):
    client = FakeClient()

    first, first_cached = run_extraction(
        client, PAGES, "DOC-1", "A", "test-model", tmp_path
    )
    second, second_cached = run_extraction(
        client, PAGES, "DOC-1", "A", "test-model", tmp_path
    )

    assert first == second
    assert not first_cached
    assert second_cached
    assert client.messages.calls == 1


def test_uncertain_request_is_not_automatically_repeated(tmp_path):
    client = FakeClient(fail=True)

    with pytest.raises(RuntimeError, match="Simulated request failure"):
        run_extraction(client, PAGES, "DOC-1", "A", "test-model", tmp_path)

    assert len(list(tmp_path.glob("*.pending"))) == 1

    with pytest.raises(RuntimeError, match="pending or had an uncertain outcome"):
        run_extraction(client, PAGES, "DOC-1", "A", "test-model", tmp_path)

    assert client.messages.calls == 1