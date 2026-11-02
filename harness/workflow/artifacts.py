# harness/workflow/artifacts.py
# Purpose: One registry of artifact kinds: what each is, which existing store carries it, who may make it, and its checks.
# Used by: harness.workflow.custom_workflows, harness.workflow.composed, harness.loop.steps,
#   harness.catalog.custom.
#
# One vocabulary for what work hands on. The built-in workflows' artifacts
# (harness.workflow.blueprints.ARTIFACTS) and their hand-off types
# (harness.loop.handoff.TYPES) are kinds here with the same ids; agent steps
# add generic kinds (files, document, data, review-findings) and the CAD kinds.
# Each kind names its carrier, an existing store only:
#   candidate  files in the candidate commit (identity: commit and tree);
#   record     JSON under the run's loop/artifacts, with its sha256;
#   evidence   what Haskap itself produced (measurements, check results,
#              rendered views), bound to the commit and tree it is about;
#   task       the checked task.
# produced_by says who may make it: "agent" (an agent step may declare it as an
# output), "workflow" (only a built-in workflow makes it), "haskap" (only a
# Haskap check makes it; an agent can never supply it) or "task".
# Compatibility is by kind, never by label (satisfies). check_file and
# check_record are the run-time checks of what a step says it made. No model,
# network or SDK imports.

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath


# One artifact kind.
@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    carrier: str                    # candidate | record | evidence | task
    produced_by: str                # agent | workflow | haskap | task
    description: str
    # File formats a candidate-carried kind accepts (extensions without the dot); empty:
    # any file.
    formats: tuple[str, ...] = field(default=())
    # Presentation and run-history declarations, all data rather than workflow identity.
    media: str = ""
    anchor: str = "none"             # part | drawing | text-range | none
    live: bool = False
    from_: str = ""                  # source artifact kind, serialized as "from"
    follows: bool = False
    element_map: str = ""
    check: str = ""
    reviewer: str = ""


# Optional declarations applied to each kind after its carrier record is built. Empty media
# means Files only; a kind in a registered viewer format is viewable without new UI code.
_DECLARATIONS: dict[str, dict] = {
    "task": {"media": "text/markdown", "anchor": "text-range"},
    "candidate": {"live": True, "reviewer": "code"},
    "files": {"live": True, "reviewer": "code"},
    "acceptance-tests": {"live": True, "reviewer": "code"},
    "plan": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "report": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "document": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "preregistration": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "analysis": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "assessment": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "milestones": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "revision": {"media": "text/markdown", "anchor": "text-range", "live": True},
    "data": {"media": "application/json"},
    "measurements": {"media": "application/json", "from_": "candidate", "follows": True},
    "scores": {"media": "application/json", "from_": "candidate", "follows": True},
    "comparison": {"media": "application/json", "from_": "candidate", "follows": True},
    "browser-results": {"media": "application/json", "from_": "candidate", "follows": True},
    "visual-findings": {"media": "application/json", "from_": "candidate", "follows": True},
    "verdict": {"media": "application/json", "from_": "candidate", "follows": True},
    "findings": {"media": "application/json", "from_": "candidate", "follows": True},
    "review-findings": {"media": "application/json", "from_": "candidate", "follows": True},
    "security-findings": {"media": "application/json", "from_": "candidate", "follows": True,
                          "check": "proofs"},
    "browser-screenshots": {"media": "image/png", "anchor": "drawing", "live": True,
                            "from_": "candidate", "follows": True, "element_map": "screenshot"},
    "figure": {"media": "image/svg+xml", "anchor": "drawing", "live": True,
               "from_": "figure-source", "follows": True, "element_map": "figure", "check": "figure"},
    "diagram": {"media": "image/svg+xml", "anchor": "drawing", "live": True,
                "from_": "diagram-source", "follows": True, "element_map": "diagram", "check": "diagram"},
    "paper": {"media": "application/pdf", "anchor": "drawing", "live": True,
              "from_": "latex-source", "follows": True, "element_map": "synctex", "check": "latex"},
    "latex-source": {"media": "text/x-tex", "live": True, "check": "latex"},
    "diagram-source": {"media": "text/plain", "live": True, "check": "diagram"},
    "figure-source": {"media": "application/json", "live": True, "check": "figure"},
    "cad-source": {"media": "text/x-python", "live": True, "check": "cad", "reviewer": "cad_view"},
    "cad-model": {"media": "model/step", "anchor": "part", "live": True,
                  "from_": "cad-source", "follows": True, "check": "cad", "reviewer": "cad_view"},
    "cad-assembly": {"media": "application/json", "live": True,
                     "from_": "cad-model", "follows": True, "check": "cad", "reviewer": "cad_view"},
    "cad-views": {"media": "image/png", "anchor": "drawing", "live": True,
                  "from_": "cad-model", "follows": True, "element_map": "cad-views"},
    "cad-drawing": {"media": "application/pdf", "anchor": "drawing", "live": True,
                    "from_": "cad-model", "follows": True, "element_map": "engineering-drawing"},
    "cad-measurements": {"media": "application/json", "live": True,
                         "from_": "cad-model", "follows": True, "check": "cad"},
    "cad-validation": {"media": "application/json", "live": True,
                       "from_": "cad-model", "follows": True, "check": "cad"},
    "annotations": {"media": "application/json", "live": True},
}

