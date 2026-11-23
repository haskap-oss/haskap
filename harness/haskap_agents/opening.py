# harness/haskap_agents/opening.py
# Purpose: Haskap's own first message of New agent and New workflow (Agents and workflows, or a
#   skill pack's "Make an agent with it" and "Add to a workflow" in the Catalog): what Haskap can
#   make, what an agent or workflow has and how making one goes, and three examples fitted to the
#   installed skill packs, catalog entries and the person's repository, all in one scripted
#   message (``text``). Assembled here from real data, with no model call, so it shows at once and
#   costs nothing. The page draws it as Haskap's first message in an ordinary conversation; the
#   person replies, and the conversation goes on as any. ``suggestions`` stay in the answer for
#   callers that offer them; the page writes them into the message instead.
# Used by: harness.ui.agents_routes (GET /api/agents/opening; POST /api/agents/planner keeps it as
#   the conversation's first message, harness.haskap_agents.planner.create), page/new_planner.js,
#   tests/haskap_agents/test_opening.py.
#
# Which entries fit the repository is read from the names of its files (its top folder and the
# folders in it, at most SCAN_MOST names): a few plain signals (code, web, Python, a paper, slides,
# data, a game, 3D, infrastructure), matched against each entry's shelf and group in the catalog
# (harness.entries.shelves) and a few words of its manifest. Nothing in the repository is opened
# or read beyond its names, and nothing is sent anywhere.

from __future__ import annotations

import os
import re
from pathlib import Path

from harness.haskap_agents import catalog_view

# What can be opened: New agent, New workflow.
KINDS = ("agent", "workflow")
# The most file and folder names read from a repository.
SCAN_MOST = 400
# Folders never looked into.
_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target"}

# A file's signals, by its suffix (lower case) and by its whole name.
_BY_SUFFIX = {
    ".py": {"code", "python"}, ".ipynb": {"code", "data"},
    ".js": {"code", "web"}, ".mjs": {"code", "web"}, ".ts": {"code", "web"},
    ".tsx": {"code", "web"}, ".jsx": {"code", "web"}, ".vue": {"code", "web"},
    ".svelte": {"code", "web"}, ".html": {"web"}, ".css": {"web"}, ".scss": {"web"},
    ".go": {"code"}, ".rs": {"code"}, ".java": {"code"}, ".kt": {"code"}, ".c": {"code"},
    ".cpp": {"code"}, ".h": {"code"}, ".rb": {"code"}, ".php": {"code", "web"},
    ".cs": {"code"}, ".swift": {"code"},
    ".tex": {"paper"}, ".bib": {"paper"},
    ".csv": {"data"}, ".parquet": {"data"}, ".xlsx": {"data"}, ".sqlite": {"data"},
    ".gd": {"game", "code"}, ".godot": {"game"}, ".unity": {"game"},
    ".stl": {"3d"}, ".step": {"3d"}, ".stp": {"3d"}, ".scad": {"3d"}, ".blend": {"3d"},
    ".tf": {"infra"}, ".pptx": {"slides"}, ".key": {"slides"},
    ".mp4": {"video"}, ".mov": {"video"}, ".wav": {"audio"}, ".mp3": {"audio"},
}
_BY_NAME = {"package.json": {"code", "web"}, "pyproject.toml": {"code", "python"},
            "requirements.txt": {"code", "python"}, "dockerfile": {"infra"},
            "docker-compose.yml": {"infra"}, "slides.md": {"slides"},
            "project.godot": {"game"}, "chart.yaml": {"infra"}, "mkdocs.yml": {"docs"}}
# A folder's signals, by its name.
_BY_FOLDER = {"docs": {"docs"}, ".github": {"infra"}, "k8s": {"infra"}, "helm": {"infra"},
              "terraform": {"infra"}, "notebooks": {"data"}, "data": {"data"},
              "slides": {"slides"}, "paper": {"paper"}, "assets": {"game"}}

