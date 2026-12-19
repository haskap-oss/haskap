# tests/extract/test_agentspec.py
# Purpose: The extracted spec of mini-swe-agent: the stored document is exactly what its
#   builder makes from the pinned source today (no drift), it is a valid extraction document
#   (references, edges for every branch, reachability, rules over declared state, branch
#   points, provenance with licence and notice), and it holds what the code says (the bash
#   tool's schema, the templates, the limits). Also that the checker catches each kind of
#   broken document, the condition language, and the code-fact readers.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import importlib.util

import pytest

from harness.entries import registry
from harness.extract import agentspec, expr, pycode
from harness.extract.clone import load_config


@pytest.fixture(scope="module")
def built():
    cfg = load_config("mini-swe-agent")
    s = importlib.util.spec_from_file_location("mswea_build_t", cfg.builder)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return cfg, m.build(cfg.entry)


def test_the_stored_spec_is_what_the_builder_makes_today(built):
    cfg, doc = built
    assert cfg.spec.read_text(encoding="utf-8") == agentspec.dumps(doc), (
        "run: .venv/bin/python scripts/extract_entry.py mini-swe-agent spec")
    assert agentspec.validate(doc) == []
    assert agentspec.load(cfg.spec) == doc


def test_it_holds_what_the_code_and_declaration_say(built):
    cfg, doc = built
    comps = doc["$referenced_components"]
    root = cfg.entry.source_dir / "src" / "minisweagent"
    assert comps["bash"]["metadata"]["haskap"]["wire_schema"] == pycode.module_constant(
        root / "models" / "utils" / "actions_toolcall.py", "BASH_TOOL")
    assert comps["bash"]["component_type"] == "ServerTool"
    assert [p["title"] for p in comps["bash"]["inputs"]] == ["command"]
    meta = doc["metadata"]["haskap"]
    assert set(meta["templates"]) == {"system_template", "instance_template",
                                      "observation_template", "format_error_template"}
    assert comps["mini-swe-agent.agent"]["system_prompt"] == meta["templates"]["system_template"]
    s = meta["settings"]
    assert (s["step_limit"]["default"], s["cost_limit"]["default"], s["timeout"]["default"],
            s["max_consecutive_format_errors"]["default"],
            s["wall_time_limit_seconds"]["default"]) == (0, 0, 30, 3, 0)
    assert comps["run"]["metadata"]["haskap"]["marker"] == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
    assert [p["title"] for p in doc["inputs"]] == ["task"]
    assert [p["title"] for p in doc["outputs"]] == ["exit_status", "submission", "trajectory",
                                                    "change"]
    prov = meta["provenance"]
    m = registry.entries()["mini-swe-agent"].manifest
    assert (prov["repo"], prov["commit"], prov["licence"], prov["modified"]) == (
        m.upstream.repo, m.upstream.commit, "MIT", False)
    assert prov["notice"].startswith("MIT License\n\nCopyright (c) 2025 Kilian A. Lieret")
    assert comps["mini-swe-agent.agent"]["metadata"]["haskap"]["provenance"] == prov
    # Every arm declared unreachable says why; every branch point is observed somehow.
    for bp in meta["branch_points"]:
        assert bp["observe"].get("site") or bp["observe"].get("classify"), bp["id"]
    ends = sorted(comps[n["$component_ref"]]["branch_name"] for n in doc["nodes"]
                  if comps[n["$component_ref"]]["component_type"] == "EndNode")
    assert ends == ["LimitsExceeded", "RepeatedFormatError", "Submitted", "TimeExceeded",
                    "{error_type}"]
    loops = [e["id"] for e in doc["control_flow_connections"]
             if (e["metadata"].get("haskap") or {}).get("loop")]
    assert loops == ["format_errors--default->guard", "submitted--default->guard"]


def _broken(doc, change):
    bad = copy.deepcopy(doc)
    change(bad)
    return agentspec.validate(bad)


