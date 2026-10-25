# tests/review_gate/test_observability.py
# Purpose: Checks the trace log (harness.record.observability): its hash chain detects
#   edited and deleted spans, payloads are stored in full, spans map to OpenTelemetry
#   GenAI attribute names, the tracer nests and records failing spans, and tracing
#   refuses configurations that would export payloads off this machine.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.record.observability import (
    Span,
    TraceLog,
    Tracer,
    assert_no_phone_home,
    suppress_sdk_telemetry,
)


# Returns a build/builder Span for `log`'s run with `kw` overriding the base fields.
def _span(log, **kw):
    base = {"run_id": log.run_id, "span_id": "a" * 16, "stage": "build",
            "role": "builder", "builder_id": "builder-a"}
    return Span(**{**base, **kw})


# Checks that the chain of five appended spans verifies.
def test_chain_is_intact_for_an_untouched_log(tmp_path):
    log = TraceLog(tmp_path, "run-1")
    for i in range(5):
        log.append(_span(log, span_id=f"{i:016d}", prompt=f"p{i}", response=f"r{i}"))
    ok, detail = log.verify_chain()
    assert ok, detail


# Checks that changing one span's response in the file breaks the chain.
def test_editing_a_span_breaks_the_chain(tmp_path):
    log = TraceLog(tmp_path, "run-2")
    for i in range(3):
        log.append(_span(log, span_id=f"{i:016d}", response=f"verdict {i}"))

    records = [json.loads(line) for line in log.path.read_text().splitlines()]
    records[1]["response"] = "verdict tampered"
    log.path.write_text("\n".join(json.dumps(r) for r in records) + "\n")

    ok, detail = log.verify_chain()
    assert not ok
    assert "modified" in detail or "chain" in detail


# Checks that deleting one line from the file breaks the chain.
def test_deleting_a_span_breaks_the_chain(tmp_path):
    log = TraceLog(tmp_path, "run-3")
    for i in range(4):
        log.append(_span(log, span_id=f"{i:016d}"))

    lines = log.path.read_text().splitlines()
    del lines[1]
    log.path.write_text("\n".join(lines) + "\n")

    ok, _ = log.verify_chain()
    assert not ok


# Checks that a 20,000-character prompt and its response are stored untruncated.
def test_prompts_and_responses_are_stored_in_full(tmp_path):
    log = TraceLog(tmp_path, "run-4")
    big_prompt = "REVIEW THIS DIFF\n" + ("x" * 20_000)
    log.append(_span(log, prompt=big_prompt, response="block: null deref"))
    record = log.read()[0]
    assert record["prompt"] == big_prompt, "prompt was truncated"
    assert record["response"] == "block: null deref"


# Checks the gen_ai.* attribute names and values for a model call span.
def test_otel_genai_attribute_names(tmp_path):
    log = TraceLog(tmp_path, "run-5")
    span = _span(
        log, model="deepinfra/deepseek-ai/DeepSeek-V3.1", provider="deepinfra",
        tokens_in=1200, tokens_out=340, prompt="p", response="r",
    )
    attrs = span.otel_attributes()
    assert attrs["gen_ai.provider.name"] == "deepinfra"
    assert attrs["gen_ai.request.model"] == "deepinfra/deepseek-ai/DeepSeek-V3.1"
    assert attrs["gen_ai.usage.input_tokens"] == 1200
    assert attrs["gen_ai.usage.output_tokens"] == 340
    assert attrs["gen_ai.operation.name"] == "chat"


# Checks that a tool span uses the execute_tool operation and names its tool.
def test_tool_spans_use_execute_tool_operation(tmp_path):
    log = TraceLog(tmp_path, "run-6")
    span = _span(log, tool_name="terminal", tool_input={"command": "pytest"})
    attrs = span.otel_attributes()
    assert attrs["gen_ai.operation.name"] == "execute_tool"
    assert attrs["gen_ai.tool.name"] == "terminal"


