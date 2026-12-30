# harness/haskap_agents/opening.py
# Purpose: Haskap's own first message of New agent and New workflow (Agents & workflows, or a
#   skill pack's "Make an agent with it" and "Add to a workflow" in the Catalog) and of New entry
#   (the Catalog's Custom tab; _entry): what Haskap can make, what an agent or workflow has and how making one goes, and three examples fitted to the
#   installed skill packs, catalog entries and the person's repository, all in one scripted
#   message (``text``). Assembled here from real data, with no model call, so it shows at once and
#   costs nothing. The page draws it as Haskap's first message in an ordinary conversation; the
#   person replies, and the conversation goes on as any. ``suggestions`` stay in the answer for
#   callers that offer them; the page writes them into the message instead. Every sentence of it,
#   the suggestions' labels and requests too, is in the person's language (harness.ui.words: each
#   a whole sentence, tr("English {placeholder}"), translated in the server catalogues; an
#   entry's outcome is the catalog's own words, harness.ui.words.catalog_text), still with no
#   model call. The conversation keeps it as shown; nothing reads it back as English.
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

from harness import experiments
from harness.haskap_agents import catalog_view
from harness.runtime import language
from harness.ui.words import N_, RTL, catalog_text, tr, tr_known

# What can be opened: New agent, New workflow, New entry.
KINDS = ("agent", "workflow", "entry")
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
# Hand-written examples, so each reads as a real sentence (English marked N_, shown with
#   tr_known in the person's language). For New agent: one per skill pack (by its entry id), used
#   when that pack is installed (or chosen).
_AGENT_SAYS = {
    "devops-skills": N_("Make an agent that writes my Kubernetes, Terraform or CI setup, with "
                        "Cloud and DevOps Skills."),
    "ui-ux-pro-max": N_("Make an agent that makes my app look professional, with UI/UX Pro Max."),
    "superpowers": N_("Make an agent that plans a change, then builds it test-first, with "
                      "Superpowers."),
    "trail-of-bits-skills": N_("Make an agent that reviews my changes for security problems, "
                               "with Trail of Bits Skills."),
    "anthropic-skills": N_("Make an agent that drafts documents, slides and spreadsheets, with "
                           "Anthropic Skills."),
    "scientific-skills": N_("Make an agent that critiques a paper's method and evidence, with "
                            "Scientific Skills."),
    "marketing-skills": N_("Make an agent that writes landing page copy and checks my SEO, with "
                           "Marketing Skills."),
}
# For New workflow: (the entries it uses, the example), used when every entry it names is listed,
#   those whose entries are all installed first.
_WORKFLOW_SAYS = (
    (("superpowers", "gitleaks"), N_("Build a fix with Superpowers, scan it for secrets with "
                                     "gitleaks, then ask me.")),
    (("devops-skills", "guarddog"), N_("Write my Kubernetes, Terraform or CI setup with Cloud and "
                                       "DevOps Skills, then check it with GuardDog.")),
    (("mutmut",), N_("Measure how good my tests are with mutmut, then write up what to "
                     "improve.")),
    (("gpt-researcher",), N_("Turn a research question into a cited report with GPT "
                             "Researcher.")),
    (("slidev",), N_("Turn my notes into a slide deck with Slidev, then check that it reads "
                     "well.")),
)
# Requests that need no pack, for when the installed ones are too few: (label, request).
_PLAIN_AGENT = ((N_("Review my changes"), N_("Make an agent that reviews my changes before I "
                                             "share them and lists what to fix.")),
                (N_("Write the changelog"), N_("Make an agent that writes the changelog from my "
                                               "commits.")),
                (N_("Explain my code"), N_("Make an agent that explains a part of my code in "
                                           "plain words.")))
# For New entry: a job that comes back and is done the same way each time, with a clear beginning and end
#   and no judgement in it (an agent does anything else better), that no entry of the catalog is, by the
#   repository's signals, the most telling first; the last for any repository, and for none.
_ENTRY_SAYS = (
    ("paper", N_("Check every draft for sources I cite but never list")),
    ("slides", N_("Put the speaker notes of each slide deck in one document")),
    ("audio", N_("Cut the silences out of every new recording")),
    ("video", N_("Save a picture of every scene in each new video")),
    ("web", N_("List the pictures my website no longer uses, before each release")),
    ("data", N_("Check every export for missing columns")),
    ("code", N_("Check every release for files that should not be in it")),
    ("", N_("Rename my scans by date and client")),
)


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


