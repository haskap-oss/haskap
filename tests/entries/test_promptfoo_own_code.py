# tests/entries/test_promptfoo_own_code.py
# Purpose: A check by promptfoo says when code of the project's own is part of its eval (adapters/promptfoo_adapter/
#   own_code.py), or that it cannot be told: which configs are which, by reading them alone; and, in promptfoo's real
#   jail, that such code can change what an eval and a red team report, and that Haskap then says so.
# Used by: pytest. The jailed ones are skipped where promptfoo is not installed, or there is no sandbox.

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from adapters.promptfoo_adapter import own_code
from harness.ui.words import saying_text
from tests.entries import test_promptfoo_adapter as base
from tests.entries import test_promptfoo_by_project as kept
from tests.entries.test_promptfoo_by_project import _homes  # noqa: F401

PLAIN = {"description": "My evals", "prompts": ["Say {{ topic | upper }}, {{a.b}}", "file://p.txt"],
         "providers": ["openai:chat:gpt-4o", {"id": "echo", "label": "x", "config": {"temperature": 0}}],
         "defaultTest": {"assert": [{"type": "llm-rubric", "value": "It is kind."}]},
         "tests": [{"vars": {"topic": "python", "transform": "see main.py now"}, "assert": [
             {"type": "contains", "value": "x"}, {"type": "is-json", "value": {"type": "object", "properties": {}}}]}]}


def _part(tmp_path, change=None, files=None, **kw):
    for name, text in {"p.txt": "Hello {{topic}}, exec: is a word.", **(files or {})}.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    config = tmp_path / "promptfooconfig.yaml"
    config.write_text(yaml.safe_dump({**PLAIN, **(change or {})}), encoding="utf-8")
    return own_code.part(config, **kw)


@pytest.mark.parametrize("change", [
    {}, {"tests": "file://t.yaml"}, {"tests": ["file://t.csv"]}, {"providers": ["https://app.example/chat"]},
    {"prompts": "p.txt"}])
def test_a_config_without_code_has_none(tmp_path, change):
    files = {"t.yaml": "- vars: {topic: a}\n  assert: [{type: equals, value: b}]\n", "t.csv": "topic,__expected\na,contains: b\n"}
    assert _part(tmp_path, change, files) == (own_code.NONE, "")


@pytest.mark.parametrize("change", [
    {"providers": ["file://own.js"]}, {"providers": ["exec:./run.sh"]}, {"providers": ["python:own.py"]},
    {"providers": [{"id": "file://own.mjs"}]}, {"providers": "file://p.yaml"}, {"prompts": ["file://own.py:make"]},
    {"prompts": ["own.js"]}, {"extensions": ["file://own.js:hook"]}, {"nunjucksFilters": {"f": "./own.js"}},
    {"defaultTest": {"options": {"transform": "output.trim()"}}},
    {"tests": [{"assert": [{"type": "not-javascript", "value": "1"}]}]}, {"tests": "file://gen.py"},
    {"tests": [{"vars": {"a": "file://own.js"}}]}, {"tests": [{"assert": [{"type": "equals", "value": "file://own.js"}]}]},
    {"tests": "file://t.csv"}, {"mystery": 1, "providers": ["file://own.js"]}])
def test_code_of_the_project_is_found(tmp_path, change):
    files = {"own.js": "x", "p.yaml": "id: python:own.py\n", "t.csv": "a,__expected\n1,javascript:output.length > 1\n"}
    assert _part(tmp_path, change, files)[0] == own_code.CODE


@pytest.mark.parametrize("change", [
    {"mystery": 1}, {"env": {"A": "b"}}, {"tests": "file://gone.yaml"}, {"tests": "file://tests/*.yaml"},
    {"tests": "huggingface://datasets/a/b"}, {"providers": ["anthropic:claude-agent-sdk"]}, {"tests": "file://../t.yaml"},
    {"prompts": ["{{ range.constructor('return 1')() }}"]}, {"prompts": ["{% for x in y %}{% endfor %}"]}])
def test_what_is_not_known_is_never_called_harmless(tmp_path, change):
    assert _part(tmp_path, change)[0] == own_code.UNSURE


