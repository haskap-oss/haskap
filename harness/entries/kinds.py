# harness/entries/kinds.py
# Purpose: One registry of output kinds: what each is, which store carries it, who may make
#   it, and the run-time checks of what a step says it made.
# Used by: harness.entries.manifest and harness.entries.step (an entry point's outputs),
#   harness.host.graph (the check node), harness.ui.entries_routes and harness.ui.result_view,
#   harness.record.artifacts, adapters._shared.outputs and the adapters that check their own
#   outputs; harness.workflow.artifacts re-exports it for the loop engine and the built-in
#   workflows, with the loop engine's own checks and reviewers by kind.
#
# One vocabulary for what work hands on. The built-in workflows' artifacts (_NAMES) and
# their hand-off types (harness.loop.handoff.TYPES) are kinds here with the same ids; agent
# steps and catalog entries add generic kinds (files, document, data, review-findings,
# scanner findings, images, audio, video, PDFs, slide decks, games, 3D) and the CAD kinds.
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
    # The shared reviewer a writing step's kind asks for ("code": the code review).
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
    "security-findings": {"media": "application/json", "from_": "candidate", "follows": True},
    "browser-screenshots": {"media": "image/png", "anchor": "drawing", "live": True,
                            "from_": "candidate", "follows": True, "element_map": "screenshot"},
    "figure": {"media": "image/svg+xml", "anchor": "drawing", "live": True,
               "from_": "figure-source", "follows": True, "element_map": "figure"},
    "diagram": {"media": "image/svg+xml", "anchor": "drawing", "live": True,
                "from_": "diagram-source", "follows": True, "element_map": "diagram"},
    "paper": {"media": "application/pdf", "anchor": "drawing", "live": True,
              "from_": "latex-source", "follows": True, "element_map": "synctex"},
    "latex-source": {"media": "text/x-tex", "live": True},
    "diagram-source": {"media": "text/plain", "live": True},
    "figure-source": {"media": "application/json", "live": True},
    "cad-source": {"media": "text/x-python", "live": True},
    "cad-model": {"media": "model/step", "anchor": "part", "live": True,
                  "from_": "cad-source", "follows": True},
    "cad-assembly": {"media": "application/json", "live": True,
                     "from_": "cad-model", "follows": True},
    "cad-views": {"media": "image/png", "anchor": "drawing", "live": True,
                  "from_": "cad-model", "follows": True, "element_map": "cad-views"},
    "cad-drawing": {"media": "application/pdf", "anchor": "drawing", "live": True,
                    "from_": "cad-model", "follows": True, "element_map": "engineering-drawing"},
    "cad-measurements": {"media": "application/json", "live": True,
                         "from_": "cad-model", "follows": True},
    "cad-validation": {"media": "application/json", "live": True,
                       "from_": "cad-model", "follows": True},
    "annotations": {"media": "application/json", "live": True},
}

# The built-in workflows' artifacts by id, in their order: (name, description), as the
# built-in workflows name them (harness.workflow.blueprints.ARTIFACTS, which must say the
# same: tests/infra/test_new_system_boundary.py compares them while it exists).
_NAMES: dict[str, tuple[str, str]] = {
    "task": ("Checked task", ("The task as Haskap checked it: description, definition of done "
                              "and protected inputs.")),
    "plan": ("Plan", "Approaches with trade-offs, risks and the sources each relies on."),
    "acceptance-tests": ("Acceptance tests", "The acceptance contract and behavioural tests."),
    "candidate": ("Candidate", "A committed candidate change, one per builder."),
    "browser-results": ("Browser results", ("What browser acceptance asserted on the running "
                                            "application, with Haskap's reproduction of "
                                            "failures.")),
    "visual-findings": ("Appearance findings (advisory)", ("Layout, readability and appearance "
                                                            "problems at each "
                                            "screen size.")),
    "verdict": ("Review decision", "Each reviewer's verdict and the decision made from them."),
    "revision": ("Revision instructions", "What the next round must change."),
    "report": ("Sourced report", ("Questions with the verified claims that answer them (each "
                                  "with its source and quotation), interpretation and "
                                  "uncertainty labelled apart, and what is still unresolved.")),
    "preregistration": ("Preregistration", ("Hypotheses with what would falsify them, the "
                                            "primary metric, datasets with their sha256, the "
                                            "protocol, seeds and analysis plan, frozen before "
                                            "any measurement.")),
    "measurements": ("Measurements", ("Raw outputs, metrics, seeds, environment identity and "
                                      "the code version of every run, failed and negative ones "
                                      "included.")),
    "analysis": ("Analysis", ("Confirmatory results for the preregistered hypotheses and "
                              "exploratory results, labelled apart.")),
    "assessment": ("Reproduction assessment", ("Each claim reproduced, not reproduced or not "
                                               "run, with measurements and deviations.")),
    "evaluator": ("Fixed evaluator", ("A command, its metric and direction and the files it "
                                      "needs, with their sha256: what measures every "
                                      "candidate, protected from them.")),
    "comparison": ("Comparison", ("The baseline and every candidate with scores and spread, "
                                  "verified or not, and why each was kept or rejected.")),
    "milestones": ("Milestones", ("The approved scope in increments, each with its "
                                  "requirements and the evidence that verified it.")),
    "scores": ("Scores", ("Each version's score on each rubric criterion, with the evidence for "
                          "it.")),
    "latex-source": ("LaTeX sources", "Paper sources and bibliography for Haskap's offline compile."),
    "diagram-source": ("Diagram source", "Graphviz or Mermaid source with stable element ids."),
    "figure-source": ("Figure source", "A figure specification and its recorded run-output references."),
    "paper": ("Paper", "A PDF Haskap compiles offline with SyncTeX and numeric provenance."),
    "figure": ("Figure", "A vector figure Haskap renders from recorded outputs with point provenance."),
    "diagram": ("Diagram", "A vector diagram Haskap renders with a source element map."),
}

