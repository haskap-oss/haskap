# harness/agents/browser_tool.py
# Purpose: The browser roles' tool: actions against the application under test.
# Used by: harness.agents.roles (imports BROWSER_TOOL for the browser roles' tool lists);
#   the OpenHands SDK tool registry through register_tool at import.
#
# One action per call, or several in order (op "steps"). The session behind it is
# harness.specialists.browser: the application and a headless Chrome in a
# bubblewrap sandbox without network apart from its own loopback. The tool holds
# no state beyond that session. Assertions are executed and judged by the browser
# worker, not by the model; screenshots are returned as images so a vision model
# sees the page it acts on.

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from openhands.sdk.llm import ImageContent, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import BaseModel, Field

BROWSER_TOOL = "HaskapBrowserTool"

_DESCRIPTION = """Use the application under test in a real browser: one action per call, or
several in one call with op steps.

Paths are on the application only (start with /); the browser cannot reach any
other site. Actions:
* goto(path) opens a page. back goes back.
* click(selector), fill(selector, text), press(key[, selector]), select(selector, value),
  check(selector), hover(selector), wait_for(selector[, state]).
* read(selector) returns an element's text.
* screenshot([name, full_page]) returns an image of the page.
* viewport(width, height) changes the window size.
* assert_visible(selector), assert_text(selector, text), assert_url(contains),
  assert_count(selector, count), assert_value(selector, value or contains): the
  harness checks these and records whether each held. They are the only results
  that count as checks.
* assert_value checks what an input, textarea or select holds now (typed, or set
  by the page): exactly value, or containing contains. A [value=...] selector
  matches the value attribute in the page's HTML, not what the field holds: to
  check a field's contents, use assert_value.

* steps(steps) runs a list of the actions above in order, in one call: for
  example fill, fill, click, then the assertions about the page that results. It
  stops at the first action that fails (an assertion that does not hold is
  reported and the steps go on). Every step is recorded and every assertion
  checked exactly as when sent alone.

Selectors are CSS or Playwright text selectors, for example #save,
button:has-text("Save") or text=Sign in."""

# The ops one step may be (any but steps itself), and how many one call runs.
OPS = ("goto", "click", "fill", "press", "select", "check", "hover", "wait_for", "screenshot",
       "viewport", "read", "assert_visible", "assert_text", "assert_url", "assert_count",
       "assert_value", "back")
MAX_STEPS = 20


# The fields an action may carry; which ones apply depends on op. A pydantic model: its
# Field descriptions are part of the tool schema the model sees.
class _Fields(BaseModel):
    path: str | None = Field(default=None, description="goto: a path on the application, e.g. /")
    selector: str | None = Field(default=None, description="The element the action is about.")
    text: str | None = Field(default=None, description="fill: the text to type. assert_text: "
                                                       "the text the element must contain.")
    key: str | None = Field(default=None, description="press: a key such as Enter or ArrowDown.")
    value: str | None = Field(default=None, description="select: the option value. assert_value: "
                                                         "what the field must hold, exactly.")
    contains: str | None = Field(default=None, description="assert_url: text the URL must contain. "
                                                           "assert_value: text the field must hold.")
    count: int | None = Field(default=None, description="assert_count: how many must match.")
    name: str | None = Field(default=None, description="screenshot: a short name for it.")
    full_page: bool | None = Field(default=None, description="screenshot: the whole page.")
    width: int | None = Field(default=None, description="viewport: width in pixels.")
    height: int | None = Field(default=None, description="viewport: height in pixels.")
    state: str | None = Field(default=None, description="wait_for: visible, hidden or attached.")


# One step of a steps call: any op except steps itself.
class BrowserStep(_Fields):
    op: Literal[OPS] = Field(description="The action.")  # type: ignore[valid-type]


# One tool call: a single action, or op="steps" with up to MAX_STEPS actions.
class HaskapBrowserAction(_Fields, Action):
    op: Literal[(*OPS, "steps")] = Field(description="The action.")  # type: ignore[valid-type]
    steps: list[BrowserStep] | None = Field(
        default=None, max_length=MAX_STEPS,
        description=f"steps: up to {MAX_STEPS} actions run in order in this one call.")


