# harness/agents/document_tools.py
# Purpose: The Documents tools an agent with those capabilities holds: read documents, query data read-only, make charts.
# Used by: harness.agents.roles (tool_specs, for an agent with read_documents, query_data or
#   make_charts), the SDK tool registry (register_tool, at import), harness.runtime.pathguard
#   (the tool names).
#
# Each call is one new confined process (harness.documents.confined: no network, nothing of
# Haskap's data, the home folder or other agents' places readable, CPU, memory, time and output
# limits, the tree stopped at the end or on an interrupt). Files are named relative to the
# agent's own copy of the work, or by an absolute path inside it, and must resolve inside it. Reading and querying change
# nothing: SQLite databases are opened read-only and immutable, and a query may only read. A
# chart is drawn in the driver's scratch folder and only then copied into the working copy,
# and only for an agent that may change files there. The Task Planner's read and query tools
# also read the conversation's attached files, named @attachments/<id>/<name>
# (harness.runtime.tool_paths.attached_file), from the folder of their copies given as
# `attached`; they read nothing else outside the repository.

from __future__ import annotations

import base64
import os
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Literal

from openhands.sdk.llm import ImageContent, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    Tool,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import BaseModel, Field

from harness.runtime.tool_paths import attached_file, in_copy

READ_TOOL, QUERY_TOOL, CHART_TOOL = ("HaskapDocumentReadTool", "HaskapDataQueryTool",
                                     "HaskapChartTool")
READ_NAME, QUERY_NAME, CHART_NAME = "read_document", "query_data", "make_chart"
# The registry names by the capability that gives each (harness.catalog.enforcement).
BY_CAPABILITY = {"read_documents": READ_TOOL, "query_data": QUERY_TOOL, "make_charts": CHART_TOOL}
# At most this many runs per tool and agent call.
MAX_CALLS = 200
MAX_SOURCES = 10
SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db3")
CSV_SUFFIXES = (".csv", ".tsv", ".tab")


# One agent's place: its working copy, its scratch folder, whether it may write the copy, and
# the folder of the conversation's attached files it may also read ("" for none).
class _Place:
    # Inputs: workspace and scratch are folders; can_write lets the chart tool write.
    def __init__(self, workspace: str, scratch: str, can_write: bool, attached: str = ""):
        self.workspace, self.scratch = Path(workspace), Path(scratch)
        self.can_write = bool(can_write)
        self.attached = str(attached or "")

    # Returns: The file a path names inside the working copy (links resolved), or a refusal
    #   sentence starting with "!" when it leaves the copy (harness.runtime.tool_paths.in_copy),
    #   is inside .git or is not a file.
    def file(self, raw: str) -> Path | str:
        raw = (raw or "").strip()
        if not raw:
            return "!Name a file in your working copy."
        found = attached_file(raw, self.attached)
        if found is not None:
            return found
        rel = in_copy(self.workspace, raw, what="The file", example="data/report.pdf")
        if rel.startswith("!"):
            return rel
        root = self.workspace.resolve()
        full = (root / rel).resolve()
        if ".git" in full.relative_to(root).parts:
            return f"!{raw} is inside .git; read the work's files, not git's."
        if not full.is_file():
            return f"!There is no file {raw} in your working copy."
        return full


