import importlib.util
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "run_extraction.py"
PDF_PATH = PROJECT_ROOT / "data" / "documents" / "OF-2025-0001.pdf"


def load_script():
    spec = importlib.util.spec_from_file_location(
        "run_extraction_script", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dry_run_does_not_load_key_or_create_client(monkeypatch, capsys):
    script = load_script()

    def unexpected_call(*args, **kwargs):
        raise AssertionError("Dry run should not use the key or API client")

    monkeypatch.setattr(script, "load_api_key", unexpected_call)
    monkeypatch.setattr(script, "Anthropic", unexpected_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_extraction.py",
            str(PDF_PATH),
            "--version",
            "A",
            "--model",
            "test-model",
        ],
    )

    script.main()

    assert "DRY RUN: No API request was sent." in capsys.readouterr().out


def test_execute_uses_fake_client_and_disables_retries(monkeypatch, capsys):
    script = load_script()
    calls = {}

    def fake_client(*, api_key, max_retries):
        calls["api_key"] = api_key
        calls["max_retries"] = max_retries
        return "fake client"

    def fake_run_extraction(**kwargs):
        calls["runner_arguments"] = kwargs
        return {"response": {"usage": {}}}, False

    monkeypatch.setattr(script, "load_api_key", lambda: "fake-test-key")
    monkeypatch.setattr(script, "Anthropic", fake_client)
    monkeypatch.setattr(script, "run_extraction", fake_run_extraction)
    monkeypatch.setattr(
        script,
        "review_saved_extraction",
        lambda result, pages: {
            "validation_passed": True,
            "evidence_checks": [],
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_extraction.py",
            str(PDF_PATH),
            "--version",
            "A",
            "--model",
            "test-model",
            "--execute",
        ],
    )

    script.main()

    assert calls["api_key"] == "fake-test-key"
    assert calls["max_retries"] == 0
    assert calls["runner_arguments"]["client"] == "fake client"
    assert calls["runner_arguments"]["document_id"] == "OF-2025-0001"