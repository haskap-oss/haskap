# tests/ui/test_model_names.py
# Purpose: Checks a model's id made a name where nothing better names it (harness.ui.model_picker.pretty): a
#   version written with a dash has its dot, and dates, sizes and single numbers stay as they are.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.ui import model_picker


@pytest.mark.parametrize("mid, name", [
    ("anthropic/claude-haiku-5-5", "Claude Haiku 5.5"), ("anthropic/claude-opus-5.5", "Claude Opus 5.5"),
    ("claude-3-5-sonnet-20241022", "Claude 3.5 Sonnet 20241022"), ("gemini-2-0-flash:batch", "Gemini 2.0 Flash (batch)"),
    ("openai/gpt-6-luna", "GPT 6 Luna"), ("gpt-6.1-mini", "GPT 6.1 Mini"), ("gpt-4-0613", "GPT 4 0613"),
    ("gpt-4o-2024-12-17", "GPT 4o 2024 12 17"), ("qwen-3-32b", "Qwen 3 32b")])
def test_a_models_id_as_a_name(mid, name):
    assert model_picker.pretty(mid) == name