# Returns: (the outcome of manifest ``m`` as words inside a sentence, as a label): its first
#   clause in the person's language (harness.ui.words.catalog_text: the catalog's own words, the
#   name when it has none). In English the first letter is lowered inside a sentence and raised
#   for a label ("Write a PRD; plan my product" -> "write a PRD", "Write a PRD"); a translation
#   is kept as written.
def _to(m) -> tuple[str, str]:
    english = " ".join(str(m.outcome or "").split())
    shown = catalog_text(english) if english else str(m.name)
    o = re.split(r"[;；]", shown)[0].strip().rstrip(".。")
    if english and shown != english:
        return o, o
    return o[:1].lower() + o[1:], o[:1].upper() + o[1:]


# Returns: A skill's name in words: "red-team-review" -> "Red team review".
def _skill_words(name: str) -> str:
    w = name.replace("-", " ").strip()
    return w[:1].upper() + w[1:]


# Returns: One entry as the opening knows it: {"id", "name", "kind", "skills" (the names its
#   manifest offers), "installed", "fits" (how many of ``signals`` it fits), "outcome" (as words
#   inside a sentence, in the person's language), "label" (the outcome as a label), "asks"
#   (whether the outcome is a question, not a doing), "check" (its first entry point that acts as
#   a check, or "")}.
def _row(e, signals: set[str]) -> dict:
    m = e.manifest
    to, label = _to(m)
    # An own client whose agent mode gives skills (its pack) is offered as a pack is.
    return {"id": m.id, "name": m.name,
            "kind": "skill-pack" if m.pack is not None else m.kind,
            "skills": [s.name for s in (m.pack.skills if m.pack else ())],
            "installed": catalog_view.pack_installed(e), "fits": len(_fits(m) & signals),
            "outcome": to, "label": label, "asks": "?" in to or "？" in to,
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


# Returns: "A", "A or B", "A, B or C" in the person's language (``word`` "and": "A and B").
def _or(xs: list[str], word: str = "or") -> str:
    if len(xs) == 1:
        return xs[0]
    names = xs[0]
    for x in xs[1:-1]:
        names = tr("{names}, {name}", names=names, name=x)
    if word == "and":
        return tr("{names} and {last}", names=names, last=xs[-1])
    return tr("{names} or {last}", names=names, last=xs[-1])


# Returns: ``sentences`` as one paragraph: a space between two, none after a full-width stop
#   (Chinese and Japanese write none).
def _join(*sentences: str) -> str:
    out = ""
    for x in (x.strip() for x in sentences):
        if x:
            out = x if not out else out + ("" if out.endswith(("。", "！", "？")) else " ") + x
    return out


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
        return tr_known(_AGENT_SAYS[r["id"]])
    if r["asks"] or not r["outcome"]:
        return tr("Make an agent that uses {name}.", name=r["name"])
    return tr("Make an agent that uses {name} to {outcome}.", name=r["name"], outcome=r["outcome"])


# Returns: The sentence that a pack is not installed yet, so Haskap asks first ("" when it is).
def _not_installed(pack: dict) -> str:
    return "" if pack["installed"] else tr(
        "{name} isn't installed yet, so I'll ask before using it.", name=pack["name"])


# Returns: The opening of New agent: what Haskap can make, with the installed packs that fit
#   (``pack``: the one chosen in the Catalog), and three suggestions.
def _agent(rows: list[dict], pack: dict | None, place: str) -> tuple[str, list[dict]]:
    carry = [r for r in rows if r["kind"] == "skill-pack" and r["skills"] and r["installed"]]
    if pack is not None:
        name, to = pack["name"], pack["outcome"]
        # Requests around the chosen pack, for when its skills are too few for three.
        around = ({"label": tr("For {place}", place=place),
                   "request": tr("Make an agent to {outcome} for {place}, using {name}.",
                                 outcome=to, place=place, name=name)},
                  {"label": tr("Before I share my work"),
                   "request": tr("Make an agent that uses {name} on my work before I share it "
                                 "and lists what to fix.", name=name)},
                  {"label": tr("In plain words"),
                   "request": tr("Make an agent that uses {name} and explains what it finds in "
                                 "plain words.", name=name)})
        if not pack["skills"]:
            text = tr("{name} runs as a catalog entry and has no skills an agent can carry, so it "
                      "fits a workflow better.", name=name)
            return text, _three({"label": pack["label"],
                                 "request": tr("Make an agent to {outcome}, using {name}.",
                                               outcome=to, name=name)}, *around)
        skills = pack["skills"]
        carries = (tr("I can make an agent that uses {name}. It carries its {skill} skill.",
                      name=name, skill=skills[0]) if len(skills) == 1 else
                   tr("I can make an agent that uses {name}. It carries skills such as {skills}.",
                      name=name, skills=_or(skills[:3], "and")))
        text = _join(carries, _not_installed(pack))
        other = next((r for r in carry if r["id"] != pack["id"] and r["fits"]), None)
        return text, _three(
            *({"label": _skill_words(s),
               "request": tr("Make an agent that uses the {skill} skill from {name} to {outcome}.",
                             skill=s, name=name, outcome=to)} for s in skills[:3]),
            around[0],
            {"label": tr("With {name} too", name=other["name"]),
             "request": tr("Make an agent that uses {name} and {other} together.", name=name,
                           other=other["name"])} if other else None,
            *around[1:])
    text = tr("I can make an agent for a job you do often.")
    return text, _three(
        *({"label": r["label"], "request": _says(r)} for r in carry[:3]),
        *({"label": tr_known(label), "request": tr_known(req)} for label, req in _PLAIN_AGENT))


# Returns: The request of a workflow that runs entry ``a`` and then ``b`` (each row as _row gives
#   it): a runs (when its outcome is a question) or does its outcome with it; b checks the work
#   (a check), runs, or does its outcome.
def _chained(a: dict, b: dict) -> str:
    first, second = a["name"], b["name"]
    if a["asks"]:
        if b["check"]:
            return tr("Run {first}, then check it with {second}.", first=first, second=second)
        if b["asks"]:
            return tr("Run {first}, then run {second}.", first=first, second=second)
        return tr("Run {first}, then {outcome} with {second}.", first=first, second=second,
                  outcome=b["outcome"])
    if b["check"]:
        return tr("{outcome} with {first}, then check it with {second}.", outcome=a["label"],
                  first=first, second=second)
    if b["asks"]:
        return tr("{outcome} with {first}, then run {second}.", outcome=a["label"], first=first,
                  second=second)
    return tr("{outcome} with {first}, then {then} with {second}.", outcome=a["label"],
              first=first, then=b["outcome"], second=second)


# Returns: The opening of New workflow: what a workflow is, with the installed entries that fit
#   (``pack``: the one chosen in the Catalog), and three suggestions, each two entries chained.
def _workflow(rows: list[dict], pack: dict | None) -> tuple[str, list[dict]]:
    work = [r for r in rows if not r["check"] and r["kind"] not in ("host-agent",)]
    checks = [r for r in rows if r["check"]]

    def chain(a: dict | None, b: dict | None) -> dict | None:
        if not a or not b or a["id"] == b["id"]:
            return None
        return {"label": tr("{first}, then {second}", first=a["name"], second=b["name"]),
                "request": _chained(a, b)}

    lead = tr("A workflow is a set of steps you can run again. Each step is a project from the "
              "catalog, a skill pack, or one of your own agents.")
    if pack is not None:
        text = _join(lead, tr("I'll build it around {name}, to {outcome}.", name=pack["name"],
                              outcome=pack["outcome"]), _not_installed(pack))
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
        *({"label": listed[ids[0]]["name"], "request": tr_known(req)} for ids, req in usable),
        chain(work[0] if work else None, checks[0] if checks else None),
        chain(work[1] if len(work) > 1 else None, checks[1] if len(checks) > 1 else None))


