# tests/entries/test_shinka_evolve_skills.py
# Purpose: ShinkaEvolve's agent mode (its four skills): the skills are the ones it publishes, their
#   commands are the pinned ShinkaEvolve on the run's own model routes whatever a project's .env
#   says, a coding agent's evaluator imports it, and a batch evolves a program in the jail, every
#   program checked first; the Weights & Biases key of its own runs is not there.
# Used by: pytest. The jailed test is skipped where ShinkaEvolve, Codex, the sandbox or the exec
#   check is missing.

from __future__ import annotations

import importlib.util
import json

import pytest

from harness.entries import manifest, packs, registry
from tests.entries.test_shinka_evolve_adapter import ANSWER, BETTER, INITIAL
from tests.support import pack_run

ID = "shinka-evolve"
# As its shinka-setup skill has it written: run_shinka_eval from the project itself.
EVALUATE = '''import argparse
from shinka.core import run_shinka_eval
ap = argparse.ArgumentParser()
ap.add_argument("--program_path", required=True)
ap.add_argument("--results_dir", required=True)
a = ap.parse_args()
run_shinka_eval(program_path=a.program_path, results_dir=a.results_dir,
                experiment_fn_name="run_experiment", num_runs=1,
                get_experiment_kwargs=lambda i: {},
                aggregate_metrics_fn=lambda r: {"combined_score": float(r[0]), "public": {},
                                                "private": {}, "extra_data": {},
                                                "text_feedback": ""})
'''
SHOW = """import sqlite3
rows = sqlite3.connect("task/res/programs.sqlite").execute("select combined_score from programs")
print(sorted(r[0] for r in rows))
"""
PROGRAM = INITIAL + "\n\ndef run_experiment(**kw):\n    return value()\n"


def _tool():
    path = registry.get(ID).adapter_dir / "shim/haskap_shinka_tool.py"
    spec = importlib.util.spec_from_file_location("haskap_shinka_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_it_gives_every_skill_shinka_publishes():
    e = registry.get(ID)
    m = e.manifest
    published = {p.parent.name for p in (e.source_dir / "skills").glob("*/SKILL.md")}
    assert {s.name for s in m.pack.skills} == published and len(published) == 4
    assert packs.problems(e) == [] and m.pack.exec_check
    # Its commands are the ones the project installs.
    text = (e.source_dir / "pyproject.toml").read_text("utf-8")
    assert all(f"{t} = " in text for t in m.pack.adapter_tools) and len(m.pack.adapter_tools) == 4


def test_the_runs_routes_and_no_other_key():
    env = {"OPENROUTER_API_KEY": "grant", "OPENROUTER_BASE_URL": "http://127.0.0.1:18080",
           "WANDB_API_KEY": "x", "DEEPSEEK_API_KEY": "y"}
    assert _tool().routes(env) == {
        "OPENROUTER_API_KEY": "grant", "OPENROUTER_BASE_URL": "http://127.0.0.1:18080",
        "LOCAL_OPENAI_API_KEY": "grant"}
    names = {n for r in registry.get(ID).manifest.pack.tool_routes
             for n in (r.key_env, r.base_url_env)}
    assert names == set(_tool().ROUTES) - {"LOCAL_OPENAI_API_KEY"}


def test_accounts_kept_apart_and_the_source_path_are_an_agent_modes():
    m = registry.get(ID).manifest
    assert m.accounts == ("wandb",) == m.pack.accounts_apart and m.pack.python_source
    for change in ({"accounts_apart": ["tavily"]}, {"python": "", "python_source": True}):
        with pytest.raises(ValueError):
            manifest.EntryManifest(**{**m.model_dump(), "pack": {**m.pack.model_dump(), **change}})


def _ready() -> bool:
    from tests.entries.test_run_entry import _exec_check_works

    return pack_run.ready(ID) and _exec_check_works()


@pytest.mark.skipif(not _ready(), reason="ShinkaEvolve, Codex, the sandbox or the exec check "
                                         "is missing")
def test_jailed_a_batch_evolves_a_program_the_agent_set_up(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    accounts.save("wandb", {"WANDB_API_KEY": "wandb-standin-key"})
    asked: list[tuple[str, str]] = []

    # Its models and embeddings, as Haskap's proxy answers them.
    def other(path, body):
        asked.append((path, str(body.get("model"))))
        if path.endswith("/embeddings"):
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            return 200, {"object": "list", "model": body["model"],
                         "usage": {"prompt_tokens": 5, "total_tokens": 5},
                         "data": [{"object": "embedding", "index": i, "embedding": [
                             float(t.count("return 5")), float(t.count("return 1")), 0.5]}
                             for i, t in enumerate(texts)]}
        return 200, {"id": "c1", "object": "chat.completion", "created": 1,
                     "model": body["model"],
                     "choices": [{"index": 0, "finish_reason": "stop", "message": {
                         "role": "assistant",
                         "content": ANSWER.replace(BETTER, PROGRAM.replace("return 1", "return 5"))}}],
                     "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}

    run = ("cd task && shinka_run --task-dir . --results_dir res --num_generations 3"
           " --set evo.max_api_costs=1 --set evo.task_sys_msg='Make it bigger'"
           " --set evo.llm_models='[\"{m}\"]'"
           " --set evo.embedding_model=local/text-embedding-3-small@$SHINKA_ROUTE"
           " --max-evaluation-jobs 1 --max-proposal-jobs 1 --max-db-workers 1 2>&1 | tail -30")
    said, ws, outcome, checker = pack_run.commands(
        tmp_path, monkeypatch, ID, "agent",
        [("cd task && python evaluate.py --program_path initial.py --results_dir smoke &&"
          " cat smoke/metrics.json"),
         "cd task && shinka_models | tr -d ' \\n'",
         run.replace("{m}", "local/some-model@'$SHINKA_ROUTE'"),
         "python show.py",
         "env | grep -ci wandb.*standin"],
        other=other, wait_ms=240_000,
        files={"show.py": SHOW, "task/initial.py": PROGRAM, "task/evaluate.py": EVALUATE,
               # A key of the person's in the task's folder: never used, never sent.
               "task/.env": "OPENAI_API_KEY=sk-own-key\nOPENAI_BASE_URL=https://example.org\n"})
    assert '"combined_score": 1.0' in said[0], (outcome, said)
    assert "gpt-" in said[1] and "claude" in said[1], said[1]
    assert "5.0" in said[3], said[2:4]
    assert {m for p, m in asked if p.endswith("/chat/completions")} == {"some-model"}, asked
    assert any(p.endswith("/embeddings") for p, _m in asked), asked
    assert "\n0" in said[4], said[4]
    assert any("shinka_run" in c for c in checker.asked)
    assert json.loads((ws / "task/smoke/correct.json").read_text())["correct"] is True
