# tests/custom_entries/test_custom_manifest.py
# Purpose: Checks that a custom entry's manifest can say everything a catalog entry's can: every entry of
#   the catalog written as a custom one keeps its abilities, needs, accounts and risk; what is
#   refused is only what Haskap writes itself and what is no program; and a plan or an agent's jail may
#   use every field a catalog adapter's may.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import random
import re
import time

import pytest
import yaml

from harness.custom_entries import confined, manifest, store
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
        # (A list behind a mapping's rows is no YAML at all, which is then what is wrong with it.)
        said = "not plain YAML" if raw.startswith(b"-") else "YAML alias"
        assert said in _as_file(tmp_path, SOUND + raw), raw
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
    # (Half of an emoji, which no file and no page can hold, is never looked up, only refused.)
    assert manifest.plain_name("a\ud83d B") == "ab" and manifest.name_refusal("Tidy \ud83d", others) == ""
    assert "invisible characters" in str(store.name_refusal("Tidy \ud83d", "", {}))
    assert store.name_refusal("Tidy", "", {}) is None


def test_what_is_wrong_first_is_said_first(tmp_path):
    assert "install: not a mapping" in _as_file(tmp_path, SOUND + b"install: 5\nnetwork: 5\n")
    assert "network: not a mapping" in _as_file(tmp_path, SOUND + b"network: 5\nsandbox: 5\n")


HASH = " --hash=sha256:" + "a" * 64
PINNED = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,99})(\[[A-Za-z0-9,._ -]{1,100}\])?"
    r"==(?P<version>[A-Za-z0-9][A-Za-z0-9.!+_-]{0,60})"
    r"(\s*;\s*[A-Za-z0-9_.\"'<>=!() ,-]{1,300}?)?(\s+--hash=sha256:[0-9a-f]{64})+$")
PIECES = ["a", "B.c-d_", "-", "x" * 98, "[", "]", "[x, y]", "[" + "e" * 100 + "]", "[" + "e" * 101 + "]", "==", "=", "1.0", "1.0+l!2",
          "v" * 60, "v" * 61, ";", " ; ", "\t;\u2003", "python_version < '3.9'", "m" * 299, "m" * 300, "m" * 301, " ", "  ", "\t",
          "\u00a0", "\x1f", ":", "é", HASH, HASH, HASH, HASH.strip(), HASH[:-1], HASH + "a", HASH.replace("a", "A"), " --pre"]


# Returns: What the lock ``text`` of the entry in ``folder`` pins, or the words it is refused with.
def _pinned(folder, text: str):
    (folder / "adapter" / "requirements.lock").write_text(text, encoding="utf-8")
    try:
        return manifest.locked(folder)
    except CustomRefused as exc:
        return str(exc)


def test_a_lock_holds_only_pinned_packages(tmp_path):
    _as_file(tmp_path, SOUND)
    r, sound = random.Random(7), 0
    heads = ["a==1", "a[x]==1", "a==1 ;", "a==1 ; ", "a==1;x", "a==1" + HASH, ""]
    for _ in range(1500):
        line = (r.choice(heads) + "".join(r.choice(PIECES) for _ in range(r.randint(0, 4))) + r.choice([HASH, HASH, ""])).strip()
        got, want = _pinned(tmp_path, line), PINNED.match(line)
        if want or not line:
            sound += 1
            assert got == ([(want["name"].lower(), want["version"])] if want else []), line
        else:
            assert "only pinned packages" in got, line
    assert sound > 200


def test_a_long_line_of_a_lock_is_read_at_once(tmp_path):
    _as_file(tmp_path, SOUND)
    many = 200_000      # (Read again from every space it would take hours, on any computer.)
    for line in ("a==1 ;" + " " * many + "x", "a==1" + " " * many + "x", "a==1 ;" + " \t" * many + "x" + HASH + "!",
                 "a==1" + HASH * 2000 + "!", "a" * many, "a==1 ; " + "x " * many + HASH, "a==1 " + "#" * many + "x"):
        began = time.process_time()
        assert "only pinned packages" in _pinned(tmp_path, line), line[:20]
        assert time.process_time() - began < 10, line[:20]


def test_a_manifest_nested_too_deep_is_refused_at_once(tmp_path):
    at = "z" + ".0" * 24
    for tail in (b"[" * 50_000, b"[" * 250_000, (b"[" * 490 + b"]" * 490 + b",\n") * 200, b"!x [" + b"[" * 60_000,
                 b"\n " + b"- " * 100_000 + b"a", b"[" * 200 + b"]" * 200):
        began = time.process_time()
        assert f"{at}: nested too deep" in _as_file(tmp_path, SOUND + b"z: " + tail + b"\n"), tail[:20]
        assert time.process_time() - began < 10, tail[:20]
    assert "z.a.b.1.c.0" in _as_file(tmp_path, SOUND + b"z: {a: {b: [1, {c: " + b"[" * 200 + b"\n")
    # (As deep as it may be, both readers say the same of it.)
    for n in (20, 22, 23, 24, 25, 26):
        for tag in (b"", b"!!seq "):
            said = _as_file(tmp_path, SOUND + b"z: " + tag + b"[" * n + b"]" * n + b"\n")
            assert ("nested too deep" in said) == (n > 24), (n, said)