# The tool's answer: text, plus the screenshots taken, returned to the model as images.
class HaskapBrowserObservation(Observation):
    shot_path: str | None = None
    # Every screenshot a steps call took, in order (shot_path is the last).
    shot_paths: list[str] = Field(default_factory=list)
    # Whether the screenshots may go to the model (harness.agents.image_gate): the
    # executor sets it on every answer with screenshots; a text-only answer (a refusal)
    # keeps the default, and the model client's own vision setting still holds.
    images: bool = True

    # Returns the text content followed by every listed screenshot that still exists on disk,
    # as PNG data URLs (shot_paths, or shot_path when shot_paths is empty); without images,
    # image_gate.NOTE in place of each.
    # Side effects: reads the screenshot files.
    @property
    def to_llm_content(self) -> Sequence[TextContent | ImageContent]:
        from harness.agents import image_gate

        out = list(super().to_llm_content)
        for shot in self.shot_paths or ([self.shot_path] if self.shot_path else []):
            if not Path(shot).exists():
                continue
            if not self.images:
                out.append(TextContent(text=image_gate.NOTE))
                continue
            data = base64.b64encode(Path(shot).read_bytes()).decode()
            out.append(ImageContent(image_urls=["data:image/png;base64," + data]))
        return out



# Returns the page the browser starts on: the launch's open.path; "/" by default. Same rule
# as harness.specialists.runners._open_path.
def open_path(app: dict | None) -> str:
    opened = app.get("open") if isinstance(app, dict) else None
    return str((opened if isinstance(opened, dict) else {}).get("path") or "/")


