# tests/haskap_agents/test_opening.py
# Purpose: Haskap's own first message of New agent and New workflow
#   (harness.haskap_agents.opening): assembled from the catalog and the names of the repository's
#   files with no model call, saying what Haskap can make with three suggestions; naming the skill
#   pack chosen in the Catalog, its suggestions using it; kept as the conversation's first message
#   (a Haskap message) when the person replies, and told to Haskap with the pack; and in the
#   person's language, from the server catalogue (German and Japanese here), still with no model.
# Used by: pytest. Packs are installed for the test only (tests/support/skill_packs.py); no model
#   or provider is contacted (a session opener that fails is in place throughout).

from __future__ import annotations

import pytest

from harness.entries import install
from harness.haskap_agents import hosting, opening, planner
from harness.haskap_agents.conversation import AgentError
from harness.subscription import broker
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.support.skill_packs import install_packs

REAL_OPEN = hosting.open_session
LEAD = ("A workflow is a set of steps you can run again. Each step is a project from the "
        "catalog, a skill pack, or one of your own agents.")


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("the opening made a model request")

    monkeypatch.setattr(broker, "session", refuse)
    monkeypatch.setattr(hosting, "open_session", refuse)


@pytest.fixture
def packs(monkeypatch, tmp_path):
    return install_packs(monkeypatch, tmp_path, {
        "slidev": {"slidev": "# Slidev\n"}, "trail-of-bits-skills": {"differential-review": "# R\n"},
        "premortem": {"premortem": "# P\n"}})


# The packs above with a pack of two skills (Modern Web Guidance), for the tests of a chosen pack.
def _with_two_skills(monkeypatch, tmp_path):
    install_packs(monkeypatch, tmp_path / "two", {
        "slidev": {"slidev": "# Slidev\n"}, "premortem": {"premortem": "# P\n"},
        "modern-web-guidance": {"modern-web-guidance": "# M\n", "chrome-extensions": "# C\n"}})


# New agent, nothing installed: what Haskap can make, that packs give skills once installed, and
# three suggestions that need no pack.
def test_new_agent_with_no_pack_installed(monkeypatch, tmp_path):
    install_packs(monkeypatch, tmp_path, {})
    o = opening.assemble("agent")
    assert o["text"].startswith("I'm Haskap. I can make an agent for a job you do often.")
    assert "skills from skill packs you install from the Catalog" in o["text"] and "pick one" not in o["text"]
    assert len(o["suggestions"]) == 3 and o["pack"] is None
    assert all(s["label"] and s["request"].startswith("Make an agent") for s in o["suggestions"])


# The opening is one scripted message: the lead, what an agent or workflow has, how making one
# goes, and the three examples written into it as a list, last.
@pytest.mark.parametrize("kind,has", [("agent", "@mention it in any conversation"),
                                      ("workflow", "shown as a graph")])
def test_the_opening_is_one_message_with_its_examples_written_in(packs, kind, has):
    o = opening.assemble(kind)
    t = o["text"]
    assert has in t and "**What you get:**" in t and "**How it goes:**" in t
    examples = t.split("**For example**\n", 1)[1].splitlines()
    assert examples == [f"- {s['request']}" for s in o["suggestions"]] and len(examples) == 3


# New agent with packs installed: it names two of them with what each is for, and suggests agents
# that use them; a repository whose files say "slides" puts Slidev first.
def test_new_agent_names_installed_packs_that_fit_the_repository(packs, tmp_path):
    repo = tmp_path / "talks"
    repo.mkdir()
    (repo / "slides.md").write_text("# Talk\n", encoding="utf-8")
    o = opening.assemble("agent", repo=repo)
    assert "slides" in o["signals"]
    assert o["text"].startswith("I'm Haskap. I can make an agent for a job you do often.")
    assert "skills from your installed packs, such as Slidev or " in o["text"]
    first = o["suggestions"][0]
    assert first == {"label": "Make developer slides",
                     "request": "Make an agent that uses Slidev to make developer slides."}
    assert len(o["suggestions"]) == 3
    # A code repository: the security review pack comes before slides.
    code = tmp_path / "app"
    code.mkdir()
    (code / "main.py").write_text("print(1)\n", encoding="utf-8")
    o = opening.assemble("agent", repo=code)
    assert o["suggestions"][0]["request"] == ("Make an agent that reviews my changes for security "
                                              "problems, with Trail of Bits Skills.")


