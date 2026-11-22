import pytest

from contract_billing.prompts import PROMPT_REVISION, build_prompt


PAGES = [{"page": 1, "text": "Synthetic contract text."}]


def test_prompt_includes_page_number_and_text():
    prompt = build_prompt(PAGES, "A")

    assert "--- Page 1 ---" in prompt
    assert "Synthetic contract text." in prompt


def test_both_prompts_include_the_output_schema():
    for version in ("A", "B"):
        assert "OUTPUT SCHEMA:" in build_prompt(PAGES, version)


def test_prompt_b_has_additional_guidance():
    assert "Spanish date and number formats" in build_prompt(PAGES, "B")
    assert "Spanish date and number formats" not in build_prompt(PAGES, "A")


def test_invalid_prompt_version_is_rejected():
    with pytest.raises(ValueError, match="Prompt version must be A or B"):
        build_prompt(PAGES, "C")


def test_both_prompts_include_discount_guidance():
    for version in ("A", "B"):
        prompt = build_prompt(PAGES, version)
        assert "If a discount is not mentioned" in prompt
        assert "do not assume it is zero" in prompt


def test_prompt_includes_revision():
    assert PROMPT_REVISION in build_prompt(PAGES, "A")