# Returns: What an agent or a workflow is and how making one goes, said after the lead in every
#   opening, in the person's language; ``packs`` the installed packs to name (an agent's skills
#   come from them), [] for none.
def _can(kind: str, packs: list[str]) -> str:
    if kind == "workflow":
        return tr("**What you get:** the steps in order, shown as a graph; what it asks for each "
                  "time you use it (such as which repository, or the question); and checks "
                  "between steps. Every step runs with Haskap's controls: its sandbox, a check "
                  "before risky commands and your spending limit.") + "\n\n" + tr(
            "**How it goes:** tell me what it should do, what it starts from and what you want at "
            "the end. I'll show you the workflow. Press Save workflow to keep it on the Workflows "
            "tab. When you want to use it, tell me what to run it on, and I'll make the plan. "
            "Nothing runs until you start that plan.")
    get = (tr("**What you get:** its own instructions for that job, the tools you allow, and "
              "skills from your installed packs, such as {packs}. Every run has Haskap's "
              "controls: its sandbox, a check before risky commands, your spending limit and your "
              "approval mode.", packs=_or(packs[:2])) if packs else
           tr("**What you get:** its own instructions for that job, the tools you allow, and "
              "skills from skill packs you install from the Catalog. Every run has Haskap's "
              "controls: its sandbox, a check before risky commands, your spending limit and your "
              "approval mode."))
    return get + "\n\n" + tr(
        "**How it goes:** tell me what it should do. I'll ask what I need, then show you the "
        "agent. Nothing is kept until you press Save agent. After that you can @mention it in any "
        "conversation, or use it as a step in a workflow.")


