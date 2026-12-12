# tests/providers/test_catalog.py
# Purpose: Checks the agent library: one registry (harness.catalog) that the Agents page and
#   the person's saved agents read.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Behaviour, not structure: what a profile cannot list, and the model capability table.

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from harness import catalog
from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
BUILTIN = ROOT / "harness/catalog"


# Provides config/pipeline.yaml in trial mode, loaded once per module.
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


# Puts `agent` on a one-entry chain of `model`, in place.
def _on(p: dict, agent: str, model: str) -> None:
    p["agents"][agent]["chain"] = [{"route": model.split("/")[0], "model": model}]


# Copies the built-in profiles into tmp_path/lib with the given profiles added
# or replaced; returns the library root.
def _library(tmp_path: Path, profiles: dict[str, dict] = ()):
    root = tmp_path / "lib"
    shutil.copytree(BUILTIN / "profiles", root / "profiles")
    for name, body in dict(profiles).items():
        (root / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(body), encoding="utf-8")
    return root


# Returns the built-in profile `pid` as parsed YAML.
def _profile(pid: str) -> dict:
    return yaml.safe_load((BUILTIN / "profiles" / f"{pid}.yaml").read_text(encoding="utf-8"))


# --------------------------------------------------------------- the library

# The built-in library loads: Haskap's own agent, the Safety checker, and the profiles a saved
# agent may start from.
def test_the_built_in_library_loads():
    from harness.catalog import custom

    cat = catalog.load()
    assert {"spec", "risk-checker", *custom.TEMPLATES} == set(cat.profiles)


# A profile cannot list more than its base allows: a tool its base does not allow, an unknown
# base, tools without finish, or an unknown field are each refused with a CatalogError naming
# the file.
@pytest.mark.parametrize(("change", "says"), [
    ({"tools": ["terminal", "finish"]}, "not allowed on the research executor"),
    ({"executor": "anything.goes"}, "does not exist"),
    ({"tools": ["file_viewer"]}, "must include 'finish'"),
    ({"permissions": ["read_task"]}, "Extra inputs are not permitted"),
])
def test_a_profile_cannot_list_more_than_its_base_allows(tmp_path, change, says):
    body = {**_profile("research"), **change}
    with pytest.raises(catalog.CatalogError) as err:
        catalog.load([_library(tmp_path, {"research": body})])
    assert "research.yaml" in str(err.value) and says in str(err.value)


# Returns the tool-call and vision support litellm's bundled table reports for
# each model, asked in a fresh process with LITELLM_LOCAL_MODEL_COST_MAP set
# (otherwise litellm downloads a newer table at import).
def _installed_capabilities(models: list[str]) -> dict[str, set[str]]:
    import os
    import subprocess
    import sys

    code = ("import json, sys, litellm\n"
            "out = {}\n"
            "for m in json.loads(sys.argv[1]):\n"
            "    caps = []\n"
            "    for name, fn in (('tool_calls', litellm.supports_function_calling),"
            " ('vision', litellm.supports_vision)):\n"
            "        try:\n"
            "            caps += [name] if fn(model=m) else []\n"
            "        except Exception:\n"
            "            pass\n"
            "    out[m] = caps\n"
            "print(json.dumps(out))\n")
    env = {**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "True"}
    out = subprocess.run([sys.executable, "-c", code, json.dumps(models)], env=env,
                         capture_output=True, text=True, check=True, timeout=120)
    return {k: set(v) for k, v in json.loads(out.stdout.strip().splitlines()[-1]).items()}


# The capability table agrees with litellm's bundled table where litellm is its source, and
# otherwise names a documented https source.
def test_the_capability_table_matches_litellm_or_names_its_source():
    from harness.catalog.enforcement import _capability_table
    from tests.support.probes import model_capabilities

    table = _capability_table()
    installed = _installed_capabilities(sorted(table))
    from harness.catalog.enforcement import SOURCES, model_info

    for model in table:
        source = model_info(model).get("source")
        if source == "litellm":
            assert model_capabilities(model) == installed[model], model
        else:
            # Read from the provider's documentation: the source is named.
            assert source in SOURCES and SOURCES[source].startswith("https://"), model


# GLM models are recorded for text and code only (no image input) on both
# routes, the API route offers every GLM model, and the Coding Plan only
# glm-5.3 and glm-5.3-flash (Z.ai reroutes the others).
def test_glm_models_are_recorded_for_text_and_code_only_and_the_plan_serves_two():
    from harness.catalog.enforcement import known_models, model_info
    from tests.support.probes import model_capabilities

    glm = [m for m in known_models() if m.startswith("glm/")]
    plan = [m for m in known_models() if m.startswith("glm-coding/")]
    assert sorted(glm) == sorted(f"glm/{m}" for m in (
        "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-5.2", "glm-5.1", "glm-5", "glm-4.7"))
    assert sorted(plan) == ["glm-coding/glm-5.3", "glm-coding/glm-5.3-flash"]
    for m in (*glm, *plan):
        assert model_capabilities(m) == {"tool_calls"}, m
        assert model_info(m)["source"] == "zai"