# The signals an entry fits, by its shelf and group (harness.entries.shelves).
_BY_GROUP = {
    ("software", "coding-agents"): {"code"}, ("software", "skills"): {"code"},
    ("software", "teams"): {"code"}, ("software", "testing"): {"code", "web"},
    ("content", "video"): {"video"}, ("content", "audio"): {"audio"},
    ("content", "slides"): {"slides"}, ("content", "diagrams"): {"docs"},
    ("content", "design-copy"): {"web", "docs"},
    ("games", "games"): {"game"}, ("games", "3d"): {"3d"},
    ("research", "answer"): {"paper"}, ("research", "write"): {"paper"},
    ("research", "experiment"): {"data", "python"}, ("research", "plans"): set(),
    ("docs", "documents"): {"docs"}, ("docs", "data"): {"data"},
    ("secure", "code"): {"code"}, ("secure", "dependencies"): {"code"},
    ("secure", "apps"): {"web"}, ("quality", "docs"): {"docs"}, ("quality", "pages"): {"web"},
    ("quality", "lint"): {"code"},
}
# More signals an entry fits, by words of its name, outcome and summary.
_BY_WORDS = ((re.compile(r"kubernetes|terraform|\bci\b|devops|deploy", re.IGNORECASE), {"infra"}),
             (re.compile(r"interface|\bui\b|front ?end|landing page|website|\bsite\b", re.IGNORECASE),
              {"web"}),
             (re.compile(r"python", re.IGNORECASE), {"python"}))
# A pack's group in a word or two, for "like Slidev (slides)".
_GROUP_WORDS = {
    "coding-agents": "coding", "skills": "coding", "teams": "coding", "testing": "testing",
    "video": "video", "audio": "music and voice", "slides": "slides", "diagrams": "diagrams",
    "design-copy": "design and copy", "games": "games", "3d": "3D models",
    "answer": "research", "write": "science writing", "experiment": "experiments",
    "plans": "plan reviews", "documents": "documents", "data": "data",
    "code": "security review", "dependencies": "dependency checks", "apps": "app security",
    "docs": "docs review", "pages": "page review", "lint": "code linting"}
# Hand-written examples, so each reads as a real sentence. For New agent: one per skill pack
#   (by its entry id), used when that pack is installed (or chosen).
_AGENT_SAYS = {
    "devops-skills": "Make an agent that writes my Kubernetes, Terraform or CI setup, with Cloud "
                     "and DevOps Skills.",
    "ui-ux-pro-max": "Make an agent that makes my app look professional, with UI/UX Pro Max.",
    "superpowers": "Make an agent that plans a change, then builds it test-first, with "
                   "Superpowers.",
    "trail-of-bits-skills": "Make an agent that reviews my changes for security problems, with "
                            "Trail of Bits Skills.",
    "anthropic-skills": "Make an agent that drafts documents, slides and spreadsheets, with "
                        "Anthropic Skills.",
    "scientific-skills": "Make an agent that critiques a paper's method and evidence, with "
                         "Scientific Skills.",
    "marketing-skills": "Make an agent that writes landing page copy and checks my SEO, with "
                        "Marketing Skills.",
}
# For New workflow: (the entries it uses, the example), used when every entry it names is listed,
#   those whose entries are all installed first.
_WORKFLOW_SAYS = (
    (("superpowers", "gitleaks"), ("Build a fix with Superpowers, scan it for secrets with "
                                   "gitleaks, then ask me.")),
    (("devops-skills", "guarddog"), ("Write my Kubernetes, Terraform or CI setup with Cloud and "
                                     "DevOps Skills, then check it with GuardDog.")),
    (("mutmut",), "Measure how good my tests are with mutmut, then write up what to improve."),
    (("gpt-researcher",), "Turn a research question into a cited report with GPT Researcher."),
    (("slidev",), "Turn my notes into a slide deck with Slidev, then check that it reads well."),
)
# Requests that need no pack, for when the installed ones are too few.
_PLAIN_AGENT = (("Review my changes", ("Make an agent that reviews my changes before I share them "
                 "and lists what to fix.")),
                ("Write the changelog", ("Make an agent that writes the changelog from my "
                 "commits.")),
                ("Explain my code", ("Make an agent that explains a part of my code in plain "
                 "words.")))