# Opened from a pack's "Make an agent with it": the opening names the pack and every suggestion
# uses it; one not installed says Haskap asks first.
def test_new_agent_from_a_pack_names_it(packs, monkeypatch, tmp_path):
    _with_two_skills(monkeypatch, tmp_path)
    o = opening.assemble("agent", pack="modern-web-guidance", repo=None)
    assert o["text"].startswith("I'm Haskap. I can make an agent that uses Modern Web Guidance.")
    assert o["pack"] == {"id": "modern-web-guidance", "name": "Modern Web Guidance",
                         "installed": True,
                         "skills": ["modern-web-guidance", "chrome-extensions"]}
    assert all("Modern Web Guidance" in s["request"] for s in o["suggestions"]), o["suggestions"]
    assert o["suggestions"][0]["label"] == "Modern web guidance"
    # A pack of one skill still gives three suggestions, each using it.
    one = opening.assemble("agent", pack="premortem", repo=None)
    assert len(one["suggestions"]) == 3 and all("Premortem" in s["request"] for s in one["suggestions"])
    gone = opening.assemble("agent", pack="pm-skills")
    assert "PM Skills isn't installed yet, so I'll ask before using it." in gone["text"]
    # A pack with no skills an agent can carry says it fits a workflow better.
    marp = opening.assemble("agent", pack="marp")
    assert marp["text"].startswith("I'm Haskap. Marp runs as a catalog entry and has no skills an agent can carry")


# New workflow: what a workflow is, the installed entries, and three suggestions each chaining two
# entries; opened from a pack's "Add to a workflow", every suggestion uses the pack. (Only the
# packs above are installed: an entry this computer has installed would come first.)
def test_new_workflow_chains_entries_and_names_the_chosen_pack(packs, monkeypatch):
    only_packs = install.installed
    monkeypatch.setattr(install, "installed",
                        lambda e: only_packs(e) if e.manifest.pack is not None else None)
    o = opening.assemble("workflow")
    assert o["text"].startswith("I'm Haskap. " + LEAD) and len(o["suggestions"]) == 3
    # Hand-written examples, each a real sentence.
    says = [s["request"] for s in o["suggestions"]]
    assert "Measure how good my tests are with mutmut, then write up what to improve." in says, says
    assert all(s["request"].endswith(".") and "?" not in s["request"] for s in o["suggestions"])
    p = opening.assemble("workflow", pack="slidev")
    assert p["text"].startswith("I'm Haskap. " + LEAD + " I'll build it around Slidev, to make developer slides.")
    assert all("Slidev" in s["request"] for s in p["suggestions"]), p["suggestions"]


def test_only_new_agent_and_new_workflow_open_and_only_with_a_skill_pack():
    with pytest.raises(ValueError):
        opening.assemble("task")
    with pytest.raises(ValueError):
        opening.assemble("agent", pack="gitleaks")