# The shared executor: runs one driver request confined, at most MAX_CALLS times, stoppable
# from another thread (interrupt).
class _DocExecutor(ToolExecutor):
    # Inputs: place is the agent's _Place; images says whether a PNG chart may go to the model.
    def __init__(self, place: _Place, images: bool = False):
        self.place, self.images, self.calls = place, images, 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # Stops a running request (the SDK calls it on a conversation interrupt).
    def interrupt(self) -> None:
        self._cancel.set()

    # Stops a running request when the agent is closed.
    def close(self) -> None:
        self._cancel.set()

    # Sends one request (harness.documents.confined.request) with the working copy readable
    # and only writable writable.
    # Returns: The driver's answer, or {"ok": False, "error"} at the limit of calls or when
    #   confinement is unavailable.
    def ask(self, req: dict, writable: list[Path] = ()) -> dict:
        from harness.documents import confined

        with self._lock:
            if self.calls >= MAX_CALLS:
                return {"ok": False, "error": f"The limit of {MAX_CALLS} calls of this tool for "
                                              "this task is reached."}
            self.calls += 1
            self._cancel = threading.Event()
            cancel = self._cancel
        try:
            return confined.request(req, cwd=self.place.workspace, writable=list(writable),
                                    readable=[Path(self.place.attached)] if self.place.attached
                                    else [],
                                    cancel=cancel)
        except confined.Unavailable as exc:
            return {"ok": False, "error": str(exc)}


# Returns: An error observation of cls with text.
def _refuse(cls, text: str):
    return cls.from_text(text=text, is_error=True)


# Returns: How a failed answer reads: its error, and how the run ended when it was stopped.
def _failure(res: dict) -> str:
    return str(res.get("error") or "It gave no answer.")


# Returns: Every sheet's used size as one line; a sheet too large to count whole is given "at
#   least" the size of the part counted, with the size its file records when that is known.
def _sheets_line(sheets: list) -> str:
    out = []
    for s in sheets:
        size = f"{s['rows']} rows x {s['columns']} columns"
        if s.get("partial"):
            rec = s.get("recorded") or [0, 0]
            size = f"at least {size}" + (f" (the file records {rec[0]} rows x {rec[1]} "
                                         "columns)" if rec[0] and rec[1] else "")
        out.append(f"{s['name']!r} {size}")
    return "; ".join(out)


# ------------------------------------------------------------------ read_document

# Reads a document.
class HaskapDocumentReadAction(Action):
    path: str = Field(description="The file in your working copy, relative to it or absolute "
                                  "inside it, or an attached file as @attachments/<id>/<name>: "
                                  ".pdf, .docx, .odt, .xlsx, .xlsm, .ods, .csv, .tsv, or plain "
                                  "text.")
    pages: str = Field(default="", description="PDF only: pages such as \"1-3,7\" (default: "
                                               "the first 50).")
    sheet: str = Field(default="", description="Spreadsheets: the sheet's name or number "
                                               "(default: the first).")
    range: str = Field(default="", description="Spreadsheets and CSV: cells such as A1:D20, "
                                               "B:D or 3:10 (default: the cells the sheet uses, "
                                               "up to A1:AD100; at most 1000 rows and 100 "
                                               "columns).")
    offset: int = Field(default=0, ge=0, description="PDF and Word: start at this character "
                                                     "of the text (to read on).")
    max_chars: int = Field(default=20_000, ge=200, le=100_000,
                           description="PDF and Word: how much text to return.")


# The tool's answer (text).
class HaskapDocumentReadObservation(Observation):
    pass


# Reads one document confined and says what it holds.
class DocumentReadExecutor(_DocExecutor):
    # Returns: The document's text or cells, or why not.
    def __call__(self, action: HaskapDocumentReadAction,
                 conversation=None) -> HaskapDocumentReadObservation:
        full = self.place.file(action.path)
        if isinstance(full, str):
            return _refuse(HaskapDocumentReadObservation, full[1:])
        res = self.ask({"op": "read", "path": str(full), "pages": action.pages,
                        "sheet": action.sheet, "range": action.range, "offset": action.offset,
                        "max_chars": action.max_chars})
        if not res.get("ok"):
            return _refuse(HaskapDocumentReadObservation, f"{action.path}: {_failure(res)}")
        return HaskapDocumentReadObservation.from_text(text=read_text(action.path, res))


# Returns: Page numbers as spans ("1-3, 7").
def _spans(pages: list) -> str:
    out: list[list[int]] = []
    for n in pages:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"{a}-{b}" if b > a else str(a) for a, b in out)