# Returns: Haskap's whole opening message (Markdown, as its conversation messages are), in the
#   person's language: "I'm Haskap.", the ``lead`` (what it can make here), what an agent or
#   workflow has and how making one goes, and the ``suggestions`` as examples written into the
#   message, the person's to type or adapt.
def message(kind: str, lead: str, suggestions: list[dict], packs: list[str] | None = None) -> str:
    parts = [_join(tr("I'm Haskap."), lead), _can(kind, list(packs or []))]
    if suggestions:
        parts.append(tr("**For example**") + "\n"
                     + "\n".join(f"- {s['request']}" for s in suggestions))
    return "\n\n".join(parts)


# Returns: The opening of New entry (Markdown) and its two examples as suggestions: what the person
#   can give (a folder, a GitHub link, an idea), one example fitted to the repository's ``signals``
#   and one with a folder.
def _entry(signals: set[str]) -> tuple[str, list[dict]]:
    idea = tr_known(next(says for signal, says in _ENTRY_SAYS if not signal or signal in signals))
    # (Marked as left to right in a language that is not, or its "~/" would be drawn at the other end.)
    where = "\u2066~/tools/rename\u2069" if language.current() in RTL else "~/tools/rename"
    mine = tr("Use my script in {folder}", folder=where)
    text = "\n\n".join((
        tr("Which job should your entry do for you, the same way each time? Say it in your own words, or "
           "give me something to start from:"),
        "\n".join("- " + x for x in (
            tr("a folder on this computer with a program in it"), tr("a GitHub link"),
            tr("just an idea, and I’ll have an agent write it"))),
        tr("For example: *“{first}”*, or *“{second}”*.", first=idea, second=mine),
        tr("I’ll show you what it can access before anything uses it.")))
    return text, [{"label": x, "request": x} for x in (idea, mine)]


# Assembles Haskap's opening of New agent, New workflow or New entry, with no model call, in the
#   person's language (harness.ui.words: the language in force; the catalog's outcomes as
#   harness.ui.words.catalog_text gives them).
# Inputs: ``kind`` one of KINDS; ``pack`` a skill pack's entry id chosen in the Catalog
#   ("" for none); ``repo`` the person's repository (its folder), whose file names say which
#   entries fit.
# Returns: {"kind", "text", "suggestions": [{"label", "request"}] (three; two of New entry), "pack":
#   {"id", "name", "installed", "skills"} or None, "signals": the repository's signals (sorted)}.
# Errors: ValueError for another kind, a pack that is not a listed skill pack, or New entry while the
#   Experiments are off.
def assemble(kind: str, *, pack: str = "", repo: Path | str | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"New {kind!r} is not something Haskap opens")
    if kind == "entry" and not experiments.on():
        raise ValueError(experiments.refusal())
    signals = repo_signals(repo)
    if kind == "entry":
        if pack:
            raise ValueError("New entry does not start from a skill pack")
        text, suggestions = _entry(signals)
        return {"kind": kind, "text": text, "suggestions": suggestions, "pack": None,
                "signals": sorted(signals)}
    rows = _ranked(signals)
    chosen = None
    if pack:
        chosen = next((r for r in rows if r["id"] == pack and r["kind"] == "skill-pack"), None)
        if chosen is None:
            raise ValueError(f"{pack!r} is not a skill pack of the catalog")
    place = (Path(repo).resolve().name if repo else "") or tr("my project")
    lead, suggestions = (_agent(rows, chosen, place) if kind == "agent"
                         else _workflow(rows, chosen))
    packs = [r["name"] for r in rows
             if r["kind"] == "skill-pack" and r["skills"] and r["installed"]]
    return {"kind": kind, "text": message(kind, lead, suggestions, packs),
            "suggestions": suggestions,
            "pack": ({k: chosen[k] for k in ("id", "name", "installed", "skills")}
                     if chosen else None),
            "signals": sorted(signals)}
