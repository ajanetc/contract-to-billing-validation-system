import pytest

from contract_billing.extractor import request_extraction


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return "fake response"


class FakeClient:
    def __init__(self):
        self.messages = FakeMessages()


def test_request_sends_the_prompt_to_the_client():
    client = FakeClient()
    pages = [{"page": 1, "text": "Synthetic contract."}]

    response = request_extraction(client, pages, "A", "test-model")

    assert response == "fake response"
    assert len(client.messages.calls) == 1

    call = client.messages.calls[0]
    assert call["model"] == "test-model"
    assert "Synthetic contract." in call["messages"][0]["content"]


def test_invalid_prompt_version_does_not_send_request():
    client = FakeClient()
    pages = [{"page": 1, "text": "Synthetic contract."}]

    with pytest.raises(ValueError):
        request_extraction(client, pages, "C", "test-model")

    assert client.messages.calls == []