# Returns: The text an agent reads for a read answer.
def read_text(path: str, res: dict) -> str:
    kind = res.get("kind")
    if kind in ("pdf", "docx", "odt", "text"):
        if kind == "pdf":
            pages = res.get("read_pages") or []
            head = f"{path}: PDF, {res.get('pages')} page(s)" + (
                f"; read pages {_spans(pages)}" if pages else "")
            if res.get("meta"):
                head += " (" + ", ".join(f"{k} {v!r}" for k, v in res["meta"].items()) + ")"
        elif kind == "text":
            head = f"{path}: text file"
        else:
            head = (f"{path}: {'Word document' if kind == 'docx' else 'OpenDocument text'}, "
                    f"{res.get('tables', 0)} table(s)")
        head += (f"; characters {res['offset']}-{res['offset'] + res['shown']} of "
                 f"{res['chars']}.")
        lines = [head]
        if kind == "pdf" and res.get("empty"):
            lines.append("No text was found on these pages: they may be scanned images, and "
                         "text in images is not read here.")
        lines.append(res.get("text") or "")
        if res.get("more"):
            lines.append(f"[more text: call again with offset={res['offset'] + res['shown']}]")
        return "\n".join(lines)
    label = {"xlsx": "Excel workbook", "ods": "OpenDocument spreadsheet", "csv": "CSV file"}.get(
        str(kind), str(kind))
    sheets = res.get("sheets") or []
    lines = [f"{path}: {label}. Sheets: {_sheets_line(sheets)}." if kind != "csv" else
             f"{path}: CSV file, {sheets[0]['rows']} rows x {sheets[0]['columns']} columns "
             f"(delimiter {sheets[0].get('delimiter')!r}).",
             f"Cells {res.get('range')}{_asked(res)} of {res.get('sheet')!r} (values as last "
             "calculated; formulas are not run):" if kind != "csv" else
             f"Cells {res.get('range')}{_asked(res)}:",
             res.get("text") or ""]
    return "\n".join(lines)


# Returns: " (A1:Z10 asked; the cells after these are empty)" when the cells shown are fewer
#   than the range asked for, else "".
def _asked(res: dict) -> str:
    return f" ({res['asked']} asked; the cells after these are empty)" if res.get("asked") else ""


_READ_DESCRIPTION = """Read a document in your working copy: PDF text, Word (.docx) and
OpenDocument text (.odt), the cells of spreadsheets (.xlsx, .xlsm, .ods) and CSV files, and
plain text files. A file attached to the conversation is named @attachments/<id>/<name>, as the
message names it.

* PDF: the text of the pages you name (`pages`, default the first 50), page by page. Text
  inside images (scans) is not read.
* Word and OpenDocument text: paragraphs (headings marked with #, list items with "- ") and
  tables as rows of cells.
* Plain text (Markdown, JSON, YAML, XML, logs, source code): the text as written.
* Spreadsheets and CSV: each sheet's used size, then the cells of `range` (default: the cells
  the sheet uses, up to A1:AD100) as a table with row numbers and column letters; trailing empty
  rows and columns are left out. Values are those last calculated; nothing is run.
* Long text comes in parts: call again with the `offset` it gives.
Read the whole of a large table with query_data instead."""


