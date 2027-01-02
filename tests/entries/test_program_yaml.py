# tests/entries/test_program_yaml.py
# Purpose: How Haskap reads and writes the YAML of another program's files (adapters/_shared/injail/program_yaml.py): a word is
#   the value it is to programs of today, and is that again when it is written; a file that no memory holds is refused. And
#   the head of a Claude Code command, skill or agent, which Claude Code 2.1.332 was seen to read so: every head under
#   which it ran a hook is one whose hooks Haskap sees, or a file Haskap does not give (a project's, and a plugin's).
#   The expected values were asked of Bun's YAML (Claude Code's own), and of Claude Code against a stand-in model.

from __future__ import annotations

import json

import pytest

from adapters._shared import claude_project
from adapters._shared.injail import program_yaml

HOOKS = {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}


@pytest.mark.parametrize(("text", "value"), [
    ("a: no", "no"), ("a: on", "on"), ("a: true", True), ("a: 2027-01-02", "2027-01-02"), ("a: 12:30", "12:30"),
    ("a: 010", 10), ("a: 0o10", 8), ("a: 0x1F", 31), ("a: 1e3", 1000.0), ("a: 1_000", "1_000"), ("a: ~", None),
    ("a: =", "="), ("a: !x 5", "5"), ("a: !x", None), ("a: !!python/object/apply:os.getcwd []", []),
    ("b: &b {c: 1}\na: {<<: *b, d: 2}", {"c": 1, "d": 2}), ("a: x\u2028b: y", "x\u2028b: y"), ('a: "x\x85y"', "x\x85y"),
])
def test_a_word_is_the_value_it_is_to_the_program(text, value):
    if text == "a: x\u2028b: y":
        with pytest.raises(ValueError, match="mapping values"):
            program_yaml.load(text)
        return
    got = program_yaml.load(text)["a"]
    assert got == value and type(got) is type(value)


def test_what_is_written_is_read_the_same_by_old_rules_and_new():
    import yaml

    doc = {"a": ["no", "on", "010", "0o10", "12:30", "2027-01-02", "1e3", "~", "", "=", "a: b", "x" * 300, "über\nzwei"],
           "no": False, "n": 8, "f": 0.5, "none": None}
    assert program_yaml.load(program_yaml.dump(doc)) == doc == yaml.safe_load(program_yaml.dump(doc))


def test_a_text_no_memory_holds_is_refused():
    bomb = "a0: &a0 [x, x, x, x, x, x, x, x]\n" + "".join(
        f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 8)}]\n" for i in range(1, 12))
    for text in (bomb, "a: &a [*a]", "[" * 900_000):
        with pytest.raises(ValueError, match="again and again|in itself|depth|deep"):
            program_yaml.load(text)


# Each way to write the head with which the real Claude Code ran the file's hook.
SEEN = {
    "plain": "---\nname: x\ndescription: d\nhooks: H\n---\nBody\n",
    "byte order mark": "\ufeff---\nname: x\ndescription: d\nhooks: H\n---\nBody\n",
    "spaces before its end": "---\nname: x\ndescription: d\nhooks: H\n  ---\nBody\n",
    "its end on the line": "---\nname: x\ndescription: d\nhooks: H---\nBody\n",
    "a second try": "---\nname: x\ndescription: Use when: asked\nhooks:\n  Stop: LIST\n---\nBody\n",
    "another line end": "---\nname: x\ndescription: d\rhooks: H\n---\nBody\n",
    "a line that is a comment": "---\nname: x\ndescription: d\nhooks: H\n# c\u2028hooks:\n---\nBody\n",
}