# Returns: The signals of the repository at ``root`` (a set of words such as "code", "web",
#   "paper"), from the names of its files and folders only: its top folder and the folders in
#   it, at most SCAN_MOST names. An empty set when there is no repository or it cannot be read.
def repo_signals(root: Path | str | None) -> set[str]:
    if not root:
        return set()
    top = Path(root)
    out: set[str] = set()
    seen = 0
    folders = [top]
    for depth in range(2):
        later = []
        for d in folders:
            try:
                names = sorted(os.scandir(d), key=lambda x: x.name)
            except OSError:
                continue
            for x in names:
                seen += 1
                if seen > SCAN_MOST:
                    return out
                low = x.name.lower()
                try:
                    is_dir = x.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    out |= _BY_FOLDER.get(low, set())
                    if low == ".github" or (low not in _SKIP and not low.startswith(".")):
                        later.append(Path(x.path))
                    continue
                out |= _BY_NAME.get(low, set()) | _BY_SUFFIX.get(Path(low).suffix, set())
        if depth == 0:
            folders = later
    return out


# Returns: The signals catalog entry manifest ``m`` fits (its shelf and group, and a few words).
def _fits(m) -> set[str]:
    got = set(_BY_GROUP.get((m.shelf, m.group or ""), set()))
    words = " ".join((m.name, m.outcome or "", m.summary or ""))
    for rx, tags in _BY_WORDS:
        if rx.search(words):
            got |= tags
    return got


# Returns: The outcome of manifest ``m`` as words that follow "to": its first clause, lower case
#   first ("Write a PRD; plan my product" -> "write a PRD").
def _to(m) -> str:
    o = (m.outcome or m.name).split(";")[0].strip().rstrip(".")
    return o[:1].lower() + o[1:]


# Returns: A skill's name in words: "red-team-review" -> "Red team review".
def _skill_words(name: str) -> str:
    w = name.replace("-", " ").strip()
    return w[:1].upper() + w[1:]


# Returns: One entry as the opening knows it: {"id", "name", "kind", "group" (in words),
#   "skills" (the names its manifest offers), "installed", "fits" (how many of ``signals`` it
#   fits), "outcome" (as words after "to"), "check" (its first entry point that acts as a
#   check, or "")}.
def _row(e, signals: set[str]) -> dict:
    m = e.manifest
    return {"id": m.id, "name": m.name, "kind": m.kind,
            "group": _GROUP_WORDS.get(m.group or "", ""),
            "skills": [s.name for s in (m.pack.skills if m.pack else ())],
            "installed": catalog_view.pack_installed(e), "fits": len(_fits(m) & signals),
            "outcome": _to(m),
            "check": next((p.id for p in m.entry_points if p.check is not None), "")}


# Returns: Every listed entry as _row gives it, best first: installed before not, then the most
#   signals of the repository fitted, then the most GitHub stars (the Catalog's own order,
#   harness.entries.stars.order).
def _ranked(signals: set[str]) -> list[dict]:
    from harness.entries import registry, stars

    rows = {i: _row(e, signals) for i, e in registry.entries().items()}
    starred = stars.order(rows)
    pos = {i: n for n, i in enumerate(starred)}
    return sorted(rows.values(), key=lambda r: (not r["installed"], -r["fits"], pos[r["id"]]))


# Returns: "A", "A or B", "A, B or C" (``word`` "and": "A and B").
def _or(xs: list[str], word: str = "or") -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + f" {word} " + xs[-1]


# Returns: How a pack is named in a list: "Slidev (slides)".
def _named(r: dict) -> str:
    return f"{r['name']} ({r['group']})" if r["group"] else r["name"]


# Returns: Up to three suggestions [{"label", "request"}], the first ``rows`` that are not None.
def _three(*rows) -> list[dict]:
    out, seen = [], set()
    for r in rows:
        if r and r["request"] not in seen:
            seen.add(r["request"])
            out.append(r)
        if len(out) == 3:
            break
    return out


# Returns: An example agent for installed pack ``r``: its hand-written line, else "Make an agent
#   that uses <pack> to <what it is for>." (just "uses <pack>" when that is not a plain doing).
def _says(r: dict) -> str:
    if r["id"] in _AGENT_SAYS:
        return _AGENT_SAYS[r["id"]]
    to = r["outcome"]
    return (f"Make an agent that uses {r['name']}." if "?" in to or not to
            else f"Make an agent that uses {r['name']} to {to}.")


