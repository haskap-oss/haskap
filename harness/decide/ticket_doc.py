# harness/decide/ticket_doc.py
# Purpose: Renders tickets as versioned Markdown files and parses them back, strictly.
# Used by: harness.agents.spec, harness.cli, harness.runtime.{newer_base,record_scope},
#   harness.ui.server, harness.workflow.v4.
# A ticket is the one artifact a person is expected to read and edit before builders and
# reviewers act on it, so it is a diffable file rather than a chat log. The format is
# deliberately plain: a heading per field and a marker naming the format version
# (`<!-- haskap-ticket vN -->`), parsed by a section split, because the file is edited by
# hand. Only FORMAT_VERSION is read: a file of another version is refused, never converted. Parsing is strict: a shape it cannot read is an
# error, never a ticket with empty fields. No SDK, litellm or HTTP imports.

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from harness.models import EvaluatorSpec, RequirementChange, Ticket

FORMAT_VERSION = 2
_MARKER = re.compile(r"<!--\s*haskap-ticket\s+v(\d+)\s*-->")
_SECTION = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
# Every leading label: a line can read "- AC2: AC2: text" when the label was
# also put into the criterion's text.
_AC_LABEL = re.compile(r"^(?:AC\d+\s*[:.)-]\s*)+", re.IGNORECASE)


# The file is not a ticket this version can read; the message says what does not read.
class TicketDocError(ValueError):
    pass


# Returns: A one-line title for the H1: the first sentence of the first paragraph when it is
#   at most 100 characters, else that paragraph cut at a word boundary before column 100 with "...".
def _headline(problem: str) -> str:
    # Collapse the first paragraph: a wrapped problem statement has its first
    # sentence spread over several lines, and taking line one alone cuts at
    # wherever the author's editor happened to wrap.
    para = re.split(r"\n\s*\n", problem.strip(), maxsplit=1)[0]
    flat = " ".join(para.split())
    sentence = re.split(r"(?<=[.?!])\s", flat, maxsplit=1)[0]
    if len(sentence) <= 100:
        return sentence
    return flat[:100].rsplit(" ", 1)[0] + "..."


# Renders a ticket as Markdown that round-trips through `parse`.
# Inputs: notes are used when the ticket has none; source names the writer in the "written"
#   comment; revises and revises_sha256 name the earlier version this one replaces (read
#   back by `revision_of`).
# Returns: The Markdown text.
def render(ticket: Ticket, *, notes: str = "", source: str = "",
           revises: str = "", revises_sha256: str = "") -> str:
    files = "\n".join(f"- {f}" for f in ticket.expected_files) or "- (none)"

    # Returns: A "## <title>" section listing the items, or "" when there are none.
    def listed(title: str, items) -> str:
        return (f"## {title}\n\n" + "".join(f"- {x}\n" for x in items) + "\n") if items else ""
    written = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    body = ticket.notes or notes
    return (
        f"# {ticket.id}: {_headline(ticket.problem)}\n\n"
        f"<!-- haskap-ticket v{FORMAT_VERSION} -->\n"
        f"<!-- written {written}"
        + (f" by {source}" if source else "")
        + " -->\n"
        + (f"<!-- revises: {Path(revises).name} sha256 {revises_sha256 or '-'} -->\n"
           if revises else "")
        + "\n## Problem\n\n"
        f"{ticket.problem.strip()}\n\n"
        "## Expected files\n\n"
        f"{files}\n\n"
        + listed("New files", ticket.new_files)
        + listed("New symbols", ticket.new_symbols)
        + listed("External names", ticket.external_names)
        + listed("Protected files", ticket.protected_files)
        + listed("Limitations", ticket.limitations)
        + "## Definition of done\n\n"
        f"{ticket.definition_of_done.strip()}\n\n"
        + listed("Acceptance criteria", [f"AC{i}: {c}" for i, c in
                                         enumerate(ticket.acceptance_criteria, 1)])
        + listed("Criteria evidence", [_check_line(c) for c in ticket.criteria_checks])
        + listed("Constraints", [f"C{i}: {c}" for i, c in enumerate(ticket.constraints, 1)])
        + (_evaluator_section(ticket.evaluator) if ticket.evaluator is not None else "")
        + (f"## Rubric\n\n{ticket.rubric}\n\n" if ticket.rubric else "")
        + listed("Project context", [context_line(c) for c in ticket.project_context])
        + "## Notes\n\n"
        f"{(body or '(none)').strip()}\n"
        + ("\n## Requirement changes\n\n"
           + "".join(f"- {c.test_id}: {c.old} -> {c.new}\n" for c in ticket.requirement_changes)
           if ticket.requirement_changes else "")
    )


