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


# Returns the attribute names used on the bare name `varname` in one Python file.
# Returns an empty set when the file imports a module under that name.
def _attribute_uses(path: Path, varname: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    # A module imported under the name (`from harness.agents import spec`) is
    # not a config object.
    imported = {a.asname or a.name.split(".")[0] for n in ast.walk(tree)
                if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    if varname in imported:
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
                out.append(f"{path.relative_to(root)}: {varname}."
                           f"{{{', '.join(sorted(unknown))}}}")
    return out


# Checks that no module under harness/, subpackages included, uses an attribute no
# config type defines; the failure message names every offender.
def test_config_attribute_references_are_real():
    offenders = _offenders(HARNESS)
    assert not offenders, "references no config type defines:\n" + "\n".join(offenders)


# Checks the checker itself: a planted unknown attribute is reported, while a real
# field and an imported module named "spec" are not.
def test_the_check_would_catch_a_removed_field(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "bad.py").write_text(
        "def f(config, spec):\n    return config.max_budget_per_agent, spec.no_such_field\n")
    (tmp_path / "good.py").write_text("def f(config):\n    return config.run_usd\n")
    (tmp_path / "imported.py").write_text(
        "from harness.agents import spec\nspec.anything\n")
    assert _offenders(tmp_path) == ["pkg/bad.py: config.{max_budget_per_agent}",
                                    "pkg/bad.py: spec.{no_such_field}"]