# Runs browser tool calls against one lazily opened session. A lock serialises calls and
# close; a start failure is remembered so later calls do not retry.
class BrowserExecutor(ToolExecutor[HaskapBrowserAction, HaskapBrowserObservation]):
    """Opens the session on first use and closes it with the conversation."""

    # Stores the session settings; no session is started here.
    def __init__(self, app_dir: str, artifacts: str, app: dict | None, seconds: int,
                 viewport: list[int]) -> None:
        self.app_dir, self.artifacts, self.app = app_dir, artifacts, app
        self.seconds, self.viewport = seconds, viewport
        # Whether screenshots may go to the model (image_gate); set by create.
        self.images = False
        self._session = None
        self._failed = ""
        self._opened = False
        self._lock = threading.Lock()

    # Opens the browser session once.
    # Returns: the session, or None when it failed to start (now or on an earlier call).
    # Errors: catches BrowserError and OSError from harness.specialists.browser.session.
    # Side effects: on a start failure, writes start-failed.txt and start-failed.json in the
    #   artifacts directory; the failure is remembered and never retried.
    def _open(self):
        from harness.specialists import browser

        if self._session is None and not self._failed:
            try:
                self._session = browser.session(Path(self.app_dir), Path(self.artifacts), self.app,
                                                viewport=tuple(self.viewport), seconds=self.seconds)
            except (browser.BrowserError, OSError) as exc:
                self._failed = str(exc)
                Path(self.artifacts).mkdir(parents=True, exist_ok=True)
                (Path(self.artifacts) / "start-failed.txt").write_text(self._failed)
                (Path(self.artifacts) / "start-failed.json").write_text(json.dumps(
                    getattr(exc, "failure", {}) or {"phase": "sandbox", "log": self._failed},
                    indent=1))
        return self._session

    # Runs one action, or a steps list in order, under the session lock.
    # Returns: one observation with every step's lines and screenshots. Stops at the first step
    #   that fails; an assertion that does not hold is not a failure here. An empty steps list
    #   or an application that could not start gives an error observation.
    # Side effects: opens the session on first use (through _open).
    def __call__(self, action: HaskapBrowserAction, conversation=None) -> HaskapBrowserObservation:
        if action.op == "steps" and not action.steps:
            return HaskapBrowserObservation.from_text(text="steps: give at least one action", is_error=True)
        todo = action.steps if action.op == "steps" else [action]
        lines: list[str] = []
        shots: list[str] = []
        ok = True
        with self._lock:
            s = self._open()
            if s is None:
                return HaskapBrowserObservation.from_text(
                    text=f"The application could not be started: {self._failed}", is_error=True)
            for n, step in enumerate(todo or [], 1):
                if action.op == "steps":
                    lines.append(f"step {n}:")
                got, shot, ok = self._one(s, step)
                lines += got
                shots += [shot] if shot else []
                if not ok:
                    if len(todo or []) > n:
                        lines.append(f"stopped: step {n} failed, so the {len(todo) - n} after it "
                                     "were not run")
                    break
        return HaskapBrowserObservation.from_text(text="\n".join(lines), is_error=not ok,
                                                  shot_path=shots[-1] if shots else None,
                                                  shot_paths=shots, images=self.images)

    # Sends one action to the session (the caller holds the lock).
    # Returns: (report lines, screenshot path or "", whether the action was carried out). An
    #   assertion that did not hold still counts as carried out; its result is the check's.
    # Side effects: before the first action other than goto or viewport, sends a recorded goto
    #   to open_path(app), since a new session's page is about:blank.
    def _one(self, s, action) -> tuple[list[str], str, bool]:
        req = {k: v for k, v in action.model_dump(mode="json").items()
               if v is not None and k in BrowserStep.model_fields}
        first = ""
        if not self._opened and action.op not in ("goto", "viewport"):
            # A new session's page is about:blank: the application is
            # opened first (a recorded step, so a replay does the same),
            # rather than the action failing on an empty page.
            path = open_path(self.app)
            got = s.request({"op": "goto", "path": path})
            first = (f"The browser had just started on about:blank, so Haskap opened "
                     f"{path} first: {'ok' if got.get('ok') else 'failed'}.")
        self._opened = self._opened or action.op != "viewport" or bool(first)
        r = s.request(req)
        lines = ([first] if first else []) + [
            f"{r.get('op', action.op)}: {'ok' if r.get('ok') else 'failed'}"
                 + (f" ({r['result']})" if r.get("result") else "")]
        if r.get("assertion"):
            a = r["assertion"]
            lines.append(f"assertion {a['id']} {'PASSED' if a['passed'] else 'FAILED'}: expected "
                         + ("a value containing " if a.get("match") == "contains" else "")
                         + f"{a.get('expected')!r}, found {a.get('actual')!r}")
            if a.get("note"):
                lines.append(f"note: {a['note']}")
        if r.get("url"):
            lines.append(f"page: {r['url']} ({r.get('title', '')})")
        for k, label in (("console_errors", "console error"), ("page_errors", "page error"),
                         ("blocked", "blocked request to another site")):
            for item in r.get(k) or []:
                lines.append(f"{label}: {item}")
        shot = (r.get("screenshot") or {}).get("path") or ""
        if shot:
            lines.append(f"screenshot {r['screenshot']['id']} at {r['screenshot']['viewport']}")
        return lines, shot, bool(r.get("ok"))

    # Closes the session, if one was opened, and writes its result to session.json.
    def close(self) -> None:
        with self._lock:
            if self._session is not None:
                result = self._session.close()
                (Path(self.artifacts) / "session.json").write_text(json.dumps(result, indent=1))
                self._session = None
                self._opened = False


# Registers the browser tool with the SDK.
class HaskapBrowserTool(ToolDefinition[HaskapBrowserAction, HaskapBrowserObservation]):
    # Returns the tool bound to one application and artifacts directory; the session is not
    # started here (the executor opens it on first use). Screenshots go to the model only
    # when the agent's model client takes images (image_gate.of_agent_holder).
    # Errors: ValueError when app_dir or artifacts is empty.
    @classmethod
    def create(cls, conv_state, app_dir: str = "", artifacts: str = "",  # type: ignore[override]
               app: dict | None = None, seconds: int = 900,
               viewport: list[int] | None = None) -> Sequence[ToolDefinition]:
        if not app_dir or not artifacts:
            raise ValueError("a browser tool needs the application directory and an artifacts directory")
        from harness.agents import image_gate

        executor = BrowserExecutor(app_dir, artifacts, app, seconds, list(viewport or [1280, 800]))
        executor.images = image_gate.of_agent_holder(conv_state)
        return [cls(description=_DESCRIPTION, action_type=HaskapBrowserAction,
                    observation_type=HaskapBrowserObservation, executor=executor)]



register_tool(BROWSER_TOOL, HaskapBrowserTool)