# The built-in workflows' artifacts: (carrier, produced_by) by id. Names and descriptions
# come from blueprints.ARTIFACTS.
_BUILT_IN: dict[str, tuple[str, str]] = {
    "task": ("task", "task"),
    "plan": ("record", "workflow"),
    "acceptance-tests": ("candidate", "workflow"),
    "candidate": ("candidate", "agent"),
    "browser-results": ("evidence", "haskap"),
    "visual-findings": ("evidence", "haskap"),
    "verdict": ("evidence", "haskap"),
    "revision": ("record", "haskap"),
    "findings": ("evidence", "haskap"),
    "report": ("record", "workflow"),
    "preregistration": ("record", "workflow"),
    "measurements": ("evidence", "haskap"),
    "analysis": ("record", "workflow"),
    "assessment": ("record", "workflow"),
    "evaluator": ("task", "task"),
    "comparison": ("evidence", "haskap"),
    "milestones": ("record", "workflow"),
    "scores": ("evidence", "haskap"),
}

# Kinds agent steps add (and the CAD kinds a CAD workflow uses).
_ADDED: tuple[Kind, ...] = (
    Kind("files", "Files", "candidate", "agent",
         "Files in the candidate, named by path or pattern."),
    Kind("document", "Document", "record", "agent",
         "Text the step writes in its answer: findings, a plan, notes."),
    Kind("data", "Data", "record", "agent", "A JSON object or list the step gives in its answer."),
    Kind("review-findings", "Review findings", "record", "agent",
         "A reviewer's verdict with findings and change requests."),
    # Test security (harness.specialists.proofs): an Attacker's findings, each with its
    # class, where it is, the impact, and an executable proof Haskap re-runs. Given in the
    # step's answer as JSON; Haskap's proofs re-run keeps only the ones that still exploit.
    Kind("security-findings", "Security findings", "record", "agent",
         "Weaknesses the step found in the started application, each with an executable proof, "
         "as JSON."),
    # CAD (harness.cad): the parametric source, its exact export and the assembly manifest
    # are the candidate's files; views, measurements and the validation
    # record are made by Haskap's CAD check from the candidate, never by an agent.
    Kind("cad-source", "CAD source", "candidate", "agent",
         "Editable parametric Python source that builds the model when run.", ("py",)),
    Kind("cad-model", "CAD model", "candidate", "agent",
         "Exact geometry exported for interchange (STEP).", ("step", "stp")),
    Kind("cad-assembly", "CAD assembly", "candidate", "agent",
         "The assembly manifest: parts, hierarchy, units and placements, as JSON.", ("json",)),
    Kind("cad-views", "Rendered views", "evidence", "haskap",
         "Images Haskap renders from the candidate's geometry."),
    Kind("cad-measurements", "CAD measurements", "evidence", "haskap",
         "Volumes, areas, bounding boxes and solids Haskap measured on the candidate."),
    Kind("cad-validation", "CAD validation", "evidence", "haskap",
         "What Haskap's CAD check found on the candidate and its exports."),
    Kind("cad-drawing", "Engineering drawing", "evidence", "haskap",
         "Dimensioned views Haskap projects from the model and its parameters.", ("pdf", "svg")),
    Kind("browser-screenshots", "Screenshots", "evidence", "haskap",
         "Page screenshots and their recorded page-element boxes.", ("png",)),
    Kind("figure", "Figure", "evidence", "haskap",
         "A plot made from recorded run outputs, with point provenance.", ("svg", "pdf")),
    Kind("diagram", "Diagram", "evidence", "haskap",
         "A rendered diagram whose nodes and edges map back to its source.", ("svg", "pdf")),
    Kind("paper", "Paper", "evidence", "haskap",
         "A paper Haskap compiles offline with sources and exact source-line mapping.", ("pdf",)),
    Kind("latex-source", "LaTeX source", "candidate", "agent",
         "LaTeX sources and bibliography for an offline paper build.", ("tex", "bib")),
    Kind("diagram-source", "Diagram source", "candidate", "agent",
         "Graphviz or Mermaid source with stable node and edge ids.", ("dot", "mmd")),
    Kind("figure-source", "Figure source", "candidate", "agent",
         "A figure specification that names recorded run outputs and their fields.", ("json",)),
    Kind("annotations", "Annotations", "record", "haskap",
         "Notes anchored to exact artifact versions, with marks, crops and resolution status."),
)
# The format an assembly manifest declares (harness.cad).
CAD_ASSEMBLY_FORMAT = "haskap-cad-assembly/1"

