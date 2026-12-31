# tests/custom_entries/test_custom_manifest.py
# Purpose: Checks that a custom entry's manifest can say everything a catalog entry's can: every entry of
#   the catalog written as a custom one keeps its abilities, needs, accounts and risk; what is
#   refused is only what Haskap writes itself and what is no program; and a plan or an agent's jail may
#   use every field a catalog adapter's may.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses

import pytest
import yaml

from harness.custom_entries import confined, manifest
from harness.custom_entries.refusals import CustomRefused
from harness.entries import manifest as built_in
from harness.entries import registry
from harness.entries.contract import AgentJail, LaunchPlan

# What Haskap writes itself, and what follows from it (an MCP server's own way to be called).
WRITTEN = {"schema_", "id", "upstream", "source", "shelf", "group", "controls", "pack", "tests"}


# Returns: Catalog entry ``e``'s manifest as the author of a custom entry would write it.
def as_custom(e) -> dict:
    doc = yaml.safe_load((e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))
    out = {k: v for k, v in doc.items() if k not in manifest.FORBIDDEN and k not in (
        "controls", "tests")}
    if doc["controls"].get("resume") == "session":
        out["controls"] = {"resume": "session"}
    if "pack" in out:
        out["pack"].pop("controls", None)
    for p in out["entry_points"]:
        p.pop("controls", None)
    return {**out, "made_by": "Sam", "licence": doc["upstream"]["licence"]}


def test_every_catalog_entry_that_runs_could_be_a_custom_one():
    refused, checked = {}, 0
    for i, e in registry.entries().items():
        m = e.manifest
        try:
            full = manifest.parsed(as_custom(e)).full
        except CustomRefused as exc:
            refused[i] = str(exc)
            continue
        checked += 1
        called = any(manifest.is_call(full, p) for p in full.entry_points)
        assert full.risk.tier == m.risk.tier, i
        for name in set(built_in.EntryManifest.model_fields) - WRITTEN:
            if called and name in ("kind", "entry_points", "models"):
                continue
            assert getattr(full, name) == getattr(m, name), (i, name)
        points = [p for p in full.entry_points if not manifest.is_call(full, p)]
        if called and m.kind == "skill-pack":
            # (With a way of its own to run it is an own client, whose own controls are those its
            # pack's own entry points name for themselves: Slidev's live editor.)
            for own in (p for p in m.entry_points if p.controls):
                assert {**full.controls, "resume": "restart"} == own.controls, (i, own.id)
            assert points == [p.model_copy(update={"controls": {}}) for p in m.entry_points], i
        else:
            assert points == list(m.entry_points), i
    assert checked >= 90
    for i, why in refused.items():
        m = registry.get(i).manifest
        if m.kind == "host-agent":
            assert "own-client" in why or "sandbox.signin" in why, i
        elif "sandbox.signin" in why:
            assert m.sandbox.signin, i
        else:
            # (Skills and a brief alone: instructions, which a saved agent has.)
            assert "Save it as an agent instead" in why and not manifest.runs(m), i


def test_the_risk_rules_are_the_catalog_s_own():
    for i, e in registry.entries().items():
        assert manifest.tier_floor(e.manifest) <= e.manifest.risk.tier, i


# (A new field of either would else be refused from a custom entry's adapter alone.)
def test_a_plan_may_say_whatever_a_catalog_adapter_s_may():
    assert set(confined._PLAN) == {f.name for f in dataclasses.fields(LaunchPlan)}
    assert set(confined._JAIL) == {f.name for f in dataclasses.fields(AgentJail)}