# Returns: The opening of New agent: what Haskap can make, with the installed packs that fit
#   (``pack``: the one chosen in the Catalog), and three suggestions.
def _agent(rows: list[dict], pack: dict | None, place: str) -> tuple[str, list[dict]]:
    carry = [r for r in rows if r["kind"] == "skill-pack" and r["skills"] and r["installed"]]
    if pack is not None:
        name, to = pack["name"], pack["outcome"]
        # Requests around the chosen pack, for when its skills are too few for three.
        around = ({"label": f"For {place}", "request": f"Make an agent to {to} for {place}, "
                   f"using {name}."},
                  {"label": "Before I share my work", "request": f"Make an agent that uses {name} "
                   "on my work before I share it and lists what to fix."},
                  {"label": "In plain words", "request": f"Make an agent that uses {name} and "
                   "explains what it finds in plain words."})
        if not pack["skills"]:
            text = (f"{name} runs as a catalog entry and has no skills an agent can carry, so it "
                    "fits a workflow better. Tell me what you need, or pick one:")
            return text, _three({"label": f"{to[:1].upper()}{to[1:]}",
                                 "request": f"Make an agent to {to}, using {name}."}, *around)
        skills = pack["skills"]
        text = (f"I can make an agent that uses {pack['name']}. It carries "
                + (f"its {skills[0]} skill" if len(skills) == 1 else
                   f"skills such as {_or(skills[:3], 'and')}")
                + (". " if pack["installed"] else
                   f". {pack['name']} isn't installed yet, so I'll ask before using it. ")
                + "Tell me what it should do, or pick one:")
        other = next((r for r in carry if r["id"] != pack["id"] and r["fits"]), None)
        return text, _three(
            *({"label": _skill_words(s), "request": f"Make an agent that uses the {s} skill from "
               f"{name} to {to}."} for s in skills[:3]),
            around[0],
            {"label": f"With {other['name']} too", "request": f"Make an agent that uses "
             f"{name} and {other['name']} together."} if other else None,
            *around[1:])
    text = "I can make an agent for a job you do often."
    return text, _three(
        *({"label": f"{r['outcome'][:1].upper()}{r['outcome'][1:]}", "request": _says(r)}
          for r in carry[:3]),
        *({"label": label, "request": req} for label, req in _PLAIN_AGENT))


# Returns: The opening of New workflow: what a workflow is, with the installed entries that fit
#   (``pack``: the one chosen in the Catalog), and three suggestions, each two entries chained.
def _workflow(rows: list[dict], pack: dict | None) -> tuple[str, list[dict]]:
    work = [r for r in rows if not r["check"] and r["kind"] not in ("host-agent",)]
    checks = [r for r in rows if r["check"]]

    def chain(a: dict | None, b: dict | None) -> dict | None:
        if not a or not b or a["id"] == b["id"]:
            return None
        then = (f"then check it with {b['name']}" if b["check"]
                else f"then run {b['name']}" if "?" in b["outcome"]
                else f"then {b['outcome']} with {b['name']}")
        first = (f"Run {a['name']}" if "?" in a["outcome"]
                 else f"{a['outcome'][:1].upper()}{a['outcome'][1:]} with {a['name']}")
        return {"label": f"{a['name']}, then {b['name']}", "request": f"{first}, {then}."}

    lead = ("A workflow is a set of steps you can run again. Each step is a project from the "
            "catalog, a skill pack, or one of your own agents.")
    if pack is not None:
        text = (f"{lead} I'll build it around {pack['name']}, to {pack['outcome']}."
                + ("" if pack["installed"] else
                   f" {pack['name']} isn't installed yet, so I'll ask before using it.")
                + " Tell me what it should do, or pick one:")
        others = [r for r in work if r["id"] != pack["id"]]
        return text, _three(
            chain(pack, checks[0] if checks else None),
            chain(others[0] if others else None, pack),
            chain(pack, others[1] if len(others) > 1 else None),
            chain(pack, checks[1] if len(checks) > 1 else None),
            chain(pack, others[2] if len(others) > 2 else None))
    listed = {r["id"]: r for r in rows}
    usable = [(ids, req) for ids, req in _WORKFLOW_SAYS if all(i in listed for i in ids)]
    usable.sort(key=lambda x: not all(listed[i]["installed"] for i in x[0]))
    return lead, _three(
        *({"label": listed[ids[0]]["name"], "request": req} for ids, req in usable),
        chain(work[0] if work else None, checks[0] if checks else None),
        chain(work[1] if len(work) > 1 else None, checks[1] if len(checks) > 1 else None))