# A wanted kind that another kind also satisfies (a CAD model is files in the candidate;
# a report is a document). Nothing else is compatible: equal kinds only.
ACCEPTS: dict[str, frozenset[str]] = {
    "files": frozenset({"candidate", "cad-source", "cad-model", "cad-assembly", "latex-source",
                        "diagram-source", "figure-source", "acceptance-tests"}),
    "candidate": frozenset({"files", "cad-source", "cad-model", "cad-assembly", "latex-source",
                            "diagram-source", "figure-source"}),
    "document": frozenset({"report", "plan", "analysis", "assessment"}),
    "data": frozenset(),
}


# Returns: Every kind by id: the built-in workflows' artifacts first, then the added ones.
def _build() -> dict[str, Kind]:
    from harness.workflow import blueprints as bp

    out: dict[str, Kind] = {}
    for kid, (name, desc) in bp.ARTIFACTS.items():
        carrier, by = _BUILT_IN.get(kid, ("record", "workflow"))
        out[kid] = replace(Kind(kid, name, carrier, by, desc), **_DECLARATIONS.get(kid, {}))
    for k in _ADDED:
        out[k.id] = replace(k, **_DECLARATIONS.get(k.id, {}))
    return out


# The registry: every kind by id.
KINDS: dict[str, Kind] = _build()


# Returns: The registry {id: Kind}.
def kinds() -> dict[str, Kind]:
    return KINDS


# Returns: The kind of id, or None.
def get(kid: str) -> Kind | None:
    return kinds().get(kid) if isinstance(kid, str) else None


# Returns: The kind's name in lower case for a sentence ("a CAD model"), or the id.
def words(kid: str) -> str:
    k = get(kid)
    name = k.name if k is not None else str(kid)
    low = name if name.isupper() or name[:3].isupper() else name[:1].lower() + name[1:]
    if (low.endswith("s") and not low.endswith("ss") and kid != "analysis") \
            or kid in ("data",):
        return low
    return ("an " if low[:1].lower() in "aeiou" else "a ") + low


# Returns: True when an artifact of kind have satisfies an input that wants kind want.
def satisfies(have: str, want: str) -> bool:
    return have == want or have in ACCEPTS.get(want, frozenset())


# Returns: Why an agent cannot declare kid as an output it makes, or "": Haskap's own
#   evidence and the task's inputs never come from an agent.
def agent_output_problem(kid: str) -> str:
    k = get(kid)
    if k is None:
        return f"There is no artifact kind {kid!r}. Choose one from the list."
    if k.produced_by == "haskap":
        if kid == "cad-views":
            return ("Haskap renders the views from the model; an agent cannot supply them. Add "
                    "the CAD checks step.")
        return f"{k.name} come from Haskap's own checks; an agent cannot supply them."
    if k.produced_by == "task":
        return f"The {k.name.lower()} comes from the task; no step makes it."
    return ""


# Returns: Why an agent step cannot declare kid as an output, or "": what
#   agent_output_problem refuses, and what only a built-in workflow makes (its own states
#   make and check it).
def step_output_problem(kid: str) -> str:
    why = agent_output_problem(kid)
    k = get(kid)
    if why or k is None or k.produced_by != "workflow":
        return why
    return (f"Only the built-in workflow that makes {words(kid)} produces it. Add that "
            "workflow, or declare a document or data output.")


# Returns: The kinds for the editor, including every declaration the run and viewers read.
def view() -> list[dict]:
    return [{"id": k.id, "name": k.name, "carrier": k.carrier, "formats": list(k.formats),
             "media": k.media, "anchor": k.anchor, "live": k.live, "from": k.from_,
             "follows": k.follows, "element_map": k.element_map, "check": k.check,
             "reviewer": k.reviewer, "viewable": viewable(k.id),
             "haskap_only": k.produced_by == "haskap",
             "agent_output": k.produced_by == "agent", "description": k.description}
            for k in kinds().values()]


# Viewer formats with one shared adapter each (harness.ui.viewers). Unknown formats are Files only.
VIEWER_FORMATS = frozenset({"model/step", "image/png", "image/svg+xml", "application/pdf",
                            "text/markdown"})