_C_LABEL = re.compile(r"^C\d+\s*[:.)-]\s*", re.IGNORECASE)


# Returns: One "## Criteria evidence" line, "ACn: <verify_by>[; scope: s][; paths: a, b][; metric: m]".
def _check_line(c) -> str:
    return (f"{c.id}: {c.verify_by}" + (f"; scope: {c.scope}" if c.scope else "")
            + (f"; paths: {', '.join(c.paths)}" if c.paths else "")
            + (f"; metric: {c.metric}" if c.metric else ""))


_CHECK = re.compile(r"^(?P<id>AC\d+)\s*:\s*(?P<by>[a-z_:]+)\s*(?P<rest>(?:;.*)?)$", re.IGNORECASE)


# Parses the "## Criteria evidence" lines into harness.models.CriterionCheck objects, strictly.
# Returns: The checks.
# Errors: TicketDocError for a line that does not read, an unknown key, or a value the model refuses.
def criteria_evidence(lines) -> tuple:
    from harness.models import CriterionCheck

    out = []
    for raw in lines:
        m = _CHECK.match(raw.strip())
        if not m:
            raise TicketDocError(f"criteria evidence line {raw.strip()!r} does not read as "
                                 "'- ACn: <verify_by>[; scope: s][; paths: a, b][; metric: m]'")
        fields: dict = {"id": m.group("id").upper(), "verify_by": m.group("by")}
        for part in (x.strip() for x in m.group("rest").split(";") if x.strip()):
            key, _, value = part.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "paths":
                fields["paths"] = tuple(x.strip() for x in value.split(",") if x.strip())
            elif key in ("scope", "metric"):
                fields[key] = value
            else:
                raise TicketDocError(f"criteria evidence {fields['id']}: unknown {key!r}")
        try:
            out.append(CriterionCheck(**fields))
        except ValueError as exc:
            raise TicketDocError(f"criteria evidence {fields['id']} does not read: {exc}") from None
    return tuple(out)
# One "## Project context" line: "K1a2b3c [builder, reviewer] requirement, confirmed by you |
# <source> | "<text>"" (harness.models.ContextRef). The kind is its code with spaces; the
# status is said in words (harness.context.project_sources.LABELS) and read back by them.
_CONTEXT = re.compile(r'^(?P<ref>K[0-9a-f]{4,64})\s+\[(?P<roles>[a-z_, ]*)\]\s+(?P<kind>[a-z ]+?),\s*'
                      r'(?P<status>[^|]+?)\s*\|\s*(?P<source>[^|]*?)\s*\|\s*"(?P<text>.*)"$')


# Returns: The status words for a status code (its own code when no label is known).
def status_words(status: str) -> str:
    try:
        from harness.context.project_sources import LABELS
    except ImportError:
        return status
    return LABELS.get(status, status)


# Returns: The status code for words written by status_words (the words themselves when they
#   name no known status).
def status_code(words: str) -> str:
    try:
        from harness.context.project_sources import LABELS
    except ImportError:
        return words
    if words in LABELS:
        return words
    return next((k for k, v in LABELS.items() if v == words), words)


# Returns: One "## Project context" line for a harness.models.ContextRef, on one line.
def context_line(c) -> str:
    flat = " ".join(str(c.text).split())
    return (f"{c.ref} [{', '.join(c.roles) or 'all'}] {c.kind.replace('_', ' ')}, "
            f"{status_words(c.status)} | {' '.join(str(c.source).split()).replace('|', '/')} "
            f'| "{flat}"')


# Parses the "## Project context" lines into harness.models.ContextRef objects. A line in
#   another shape (edited by the person) is kept as a note shown to every role, never an
#   error: the section is reference data, and the person's words in it stay theirs.
# Returns: The items, in order.
def project_context(lines) -> tuple:
    from harness.models import CONTEXT_ROLES, ContextRef

    out = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = _CONTEXT.match(line)
        roles = tuple(r for r in (x.strip() for x in m.group("roles").split(",")) if r) if m \
            else ()
        if m is None or not roles or any(r not in CONTEXT_ROLES for r in roles):
            out.append(ContextRef(ref="", kind="note", status="edited by you", text=line,
                                  roles=("all",)))
            continue
        out.append(ContextRef(ref=m.group("ref"), kind=m.group("kind").strip().replace(" ", "_"),
                              status=status_code(m.group("status").strip()),
                              source=m.group("source"), text=m.group("text"), roles=roles))
    return tuple(out)