# The built-in workflows' artifacts: (carrier, produced_by) by id.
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
    # A pinned scanner's results (catalog entries such as gitleaks, opengrep, OSV-Scanner):
    # a SARIF 2.1.0 log, checked to be one (check_file).
    Kind("scan-findings", "Scanner findings", "evidence", "agent",
         "What a pinned scanner found in the working copy, as a SARIF 2.1.0 log.", ("json",)),
    # Games and 3D (catalog entries such as godogen and Blender MCP): a playable web build
    # (its index.html, beside the engine files it loads; shown in a sandboxed frame), a 3D
    # model or scene, and a picture of it; each checked to be what its format says (check_file).
    Kind("game-build", "Playable build", "evidence", "agent",
         "A playable web build of a game: its index.html and the files it loads beside it.",
         ("html",), media="text/html"),
    Kind("3d-model", "3D model", "evidence", "agent",
         "A 3D model or scene: glTF binary (.glb) or a Blender file (.blend).",
         ("glb", "blend"), media="model/gltf-binary"),
    Kind("image", "Image", "evidence", "agent",
         "A picture the step made: a render, a screenshot or a drawing (PNG, JPEG, WebP, "
         "GIF or SVG).", ("png", "jpg", "jpeg", "webp", "gif", "svg"), media="image/png"),
    # A PDF a step makes as a file of its own (a catalog entry's translated or rendered
    # document), checked to start as a PDF does (check_file). Haskap's own PDFs (a paper it
    # compiles, a CAD drawing) are their own kinds.
    Kind("pdf", "PDF", "evidence", "agent",
         "A PDF document the step made, such as a translated or rendered document.",
         ("pdf",), media="application/pdf"),
    # A slide deck a step makes (a catalog entry such as ppt-master): a PowerPoint file,
    # checked to be one (check_file); the run page and its reviewer see each slide drawn by
    # Haskap's light preview (harness.documents.decks).
    Kind("deck", "Slide deck", "evidence", "agent",
         "A presentation the step made, as a PowerPoint file (.pptx).", ("pptx",),
         media="application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    # A Word document a step makes (a catalog entry's report as .docx): checked to be one
    # (check_file); offered as a file to open or download.
    Kind("word", "Word document", "evidence", "agent",
         "A document the step made, as a Word file (.docx).", ("docx",),
         media="application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    # Sound and moving pictures a step makes (a catalog entry's speech, a short video),
    # each checked to start as its format does (check_file).
    Kind("audio", "Audio", "evidence", "agent",
         "Sound the step made, such as speech read aloud (WAV, MP3, Ogg, FLAC or M4A).",
         ("wav", "mp3", "ogg", "flac", "m4a"), media="audio/wav"),
    Kind("video", "Video", "evidence", "agent",
         "A video the step made (MP4, WebM or QuickTime).",
         ("mp4", "webm", "mov"), media="video/mp4"),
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
    out: dict[str, Kind] = {}
    for kid, (name, desc) in _NAMES.items():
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


# Viewer formats with one shared adapter each (harness.ui.viewers). Unknown formats are Files only.
VIEWER_FORMATS = frozenset({"model/step", "image/png", "image/svg+xml", "application/pdf",
                            "text/markdown", "audio/wav", "video/mp4"})


# Returns: Whether a kind has a registered viewer.
def viewable(kid: str) -> bool:
    k = get(kid)
    return k is not None and k.media in VIEWER_FORMATS


# Returns: The output kind ids of a step table.
def outputs_of(steps: list[dict]) -> set[str]:
    return {str(o.get("kind") or "") for s in steps if isinstance(s, dict)
            for o in s.get("outputs") or () if isinstance(o, dict)}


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
    why = _media_problem(kid, ext, path, head)
    if why:
        return why
    if ext == "json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"{path.name} is not valid JSON"
        if kid == "scan-findings" and not (isinstance(data, dict)
                                           and data.get("version") == "2.1.0"
                                           and isinstance(data.get("runs"), list)):
            return f"{path.name} is not a SARIF 2.1.0 log (version 2.1.0 with runs)"
        if kid == "cad-assembly" and not (isinstance(data, dict)
                                          and data.get("format") == CAD_ASSEMBLY_FORMAT
                                          and isinstance(data.get("parts"), list)
                                          and data["parts"]):
            return f"{path.name} is not a CAD assembly manifest ({CAD_ASSEMBLY_FORMAT} with parts)"
    return ""


# The leading bytes of each binary format the game, 3D, image and PDF kinds take. A .blend
# is uncompressed ("BLENDER") or, since Blender 3.0, Zstandard-compressed.
_MAGIC = {"glb": (b"glTF",), "blend": (b"BLENDER", b"\x28\xb5\x2f\xfd"),
          "png": (b"\x89PNG\r\n\x1a\n",), "jpg": (b"\xff\xd8\xff",), "jpeg": (b"\xff\xd8\xff",),
          "pdf": (b"%PDF-",), "flac": (b"fLaC",), "ogg": (b"OggS",),
          "webm": (b"\x1a\x45\xdf\xa3",), "gif": (b"GIF87a", b"GIF89a")}


# Returns: Why ``path`` (extension ``ext``, first bytes ``head``) is not what kind ``kid``
#   says it is, or "": a game build's page is an HTML page; an SVG picture is an SVG
#   document; a model, another image and a PDF start as their format does.
def _media_problem(kid: str, ext: str, path: Path, head: bytes) -> str:
    if kid == "game-build":
        low = head.lower()
        if b"<html" not in low and b"<!doctype html" not in low:
            return f"{path.name} is not an HTML page"
        return ""
    if kid == "image" and ext == "svg":
        return "" if _is_svg(head) else f"{path.name} is not an SVG picture (no <svg element)"
    if kid == "deck":
        return _deck_problem(path)
    if kid == "word":
        return _word_problem(path)
    if kid in ("3d-model", "image", "pdf", "audio", "video") and not _starts_as(ext, head):
        return f"{path.name} is not a .{ext} file (its first bytes are not that format's)"
    return ""


# Returns: Why the file at ``path`` is not a PowerPoint deck, or "": a ZIP container (its
#   names read, nothing unpacked) holding [Content_Types].xml and ppt/presentation.xml.
def _deck_problem(path: Path) -> str:
    import zipfile

    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
    except (zipfile.BadZipFile, OSError, ValueError):
        return f"{path.name} is not a PowerPoint deck (not a ZIP container)"
    if not {"[Content_Types].xml", "ppt/presentation.xml"} <= names:
        return f"{path.name} is not a PowerPoint deck (no ppt/presentation.xml)"
    return ""


# Returns: Why the file at ``path`` is not a Word document, or "": a ZIP container (its names
#   read, nothing unpacked) holding [Content_Types].xml and word/document.xml.
def _word_problem(path: Path) -> str:
    import zipfile

    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
    except (zipfile.BadZipFile, OSError, ValueError):
        return f"{path.name} is not a Word document (not a ZIP container)"
    if not {"[Content_Types].xml", "word/document.xml"} <= names:
        return f"{path.name} is not a Word document (no word/document.xml)"
    return ""


# Returns: Whether ``head`` starts as a file of format ``ext`` does: its magic bytes
#   (_MAGIC); a RIFF container of the right form for .wav and .webp; an ISO media file
#   (an "ftyp" box at byte 4) for .mp4, .m4a and .mov; an ID3 tag or an MPEG audio frame
#   sync for .mp3.
def _starts_as(ext: str, head: bytes) -> bool:
    if ext in ("wav", "webp"):
        return head[:4] == b"RIFF" and head[8:12] == (b"WAVE" if ext == "wav" else b"WEBP")
    if ext in ("mp4", "m4a"):
        return head[4:8] == b"ftyp"
    if ext == "mov":
        # (An older QuickTime file may start with its movie, data or padding atom instead.)
        return head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free")
    if ext == "mp3":
        return head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF
                                      and head[1] & 0xE0 == 0xE0)
    return head.startswith(_MAGIC.get(ext, (b"",)))


# Returns: Whether ``head`` (a file's first bytes) starts as an SVG document does: markup
#   (after an optional byte-order mark and white space) with an <svg element in it.
def _is_svg(head: bytes) -> bool:
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    return text.startswith(b"<") and b"<svg" in text.lower()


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