def test_the_checker_catches_each_kind_of_broken_document(built):
    _, doc = built
    comps = "$referenced_components"

    def drop_edge(d):
        d["control_flow_connections"] = [e for e in d["control_flow_connections"]
                                         if e["id"] != "guard--wall_time->end_time"]

    def bad_ref(d):
        d[comps]["llm"]["llm_config"] = agentspec.ref("nowhere")

    def bad_rule(d):
        d[comps]["guard"]["metadata"]["haskap"]["rules"][0]["when"] = "0 < steps_left"

    def bad_syntax(d):
        d[comps]["guard"]["metadata"]["haskap"]["rules"][0]["when"] = "__import__('os')"

    def no_notice(d):
        d["metadata"]["haskap"]["provenance"]["notice"] = ""

    def why_missing(d):
        d["metadata"]["haskap"]["branch_points"][1]["arms"][-1].pop("why")

    def wrong_branch(d):
        d["control_flow_connections"][0]["from_branch"] = "sideways"

    def orphan(d):
        d["nodes"].append(agentspec.ref("orphan"))
        d[comps]["orphan"] = agentspec.node("EndNode", "orphan")

    assert any("wall_time has 0 edges" in p for p in _broken(doc, drop_edge))
    assert any("unresolved reference 'nowhere'" in p for p in _broken(doc, bad_ref))
    assert any("undeclared ['steps_left']" in p for p in _broken(doc, bad_rule))
    assert any("only len() may be called" in p for p in _broken(doc, bad_syntax))
    assert any("provenance lacks notice" in p for p in _broken(doc, no_notice))
    assert any("unreachable without why" in p for p in _broken(doc, why_missing))
    assert any("has no branch 'sideways'" in p for p in _broken(doc, wrong_branch))
    assert any("orphan: not reachable" in p for p in _broken(doc, orphan))


def test_the_condition_language():
    env = {"step_limit": 2, "n_calls": 2, "cost": 0.5, "cost_limit": 0, "xs": [1, 2]}
    assert expr.evaluate("0 < step_limit <= n_calls", env) is True
    assert expr.evaluate("0 < cost_limit <= cost", env) is False
    assert expr.evaluate("not (len(xs) > 2) and n_calls * 2 == 4", env) is True
    assert expr.evaluate("'a' if xs[0] == 1 else 'b'", env) == "a"
    assert expr.names("0 < step_limit <= n_calls or len(xs)") == {"step_limit", "n_calls", "xs"}
    for bad in ("open('x')", "x.__class__", "lambda: 1", "[i for i in xs]", "a ="):
        with pytest.raises(expr.ExprError):
            expr.evaluate(bad, env)
    with pytest.raises(expr.ExprError, match="unknown name"):
        expr.evaluate("missing > 1", env)


def test_code_facts(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('import os\nTOOL = {"name": "bash", "n": [1, 2]}\nX = os.getcwd()\n'
                 "class C:\n    a: int = 3\n    b: str = os.getenv('B', 'x')\n    c: int\n"
                 "    def f(self):\n        raise ValueError(f'bad {self.a} value')\n", encoding="utf-8")
    assert pycode.module_constant(f, "TOOL") == {"name": "bash", "n": [1, 2]}
    with pytest.raises(pycode.CodeFactError, match="not a literal"):
        pycode.module_constant(f, "X")
    with pytest.raises(pycode.CodeFactError, match="no module-level"):
        pycode.module_constant(f, "Y")
    assert pycode.class_field_defaults(f, "C") == {"a": 3, "b": {"expr": "os.getenv('B', 'x')"}}
    assert "bad " in pycode.string_literals(f, "C.f")
    assert pycode.where(f, "C.f", tmp_path) == "m.py:8"
    assert pycode.source_of(f, "C.f").startswith("def f(self):")
    pycode.require_strings(f, "C.f", ["bad ", " value"])
    with pytest.raises(pycode.CodeFactError, match="no longer says"):
        pycode.require_strings(f, "C.f", ["good"])