_EVALUATOR_KEYS = ("command", "metric", "direction", "target", "target_ratio", "min_delta",
                   "repeats", "files", "tests")


# Returns: The "## Evaluator" section for an evaluator spec, one "- key: value" line per set field.
def _evaluator_section(ev: EvaluatorSpec) -> str:
    rows = [f"- command: {ev.command}", f"- metric: {ev.metric}", f"- direction: {ev.direction}"]
    if ev.target is not None:
        rows.append(f"- target: {ev.target:g}")
    if ev.target_ratio is not None:
        rows.append(f"- target_ratio: {ev.target_ratio:g}")
    if ev.min_delta:
        rows.append(f"- min_delta: {ev.min_delta:g}")
    rows.append(f"- repeats: {ev.repeats}")
    if ev.files:
        rows.append("- files: " + ", ".join(ev.files))
    if ev.tests:
        rows.append("- tests: " + ", ".join(ev.tests))
    return "## Evaluator\n\n" + "\n".join(rows) + "\n\n"


# Parses the "## Evaluator" section ("- key: value"; files and tests comma-separated), strictly.
# Returns: The EvaluatorSpec, or None for an empty or "(none)" section.
# Errors: TicketDocError for an unknown key, a number or count that does not read, or a spec
#   the model refuses.
def evaluator(section: str) -> EvaluatorSpec | None:
    if not section.strip() or section.strip() == "(none)":
        return None
    fields: dict = {}
    for line in section.splitlines():
        if not line.strip():
            continue
        m = re.match(r"^-\s*([a-z_]+)\s*:\s*(.*?)\s*$", line.strip())
        if not m or m.group(1) not in _EVALUATOR_KEYS:
            raise TicketDocError(f"evaluator line {line.strip()!r} does not read as "
                                 f"'- <{'|'.join(_EVALUATOR_KEYS)}>: <value>'")
        key, value = m.group(1), m.group(2)
        if key in ("files", "tests"):
            fields[key] = tuple(x.strip() for x in value.split(",") if x.strip())
        elif key in ("target", "target_ratio", "min_delta"):
            try:
                fields[key] = float(value)
            except ValueError:
                raise TicketDocError(f"evaluator {key} {value!r} is not a number") from None
        elif key == "repeats":
            if not value.isdigit():
                raise TicketDocError(f"evaluator repeats {value!r} is not a whole number")
            fields[key] = int(value)
        else:
            fields[key] = value
    try:
        return EvaluatorSpec(**fields)
    except ValueError as exc:
        raise TicketDocError(f"the evaluator does not read: {exc}") from None


_CHANGE = re.compile(
    r"^-\s*(?P<id>[^\s:]+::[^\s:]+)\s*:\s*(?P<old>.+?)\s*->\s*(?P<new>.+?)\s*$")


# Parses "- <path>::<test>: <old requirement> -> <new requirement | removed>" lines, strictly
#   (a change that fails to parse would be one the person approving the run never sees).
# Returns: The RequirementChange objects.
# Errors: TicketDocError for a line that does not read or a test id declared twice.
def requirement_changes(section: str) -> tuple[RequirementChange, ...]:
    out = []
    for line in section.splitlines():
        if not line.strip() or line.strip() == "(none)":
            continue
        m = _CHANGE.match(line.strip())
        if not m:
            raise TicketDocError(
                f"requirement change {line.strip()!r} does not read as "
                "'- <path>::<test>: <old requirement> -> <new requirement | removed>'")
        out.append(RequirementChange(test_id=m.group("id"), old=m.group("old"),
                                     new=m.group("new")))
    ids = [c.test_id for c in out]
    if len(ids) != len(set(ids)):
        raise TicketDocError("a test id is declared twice under Requirement changes")
    return tuple(out)