GOOD = {"schema": 1, "name": "Counter", "summary": "Counts.", "outcome": "Count",
        "risk": {"reasons": ["Reads."]},
        "entry_points": [{"id": "go", "summary": "Counts.", "argv": ["go"], "timeout_s": 60,
                          "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}]}]}


@pytest.mark.parametrize(("more", "tier"), [
    ({}, "R0"),
    ({"network": {"hosts": ["example.com", "nas.local"], "web": "public",
                  "local_ports": [5432], "target": "app"}}, "R0"),
    ({"accounts": ["github"]}, "R0"),
    ({"accounts": ["github"], "account_use": {"github": {"required": True, "why": "to post"}}},
     "R2"),
    ({"risk": {"reasons": ["Deletes."], "tier": "R3"}}, "R3"),
])
def test_its_risk_follows_from_what_it_can_do(more, tier):
    assert manifest.parsed({**GOOD, **more}).full.risk.tier == tier


def test_an_mcp_server_said_to_be_a_skill_pack_is_called_too():
    a = manifest.parsed({**GOOD, "kind": "skill-pack", "install": {"method": "pip-venv"},
                         "pack": {"hosts": ["claude-code"], "mcp": {"look": {
                             "command": "venv/bin/python", "args": ["{source}/s.py"],
                             "tools": ["look"]}}},
                         "entry_points": [{"id": "work", "summary": "Works.", "uses": "pack",
                                           "argv": [], "timeout_s": 60, "outputs": [
                                               {"name": "r", "kind": "document", "glob": "*.md"}]}]})
    assert [p.id for p in a.full.entry_points] == ["work", manifest.CALL]


# Returns: What ``read`` makes of a manifest, or the words it is refused with.
def _made(read):
    try:
        a = read()
    except CustomRefused as exc:
        return str(exc)
    return a.full, a.made_by, a.licence, a.tests, a.own


# Returns: Manifest text ``raw`` as an entry in ``folder`` that holds it is read.
def _as_file(folder, raw: bytes):
    (folder / "adapter").mkdir(exist_ok=True)
    (folder / "adapter" / "manifest.yaml").write_bytes(raw)
    return _made(lambda: manifest.authored(folder))


SOUND = b"""schema: 1
name: Word count
summary: Counts the words of a file.
outcome: The number of its words.
made_by: Sam
entry_points:
  - id: count
    summary: Counts them.
    argv: [count]
    inputs: [{name: task, kind: task}]
    outputs: [{name: answer, kind: document, glob: answer.md}]
"""
ODD = [b"", b"a: 1", b"a: &x [1, 2]\nb: 3\n", b"a: &x [1, 2]\nb: *x\n", b"a: *nothing\n",
       b"a: &x {b: 1}\nc: {<<: *x}\n", b"a: '*x'\nb: \"*y\"\nc: a *b* c\n", b"a: b *c\n", b"- *a\n",
       b"a: [&x 1, *x]\n", b"&x a: *x\n", b"a: | \n  *x\n  text\n", b"# *x\na: 1 # *y\n", b"a: !!python/name:os.system x\n",
       b"a: 2026-12-31\n", b"a:\tb\n", b"\xef\xbb\xbfa: 1\n", b"\xff\xfe", b"a: \xff\n", b"a: [1\n", b"a: 1\na: 2\n",
       b"---\na: 1\n", b"a: 1\n---\nb: *x\n", b"a: yes\nb: ~\nc: 0x1f\nd: 1.5e3\n", b"a: *x\nb: [\n", b"[" * 400,
       "a: \u202etext\nb: é\n".encode(), b"a: >-\n  one\n  two\n\n  three\n", b"*x : 1\n", b"? *x\n: 1\n"]


def test_a_manifest_s_text_is_read_as_pyyaml_reads_it(tmp_path):
    assert _as_file(tmp_path, SOUND)[0].name == "Word count"
    for odd in ODD:
        for raw in (odd, SOUND + b"notices: [one]\n" + odd, SOUND + b"notices:\n  - " + odd):
            assert _as_file(tmp_path, raw) == _made(lambda raw=raw: manifest.parsed(manifest._rare(raw))), raw


def test_an_alias_is_refused_wherever_it_stands(tmp_path):
    for raw in (b"a: &x [1, 2]\nb: *x\n", b"a: [&x 1, *x]\n", b"a: &x {b: 1}\nc: {<<: *x}\n", b"a: *nothing\n",
                b"- &x 1\n- - *x\n", b"a: &x 1\nb: {c: *x}\n"):
        assert "YAML alias" in _as_file(tmp_path, raw), raw
        assert "YAML alias" in _as_file(tmp_path, SOUND + raw), raw
    said = _as_file(tmp_path, SOUND + b"notices: ['*x', a *b c]  # *y\n")
    assert said[0].notices == ("*x", "a *b c")


def test_what_cannot_be_read_says_so(tmp_path):
    deep = {"schema": 1, "a": 1}
    for _ in range(30):
        deep = {"schema": 1, "a": deep}
    assert "nested too deep" in _made(lambda: manifest.parsed(deep))
    for bad in ("a\u202eb", "a\x07", "\ud83d", "\ue000"):
        assert "a: a text may not hold control" in _made(lambda bad=bad: manifest.parsed({"schema": 1, "a": bad}))
        assert "a.b.0: a text may not hold" in _made(
            lambda bad=bad: manifest.parsed({"schema": 1, "a": {"b": [bad]}}))
    assert "it is too long" in _as_file(tmp_path, SOUND + b"#" * (256 << 10))
    assert "“id”, which Haskap writes itself" in _as_file(tmp_path, SOUND + b"id: mine\n")
    assert manifest._slow("(a+)+") and manifest._slow("(") and not manifest._slow("^ok (\\d+)$")


def test_names_that_look_alike_are_told():
    others = {"a": "Word Count", "b": "Straße"}
    for name, taken in {"word-count!": "Word Count", "STRASSE": "Straße", "Опера x": "Опера x", "Claude Code": "Claude Code",
                        "--": "--", "Tidy": "", "日本語": ""}.items():
        assert manifest.name_refusal(name, others) == taken, name
