# harness/host/given_tools.py
# Purpose: The custom entries a person gave a saved agent as its tools, while the agent does a step
#   of a workflow: each call of one runs that entry as a step of the same run, in a sandbox of its
#   own, with its own accounts, hosts and checks, and gives the agent what it made.
# Used by: harness.host.graph (a saved agent's turn), harness.entries.ask_person (over whose socket the
#   agent's MCP server adapters/_shared/injail/haskap_tools_mcp.py asks), tests/custom_entries.
#
# The agent gains nothing of the entry's but its answer: not its keys, its hosts or its files. The
# entry works on the agent's own working copy, as its manifest says (not at all, reading, or
# changing it), so it can reach no file the agent cannot. While it runs the agent only waits, and
# that does not count against the agent's time limit; its model requests, if it makes any, are on
# the run's spending limit.

from __future__ import annotations

import contextvars
import os
import threading
from pathlib import Path

from harness.custom_entries import tools
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import anchored

# The most of them one agent may run at the same time.
AT_ONCE = 4


# The tools of the saved agent that does node ``node`` of ``run``: ``entries`` are the ids it was
# given. ``folder`` holds their runs' files, ``workspace`` is the agent's working copy, ``route`` and
# ``model`` are the step's. ``away``: whether the agent works on a copy on another machine or in this computer's Linux VM, which
# harness.entries.run knows: then it sees what its tools do here only after its step, when its copy is put back on what is here
# by then (harness.entries.remote, meanwhile).
class Given:
    # Errors: CustomRefused when one of them cannot be used now.
    def __init__(self, run, node, folder: Path, workspace: Path, entries, *, route: str, model: str) -> None:
        self.run, self.node, self.folder = run, node, Path(folder) / "tools"
        self.workspace, self.route, self.model, self.away = Path(workspace), route, model, False
        self.tools: dict[str, tools.Tool] = {}
        for i in entries:
            e, why = tools.usable(i)
            if e is None:
                raise why
            for t in tools.of(e):
                name = t.name if t.name not in self.tools else f"{t.name}_{len(self.tools)}"
                self.tools[name] = t
        # The agent's own admitted call on the run's allowance (harness.entries.step says it).
        self.call_id = ""
        self._n, self._mu = 0, threading.Lock()
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._context = contextvars.copy_context()

    # Says that the agent starts: its calls, which come on threads of their own, are made with this
    #   one's settings of the run.
    def open(self) -> None:
        self._context = contextvars.copy_context()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.tools)

    # Answers one request of the agent's MCP server: {"do": "list"} or {"do": "call", "name",
    #   "arguments"}. ``gone`` says whether the agent still waits.
    # Returns: {"ok", "text"}, with "tools" for the list.
    def handle(self, req: dict, gone) -> dict:
        if req.get("do") == "list":
            return {"ok": True, "text": "", "tools": [self._listed(n, t)
                                                      for n, t in self.tools.items()]}
        t = self.tools.get(str(req.get("name") or ""))
        given = req.get("arguments") if isinstance(req.get("arguments"), dict) else {}
        if t is None:
            return {"ok": False, "text": "There is no such tool."}
        with self._slots:
            with self._mu:
                self._n += 1
                n = self._n
            try:
                ok, text = self._context.copy().run(self._call, t, given, n, gone)
            except CustomRefused as exc:
                ok, text = False, str(exc)
        return {"ok": ok, "text": text}

    def _listed(self, name: str, t: tools.Tool) -> dict:
        schema = {**t.schema, "properties": {**(t.schema.get("properties") or {}), tools.SAVE_TO: {
            "type": "string", "description": "Optional: a folder in your working copy to put the "
                                             "files it makes in, for you to use."}}}
        what = {"rw": " It works in your working copy and may change it.",
                "ro": " It reads your working copy."}.get(t.workspace, "")
        return {"name": name, "title": t.entry_name, "inputSchema": schema,
                "description": f"{t.description}{what} (A tool of {t.entry_name}, a custom entry the "
                               "person gave you; it runs in a sandbox of its own.)"}

    # Runs tool ``t`` with ``args`` as call ``n``. Returns: (whether it finished, what to say).
    def _call(self, t: tools.Tool, args: dict, n: int, gone) -> tuple[bool, str]:
        from harness.entries import step
        from harness.host import graph
        from harness.runtime import proxy as proxy_mod

        run = self.run
        task, named = t.asked(args)
        keep = str(args.get(tools.SAVE_TO) or "").strip()
        keep = "/".join(parts_in(self.workspace, keep)) if keep else ""
        at = self.folder / f"{n}-{t.name}"
        inputs = {k: taken(self.workspace, v, at / "given" / k) for k, v in named.items()}
        workspace = self.workspace
        if t.workspace == "none":
            workspace = at / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
        state = f"{self.node.id}-tool-{n}"
        controls, watching = graph._held_while_paused(
            Path(run.run_dir), self.node.id, lambda: run.stopped() or gone())
        token = proxy_mod._PROXY.set(run.proxy)
        try:
            got = step.run_in(
                run_dir=Path(run.run_dir), folder=at, entry=t.entry, entry_point=t.point,
                workspace=workspace, task_text=task, route=self.route, model=self.model,
                config=run.config, ticket_id=run.run_id, state=state, record=run.record,
                goal=run.goal[:500], project=run.project, controls=controls, inputs=inputs or None,
                within=self.call_id)
        finally:
            proxy_mod._PROXY.reset(token)
            watching.set()
        made = [(o["name"], Path(run.run_dir) / o["path"]) for o in got.get("outputs") or ()]
        files = [(name, f) for name, p in made for f in (
            [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
            if p.is_dir() and not p.is_relative_to(workspace) else [])]
        if got["status"] != "completed":
            why = "; ".join([str(got.get("detail") or ""), *(got.get("problems") or [])])
            return False, f"{t.entry_name} did not finish: {why.strip('; ')[:4000] or got['status']}"
        text = tools.answer(t, files, str(got.get("detail") or ""))
        if keep and files:
            try:
                for _name, f in files:
                    # (A link the agent left there is taken away, never written through.)
                    anchored.unlink(self.workspace, f"{keep}/{f.name}")
                    anchored.write_bytes(self.workspace, f"{keep}/{f.name}", f.read_bytes())
                text += f"\n\nIts files are in {keep}/" + (
                    " of the project, where they come into view once this step is over: you work on another machine."
                    if self.away else ".")
            except OSError as exc:
                text += f"\n\nIts files could not be put in {keep}/ ({exc.strerror or exc})."
        if self.away and (named or t.workspace != "none"):
            text += "\n\n(You work on another machine: it saw your files as they were when you started" + (
                ", and what it changed in them comes into view once this step is over"
                if t.workspace == "rw" else "") + ".)"
        return True, text


# Returns: The parts of the path ``rel`` in the working copy ``workspace``.
# Errors: CustomRefused for one that is not in it.
def parts_in(workspace: Path, rel: str) -> list[str]:
    try:
        if Path(rel).is_absolute():
            rel = Path(rel).relative_to(workspace).as_posix()
        names = anchored.parts_of(rel)
        if ".git" in names:
            raise ValueError(rel)
    except (OSError, ValueError) as exc:
        raise CustomRefused("“{path}” is not in the working copy.", path=rel[:200]) from exc
    return names


# Copies the file or folder ``rel`` ("." for all of it) of the working copy ``workspace`` into
#   ``dest``, for an entry to read: no link in it is followed, as an agent may change it meanwhile,
#   and its .git is left out.
# Returns: The copy. Errors: CustomRefused when it is not there.
def taken(workspace: Path, rel: str, dest: Path) -> Path:
    rel = "" if rel in (".", "./") else "/".join(parts_in(workspace, rel))
    src = Path(workspace) / rel
    rows = [rel]
    if src.is_dir() and not src.is_symlink():
        dest.mkdir(parents=True, exist_ok=True)
        rows = []
        for d, dirs, files in os.walk(src):
            dirs[:] = [x for x in dirs if x != ".git"]
            rows += [(Path(d) / f).relative_to(workspace).as_posix() for f in files]
    else:
        dest = dest / src.name
    for row in rows:
        try:
            data = anchored.read_bytes(workspace, row)
        except anchored.UnsafePath:
            continue                        # (A link, or no plain file.)
        if data is None:
            continue
        to = dest if row == rel else dest / Path(row).relative_to(rel or ".")
        to.parent.mkdir(parents=True, exist_ok=True)
        to.write_bytes(data)
    if not dest.exists():
        raise CustomRefused("“{path}” is not in the working copy.", path=rel[:200])
    return dest


# While the block runs, the agent's place on its plan is offered to the tools it calls, which would
#   else wait for it to end (harness.subscription.account_slots; harness.host.lead does the same).
class places:
    def __enter__(self):
        from harness.subscription import account_slots

        self._token = account_slots.TEAM.set(account_slots.Loan(account_slots.TEAM.get()))
        return self

    def __exit__(self, *_exc) -> None:
        from harness.subscription import account_slots

        account_slots.TEAM.reset(self._token)


__all__ = ("Given", "places", "taken")