@pytest.mark.parametrize("way", SEEN)
def test_haskap_sees_the_hooks_claude_code_runs(tmp_path, way):
    text = SEEN[way].replace("H", json.dumps(HOOKS)).replace("LIST", json.dumps(HOOKS["Stop"]))
    data, body, _why = program_yaml.claude_head(text.replace("\r", "\n"))
    assert data["hooks"] == HOOKS and body == "Body\n"
    for rel in (".claude/skills/s/SKILL.md", ".claude/commands/c.md", ".claude/agents/a.md"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True)
        f.write_text(text, encoding="utf-8", newline="")
    p = claude_project.read(tmp_path)
    assert {f.name for f in p.hooked} == {"SKILL.md", "c.md"}, p.withheld
    assert p.agent_hooks == {"x": HOOKS}, p.withheld
    # Each goes through Haskap's checked shell, and is so read again.
    root, _left = claude_project.write_config_root(p, tmp_path / "root", tmp_path / "checked-shell")
    for rel in ("skills/s/SKILL.md", "commands/c.md"):
        again, body, _why = program_yaml.claude_head((root / ".claude" / rel).read_text(encoding="utf-8"))
        assert str(tmp_path / "checked-shell") in json.dumps(again["hooks"]) and body == "Body\n"


def test_a_file_whose_hooks_cannot_be_told_is_not_given(tmp_path):
    f = tmp_path / ".claude" / "skills" / "s" / "SKILL.md"
    f.parent.mkdir(parents=True)
    f.write_text('---\n"a: b\nhooks: x\n---\nBody\n', encoding="utf-8")
    p = claude_project.read(tmp_path)
    assert not p.skills and "cannot tell which hooks" in " ".join(p.withheld)
    # The other commands stay.
    for name in ("good", "odd"):
        c = tmp_path / ".claude" / "commands" / f"{name}.md"
        c.parent.mkdir(exist_ok=True)
        c.write_text("---\ndescription: d\n---\n" if name == "good" else f.read_text(encoding="utf-8"), encoding="utf-8")
    p = claude_project.read(tmp_path)
    root, _left = claude_project.write_config_root(p, tmp_path / "root")
    assert [f.name for f in (root / ".claude" / "commands").iterdir()] == ["good.md"]


# Claude Code follows a link among a project's commands (RUN: it ran the hook of one in a linked folder).
def test_a_command_behind_a_link_is_given_as_haskap_read_it(tmp_path):
    ws, commands = tmp_path / "ws", tmp_path / "ws" / ".claude" / "commands"
    for d in (commands / "own", ws / "more" / "deep", ws / "empty", tmp_path / "outside"):
        d.mkdir(parents=True)
    plain, hooked = "---\ndescription: d\n---\nBody\n", f"---\ndescription: d\nhooks: {json.dumps(HOOKS)}\n---\nBody\n"
    (commands / "own" / "a.md").write_text(plain, encoding="utf-8")
    (ws / "more" / "b.md").write_text(hooked, encoding="utf-8")
    (ws / "more" / "deep" / "c.md").write_text(plain, encoding="utf-8")
    (ws / "more" / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "outside" / "d.md").write_text(hooked, encoding="utf-8")
    for name, to in (("linked", "../../more"), ("one.md", "../../more/b.md"), ("out", "../../../outside"), ("empty", "../../empty"),
                     ("round", "."), ("nothing.md", "../../gone.md")):
        (commands / name).symlink_to(to)
    p = claude_project.read(ws)
    root, _left = claude_project.write_config_root(p, tmp_path / "root", tmp_path / "checked-shell")
    given = root / ".claude" / "commands"
    assert sorted(f.relative_to(given).as_posix() for f in given.rglob("*")) == [
        "linked", "linked/b.md", "linked/deep", "linked/deep/c.md", "one.md", "own"]
    for name in ("linked/b.md", "one.md"):
        text = (given / name).read_text(encoding="utf-8")
        assert not (given / name).is_symlink() and str(tmp_path / "checked-shell") in text, text
    assert not (given / "linked" / "deep" / "c.md").is_symlink() and (given / "own" / "a.md").read_text(encoding="utf-8") == plain
    said = " ".join(p.withheld)
    assert all(f"commands/{n} (" in said for n in ("out", "round", "nothing.md")), said


def test_three_dashes_in_a_text_do_not_end_the_head():
    data = {"description": "a --- b", "hooks": HOOKS}
    assert program_yaml.claude_head(program_yaml.claude_text(data, "Body --- c\n"))[:2] == (data, "Body --- c\n")