# Checks that a span opened inside another records the outer span as its parent.
def test_tracer_nests_spans_by_parentage(tmp_path):
    tracer = Tracer(TraceLog(tmp_path, "run-7"))
    # Nesting is the property under test; do not collapse these.
    with tracer.span(stage="build", role="builder", builder_id="builder-a"):  # noqa: SIM117
        with tracer.span(stage="review", role="security_reviewer"):
            pass
    records = tracer.log.read()
    outer = next(r for r in records if r["stage"] == "build")
    inner = next(r for r in records if r["stage"] == "review")
    assert inner["parent_span_id"] == outer["span_id"]
    assert outer["parent_span_id"] is None


# Checks that a span whose block raises is written with outcome error and the message.
def test_a_raising_stage_is_still_recorded(tmp_path):
    tracer = Tracer(TraceLog(tmp_path, "run-8"))
    with pytest.raises(RuntimeError):  # noqa: SIM117
        with tracer.span(stage="review", role="security_reviewer"):
            raise RuntimeError("model API outage")
    record = tracer.log.read()[0]
    assert record["outcome"] == "error"
    assert "model API outage" in record["error"]


# Checks that assert_no_phone_home raises when an OTLP endpoint or Laminar key is set.
def test_tracer_refuses_to_start_when_export_env_is_set():
    for key in ("OTEL_EXPORTER_OTLP_ENDPOINT", "LMNR_PROJECT_API_KEY"):
        with pytest.raises(RuntimeError, match="self-hosted|refusing"):
            assert_no_phone_home({key: "https://cloud.example.com"})


# Checks that assert_no_phone_home accepts an environment with no export settings.
def test_no_phone_home_passes_on_a_clean_env():
    assert_no_phone_home({"PATH": "/usr/bin"})


# Checks that suppress_sdk_telemetry sets DO_NOT_TRACK=1 and denies OpenHands telemetry
# consent.
def test_sdk_telemetry_is_explicitly_denied():
    env: dict[str, str] = {}
    suppress_sdk_telemetry(env)
    assert env["DO_NOT_TRACK"] == "1"
    assert env["OH_TELEMETRY_CONSENT"] == "denied"


# Checks that every stage with a budget ceiling in config/pipeline.yaml is a Stage value
# Span accepts. Span would otherwise reject the stage at trace time, after the model
# call was paid for; the two lists live in different files.
def test_every_configured_stage_can_be_traced():
    from pathlib import Path
    from typing import get_args

    from harness.config import load_config
    from harness.record.observability import Stage

    config = load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
    untraceable = set(config.budget.stage_usd) - set(get_args(Stage))
    assert not untraceable, (
        f"stages have a configured ceiling but Span would reject them: "
        f"{sorted(untraceable)}"
    )


# Checks, from the AST of every harness module, that each string passed as `outcome=`
# to Span, span, tool_span or update is a declared Outcome value. Span.outcome is a
# Literal, so an unlisted value would raise in the span writer when it first occurs.
def test_every_outcome_the_code_sets_is_a_declared_outcome():
    import ast
    import typing
    from pathlib import Path

    from harness.record.observability import Outcome

    declared = set(typing.get_args(Outcome))
    root = Path(__file__).resolve().parents[2] / "harness"
    # Only calls whose `outcome=` reaches `Span`. `efficacy.py` has an
    # `outcome=` of its own on a different dataclass, and counting it would
    # make this fail on values that never touch the Literal.
    span_calls = {"Span", "span", "tool_span", "update"}
    used: dict[str, str] = {}
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "id", None) or getattr(func, "attr", None)
            if name not in span_calls:
                continue
            for kw in node.keywords:
                if kw.arg != "outcome":
                    continue
                for const in ast.walk(kw.value):
                    if isinstance(const, ast.Constant) and isinstance(const.value, str):
                        used[const.value] = f"{path.name}:{const.lineno}"
    missing = {v: where for v, where in used.items() if v not in declared}
    assert not missing, (
        f"these outcomes are set in code but absent from the Literal, so the "
        f"span writer raises when they occur: {missing}"
    )


# Checks that the exported span name uses the role's value ("review.security_reviewer"),
# not the enum's class name.
def test_an_exported_span_is_named_by_stage_and_role_value(tmp_path):
    span = _span(TraceLog(tmp_path, "run-n"), stage="review", role="security_reviewer")
    assert span.otel_name() == "review.security_reviewer"