# Returns: Each "## " section's text by its lowercase title.
def _sections(text: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    marks = list(_SECTION.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        parts[m.group(1).strip().lower()] = text[m.end():end].strip()
    return parts


# Reads a ticket file back.
# Returns: (ticket, notes).
# Errors: TicketDocError when there is no version marker, the version is not
#   FORMAT_VERSION (either direction), there is no "# <id>: <summary>" heading, the
#   Problem or Definition of done section is missing or empty, or the evaluator, criteria
#   evidence or requirement change sections do not read; pydantic errors through Ticket.
def parse(text: str) -> tuple[Ticket, str]:
    marker = _MARKER.search(text)
    if not marker:
        raise TicketDocError(
            "not a ticket file: no <!-- haskap-ticket vN --> marker"
        )
    version = int(marker.group(1))
    if version != FORMAT_VERSION:
        # Equality, not `<=`: a file of another format was made by an
        # unsupported development version and must not yield a ticket from
        # whatever its section headings happen to be.
        raise TicketDocError(
            f"ticket format v{version} was made by an unsupported development version "
            f"of Haskap; this version reads v{FORMAT_VERSION}"
        )

    heading = re.search(r"^#\s+([^:\n]+):", text, re.MULTILINE)
    if not heading:
        raise TicketDocError("no '# <id>: <summary>' heading")
    parts = _sections(text)
    missing = [k for k in ("problem", "definition of done") if not parts.get(k)]
    if missing:
        raise TicketDocError(f"missing or empty section(s): {missing}")

    # Returns: The "- " items of a section, without "(none)" lines.
    def items(section: str) -> tuple[str, ...]:
        return tuple(
            line.lstrip("-").strip()
            for line in parts.get(section, "").splitlines()
            if line.strip().startswith("-") and "(none)" not in line
        )

    files = items("expected files")
    notes = parts.get("notes", "")
    if notes.strip() == "(none)":
        notes = ""
    return (
        Ticket(
            id=heading.group(1).strip(),
            problem=parts["problem"],
            expected_files=files,
            definition_of_done=parts["definition of done"],
            notes=notes,
            requirement_changes=requirement_changes(parts.get("requirement changes", "")),
            new_files=items("new files"), new_symbols=items("new symbols"),
            external_names=items("external names"),
            protected_files=items("protected files"), limitations=items("limitations"),
            # "- AC2: text", numbered by position; the label is the file's
            # reading aid, so a hand-edited list is renumbered, never misread.
            acceptance_criteria=tuple(c for c in (_AC_LABEL.sub("", x).strip()
                                                  for x in items("acceptance criteria")) if c),
            constraints=tuple(c for c in (_C_LABEL.sub("", x).strip()
                                          for x in items("constraints")) if c),
            evaluator=evaluator(parts.get("evaluator", "")),
            rubric=parts.get("rubric", "").strip(),
            criteria_checks=criteria_evidence(items("criteria evidence")),
            project_context=project_context(items("project context")),
        ),
        notes,
    )


# Returns: A fresh, ordered file name "<serial>-<id>.md" under root (the next serial after the
#   existing files for this id); never an existing ticket's.
# Side effects: Creates root when missing.
def next_path(root: Path, ticket_id: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", ticket_id).strip("-") or "ticket"
    existing = sorted(root.glob(f"*-{safe}.md"))
    serial = 1
    if existing:
        serials = [
            int(m.group(1))
            for p in existing
            if (m := re.match(r"^(\d+)-", p.name))
        ]
        serial = max(serials, default=0) + 1
    return root / f"{serial:04d}-{safe}.md"


# Renders the ticket and creates it as a new file. Inside a sandbox the supervisor allocates
#   the serial and creates the file (harness.runtime.record_scope.place_ticket); otherwise
#   create_file does.
# Returns: The new file's path.
def write(ticket: Ticket, root: Path, *, notes: str = "", source: str = "",
          revises: str = "", revises_sha256: str = "") -> Path:
    text = render(ticket, notes=notes, source=source,
                  revises=revises, revises_sha256=revises_sha256)
    # Inside a sandbox the folder shows this conversation's records only
    # (harness.runtime.record_scope): the supervisor, which sees every
    # ticket, allocates the serial and creates the file.
    from harness.runtime import record_scope

    placed = record_scope.place_ticket(text, ticket.id, Path(root))
    if placed is not None:
        return placed
    return create_file(text, Path(root), ticket.id)


# Creates `text` as a new ticket file at the next serial for ticket_id, opened with "x" so it
#   never overwrites (two writers racing for one serial: the second takes the next).
# Returns: The new file's path.
def create_file(text: str, root: Path, ticket_id: str) -> Path:
    while True:
        path = next_path(Path(root), ticket_id)
        # Created, never replaced: two conversations finishing at the same
        # moment both read the same next number, and the second takes the one
        # after it rather than overwriting the first's ticket.
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(text)
        except FileExistsError:
            continue
        return path


_REVISES = re.compile(r"^<!-- revises: (\S+) sha256 (\S+) -->$", re.MULTILINE)


# Returns: The earlier version this ticket replaces as {"name", "sha256"}, or {}.
def revision_of(text: str) -> dict:
    m = _REVISES.search(text)
    return {"name": m.group(1), "sha256": "" if m.group(2) == "-" else m.group(2)} if m else {}
