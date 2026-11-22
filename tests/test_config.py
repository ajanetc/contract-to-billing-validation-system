import pytest

from contract_billing.config import load_api_key


def test_loads_key_from_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_API_KEY=fake-test-key\n")

    assert load_api_key(env_file) == "fake-test-key"


def test_missing_env_file(tmp_path):
    env_file = tmp_path / ".env"

    with pytest.raises(FileNotFoundError):
        load_api_key(env_file)


def test_missing_key(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ANOTHER_SETTING=value\n")

    with pytest.raises(ValueError, match="missing or empty"):
        load_api_key(env_file)