# Returns: Whether a kind has a registered viewer.
def viewable(kid: str) -> bool:
    k = get(kid)
    return k is not None and k.media in VIEWER_FORMATS


# Returns: The output kind ids of a step table.
def outputs_of(steps: list[dict]) -> set[str]:
    return {str(o.get("kind") or "") for s in steps if isinstance(s, dict)
            for o in s.get("outputs") or () if isinstance(o, dict)}


# Returns: The declared Haskap checks needed by steps (currently CAD and proof checks).
# Checks are artifact-driven, not write-mode-driven: a read-only Attacker's findings need proof.
def checks_for(steps: list[dict]) -> set[str]:
    out = set()
    for s in steps:
        if not isinstance(s, dict):
            continue
        for o in s.get("outputs") or ():
            if not isinstance(o, dict):
                continue
            k = get(str(o.get("kind") or ""))
            if k is not None and k.check:
                out.add(k.check)
    return out


# Returns: Whether shared code review applies. CAD-only outputs use their declared reviewer;
# mixed work gets each declared check, including code review where a kind asks for it.
def code_review_required(steps: list[dict]) -> bool:
    for s in steps:
        if not isinstance(s, dict) or s.get("mode") != "write":
            continue
        outputs = s.get("outputs") or ()
        if not outputs:
            return True
        for o in outputs:
            if not isinstance(o, dict):
                continue
            k = get(str(o.get("kind") or ""))
            if k is not None and k.reviewer == "code":
                return True
    return False


# Returns: The declared reviewers needed by writing steps.
def reviewers_for(steps: list[dict]) -> set[str]:
    out = set()
    for s in steps:
        if not isinstance(s, dict) or s.get("mode") != "write":
            continue
        for o in s.get("outputs") or ():
            if not isinstance(o, dict):
                continue
            k = get(str(o.get("kind") or ""))
            if k is not None and k.reviewer:
                out.add(k.reviewer)
    return out


# ------------------------------------------------------------------ run-time checks

# Returns: Why the file at path (inside a checked-out candidate tree) is not a kid
#   artifact, or "" when it is. Checks the extension against the kind's formats and the
#   content of the formats Haskap can recognise (STEP header, JSON).
def check_file(kid: str, path: Path) -> str:
    k = get(kid)
    if k is None:
        return f"there is no artifact kind {kid!r}"
    if not path.is_file():
        return f"{path.name} is not a file"
    ext = path.suffix.lower().lstrip(".")
    if k.formats and ext not in k.formats:
        return (f"{path.name} is not {words(kid)} (expected "
                + ", ".join("." + f for f in k.formats) + ")")
    try:
        head = path.read_bytes()[:4096]
        size = path.stat().st_size
    except OSError as exc:
        return f"{path.name} cannot be read: {exc}"
    if size == 0:
        return f"{path.name} is empty"
    if ext in ("step", "stp") and b"ISO-10303-21" not in head[:200]:
        return f"{path.name} is not a STEP file (no ISO-10303-21 header)"
    if ext == "json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"{path.name} is not valid JSON"
        if kid == "cad-assembly" and not (isinstance(data, dict)
                                          and data.get("format") == CAD_ASSEMBLY_FORMAT
                                          and isinstance(data.get("parts"), list)
                                          and data["parts"]):
            return f"{path.name} is not a CAD assembly manifest ({CAD_ASSEMBLY_FORMAT} with parts)"
    return ""


# Returns: The files under tree matching pattern (a path or a glob, relative, never
#   leaving the tree), sorted.
def matches(tree: Path, pattern: str) -> list[Path]:
    rel = PurePosixPath(str(pattern or "").strip().lstrip("/"))
    if not str(rel) or ".." in rel.parts:
        return []
    root = tree.resolve()
    out = []
    for p in sorted(tree.glob(str(rel))):
        try:
            p.resolve().relative_to(root)
        except ValueError:
            continue
        if p.is_file():
            out.append(p)
    return out


# Returns: Why a record artifact given in a step's answer is not a kid artifact, or "".
def check_record(kid: str, item: dict) -> str:
    k = get(kid)
    if k is None:
        return f"there is no artifact kind {kid!r}"
    text = str(item.get("text") or "").strip()
    data = item.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data) if data.strip() else None
        except ValueError:
            return "its data is not valid JSON"
    if kid == "document" or kid in ACCEPTS["document"]:
        return "" if text else "the answer gives no text for it"
    if kid == "data":
        return "" if isinstance(data, dict | list) and data else "the answer gives no data for it"
    return "" if text or data else "the answer gives nothing for it"