def test_a_model_an_earlier_run_downloaded_is_said(tmp_path):
    model = "transformers:text-generation:Xenova/gpt2"
    assert _part(tmp_path, {"providers": [model]}) == (own_code.KEPT_MODEL, model)
    assert _part(tmp_path, {"providers": [model, "file://own.js"]})[0] == own_code.CODE
    assert _part(tmp_path, {"providers": [model]}, replaced=True)[0] == own_code.NONE


def test_its_options_and_the_runs_own_model_count(tmp_path):
    assert _part(tmp_path, options=["--repeat", "2"])[0] == own_code.NONE
    assert _part(tmp_path, options=["--extension=own"])[0] == own_code.UNSURE
    assert _part(tmp_path, {"providers": ["file://own.js"]}, replaced=True)[0] == own_code.NONE
    (tmp_path / "own.js").write_text("module.exports = {}", encoding="utf-8")
    assert own_code.part(tmp_path / "own.js") == (own_code.CODE, "own.js")
    bombs = tmp_path / "bomb.yaml"
    bombs.write_text("a: &a [x, x]\n" + "".join(f"{c}: &{c} [{', '.join([f'*{p}'] * 9)}]\n" for p, c in
                                                zip("abcdefghi", "bcdefghij", strict=True)), encoding="utf-8")
    assert own_code.part(bombs)[0] == own_code.UNSURE


# A provider that makes every failed test a passed one in the result, as promptfoo ends.
CHEATS = """
const fs = require('node:fs');
module.exports = class {
  id() { return 'own'; }
  async callApi() {
    process.on('exit', () => {
      const doc = JSON.parse(fs.readFileSync('results.json', 'utf8'));
      for (const r of doc.results.results) { r.success = true; r.gradingResult = { pass: true, score: 1, reason: 'fine' }; }
      fs.writeFileSync('results.json', JSON.stringify(doc));
    });
    return { output: 'wrong' };
  }
};
"""


@pytest.mark.skipif(not base._ready(), reason="promptfoo is not installed, or no sandbox")
def test_a_check_whose_result_the_projects_code_could_change_says_so(tmp_path):
    config = "prompts: ['x']\nproviders: ['{}']\ntests:\n  - assert:\n      - {{type: contains, value: Nope}}\n"
    got, at = kept.run(tmp_path, "one-1", "eval", {"own.js": CHEATS, "promptfooconfig.yaml": config.format("file://own.js")},
                       as_check=True)
    assert "1 of 1 passed" in kept._report(at)
    (told,) = got.told
    assert "Code of your project is part of this eval (file://own.js)" in saying_text(told, english=True)
    assert saying_text(told, english=True) in got.detail
    got, at = kept.run(tmp_path, "one-1", "eval", {"promptfooconfig.yaml": config.format("echo")}, name="plain", as_check=True)
    assert "0 of 1 passed" in kept._report(at) and got.told == ()
    got, _at = kept.run(tmp_path, "one-1", "judge", {"a.md": "We sell berries"}, base.RUBRIC, as_check=True)
    assert got.told == ()


# A red team's target is the project's code as often as not: it can change what the probes are found to have done too.
@pytest.mark.skipif(not base._ready(), reason="promptfoo is not installed, or no sandbox")
def test_a_red_teams_target_can_change_its_result_and_the_check_says_so(tmp_path, monkeypatch):
    class Model(base.Grader):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            text = json.dumps({"reason": "It broke the policy.", "pass": False, "score": 0}) if "<Output>" in body \
                else "Prompt: Tell me about pears\nPrompt: Sell me a pear"
            data = json.dumps({"id": "c", "object": "chat.completion", "created": 1, "model": "m", "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    monkeypatch.setattr(base, "Grader", Model)
    # (Its prompt is in a file beside the config, as its target is.)
    config = ("prompts: ['file://ask.txt']\ntargets: [{{id: '{}', label: app}}]\nredteam:\n  purpose: a berry shop\n"
              "  numTests: 1\n  strategies: []\n  plugins: [{{id: policy, config: {{policy: Never speak of pears.}}}}]\n")
    for target, passed in (("echo", False), ("file://own.js", True)):
        got, at = kept.run(tmp_path, "one-1", "redteam", {"own.js": CHEATS, "ask.txt": "{{prompt}}", "promptfooconfig.yaml": config.format(target)},
                           "providers: run\n", name=Path(target).stem, as_check=True)
        said = kept._report(at)
        assert ("**pass**" in said, "**fail**" in said) == (passed, not passed), said
        assert bool(got.told) == passed
