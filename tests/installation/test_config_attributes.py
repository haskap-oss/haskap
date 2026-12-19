# tests/installation/test_config_attributes.py
# Purpose: Checks that every `config.<attr>` and `spec.<attr>` in harness/ names a
#   real field or attribute of a config type.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A renamed or removed config field with a stale call site raises only when that
# code path runs with a real config; tests that stub the model layer miss it, so
# this check reads the source instead.

from __future__ import annotations

import ast
from pathlib import Path

from harness.config import BudgetConfig, GateConfig, ModelSpec, PipelineConfig

HARNESS = Path(__file__).resolve().parents[2] / "harness"

# Returns the public names of a config class: its pydantic fields and every
# attribute not starting with "_".
def _surface(cls) -> set[str]:
    return set(cls.model_fields) | {m for m in dir(cls) if not m.startswith("_")}


# A parameter named `config` is a PipelineConfig in most modules but a
# GateConfig in the gate, so the check accepts the union. That is looser than
# per-module annotation tracking and still catches the bug it exists for: a
# name that belongs to no config type at all.
_ALLOWED = {
    "config": _surface(PipelineConfig) | _surface(GateConfig) | _surface(BudgetConfig),
    "spec": _surface(ModelSpec),
}


# Returns True when an assigned value cannot be a config object: an importlib module spec
# (spec_from_file_location, find_spec), a .get() or [] lookup, or a dict literal.
def _not_a_config(value) -> bool:
    if isinstance(value, (ast.Dict, ast.Subscript)):
        return True
    # json.loads returns decoded data, never a pydantic config instance. Path
    # composition with / is likewise a local filename, not PipelineConfig.
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div):
        return True
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
            and isinstance(value.func.value, ast.Name) and value.func.value.id == "json"
            and value.func.attr == "loads"):
        return True
    if isinstance(value, ast.IfExp):
        return _not_a_config(value.body) or _not_a_config(value.orelse)
    return isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr in (
        "spec_from_file_location", "find_spec", "get")


# Returns the attribute names used on the bare name `varname` in one Python file.
# Returns an empty set when the file imports a module under that name.
def _attribute_uses(path: Path, varname: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    # A module imported under the name (`from harness.catalog import custom as spec`) is
    # not a config object.
    imported = {a.asname or a.name.split(".")[0] for n in ast.walk(tree)
                if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    if varname in imported:
        return found
    # A name the file binds to something no config can be (an import spec, a lookup in
    # a dict, a dict literal) is a local value there, not a config object.
    if any(isinstance(n, ast.Assign) and _not_a_config(n.value)
           and any(isinstance(x, ast.Name) and x.id == varname for x in n.targets)
           for n in ast.walk(tree)):
        return found
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == varname
        ):
            found.add(node.attr)
    return found


# Lists every `<var>.<attr>` under `root` (vendor/ excluded) whose attribute no
# allowed config type defines, one "path: var.{attrs}" line per file and name.
def _offenders(root: Path) -> list[str]:
    out = []
    for path in sorted(root.rglob("*.py")):
        if "vendor" in path.relative_to(root).parts:
            continue
        for varname, allowed in sorted(_ALLOWED.items()):
            unknown = _attribute_uses(path, varname) - allowed
            if unknown:
                out.append(f"{path.relative_to(root).as_posix()}: {varname}."
                           f"{{{', '.join(sorted(unknown))}}}")
    return out


# Checks that no module under harness/, subpackages included, uses an attribute no
# config type defines; the failure message names every offender.
def test_config_attribute_references_are_real():
    offenders = _offenders(HARNESS)
    assert not offenders, "references no config type defines:\n" + "\n".join(offenders)


# Checks the checker itself: a planted unknown attribute is reported, while a real
# field, an imported module named "spec", an importlib module spec and a dict named
# "config" are not.
def test_the_check_would_catch_a_removed_field(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "bad.py").write_text(
        "def f(config, spec):\n    return config.max_budget_per_agent, spec.no_such_field\n", encoding="utf-8")
    (tmp_path / "good.py").write_text("def f(config):\n    return config.runs_root\n", encoding="utf-8")
    (tmp_path / "imported.py").write_text(
        "from harness.catalog import custom as spec\nspec.anything\n", encoding="utf-8")
    # Module specs and dicts that happen to be called spec or config are not config objects.
    (tmp_path / "loaded.py").write_text(
        "import importlib.util\nspec = importlib.util.spec_from_file_location('m', 'm.py')\nspec.loader\n", encoding="utf-8")
    (tmp_path / "answer.py").write_text("def f(r):\n    config = r.get('config')\n    return config.get('x')\n", encoding="utf-8")
    (tmp_path / "json_data.py").write_text(
        "import json\nconfig = json.loads('{}')\nconfig.get('slots')\n", encoding="utf-8")
    (tmp_path / "filename.py").write_text(
        "def f(work):\n    config = work / 'puppeteer.json'\n    config.write_text('{}')\n", encoding="utf-8")
    assert _offenders(tmp_path) == ["pkg/bad.py: config.{max_budget_per_agent}",
                                    "pkg/bad.py: spec.{no_such_field}"]
