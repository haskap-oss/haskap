# harness/entries/overlaps.py
# Purpose: The needs more than one catalog entry serves, chosen by hand: an entry's manifest names
#   the ones it serves (choose.for) with what tells it apart from the others that do, so Haskap can
#   choose between entries whose summaries read alike (Strix and ARTEX both test a running app).
# Used by: harness.entries.manifest (the closed set choose.for is checked against),
#   harness.haskap_agents.entry_choice (what the planner compares), tests/entries/test_choose_facts.py
#   (every entry has its facts, or is named there as one with nothing like it).

from __future__ import annotations

# Each need, and what a person asks for when they have it (read by a model: English).
NEEDS: dict[str, str] = {
    "change-code": "make a change to a project's code",
    "build-by-method": "plan a change and build it by a method",
    "review-change": "review a change to code",
    "agent-team": "put several agents on one task",
    "design-interface": "design or polish an app's interface",
    "use-browser": "do or test something in a browser",
    "video-from-code": "make a video from code",
    "edit-footage": "edit recorded video",
    "slides": "make slides",
    "diagram": "draw a diagram",
    "design-print": "design a poster, flyer or printed page",
    "office-file": "make a Word, PowerPoint or PDF file",
    "site-reach": "make a site convert or be found",
    "make-game": "make a game",
    "model-3d": "make something in 3D",
    "answer-question": "answer a question from sources",
    "write-paper": "write or check a scientific paper",
    "run-experiments": "improve a result by experiments",
    "product-work": "do a product manager's work",
    "critique-plan": "find what is wrong with a plan",
    "read-documents": "read or convert documents",
    "ask-data": "answer a question from data",
    "code-security": "find security bugs in source code",
    "dependency-security": "find risks in a project's dependencies",
    "find-secrets": "find leaked secrets",
    "app-security": "attack-test a running app",
    "check-writing": "check docs and their writing",
    "check-pages": "check web pages",
}


# Returns: The entries of ``manifests`` ({id: manifest}) that serve a need ``m`` serves too, in
#   catalog order, without ``m`` itself; [] for an entry with nothing like it.
def near(m, manifests: dict) -> list[str]:
    mine = set(m.choose.needs) if m.choose is not None else set()
    return [i for i, x in manifests.items()
            if i != m.id and x.choose is not None and mine & set(x.choose.needs)]