# Registers the read tool with the SDK.
class HaskapDocumentReadTool(ToolDefinition[HaskapDocumentReadAction,
                                            HaskapDocumentReadObservation]):
    name = READ_NAME

    # Returns: The tool bound to one agent's working copy and scratch folder.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False, attached: str = "") -> Sequence[ToolDefinition]:
        place = _Place(workspace or conv_state.workspace.working_dir,
                       scratch or tempfile.gettempdir(), can_write, attached)
        return [cls(description=_READ_DESCRIPTION, action_type=HaskapDocumentReadAction,
                    observation_type=HaskapDocumentReadObservation,
                    annotations=ToolAnnotations(title=READ_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=DocumentReadExecutor(place))]


# ------------------------------------------------------------------ query_data

# One file a query reads.
class DataSource(BaseModel):
    path: str = Field(description="A .csv/.tsv file or a SQLite database (.db, .sqlite, "
                                  ".sqlite3), relative to your working copy or absolute "
                                  "inside it, or an attached file as "
                                  "@attachments/<id>/<name>.")
    name: str = Field(default="", description="The table (CSV) or database (SQLite) name in "
                                              "SQL; default: the file's name without suffix.")


# Runs one read-only SQL query.
class HaskapDataQueryAction(Action):
    sources: list[DataSource] = Field(min_length=1, max_length=MAX_SOURCES, description=(
        "The files to query. A CSV file becomes a table (column names from its first row); "
        "a SQLite database's tables are queried by name, or as <name>.<table>."))
    sql: str = Field(default="", max_length=20_000, description=(
        "One SELECT (or WITH ... SELECT) statement. Empty: list the tables and columns."))
    max_rows: int = Field(default=200, ge=1, le=5000, description="Rows to return at most.")


# The tool's answer (text).
class HaskapDataQueryObservation(Observation):
    pass


# Runs a query confined over the named files.
class DataQueryExecutor(_DocExecutor):
    # Returns: The tables, then the result rows, or why not.
    def __call__(self, action: HaskapDataQueryAction,
                 conversation=None) -> HaskapDataQueryObservation:
        sources = []
        for src in action.sources:
            full = self.place.file(src.path)
            if isinstance(full, str):
                return _refuse(HaskapDataQueryObservation, full[1:])
            kind = source_kind(full)
            if not kind:
                return _refuse(HaskapDataQueryObservation, f"{src.path} is neither a CSV file "
                               "nor a SQLite database.")
            sources.append({"path": str(full), "name": src.name, "type": kind})
        res = self.ask({"op": "query", "sql": action.sql, "sources": sources,
                        "max_rows": action.max_rows})
        if not res.get("ok"):
            return _refuse(HaskapDataQueryObservation, _failure(res))
        return HaskapDataQueryObservation.from_text(text=query_text(res))


# Returns: "sqlite" for a SQLite database (by its first bytes), "csv" for a .csv/.tsv/.tab
#   file, else "".
def source_kind(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            if fh.read(16) == b"SQLite format 3\x00":
                return "sqlite"
    except OSError:
        return ""
    return "csv" if path.suffix.lower() in CSV_SUFFIXES else ""


# Returns: The text an agent reads for a query answer.
def query_text(res: dict) -> str:
    lines = ["Tables:"]
    for src in res.get("sources") or []:
        if "table" in src and src.get("truncated"):
            lines.append(f"(only the first {src['rows']} rows of {src['file']} were loaded)")
    lines += [f"- {t}" for t in res.get("schema") or []]
    cols = res.get("columns") or []
    if not cols:
        return "\n".join(lines)
    rows = res.get("rows") or []
    lines += ["", f"Result: {len(rows)} row(s)" + (" (more rows exist: narrow the query, or "
                                                   "raise max_rows)" if res.get("more") else ""),
              " | ".join(cols), *(" | ".join(r) for r in rows)]
    return "\n".join(lines)


_QUERY_DESCRIPTION = """Run a read-only SQL query (SQLite dialect) over CSV files and SQLite
databases in your working copy.

Each CSV file becomes a table (column names from its first row; INTEGER, REAL or TEXT from its
values); each SQLite database is opened read-only. One SELECT or WITH statement per call:
anything that would change, attach or load something is refused, and nothing is ever written.
A query stops at its time limit, and at most max_rows rows come back. Call with an empty sql
to see the tables and their columns."""


# Registers the query tool with the SDK.
class HaskapDataQueryTool(ToolDefinition[HaskapDataQueryAction, HaskapDataQueryObservation]):
    name = QUERY_NAME

    # Returns: The tool bound to one agent's working copy and scratch folder.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False, attached: str = "") -> Sequence[ToolDefinition]:
        place = _Place(workspace or conv_state.workspace.working_dir,
                       scratch or tempfile.gettempdir(), can_write, attached)
        return [cls(description=_QUERY_DESCRIPTION, action_type=HaskapDataQueryAction,
                    observation_type=HaskapDataQueryObservation,
                    annotations=ToolAnnotations(title=QUERY_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=DataQueryExecutor(place))]


# ------------------------------------------------------------------ make_chart

# One series of a chart.
class ChartSeries(BaseModel):
    name: str = Field(default="", max_length=120, description="Shown in the legend (two or "
                                                              "more series).")
    x: list[float | str] | None = Field(default=None, description=(
        "line, bar, scatter: the x values (numbers, or text labels as categories; default "
        "1, 2, 3...)."))
    y: list[float | None] = Field(default_factory=list, description=(
        "line, bar, scatter: the y values (null leaves a gap in a line)."))
    values: list[float] = Field(default_factory=list, description="histogram: the values to "
                                                                  "count into bins.")


# Draws a chart into the working copy.
class HaskapChartAction(Action):
    chart: Literal["line", "bar", "scatter", "histogram"] = Field(description="The chart's form.")
    path: str = Field(description="Where it goes in your working copy, relative to it or "
                                  "absolute inside it, ending in .png or .svg (the format "
                                  "follows).")
    series: list[ChartSeries] = Field(min_length=1, max_length=8, description=(
        "One to eight series, coloured in a fixed order."))
    title: str = Field(default="", max_length=120)
    x_label: str = Field(default="", max_length=120)
    y_label: str = Field(default="", max_length=120)
    bins: int = Field(default=0, ge=0, le=200, description="histogram: bins (0: chosen from "
                                                           "the data).")
    width: int = Field(default=960, ge=320, le=2400, description="Pixels.")
    height: int = Field(default=540, ge=240, le=1600, description="Pixels.")


# The tool's answer: text, and the chart itself when it is a PNG the model may see.
class HaskapChartObservation(Observation):
    image_path: str = ""
    images: bool = False

    # Returns: The text, then the PNG (image_gate.NOTE in its place when the model takes no
    #   images).
    @property
    def to_llm_content(self) -> Sequence[TextContent | ImageContent]:
        from harness.agents import image_gate

        out = list(super().to_llm_content)
        if self.image_path and Path(self.image_path).is_file():
            if not self.images:
                out.append(TextContent(text=image_gate.NOTE))
            else:
                data = base64.b64encode(Path(self.image_path).read_bytes()).decode()
                out.append(ImageContent(image_urls=["data:image/png;base64," + data]))
        return out


# Returns: The chart's file inside the working copy (raw relative to it, or absolute inside
#   it), or a refusal sentence starting with "!": leaving the copy
#   (harness.runtime.tool_paths.in_copy), in .git, without a .png or .svg suffix, through a
#   link, or a folder.
def chart_target(workspace: Path, raw: str) -> Path | str:
    got = in_copy(workspace, raw, what="The chart's path", example="charts/sales.png")
    if got.startswith("!"):
        return got
    rel = PurePosixPath(got)
    if not rel.parts or ".git" in rel.parts:
        return (f"!The chart's path must be a file inside your working copy, outside .git, "
                f"e.g. charts/sales.png (not {raw!r}).")
    if rel.suffix.lower() not in (".png", ".svg"):
        return "!The chart's path must end in .png or .svg."
    root = workspace.resolve()
    target = root.joinpath(*rel.parts)
    here = root
    for part in rel.parts:
        here = here / part
        if here.is_symlink():
            return f"!{raw} goes through a link; write the chart to a plain path."
    if target.exists() and not target.is_file():
        return f"!{raw} is a folder."
    if not target.parent.resolve().is_relative_to(root):
        return f"!{raw} is outside your working copy."
    return target


# Draws the chart confined into the scratch folder, then copies it into the working copy.
class ChartExecutor(_DocExecutor):
    # Returns: Where the chart was written (and the PNG for the model), or why not.
    def __call__(self, action: HaskapChartAction, conversation=None) -> HaskapChartObservation:
        if not self.place.can_write:
            return _refuse(HaskapChartObservation, "You may not change files in this step, so "
                           "you cannot write a chart into the working copy.")
        target = chart_target(self.place.workspace, action.path)
        if isinstance(target, str):
            return _refuse(HaskapChartObservation, target[1:])
        fmt = target.suffix.lower()[1:]
        spec = {"kind": action.chart, "format": fmt, "title": action.title,
                "x_label": action.x_label, "y_label": action.y_label, "bins": action.bins,
                "width": action.width, "height": action.height,
                "series": [_series(s, action.chart) for s in action.series]}
        out_dir = self.place.scratch / "charts"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"chart-{self.calls + 1}.{fmt}"
        res = self.ask({"op": "chart", "spec": spec, "out": str(out)}, [out_dir])
        if not res.get("ok"):
            return _refuse(HaskapChartObservation, f"The chart was not drawn: {_failure(res)}")
        data = out.read_bytes()
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.part")
        part.write_bytes(data)
        os.replace(part, target)
        text = (f"Wrote {action.path} ({fmt.upper()}, {res['width']} x {res['height']} px, "
                f"{len(data)} bytes, sha256 {res['sha256'][:16]}). The same data always gives "
                "the same file.")
        return HaskapChartObservation.from_text(
            text=text, image_path=str(target) if fmt == "png" else "", images=self.images)


# Returns: A series as charts.render takes it (only the fields its kind uses).
def _series(s: ChartSeries, kind: str) -> dict:
    if kind == "histogram":
        return {"name": s.name, "values": list(s.values)}
    out = {"name": s.name, "y": list(s.y)}
    if s.x is not None:
        out["x"] = list(s.x)
    return out


_CHART_DESCRIPTION = """Draw a chart for a report into your working copy, as PNG or SVG.

Forms: line (trends; x numbers or labels), bar (categories; grouped for two or more series),
scatter (x and y numbers), histogram (counts of values in bins). Give the data itself. One
fixed palette, a legend for two or more series, labelled axes; the same data always gives the
same file. You see a PNG chart after it is drawn when your model takes images."""


# Registers the chart tool with the SDK.
class HaskapChartTool(ToolDefinition[HaskapChartAction, HaskapChartObservation]):
    name = CHART_NAME

    # Returns: The tool bound to one agent's working copy and scratch folder; a PNG goes to the
    #   model only when its client takes images.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False) -> Sequence[ToolDefinition]:
        from harness.agents import image_gate

        place = _Place(workspace or conv_state.workspace.working_dir,
                       scratch or tempfile.mkdtemp(prefix="haskap-charts-"), can_write)
        return [cls(description=_CHART_DESCRIPTION, action_type=HaskapChartAction,
                    observation_type=HaskapChartObservation,
                    executor=ChartExecutor(place, images=image_gate.of_agent_holder(conv_state)))]


for _name, _cls in ((READ_TOOL, HaskapDocumentReadTool), (QUERY_TOOL, HaskapDataQueryTool),
                    (CHART_TOOL, HaskapChartTool)):
    register_tool(_name, _cls)


# Returns: The SDK tool specs of the Documents tools caps give, for one agent: its working copy,
#   its scratch folder, whether it may write the copy (the chart tool needs it) and the folder
#   of attached files the read and query tools may read too (a Task Planner call's).
def tool_specs(caps, *, workspace: Path | str, scratch: Path | str, can_write: bool,
               attached: str = "") -> list:
    from harness.agents.roles import sdk

    params = {"workspace": str(workspace), "scratch": str(scratch), "can_write": bool(can_write)}
    return [sdk(Tool, name=BY_CAPABILITY[c],
                params={**params, **({"attached": str(attached)}
                                     if attached and c != "make_charts" else {})})
            for c in ("read_documents", "query_data", "make_charts") if c in set(caps or ())]