# The repository's signals come from its file and folder names only, at most SCAN_MOST of them.
def test_repository_signals_read_names_only(tmp_path):
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text("\\documentclass{article}", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.py").write_text("", encoding="utf-8")
    assert opening.repo_signals(tmp_path) == {"paper"}
    assert opening.repo_signals(None) == set() and opening.repo_signals(tmp_path / "gone") == set()


# Replied to, the opening is the conversation's first message, Haskap's (never the person's), and
# Haskap is told it and the chosen pack with its skills; a pack is only for New agent or workflow.
def test_the_opening_is_kept_as_haskaps_first_message(packs, tmp_path, monkeypatch):
    o = opening.assemble("agent", pack="premortem")
    conv = planner.create(o["suggestions"][0]["request"], CLAUDE, root=tmp_path, intent="agent",
                          pack="premortem", opening=o["text"])
    msgs = conv.doc["messages"]
    assert [m["who"] for m in msgs] == ["planner", "person"]
    assert msgs[0]["text"] == o["text"] and msgs[0]["opening"] is True
    assert msgs[1]["text"] == o["suggestions"][0]["request"]
    op, made = opener([[("text", "What should it check?")]])
    # Now the person has replied: Haskap's first turn is a model request, as any is.
    monkeypatch.setattr(hosting, "open_session", REAL_OPEN)
    planner.first_turn(conv, op)
    told = made[0].texts[0]
    assert "The person chose the skill pack Premortem (entry premortem)" in told
    assert "Its skills: premortem." in told and o["text"] in told
    with pytest.raises(AgentError):
        planner.create("x", CLAUDE, root=tmp_path, pack="premortem")
    with pytest.raises(AgentError):
        planner.create("x", CLAUDE, root=tmp_path, intent="agent", pack="gitleaks")
    # New workflow is something a conversation starts for.
    w = planner.create("A workflow", CLAUDE, root=tmp_path, intent="workflow")
    assert w.doc["intent"] == "workflow" and "opening" not in w.doc


# The opening is in the person's language, still with no model call: each sentence, label and
# example from the server catalogue of the language in force (here a temporary one, German and
# Japanese), a sentence with no translation in English, the pack's name as it is; English is
# unchanged with no catalogue.
@pytest.mark.parametrize("code,said", [
    ("de", {"I'm Haskap.": "Ich bin Haskap.",
            "I can make an agent that uses {name}. It carries skills such as {skills}.":
                "Ich kann einen Agenten erstellen, der {name} nutzt. Er bringt Skills wie {skills} "
                "mit.",
            "{names} and {last}": "{names} und {last}",
            "**For example**": "**Zum Beispiel**",
            "Before I share my work": "Bevor ich meine Arbeit teile",
            "Make an agent that uses {name} on my work before I share it and lists what to fix.":
                "Erstelle einen Agenten, der {name} auf meine Arbeit anwendet, bevor ich sie teile, "
                "und auflistet, was zu beheben ist.",
            "A workflow is a set of steps you can run again. Each step is a project from the "
            "catalog, a skill pack, or one of your own agents.":
                "Ein Workflow ist eine Folge von Schritten, die du erneut ausführen kannst. Jeder "
                "Schritt ist ein Projekt aus dem Katalog, ein Skill-Paket oder einer deiner eigenen "
                "Agenten.",
            "I'll build it around {name}, to {outcome}.": "Ich baue ihn um {name} herum, für: "
                                                          "{outcome}."}),
    ("ja", {"I'm Haskap.": "Haskap です。",
            "I can make an agent that uses {name}. It carries skills such as {skills}.":
                "{name} を使うエージェントを作れます。{skills} などのスキルを備えます。",
            "{names} and {last}": "{names} と {last}",
            "**For example**": "**例**",
            "Before I share my work": "作業を共有する前に",
            "Make an agent that uses {name} on my work before I share it and lists what to fix.":
                "共有する前に {name} を自分の作業に使い、直すべき点を一覧にするエージェントを作ってください。",
            "A workflow is a set of steps you can run again. Each step is a project from the "
            "catalog, a skill pack, or one of your own agents.":
                "ワークフローは、何度でも実行できる一連のステップです。各ステップは、カタログのプロジェクト、"
                "スキルパック、またはあなた自身のエージェントのいずれかです。",
            "I'll build it around {name}, to {outcome}.": "{name} を中心に、「{outcome}」のための"
                                                          "ワークフローを組み立てます。"}),
])
def test_the_opening_is_in_the_persons_language(packs, tmp_path, monkeypatch, code, said):
    import json

    from harness.runtime import language, private_json
    from harness.ui import words

    _with_two_skills(monkeypatch, tmp_path)
    english = opening.assemble("agent", pack="modern-web-guidance")
    folder = tmp_path / "server"
    folder.mkdir()
    (folder / f"{code}.json").write_text(json.dumps(said, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", folder)
    # (No catalog catalogue: the entries' outcomes stay their English, as this test expects.)
    monkeypatch.setattr(words, "CATALOG", tmp_path / "no-catalog")
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()
    try:
        language.save(code)
        o = opening.assemble("agent", pack="modern-web-guidance")
        one = opening.assemble("agent", pack="premortem")
        w = opening.assemble("workflow", pack="slidev")
    finally:
        words._SERVER_CACHE.clear()
    skills = said["{names} and {last}"].format(names="modern-web-guidance", last="chrome-extensions")
    assert o["text"].startswith(said["I'm Haskap."] + ("" if code == "ja" else " ")
                                + said["I can make an agent that uses {name}. It carries skills "
                                       "such as {skills}."].format(name="Modern Web Guidance",
                                                                   skills=skills))
    assert said["**For example**"] + "\n" in o["text"]
    assert {"label": said["Before I share my work"],
            "request": said["Make an agent that uses {name} on my work before I share it and "
                            "lists what to fix."].format(name="Premortem")} in one["suggestions"]
    # (A sentence the catalogue does not translate stays English.)
    assert "**How it goes:**" in o["text"]
    assert w["text"].startswith(said["I'm Haskap."])
    assert said["I'll build it around {name}, to {outcome}."].format(
        name="Slidev", outcome="make developer slides") in w["text"]
    # The suggestions differ only in their words: the same entries, as many.
    assert len(o["suggestions"]) == len(english["suggestions"]) == 3