# What an agent or a workflow is and how making one goes, said after the lead in every opening.
_CAN = {
    "agent": ("**What you get:** its own instructions for that job, the tools you allow, and "
              "skills from {packs}. Every run has Haskap's controls: its sandbox, a check before "
              "risky commands, your spending limit and your approval mode.\n\n"
              "**How it goes:** tell me what it should do. I'll ask what I need, then show you "
              "the agent. Nothing is kept until you press Save agent. After that you can "
              "@mention it in any conversation, or use it as a step in a workflow."),
    "workflow": ("**What you get:** the steps in order, shown as a graph; what it asks for each "
                 "time you use it (such as which repository, or the question); and checks "
                 "between steps. Every step runs with Haskap's controls: its sandbox, a check "
                 "before risky commands and your spending limit.\n\n"
                 "**How it goes:** tell me what it should do, what it starts from and what you "
                 "want at the end. I'll show you the workflow. Press Save workflow to keep it on "
                 "the Workflows tab. When you want to use it, tell me what to run it on, and "
                 "I'll make the plan. Nothing runs until you start that plan."),
}
# The closing of a lead written for clickable suggestions ("…, or pick one:").
_PICK = re.compile(r"\s*Tell me what (?:it should do|you need), or pick one:\s*$")


# Returns: Haskap's whole opening message (Markdown, as its conversation messages are): the
#   ``lead`` (what it can make here), what an agent or workflow has and how making one goes, and
#   the ``suggestions`` as examples written into the message, the person's to type or adapt.
def message(kind: str, lead: str, suggestions: list[dict], packs: list[str] | None = None) -> str:
    where = (f"your installed packs, such as {_or(packs[:2])}" if packs
             else "skill packs you install from the Catalog")
    parts = ["I'm Haskap. " + _PICK.sub("", lead).strip(), _CAN[kind].replace("{packs}", where)]
    if suggestions:
        parts.append("**For example**\n" + "\n".join(f"- {s['request']}" for s in suggestions))
    return "\n\n".join(parts)


# Assembles Haskap's opening of New agent or New workflow, with no model call.
# Inputs: ``kind`` "agent" or "workflow"; ``pack`` a skill pack's entry id chosen in the Catalog
#   ("" for none); ``repo`` the person's repository (its folder), whose file names say which
#   entries fit.
# Returns: {"kind", "text", "suggestions": [{"label", "request"}] (three), "pack": {"id",
#   "name", "installed", "skills"} or None, "signals": the repository's signals (sorted)}.
# Errors: ValueError for another kind, or a pack that is not a listed skill pack.
def assemble(kind: str, *, pack: str = "", repo: Path | str | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"New {kind!r} is not something Haskap opens")
    signals = repo_signals(repo)
    rows = _ranked(signals)
    chosen = None
    if pack:
        chosen = next((r for r in rows if r["id"] == pack and r["kind"] == "skill-pack"), None)
        if chosen is None:
            raise ValueError(f"{pack!r} is not a skill pack of the catalog")
    place = (Path(repo).resolve().name if repo else "") or "my project"
    lead, suggestions = (_agent(rows, chosen, place) if kind == "agent"
                         else _workflow(rows, chosen))
    packs = [r["name"] for r in rows
             if r["kind"] == "skill-pack" and r["skills"] and r["installed"]]
    return {"kind": kind, "text": message(kind, lead, suggestions, packs),
            "suggestions": suggestions,
            "pack": ({k: chosen[k] for k in ("id", "name", "installed", "skills")}
                     if chosen else None),
            "signals": sorted(signals)}
