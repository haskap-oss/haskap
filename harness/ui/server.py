# harness/ui/server.py
# Purpose: The owner's local HTTP server for the browser UI: serves the page and its API, reads run records, and starts runs, turns and publishes.
# Used by: harness.cli (harness ui); scripts/demo_ui.py and scripts/demo_walkthrough.py through
#   tests.support.standin; tests under tests/ui, tests/github, tests/journeys and others.
#
# The owner's local HTTP server: the page, its API over the run records, and the
# children it starts (runs, resumes, Task Planner turns, commit-message drafting, publishes).
# Locality: serve() binds the socket to 127.0.0.1 only. Every request is also checked
# for a loopback Host header, or the remote-access address while remote access is on
# and the request came through the gateway (Handler._host_is_loopback), so a page
# served elsewhere cannot rebind its name onto this server (DNS rebinding).
# Owner sign-in: loopback is not a boundary between local principals, and this server
# can publish with the GitHub token. Every request except the page, its static files,
# /healthz, the sign-in steps (/api/auth/*) and the setup steps (/api/setup/*, which
# need a setup grant from a local browser instead) needs the owner's session in the
# X-Haskap-Session header, never a cookie (a browser would send a cookie to every port
# on 127.0.0.1, including a server an agent starts). Handler._locked answers 401 for a
# request without a valid session. A session is issued only after the enrolled owner's
# password and the emailed code (harness.access). The same check applies to a browser
# on this computer, one through the HTTPS gateway and one through an SSH tunnel.
# Writes: every POST, PUT and DELETE must also look like the page's own fetch
# (Handler._write_is_same_site: JSON content type, and an Origin, when sent, that is
# this server's loopback address and port or the remote-access origin through the
# gateway). A cross-site page has no session and also fails this check.
# Agents run in harness.runtime.sandbox without the owner's home directory (so without
# the browser profile and session files); they can open a TCP connection to this port,
# and without the session every request is refused.
# Not protected against: code running unsandboxed as the owner can read the browser
# profile's storage.
# What the server does: reads run records (this package writes no file itself;
# tests/ui/test_ui.py checks the ASTs for write-mode open() and the Path/shutil write
# calls; os.open, used for the children's stderr files, is not among them); starts
# runs, resumes and publishes as detached child processes with an argv list and no
# shell, stdout to DEVNULL and stderr to a 0600 file beside the control record; runs a
# "harness spec-turn" child per conversation message (at most planner_max_calls Task
# Planner calls) and a sandboxed "harness git-draft" child per drafting call, each of
# which dies with the thread waiting for it; keeps control of what it
# started across restarts (harness.runtime.run_control: control records in the state
# directory, control_reattached and run_orphaned appended to a run's audit log); and
# causes the writes a person asks for, each made by the module that owns it
# (conversations and attachments, tickets, the GitHub token and clones, provider keys
# and switches, agent profiles and settings, saved teams, remote access, execution
# hosts, checkpoint and continuation decisions). Approving a Git operation records its
# authorization (harness.github.stages: also a decline, and a pull request state GitHub
# reported) and spawns "harness publish --authorization", which re-verifies the
# candidate, makes the final commit, pushes it, opens or marks ready or merges the pull
# request, and writes each step to the publication record.
# The owner's controls are the only input it passes to a run in flight: Stop (SIGTERM,
# then whatever still runs after the grace period is killed), Pause of a loop (a
# request the loop engine reads at its next safe point) and steering instructions
# (harness.delegation.steering). It never passes anything between a run's agents.

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlparse

from harness.config import PipelineConfig
from harness.record import events
from harness.record.jsonl import read_text_safely
from harness.runtime import child_reaper
from harness.runtime.run_env import subprocess_env
from harness.ui import reader, story, working_copy

# The connections whose web search Check again is in progress (one at a time
# per connection: ``UIState.search_check_again``).
_SEARCH_CHECKS: set[str] = set()
_SEARCH_CHECKS_LOCK = threading.Lock()


HERE = Path(__file__).resolve().parent
INDEX = HERE / "index.html"
# Parts of the page kept in files of their own (``page/*.js``, in name order),
# added to it as inline scripts before ``</body>``: the page's policy allows
# only its own inline script, and nothing in a request names one.
PAGE_PARTS = HERE / "page"


# Returns the page as served: index.html with each page/*.js part (in name order) added
# as an inline script before </body> ("</script" inside a part escaped), and every
# asset reference versioned by digest (asset_version.versioned). A demo's sentence
# (`demo`, escaped) is its banner, in the page before the first paint: nothing moves
# when the page's own script runs.
# Errors: OSError through read_bytes when a page file cannot be read.
def page_bytes(demo: str = "") -> bytes:
    import html as _html

    from harness.ui import asset_version

    html = INDEX.read_bytes()
    if demo:
        at = html.find(b'<div class="app">')
        banner = ('<body class="demo"><div class="demo-banner">' + _html.escape(demo)
                  + "</div>\n").encode()
        html = html[:at] + banner + html[at:] if at >= 0 else html
    parts = sorted(PAGE_PARTS.glob("*.js")) if PAGE_PARTS.is_dir() else []
    if not parts:
        return asset_version.versioned(html, ASSET_FILES)
    extra = b"".join(b"<script>\n" + b"<\\/script".join(p.read_bytes().split(b"</script"))
                     + b"\n</script>\n" for p in parts)
    at = html.rfind(b"</body>")
    return asset_version.versioned(html[:at] + extra + html[at:] if at >= 0 else html + extra,
                                   ASSET_FILES)
# The brand assets and the bundled font, served by name from this fixed table:
# nothing in a request is joined into a path.
ASSETS = HERE / "assets"
_ASSET_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                ".woff2": "font/woff2", ".webmanifest": "application/manifest+json",
                ".txt": "text/plain; charset=utf-8"}
ASSET_FILES = {p.relative_to(ASSETS).as_posix(): p for p in ASSETS.rglob("*")
               if p.is_file() and p.suffix in _ASSET_TYPES} if ASSETS.is_dir() else {}
# The page may load only from this server: its own inline script and styles,
# and the assets above. A font, image or request to anywhere else is refused
# by the browser.
# The frames it embeds are its own model viewer (harness.ui.cad_model, /cad-frame/), the 3D
# viewer of a glTF result (harness.ui.model_frame, /model3d-frame/, sandboxed by its own policy),
# the PDF viewer of a PDF result (harness.ui.pdf_view, /pdf-frame/, sandboxed by its own policy)
# and a run's web or game build (harness.ui.result_view, /result-frame/, sandboxed by its own
# policy). Audio and video results play from blobs the page fetched itself (media-src blob:).
PAGE_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
               "font-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
               "frame-src 'self'; media-src blob:; "
               "manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

# Only these hosts are served. A request arriving with any other Host header is
# refused: it did not come from a browser that typed this address.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

MAX_BODY = 64 * 1024

# The writes after which the project context index is woken (Handler.do_POST): a new
# conversation or message, a conversation's or a project's change, a run's start or decision.
CONTEXT_WRITES = ("/api/session", "/api/conversation/", "/api/project/", "/api/projects",
                  "/api/run")

# The session travels in this header, never a cookie: a cookie for 127.0.0.1
# is sent to every port on it, including a server an agent starts.
SESSION_HEADER = "X-Haskap-Session"

# What a proxy adds to a request it forwards. The HTTPS gateway connects over
# loopback, so these, not the connection, say a request came through it.
_FORWARDING_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                       "X-Forwarded-Port", "Forwarded", "X-Real-IP", "Via")

# The longest one spec request may take before its child is stopped. Several
# agent turns, each normally well under a minute; a turn that runs this long
# has hung, and without a limit it would hold the session's lock until restart.
SPEC_TURN_SECONDS = 20 * 60
# The longest one drafting call (harness.github.drafts) may take before its child is stopped
# and the records' own draft is used: one request, two at most.
GIT_DRAFT_SECONDS = 5 * 60

# The most diff text one response carries. A candidate larger than this is
# still approvable (the approval is of the commit, which is named), but the
# page says it is showing part of it and where the rest is.
DIFF_CAP = 400_000

# Where a person deletes (revokes) a personal access token on GitHub: Haskap
# forgets the token on Disconnect, and revoking it there is the owner's step.
# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#deleting-a-personal-access-token
GITHUB_TOKEN_SETTINGS = "https://github.com/settings/tokens"

# How many agent turns one request may take before handing control back. Bounds
# a model that keeps producing tickets the gate rejects: without it, one click
# could spend the stage ceiling on a loop nobody is watching. The default of
# ``HASKAP_PLANNER_MAX_CALLS`` (``planner_max_calls``).
MAX_AGENT_TURNS_PER_REQUEST = 4


# Returns the Task Planner calls one message may take: HASKAP_PLANNER_MAX_CALLS (at
# least 1), else MAX_AGENT_TURNS_PER_REQUEST when it is unset or not a number. Read at
# each turn.
def planner_max_calls() -> int:
    from harness.paths import env

    try:
        return max(1, int((env("PLANNER_MAX_CALLS", "") or "").strip()))
    except ValueError:
        return MAX_AGENT_TURNS_PER_REQUEST


# Ends proc and every process under it (run_control.end_tree): SIGTERM first, then
# SIGKILL after grace seconds for whatever of the tree still runs, each process verified
# by pid and start time right before its signal. Nothing happens when proc has exited.
def _end_process_tree(proc: subprocess.Popen, grace: float) -> None:
    import time

    from harness.runtime import run_control

    ident = run_control.identify(proc.pid) if proc.poll() is None else None
    if ident is not None:
        run_control.end_tree(ident, deadline=time.time() + grace)


# A wrapper that makes ``argv`` die when the thread that started it ends (and
# so when the UI is killed or crashes): PR_SET_PDEATHSIG, set before the exec
# (it is kept across it). The signal is tied to the forking thread, so the
# wrapper must be started from a thread that waits for the child. If the
# parent is already gone before the setting took hold, nothing starts.
_DIE_WITH_PARENT = (
    "import ctypes, os, signal, sys\n"
    "ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)\n"
    "if os.getppid() != int(sys.argv[1]):\n    sys.exit(1)\n"
    "os.execvp(sys.argv[2], sys.argv[2:])\n")


# Returns argv wrapped in _DIE_WITH_PARENT (run with this interpreter in isolated mode),
# so the child receives SIGKILL when the thread that forked it ends.
def _dies_with_this_thread(argv: list[str]) -> list[str]:
    import os

    if sys.platform == "darwin":
        from harness.runtime import macos_process
        parent = macos_process.stat(os.getpid())
        if parent is None:
            raise RuntimeError("the native supervisor could not identify its parent")
        return [sys.executable, "-I", "-S", str(Path(__file__).resolve().parents[1] / "runtime" / "macos_keeper.py"),
                "", "--parent", str(os.getpid()), parent["start"], "--", *argv]
    return [sys.executable, "-I", "-S", "-c", _DIE_WITH_PARENT, str(os.getpid()), *argv]


# Raised in run_spec_turn when this window stopped before the turn's child started.
class _WindowStopping(Exception):
    pass


# A child run this process started: its run id, process and stderr file.
@dataclass
class StartedRun:
    run_id: str
    process: subprocess.Popen
    # What the child printed on stderr (``StderrFile``): said on
    # the run page when it exits before writing its record.
    stderr: StderrFile | None = None


# A child's stderr in a file beside its control record (the state directory, 0600;
# harness.runtime.run_control), never in the run's record. A file, not a pipe: a run that
# outlives a restarted UI would otherwise fail at its next write to stderr.
class StderrFile:
    LIMIT = 6000

    # Stores the file's path.
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # Returns the file's text bounded to LIMIT bytes of its head and of its tail (with the
    # number of bytes cut between them) and redacted (harness.record.rerun_logs.redact);
    # "" when it cannot be read. wait is accepted and ignored.
    def text(self, wait: float = 1.0) -> str:
        from harness.record.rerun_logs import redact

        del wait                         # what was written is there already
        try:
            with open(self.path, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(0)
                head = fh.read(self.LIMIT)
                tail = b""
                if size > 2 * self.LIMIT:
                    fh.seek(size - self.LIMIT)
                    tail = fh.read(self.LIMIT)
                elif size > self.LIMIT:
                    tail = fh.read()
        except OSError:
            return ""
        cut = size - len(head) - len(tail)
        body = head.decode("utf-8", "replace") + (
            f"\n[... {cut} bytes cut ...]\n" if cut > 0 else "") + tail.decode("utf-8", "replace")
        return redact(body).strip()


# Returns a cache key for an append-only record: (mtime_ns, size). A confined process
# can reset a file's time, never shrink or rewrite it.
# Errors: OSError through stat().
def _version(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_mtime_ns, st.st_size


# Everything the server holds: where to read (config, runs, archive, tickets), the
# runs, turns, drafting and criterion-check children, publishes and sign-in attempts it started, the browser's launch choices
# (target and test command), per-session locks, idempotent request results, and the
# run-control registry. In memory, apart from the control records the registry writes
# and the target remembered in the state folder. Its lock (_lock) guards the shared
# maps; _conv_lock serialises every write this process makes to a conversation.
class UIState:
    # Sets up the state for config, registers the record-reclaim config and the lineage
    # roots, and creates the run-control registry (the window's own process identity).
    def __init__(self, config: PipelineConfig, config_path: Path,
                 tickets_root: Path, target_args: Sequence[str] = ()) -> None:
        self.config = config
        self.config_path = config_path
        self.tickets_root = Path(tickets_root)
        # A record whose mode an agent changed is made readable again when a
        # read is refused (owner access only, never content; see
        # harness.record.reclaim).
        from harness.record import reclaim

        reclaim.register_config(config)
        # The flags that chose this UI's target (`--repo`, `--self`,
        # `--test-command`), handed on to every run it starts, so a run
        # launched here works on the repository the UI is showing. Without
        # them `harness run` would take the default, which for an objective
        # is a brand-new project.
        self.target_args = tuple(target_args)
        # A target chosen in the browser, overriding the flags this server was
        # started with. Not written to the config (a target is a launch
        # parameter like a mode); the last one chosen is kept in the state
        # folder and chosen again at the next start (``restore_target``).
        self.target_override: Path | None = None
        # How the chosen target runs its suite, when it is not the config's
        # default. Chosen with the target and handed to every run as
        # `--test-command`, as the CLI flag would be.
        self.test_command_override: str = ""
        # What ``restore_target`` did at start: {"path", "restored", "why"}.
        self.target_restore: dict | None = None
        # Set only by the demo scripts (scripts/demo_ui.py, scripts/demo_walkthrough.py,
        # through tests.support.standin.start_ui): a sentence every page shows at the
        # top, so a screen built from simulated data can never be mistaken for
        # a real one.
        self.demo: str = ""
        # checkout -> its GitHub repository and branch, asked of git once.
        self._origins: dict[str, dict] = {}
        self.runs_root = Path(config.runs_root).resolve()
        self.archive_root = Path(config.resolved_archive_root)
        # The places a lineage is looked for in, once (harness.record.lineage).
        from harness.record import lineage
        lineage.register(self.runs_root, self.archive_root)
        self.started: dict[str, StartedRun] = {}
        # GitHub: where the API and git live (overridable so the whole path can
        # be exercised against local stand-ins), where clones go, and the
        # publish children this process spawned.
        from harness.github.clones import clones_root
        from harness.github.remote import GITHUB_WEB
        self.github_api = "https://api.github.com"
        # GitHub itself unless a test stands a local repository in for it. The
        # clone builds its URL from this, so it is never empty.
        self.github_git = GITHUB_WEB
        self.github_transport = None
        self.clones_root = clones_root()
        self._github_web = GITHUB_WEB
        self.publishing: dict[str, subprocess.Popen] = {}
        # Every child the UI starts goes through here, so a test can capture
        # the argv without replacing subprocess.Popen for the whole process.
        # The argv a test sees is the child's own: a run's keeper is added below
        # it (popen).
        self.spawn = self.popen
        self._summaries: dict[tuple, object] = {}
        self._lock = threading.Lock()
        # One spec turn at a time. Two browser tabs on one session must not
        # become two model calls on one transcript.
        self._session_locks: dict[str, threading.Lock] = {}
        # Every write this process makes to a conversation happens under this
        # lock: a turn is marked running before its child starts and ended
        # after it exits, so the child and this process never write at once.
        self._conv_lock = threading.Lock()
        # Agent turns this process is running: the thread waiting on each
        # sandboxed child, by session. The session file says a turn is
        # running; this says the process asking is the one running it.
        self._turns: dict[str, threading.Thread] = {}
        # The turn's process, by session, while it runs; and the sessions whose
        # owner pressed Stop on the running turn (``stop_turn``).
        self._turn_procs: dict[str, subprocess.Popen] = {}
        # The drafting children running now, by drafting id (run_git_draft), and whether
        # this window is stopping (stop_drafts, stop_checks): then none is started and each
        # is ended.
        self._draft_procs: dict[str, subprocess.Popen] = {}
        # Held while Designer drafts an agent's text (run_designer_draft): one at a time.
        self._designer_draft_lock = threading.Lock()
        # The targeted criterion-check children running now (run_criterion_tests).
        self._check_procs: dict[str, subprocess.Popen] = {}
        self._drafts_stopping = threading.Event()
        self._turn_stops: set[str] = set()
        # Set when this window stops (stop_turns): no Task Planner turn child starts after it.
        self._turns_stopping = threading.Event()
        self._allowances: dict[str, float | None] = {}
        # Requests already acted on (a run started, a run resumed), so a
        # resent request returns what the first began instead of beginning a
        # second. In memory, like the processes they started.
        self._requests: dict[str, dict] = {}
        # Sign-ins in progress (harness.subscription.openai_signin), by id,
        # and the scheduler that resumes runs paused at a plan limit.
        self._attempts: dict[str, object] = {}
        self.continuations = None
        # Every run and turn this UI starts is written down with its process's
        # identity and held by this process (harness.runtime.run_control), so
        # a UI restarted later finds it, takes control of it, and can stop it.
        from harness.runtime import run_control

        self.control = run_control.Registry(self.runs_root)
        self.control.holder_info = lambda: {"port": getattr(self, "port", None)}
        # Runs this process controls but did not start (taken over from a
        # window that ended): run id -> when.
        self._reattached: dict[str, float] = {}
        self._stopping: set[str] = set()
        # Held while a stop is decided and begun: one SIGTERM however many ask at once.
        self._stop_lock = threading.RLock()
        self._spawn_local = threading.local()
        self._spawning: set[str] = set()
        # Revision runs whose start is recorded (revision_started) and whose process is not yet
        # in started: they are starting, not ended (_revision_run_state).
        self._revisions_starting: set[str] = set()
        self._finishing = threading.Lock()
        self._publish_lock = threading.Lock()
        # This process, as its control records name the window that started a run.
        import os

        me = run_control.identify(os.getpid())
        self._me = me.as_dict() if me is not None else {}
        self._control_stop = threading.Event()
        self._control_thread: threading.Thread | None = None

    # Starts, once, the scheduler that resumes runs set to continue when their plan limit
    # resets (harness.subscription.continuation.Scheduler); the intent is on disk, so a
    # restart picks up where it was.
    # Side effects: Starts the scheduler's thread.
    def start_continuations(self) -> None:
        from harness.subscription.continuation import Scheduler

        if self.continuations is None:
            # Nothing decided for a run whose own process is still there
            # (_original_running, not waited for: one scan never holds up the
            # other runs); the next scan, SCAN_SECONDS later, decides it.
            self.continuations = Scheduler(
                self.runs_root, lambda run_id, approval_id: self._resume_with(
                    run_id, approval_id), busy=lambda run_id: bool(
                    self._original_running(run_id)))
            self.continuations.start()

    # ---- Run control across restarts -------------------------------------
    #
    # harness.runtime.run_control: every run and turn this UI starts is
    # written down with its process's verified identity, and held by this
    # process. A window started later reconciles those records: a run whose
    # window ended is taken over (Stop works again), a stop that window began
    # is finished, and a run whose process is gone without an ending is
    # recorded as such (``run_orphaned``), with Resume as for any interrupted
    # run. A run another live window holds is left to it.

    CONTROL_SCAN_SECONDS = 5.0

    # Reconciles the run-control records now, then every CONTROL_SCAN_SECONDS until
    # stop_control: a run whose window ended is taken over (Stop works again), a stop that
    # window began is finished, and a run whose process is gone without an ending is
    # recorded as run_orphaned. A run another live window holds is left to it.
    # Side effects: Starts a daemon thread (once).
    def start_control(self) -> None:
        if self._control_thread is not None:
            return
        self._control_done: set[str] = set()
        self.control_scan()

        # Runs control_scan every CONTROL_SCAN_SECONDS until stopped; an error is printed to
        # stderr and the next scan tries again.
        def loop() -> None:
            while not self._control_stop.wait(self.CONTROL_SCAN_SECONDS):
                try:
                    self.control_scan()
                except Exception as exc:  # noqa: BLE001 - the next scan tries again
                    print(f"run control: {type(exc).__name__}: {exc}", file=sys.stderr)

        self._control_thread = threading.Thread(target=loop, name="run-control", daemon=True)
        self._control_thread.start()

    # Stops the scan, the conversation cleanup and the project context index (after its
    # current pass), and releases every run this window controls (another window takes them over),
    # stops the drafting and targeted criterion-check children, and ends the SSH hosts' shared connections
    # (harness.runtime.exec_hosts.close_all).
    def stop_control(self) -> None:
        from harness.runtime import exec_hosts

        self._control_stop.set()
        sweeper = getattr(self, "conversation_sweeper", None)
        if sweeper is not None:
            sweeper.stop()
        indexer = getattr(self, "context_indexer", None)
        if indexer is not None:
            indexer.stop(wait=10.0)
        self.control.release_all()
        self.stop_drafts()
        self.stop_checks()
        exec_hosts.close_all()

    # Wakes the project context index (harness.context.project_indexer) after a change it may
    # need to index: a message, an answer, a run started or ended, a project change. Nothing
    # when it does not run; it never indexes in the caller's thread.
    def wake_context(self) -> None:
        import contextlib

        indexer = getattr(self, "context_indexer", None)
        if indexer is not None:
            # A failure here: the next timed pass indexes it.
            with contextlib.suppress(Exception):
                indexer.wake()

    # Hands conversation sid's next Task Planner turn the person's enabled workflows as they
    # are now (harness.agents.spec.custom_set, saved in Session.custom_workflows, at most
    # spec.CUSTOM_SET_MAX): the turn runs in a sandbox that cannot read the saved workflows,
    # so it proposes and resolves them from this set. The setup and Start read the saved ones
    # again. A failure leaves the set as it was (a workflow not in it is said "could not be
    # used", never replaced unseen).
    def _hand_workflows(self, sid: str) -> None:
        from harness.agents import spec
        from harness.decide import spec_session

        try:
            handed = spec.custom_set()
            with self._conv_lock:
                s = spec_session.load(self.tickets_root, sid)
                if s.custom_workflows != handed:
                    s.custom_workflows = handed
                    spec_session.save(s, self.tickets_root)
        except Exception as exc:  # noqa: BLE001 - the turn runs with the set it had
            print(f"handing the workflows to the turn failed: {type(exc).__name__}",
                  file=sys.stderr)

    # Places conversation `session` in its project before its Task Planner turn runs
    # (harness.context.project_context.place_for_turn: automatic grouping of this one
    # conversation; a person's own choice is kept), so the turn's project context is that
    # project's and not decided at the next sidebar read. A failure leaves it where it is.
    def _place_for_turn(self, session) -> None:
        try:
            from harness.context import project_context

            project_context.place_for_turn(self, session)
        except Exception as exc:  # noqa: BLE001 - the turn runs; its context says where it is
            print(f"placing the conversation in its project failed: {type(exc).__name__}",
                  file=sys.stderr)

    # Ends every targeted criterion-check child this window started that still runs, as
    # stop_drafts ends the drafting children: by verified identity (run_control.pin_child,
    # then run_control.end_tree: SIGTERM, DRAFT_STOP_GRACE, then SIGKILL to its tree). No
    # check starts after this.
    # Side effects: signals processes; run_criterion_tests then answers that the check could
    #   not run, so its tests give no result.
    def stop_checks(self) -> None:
        import contextlib
        import os
        import time

        from harness.runtime import run_control

        self._drafts_stopping.set()
        with self._lock:
            procs = list(self._check_procs.values())
        for proc in procs:
            if getattr(proc, "returncode", 0) is not None or not getattr(proc, "pid", 0):
                continue
            pinned = run_control.pin_child(proc)
            if pinned is None:
                continue
            fd, root = pinned
            try:
                run_control.end_tree(root, deadline=time.time() + self.DRAFT_STOP_GRACE)
            finally:
                os.close(fd)
            with contextlib.suppress(Exception):
                proc.wait(timeout=5)

    # How long a drafting child stopped with its window has to write its record (SIGTERM)
    # before it and everything under it is killed.
    DRAFT_STOP_GRACE = 5.0

    # Ends every drafting child this window started that still runs, by its verified identity
    # (run_control.pin_child: a pidfd while it is still this process's unreaped child; then
    # run_control.end_tree: SIGTERM, the grace, then SIGKILL to it and its descendants), and
    # waits for the drafting threads (harness.github.drafts.join_all). No child is started
    # after this. A child that was reaped already is not signalled (its pid may be another's).
    # Side effects: signals processes; the drafts they were making stay the records' text.
    def stop_drafts(self) -> None:
        import contextlib
        import os
        import time

        from harness.github import drafts
        from harness.runtime import run_control

        self._drafts_stopping.set()
        with self._lock:
            procs = list(self._draft_procs.values())
        for proc in procs:
            if getattr(proc, "returncode", 0) is not None or not getattr(proc, "pid", 0):
                continue
            pinned = run_control.pin_child(proc)
            if pinned is None:
                continue
            fd, root = pinned
            try:
                run_control.end_tree(root, deadline=time.time() + self.DRAFT_STOP_GRACE)
            finally:
                os.close(fd)
            with contextlib.suppress(Exception):
                proc.wait(timeout=5)
        drafts.join_all(timeout=10)

    # Ends every Task Planner turn child this window started that still runs, by its verified
    # identity (run_control.pin_child, then run_control.end_tree: SIGTERM, TURN_STOP_GRACE, then
    # SIGKILL to it and every process it started), and starts no turn child after this: a turn
    # thread that has not spawned its child yet (still placing its conversation, for one) is
    # refused under the same lock that spawns and registers a child (run_spec_turn). A child
    # reaped already is not signalled (its pid may be another's).
    # Side effects: signals processes; what the turns saved is kept.
    def stop_turns(self) -> None:
        import contextlib
        import os
        import time

        from harness.runtime import run_control

        with self._lock:
            self._turns_stopping.set()
            procs = list(self._turn_procs.values())
        for proc in procs:
            if getattr(proc, "returncode", 0) is not None or not getattr(proc, "pid", 0):
                continue
            pinned = run_control.pin_child(proc)
            if pinned is None:
                continue
            fd, root = pinned
            try:
                run_control.end_tree(root, deadline=time.time() + self.TURN_STOP_GRACE)
            finally:
                os.close(fd)
            with contextlib.suppress(Exception):
                proc.wait(timeout=5)

    # Runs one reconciliation pass: each control record that is not done, not being spawned
    # here and not held by another live window is taken and adopted (_adopt). A record that
    # cannot be read (damaged) is left as it is: it proves nothing, so nothing is signalled or
    # closed on its account.
    def control_scan(self) -> None:
        done = getattr(self, "_control_done", set())
        for key in self.control.recorded():
            with self._lock:
                spawning = key in self._spawning
            if key in done or spawning:
                continue
            rec = self.control.read(key)
            if rec is None:
                continue
            if rec.get("done"):
                done.add(key)
                continue
            if self.control.held_elsewhere(key) or not self.control.take(key):
                continue
            self._adopt(key, rec)

    # Tells whether this process started key (its record names this process, or it is among
    # the runs or turns held in memory).
    def _spawned_here(self, key: str, rec: dict | None = None) -> bool:
        if self._me and (rec or {}).get("spawned_by") == self._me:
            return True
        with self._lock:
            return key in self.started or (key.startswith("turn-")
                                           and key[len("turn-"):] in self._turn_procs)

    # Returns the process identity a control record names, or None. A record whose window
    # did not live to complete it (no process yet) is completed from its token
    # (run_control.find), else from its keeper's list of its tree, which names the keeper with
    # the same token (Registry.members), and written back when this process holds it.
    def _identity(self, key: str, rec: dict | None):
        from harness.runtime import run_control

        rec = rec or {}
        ident = run_control.Identity.from_dict(rec.get("process") or {})
        if ident is None and rec.get("token") and not rec.get("done") \
                and not self._spawned_here(key, rec):
            ident = run_control.find(str(rec["token"])) \
                or self.control.members(key, str(rec["token"]))[0]
            if ident is not None and self.control.holds(key):
                self.control.update(key, process=ident.as_dict())
        return ident

    # Returns the evidence of key's process tree beyond its root, as run_control.Tree takes it:
    # {"seed": the members its keeper listed, "leader": whether the root leads a session of its
    # own}, from the control record (its "session", seen as the process started) and the
    # keeper's list, which counts only when it names ident itself as the keeper. {} for no ident.
    def _evidence(self, key: str, rec: dict | None, ident) -> dict:
        if ident is None:
            return {}
        rec = rec or {}
        keeper, seed, leads = self.control.members(key, str(rec.get("token") or ""))
        if keeper is None or (keeper.pid, keeper.start) != (ident.pid, ident.start):
            seed, leads = {}, False
        return {"seed": seed, "leader": rec.get("session") == ident.pid or leads}

    # Takes over key's live process now held here, or closes its record. An unverifiable
    # identity is released untouched; a gone process is finished (_finish). Taking over a
    # run another window started appends control_reattached to the run's audit log, and a
    # stop the record asks for is carried out (_begin_stop).
    def _adopt(self, key: str, rec: dict) -> None:
        import time

        from harness.runtime import run_control

        ident = self._identity(key, rec)
        if run_control.unverified(ident):
            self.control.release(key)
            return
        if key in self._stopping:
            return                       # its stop ends it, and closes its record
        if not run_control.alive(ident):
            self._finish(key, rec, ident)
            return
        if not self._spawned_here(key, rec) and key not in self._reattached:
            self._reattached[key] = time.time()
            previous = (rec.get("controller") or rec.get("spawned_by") or {}).get("pid")
            rec = self.control.update(key, controller=self._me, reattached_at=time.time())
            if rec.get("kind") in ("run", "resume"):
                run_control.append_event(self.runs_root / key, key, events.ControlReattached(
                    pid=ident.pid, previous_controller=previous if isinstance(previous, int) else None),
                    process_gone=False)
        self.control.trim_stderr(key)
        stop = rec.get("stop")
        if stop and key not in self._stopping:
            self._begin_stop(key, ident, stop)

    # Closes key's record once its process is gone, under _finishing: nothing when this
    # process does not hold it or another process was started under the key since;
    # otherwise _finish_held.
    def _finish(self, key: str, rec: dict, ident=None, reason: str = "") -> None:
        with self._finishing:
            if not self.control.holds(key):
                return
            now = self.control.read(key) or {}
            if rec.get("token") and now.get("token") != rec.get("token"):
                # Another process was started under this key since (a
                # conversation's next turn): its record and lock are its own.
                return
            rec = now or rec                        # as it is now: once, whoever comes first
            if rec.get("done"):
                self.control.release(key)
                return
            self._finish_held(key, rec, ident, reason)

    # _finish under its lock: kills whatever of the process tree is left (each process
    # verified), appends run_orphaned (once) to a run's audit log that has no ending, marks
    # the control record done and releases it.
    def _finish_held(self, key: str, rec: dict, ident, reason: str) -> None:
        import time

        from harness.runtime import run_control

        if ident is not None:
            # What its tree left running (its sessions, what its keeper listed,
            # what carries its token) does not outlive it, each process verified
            # before its signal.
            run_control.end_tree(ident, deadline=0, term=False,
                                 **self._evidence(key, rec, ident))
        run_dir = self.runs_root / key
        if rec.get("kind") in ("run", "resume") and not rec.get("orphan_recorded") \
                and (run_dir / "audit.jsonl").is_file() and not run_control.has_run_end(run_dir):
            pid = ident.pid if ident is not None else 0
            if run_control.append_event(run_dir, key, events.RunOrphaned(pid=pid, reason=reason),
                                        process_gone=True):
                rec = self.control.update(key, orphan_recorded=True)
        self.control.update(key, done=True, ended_at=time.time())
        self.control.release(key)
        self._reattached.pop(key, None)
        getattr(self, "_control_done", set()).add(key)
        if rec.get("kind") in ("run", "resume") and (run_dir / "audit.jsonl").is_file():
            # The run ended: the owner's approval mode applies once its checks have finished
            # (harness.ui.approval_mode), in the background.
            from harness.ui import approval_mode

            approval_mode.settle_later(self, key, run_dir)

    # Carries out a recorded stop: SIGTERM now unless already sent (recording that it was
    # sent while this process holds the record), then, in a background thread, kills the rest
    # of the tree at its deadline (requested_at plus grace) and finishes the record.
    def _begin_stop(self, key: str, ident, stop: dict) -> None:
        import signal
        import time

        from harness.runtime import run_control

        with self._stop_lock:
            if key in self._stopping:
                return                   # begun already (a scan and a Stop at once)
            self._stopping.add(key)
            deadline = float(stop.get("requested_at") or time.time()) \
                + float(stop.get("grace") or 0)
            began = self.control.read(key)
            recorded = began is not None
            if not stop.get("term_sent") and run_control.send(ident, signal.SIGTERM) \
                    and recorded and self.control.holds(key):
                self.control.update(key, stop={**stop, "term_sent": True})

        # Ends the tree at the deadline and finishes the record when the process is gone.
        def run() -> None:
            try:
                killed = run_control.end_tree(ident, deadline=deadline, term=False,
                                              **self._evidence(key, began, ident))
                # Escalated when anything of it had to be killed: under a keeper
                # the run is its child, and the keeper may end itself once the
                # run is killed.
                if recorded and not run_control.alive(ident):
                    self._finish(key, began, ident,
                                 reason="stop_escalated" if killed else "")
            finally:
                self._stopping.discard(key)

        threading.Thread(target=run, name=f"stop-{key}", daemon=True).start()

    # Starts argv with spawn_run under control (_controlled), the spawn seeing key and the
    # record's token.
    # Returns: spawn_run's result.
    # Errors: RuntimeError through _controlled when another window holds key.
    def _spawn_controlled(self, key: str, argv: list[str], kind: str):
        # Runs spawn_run with the control token and key set on the thread for the spawn.
        def start(token: str):
            self._spawn_local.token, self._spawn_local.key = token, key
            try:
                return self.spawn_run(argv)
            finally:
                self._spawn_local.token = self._spawn_local.key = ""

        return self._controlled(key, kind, start, lambda out: out[0])

    # Runs start(token) with key held and written down first (its token), then records its
    # process's identity (process_of of the result), so nothing starts that a restarted UI
    # could not find.
    # Returns: what start returned.
    # Errors: RuntimeError when another window holds key; if start raises, the record is
    #   closed and released and the error re-raised.
    def _controlled(self, key: str, kind: str, start, process_of):
        import time

        from harness.runtime import run_control

        with self._lock:
            self._spawning.add(key)
        try:
            if not self.control.take(key):
                raise RuntimeError(f"{key} is controlled by another Haskap window")
            token = run_control.new_token()
            getattr(self, "_control_done", set()).discard(key)    # a key used again
            self.control.write(key, {"key": key, "kind": kind, "token": token,
                                     "spawned_at": time.time(), "spawned_by": self._me})
            try:
                out = start(token)
            except BaseException:
                self.control.update(key, done=True, ended_at=time.time())
                self.control.release(key)
                raise
            pid = getattr(process_of(out), "pid", None)
            if isinstance(pid, int):
                run_control.register_spawn(pid, token)
            ident = run_control.identify(pid, token) if isinstance(pid, int) else None
            # Its own session and process group (numbered by its pid), seen with
            # the identity checked: every session its tree makes is its own.
            st = run_control.proc_stat(pid) if ident is not None else None
            leads = st is not None and st["start"] == ident.start \
                and st["session"] == st["pgrp"] == pid
            self.control.update(key, process=ident.as_dict() if ident is not None else None,
                                **({"session": pid} if leads else {}))
            return out
        finally:
            with self._lock:
                self._spawning.discard(key)

    # Returns the verified identity of key's process while it runs, else None (also for an
    # invalid key).
    def live_identity(self, key: str):
        from harness.runtime import run_control

        if not run_control.valid_key(key):
            return None
        ident = self._identity(key, self.control.read(key))
        return ident if run_control.alive(ident) else None

    # Says whether run_id's own process is still there: "running" while the process this
    # window started, or the one its control record names, runs (verified); "unverified" for
    # one that may be it and cannot be shown to be (_unverified); "" otherwise (no record, or
    # a record whose process ended).
    # Inputs: wait is how many seconds a running or unverified process is waited for (polled
    #   every 0.2 s): a paused run's process ends soon after its pause is recorded.
    def _original_running(self, run_id: str, wait: float = 0) -> str:
        import time

        end = time.monotonic() + wait
        while True:
            with self._lock:
                own = self.started.get(run_id)
            if own is not None:
                state = "running" if own.process.poll() is None else ""
            elif self.live_identity(run_id) is not None:
                state = "running"
            else:
                state = "unverified" if self._unverified(run_id) else ""
            if not state or time.monotonic() >= end:
                return state
            time.sleep(0.2)

    # Returns: True when key's control record names a process at its pid with its start time
    #   whose token cannot be seen (run_control.unverified): neither running nor gone. False
    #   when that process is the run's keeper and its closed member list (run_control.Registry.
    #   closed, with the record's token) says the run and all it left have ended: what is left
    #   is the keeper exiting, which starts no work.
    def _unverified(self, key: str) -> bool:
        from harness.runtime import run_control

        if not run_control.valid_key(key):
            return False
        rec = self.control.read(key) or {}
        ident = self._identity(key, rec)
        if not run_control.unverified(ident):
            return False
        keeper = self.control.closed(key, str(rec.get("token") or ""))
        return keeper is None or (keeper.pid, keeper.start) != (ident.pid, ident.start)

    # Says where a run stands for its controls: "state" (run_control.classify) and
    # "controller": "here" (with "reattached" when this window took the run over, and
    # "stop_before_restart" when its stop was asked for before that), "elsewhere" (with that
    # window's port) or "outside" (a live run with no control record, started from a terminal).
    def control_view(self, run_id: str, live: dict, proc: dict) -> dict:
        from harness.runtime import run_control

        rec = self.control.read(run_id) if run_control.valid_key(run_id) else None
        process = ("unknown" if "exited" not in proc
                   else "gone" if proc["exited"] else "alive")
        stopping = run_id in self._stopping or bool((rec or {}).get("stop"))
        out = {"state": run_control.classify(
            running=bool(live.get("running")),
            status=str(live.get("status") or (live.get("outcome") or {}).get("status") or ""),
            state=str(live.get("state") or ""), process=process, stop_requested=stopping)}
        if process == "alive":
            if self.control.holds(run_id):
                out.update(controller="here", reattached=run_id in self._reattached)
                # Whether its stop was asked for before this window took it
                # over: only then was Haskap restarted while it was stopping.
                asked = ((rec or {}).get("stop") or {}).get("requested_at")
                taken = self._reattached.get(run_id)
                if isinstance(asked, (int, float)) and taken is not None and asked < taken:
                    out["stop_before_restart"] = True
            elif self.control.held_elsewhere(run_id):
                out.update(controller="elsewhere",
                           port=self.control.holder(run_id).get("port"))
            else:
                out["controller"] = "here"     # the next scan takes it
        elif live.get("running") and rec is None and process == "unknown":
            out["controller"] = "outside"
        return out

    # ---- Subscription plans ----------------------------------------------
    #
    # Settings → Model providers. Sign-in is OpenAI's own page; this server
    # holds the attempt and its 127.0.0.1 callback, never a token in a page.

    # Returns one ChatGPT sign-in attempt as the page polls it; once done, with the stored
    # account.
    # Side effects: When done, fills empty agent-profile defaults (fill_profile_defaults).
    def subscription_attempt(self, attempt_id: str) -> dict:
        from harness.subscription import store

        with self._lock:
            a = self._attempts.get(attempt_id)
        if a is None:
            return {"status": "unknown", "message": "No sign-in with that id is in progress."}
        out = a.view()
        if out["status"] == "done":
            out["account"] = store.public("openai")
            self.fill_profile_defaults()
        return out

    # Handles a subscription action: "openai/connect" (a new sign-in attempt; any pending
    # one is closed as replaced) or "openai/disconnect" (accounts.disconnect). In the
    # desktop app's container (openai_signin.app_callback) the attempt returns to
    # ``port``, this server's own, the one port the person's browser reaches there.
    # Returns: {"ok", ...}; {"ok": False, "error"} for an unknown action.
    def subscription_action(self, action: str, body: dict, *, port: int | None = None) -> dict:
        from harness.subscription import openai_signin, store

        if action == "openai/connect":
            app_port = port if openai_signin.app_callback() else None
            with self._lock:
                for a in self._attempts.values():
                    if a.status == "pending":
                        a.close()
                        a.status, a.message = "failed", "Replaced by a newer sign-in."
                attempt = openai_signin.Attempt(another_account=bool(body.get("another_account")),
                                                app_port=app_port)
                self._attempts[attempt.id] = attempt
            return {"ok": True, "attempt": attempt.id, "authorize_url": attempt.authorize_url}
        if action == "openai/disconnect":
            from harness.providers import accounts

            return {"ok": True, **accounts.disconnect("chatgpt"), "account": store.public("openai")}
        return {"ok": False, "error": "no such action"}

    # Hands OpenAI's callback, arrived at this server's own port, to the attempt it
    # belongs to (openai_signin.callback; only attempts that return here).
    # Returns: (HTTP status, page).
    def openai_callback(self, query: dict) -> tuple[int, bytes]:
        from harness.subscription import openai_signin

        with self._lock:
            attempts = list(self._attempts.values())
        return openai_signin.callback(attempts, query)

    # Applies a paused run's choice (body["action"]): set the continuation mode
    # (automatic/manual; waiting only where a reset time is known), end it and keep the
    # work, decide again after a resume refused to start, withdraw an approved resume that
    # never began, or resume / retry / try again / approve paid work within an allowance.
    # Each decision is recorded once through harness.record.checkpoints with the request key
    # (or the intent through continuation.set_mode); an approved decision starts the resume
    # (_resume_with). Resuming is refused while the run's working copy is missing, and the
    # search choice and continuation.refusal_for are checked first.
    # Returns: {"ok": True, ...} with the decision (and the resume's answer), or
    #   {"ok": False, "error"} for every refusal.
    def continuation_action(self, run_id: str, body: dict) -> dict:
        from harness.record import checkpoints
        from harness.subscription import continuation

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "no paused run with that id in the live runs directory"}
        run_dir = found[1]
        action, key = str(body.get("action") or ""), str(body.get("key") or "")
        try:
            if action in ("set_mode", "wait", "ask"):
                mode = {"wait": "automatic", "ask": "manual"}.get(action) or str(body.get("mode"))
                if mode == "automatic" and action == "wait":
                    # Waiting is only offered where a reset time is known: asked
                    # again here, since the page may be older than the records.
                    why = continuation.refusal_for(run_dir, "wait")
                    if why:
                        return {"ok": False, "error": why}
                return {"ok": True, "intent": continuation.set_mode(run_dir, mode)}
            if not key:
                return {"ok": False, "error": "a request key is required"}
            cp = continuation.checkpoint(run_dir)
            if cp is None:
                return {"ok": False, "error": "this run is not paused at a plan limit"}
            if action == "end":
                rec = checkpoints.end(run_dir, checkpoint_id=cp["checkpoint_id"], key=key)
                return {"ok": True, "decision": rec}
            if action == "decide_again":
                # The decision was used by a resume that refused to start: released,
                # so the person can decide again (once the cause is fixed).
                refused = continuation.refused_resume(run_dir, checkpoints.state_of(
                    run_dir, cp["checkpoint_id"]))
                if refused is None:
                    return {"ok": False, "error": "this run's decision was not used by a resume "
                                                  "that refused to start"}
                rec = checkpoints.release(run_dir, approval_id=refused["approval_id"], key=key,
                                          refused=refused["detail"])
                return {"ok": True, "decision": rec}
            if action == "withdraw":
                # An approved resume that never began: withdrawn, the checkpoint
                # undecided again. Not while a resume of it is running here.
                approval = str(body.get("approval_id") or "")
                if self.resume_child(approval).get("state") == "running":
                    return {"ok": False, "error": "the approved resume is running; it cannot be "
                                                  "withdrawn now"}
                rec = checkpoints.withdraw(run_dir, approval_id=approval, key=key)
                return {"ok": True, "decision": rec}
            if action not in ("resume", "retry", "approve_paid", "try_again"):
                return {"ok": False, "error": f"no action {action!r}"}
            # Nothing decided while the run's work cannot be found, or another run
            # works in its copy and it cannot have one of its own.
            blocked = self.resume_refusal(run_dir)
            if blocked:
                return blocked
            # Another search connection chosen with the decision (a run paused
            # because search was refused, say): checked before it is recorded.
            searching, refused = search_args(run_dir, search_choice(body))
            if refused:
                return {"ok": False, **refused}
            # Only what can be done is done: the chain's own connections, the
            # allowance and the run's start checks, as they are at this request.
            routes = [str(x) for x in body.get("routes") or []] if isinstance(
                body.get("routes"), list) else []
            why = continuation.refusal_for(run_dir, action, body.get("amount_usd"), routes=routes)
            if why:
                return {"ok": False, "error": why}
            if action == "try_again":
                # A retry like Retry now, after letting the named connections of
                # this agent's chain take one attempt (nothing is sent here: the
                # resumed run's own call is the attempt, and the chain, the checks of
                # every other entry and the approved allowance are what they were).
                _, why = continuation.grant_try_again(run_dir, routes)
                if why:
                    return {"ok": False, "error": why}
                action = "retry"
            if action == "approve_paid":
                saved = workflow_def_saved(run_dir)
                base = float(((saved or {}).get("parameters") or {}).get("run_usd") or 0)
                rec = checkpoints.continue_plan(
                    run_dir, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                    key=key, add_usd=float(body.get("amount_usd")), base_usd=base, by="you")
            else:
                rec = checkpoints.continue_plan(
                    run_dir, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                    key=key, by="you")
        except (checkpoints.AuthorisationError, ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        if rec.get("state") == "approved":
            # Decided now, or decided before and not yet started (a resume
            # that never began): start it. One resumed run applies it.
            return {"ok": True, "decision": rec, "already": bool(rec.get("already")),
                    **self._resume_with(run_id, rec["approval_id"], extra=searching)}
        return {"ok": False, "decision": rec, "already": True}

    # Why a resume of run_dir cannot start because of its working copy (working_copy.blocks_resume:
    # missing, or in use by another run with no snapshot to continue from), with the runs it names
    # named as the sidebar names them (run_naming.named_text). None when the copy lets it start;
    # the resume's own start checks say the rest, and the run page disables its controls by
    # resume-preview's computation.
    def resume_refusal(self, run_dir: Path) -> dict | None:
        import contextlib

        from harness.ui import run_naming

        blocked = working_copy.blocks_resume(self.config, run_dir)
        if blocked and blocked.get("error"):
            # A name, never a reason the answer fails.
            with contextlib.suppress(Exception):
                blocked = {**blocked, "error": run_naming.named_text(self, blocked["error"])}
        return blocked

    # ---- GitHub ----------------------------------------------------------
    #
    # Every GitHub call happens here or in the publish child, never in the
    # reader, and every failure comes back as {error, recovery, kind} so the
    # page can say what to do rather than that something broke.

    # Returns a live GitHub client on the current token (each request re-checks the token is
    # still the connected one).
    # Errors: GitHubError when the token is in a file the agents can read
    #   (token_placement) or GitHub is disconnected.
    def _client(self):
        from harness.github.auth import TokenPlacementError, load_token
        from harness.github.client import GitHubClient, GitHubError

        try:
            token, source = load_token()
        except TokenPlacementError as exc:
            raise GitHubError("a GitHub token is in a file the agents can read",
                              kind="token_placement", recovery=str(exc)) from None
        if not token and source == "disconnected":
            raise GitHubError("GitHub is disconnected", kind="disconnected",
                              recovery="connect GitHub again (Choose a repository → Connect "
                                       "GitHub); local clones and runs are kept")
        # Live: each request re-checks the token is still the connected one.
        return GitHubClient(token or "", api=self.github_api, transport=self.github_transport,
                            live=True)

    # Returns the GitHub connection as the page shows it. With a token, GitHub is asked who
    # it belongs to and its scopes (network); a token without repo or public_repo scope
    # comes with a warning. Without one, the disconnection time and where to revoke it.
    def github_status(self) -> dict:
        from harness.github.auth import TokenPlacementError, load_token
        from harness.github.client import GitHubError

        try:
            token, source = load_token()
        except TokenPlacementError as exc:
            return {"connected": False, "source": "refused", "kind": "token_placement",
                    "error": "a GitHub token is in a file the agents can read",
                    "recovery": str(exc)}
        if not token:
            from harness.github import auth

            gone = auth.disconnected() if source == "disconnected" else None
            return {"connected": False, "source": source,
                    **({"disconnected_at": gone.get("at", ""),
                        # Haskap forgot the token; revoking it is a step on
                        # GitHub (auth.forget_token says why it is not sent).
                        "revoke_url": GITHUB_TOKEN_SETTINGS} if gone is not None else {}),
                    "next": "paste a GitHub token with Contents and Pull requests "
                            "read/write access for the repositories you want to work on"}
        try:
            viewer = self._client().viewer()
        except GitHubError as exc:
            return {"connected": False, "source": source, **exc.to_json()}
        scopes = viewer.scopes
        warning = ""
        if scopes is not None and "repo" not in scopes and "public_repo" not in scopes:
            warning = ("this token has no `repo` scope, so it cannot push branches or "
                       "open pull requests; create one with the `repo` scope")
        return {"connected": True, "source": source, "login": viewer.login,
                "name": viewer.name, "scopes": list(scopes) if scopes is not None else None,
                "warning": warning,
                # An exported GITHUB_TOKEN too: disconnecting stops Haskap
                # using it (auth.load_token) until GitHub is connected again.
                "can_disconnect": source in ("file", "env")}

    # Checks a pasted token against GitHub first and stores it only if it works
    # (auth.save_token). Refused when it does not look like a token, or when the token file
    # would be inside a directory the agent sandbox shows (sandbox.binds_for, shown_inside).
    # Returns: github_status() after storing, or {"connected": False, "error", ...}.
    # Side effects: Network request to GitHub; writes the token file.
    def github_connect(self, token: str) -> dict:
        from harness.github import auth
        from harness.github.client import GitHubClient, GitHubError

        token = (token or "").strip()
        if not auth.looks_like_token(token):
            return {"connected": False, "error": "that does not look like a GitHub token",
                    "recovery": "copy the whole token from GitHub → Settings → Developer "
                                "settings → Personal access tokens", "kind": "input"}
        # The token file must not sit anywhere the agent sandbox mounts, or
        # storing it there would hand it to every agent.
        from harness.runtime import sandbox as sb
        try:
            binds = sb.binds_for(self.config, harness_root=sb.HARNESS_ROOT,
                                 tickets_root=self.tickets_root)
        except OSError:
            binds = sb.Binds()
        where = auth.token_path().resolve()
        # Inside a bound directory and not hidden or masked there
        # (sandbox.mount_plan): <checkout>/haskap-data/config is hidden.
        exposed = [p for p in binds.read_only + binds.writable
                   if (where == p or where.is_relative_to(p)) and sb.shown_inside(binds, where)]
        if exposed:
            return {"connected": False, "kind": "token_placement",
                    "error": f"the token file {where} would be inside {exposed[0]}, which "
                             "agents can read",
                    "recovery": "unset HASKAP_HOME, or point it outside the harness "
                                "checkout, copies, runs and clones"}
        try:
            GitHubClient(token, api=self.github_api, transport=self.github_transport).viewer()
        except GitHubError as exc:
            return {"connected": False, **exc.to_json()}
        auth.save_token(token)
        return self.github_status()

    # Removes Haskap's access to the GitHub connection: the token file is deleted and the
    # disconnection recorded (auth.forget_token), so neither it nor an exported GITHUB_TOKEN
    # is used again until the person connects. A target that is a managed GitHub clone is
    # cleared and forgotten. Clones, working copies, conversations, runs, the owner's
    # sign-in and provider connections are kept.
    # Returns: github_status() with "cleared_selection".
    def github_disconnect(self) -> dict:
        from harness.github import auth

        auth.forget_token()
        cleared = ""
        with self._lock:
            target = self.target_override
            if target is None and "--repo" in self.target_args:
                args = list(self.target_args)
                target = Path(args[args.index("--repo") + 1])
            if target is not None and self._managed_clone_of(target):
                cleared = self._managed_clone_of(target) or ""
                self.target_override = None
                self.test_command_override = ""
                if "--repo" in self.target_args:
                    self.target_args = ()
        if cleared:
            self._remember_target(None)
        return {**self.github_status(), "cleared_selection": cleared}

    # Returns "owner/name" when path is (inside) a managed GitHub clone, else None.
    def _managed_clone_of(self, path: Path) -> str | None:
        try:
            rel = Path(path).resolve().relative_to(Path(self.clones_root).resolve())
        except (OSError, ValueError):
            return None
        return "/".join(rel.parts[:2]) if len(rel.parts) >= 2 else None

    # Returns the repositories the token can see (asked of GitHub), or [] with the error.
    def github_repos(self) -> dict:
        from harness.github.client import GitHubError

        try:
            repos = self._client().repos()
        except GitHubError as exc:
            return {"repos": [], **exc.to_json()}
        return {"repos": [r.to_json() for r in repos]}

    # Clones or fast-forwards the chosen repository (ensure_clone: network, writes the
    # clone), then points runs at it on the same checks a local directory gets (set_target).
    # Returns: set_target's answer with "repo", "clone" and "access" (what this credential
    #   can do in the repository, each item labelled verified, inferred, missing or unknown,
    #   harness.github.access.report); {"ok": False, ...} for a name that is not owner/name
    #   or a GitHub error.
    def github_select(self, full_name: str, test_command: str = "") -> dict:
        from harness.github.auth import load_token
        from harness.github.client import GitHubError
        from harness.github.clones import ensure_clone
        from harness.github.remote import is_full_name

        if not is_full_name(full_name):
            return {"ok": False, "error": f"not a repository name: {full_name!r}",
                    "recovery": "pick a repository from the list", "kind": "input"}
        from harness.github.access import report

        try:
            client = self._client()
            viewer = client.viewer()
            repo = client.repo(full_name)
            token, _ = load_token()
            path = ensure_clone(full_name, repo.default_branch, token=token,
                                root=self.clones_root, git_base=self.github_git, live=True)
        except GitHubError as exc:
            return {"ok": False, **exc.to_json()}
        found = self.set_target(str(path), test_command,
                                github={"full_name": full_name, "branch": repo.default_branch})
        # What this credential can do here, each labelled verified, inferred,
        # missing or unknown: said before anyone spends money on a run.
        access = report(login=viewer.login, scopes=viewer.scopes, full_name=full_name,
                        private=repo.private, role_push=repo.can_push, cloned=True)
        return {**found, "repo": repo.to_json(), "clone": str(path), "access": access}

    # Returns the candidate a person is asked to approve (publish.gated_candidate, read from
    # the working copy), its diff cut to DIFF_CAP, the repository the run's working copy
    # came from (where publish will push), whether the default branch has moved since its
    # checks ran (_freshness: network), its findings, verdicts and integrity state. Every
    # failure is an answer with "error" (and "recovery"), on which the page must not offer
    # approval.
    def run_diff(self, run_dir: Path) -> dict:
        from harness.decide import integrity
        from harness.github.client import GitHubError
        from harness.github.publish import Locations, candidate_diff, gated_candidate

        # The candidate the gate accepted, read whatever the run's integrity
        # validation says; whether it may be approved is said beside it.
        try:
            c = gated_candidate(run_dir, Locations.of(self.config, tickets_root=self.tickets_root))
            d = candidate_diff(c)
        except GitHubError as exc:
            return exc.to_json()
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return {"error": f"the candidate could not be read: {type(exc).__name__}: {exc}",
                    "recovery": "this run cannot be approved; run the task again",
                    "kind": "unavailable"}
        from harness.github.remote import GITHUB_WEB, repo_of

        patch = d["patch"]
        truncated = len(patch) > DIFF_CAP
        # The repository *this run* came from (its working copy's origin),
        # which is where publish will push. Not the UI's current target: that
        # may have been changed since, and the page would then name the wrong
        # repository above the approve button.
        repo = repo_of(c.origin_path, base=self.github_git or GITHUB_WEB)
        return {**d, "patch": patch[:DIFF_CAP], "truncated": truncated, "repo": repo,
                "freshness": self._freshness(c, repo),
                "findings": c.findings, "verdicts": c.verdicts, "title": c.title,
                "status": c.status, "integrity": integrity.state(run_dir),
                # Each criterion's evidence state, the documentation results and the
                # changed files' scope classes, on this diff's files (harness.ui.evidence_view).
                "evidence": self.evidence_report(run_dir, files=[str(f.get("path") or "")
                                                           for f in d.get("files") or []])}

    # Returns the run's evidence report (harness.ui.evidence_view.of, with the run's working
    # copy located so Run verification is offered where a test links), or None when it has
    # none or it cannot be built (the page then shows the completeness report alone).
    def evidence_report(self, run_dir: Path, files=None) -> dict | None:
        from harness.github.publish import Locations
        from harness.ui import evidence_view

        try:
            return evidence_view.of(run_dir, files=files, where=Locations.of(
                self.config, tickets_root=self.tickets_root))
        except Exception:  # noqa: BLE001 - a report, never a reason the page fails
            return None

    # Runs the objective check of one acceptance criterion on the run's gated candidate now
    # (harness.decide.criterion_checks.run_targeted): no model call, the candidate unchanged,
    # the result appended to the run's criterion_checks.jsonl, which the run page and
    # approval then read.
    # Security: the candidate's pytest never runs in this server process: the runner
    #   (run_criterion_tests) starts a `harness criterion-check` child inside the run
    #   sandbox, which runs it through harness.runtime.untrusted (kind TESTS). There it
    #   reads only what the sandbox shows (the checkout, the target repository and the
    #   staged copy of the candidate; an empty home, Haskap's data, config, state and cache
    #   folders and every other run's record hidden, no provider key), writes only its own
    #   copy of the tree, its report folder and its scratch directory (Landlock and
    #   seccomp), and reaches only package registries through the allow-listing proxy.
    # Inputs: body {"criterion": "AC4"} or {"criteria": ["AC1", "AC2"]} (Run verification:
    #   one runner call for all, criterion_checks.run_targeted_many).
    # Returns: {"ok": False, "error", "kind": "input", "recovery"} for an unknown run;
    #   run_targeted_many's refusal (kind busy too while a publication of the run runs or an
    #   approval is recorded and not finished); or {"ok": True, "criterion" (the evidence
    #   report's row of the first), "criteria" (the rows of all checked), "acceptance",
    #   "needs_acknowledgment", "record" (the first's), "records", "refused"}.
    def criterion_check(self, run_id: str, body: dict) -> dict:
        from harness.decide import criterion_checks
        from harness.github.publish import Locations

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return {"ok": False, "error": f"no such run: {run_id}", "kind": "input",
                    "recovery": "open the run from the list"}
        run_dir = Path(found[1])
        body = body if isinstance(body, dict) else {}
        many = body.get("criteria")
        ids = ([str(x or "") for x in many] if isinstance(many, list) and many else
               [str(body.get("criterion") or "")])
        out = criterion_checks.run_targeted_many(
            run_dir, ids, where=Locations.of(self.config, tickets_root=self.tickets_root),
            runner=self.run_criterion_tests)
        if not out.get("ok"):
            return out
        report = self.evidence_report(run_dir) or {}
        rows = {c["id"]: c for c in report.get("criteria") or []}
        records = [{"ts": k["record"]["ts"], "criterion": k["criterion"], "result": k["result"],
                    "state": (rows.get(k["criterion"]) or {}).get("state", ""),
                    "detail": k["detail"], "commit": k["record"]["commit"]}
                   for k in out["checks"]]
        return {"ok": True, "criterion": rows.get(out["checks"][0]["criterion"]),
                "criteria": [rows[k["criterion"]] for k in out["checks"] if k["criterion"] in rows],
                "acceptance": report.get("acceptance"),
                "needs_acknowledgment": report.get("needs_acknowledgment") or [],
                "record": records[0], "records": records, "refused": out.get("refused") or []}

    # Returns (the run's directory, the drafting facts of its gated candidate
    # (harness.github.drafts.facts_of: the candidate, its diff, its evidence states, the
    # provenance of the checks executed on its commit)) or
    # (None, an answer with "error", "kind" and a status) when they cannot be read.
    def _draft_facts(self, run_id: str) -> tuple[Path | None, dict]:
        from harness.github import drafts
        from harness.github.client import GitHubError
        from harness.github.publish import Locations, candidate_diff, gated_candidate

        found = reader.find_run(self.roots, run_id) if "/" not in run_id else None
        if found is None:
            return None, {"error": f"no such run: {run_id}", "kind": "input", "status": 404}
        run_dir = Path(found[1])
        try:
            c = gated_candidate(run_dir, Locations.of(self.config, tickets_root=self.tickets_root))
            # The CAD exports the run's CAD check made of this candidate are one line
            # each in the draft's digest (publish.candidate_diff cad_run).
            d = candidate_diff(c, cad_run=run_dir)
        except GitHubError as exc:
            return None, {**exc.to_json(), "status": 409}
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return None, {"error": f"the candidate could not be read: {type(exc).__name__}: {exc}",
                          "kind": "unavailable", "status": 409}
        evidence = self.evidence_report(run_dir, files=[str(f.get("path") or "")
                                                  for f in d.get("files") or []])
        # The checks executed on this commit, from their provenance records.
        from harness.record import check_provenance

        executed = check_provenance.of_candidate(run_dir, c.commit or str(d.get("tip") or ""),
                                                 c.tree or str(d.get("tree") or ""))
        return run_dir, drafts.facts_of(c, d, evidence, executed)

    # Runs a targeted check's test files in a "harness criterion-check" child inside the run
    # sandbox (harness.runtime.sandbox: no home, no Haskap data or credentials, no provider
    # key), never in this process: tree (this process's own export of the candidate) is
    # copied into a staged directory in the runs folder with its request, and the child,
    # which dies with this thread, runs pytest there confined (kind TESTS).
    # Returns: (the JUnit report or None, why there is none, the report's bytes or b"");
    #   (None, "this Haskap window is stopping", b"") once the window stops, nothing started.
    # Side effects: makes and then removes runs_root/criterion-check-<hex>; starts and
    #   waits for the child (at most timeout + 120 seconds, then its tree is ended).
    def run_criterion_tests(self, tree: Path, files: list[str], python: str,
                            timeout: int) -> tuple[object, str, bytes]:
        from harness.decide import criterion_checks
        from harness.runtime import switchgate

        if self._drafts_stopping.is_set():
            return None, "this Haskap window is stopping", b""
        staged = criterion_checks.stage(Path(self.config.runs_root), tree, files, python, timeout)
        check_id = staged.name
        try:
            argv = _dies_with_this_thread(self.cli_argv("criterion-check", "--check-dir",
                                                        str(staged), mode=""))
            with self._lock:
                if self._drafts_stopping.is_set():
                    return None, "this Haskap window is stopping", b""
                proc = self.spawn(argv, cwd=str(Path.cwd()), env=subprocess_env(),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True)
                self._check_procs[check_id] = proc
            try:
                _out, err = proc.communicate(timeout=int(timeout) + 120)
            except subprocess.TimeoutExpired:
                switchgate.kill_tree(proc)
                proc.communicate()
                return None, "the check's tests took too long and were stopped", b""
            finally:
                with self._lock:
                    self._check_procs.pop(check_id, None)
            if proc.returncode != 0:
                said = (err or "").strip().splitlines()
                return None, ("the check could not run in the sandbox: "
                              + (said[-1][:240] if said else f"exit {proc.returncode}")), b""
            return criterion_checks.collected(staged)
        finally:
            criterion_checks.unstage(staged)

    # Runs one drafting call in a "harness git-draft" child (sandboxed, on the run's own
    # models) for a request harness.github.drafts.request_for made, and waits for it, at
    # most GIT_DRAFT_SECONDS. Called in the drafting call's own background thread
    # (drafts._launch), never in a request's. The child dies with this thread.
    # Returns: the child's answer (drafts.run_drafting's), or {"ok": False, "kind",
    #   "error"} when it wrote none.
    # Side effects: stages the request and keeps the call's record in the run's
    #   publication directory (drafts.stage, drafts.collect).
    def run_git_draft(self, request: dict) -> dict:
        import secrets

        from harness.github import drafts

        run_id = str(request["run_id"])
        if self._drafts_stopping.is_set():
            return {"ok": False, "kind": "unavailable", "error": "this Haskap window is stopping"}
        drafting_id = f"git-draft-{secrets.token_hex(6)}"
        drafts.stage(request, drafting_id)
        argv = _dies_with_this_thread(self.cli_argv("git-draft", "--drafted-run", run_id,
                                                    "--drafting-id", drafting_id))
        answer: dict = {}
        try:
            with self._lock:
                # Under the lock stop_drafts reads: a child is either ended by it or not
                # started at all.
                if self._drafts_stopping.is_set():
                    return {"ok": False, "kind": "unavailable",
                            "error": "this Haskap window is stopping"}
                proc = self.spawn(argv, cwd=str(Path.cwd()), env=subprocess_env(),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True)
                self._draft_procs[drafting_id] = proc
            try:
                _out, err = proc.communicate(timeout=GIT_DRAFT_SECONDS)
            except subprocess.TimeoutExpired:
                from harness.runtime import switchgate

                switchgate.kill_tree(proc)
                proc.communicate()
                answer = {"ok": False, "kind": "error",
                          "error": f"drafting took longer than {GIT_DRAFT_SECONDS // 60} minutes"}
                err = ""
            if not answer and proc.returncode not in (0, 4):
                answer = {"ok": False, "kind": "unavailable",
                          "error": (err or "").strip().splitlines()[-1][:300] if (err or "").strip()
                          else f"the drafting process exited with {proc.returncode}"}
        finally:
            with self._lock:
                self._draft_procs.pop(drafting_id, None)
            got = drafts.collect(run_id, drafting_id, Path(self.config.runs_root))
        return got or answer or {"ok": False, "kind": "error", "error": "no answer"}

    # Runs one Designer drafting call (harness.workflow.drafting) in a sandboxed "harness
    # designer-draft" child for a request drafting.request_for made, and waits for it, at most
    # drafting.DRAFT_SECONDS; one at a time in this window. stop_drafts ends it like a
    # git-draft child (it is in _draft_procs).
    # Returns: the child's answer (drafting.run_drafting's), or {"ok": False, "kind",
    #   "error"} when it wrote none ("busy" while another draft runs, "stopping" while this
    #   window stops).
    # Side effects: stages the request and keeps the call's record in the data folder
    #   (drafting.stage, drafting.collect).
    def run_designer_draft(self, request: dict) -> dict:
        from harness.workflow import drafting

        lock = self._designer_draft_lock
        if not lock.acquire(blocking=False):
            return {"ok": False, "kind": "busy", "error": "Designer is drafting another text"}
        try:
            if self._drafts_stopping.is_set():
                return {"ok": False, "kind": "stopping", "error": "this Haskap window is stopping"}
            drafting_id = drafting.new_id()
            drafting.stage(request, drafting_id)
            argv = _dies_with_this_thread(self.cli_argv("designer-draft", "--drafting-id",
                                                        drafting_id))
            answer: dict = {}
            try:
                with self._lock:
                    # Under the lock stop_drafts reads: a child is either ended by it or
                    # not started at all.
                    if self._drafts_stopping.is_set():
                        return {"ok": False, "kind": "stopping",
                                "error": "this Haskap window is stopping"}
                    proc = self.spawn(argv, cwd=str(Path.cwd()), env=subprocess_env(),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, text=True)
                    self._draft_procs[drafting_id] = proc
                try:
                    _out, err = proc.communicate(timeout=drafting.DRAFT_SECONDS)
                except subprocess.TimeoutExpired:
                    from harness.runtime import switchgate

                    switchgate.kill_tree(proc)
                    proc.communicate()
                    answer = {"ok": False, "kind": "error", "error": "drafting took longer than "
                              f"{drafting.DRAFT_SECONDS // 60} minutes"}
                    err = ""
                if not answer and proc.returncode not in (0, 4):
                    said = (err or "").strip().splitlines()
                    answer = {"ok": False, "kind": "error",
                              "error": said[-1][:300] if said
                              else f"the drafting process exited with {proc.returncode}"}
            finally:
                with self._lock:
                    self._draft_procs.pop(drafting_id, None)
                got = drafting.collect(drafting_id, Path(self.config.runs_root))
            return got or answer or {"ok": False, "kind": "error", "error": "no answer"}
        finally:
            lock.release()

    # The drafts of a run's gated candidate (harness.github.drafts): what GET and POST
    # /api/run/<id>/drafts and /drafts/regenerate answer, at once, never waiting on a
    # model. action is "get" (the recorded draft; on first request the records' own text
    # with status "drafting" while the model's draft is made in the background),
    # "regenerate" (a new draft the same way; an edited or approved one only with force) or
    # "save" (the person's text, kept exactly).
    # Returns: (status, the draft, or {"error", "kind"}): 404 for no run, 409 when the
    #   candidate cannot be read, is not the one named ("candidate_changed"), the draft is
    #   edited or approved ("edited", "approved") or being made ("drafting"); 400 for text
    #   that cannot be saved.
    def git_drafts(self, run_id: str, action: str, body: dict | None = None) -> tuple[int, dict]:
        from harness.github import drafts

        body = body or {}
        run_dir, facts = self._draft_facts(run_id)
        if run_dir is None:
            return facts.pop("status", 409), facts
        named = str(body.get("candidate") or "")
        if named and named != facts["candidate"]["id"]:
            return 409, {"error": "the candidate changed since this page read it; reload",
                         "kind": "candidate_changed", "candidate_id": facts["candidate"]["id"]}
        try:
            if action == "save":
                # Never a model call to save the person's text: a candidate with no draft
                # yet gets the records' own first.
                drafts.get(run_dir, facts, drafter=None)
                return 200, drafts.save(run_id, facts["candidate"]["id"],
                                        commit_message=body.get("commit_message"),
                                        pr_title=body.get("pr_title") or "",
                                        pr_body=body.get("pr_body") or "")
            if action == "regenerate":
                return 200, drafts.regenerate(run_dir, facts, force=body.get("force") is True,
                                              drafter=self.run_git_draft)
            return 200, drafts.get(run_dir, facts, drafter=self.run_git_draft)
        except drafts.DraftLocked as exc:
            return 409, {"error": str(exc), "kind": exc.kind}
        except ValueError as exc:
            return 400, {"error": str(exc), "kind": "input"}

    # Returns (the whole diff, "") of the publishable candidate, or of the named branch's
    # candidate, uncapped for download; ("", why not) when it cannot be read.
    def full_patch(self, run_dir: Path, branch: str = "") -> tuple[str, str]:
        from harness.github.publish import (
            Locations,
            any_candidate,
            candidate_diff,
        )
        from harness.github.publish import gated_candidate as candidate_of

        where = Locations.of(self.config, tickets_root=self.tickets_root)
        try:
            c = any_candidate(run_dir, branch, where) if branch else candidate_of(run_dir, where)
            return candidate_diff(c)["patch"], ""
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return "", f"the change could not be read: {type(exc).__name__}: {exc}"

    # Returns any candidate the run recorded, for reading only (never the subject of an
    # approval, which reads run_diff's candidate), its diff cut to DIFF_CAP; an "error"
    # answer when it cannot be read.
    def branch_diff(self, run_dir: Path, branch: str) -> dict:
        from harness.github.client import GitHubError
        from harness.github.publish import Locations, any_candidate, candidate_diff

        try:
            c = any_candidate(run_dir, branch, Locations.of(self.config, tickets_root=self.tickets_root))
            d = candidate_diff(c)
        except GitHubError as exc:
            if getattr(exc, "kind", "") in ("missing_branch", "missing_copy") \
                    and self._built_nothing(run_dir, branch):
                # Its builder changed no file: no branch or copy is needed to say so
                # (a later run may delete a branch that holds nothing, repo_copy.prepare).
                return {"error": "Nothing built yet: the builder stopped before it changed "
                                 "any file.", "kind": "nothing_built", "recovery": ""}
            return exc.to_json()
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return {"error": f"this change could not be read: {type(exc).__name__}: {exc}",
                    "kind": "unavailable"}
        patch = d["patch"]
        return {**d, "patch": patch[:DIFF_CAP], "truncated": len(patch) > DIFF_CAP,
                "read_only": True}

    # Says whether the run recorded its candidate on branch as one that built nothing
    # (harness.runtime.workcopy_state.holds_work); False when it cannot be read.
    @staticmethod
    def _built_nothing(run_dir: Path, branch: str) -> bool:
        from harness.runtime import workcopy_state

        try:
            rows = workcopy_state.recorded(run_dir)["candidates"]
        except Exception:  # noqa: BLE001 - unknown is not nothing
            return False
        return any(c.get("branch") == branch and not workcopy_state.holds_work(c) for c in rows)

    # Returns what a revision run changed since the candidate it revises: the diff from the
    # baseline candidate's commit (the run's revision_started record, harness.record.revision)
    # to the run's gated candidate, both read from the run's working copy in a clean room
    # (harness.github.cleanroom: git never runs in the copy), cut to DIFF_CAP. Both
    # identities are checked: the baseline's commit must hold the recorded tree, and the
    # revised candidate's tip must be the commit and tree its checks examined. Read only.
    # Returns: {"from": {"candidate_id", "commit", "tree", "revision"}, "to": {"candidate_id",
    #   "commit", "tree", "revision"}, "patch", "files" [{path, added, removed}], "truncated"};
    #   an answer with "error", "kind" ("not_revision", "unavailable", "baseline_unverified",
    #   "candidate_unverified") and "recovery" otherwise.
    def revision_diff(self, run_dir: Path) -> dict:
        from harness.github.cleanroom import cleanroom
        from harness.github.cleanroom import git as clean_git
        from harness.github.publish import Locations, gated_candidate, not_verified
        from harness.record import revision
        from harness.review import tree_binding
        from harness.runtime import git_ops
        from harness.runtime.host_git import DIFF_FLAGS

        of = revision.of_run(run_dir)
        if not of:
            return {"error": "this run is not a revision of another run's candidate",
                    "kind": "not_revision", "recovery": ""}
        b = of.get("baseline") or {}
        commit, tree = str(b.get("commit") or ""), str(b.get("tree") or "")
        # Object ids only, never anything git could read as an option or a revision range.
        if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
            commit = ""
        branch = str(b.get("branch") or "")
        n = int(of.get("revision") or 2)
        try:
            c = gated_candidate(run_dir, Locations.of(self.config, tickets_root=self.tickets_root))
            with cleanroom(c.copy_path, c.branch) as (room, tip):
                why = not_verified(c, tip, tree_binding.tree_of(room, tip))
                if why:
                    return {"error": f"the revised candidate is not the one its checks examined: {why}",
                            "kind": "candidate_unverified", "recovery": "run the task again"}
                # The baseline is usually in the revised branch's history; else its own branch.
                if commit and not tree_binding.tree_of(room, commit) and branch and clean_git(
                        room, "check-ref-format", f"refs/heads/{branch}").returncode == 0:
                    clean_git(room, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                              "--no-write-fetch-head", "--end-of-options", str(c.copy_path),
                              f"+refs/heads/{branch}:refs/candidate/baseline")
                found = tree_binding.tree_of(room, commit) if commit else ""
                if not commit or not tree or found != tree:
                    return {"error": ("the candidate this revision started from is not in the working "
                                      f"copy as reviewed (commit {commit[:12] or 'unknown'})"),
                            "kind": "baseline_unverified",
                            "recovery": "compare the two runs' Files tabs instead"}
                d = git_ops.diff_between(room, commit, tip, git=lambda *a: clean_git(room, *a))
                stat = clean_git(room, "diff", *DIFF_FLAGS, "--numstat", "--end-of-options",
                                 commit, tip, "--").stdout
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return {"error": f"the two candidates could not be compared: {type(exc).__name__}: {exc}",
                    "kind": "unavailable", "recovery": "reload the page"}
        files = []
        for row in stat.splitlines():
            parts = row.split("\t")
            if len(parts) >= 3:
                files.append({"path": parts[2], "added": parts[0], "removed": parts[1]})
        patch = d.patch
        return {"from": {"candidate_id": str(b.get("candidate_id") or ""), "commit": commit,
                         "tree": tree, "revision": n - 1, "run_id": str(of.get("parent_run_id") or "")},
                "to": {"candidate_id": c.candidate_id, "commit": tip, "tree": c.tree or "",
                       "revision": n},
                "patch": patch[:DIFF_CAP], "truncated": len(patch) > DIFF_CAP, "files": files}

    # Records a decision at a paused run's budget checkpoint, "end" or "approve", once under
    # the request key (harness.record.checkpoints). Approval is refused while the working
    # copy is missing. An approval not yet applied starts the resume (_resume_with); one
    # whose resume is already running is answered as already decided.
    # Returns: {"ok", "decision", "already", ...} or {"ok": False, "error"}.
    def checkpoint_action(self, run_id: str, action: str, body: dict) -> dict:
        from harness.record import checkpoints

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "no paused run with that id in the live runs directory"}
        run_dir = found[1]
        key = str(body.get("key") or "")
        if not key:
            return {"ok": False, "error": "a request key is required"}
        # Not approved while the run's work cannot be found (harness.ui.working_copy).
        blocked = action == "approve" and self.resume_refusal(run_dir)
        if blocked:
            return blocked
        try:
            if action == "end":
                rec = checkpoints.end(run_dir, checkpoint_id=str(body.get("checkpoint_id") or ""),
                                      key=key)
                return {"ok": True, "decision": rec}
            if action != "approve":
                return {"ok": False, "error": f"no action {action!r}"}
            saved = workflow_def_saved(run_dir)
            base = float(((saved or {}).get("parameters") or {}).get("run_usd") or 0)
            rec = checkpoints.approve(run_dir, checkpoint_id=str(body.get("checkpoint_id") or ""),
                                      checkpoint_sha=str(body.get("sha256") or ""),
                                      amount_usd=body.get("amount_usd"), key=key, base_usd=base)
        except checkpoints.AuthorisationError as exc:
            return {"ok": False, "error": str(exc)}
        if rec.get("state") != "approved" or (
                rec.get("already") and self.resume_child(rec["approval_id"])["state"] == "running"):
            # Decided otherwise before, or approved and its resume is running
            # (another tab): said as it was, and nothing more is started.
            return {"ok": False, "decision": rec, "already": True}
        # Approved now, or approved before and never applied (its resume did not
        # begin): started, once; the approval applies by compare-and-set.
        started = self._resume_with(run_id, rec["approval_id"])
        return {"ok": True, "decision": rec, "already": bool(rec.get("already")), **started}

    # Starts "harness resume --budget-approval <approval_id>" for run_id under a new run id,
    # once per approval: a resume of it still starting or running is returned with
    # "duplicate", one whose process ended without applying it is started again. Reserved
    # under the lock before the child starts, so tabs and the scheduler get one resume.
    # Inputs: extra are more CLI arguments (a search choice).
    # Returns: {"started", "run_id", "pid", "resumed_from"} (and "retried_after"), the
    #   working copy's refusal (working_copy.blocks_resume), or {"ok": False, "started":
    #   False, "kind": "running" or "unverified", "error"} while the run's own process may
    #   still be running after RESUME_WAIT (_original_running; the approval is not used).
    # Side effects: Spawns a detached resume child under run control, against the
    #   repository the run was made from.
    def _resume_with(self, run_id: str, approval_id: str,
                     extra: list[str] | None = None) -> dict:
        from harness.pipeline import new_run_id

        # The scheduler's resumes too: never without the run's working copy.
        blocked = working_copy.blocks_resume(self.config, self.runs_root / run_id)
        if blocked:
            return blocked
        # Never beside the run's own process (its workers would run twice): waited
        # for up to RESUME_WAIT, then refused. Nothing is applied before the resume
        # starts, so the approval stays approved and the same action starts it later.
        busy = self._original_running(run_id, wait=self.RESUME_WAIT)
        if busy:
            return {"ok": False, "started": False, "kind": busy, "error": (
                "This run's process is still running or stopping. Your approval is kept: "
                "resume it once the run has stopped." if busy == "running" else
                "Haskap cannot confirm whether this run's process has ended. Your approval "
                "is kept: resume it once the run has stopped.")}
        # Reserved under the lock before the child starts: requests arriving
        # together (tabs, the scheduler) get the one resume, not one each.
        with self._lock:
            earlier = self._requests.get(("resume-approved", approval_id))
            child = self.started.get(earlier["run_id"]) if earlier is not None else None
            # A resume of this approval still starting or running: that one. One
            # whose process ended without applying it (it exited before writing
            # its record): started again. The approval applies once, by
            # compare-and-set (checkpoints.apply), whichever resume gets there.
            if earlier is not None and (earlier.get("pid") is None or child is None
                                        or child.process.poll() is None):
                return {**earlier, "duplicate": True}
            new_id = new_run_id()
            started = {"started": True, "run_id": new_id, "pid": None, "resumed_from": run_id,
                       **({"retried_after": earlier["run_id"]} if earlier is not None else {})}
            self._requests[("resume-approved", approval_id)] = started
        # The repository the run was made from, not this UI's current target.
        argv = self.cli_argv("resume", "--new-run-id", new_id, "--budget-approval", approval_id,
                             *(extra or ()), "--", run_id, mode="",
                             repo=self.recorded_repo(self.runs_root / run_id))
        try:
            proc, tail = self._spawn_controlled(new_id, argv, "resume")
        except BaseException:
            with self._lock:
                self._requests.pop(("resume-approved", approval_id), None)
            raise
        started["pid"] = proc.pid
        with self._lock:
            self.started[new_id] = StartedRun(run_id=new_id, process=proc, stderr=tail)
        return dict(started)

    # Returns the resume this UI started for an approval: {"state": "running", "exited" or
    # "none", "run_id", "exit_code", "stderr"} (stderr only once it exited).
    def resume_child(self, approval_id: str) -> dict:
        with self._lock:
            earlier = self._requests.get(("resume-approved", approval_id))
            child = self.started.get(earlier["run_id"]) if earlier is not None else None
        if earlier is None or child is None:
            return {"state": "none"}
        code = child.process.poll()
        if code is None:
            return {"state": "running", "run_id": earlier["run_id"]}
        return {"state": "exited", "run_id": earlier["run_id"], "exit_code": code,
                "stderr": child.stderr.text() if child.stderr is not None else ""}

    # Spawns "harness resume" under a new id the page can open at once, once per run while
    # that resume is going (a second click, tab or resent request_id gets the one already
    # started).
    # Inputs: extend_minutes (1 to 600) is more time authorised on the page; more_requests
    #   (1 to MAX_MORE_REQUESTS), request_limit (1 to MAX_REQUEST_LIMIT), approved_plan (a
    #   64-hex work plan digest) and the two approvals become the matching "harness resume"
    #   flags; search a search connection choice (search_args).
    # Returns: {"started": True, "run_id", "pid", "resumed_from"}, or {"started": False,
    #   "error", "kind", ...} before anything starts for input out of range, a run not in the
    #   live runs directory (found by name, never by joining the id onto a path), a record
    #   that cannot be acted on, a same-limit resume that would stop again, a missing working
    #   copy, a refused search, or a run whose process is still stopping after RESUME_WAIT.
    # Side effects: Spawns a detached resume child under run control against the repository
    #   the run was made from (no --mode: the run's recorded mode applies).
    def resume_run(self, run_id: str, request_id: str = "", extend_minutes=None,
                   more_requests=None, search: dict | None = None, request_limit=None,
                   approved_plan: str = "", approve_larger: bool = False,
                   approve_larger_budget: bool = False, answer: str = "") -> dict:
        from harness.pipeline import new_run_id

        extra: list[str] = []
        if answer:
            # The person's answer to the question a step asked (its run stopped for it): the
            # resume gives it to the steps in the task's notes (harness.cli --answer).
            text = str(answer).strip()
            if not text or "\0" in text or len(text) > 2000:
                return {"started": False, "kind": "input",
                        "error": "an answer must be text of at most 2000 characters"}
            extra += ["--answer", text]
        if extend_minutes not in (None, "", 0):
            try:
                minutes = float(extend_minutes)
            except (TypeError, ValueError):
                minutes = -1.0
            if not 1 <= minutes <= 600:
                return {"started": False, "kind": "input",
                        "error": "more time must be between 1 and 600 minutes"}
            extra = ["--extend-minutes", f"{minutes:g}", "--extended-by", "the run page"]
        if more_requests not in (None, "", 0):
            # "Continue with N more requests": the person's own choice, on the
            # page, for a run an agent paused at its request bound. Recorded on
            # the new run (``request_bound_raised``); never given by itself.
            try:
                more = int(more_requests)
            except (TypeError, ValueError):
                more = -1
            from harness.cli import MAX_MORE_REQUESTS

            if not 1 <= more <= MAX_MORE_REQUESTS:
                return {"started": False, "kind": "input",
                        "error": f"more requests must be between 1 and {MAX_MORE_REQUESTS}"}
            extra += ["--more-requests", str(more), "--more-requests-by", "the run page"]
        # The resume's request limit and the work plan the person looked at
        # (harness.record.work_plan): the run refuses to start on another plan.
        if request_limit not in (None, "", 0):
            from harness.cli import MAX_REQUEST_LIMIT

            try:
                lim = int(request_limit)
            except (TypeError, ValueError):
                lim = -1
            if not 1 <= lim <= MAX_REQUEST_LIMIT:
                return {"started": False, "kind": "input",
                        "error": f"the request limit must be between 1 and {MAX_REQUEST_LIMIT}"}
            extra += ["--request-limit", str(lim)]
            if approve_larger_budget:
                # "Approve the larger budget": a limit above the resume's
                # default, the person's own choice on this page (recorded).
                extra += ["--approve-larger-budget"]
        if approved_plan:
            if not re.fullmatch(r"[0-9a-f]{64}", str(approved_plan)):
                return {"started": False, "kind": "input", "error": "not a work plan digest"}
            extra += ["--approved-plan", str(approved_plan)]
        if approve_larger:
            # "Approve the larger resume": the person's own choice on this page.
            extra += ["--approve-larger", "--approved-by", "you, on the run page"]

        # By name through the reader, never by joining the id onto a path: an
        # id of ".." is a directory name too.
        if reader.find_run([("live", self.runs_root)], run_id) is None:
            return {"started": False, "error": "only a run in the live runs directory can "
                                               "be resumed", "kind": "input",
                    "recovery": "start the task again instead"}
        # A record that can be read and not acted on (a damaged line, another
        # version, history) is not resumed: said as what is true of it.
        held = reader.record_restriction(self.runs_root / run_id)
        if held is not None:
            return {"started": False, "error": held["sentence"], "kind": "record",
                    "recovery": "start the task again instead"}
        # A run an agent paused at its request limit is not resumed at that
        # same limit where it would only stop there again: the page offers
        # "Continue with N more requests" instead, and so does this answer.
        if not any(a == "--more-requests" for a in extra):
            same = reader.same_limit_refusal(self.runs_root / run_id)
            if same:
                return {"started": False, "kind": "input", "error": same,
                        "recovery": "choose how many more requests to give it"}
        # Its work is in its working copy: not resumed without it.
        blocked = self.resume_refusal(self.runs_root / run_id)
        if blocked:
            return blocked
        # Another search connection, the person's choice on this page: checked
        # here first, so a refusal is said before anything starts.
        more, refused = search_args(self.runs_root / run_id, search)
        if refused:
            return refused
        extra += more
        # Checked and reserved under one lock, before the child starts: two
        # requests at once (two tabs) get one resumed run, not two running
        # the same work side by side.
        with self._lock:
            earlier = self._requests.get(("resume", request_id)) if request_id else None
            if earlier is not None:
                return {**earlier, "duplicate": True}
            own = self.started.get(run_id)
        # The run's own process still ending (its record says it stopped, but
        # it is writing postrun and its archive) is waited for, and never
        # continued beside itself: its workers would run twice.
        if own is not None and own.process.poll() is None:
            try:
                own.process.wait(timeout=self.RESUME_WAIT)
            except subprocess.TimeoutExpired:
                return {"started": False, "kind": "running",
                        "error": "This run is still stopping. Resume it once it has stopped."}
        elif own is None and (ident := self.live_identity(run_id)) is not None:
            # Started by a window that has ended, or controlled by another one:
            # its process, by its verified identity, is waited for the same way.
            import time

            from harness.runtime import run_control

            end = time.monotonic() + self.RESUME_WAIT
            while run_control.alive(ident) and time.monotonic() < end:
                time.sleep(0.2)
            if run_control.alive(ident):
                return {"started": False, "kind": "running",
                        "error": "This run is still running or stopping. Resume it once it "
                                 "has stopped."}
        elif own is None and self._unverified(run_id):
            # A process that may be the run's and cannot be shown to be: not
            # called gone, so nothing is started beside it.
            return {"started": False, "kind": "unverified",
                    "error": "Haskap cannot confirm whether this run's process has ended. "
                             "Resume it once it has stopped."}
        with self._lock:
            going = self._requests.get(("resuming", run_id))
            child = self.started.get(going["run_id"]) if going is not None else None
            if going is not None and (going.get("pid") is None
                                      or (child is not None and child.process.poll() is None)):
                return {**going, "duplicate": True}
            new_id = new_run_id()
            started = {"started": True, "run_id": new_id, "pid": None, "resumed_from": run_id}
            self._requests[("resuming", run_id)] = started
            if request_id:
                self._requests[("resume", request_id)] = started
        # No --mode: a resumed run continues under the mode its original run
        # recorded (cmd_resume reads it back), not whatever this UI runs as.
        # Against the repository the run was made from, not this UI's current target.
        argv = self.cli_argv("resume", "--new-run-id", new_id, *extra, "--", run_id, mode="",
                             repo=self.recorded_repo(self.runs_root / run_id))
        try:
            proc, tail = self._spawn_controlled(new_id, argv, "resume")
        except BaseException:
            with self._lock:
                self._requests.pop(("resuming", run_id), None)
                if request_id:
                    self._requests.pop(("resume", request_id), None)
            raise
        started["pid"] = proc.pid
        with self._lock:
            self.started[new_id] = StartedRun(run_id=new_id, process=proc, stderr=tail)
        return dict(started)

    # Handles "Start again from the newer commit" (harness.runtime.newer_base) for a live
    # run: "preview" returns what it will do and needs approved, writing nothing; "start"
    # starts a new run of the same task and saved definition on exactly the commit, team
    # definition, allowance, task file digest and declared requirement changes the person
    # approved (each compared with the plan computed now; a mismatch starts nothing), once
    # per request_id. The run being looked at is left as it is.
    # Returns: {"ok": True, "plan"} for a preview; {"ok": True, "started": True, "run_id",
    #   "pid", "from_run", "new_base"} for a start; {"ok": False, "error", ...} otherwise.
    # A recorded ticket name that resolves outside the tickets root (a link) is refused
    #   ({"ok": False}), and its request_id is forgotten so a retry is not told it started.
    # Side effects: Spawns a detached "harness run" child under run control.
    def newer_base_action(self, run_id: str, body: dict) -> dict:
        from harness.pipeline import new_run_id
        from harness.runtime import newer_base, workcopy_state
        from harness.workflow import definition as wf

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "no run with that id in the live runs directory"}
        run_dir = found[1]
        what = str(body.get("action") or "")
        if what not in ("preview", "start"):
            return {"ok": False, "error": f"no action {what!r}"}
        try:
            st = working_copy.status(self.config, run_dir, full=False)
        except Exception:  # noqa: BLE001 - the snapshot is read first anyway
            st = {}
        copy_path = Path(st["path"]) if st.get("state") == "present" and st.get("path") else None
        try:
            plan = newer_base.plan(run_dir, copy_path=copy_path)
        except newer_base.NewerBaseError as exc:
            why = str(exc)
            return {"ok": False, "error": why[:1].upper() + why[1:].rstrip(".") + "."}
        if what == "preview":
            return {"ok": True, "plan": plan}
        # Exactly what the person saw and approved, or nothing.
        if str(body.get("new_base") or "") != plan["new_base"]:
            return {"ok": False, "kind": "moved", "plan": plan,
                    "error": f"The repository has moved again, to {plan['new_base'][:12]}. "
                             "Nothing was started.",
                    "recovery": "Look at what starting again will do now, and approve that."}
        if str(body.get("workflow_sha256") or "") != plan["workflow_sha256"]:
            return {"ok": False, "error": "The team definition is not the one shown. Nothing was "
                                          "started."}
        try:
            approved = float(body.get("approve_usd"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Approve the new run's allowance first."}
        if abs(approved - plan["allowance_usd"]) > 0.005:
            return {"ok": False, "error": f"The new run's allowance is "
                                          f"${plan['allowance_usd']:.2f}; approve that amount."}
        # The task file as shown, and the requirement changes ticked on the
        # plan: this new run's own approval, bound to the file's sha now.
        # Nothing of the earlier run's approval is passed on.
        reqs = plan.get("requirements") or {}
        ticked = body.get("requirement_changes") or []
        if not isinstance(ticked, list) or not all(isinstance(i, str) for i in ticked):
            return {"ok": False, "error": "The requirement changes approved are not a list of "
                                          "test ids. Nothing was started."}
        if reqs and str(body.get("ticket_sha256") or "") != reqs["ticket_sha256"]:
            return {"ok": False, "kind": "ticket_changed", "plan": plan,
                    "error": "The task file has changed since it was shown. Nothing was started.",
                    "recovery": "Look at the requirement changes it declares now, and approve "
                                "those."}
        if ticked:
            from harness.decide.test_changes import normalise_test_id

            declared = {normalise_test_id(c["test_id"]) for c in reqs.get("declared") or []}
            undeclared = [i for i in ticked if normalise_test_id(i) not in declared]
            if undeclared:
                return {"ok": False, "kind": "ticket_changed", "plan": plan,
                        "error": "Not a requirement change the task declares now: "
                                 + ", ".join(undeclared) + ". Nothing was started."}
        request_id = str(body.get("request_id") or "")
        with self._lock:
            earlier = self._requests.get(("newer-base", request_id)) if request_id else None
            if earlier is not None:
                return {**earlier, "duplicate": True}
            new_id = new_run_id()
            started = {"ok": True, "started": True, "run_id": new_id, "pid": None,
                       "from_run": run_id, "new_base": plan["new_base"]}
            if request_id:
                self._requests[("newer-base", request_id)] = started
        from harness.record.jsonl import read_jsonl

        head = next((e for e in read_jsonl(run_dir / "audit.jsonl")
                     if e.get("event") == "run_start"), {})
        mode = str(head.get("mode") or "")
        argv = self.cli_argv("run", "--run-id", new_id, mode="" if mode in ("", "balanced") else mode,
                             repo=str(workcopy_state.recorded(run_dir)["copy"].get("origin") or ""))
        if head.get("ticket_path"):
            # Confined to the tickets root, as every run the page starts.
            root = self.tickets_root.resolve()
            ticket = (root / Path(str(head["ticket_path"])).name).resolve()
            if not ticket.is_relative_to(root):
                with self._lock:
                    self._requests.pop(("newer-base", request_id), None)
                return {"ok": False, "error": "The run's task file leads outside the tickets "
                                              "folder (a link). Nothing was started."}
            argv += ["--ticket", str(ticket), "--rebase-ticket-sha256", reqs.get("ticket_sha256", "")]
            for test_id in ticked:
                argv += ["--requirement-change", test_id]
            if ticked:
                argv += ["--ticket-sha256", reqs["ticket_sha256"]]
        argv += ["--workflow-json", json.dumps(wf.load_saved(run_dir)),
                 "--rebase-from", run_id, "--rebase-onto", plan["new_base"],
                 "--rebase-approved-usd", f"{approved:.2f}"]
        if not head.get("ticket_path") and head.get("objective"):
            argv += ["--", str(head["objective"])]
        try:
            proc, tail = self._spawn_controlled(new_id, argv, "run")
        except BaseException:
            with self._lock:
                self._requests.pop(("newer-base", request_id), None)
            raise
        started["pid"] = proc.pid
        with self._lock:
            self.started[new_id] = StartedRun(run_id=new_id, process=proc, stderr=tail)
        return dict(started)

    # Returns {"known": True, "fresh", "ahead_by", "head_sha", "default_branch", "base_sha"}
    # from GitHub (network), or {"known": False, "error", "recovery"}. Unknown freshness
    # disables approval on the page; publish checks again regardless.
    def _freshness(self, c, repo: str | None) -> dict:
        from harness.github.client import GitHubError
        from harness.github.publish import freshness, is_empty_base

        if not repo:
            return {"known": False, "error": "this run's repository has no GitHub origin",
                    "recovery": "choose the repository from GitHub and run the task again"}
        try:
            client = self._client()
            info = client.repo(repo)
            empty = is_empty_base(Path(c.copy_path), c.base_sha)
            return {"known": True, **freshness(c, client, repo, info.default_branch,
                                               empty_base=empty)}
        except GitHubError as exc:
            return {"known": False, **exc.to_json()}

    # Returns {GITHUB_TOKEN: token} for the publish child when this UI's token came from its
    # own exported GITHUB_TOKEN (subprocess_env strips every credential name, so the child
    # would otherwise find none); {} for a token from the 0600 file (the child reads it) or a
    # refused placement. Only the publisher gets it, never a run or a turn.
    @staticmethod
    def _exported_token_env() -> dict[str, str]:
        from harness.github.auth import ENV_NAME, TokenPlacementError, load_token

        try:
            token, source = load_token()
        except TokenPlacementError:
            return {}  # the child refuses and records why
        return {ENV_NAME: token} if token and source == "env" else {}

    # ---- Git stages (harness.github.stages) ------------------------------
    #
    # After review, each Git operation is its own authorization: prepare the
    # final commit, push it to a branch, open a pull request, mark a draft pull
    # request ready for review, merge it, or (an advanced choice) commit directly
    # to the default branch; a decline is recorded too. The page reads
    # the plan, previews the exact sentence, records the authorization here,
    # and the publish child carries it out (`harness publish --authorization`).

    # Returns: (run directory or None, the 404 answer) for run_id.
    def _git_run(self, run_id: str) -> tuple[Path | None, dict]:
        from harness.github.record import RUN_ID

        found = reader.find_run(self.roots, run_id) if RUN_ID.fullmatch(run_id or "") else None
        if found is None:
            return None, {"error": f"no such run: {run_id}", "kind": "input",
                          "recovery": "open the run from the list"}
        return found[1], {}

    # Returns: (a live GitHub client or None, the GitHubError as JSON or None).
    def _git_client(self):
        from harness.github.client import GitHubError

        try:
            return self._client(), None
        except GitHubError as exc:
            return None, exc.to_json()

    # Returns: ["--empty-base-author", "Name <email>"] for a run on a GitHub repository with no
    #   commits (repo, else the UI's target) while GitHub is connected: the connected account
    #   (harness.github.identity.resolve), the author of the run's empty base commit; else
    #   [] (the base is then by repo_copy.LOCAL_AUTHOR; publishing makes the repository's
    #   first commit by the authorized account). Never raises.
    # Side effects: One GitHub API request (GET /user), only for such a repository.
    def _empty_base_author_args(self, repo) -> list[str]:
        try:
            from harness.github import identity as git_identity
            from harness.github import remote
            from harness.runtime import repo_copy

            path = Path(repo) if repo else self.target_path()
            if path is None or not repo_copy.is_unborn(path) or not remote.github_name_of(path):
                return []
            client, _why = self._git_client()
            who = git_identity.resolve(client.viewer()) if client is not None else None
            return ["--empty-base-author", git_identity.author_of(who)] if who else []
        except Exception:  # noqa: BLE001 - no account named: the run decides without one
            return []

    # Returns (status, the git-ops plan: stages.plan() with the drafts this candidate already
    # has, never drafting here).
    def git_plan(self, run_id: str) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.publish import Locations
        from harness.github.remote import GITHUB_WEB

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        client, why = self._git_client()

        # The draft for a candidate as it is now, or None when it has none: the recorded one
        # made again from the current records when they (or the cleaning rules) changed
        # (harness.github.drafts.get with no drafter: never a model call). A plan read never
        # creates a draft, and one being drafted is returned as recorded.
        def drafts_of(candidate_id: str):
            from harness.github import drafts

            found = drafts.peek(run_id, candidate_id)
            if found is None or found.get("status") == "drafting":
                return found
            draft_dir, facts = self._draft_facts(run_id)
            if draft_dir is None or str(facts["candidate"]["id"]) != candidate_id:
                return found
            return drafts.get(draft_dir, facts, drafter=None)

        return 200, stages.plan(run_dir, where=Locations.of(self.config,
                                                            tickets_root=self.tickets_root),
                                client=client, git_base=self.github_git or GITHUB_WEB,
                                drafts_of=drafts_of, github_error=why,
                                lineage=self._revision_lineage(run_id))

    # Reads the approval of run_id's candidate again with its revision's progress
    # (_revision_lineage) when the record alone says changes are requested: a revision that
    # ended without a candidate (failed, stopped) offers the original again, so the run reads
    # as awaiting approval (harness.github.record.approval_of).
    # Returns: The publication dict (live["publication"] and live["phase"] updated in place
    #   when the approval changed).
    def _with_revision(self, run_id: str, live: dict, pub: dict) -> dict:
        from harness.github.record import approval_state, lock_held, read_publication

        lineage = self._revision_lineage(run_id)
        if not lineage:
            return pub
        try:
            ap = approval_state(read_publication(run_id), lock_present=lock_held(run_id),
                                lineage=lineage)
        except (OSError, ValueError):
            return pub
        pub = {**pub, "approval": ap}
        live["publication"] = pub
        if ap["state"] in ("awaiting_approval", "awaiting_review"):
            live["phase"] = {"phase": "awaiting", "action": "approve", "next": ap["words"]}
        elif ap["state"] == "published":
            done = pub.get("state") == "published"
            live["phase"] = {"phase": "finished" if done else "awaiting",
                             "action": "open_pr" if done else "approve", "next": ap["words"]}
        elif ap["state"] == "changes_requested":
            live["phase"] = {"phase": "finished", "action": "", "next": ap["words"]}
        return pub

    # Returns: The revision progress of run_id's change request as the revision loop reports
    #   it (UIState.revision_view, when this build has it), or None; never raises.
    def _revision_lineage(self, run_id: str) -> dict | None:
        view = getattr(self, "revision_view", None)
        if view is None:
            return None
        try:
            out = view(run_id)
        except Exception:  # noqa: BLE001 - the record alone still says where it stands
            return None
        return out if isinstance(out, dict) else None

    # Returns (status, stages.validate_branch() for body's name and mode).
    def git_validate_branch(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.publish import Locations
        from harness.github.remote import GITHUB_WEB

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        client, _why = self._git_client()
        try:
            return 200, stages.validate_branch(
                run_dir, str(body.get("name") or ""), str(body.get("mode") or "new"),
                where=Locations.of(self.config, tickets_root=self.tickets_root), client=client,
                git_base=self.github_git or GITHUB_WEB)
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return 200, {"ok": False, "name": body.get("name"), "error": str(exc)[:300]}

    # Checks an authorization request (stages.check_request(), with the connected account as
    # the commit's identity). record=True records it (stages.authorize()). The stages refuse,
    # among others, a candidate with a failed acceptance criterion (kind criterion_failed).
    # Returns: (the authorization, None) or (None, the refusal as JSON; kind "internal" for an
    #   unexpected error).
    def _git_checked(self, run_dir: Path, body: dict, *, record: bool):
        from harness.github import stages
        from harness.github.client import GitHubError
        from harness.github.publish import Locations
        from harness.github.remote import GITHUB_WEB

        client, _why = self._git_client()
        # Who the connected account is, or why GitHub did not say (the commit's author has
        # no other source: the stages refuse a commit without it, kind no_identity).
        viewer_error = "" if client is not None else "no GitHub account is connected"
        try:
            viewer = client.viewer() if client is not None else None
        except GitHubError as exc:
            viewer, viewer_error = None, f"GitHub did not say who the connected account is ({exc})"
        act = stages.authorize if record else stages.check_request
        # (Recording: the texts must be the drafts record's texts now, _git_texts_now.)
        more = {"texts_now": lambda cid: self._git_texts_now(run_dir.name, cid)} if record else {}
        try:
            return act(run_dir, body if isinstance(body, dict) else {},
                       where=Locations.of(self.config, tickets_root=self.tickets_root),
                       git_base=self.github_git or GITHUB_WEB, viewer=viewer,
                       lineage=self._revision_lineage(run_dir.name),
                       viewer_error=viewer_error, **more), None
        except GitHubError as exc:
            return None, exc.to_json()
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return None, {"error": f"{type(exc).__name__}: {exc}"[:300], "kind": "internal",
                          "recovery": "reload the run and try again"}

    # Returns (status, {"ok": True, "sentence", "sentence_sha256", "final_commit", "identity"
    #   (harness.github.identity.resolve(): name, email, login, source), "commit_author"
    #   ("Name <email>", echoed back on approval), "identity_words" (with where the email is
    #   from),
    #   "commit_time", "auth_id", "problems": [], "summary" (_git_summary: the structured
    #   summary and technical details the Approve tab shows)}) or (200, {"ok": False, "sentence": "",
    #   "final_commit": "", "problems": [the refusal]}): what an authorization of body would
    #   say and make, recording nothing; 404 for an unknown run.
    def git_preview(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import identity as git_identity

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        a, refused = self._git_checked(run_dir, body, record=False)
        if a is None:
            return 200, {"ok": False, "sentence": "", "final_commit": "", "problems": [refused]}
        return 200, {"ok": True, "sentence": a["sentence"],
                     "sentence_sha256": a.get("sentence_sha256"),
                     "final_commit": a.get("final_commit"),
                     "identity": a.get("identity"), "commit_time": a.get("commit_epoch"),
                     "commit_author": a.get("commit_author") or "",
                     "identity_words": git_identity.words(a.get("identity"))
                     if a.get("commit_author") else "",
                     "auth_id": a["auth_id"], "problems": [],
                     "summary": self._git_summary(run_dir, a)}

    # Returns: stages.summary_of(a) with its technical details completed: the candidate's
    #   internal branch, the base branch's head on GitHub now ("" when GitHub cannot say) and
    #   the run's integrity validation state ("" when it cannot be read). Never raises for
    #   those three.
    # Side effects: One GitHub API request (the base branch's head) while GitHub is connected.
    def _git_summary(self, run_dir: Path, a: dict) -> dict:
        from harness.decide import integrity
        from harness.github import stages
        from harness.github.publish import Locations, gated_candidate

        out = stages.summary_of(a)
        tech = out["technical"]
        try:
            tech["candidate_branch"] = gated_candidate(run_dir, Locations.of(
                self.config, tickets_root=self.tickets_root)).branch
        except Exception:  # noqa: BLE001, S110 - shown as unknown
            pass
        try:
            tech["integrity"] = str(integrity.state(run_dir).get("state") or "")
        except Exception:  # noqa: BLE001, S110 - shown as unknown
            pass
        client, _why = self._git_client()
        if client is not None and a.get("repo") and a.get("base"):
            try:
                tech["current_base_head"] = client.branch_sha(a["repo"], a["base"]) or ""
            except Exception:  # noqa: BLE001, S110 - shown as unknown
                pass
        return out

    # Records body as an authorization and starts the publish child to carry it out. Refused
    # before anything is recorded while GitHub is disconnected (every operation: the commit's
    # author is the connected account, read again before any commit is made) or a publish of
    # this run is running ("busy"). Texts other than the drafts record's texts now (a tab that
    # read them before a newer edit) are refused before anything is recorded (kind
    # text_changed); the texts are marked approved in the drafts record
    # (harness.github.drafts), so a later regeneration cannot replace them. A repeated request
    # whose operation is done starts nothing.
    # Returns: (status, {"started", "auth_id", "operation", "final_commit", "sentence",
    #   "sentence_sha256", "pid"} or {"started": False, "already_done": True, ...} or
    #   {"started": False, "error", "kind", "recovery"}); 404 for an unknown run.
    def git_authorize(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import auth as gh_auth
        from harness.github import stages

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        if gh_auth.disconnected() is not None:
            return 200, {"started": False, "kind": "disconnected",
                         "error": "GitHub is disconnected, so nothing was sent to GitHub",
                         "recovery": "connect GitHub again, then approve again"}
        if self._publisher_busy(run_id):
            # Refused before anything is recorded: an authorization that never
            # started would read as interrupted.
            return 200, {"started": False, "error": "already publishing this run",
                         "recovery": "wait for it to finish", "kind": "busy"}
        a, refused = self._git_checked(run_dir, body, record=True)
        if a is None:
            return 200, {"started": False, **refused}
        self._git_mark_approved(run_id, a)
        self._clarification_decided(run_dir)
        from harness.record import person_review

        person_review.resolve_revised(run_dir)
        answer = {"auth_id": a["auth_id"], "operation": a["operation"],
                  "final_commit": a.get("final_commit"), "sentence": a["sentence"],
                  "sentence_sha256": a.get("sentence_sha256")}
        if stages.outcome_of(stages.read_publication(run_id), a) == "done":
            return 200, {"started": False, "already_done": True, **answer}
        return 200, {**self._start_publisher(run_id, ["--authorization", a["auth_id"]]),
                     **answer}

    # Returns: The text_sha256 of the texts run_id's drafts record holds for candidate cid now,
    #   or None when it holds none (an approval is then bound by its own record only).
    @staticmethod
    def _git_texts_now(run_id: str, cid: str) -> str | None:
        from harness.github import drafts

        current = drafts.peek(run_id, cid) or {}
        return str(current.get("text_sha256") or "") or None

    # Marks authorization a's texts approved in the drafts record when they are its texts now
    # (git_authorize refused others before recording: a newer edit is never replaced). A drafts
    # record that cannot take it does not stop the authorization, whose own record keeps the
    # exact texts.
    @staticmethod
    def _git_mark_approved(run_id: str, a: dict) -> None:
        try:
            from harness.github import drafts

            cid = a.get("candidate_id") or a.get("candidate_commit") or ""
            current = drafts.peek(run_id, cid)
            if current is None or current.get("text_sha256") != a.get("approved_text_sha256"):
                return
            drafts.approve(run_id, cid, a["approved_text_sha256"])
        except Exception:  # noqa: BLE001, S110 - bookkeeping beside the authorization
            pass

    # Starts the publish child again for a recorded authorization (resume after a failure or
    # a restart); a finished one starts nothing. Refused as git_authorize is while GitHub is
    # disconnected (every operation), one no longer valid (kind declined,
    # superseded or expired) and one whose push GitHub refused (kind already_refused), before
    # anything starts.
    # Returns: (status, as git_authorize).
    def git_resume(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import auth as gh_auth
        from harness.github import stages
        from harness.github.client import GitHubError

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        a = stages.find_authorization(stages.read_publication(run_id),
                                      str(body.get("auth_id") or ""))
        if a is None:
            return 200, {"started": False, "kind": "not_authorized",
                         "error": "no such authorization for this run",
                         "recovery": "approve the operation first"}
        if gh_auth.disconnected() is not None:
            return 200, {"started": False, "kind": "disconnected",
                         "error": "GitHub is disconnected, so nothing was sent to GitHub",
                         "recovery": "connect GitHub again, then resume"}
        answer = {"auth_id": a["auth_id"], "operation": a["operation"],
                  "final_commit": a.get("final_commit"), "sentence": a.get("sentence")}
        records = stages.read_publication(run_id)
        if stages.outcome_of(records, a) == "done":
            return 200, {"started": False, "already_done": True, **answer}
        try:
            # One declined, replaced by a later approval or expired is not carried out
            # (stages.refuse_invalid); a push GitHub refused is never sent again as it was
            # (stages.refused_push).
            stages.refuse_invalid(records, a)
            stages.refuse_refused_again(records, a)
        except GitHubError as exc:
            return 200, {"started": False, **exc.to_json(), **answer}
        return 200, {**self._start_publisher(run_id, ["--authorization", a["auth_id"]]),
                     **answer}

    # Records that the person declined an operation (stages.decline()): "not now" for a
    # publishing operation, "leave the pull request as it is" for mark_ready and merge_pr.
    # Nothing is sent. Refused while a publication runs ("busy": nothing is cancelled) and
    # once changes were requested or the candidate rejected.
    # Returns: (200, {"declined": True, "operation", "approval"}) or (200, {"declined": False,
    #   "error", "kind", "recovery", "approval"}); (400, the refusal) for an unknown
    #   operation; 404 for an unknown run.
    def git_decline(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.client import GitHubError

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        try:
            out = stages.decline(run_id, str(body.get("operation") or ""),
                                 str(body.get("reason") or ""),
                                 request_id=body.get("request_id"),
                                 lineage=self._revision_lineage(run_id))
        except GitHubError as exc:
            if exc.kind == "input":
                return 400, exc.to_json()
            return 200, {"declined": False, **exc.to_json(),
                         "approval": self._git_approval(run_id, run_dir)}
        return 200, {**out, "approval": self._git_approval(run_id, run_dir)}

    # Returns: The approval state of run_id's candidate as the Approve tab reads it
    #   (stages.status()["approval"], with the revision progress and a follow-up target).
    def _git_approval(self, run_id: str, run_dir: Path) -> dict:
        from harness.github import stages

        follow = stages.follow_up_of(run_dir)
        return stages.status(run_id, lineage=self._revision_lineage(run_id),
                             follow_up=follow if follow and follow["open"] else None)["approval"]

    # Returns the run's notices and interruption requests, including their recorded history.
    def interruptions_answer(self, run_id: str) -> dict:
        from harness.record import interruptions

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return {"error": "no such run"}
        from harness.compute import routing

        pending = interruptions.pending(found[1])
        for request in pending:
            if request.get("approval_kind") == "compute":
                details = request.get("details") if isinstance(request.get("details"), dict) else {}
                request["compute_options"] = routing.options(details)
        from harness.ui import interruption_view

        return {"requests": pending, "notices": interruptions.notices(found[1]),
                "history": interruptions.history(found[1]),
                "risk_checks": interruption_view.risk_blocks(found[1])}

    # Records one answer, approval, decline or notice acknowledgement, then resumes when none remain.
    def interruption_action(self, run_id: str, body: dict) -> dict:
        from harness.record import interruptions

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "Only a live run can take an interruption decision."}
        run_dir = found[1]
        action = str(body.get("action") or "")
        rid = str(body.get("request_id") or "")
        key = str(body.get("key") or body.get("request_key") or "")
        if action == "override_risk":
            from harness.ui import interruption_view

            try:
                result = interruption_view.override(run_dir, body)
                resumed = self.resume_run(run_id, request_id=f"risk-override-{key}")
                return {"ok": True, "override": result, "resume": resumed}
            except (TypeError, ValueError, RuntimeError, OSError) as exc:
                return {"ok": False, "error": str(exc)}
        compute_result = None
        try:
            current = None if action == "ack" else interruptions.request_for(run_dir, rid)
            if action != "ack" and current is None:
                return {"ok": False, "error": "This request is no longer pending; reload the run."}
            if action in ("saved-machine", "raise-local-limits"):
                from harness.compute import execution, routing, settings

                if current.get("approval_kind") != "compute":
                    return {"ok": False, "error": "This is not a compute request."}
                details = current.get("details") if isinstance(current.get("details"), dict) else {}
                options = routing.options(details)
                option = next((row for row in options if row["action"] == action), None)
                if option is None or not option["fits"]:
                    return {"ok": False, "error": "That resource does not fit this request; choose another option or decline."}
                if action == "raise-local-limits":
                    limits = settings.raise_for_run(run_dir, body.get("limits") or option["limits"])
                    compute_result = execution.execute(run_dir, details, run_id=run_dir.name,
                                                      resource="local", limits=limits, request_id=rid)
                else:
                    resource = body.get("resource") or option["resource"]
                    compute_result = execution.execute(run_dir, details, run_id=run_dir.name,
                                                      resource=resource, limits=option["limits"], request_id=rid)
                decision = interruptions.decide(
                    run_dir, request_id=rid, request_sha256=str(current["request_sha256"]),
                    action="approved", answer=str(body.get("answer") or ""), key=key, by="person")
            elif action == "ack":
                decision = interruptions.acknowledge(run_dir, request_id=rid, key=key, by="person")
            else:
                verb = {"answer": "answered", "approve": "approved", "decline": "declined",
                        "approve_once": "approve_once", "approve_run": "approve_run"}.get(action, "")
                if not verb:
                    return {"ok": False, "error": "Choose answer, approve, decline or acknowledge."}
                if action in ("approve_once", "approve_run") and current.get("approval_kind") not in (
                        "download", "install", "host", "handoff"):
                    return {"ok": False, "error": "This request does not use Approve everything."}
                decision = interruptions.decide(
                    run_dir, request_id=rid, request_sha256=str(current["request_sha256"]),
                    action=verb, answer=str(body.get("answer") or ""), key=key, by="person")
            left = interruptions.pending(run_dir)
            resumed = None
            if action in ("answer", "approve", "approve_once", "approve_run", "decline",
                          "saved-machine", "raise-local-limits") and not left:
                resumed = self.resume_run(run_id, request_id=f"interruption-{rid}",
                                          answer=str(body.get("answer") or "") if action == "answer" else "")
            return {"ok": True, "decision": decision, "waiting_for": left,
                    **({"resume": resumed} if resumed is not None else {}),
                    **({"compute_result": compute_result} if compute_result is not None else {})}
        except (TypeError, ValueError, RuntimeError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    # Returns the run's shared board posts in recorded order, including its lineage.
    def board_answer(self, run_id: str) -> dict:
        from harness.record import board, lineage

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return {"error": "no such run"}
        settings = lineage.start_of(found[1]).get("effective_agent_settings") or {}
        communication = {slot: str((row or {}).get("communication") or "handoffs")
                         for slot, row in settings.items()}
        has_board = any(value == "board" for value in communication.values())
        reviewers_blind = any(value == "blind" and ("review" in slot or "evaluator" in slot)
                              for slot, value in communication.items())
        visibility = ("Reviewers are blind: they never see this board. " if reviewers_blind else
                      "Agents whose Communication is Shared board can see this board. ")
        visibility += "It belongs to this run and carries into later runs of the same conversation."
        return {"posts": board.listing(found[1]), "kinds": sorted(board.KINDS),
                "has_board": has_board, "communication": communication, "visibility": visibility}

    # Posts a typed artifact as the person and delivers it to agents as steering.
    def board_post_action(self, run_id: str, body: dict) -> dict:
        from harness.delegation import steering
        from harness.record import board

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "Only a live run can take a board post."}
        by = "person"
        before = {p["id"] for p in board.listing(found[1])}
        try:
            post = board.post(found[1], author=by, step="person", kind=str(body.get("kind") or "note"),
                              text=str(body.get("text") or ""), data=body.get("data"),
                              attachment=body.get("attachment"), request_id=str(body.get("request_id") or ""))
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if post["id"] not in before:
            steering.append(found[1], "note", text=post["text"] or post["kind"], by=by, board_post=post)
        return {"ok": True, "post": post, "posts": board.listing(found[1])}

    # Returns the recorded artifacts and Person review state for the Preview tab.
    def preview_answer(self, run_id: str) -> dict:
        from harness.ui import preview

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return {"error": "no such run"}
        return preview.view(found[1])

    # Returns a recorded artifact version's content path and metadata, never an arbitrary run path.
    def preview_content(self, run_id: str, artifact_id: str, version: int):
        from harness.ui import preview

        found = reader.find_run(self.roots, run_id)
        if found is None:
            raise ValueError("no such run")
        return preview.content(found[1], artifact_id, version)

    # Creates, clears, undoes or sends a Preview annotation, using the run's records only.
    def annotation_action(self, run_id: str, body: dict) -> dict:
        from harness.delegation import steering
        from harness.record import annotations

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "Only a live run can be annotated."}
        run_dir = found[1]
        action = str(body.get("action") or "create")
        by = "person"
        if action == "create":
            note = annotations.create(run_dir, text=str(body.get("text") or ""), author=by,
                                      anchors=list(body.get("anchors") or []),
                                      key=str(body.get("request_id") or ""))
            return {"ok": True, "note": note, "preview": self.preview_answer(run_id)}
        if action == "steer":
            note_id = str(body.get("note_id") or "")
            note = annotations.get(run_dir, note_id) if note_id else None
            if note is None and not note_id:
                note = annotations.create(run_dir, text=str(body.get("text") or ""), author=by,
                                          anchors=list(body.get("anchors") or []),
                                          key=str(body.get("request_id") or ""))
            if note is None:
                return {"ok": False, "error": "The note to send does not exist."}
            if note["status"] == "draft":
                [note] = annotations.mark(run_dir, [note["id"]], "steering")
                steering.append(run_dir, "note", text=note["text"], by=by, annotation=note)
            elif note["status"] != "steering":
                return {"ok": False, "error": "Only a draft note can be sent as steering."}
            return {"ok": True, "note": note, "preview": self.preview_answer(run_id)}
        if action == "clear":
            out = annotations.clear(run_dir, artifact=str(body.get("artifact") or ""),
                                    all_run=bool(body.get("all_run")))
            return {"ok": True, **out, "preview": self.preview_answer(run_id)}
        if action == "undo":
            notes = annotations.undo(run_dir, str(body.get("transaction") or ""))
            return {"ok": True, "notes": notes, "preview": self.preview_answer(run_id)}
        return {"ok": False, "error": "unknown annotation action"}

    # Approves a result in Preview or sends it back with every note to the revision path.
    def person_review_action(self, run_id: str, body: dict) -> dict:
        from harness.record import annotations, person_review
        from harness.record import revision as rev
        from harness.ui import preview

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"ok": False, "error": "Only a live run can be reviewed."}
        run_dir = found[1]
        action = str(body.get("action") or "")
        by = "person"
        rid = str(body.get("request_id") or "")
        mid = ":phase-" in rid
        current = person_review.latest(run_dir, inherited=mid)
        if rid and current.get("request_id") == rid and current.get("state") != "pending":
            return {"ok": True, "decision": current, "preview": self.preview_answer(run_id)}
        if action not in ("approved", "sent_back"):
            return {"ok": False, "error": "choose Approve or Send back"}
        if not rid:
            return {"ok": False, "error": "A Person review decision needs its request id."}
        status = preview.status(run_dir)
        if mid and (status != "awaiting_review" or current.get("state") != "pending"
                    or current.get("request_id") != rid):
            return {"ok": False, "error": "This mid-workflow review is not waiting for a decision."}
        if not mid and (status not in ("awaiting_review", "awaiting_approval")
                        or current.get("state") != "pending"):
            return {"ok": False, "error": "This run is not waiting for Person review."}
        notes = [str(x) for x in body.get("notes") or []]
        if not notes:
            notes = [n["id"] for n in annotations.listing(run_dir)]
        known = {n["id"] for n in annotations.listing(run_dir)}
        if any(n not in known for n in notes):
            return {"ok": False, "error": "Every note must belong to this run and be visible."}
        if action == "approved":
            record = person_review.decide(run_dir, "approved", by=by, notes=notes,
                                          request_id=rid)
            if mid:
                resumed = self.resume_run(run_id, rid)
                return {"ok": resumed.get("started", False), "decision": record,
                        "resume": resumed, "preview": self.preview_answer(run_id)}
            person_review.resolve_revised(run_dir)
            return {"ok": True, "decision": record, "preview": self.preview_answer(run_id)}
        if mid:
            record = person_review.decide(run_dir, "sent_back", by=by, notes=notes,
                                          revision=run_id, request_id=rid)
            resumed = self.resume_run(run_id, rid)
            return {"ok": resumed.get("started", False), "decision": record,
                    "resume": resumed, "preview": self.preview_answer(run_id)}
        revision = str(body.get("revision") or rev.number_of(run_dir) + 1)
        feedback = str(body.get("feedback") or
                       f"Answer the {len(notes)} Preview note(s) across this run's artifacts.")
        if status == "awaiting_approval":
            code, out = self.git_request_changes(run_id, {**body, "request_id": rid,
                                                             "feedback": feedback})
            if code != 200 or out.get("ok") is False:
                return out
            started = out.get("revision_start") or {}
            if not started.get("started") and not started.get("duplicate"):
                return out
        else:
            started = self.start_revision(run_id, {"request_id": rid, "feedback": feedback}, body)
            if not started.get("started") and not started.get("duplicate"):
                return started
        record = person_review.decide(run_dir, "sent_back", by=by, notes=notes,
                                      revision=revision, request_id=rid)
        return {"ok": True, "decision": record, "revision_start": started,
                "preview": self.preview_answer(run_id)}

    # Records a change request for run_id's candidate (stages.request_changes(): the
    # feedback, the candidate's identity, every authorization not yet started ended) and
    # then starts its revision (UIState.start_revision, when this build has it). Nothing is
    # sent to GitHub.
    # Returns: (200, {"ok": True, "repeated", "record", "approval", "revision_start"}) or
    #   (200, {"ok": False, "error", "kind", "recovery", "approval"}); 404 for an unknown run.
    #   A repeated request (the same request_id) starts nothing again: its revision_start is
    #   the revision's progress as it reads now ({"started": False, "repeated": True}).
    def git_request_changes(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.client import GitHubError
        from harness.github.publish import Locations

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        # The words here are the person's own: a source (where quoted words came from) is
        # written only by git_feedback's path, never taken from a page.
        body = {k: v for k, v in (body if isinstance(body, dict) else {}).items()
                if k != "source"}
        try:
            out = stages.request_changes(run_dir, body,
                                         where=Locations.of(self.config,
                                                            tickets_root=self.tickets_root),
                                         lineage=self._revision_lineage(run_id))
        except GitHubError as exc:
            return 200, {"ok": False, **exc.to_json(),
                         "approval": self._git_approval(run_id, run_dir)}
        return 200, {**out, "approval": self._git_approval(run_id, run_dir),
                     "revision_start": self._revision_after_request(run_id, out, body)}

    # Starts the revision of a change request just recorded (out: request_changes()'s
    # answer) through UIState.start_revision, when this build has it. A repeated request
    # starts nothing again.
    # Returns: start_revision's answer, or {"started": False, "repeated": True}, or a
    #   refusal ("revision_unavailable", "internal") that leaves the change request recorded.
    def _revision_after_request(self, run_id: str, out: dict, body: dict) -> dict:
        start = getattr(self, "start_revision", None)
        if out["repeated"]:
            return {"started": False, "repeated": True}
        if start is None:
            return {"started": False, "kind": "revision_unavailable",
                    "error": "this Haskap cannot start a revision run",
                    "recovery": "the change request is recorded; run the task again with "
                                "your feedback"}
        try:
            return start(run_id, out["record"], body)
        except Exception as exc:  # noqa: BLE001 - the change request stays recorded
            return {"started": False, "kind": "internal",
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                    "recovery": "the change request is recorded; retry the revision"}

    # Records a change request made from the feedback GitHub holds on run_id's open pull
    # request (stages.request_changes_from_github(): the items the page chose by id, read
    # again from GitHub and quoted as the feedback), then starts its revision as
    # git_request_changes does. Nothing is sent to GitHub.
    # Returns: (200, {"ok": True, "repeated", "record", "approval", "feedback",
    #   "revision_start"}) or (200, {"ok": False, "error", "kind", "recovery", "approval"}),
    #   kind "disconnected" when no GitHub connection can read the feedback; 404 for an
    #   unknown run.
    def git_feedback(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.client import GitHubError
        from harness.github.publish import Locations

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        client, why = self._git_client()
        if client is None:
            return 200, {"ok": False, **(why or {"error": "GitHub is not connected",
                                                 "kind": "disconnected",
                                                 "recovery": "connect GitHub, then try again"}),
                         "approval": self._git_approval(run_id, run_dir)}
        try:
            out = stages.request_changes_from_github(
                run_dir, body if isinstance(body, dict) else {}, client=client,
                where=Locations.of(self.config, tickets_root=self.tickets_root),
                lineage=self._revision_lineage(run_id))
        except GitHubError as exc:
            return 200, {"ok": False, **exc.to_json(),
                         "approval": self._git_approval(run_id, run_dir)}
        return 200, {**out, "approval": self._git_approval(run_id, run_dir),
                     "revision_start": self._revision_after_request(run_id, out, body)}

    # Records the person's approval of run_id's candidate when its project has no GitHub origin
    # (stages.approve_local()): nothing is published and no commit is made; the candidate stays
    # with its patch to download.
    # Returns: (200, {"ok": True, "repeated", "record", "approval"}) or (200, {"ok": False,
    #   "error", "kind", "recovery", "approval"}); 404 for an unknown run.
    def git_approve_local(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.github import stages
        from harness.github.client import GitHubError
        from harness.github.publish import Locations
        from harness.github.remote import GITHUB_WEB

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        try:
            out = stages.approve_local(run_dir, body if isinstance(body, dict) else {},
                                       where=Locations.of(self.config,
                                                          tickets_root=self.tickets_root),
                                       git_base=self.github_git or GITHUB_WEB,
                                       lineage=self._revision_lineage(run_id))
        except GitHubError as exc:
            return 200, {"ok": False, **exc.to_json(),
                         "approval": self._git_approval(run_id, run_dir)}
        self._clarification_decided(run_dir)
        from harness.record import person_review

        person_review.resolve_revised(run_dir)
        return 200, {**out, "approval": self._git_approval(run_id, run_dir)}

    # Returns (status, stages.status()): with live, the pull request as GitHub reports it now;
    # an operation this UI started is in progress until its child exits.
    def git_status(self, run_id: str, *, live: bool = True) -> tuple[int, dict]:
        from harness.github import stages

        run_dir, missing = self._git_run(run_id)
        if run_dir is None:
            return 404, missing
        client, why = self._git_client() if live else (None, None)
        with self._lock:
            publisher = self.publishing.get(run_id)
        running = publisher is not None and publisher.poll() is None
        follow = stages.follow_up_of(run_dir)
        out = stages.status(run_id, client=client, lock_present=running,
                            lineage=self._revision_lineage(run_id),
                            follow_up=follow if follow and follow["open"] else None)
        if live and client is None and why:
            out["read_error"] = why
        return 200, out

    # Returns: True when a publish child of run_id runs here, in another window or elsewhere.
    def _publisher_busy(self, run_id: str) -> bool:
        key = f"publish-{run_id}"
        with self._lock:
            prior = self.publishing.get(run_id)
        return bool((prior is not None and prior.poll() is None) or self.live_identity(key)
                    or self.control.held_elsewhere(key))

    # Spawns "harness publish <args> -- run_id" under run control (key "publish-<run_id>"),
    # detached in a new session with stdin and stdout to DEVNULL and stderr to a 0600 file
    # opened with O_NOFOLLOW.
    # Returns: {"started": True, "pid"}, or {"started": False, "error", "recovery", "kind":
    #   "busy"} when a publish of this run is already running here, in another window or held
    #   elsewhere.
    # Side effects: The child gets GITHUB_TOKEN only when this UI's token came from that
    #   exported variable (_exported_token_env); it is reaped when it exits (child_reaper).
    def _start_publisher(self, run_id: str, args: list[str]) -> dict:
        # Check, spawn and store under one lock: the server is threaded, and
        # two tabs posting at once must not start two publishers. Nor two
        # windows, nor a window restarted while one publishes: the publisher
        # is under run control (its verified identity, its lock), as a run is.
        key = f"publish-{run_id}"
        with self._publish_lock:
            with self._lock:
                prior = self.publishing.get(run_id)
            if (prior is not None and prior.poll() is None) or self.live_identity(key) \
                    or self.control.held_elsewhere(key):
                return {"started": False, "error": "already publishing this run",
                        "recovery": "wait for it to finish", "kind": "busy"}
            argv = [sys.executable, "-m", "harness.cli", "--config", str(self.config_path),
                    "--tickets-root", str(self.tickets_root),
                    "publish", *args,
                    "--github-api", self.github_api,
                    *(["--github-git", self.github_git]
                      if self.github_git != self._github_web else []),
                    "--", run_id]
            from harness.runtime import run_control

            # Opens the publish child's stderr file and spawns it with the control token.
            def start(token: str):
                # Its stderr to a file of its own (``StderrFile``), never a
                # pipe a window that may be gone would have to read.
                import os

                fd = os.open(self.control.stderr_path(key),
                             os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600)
                try:
                    return self.spawn(argv, cwd=str(Path.cwd()),
                                      env={**subprocess_env(), **self._exported_token_env(),
                                           run_control.TOKEN_ENV: token},
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=fd, start_new_session=True)
                finally:
                    os.close(fd)

            try:
                proc = self._controlled(key, "publish", start, lambda p: p)
            except RuntimeError:
                return {"started": False, "error": "already publishing this run",
                        "recovery": "wait for it to finish", "kind": "busy"}
            with self._lock:
                self.publishing[run_id] = proc
        # Reaped when it exits, whether or not a page asks (child_reaper).
        child_reaper.watch(proc)
        return {"started": True, "pid": proc.pid}

    # Returns reader.is_record_only for run_dir, cached by path and the log's (mtime, size);
    # True when the log cannot be read.
    def record_only_for(self, run_dir: Path) -> bool:
        try:
            key = ("record", str(run_dir), *_version(run_dir / "audit.jsonl"))
        except OSError:
            return True
        with self._lock:
            if key in self._summaries:
                return self._summaries[key]
        value = reader.is_record_only(run_dir)
        with self._lock:
            self._summaries[key] = value
        return value

    # Returns a list row for an archived run whose marker has no summary, built from its log
    # (reader.summary_of) and cached in memory by path and the log's (mtime, size); None
    # when it cannot be read.
    def summary_for(self, run_dir: Path) -> dict | None:
        try:
            key = (str(run_dir), *_version(run_dir / "audit.jsonl"))
        except OSError:
            return None
        with self._lock:
            if key in self._summaries:
                return self._summaries[key]
        try:
            row = reader.summary_of(reader.build_view(run_dir, source="archive"))
        except (reader.UnreadableRun, OSError, ValueError):
            row = None
        with self._lock:
            self._summaries[key] = row
        return row

    # Returns the run roots: [("live", runs root), ("archive", archive root)].
    @property
    def roots(self) -> list[tuple[str, Path]]:
        return [("live", self.runs_root), ("archive", self.archive_root)]

    # Returns remote access as last saved (read each time, so turning it off takes effect on
    # the next request).
    @property
    def remote(self):
        from harness.runtime import remote_access

        return remote_access.load()

    # Returns Access & devices for a signed-in browser: remote access (enabled, origin,
    # suggestions, the gateway's Caddyfile, the saved file's state (remote_access.deployed)
    # and docker command), whether the request is
    # local, the owner (public fields), the mail settings' readiness, this browser and every
    # signed-in browser (only when the current session is valid).
    def access(self, *, local: bool, current: str | None) -> dict:
        import socket

        from harness.access import owner as access_owner
        from harness.access import web as access_web
        from harness.runtime import desktop_host, remote_access

        r = self.remote
        port = self.port if hasattr(self, "port") else 8765
        # Behind a desktop app another device cannot reach this server, and this host's
        # names and addresses (a container's id, a Docker bridge address) are not ones
        # another device could use: no suggestions, and enabling is refused.
        unavailable = desktop_host.remote_access_unavailable()
        suggestions = [] if unavailable else remote_access.suggestions()
        origin = r.origin or (suggestions
                              or [f"https://{socket.gethostname()}.local:8443"])[0]
        own = access_owner.load()
        me = access_web.authorize(current)
        from harness.access import config as access_config
        from harness.access import mail_presets
        from harness.access import passwords as access_passwords

        mail = access_config.load().mail
        preset = mail_presets.by_id(mail.preset or mail_presets.guess(mail.host))
        return {"enabled": r.enabled, "origin": r.origin, "local": local,
                "unavailable": unavailable,
                "suggestions": suggestions, "upstream_port": port,
                "caddyfile": remote_access.caddyfile(origin, port),
                "gateway_file": remote_access.deployed(origin, port),
                "docker": remote_access.docker_command(str(remote_access.gateway_dir())),
                "owner": own.public() if own is not None else {"email": ""},
                "password_min": access_passwords.MIN_LENGTH,
                "mail": {"ready": access_config.mail_ready(mail), "sender": mail.sender,
                         "service": preset["name"] if preset and mail.host else ""},
                "this_device": me.device if me is not None else "",
                "devices": access_web.default().owner_devices(current) if me is not None else []}

    # Tells whether a request with this session may use the UI: only a valid owner session
    # (harness.access.web.authorize; a pending sign-in is not one), asked the same way of
    # every request.
    def authorised(self, session: str | None, *, client: str = "") -> bool:
        from harness.access import web as access_web

        return access_web.authorize(session, client=client) is not None

    # Returns (creating it) the lock that keeps one Task Planner turn at a time per conversation.
    def session_lock(self, session_id: str) -> threading.Lock:
        with self._lock:
            return self._session_locks.setdefault(session_id, threading.Lock())

    # Starts argv with subprocess.Popen and kw (UIState.spawn's default). The environment is
    # the caller's env exactly as given (every caller passes one made by subprocess_env), else
    # subprocess_env(): never this process's own. For a run spawn_run starts under control,
    # argv runs under its run keeper (run_control.keeper_argv, the member list path set for
    # this thread by spawn_run), which hands that environment on to the run unchanged, so the
    # process returned is the keeper's.
    # Returns: The Popen.
    def popen(self, argv: list[str], *, env: dict | None = None, **kw) -> subprocess.Popen:
        from harness.runtime import run_control

        members = getattr(self._spawn_local, "members", None)
        if members is not None:
            argv = run_control.keeper_argv(argv, members)
        return subprocess.Popen(argv, env=env if env is not None else subprocess_env(), **kw)

    # Starts a run, resume or continuation child detached: stdin and stdout to DEVNULL (the
    # run's artifacts are the record), stderr to a 0600 file of its own (O_NOFOLLOW) so a
    # child that exits before writing its record can say why, in a new session, with the
    # control token in its environment when one is set for this spawn, and then under its run
    # keeper (popen: the keeper is the process returned; a test's spawn sees the run's argv).
    # Returns: (the process, its StderrFile).
    # Side effects: The child is reaped when it exits (child_reaper).
    def spawn_run(self, argv: list[str]) -> tuple[subprocess.Popen, StderrFile]:
        import os
        import uuid

        from harness.runtime import run_control

        env = subprocess_env()
        # Its own token and key (``_spawn_controlled``): how a restarted UI knows it.
        token = getattr(self._spawn_local, "token", "")
        key = getattr(self._spawn_local, "key", "") or f"spawn-{uuid.uuid4().hex[:12]}"
        if token:
            env[run_control.TOKEN_ENV] = token
            # Under its keeper (harness.runtime.run_keeper, added by popen): its whole
            # tree stays the keeper's descendant, and what it leaves when it ends is ended.
            self._spawn_local.members = self.control.members_path(key)
        err = self.control.stderr_path(key)
        fd = os.open(err, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        try:
            proc = self.spawn(argv, cwd=str(Path.cwd()), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=fd, start_new_session=True)
        finally:
            self._spawn_local.members = None
            os.close(fd)
        # Reaped as soon as it exits, not when a page next asks (child_reaper).
        child_reaper.watch(proc)
        return proc, StderrFile(err)

    # Returns the repository a run was made from, as its working-copy record names it, when
    # that folder exists (every resume the page starts targets it), else "".
    def recorded_repo(self, run_dir: Path) -> str:
        from harness.runtime import workcopy_state

        try:
            origin = str((workcopy_state.recorded(Path(run_dir))["copy"] or {}).get("origin") or "")
        except Exception:  # noqa: BLE001 - no record: the resume itself decides
            return ""
        return origin if origin and Path(origin).is_dir() else ""

    # Builds "python -m harness.cli <command>" with this UI's config, tickets root and target:
    # the one builder for every child the UI starts.
    # Inputs: mode None means the UI's own mode ("" for balanced); "" means none (a child
    #   that must use a recorded mode, such as resume). repo, a repository something
    #   recorded, wins over the UI's current target when it differs; test_command goes with it.
    # Returns: the argv list.
    def cli_argv(self, *command: str, mode: str | None = None,
                 repo: str | None = None, test_command: str | None = None) -> list[str]:
        if mode is None:
            mode = self.config.mode if getattr(self.config, "mode", "") != "balanced" else ""
        with self._lock:
            target, command_override = self.target_override, self.test_command_override
        current = self.target_path()
        if repo and not (current is not None and Path(repo).resolve() == current.resolve()):
            where = ["--repo", str(repo), *(["--test-command", test_command]
                                            if test_command else [])]
        else:
            # The UI's own target, as it was given: `--self` is a permission,
            # not only a path, and is handed on as one.
            chosen = command_override or test_command
            where = [*(["--repo", str(target)] if target else self.target_args),
                     *(["--test-command", chosen] if target and chosen else [])]
        return [sys.executable, "-m", "harness.cli", "--config", str(self.config_path),
                "--tickets-root", str(self.tickets_root.resolve()),
                *where, *(["--mode", mode] if mode else []), *command]

    # Runs the agent's turns of a conversation in a "harness spec-turn" child (at most
    # planner_max_calls calls) and waits for it, under run control (key "turn-<sid>"): one
    # window runs a conversation's turn at a time. The child dies with this thread
    # (_dies_with_this_thread), is stopped at SPEC_TURN_SECONDS, and is ended when the owner
    # presses Stop (stop_turn) or this window stops (stop_turns; none starts after that).
    # Inputs: mode and repo are the conversation's own, as it recorded them; max_turns
    #   (default planner_max_calls) bounds the child's calls.
    # Returns: (exit code, stderr); (75, why) when another window is answering in this
    #   conversation.
    def run_spec_turn(self, sid: str, *, mode: str | None = None,
                      repo: str | None = None, max_turns: int | None = None) -> tuple[int, str]:
        # This thread waits for the turn: a UI killed outright takes the
        # turn with it, rather than leaving it calling models unwatched.
        # Written down under control too (``_controlled``): one window runs a
        # conversation's turn at a time, and a restarted one knows at once
        # that the turn ended with the window.
        from harness.runtime import run_control

        # The turn this thread runs (_take_turn): the child answers only while it is the
        # conversation's current one, so a turn an edit superseded never calls a model.
        op = getattr(self._spawn_local, "turn_op", "")
        argv = _dies_with_this_thread(self.cli_argv("spec-turn", "--session-id", sid,
                                                    "--max-turns",
                                                    str(max_turns or planner_max_calls()),
                                                    *(["--operation", op] if op else []),
                                                    mode=mode, repo=repo))
        key = f"turn-{sid}"
        started_with: list[str] = [""]

        # Spawns the turn child with the control token, its output to pipes this thread reads,
        # and registers it, under the lock stop_turns takes: once this window stops, no child
        # starts (_WindowStopping), and one started before is registered for it to end.
        def start(token: str) -> subprocess.Popen:
            started_with[0] = token
            with self._lock:
                if self._turns_stopping.is_set():
                    raise _WindowStopping
                child = subprocess.Popen(
                    argv, cwd=str(Path.cwd()),
                    env={**subprocess_env(), run_control.TOKEN_ENV: token},
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True)
                self._turn_procs[sid] = child
            return child

        if self._turns_stopping.is_set():
            return 1, "this Haskap window is stopping; nothing was sent"
        try:
            proc = self._controlled(key, "turn", start, lambda p: p)
        except _WindowStopping:
            return 1, "this Haskap window is stopping; nothing was sent"
        except RuntimeError:
            return 75, ("the Task Planner is already answering in this conversation in another "
                        "Haskap window; wait for it there, then reload")
        # Known by session for as long as it runs, so Stop (``stop_turn``) can
        # end it and every runtime process under it.
        with self._lock:
            self._turn_procs[sid] = proc
        try:
            _out, err = proc.communicate(timeout=SPEC_TURN_SECONDS)
        except subprocess.TimeoutExpired:
            # The child and everything under it is killed; the session keeps
            # every turn already saved.
            from harness.runtime import switchgate

            switchgate.kill_tree(proc)
            proc.communicate()
            return 124, (f"the Task Planner took longer than {SPEC_TURN_SECONDS // 60} minutes "
                         "and was stopped; reload to see what it saved, then answer again")
        finally:
            with self._lock:
                if self._turn_procs.get(sid) is proc:
                    self._turn_procs.pop(sid, None)
            # Only this turn's record: a next turn started while this one's
            # process was still ending holds the key now, and finishing it
            # here would kill that turn's process.
            rec = self.control.read(key) or {}
            if rec.get("token") == started_with[0]:
                self._finish(key, rec, self._identity(key, rec))
        return proc.returncode, err

    # How long a stopped turn's process has to write its record (SIGTERM, as
    # Stop run does) before it and everything under it is killed.
    TURN_STOP_GRACE = 10.0
    # A stopped run writes its record, postrun and archive first.
    RUN_STOP_GRACE = 300.0
    # How long a resume waits for the run's own process to end.
    RESUME_WAIT = 20.0

    # Stops the Task Planner turn running in a conversation: its process is sent SIGTERM
    # (the turn records how it ended and closes its plan sessions), and whatever still runs
    # after TURN_STOP_GRACE (the supervisor, the turn, a runtime such as Claude Code, Codex
    # or the Kimi Code CLI) is killed, in a background thread. What the turn saved is kept
    # and the turn is recorded as stopped by its owner. A turn started by a window that has
    # ended is stopped by its verified identity.
    # Returns: (202, the conversation view with "stopping") while stopping; 404 for an
    #   unknown session; 409 when nothing is running.
    def stop_turn(self, sid: str) -> tuple[int, dict]:
        from harness.decide import spec_session

        with self._lock:
            proc = self._turn_procs.get(sid)
        try:
            view = self.session_view(spec_session.load(self.tickets_root, sid))
        except spec_session.SessionError as exc:
            return 404, {"error": str(exc)}
        if proc is None:
            # A turn a window that has ended started, by its verified identity
            # (turns end with their window, so this is the rare one left).
            import time

            key = f"turn-{sid}"
            ident = self.live_identity(key)
            if ident is not None and self.control.take(key):
                with self._lock:
                    self._turn_stops.add(sid)
                self._begin_stop(key, ident, {"requested_at": time.time(),
                                              "grace": self.TURN_STOP_GRACE})
                return 202, {**view, "stopping": True}
        if proc is None or proc.poll() is not None:
            return 409, {"error": "Nothing is running in this conversation.",
                         "kind": "not_running", "session": view}
        with self._lock:
            self._turn_stops.add(sid)
        threading.Thread(target=_end_process_tree, args=(proc, self.TURN_STOP_GRACE),
                         name=f"stop-{sid}", daemon=True).start()
        return 202, {**view, "stopping": True}

    # ---- Conversations ---------------------------------------------------
    #
    # A person's message is saved, then the agent's turn runs in the
    # background and the page polls. The turn's state is the session's
    # `operation`; every request that changes a conversation names itself
    # with a request id, so the same request resent (a retry after a
    # dropped connection, a second tab, a double click) finds its work
    # already done instead of doing it again.

    # Tells whether someone chose what runs work on: in the browser, or with --repo or
    # --self when the UI started (the config's default is not a choice).
    def target_chosen(self) -> bool:
        return bool(self.target_override or self.target_args)

    # Returns the repository runs work on: the browser's choice, else the --repo or --self
    # the UI started with; None when none was chosen.
    def target_path(self) -> Path | None:
        if self.target_override:
            return self.target_override
        args = list(self.target_args)
        if "--repo" in args:
            return Path(args[args.index("--repo") + 1])
        if "--self" in args:
            return Path(self.config.repo_path).resolve()
        return None

    # Returns the test runner the repository names when it differs from the configured
    # default ("npm test" for a package.json with a test script), else None.
    def detected_test_command(self, repo) -> str | None:
        from harness.decide.environment import detect_test_command

        if not repo or not Path(repo).is_dir():
            return None
        found = detect_test_command(Path(repo), self.config.test_command)
        return (found["command"] if found["source"] == "detected" and found["command"]
                and found["command"] != self.config.test_command else None)

    # Returns the test command chosen with the target, or "".
    def target_test_command(self) -> str:
        if self.target_override:
            return self.test_command_override
        args = list(self.target_args)
        return args[args.index("--test-command") + 1] if "--test-command" in args else ""

    # Returns requested, else the UI's mode, else "balanced".
    # Errors: ValueError for a mode that is not committed.
    def conversation_mode(self, requested: str = "") -> str:
        from harness.config import available_modes

        mode = requested or getattr(self.config, "mode", "") or "balanced"
        if mode not in available_modes(self.config_path):
            raise ValueError(f"no such mode {mode!r}; committed modes are "
                             + ", ".join(available_modes(self.config_path)))
        return mode

    # Returns what one conversation in mode may spend (its spec stage limit), None when the
    # mode's config cannot be read. Cached per mode.
    def allowance_for(self, mode: str) -> float | None:
        from harness.config import load_config

        with self._lock:
            if mode in self._allowances:
                return self._allowances[mode]
        try:
            value = load_config(self.config_path, mode=mode).budget.stage_usd.get("spec")
        except (OSError, ValueError):
            value = None
        with self._lock:
            self._allowances[mode] = value
        return value

    # Tells whether a workflow run this backend started, or a conversation turn it runs, is
    # under way (an in-app install is refused meanwhile: harness.runtime.app_install).
    def work_under_way(self) -> bool:
        with self._lock:
            runs = list(self.started.values())
            turns = list(self._turns.values())
        return (any(r.process.poll() is None for r in runs)
                or any(t is not None and t.is_alive() for t in turns))

    # Tells whether this process's thread for sid's turn is alive.
    def turn_running_here(self, sid: str) -> bool:
        with self._lock:
            t = self._turns.get(sid)
        return t is not None and t.is_alive()

    # Returns the latest agent turn as it stands now, not only as last written: a turn this
    # process runs is running while its thread waits; a saved answer makes it completed
    # ("finishing"); a turn another process ran is judged by the spec run it wrote, then by
    # its control record's verified identity, then by its heartbeat; one none of these
    # accounts for is interrupted (lost). None without an operation.
    def effective_turn(self, sid: str, op: dict | None, run_ids: list[str], *,
                       answered: bool = False) -> dict | None:
        from harness.record import heartbeat, operations

        if not op:
            return None
        op = dict(op)
        runs = list(run_ids)[int(op.get("run_index") or 0):]
        run_dir = self.runs_root / runs[-1] if runs else None
        op["run_id"] = runs[-1] if runs else ""
        if op.get("state") != "running":
            return op
        if answered:
            # The agent's answer is saved; its process is only finishing its
            # own record. For the conversation the turn is done, and the next
            # message may be sent.
            op.update(state="completed", finishing=True)
            return op
        beat = heartbeat.read(run_dir) if run_dir is not None else None
        if self.turn_running_here(sid):
            op["liveness"] = (operations.liveness(heartbeat_age=beat["age"],
                                                  heartbeat_ended=False, exited=False)
                              if beat else operations.LIVE)
            return op
        # ``op`` was read before the check above, and a turn thread of this
        # process records how its turn ended before it stops (``_take_turn``):
        # a turn that ended in between is read again, as that thread recorded
        # it, not judged from the child's own record.
        from harness.decide import spec_session

        try:
            now = spec_session.header(self.tickets_root, sid).get("operation") or {}
        except spec_session.SessionError:
            now = {}
        if now.get("id") == op.get("id") and now.get("state") != "running":
            return {**now, "run_id": op["run_id"]}
        ending = _spec_run_ending(run_dir) if run_dir is not None else None
        if ending is not None:
            op.update(ending)
            op["resolved_from_record"] = True
            return op
        # The turn's process by its verified identity (``run_spec_turn``):
        # running in another window, or known to be gone. A gone one is
        # interrupted now, not once its heartbeat has been silent for minutes.
        key = f"turn-{sid}"
        rec = self.control.read(key) or {}
        if rec.get("token") and float(rec.get("spawned_at") or 0) \
                >= (_epoch(op.get("started") or "") or 0) - 5:
            if self.live_identity(key) is not None:
                op["liveness"] = operations.LIVE
                return op
            if rec.get("process") or rec.get("done"):
                op.update(state="interrupted", liveness=operations.LOST,
                          error="the agent's turn ended without recording an answer "
                                "(the Haskap window running it was closed or restarted)",
                          recovery="Try again. Nothing from the interrupted turn was saved.")
                return op
        if beat is not None:
            live = operations.liveness(heartbeat_age=beat["age"], heartbeat_ended=beat["ended"])
            if live != operations.LOST:
                op["liveness"] = live
                return op
        elif _age_of(op.get("started")) < 120:
            op["liveness"] = operations.LIVE     # its child has not started recording yet
            return op
        op.update(state="interrupted", liveness=operations.LOST,
                  error="the agent's turn ended without recording an answer "
                        "(the Haskap server may have been restarted during it)",
                  recovery="Try again. Nothing from the interrupted turn was saved.")
        return op

    # Returns (each file operation the guard saw one agent turn attempt, with what was
    # refused and whether the tool call completed, the turn's successful model calls), from
    # the turn's hooks, spans and proxy records; empty on a read error.
    def _turn_steps(self, session, run_dir: Path) -> tuple[list[dict], int]:
        from harness.record.jsonl import read_jsonl

        roots = [session.repo_path] if session.repo_path else []
        steps, calls = [], 0
        try:
            done = {str((json.loads(sp.get("tool_input") or "{}") or {}).get("path") or "")
                    for sp in read_jsonl(run_dir / "spans.jsonl") if sp.get("tool_name")} \
                if (run_dir / "spans.jsonl").exists() else set()
            for h in read_jsonl(run_dir / "hooks.jsonl"):
                verb, _, target = str(h.get("attempted") or "").partition(" ")
                if not verb:
                    continue
                denied = h.get("decision") == "deny"
                # Viewing a directory lists it; "Read ." said nothing.
                if verb == "view" and target and Path(target).is_dir():
                    verb = "list"
                short = reader._shorten_path(target, roots) if target else ""
                steps.append({"ts": h.get("ts") or "", "op": verb, "denied": denied,
                              "target": "" if short in (".", "") and verb == "list" else short,
                              "done": (not denied) and target in done,
                              "reason": _refusal_words(str(h.get("reason") or ""))
                              if denied else ""})
            calls = sum(1 for r in read_jsonl(run_dir / "proxy.jsonl")
                        if int(r.get("status") or 0) < 400)
        except (OSError, ValueError):
            pass
        steps.sort(key=lambda x: x["ts"])
        return steps, calls

    # Returns what the running turn has done so far: its recent steps (enough to follow the work
    # in detail, not only the last few), the step count and model calls (counted, not priced).
    def turn_progress(self, session, op: dict | None) -> dict:
        out = {"steps": [], "model_calls": 0}
        if not op or not op.get("run_id"):
            return out
        steps, calls = self._turn_steps(session, self.runs_root / op["run_id"])
        out.update(steps=steps[-60:], step_count=len(steps), model_calls=calls)
        return out

    # Returns each finished agent turn's activity in order (one entry per run of the
    # conversation: steps, model calls, the Task Planner's web searches and reads, and the
    # repository readers it sent).
    def turn_activity(self, session) -> list[dict]:
        out = []
        for run_id in session.run_ids or []:
            run_dir = self.runs_root / run_id
            if not run_dir.exists():
                out.append({"run_id": run_id, "steps": [], "model_calls": 0})
                continue
            steps, calls = self._turn_steps(session, run_dir)
            # The Task Planner's web searches in that turn, from its record
            # (harness.research.planner_search).
            from harness.agents import repository_reader
            from harness.research import planner_search

            out.append({"run_id": run_id, "steps": steps[-200:], "step_count": len(steps),
                        "model_calls": calls, "searches": planner_search.turn_lines(run_dir),
                        "reads": planner_search.turn_reads(run_dir),
                        "readers": repository_reader.turn_lines(run_dir)})
        return out

    # Builds a conversation for the page: the stored session, the turn as it stands now
    # (effective_turn; a failure recorded without a classification is classified for
    # display only), its progress, activity, repository label, mode, allowance, planning
    # requests, task version, attachments, unresolved calls, where to fix a refused key,
    # a plan sign-in or a plan limit, and each reply's project context ("context_view").
    def session_view(self, session) -> dict:
        view = session.to_json()
        op = self.effective_turn(session.session_id, session.operation, session.run_ids,
                                 answered=_answered(session.status, session.awaiting_human,
                                                    session.turns[-1].ts if session.turns else "",
                                                    session.operation))
        if op and op.get("state") == "failed" and not op.get("failure"):
            # A failure recorded without a classification is classified from
            # its own text, for display; the record on disk is left as written.
            raw = str(op.get("error") or "").split("Detail: ", 1)[-1]
            op = {**op, **classify_turn_failure(1, raw, session, self.allowance_for(session.mode))}
        view["turn"] = op
        view["in_flight"] = bool(op and op.get("state") == "running")
        if session.designer:
            # A conversation with Designer: its proposals that passed Haskap's check, the
            # workflow it changes; never the pending proposal or the catalogue.
            from harness.workflow import designer as designer_mod

            view["designer"] = designer_mod.view(session)
        # Each message of the person's with its stable id and revision, and whether the
        # latest one may be edited now (edit_target; the page offers Edit only then).
        from harness.decide import spec_session

        for i, t in enumerate(session.turns):
            if t.who == "human":
                view["turns"][i].update(message_id=spec_session.message_id(t, i),
                                        revision=t.rev)
        # Under each Task Planner reply that used other conversations of its project: which,
        # and what of them (harness.ui.project_context_view); the raw records stay on disk.
        from harness.ui import project_context_view

        try:
            project_context_view.context_views(view["turns"], self.tickets_root)
        except Exception:  # noqa: BLE001 - a view; the reply is shown without it
            for t in view["turns"]:
                t.pop("context", None)
                t.pop("context_view", None)
        target, blocked = self.edit_target(session)
        view["editable"] = target is not None
        view["edit"] = target
        view["edit_blocked"] = blocked
        # Whether a run started from the task version shown now (_task_runs): a version made by
        # Change task after a run has none, so the page shows its plan card and Start.
        view["task_started"] = blocked == "run_started" or (
            target is None and session.status == "ready" and bool(self._task_runs(session)))
        view["activity"] = self.turn_activity(session)
        if view["in_flight"]:
            view["progress"] = self.turn_progress(session, op)
        mode = session.mode or self.conversation_mode("")
        view["repo"] = self.repo_label(session.repo_path)
        if session.designer:
            # A workflow draft holds no repository: whatever an earlier draft
            # inherited from the then-selected repository is not shown, offered or
            # grouped by — the draft is its own thing, apart from any project.
            view["repo"] = {"name": "", "branch": "", "github": None}
            view["repo_path"] = ""
        # Its title as the sidebar shows it (harness.ui.run_naming), so the page does not wait
        # for the sidebar's list to name it.
        from harness.ui import run_naming

        try:
            view["title"] = run_naming.conversation_title(self, session.session_id)
        except Exception:  # noqa: BLE001 - a title, never a reason the view fails
            view["title"] = ""
        view["effective_mode"] = mode
        view["mode_recorded"] = bool(session.mode)
        view["allowance_usd"] = self.allowance_for(mode)
        # Model requests the conversation used of its allowance
        # (harness.subscription.planning_requests): one quiet line on the page.
        from harness.subscription import planning_requests

        try:
            view["planning_requests"] = planning_requests.usage(self.tickets_root,
                                                                session.session_id)
        except Exception:  # noqa: BLE001 - a view; the ledger is what it is
            view["planning_requests"] = None
        # Which version of the task this is (1 + those replaced by "Change task").
        view["task_version"] = len(session.ticket_versions) + (1 if session.ticket_path else 0)
        # A task the spec agent wrote and the harness refused, which can be
        # checked again without a model call (recheck_ticket).
        view["saved_task"] = self.saved_ticket(session) is not None
        view["attachments"] = self._turn_files(session)
        view["unresolved_calls"] = self._unresolved_calls(session)
        if (op or {}).get("failure") == "auth":
            # Where to fix it: the provider's connection in Model providers,
            # which is where a key is replaced. No file path and no variable
            # name here: how a key is stored is not something this page asks a
            # person to know.
            from harness.runtime import provider_keys

            prov = provider_keys.PROVIDERS.get(op.get("provider", ""))
            view["credential_help"] = {
                "provider": prov.id if prov else "",
                "page": "#settings/models" + (f"/{prov.id}" if prov else "")}
        elif (op or {}).get("failure") == "plan_auth":
            # A plan whose sign-in ended or whose key was refused: renewed on
            # its own card in Model providers, not by an API key.
            from harness import providers

            a = providers.adapter((op or {}).get("route") or (op or {}).get("provider") or "")
            view["credential_help"] = {
                "provider": a.card if a else "", "connection": a.name if a else "",
                "page": "#settings/models" + (f"/{a.card}" if a else "")}
        elif (op or {}).get("failure") == "plan_limit":
            view["limit_help"] = self.limit_help(op)
        if session.clarification:
            # A clarification conversation: the change request it is about, as it is now. It
            # makes no model request itself (its answers count in the original conversation).
            view["clarification"] = self.clarification_view(session)
            view["planning_requests"] = None
        return view

    # Answers a poll of a conversation's turn draft while it is written
    # (harness.decide.turn_stream): only what the stream file gained since "after" and the
    # session's header; the whole session only when the stream does not say the turn is
    # over and the turn is not running here (_turn_ended).
    # Returns: (200, the stream body); 400 for bad input; 404 for an unknown session.
    def turn_stream(self, sid: str, *, turn: str = "", after: str = "0") -> tuple[int, dict]:
        from harness.decide import spec_session, turn_stream

        try:
            seen = max(int(after or 0), 0)
        except ValueError:
            return 400, {"error": "after is the last seq the page has, a whole number",
                         "kind": "input"}
        try:
            op = spec_session.header(self.tickets_root, sid).get("operation") or {}
        except spec_session.SessionError as exc:
            return 404, {"error": str(exc)}
        turn = turn or str(op.get("id") or "")
        if not turn:
            return 200, {"session_id": sid, "turn": None, "seq": 0, "since": 0,
                         "reset": False, "text": "", "deltas": [], "streamed": False,
                         "started": False, "done": True, "outcome": ""}
        try:
            out = turn_stream.read(self.tickets_root, sid, turn, after=seen)
        except turn_stream.StreamError as exc:
            return 400, {"error": str(exc), "kind": "input"}
        if not out["done"]:
            ended = self._turn_ended(sid, turn, op)
            if ended:
                out.update(done=True, outcome=ended)
        return 200, {"session_id": sid, **out}

    # Returns how a turn whose stream has no end line ended, as the session's record has it:
    # "" while it still runs, "ended" when another turn has started since or the session
    # cannot be read, "answered", "failed" or "stopped" as effective_turn judges it.
    def _turn_ended(self, sid: str, turn: str, op: dict) -> str:
        from harness.decide import spec_session

        if op.get("id") != turn:
            return "ended"
        if op.get("state") == "running" and self.turn_running_here(sid):
            return ""
        try:
            session = spec_session.load(self.tickets_root, sid)
        except spec_session.SessionError:
            return "ended"
        now = self.effective_turn(sid, session.operation, session.run_ids,
                                  answered=_answered(session.status, session.awaiting_human,
                                                     session.turns[-1].ts if session.turns else "",
                                                     session.operation)) or {}
        state = str(now.get("state") or "")
        if now.get("id") != turn:
            return "ended"
        if state == "completed":
            return "ended" if session.needs_agent else "answered"
        return {"running": "", "failed": "failed", "interrupted": "stopped"}.get(state, "ended")

    # Returns the model calls a conversation's turns made that the proxy saw answered but no
    # costed model span covers: usage not yet in its spend.
    def _unresolved_calls(self, session) -> int:
        from harness.record.jsonl import read_jsonl

        n = 0
        for run_id in session.run_ids or []:
            d = self.runs_root / run_id
            try:
                ok = sum(1 for r in read_jsonl(d / "proxy.jsonl") if int(r.get("status") or 0) < 400)
                # Any costed model span of the conversation (the Task Planner's,
                # Designer's, a helper's) alike.
                costed = any(not sp.get("tool_name") and (sp.get("tokens_in") or sp.get("cost_usd"))
                             for sp in read_jsonl(d / "spans.jsonl"))
            except (OSError, ValueError):
                continue
            if ok and not costed:
                n += ok
        return n

    # Returns what the page shows for each file sent in the conversation (name, kind, pages,
    # state, readability, sha256; "(missing)" for one that cannot be loaded).
    def _turn_files(self, session) -> dict:
        from harness.decide import attachments

        out = {}
        for t in session.turns:
            for att_id in t.attachments:
                try:
                    r = attachments.load(self.tickets_root, att_id)
                except attachments.AttachmentError:
                    out[att_id] = {"name": "(missing)", "state": "failed"}
                    continue
                out[att_id] = {k: r.get(k) for k in ("name", "kind", "page_count", "state",
                                                     "unreadable", "sha256")}
        return out

    # Returns a checkout as a person names it: its GitHub repository (or directory name) and
    # branch, asked of git once per path and cached; empty fields for no path.
    def repo_label(self, path: str) -> dict:
        from harness.github.remote import GITHUB_WEB, repo_of
        from harness.runtime import host_git

        if not path:
            return {"name": "", "branch": "", "github": None}
        key = ("repo", path)
        with self._lock:
            if key in self._summaries:
                return self._summaries[key]
        out = {"name": Path(path).name, "branch": "", "github": None}
        try:
            if Path(path).is_dir():
                out["github"] = repo_of(Path(path), base=self.github_git or GITHUB_WEB)
                r = host_git.run(Path(path), "symbolic-ref", "--short", "HEAD", timeout=30)
                out["branch"] = r.stdout.strip() if r.returncode == 0 else ""
                out["name"] = out["github"] or out["name"]
        except Exception:  # noqa: BLE001 - a label, not a dependency
            out["branch"] = ""
        with self._lock:
            self._summaries[key] = out
        return out

    # ---- Attachments ------------------------------------------------------

    # Reads a JSON upload ({"name", "data"} with data in base64) of length bytes from the
    # request stream and starts it as an attachment (attachments.start, which stores it
    # under the tickets root). The size is checked from Content-Length before anything is read.
    # Returns: (202, the record); (400, ...) when empty or unreadable; (413, ...) over the
    #   size limit; (415, ...) when the attachment module refuses it.
    def upload_attachment(self, length: int, stream) -> tuple[int, dict]:
        import base64
        import binascii

        from harness.decide import attachments

        limits = self.config.attachments.limits()
        if length <= 0:
            return 400, {"error": "The file is empty.", "kind": "attachment"}
        if length > limits.max_bytes * 4 // 3 + 4096:
            return 413, {"error": "The file is too large to attach: "
                                  + attachments.supported_sentence(limits), "kind": "attachment"}
        try:
            body = json.loads(stream.read(length))
            name = str(body.get("name") or "")
            data = base64.b64decode(str(body.get("data") or ""), validate=True)
        except (ValueError, binascii.Error, AttributeError):
            return 400, {"error": "The upload could not be read.", "kind": "attachment"}
        try:
            rec = attachments.start(self.tickets_root, name, data, limits)
        except attachments.AttachmentError as exc:
            return 415, {"error": str(exc), "kind": "attachment"}
        return 202, rec

    # Returns (200, an attachment's record with its pages), or (404, error) when unknown.
    def attachment_view(self, att_id: str) -> tuple[int, dict]:
        from harness.decide import attachments

        try:
            rec = attachments.load(self.tickets_root, att_id)
        except attachments.AttachmentError as exc:
            return 404, {"error": str(exc)}
        return 200, {**rec, "pages": attachments.pages(self.tickets_root, att_id)}

    # Discards an attachment (attachments.discard).
    # Returns: (200, {"removed"}), or (409, error) when it cannot be discarded.
    def remove_attachment(self, att_id: str) -> tuple[int, dict]:
        from harness.decide import attachments

        try:
            attachments.discard(self.tickets_root, att_id)
        except attachments.AttachmentError as exc:
            return 409, {"error": str(exc), "kind": "attachment"}
        return 200, {"removed": att_id}

    # Checks that the named attachments may be sent with a message
    # (attachments.check_sendable, with the partial reads the person acknowledged); designer
    # is the Designer chain for a Designer conversation (it has no tools, and sees pictures
    # only on a model that reads images), None for the Task Planner's.
    # Returns: (records, None), or (None, (422, the refusal; the message and files are kept)).
    def _sendable(self, ids, acknowledged, designer: list | None = None):
        from harness.agents import spec as spec_mod
        from harness.decide import attachments

        if not ids:
            return [], None
        try:
            return attachments.check_sendable(
                self.tickets_root, list(ids), list(acknowledged),
                self.config.attachments.limits(),
                reader="planner" if designer is None else "designer",
                sees_images=designer is None or any(spec_mod.sees_images(e)
                                                     for e in designer)), None
        except attachments.AttachmentError as exc:
            return None, (422, {"error": str(exc), "kind": "attachment",
                                **({"anchor": exc.anchor} if getattr(exc, "anchor", "") else {}),
                                "recovery": "Your message and files are kept; nothing was sent."})

    # Binds the checked attachments to the session's latest turn (attachments.bind).
    def _bind(self, recs, session) -> None:
        from harness.decide import attachments

        if recs:
            attachments.bind(self.tickets_root, recs, session.session_id, session.turns[-1].ts)

    # ---- Task Planner and team resolution (harness.workflow.resolve) -------

    # Describes the Task Planner's conversation as its saved agent profile sets it, and the
    # allowance a new conversation may spend, shown before the first turn (which authorises
    # that spending). Nothing is chosen for the person.
    # Returns: {"configured", "profile", "anchor", "chain" (the saved primary and backups,
    #   each with availability now, one reason, billing "plan" or "api", and "eligible" under
    #   the conversation's allowance), "selected" (the first that can run now, or None),
    #   "status" (availability.agent_status), "paid_backups" (per-token models behind a
    #   selected plan that could take a turn over, said before the first message),
    #   "connections" (per connection, whether a model that can do the work is available),
    #   "why" (what would let the person start), "allowance_usd"}.
    def planner_options(self) -> dict:
        from harness.catalog import pinned

        # One catalogue read for the whole answer (harness.catalog.pinned): it is polled
        # while the start page is open, and each availability check would read the
        # profile files and the custom-agent store again.
        with pinned():
            # Called through the class: the method is also used on a stand-in state.
            return UIState._planner_options(self)

    # planner_options() under the catalogue pin.
    def _planner_options(self) -> dict:
        from harness import providers
        from harness.agents import spec as spec_mod
        from harness.providers import accounts, availability
        from harness.runtime import agent_profiles as ap
        from harness.workflow import resolve

        rts = accounts.routes()
        cfg = ap.get("spec")
        needs = ap.BY_ID["spec"].needs
        chain = []
        for i, e in enumerate(cfg.chain() if cfg else []):
            a = availability.of(e, needs, profile="spec", rts=rts)
            adapter = providers.adapter(e["route"])
            chain.append({**e, "slot": "primary" if i == 0 else f"backup {i}",
                          "name": resolve.model_name(e["model"]),
                          "route_name": adapter.name if adapter else e["route"],
                          "route_kind": adapter.route if adapter else "",
                          "billing": ("plan" if adapter is not None
                                      and adapter.route == providers.SUBSCRIPTION else "api"),
                          "available": a["available"], "usable": a["available"],
                          "state": a["state"], "kind": a["kind"], "reason": a["reason"],
                          "why": a["reason"],
                          # A usage limit that stands, or the one attempt a person
                          # allowed (``accounts.limit_state``): what the composer offers.
                          **({"limit": a["limit"]} if a.get("limit") else {})})
        # The one routing decision (``availability.agent_status``). Before a
        # conversation exists no paid backup is allowed yet: one counts pending
        # the person's own "Allow" for that conversation (``spec.paid_approval``),
        # which its turns' moves along the chain check; the limit shown is not it.
        status = availability.agent_status(
            "spec", cfg.chain() if cfg else [],
            availability.Context("planner", None),
            rts=rts, rows=[{k: c[k] for k in ("available", "state", "kind", "reason")}
                           | ({"limit": c["limit"]} if c.get("limit") else {}) for c in chain])
        # ``available`` stays the connection's and the model's answer (the
        # conversation's chain keeps such an entry, and its turns say why they
        # pass it over); ``eligible`` adds the conversation's allowance.
        for c, e in zip(chain, status["entries"], strict=True):
            c.update(eligible=e["available"], eligible_reason=e["reason"] if not e["available"] else "")
        selected = chain[status["index"]] if status["available"] else None
        paid = ([c for c in chain[chain.index(selected) + 1:]
                 if c["billing"] == "api" and c["available"]]
                if selected is not None and selected["billing"] == "plan" else [])
        seen: dict[str, dict] = {}
        for o in availability.options("spec", rts=rts):
            row = seen.setdefault(o["route"], {
                "route": o["route"], "name": o["route_name"], "kind": o["route_kind"],
                "available": False, "reason": ""})
            if o["available"]:
                row["available"], row["reason"] = True, ""
            elif not row["available"] and not row["reason"] and not o["incompatible"]:
                row["reason"] = o["reason"]
        connections = list(seen.values())
        ready = [c["name"] for c in connections if c["available"]]
        why = ("" if selected else
               "The Task Planner has no model yet. "
               + (f"{resolve._join(ready, 'and')} can run it. Choose one in Agent profiles."
                  if ready else
                  "Nothing that can run it is connected yet: connect a plan or add an API key "
                  "in Model providers, then choose its model in Agent profiles.")
               if not chain
               # Every model of the chain must see images (the planner is shown attached
               # pictures itself): a chain with none says so, not each model's reason.
               else spec_mod.NO_VISION if not any(spec_mod.sees_images(c) for c in chain)
               else f"The Task Planner cannot run now: {chain[0]['reason']}")
        return {"configured": cfg is not None, "profile": "spec", "anchor": "#agent-profiles/spec",
                "chain": chain, "selected": selected,
                "status": {k: v for k, v in status.items() if k != "entries"},
                "paid_backups": [{"model": c["model"], "name": c["name"],
                                  "route": c["route"], "route_name": c["route_name"]}
                                 for c in paid],
                "connections": connections,
                "why": why, "allowance_usd": self.allowance_for(self.config.mode)}

    # Returns why the next turn of a conversation whose chain includes a plan cannot start,
    # as harness.agents.spec.stop_view says it (a connection signed out or disconnected, a
    # plan at its recorded limit with the reset time, a paid model with no allowance), or
    # None. Judged from local records with the checks a move along the chain makes; a chain
    # with no plan is never judged here.
    def planner_blocker(self, session) -> dict | None:
        from harness import providers
        from harness.agents import spec as spec_mod

        chain = spec_mod.planner_chain(session)
        if not any((a := providers.adapter(e["route"])) is not None
                   and a.route == providers.SUBSCRIPTION for e in chain):
            return None
        tried: list[dict] = []
        if spec_mod.next_entry(chain, 0, tried, spec_mod.planner_gate(session, self.config)) \
                is not None:
            return None
        return spec_mod.stop_view(tried)

    # Builds the conversation's planner record from the saved Task Planner profile: model,
    # route, billing, the paid backups shown before sending, the chain of entries that can
    # run now (those that cannot are named in "unavailable_at_open"), the allowance and the
    # time of authorisation. choice (a model a page sent) is not read: the model is the
    # person's saved one.
    # Returns: (planner, "") or (None, why none can run).
    def _planner_for(self, choice: dict | None) -> tuple[dict | None, str]:
        import time as _time

        opts = self.planner_options()
        sel = opts["selected"]
        if sel is None:
            return None, opts["why"]
        usable = [c for c in opts["chain"] if c["available"]]
        return {"model": sel["model"], "name": sel["name"], "route": sel["route"],
                "route_name": sel["route_name"], "route_kind": sel["route_kind"],
                "billing": sel["billing"], "profile": "spec",
                # What the person was shown before the first message and sent
                # it knowing: the models behind the first that bill per token
                # (a plan's limit never moves a turn to a paid one otherwise).
                "paid_backups": [{"route": c["route"], "model": c["model"]}
                                 for c in opts["paid_backups"]],
                "chain": [{"route": c["route"], "model": c["model"]} for c in usable],
                "unavailable_at_open": [{"route": c["route"], "model": c["model"],
                                         "reason": c["reason"]}
                                        for c in opts["chain"] if not c["available"]],
                "allowance_usd": opts["allowance_usd"], "authorized_at": _time.time()}, ""

    # Builds a version 4 team for the setup page from the person's saved agent profiles and
    # nothing else (harness.workflow.v4.build_parameters): the stack (the page's, else the
    # Task Planner's proposal for conversation sid made valid, else the default), builders,
    # variants, delegation limits, continuation, allowance amount (never its
    # approval: allowance_approved stays false; approval is the person's at Start), the
    # default search connection and the search policy. No model is ever chosen,
    # recommended or filled in here.
    # A workflow of the person's own (custom_workflow, a "cw-" id; else the one the Task
    # Planner proposed, when the page names no stack) is built by
    # custom_workflows.to_parameters exactly as saved: never repaired, reordered or given
    # leads here.
    # Returns: {"ok": True, "parameters", "team" (v4.team_payload), "stack", "stack_view",
    #   "stack_team", "bounds", "specialist_defaults", "recommendation",
    #   "images", "vision_recovery", "slots", "routes", "custom_workflow" ({id, version,
    #   name} or None)}; {"ok": False, "stack", "stack_view", "error"} for a stack that does
    #   not compile or a workflow of the person's that cannot be used.
    def setup(self, sid: str = "", builders: int | None = None,
              variants: dict | None = None,
              continuation: str = "", stack: list | None = None,
              custom_workflow: str = "", option: int | None = None) -> dict:
        from harness.decide import image_inspection, spec_session
        from harness.workflow import agents, resolve, v4

        rec: dict = {}
        images = False
        ticket_path = ""
        if sid:
            try:
                session = spec_session.load(self.tickets_root, sid)
                rec = session.recommendation or {}
                ticket_path = session.ticket_path or ""
                images = image_inspection.task_has_images(self.tickets_root, session)
            except spec_session.SessionError:
                rec = {}
        from harness.workflow import stack as stack_mod

        offered = rec.get("options") if isinstance(rec.get("options"), list) else []
        chosen = option if isinstance(option, int) and 0 <= option < len(offered) else next(
            (i for i, row in enumerate(offered) if isinstance(row, dict) and row.get("recommended")), 0)
        if offered and isinstance(offered[chosen], dict) and isinstance(offered[chosen].get("plan"), dict):
            rec = offered[chosen]["plan"]

        # The workflows of this team, in order (harness.workflow.stack): what
        # the page asked for, else the Task Planner's proposal, else the
        # default stack.
        hierarchy = rec.get("hierarchy") or {}
        chosen_variants = dict(variants if variants is not None else rec.get("variants") or {})
        mine = None
        wid = custom_workflow or ((rec.get("custom_workflow") or {}).get("id", "")
                                  if stack is None else "")
        if wid:
            from harness.workflow import custom_workflows

            mine = custom_workflows.get(str(wid))
            if mine is None or not mine.enabled:
                return {"ok": False, "stack": list(stack or []),
                        "stack_view": stack_mod.view(list(stack or [])),
                        "error": "your workflow " + str(wid) + " is missing or turned off"}
            stack, chosen_variants = [getattr(s, "workflow", "") for s in mine.stages], {}
        # A workflow made agent by agent the Task Planner proposed (Haskap's own, or its own
        # step list; harness.agents.spec.composed_of): validated whole by the custom workflow
        # validator against this computer, then built exactly as a saved one of the same
        # steps would be (custom_workflows.to_parameters). Never repaired here.
        # The page sends the stack it shows (Plan details, Adjust plan): one that holds the
        # proposal's steps is that proposal still.
        from harness.workflow import composed as composed_mod

        asked_stack = [str(x) for x in stack] if stack is not None else None
        comp = rec.get("composed") if mine is None and not custom_workflow \
            and (stack is None or composed_mod.COMPONENT in asked_stack) \
            and isinstance(rec.get("composed"), dict) else None
        # The parameters of a workflow of agent steps, built before its stack compiles (the
        # steps are part of what compiles).
        pre: dict | None = None
        cfg = self._workflow_config("")
        if comp is not None:
            pre, why = self._composed_parameters(comp, cfg)
            if pre is None:
                return {"ok": False, "stack": [], "stack_view": stack_mod.view([]),
                        "error": why, "composed": {k: comp.get(k) for k in ("id", "name")}}
            if asked_stack is not None and sorted(asked_stack) != sorted(pre["stack"]):
                # Its steps run with the workflows the plan proposed them with.
                return {"ok": False, "stack": asked_stack,
                        "stack_view": stack_mod.view(asked_stack, pre.get("steps"),
                                                     composed_mod.name_of(pre)),
                        "error": (f"{composed_mod.name_of(pre)} runs with "
                                  + ", ".join(stack_mod.names(pre).get(x, x)
                                              for x in pre["stack"])
                                  + " as planned. To change that, use Adjust plan."),
                        "composed": {k: comp.get(k) for k in ("id", "name")}}
            stack = list(pre["stack"])
        elif mine is not None and any(getattr(s, "type", "") == "agent" for s in mine.stages):
            from harness.workflow import custom_workflows

            try:
                pre = custom_workflows.to_parameters(mine, cfg)
            except custom_workflows.CustomWorkflowError as exc:
                return {"ok": False, "stack": [], "stack_view": stack_mod.view([]),
                        "error": str(exc)}
            stack = list(pre["stack"])
        if mine is None and stack is None and isinstance(rec.get("stack"), list):
            # A proposal is made valid here (an id it names that is not a
            # workflow is left out, said in a note); a saved run never is.
            stack, proposed = stack_mod.new_stack_of(
                [str(x) for x in rec["stack"]], builders=builders or rec.get("builders") or 1)
        else:
            proposed = []
        stack = list(stack) if stack else list(stack_mod.DEFAULT)
        from harness.workflow import blueprints as bp_mod

        # A lead asked for (the page's or the Task Planner's) is the delegated
        # blueprint of that work: the stack and the hierarchy never disagree.
        if mine is None and pre is None:
            if asked_stack is not None and variants is None:
                # The page's stack says each workflow's Use helpers option: a lead the
                # proposal had is dropped where the page's stack names the plain workflow
                # (a lead the page asks for itself stands).
                chosen_variants = {k: v for k, v in chosen_variants.items()
                                   if not any(base == k and plain in stack
                                              for plain, (base, _l, _d) in
                                              bp_mod.LEAD_SWAP.items())}
            stack = bp_mod.with_leads(stack, chosen_variants)
        compiled = stack_mod.compile_stack(stack, (pre or {}).get("steps"))
        t = compiled.team
        n = builders or rec.get("builders") or (t.builders.get("default", 1) if t else 1)
        if t:
            n = min(max(int(n), t.builders.get("min", 1)), t.builders.get("max", 1))
        stack_view = stack_mod.view(stack, (pre or {}).get("steps"),
                                    composed_mod.name_of(pre) if pre is not None else "", builders=n)
        if proposed:
            stack_view["notes"] = [n[:1].upper() + n[1:] + "." for n in proposed] \
                + stack_view["notes"]
        if not compiled.ok:
            # Said beside each component; the team is the last stack that compiled.
            return {"ok": False, "stack": stack, "stack_view": stack_view,
                    "error": "; ".join(x.message for x in compiled.issues)}
        deleg = dict(hierarchy.get("limits") or {})
        deleg["enabled"] = bool(rec.get("delegation", True)) or bool(chosen_variants) \
            or bool(t.variants)
        if pre is not None:
            params = pre
        elif mine is not None:
            from harness.workflow import custom_workflows

            try:
                params = custom_workflows.to_parameters(mine, cfg)
            except custom_workflows.CustomWorkflowError as exc:
                return {"ok": False, "stack": stack, "stack_view": stack_view,
                        "error": str(exc)}
            n = int(params.get("builders") or n)
        else:
            params = v4.build_parameters(cfg, compiled.components, builders=int(n),
                                         variants=chosen_variants, delegation=deleg,
                                         children={ld["role"]: ld["children"]
                                                   for ld in hierarchy.get("leads") or []})
        if mine is None and rec.get("rounds") and "max_rounds" in params:
            params["max_rounds"] = int(rec["rounds"])
        if rec.get("allowance_usd"):
            params["run_usd"] = float(rec["allowance_usd"])
        if isinstance(rec.get("requirements"), dict):
            # What the task asks of models (the Task Planner's), kept with the run's
            # definition so its results are classed (harness.providers.model_evidence).
            params["requirements"] = dict(rec["requirements"])
        cont = continuation or rec.get("continuation") or ""
        # What happens when every route is used up: the task's choice, else pause.
        params["on_chain_exhausted"] = "save_and_resume" if cont == "wait" else "pause"
        # Web search (harness.research.routes): each searching agent's own
        # subscription search; the default search connection the person saved
        # on Agent profiles (a subscription's, only while it can be selected)
        # serves only agents whose own connection cannot search
        # (``search_default``; never an extra helper turn for one that can).
        # A connection chosen on this page for the run (``search_connection``)
        # wins. Paid Kimi Platform search is never a default. Reading this
        # starts no search.
        from harness.runtime import search_default

        if "search_default" not in params:
            chosen_connection = search_default.for_new_run()
            if chosen_connection:
                params["search_default"] = chosen_connection
        # The Task Planner said the task needs external discovery or current
        # information (SetupOut.search_required): Start waits for a search route.
        if rec.get("search_required"):
            params["search_required"] = True
        # Who may search (harness.research.search_policy): the settings now,
        # the Task Planner's decision for Auto agents (else the task's text,
        # read by the rules) and the search limit of Settings → Web search.
        from harness.research import search_policy
        from harness.runtime import search_settings

        web_settings = search_settings.current()
        params.setdefault("search_limit", web_settings.limit_per_run)
        params = search_policy.attach(params, settings=web_settings, planner=rec,
                                      task_text=_ticket_text(self.tickets_root, ticket_path))
        params = agents.derive(params)
        if offered:
            params["plan_options"] = [{k: v for k, v in row.items() if k != "plan"}
                                      for row in offered if isinstance(row, dict)]
            params["chosen_plan_option"] = chosen
        team = v4.team_payload(params, cfg, self.config_path, tickets_root=self.tickets_root,
                               ticket_path=ticket_path)
        # No cost forecast: a run's API spending is bounded by the limit the
        # person sets, and shown as recorded (``harness.record.budget``).
        from harness.providers import accounts
        from harness.workflow import definition as wf

        rts = accounts.routes()
        slots = resolve.team_slots(t, int(n))
        vision = next((m["recovery"] for m in team["missing"] if m.get("recovery")), None)
        from harness.ui import plan_view
        from harness.ui import team as team_mod

        return {"ok": True, "parameters": params, "team": team,
                "stack": compiled.components, "stack_view": stack_view,
                "stack_team": team_mod.workflow_entry(t, cfg, wf.bounds(cfg)),
                "bounds": wf.bounds(cfg),
                "specialist_defaults": {"viewports": wf.DEFAULT_VIEWPORTS},
                "recommendation": rec,
                # A team with pictures attached, or a role that works from
                # images, needs a model that reads them; a role no connection
                # can serve gets one structured explanation of what would.
                "images": images, "vision_recovery": vision,
                "slots": [{"id": sl.id, "role": sl.role, "label": sl.label, "pool": sl.pool,
                           "needs": sorted(sl.needs)} for sl in slots],
                "routes": [r.view() for r in rts.values()],
                "custom_workflow": ({"id": mine.id, "version": mine.version, "name": mine.name}
                                    if mine is not None else None),
                # A workflow made agent by agent the Task Planner proposed: {id ("" for its
                # own steps), name (Haskap's own as its parameters name it)}.
                "composed": ({"id": str(comp.get("id") or ""),
                              "name": plan_view.workflow_words(params) if comp.get("id")
                              else str(comp.get("name") or "")}
                             if comp is not None else None)}

    # Opens a conversation about objective on the current target: the person's message is
    # saved (spec_session.save, under the tickets root), its attachments bound, and the Task
    # Planner's first turn started in the background (_start_turn), all under _conv_lock.
    # planner is not read (see _planner_for). A resent request_id returns the conversation
    # it opened. project_id: the project it was started in ("New conversation here"), set as
    # the person's own choice before the first turn starts, so that turn uses that project's
    # context; an unknown project leaves it Ungrouped. workflow: one of the person's own
    # workflows ("cw-...", Use in a new task on the Workflows page), chosen for the task
    # before the first turn (spec_session.choose_workflow): the Task Planner plans for it.
    # Returns: (202, the conversation view); (200, ... "duplicate") for a resent request;
    #   400 for an empty objective or unknown mode; 409 with no target, no Task Planner
    #   model, or a workflow that is missing or turned off; 422 for attachments that cannot
    #   be sent.
    def open_conversation(self, objective: str, mode: str,
                          request_id: str, attachments: tuple = (),
                          acknowledged: tuple = (), planner: dict | None = None,
                          project_id: str = "", workflow: str = "",
                          designer: dict | None = None) -> tuple[int, dict]:
        from harness.decide import spec_session

        if designer is not None:
            return self._open_designer(objective, request_id, designer, attachments,
                                       acknowledged)
        if not objective:
            return 400, {"error": "Describe what you want changed first.", "kind": "input"}
        if not self.target_chosen():
            return 409, {"error": "Choose a repository first.",
                         "recovery": "Nothing is targeted until you pick one: connect "
                                     "GitHub and choose a repository, or use a local "
                                     "checkout.", "kind": "no_target"}
        try:
            mode = self.conversation_mode(mode)
        except ValueError as exc:
            return 400, {"error": str(exc), "kind": "input"}
        with self._conv_lock:
            found = spec_session.find_by_request(self.tickets_root, request_id)
            if found is not None:
                return 200, {**self.session_view(found), "duplicate": True}
            recs, refused = self._sendable(attachments, acknowledged)
            if refused:
                return refused
            chosen, why = self._planner_for(planner)
            if chosen is None:
                return 409, {"error": why, "kind": "no_planner",
                             "anchor": "#agent-profiles/spec",
                             "recovery": "Choose the Task Planner's model in Agent profiles "
                                         "(connect a provider first if none is), then send again."}
            chosen_workflow = None
            if workflow:
                from harness.workflow import custom_workflows

                chosen_workflow = custom_workflows.get(workflow)
                if chosen_workflow is None or not chosen_workflow.enabled:
                    return 409, {"error": "That workflow cannot be used: it was deleted or "
                                          "turned off.", "kind": "workflow",
                                 "recovery": "Remove it above the message, or choose another "
                                             "on the Workflows page, then send again."}
            session = spec_session.Session(
                session_id=spec_session.new_session_id(), objective=objective,
                repo_path=str(self.target_path().resolve()), mode=mode,
                request_id=request_id, test_command=self.target_test_command(),
                planner=chosen)
            if chosen_workflow is not None:
                spec_session.choose_workflow(session, chosen_workflow.id, chosen_workflow.name)
            spec_session.append(session, "human", objective, request_id=request_id,
                                attachments=tuple(r["id"] for r in recs))
            spec_session.begin_operation(session, op_id=_op_id(), request_id=request_id,
                                         kind="first")
            spec_session.save(session, self.tickets_root)
            self._bind(recs, session)
            if project_id:
                from harness.decide import conversations

                try:
                    conversations.set_project(self.tickets_root, session.session_id, project_id)
                except (conversations.ConversationError, OSError):
                    pass
            self._start_turn(session.session_id)
            return 202, self.session_view(session)

    # Opens a conversation with Designer (harness.workflow.designer) with the person's first
    # message: to create a workflow, or (designer {"workflow": id}) to change a saved one.
    # Its chain is Designer's subscription entries that may run now (designer.chain_for: no
    # paid entry, no allowance); no repository is needed. The turn starts in the background.
    # Returns: (202, view); 200 with "duplicate" for a resent request; 400 for an empty
    #   message; 404 for a workflow that does not exist; 409 "no_model" when Designer has no
    #   model it can use; 422 for attachments that cannot be sent.
    def _open_designer(self, objective: str, request_id: str, designer: dict,
                       attachments: tuple = (), acknowledged: tuple = ()) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.workflow import designer as designer_mod

        if not objective:
            return 400, {"error": "Say what the workflow should do first.", "kind": "input"}
        wid = str(designer.get("workflow") or "")
        with self._conv_lock:
            found = spec_session.find_by_request(self.tickets_root, request_id)
            if found is not None:
                return 200, {**self.session_view(found), "duplicate": True}
            try:
                start = designer_mod.start_record(wid)
            except KeyError:
                return 404, {"error": "That workflow no longer exists.", "kind": "workflow"}
            chosen, tried = designer_mod.chain_for()
            if chosen is None:
                return 409, {"error": designer_mod.no_model_message(tried), "kind": "no_model",
                             "anchor": "#agent-profiles/designer",
                             "recovery": "Choose a subscription model for Designer in Agent "
                                         "profiles (connect a plan first if none is), then "
                                         "send again."}
            recs, refused = self._sendable(attachments, acknowledged,
                                           designer=list(chosen.get("chain") or []))
            if refused:
                return refused
            # A workflow draft is repository-independent: whatever repository is
            # selected now is not attached to it, and none is needed to create,
            # edit or revisit one. The session's head carries no repo_path, so
            # grouping keeps it in the Workflow drafts folder rather than the
            # selected repository's project; a repository is chosen only when a
            # run of the approved workflow actually needs one.
            session = spec_session.Session(
                session_id=spec_session.new_session_id(), objective=objective,
                repo_path="",
                mode=self.conversation_mode(""), request_id=request_id, planner=chosen,
                designer=start)
            spec_session.append(session, "human", objective, request_id=request_id,
                                attachments=tuple(r["id"] for r in recs))
            spec_session.begin_operation(session, op_id=_op_id(), request_id=request_id,
                                         kind="first")
            spec_session.save(session, self.tickets_root)
            self._bind(recs, session)
            self._start_turn(session.session_id)
            return 202, self.session_view(session)

    # Answers POST /api/session/<sid>/designer {"action": "approve", "proposal": n,
    # "sha256"}: saves the proposal the page showed (designer.approve: exactly that record,
    # checked again), under _conv_lock.
    # Returns: (200, {"ok", "workflow", "session"}); 404 for an unknown or non-Designer
    #   conversation; 409 while a turn runs or for a proposal that is not the latest shown;
    #   422 when Haskap's check refuses it now; 400 for another action.
    def designer_action(self, sid: str, body: dict) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.workflow import designer as designer_mod

        if body.get("action") != "approve":
            return 400, {"error": "unknown action", "kind": "input"}
        try:
            n = int(body.get("proposal"))
        except (TypeError, ValueError):
            return 400, {"error": "name the proposal", "kind": "input"}
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            if not session.designer:
                return 404, {"error": "This is not a conversation with Designer."}
            if self.session_view(session)["in_flight"]:
                return 409, {"error": "Designer is still answering. Approve after it has "
                                      "answered.", "kind": "busy"}
            cfg = self._workflow_config()
            code, out = designer_mod.approve(session, n, str(body.get("sha256") or ""),
                                             config=cfg, config_path=self.config_path)
            if code == 200 and not out.get("duplicate"):
                spec_session.save(session, self.tickets_root)
            return code, {**out, "session": self.session_view(session)}

    # Saves the person's next message in conversation sid, binds its attachments and starts
    # the agent's turn in the background, under _conv_lock. A resent request_id returns the
    # conversation as it is; a conversation with no recorded mode gets the UI's mode.
    # Returns: (202, view); 400 for an empty message; 404 for an unknown session; 409 when
    #   the conversation has finished or a turn is still running; 422 for attachments that
    #   cannot be sent. An answer in a clarification conversation goes to
    #   clarification_answer (no turn runs there).
    def answer(self, sid: str, text: str, request_id: str, attachments: tuple = (),
               acknowledged: tuple = ()) -> tuple[int, dict]:
        from harness.decide import spec_session

        try:
            if spec_session.load(self.tickets_root, sid).clarification:
                return self.clarification_answer(sid, text, request_id, attachments)
        except spec_session.SessionError as exc:
            return 404, {"error": str(exc)}
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            if spec_session.turn_for_request(session, request_id) is not None:
                return 200, {**self.session_view(session), "duplicate": True}
            if not session.open:
                return 409, {"error": "This conversation has finished, so a message here "
                                      "would not be read.",
                             "recovery": "Start a new conversation with it.",
                             "kind": "finished", "session": self.session_view(session)}
            if not text:
                return 400, {"error": "The message is empty.", "kind": "input"}
            view = self.session_view(session)
            if view["in_flight"]:
                return 409, {"error": "Haskap is still working on the last message.",
                             "recovery": "Your text is kept in the box; send it when the "
                                         "agent has answered.", "kind": "busy",
                             "session": view}
            if not session.mode:
                # A conversation with no recorded mode runs in the UI's mode,
                # which is recorded on it with this message.
                session.mode = self.conversation_mode("")
            from harness.agents import spec as spec_mod

            recs, refused = self._sendable(
                attachments, acknowledged,
                designer=spec_mod.planner_chain(session) if session.designer else None)
            if refused:
                return refused[0], {**refused[1], "session": view}
            spec_session.append(session, "human", text, request_id=request_id,
                                attachments=tuple(r["id"] for r in recs))
            spec_session.begin_operation(session, op_id=_op_id(), request_id=request_id,
                                         kind="reply")
            spec_session.save(session, self.tickets_root)
            self._bind(recs, session)
            self._start_turn(sid)
            return 202, self.session_view(session)

    # Handles "Change task": the person corrects the task the Task Planner proposed. The same
    # conversation opens again with everything kept; the proposed task becomes a kept,
    # linked version (its sha256 and text recorded); the correction is the next message and
    # the planner's next turn revises the task. An approval to spend is of one version of the
    # task and never starts another (start_run) unless it carries over to the revised plan
    #   (harness.ui.plan_view.carry_over). Adjust plan is this same change: plan is the plan as
    #   the person has it now (plan_view.clean_plan keeps only its known fields), kept as the
    #   conversation's plan_state and said to the planner as its CURRENT PLAN.
    # Returns: (202, view); 400 for an empty correction; 404 unknown session; 409 with no
    #   proposed task, a turn in flight, a live run of this task started here, or an
    #   unreadable task file; 422 for attachments that cannot be sent.
    def change_task(self, sid: str, text: str, request_id: str, attachments: tuple = (),
                    acknowledged: tuple = (), plan: dict | None = None) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.decide.requirement_changes import ticket_sha256
        from harness.ui import plan_view

        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            if spec_session.turn_for_request(session, request_id) is not None:
                return 200, {**self.session_view(session), "duplicate": True}
            view = self.session_view(session)
            if session.status != "ready" or not session.ticket_path:
                return 409, {"error": "There is no proposed task to change in this conversation.",
                             "recovery": "Answer the Task Planner in the conversation instead.",
                             "kind": "not_ready", "session": view}
            if not text:
                return 400, {"error": "Say what should change in the task.", "kind": "input"}
            if view["in_flight"]:
                return 409, {"error": "Haskap is still working on the last message.",
                             "kind": "busy", "session": view}
            live = [r for r, child in list(self.started.items())
                    if child.process.poll() is None and self._run_session(r) == sid]
            if live:
                return 409, {"error": "A run of this task is working, so the task cannot change "
                                      "under it.",
                             "recovery": "Stop the run first, or start a new conversation.",
                             "kind": "run_active", "session": view}
            recs, refused = self._sendable(attachments, acknowledged)
            if refused:
                return refused[0], {**refused[1], "session": view}
            try:
                raw = Path(session.ticket_path).read_bytes()
            except OSError as exc:
                return 409, {"error": f"The proposed task could not be read: {exc}",
                             "kind": "unreadable", "session": view}
            if not session.mode:
                session.mode = self.conversation_mode("")
            spec_session.reopen_for_change(session, sha256=ticket_sha256(raw),
                                           ticket_text=raw.decode("utf-8", "replace"),
                                           request_id=request_id,
                                           plan=plan_view.clean_plan(plan, text))
            spec_session.append(session, "human", text, request_id=request_id,
                                attachments=tuple(r["id"] for r in recs))
            spec_session.begin_operation(session, op_id=_op_id(), request_id=request_id,
                                         kind="reply")
            spec_session.save(session, self.tickets_root)
            self._bind(recs, session)
            self._start_turn(sid)
            return 202, self.session_view(session)

    # Returns whether conversation conv's spending approval given on version from_sha (the one
    # before its latest change) covers the current version to_sha for this workflow
    # (harness.ui.plan_view.carry_over); when it does, records approval_carried on the
    # conversation (saved under _conv_lock).
    def _carried_approval(self, conv, from_sha: str, to_sha: str, workflow: dict,
                          request_limit) -> bool:
        from harness.decide import spec_session
        from harness.ui import plan_view

        lim = request_limit if isinstance(request_limit, int) and request_limit > 0 else None
        carry = plan_view.carry_over(conv, workflow, request_limit=lim)
        if not (from_sha and carry["spending"] and carry["from_sha256"] == from_sha):
            return False
        with self._conv_lock:
            try:
                fresh = spec_session.load(self.tickets_root, conv.session_id)
            except spec_session.SessionError:
                return False
            fresh.approval_carried = plan_view.carried_record(from_sha, to_sha, workflow, lim)
            spec_session.save(fresh, self.tickets_root)
        return True

    # Returns the conversation a run belongs to (its spec_session_linked record within the
    # first 50 audit lines), or "".
    def _run_session(self, run_id: str) -> str:
        try:
            for line in (self.runs_root / run_id / "audit.jsonl").read_text(
                    encoding="utf-8", errors="replace").splitlines()[:50]:
                rec = json.loads(line)
                if rec.get("event") == "spec_session_linked":
                    return str(rec.get("session_id") or "")
        except (OSError, ValueError):
            pass
        return ""

    # Returns the ticket the Task Planner last offered and the harness then refused, read
    # back from the conversation's run spans: (run id, its structured answer). None unless
    # the conversation is awaiting the person and nothing human was said since the refusal,
    # so a conversation that moved on is never taken back to it.
    def saved_ticket(self, session) -> tuple[str, dict] | None:
        from harness.decide.spec_session import VALIDATION_FEEDBACK

        after_human = []
        for t in session.turns:
            after_human = [] if t.who == "human" else after_human + [t]
        if session.status != "awaiting_human" or not any(
                t.who == "system" and t.text.startswith(VALIDATION_FEEDBACK) for t in after_human):
            return None
        for run_id in reversed(session.run_ids or []):
            path = self.runs_root / run_id / "spans.jsonl"
            if not path.exists():
                continue
            offered = None
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    sp = json.loads(line)
                    out = json.loads(sp.get("response") or "null") if sp.get("role") == "spec" else None
                except (ValueError, TypeError):
                    continue
                if isinstance(out, dict) and out.get("ready") and out.get("ticket"):
                    offered = out
            if offered is not None:
                return run_id, offered
        return None

    # Says how a conversation's task will be verified: the effective test command (the
    # conversation's override, else the one detected in the repository), where it came
    # from, what it covers, and whether it can run here ("unsupported", "missing_runtime",
    # "no_tests_yet" or "ready"). Nothing from the repository is run except the runner probe
    # of "harness check-target", which runs inside the sandbox (_probe_runner).
    def verification(self, session) -> dict:
        import shlex

        from harness.decide.environment import detect_test_command, facts

        repo = Path(session.repo_path or self.config.repo_path)
        found = detect_test_command(repo, self.config.test_command)
        override = (session.test_command or "").strip()
        command = override or found["command"]
        source = "override" if override else found["source"]
        out = {"command": command, "source": source, "detected": found,
               "evidence": found["evidence"], "scope": "the whole repository"}
        from harness.agents import spec as spec_mod

        if session.recommendation and not spec_mod.recommendation_changes(session.recommendation):
            # A plan that changes no files (a report, research): no suite verifies it.
            return {**out, "status": "not_needed",
                    "detail": "This plan changes no files, so no tests run for it."}
        if not command:
            return {**out, "status": "unsupported",
                    "detail": "Nothing in this repository names a test runner Haskap "
                              "recognises. Set the command its tests run with."}
        import re as _re
        words = shlex.split(command)
        while words and _re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            words.pop(0)      # `PYTHONPATH=src python -m pytest`: the shell's, not the runner
        paths = [w for w in words[1:] if not w.startswith("-") and w not in ("-m", "pytest")
                 and (repo / w.split("::")[0]).exists()]
        if paths:
            out["scope"] = ", ".join(paths)
        tests = facts(repo, command)["test_files"]
        problems = self._probe_runner(repo, command) if repo.is_dir() else []
        if problems:
            return {**out, "status": "missing_runtime", "detail": problems[0].detail,
                    "fix": problems[0].fix}
        if not tests:
            return {**out, "status": "no_tests_yet",
                    "detail": "No tests exist yet. The tests the task creates must run "
                              "with this command."}
        return {**out, "status": "ready",
                "detail": f"{tests} test file{'' if tests == 1 else 's'} found. Failures are reported per "
                          "candidate after the run."}

    # Overrides how a conversation's task is verified ("" clears the override), saved on the
    # conversation, which the run reads; when the conversation is about the UI's current
    # target, the UI's test-command override follows it.
    # Returns: (200, verification()); 400 for a command that does not parse; 404 unknown session.
    def set_session_test_command(self, sid: str, command: str) -> tuple[int, dict]:
        import shlex

        from harness.decide import spec_session

        command = (command or "").strip()
        try:
            if command and not shlex.split(command):
                raise ValueError("empty")
        except ValueError:
            return 400, {"error": "That command does not parse as a shell command.",
                         "kind": "input"}
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            session.test_command = command
            spec_session.save(session, self.tickets_root)
            # The run's settings digest is taken from the UI's target: keep the
            # two in step when this conversation is about that target.
            current = self.target_path()
            if current is not None and session.repo_path and \
                    Path(session.repo_path).resolve() == current.resolve():
                with self._lock:
                    self.test_command_override = command
        return 200, self.verification(session)

    # Returns the task view's attachments and its notes without the reference blocks written
    # for the agents; {} when the task has no conversation or no attachments.
    def ticket_attachments(self, path: Path, ticket, notes: str) -> dict:
        from harness.decide import attachments, spec_session

        found = spec_session.find_for_ticket(self.tickets_root, path)
        if found is None:
            return {}
        try:
            session = spec_session.load(self.tickets_root, found.stem)
        except spec_session.SessionError:
            return {}
        files = attachments.task_view(
            self.tickets_root, session,
            "\n".join((ticket.problem, ticket.definition_of_done, notes or "")))
        if not files:
            return {}
        own = (notes or "").split(attachments.REFERENCES_START, 1)[0].strip()
        return {"attachments": files, "notes_text": own}

    # Records the person's own decision to leave an attachment page they referred to out of
    # the task, on the conversation and in its transcript.
    # Returns: (200, view); 400 when the conversation never referred to that page; 404
    #   unknown session.
    def exclude_reference(self, sid: str, file: str, page: int) -> tuple[int, dict]:
        from harness.decide import attachments, spec_session

        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            _ids, refs = attachments.session_references(self.tickets_root, session)
            if page not in refs.get(file, []):
                return 400, {"error": f"You did not refer to {file} p. {page} in this conversation.",
                             "kind": "input"}
            session.excluded_references.append({"file": file, "page": page,
                                                "ts": spec_session._now()})
            spec_session.append(session, "system",
                                f"The person chose to leave {file} p. {page} out of the task.")
            spec_session.save(session, self.tickets_root)
            return 200, self.session_view(session)

    # Checks the saved task again with the current checks, with no model call: the ticket is
    # the one the Task Planner already wrote, from its records (saved_ticket). When it passes,
    # the ticket is written (ticket_doc.write) and the conversation marked ready.
    # Returns: (200, view); 404 unknown session; 409 while busy or with no saved task; 422
    #   with the problems when it still fails.
    # Side effects: Writes the ticket file and saves the conversation.
    def recheck_ticket(self, sid: str) -> tuple[int, dict]:
        from harness.agents import spec as spec_mod
        from harness.agents.schemas import SpecOut
        from harness.decide import spec_session, ticket_doc

        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            view = self.session_view(session)
            if view["in_flight"]:
                return 409, {"error": "Haskap is working.", "kind": "busy", "session": view}
            found = self.saved_ticket(session)
            if found is None:
                return 409, {"error": "There is no saved task to check again.", "session": view}
            run_id, raw = found
            out = SpecOut.model_validate(raw)
            repo = Path(session.repo_path or self.config.repo_path)
            ticket = spec_mod._to_ticket(out, repo)
            # A task with no recorded acceptance criteria keeps its definition
            # of done as its criteria (completeness.criteria_of).
            outcome = spec_mod.validate(ticket, self.config.model_copy(update={"repo_path": repo}),
                                        change=spec_mod.is_change(out.setup),
                                        criteria="acceptance_criteria" in raw["ticket"])
            dropped = spec_mod.reference_problems(session, self.tickets_root, ticket, out.notes)
            if outcome.refusals or outcome.ticket_problems or dropped:
                return 422, {"error": "The saved task still does not pass the task check.",
                             "problems": list(outcome.ticket_problems) + dropped
                             + [r.detail for r in outcome.refusals], "session": view}
            notes = spec_mod.accepted_notes(session, self.tickets_root, ticket, out.notes)
            ticket = ticket.model_copy(update={"notes": notes})
            path = ticket_doc.write(ticket, self.tickets_root, notes=notes, source="spec")
            session.status = "ready"
            session.ticket_path = str(path)
            session.problems = []
            spec_session.append(session, "system",
                                f"The task the Task Planner wrote in {run_id} passed the task "
                                "check when checked again. No model was called.")
            spec_session.save(session, self.tickets_root)
            return 200, self.session_view(session)

    # Takes the agent's turn again after one failed: a new paid turn, so only on a request
    # that says so and never twice for one request_id.
    # Returns: (202, view); (200, ... "duplicate") for a resent request; 404 unknown session;
    #   409 when finished, busy, or the agent has answered.
    def retry_turn(self, sid: str, request_id: str) -> tuple[int, dict]:
        from harness.decide import spec_session

        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            op = session.operation or {}
            if request_id and op.get("request_id") == request_id:
                return 200, {**self.session_view(session), "duplicate": True}
            if not session.open:
                return 409, {"error": "This conversation has finished.", "kind": "finished",
                             "session": self.session_view(session)}
            view = self.session_view(session)
            if view["in_flight"]:
                return 409, {"error": "Haskap is already working on it.",
                             "kind": "busy", "session": view}
            if not session.needs_agent:
                return 409, {"error": "Nothing to retry: the agent has answered.",
                             "kind": "nothing_to_retry", "session": view}
            if not session.mode:
                session.mode = self.conversation_mode("")
            spec_session.begin_operation(session, op_id=_op_id(), request_id=request_id,
                                         kind="retry")
            spec_session.save(session, self.tickets_root)
            self._start_turn(sid)
            return 202, self.session_view(session)

    # Returns: (target, "") when the person's latest message may be edited now, target being
    #   {"message_id", "revision"}; else (None, a reason id of _EDIT_REFUSALS). Editable: the
    #   latest human message of a conversation that is open, or ready with a proposed task no
    #   run started from; not in a clarification conversation or one planning a revision
    #   after Request changes (their messages feed a run's revision). A turn in flight does not
    #   stop it: the edit ends that turn (edit_message).
    def edit_target(self, session) -> tuple[dict | None, str]:
        from harness.decide import spec_session

        i, t = spec_session.latest_human(session)
        if t is None:
            return None, "no_message"
        if session.clarification:
            return None, "clarification"
        if session.revision:
            return None, "revision"
        if session.status in ("refused", "exhausted"):
            return None, "finished"
        if self._task_runs(session):
            return None, "run_started"
        return {"message_id": spec_session.message_id(t, i), "revision": t.rev}, ""

    # Returns: The ids of runs started from the conversation's current task (their audit
    #   names this conversation and that ticket), and of live runs of the conversation this
    #   window started; [] when it has no current task.
    def _task_runs(self, session) -> list[str]:
        from harness.ui import conversation_list

        if not session.ticket_path:
            return []
        name = Path(session.ticket_path).name
        found = []
        for _source, d in reader.run_dirs(self.roots):
            f = conversation_list.run_facts(d)
            if f.get("session_id") == session.session_id and f.get("ticket_path") \
                    and Path(f["ticket_path"]).name == name:
                found.append(d.name)
        with self._lock:
            started = list(self.started.items())
        found += [r for r, child in started if r not in found and child.process.poll() is None
                  and self._run_session(r) == session.session_id]
        return found

    # Handles "Edit" on the person's latest message (POST /api/session/<sid>/edit): the edited
    #   text replaces it as its next revision (spec_session.record_edit: the earlier version
    #   and the turns after it are kept in the session's edits, out of the transcript; a task
    #   proposed from it is withdrawn) and one new Task Planner turn answers it, through the
    #   same dispatch, routing, allowance and request accounting as answer(). A turn in
    #   flight is ended first (_start_turn superseding): its late answer never lands (its
    #   child answers only its own turn, cmd_spec_turn, and the supervisor promotes only the
    #   current turn's transcript, record_scope.View.promote). Under _conv_lock, as Retry is,
    #   so one of two at once wins and the other is refused.
    # Inputs: body {"message_id", "revision" (as the page shows them), "turn" (the turn id the
    #   page shows, "" for none), "text", "attachments" (ids kept from the message, and new
    #   ones), "acknowledge_partial"}; request_id names the edit.
    # Returns: (202, view with "edited"); (200, view with "duplicate") for a resent request;
    #   400 empty or unchanged text; 404 unknown session; 409 "not_editable" with "why", or
    #   "conflict" (another revision, message or turn is current now) with "current" (the
    #   message as it is now); 422 attachments that cannot be sent.
    # Side effects: Saves the conversation; binds new attachments; ends the superseded turn's
    #   process; an automatic conversation title follows an edited opening message.
    def edit_message(self, sid: str, body: dict, request_id: str) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.decide.requirement_changes import ticket_sha256

        text = str(body.get("text") or "").strip()
        attached = _attached(body)
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            if spec_session.edit_for_request(session, request_id) is not None \
                    or spec_session.turn_for_request(session, request_id) is not None:
                return 200, {**self.session_view(session), "duplicate": True}
            view = self.session_view(session)
            i, latest = spec_session.latest_human(session)
            current = None if latest is None else {
                "message_id": spec_session.message_id(latest, i), "revision": latest.rev,
                "text": latest.text, "attachments": list(latest.attachments)}
            target, why = view["edit"], view["edit_blocked"]
            if target is not None and str(body.get("message_id") or "") != target["message_id"]:
                target, why = None, "not_latest"
            if target is None:
                error, recovery = _EDIT_REFUSALS.get(why, ("This message cannot be edited.", ""))
                return 409, {"error": error, "recovery": recovery, "kind": "not_editable",
                             "why": why, "current": current, "session": view}
            seen_turn = str(body.get("turn") or "")
            now_turn = str((session.operation or {}).get("id") or "")
            if str(body.get("revision") or "") != str(target["revision"]) \
                    or ("turn" in body and seen_turn != now_turn):
                return 409, {"error": "This message changed after you opened it, so your edit "
                                      "was not saved.",
                             "recovery": "Your text is kept. Read the current message, then "
                                         "edit it again.",
                             "kind": "conflict", "current": current, "session": view}
            if not text:
                return 400, {"error": "The message is empty.", "kind": "input"}
            kept = [a for a in attached["attachments"] if a in latest.attachments]
            added = [a for a in attached["attachments"] if a not in latest.attachments]
            if text == latest.text and kept == list(latest.attachments) and not added:
                return 400, {"error": "The message is the same as before.", "kind": "unchanged",
                             "recovery": "Change it, or press Cancel."}
            from harness.agents import spec as spec_mod

            recs, refused = self._sendable(
                tuple(added), attached["acknowledged"],
                designer=spec_mod.planner_chain(session) if session.designer else None)
            if refused:
                return refused[0], {**refused[1], "session": view}
            sha = ""
            if session.ticket_path:
                try:
                    sha = ticket_sha256(Path(session.ticket_path).read_bytes())
                except OSError:
                    sha = ""
            new_op = _op_id()
            in_flight = bool(view["in_flight"])
            old_op = dict(view["turn"] or session.operation or {})
            if old_op:
                old_op["superseded_by"] = new_op
                if in_flight:
                    old_op.update(state="interrupted", failure="superseded",
                                  ended=spec_session._now(),
                                  error="Replaced by your edited message before it answered.")
            old_objective = session.objective
            spec_session.record_edit(session, text=text, request_id=request_id,
                                     attachments=tuple(kept + [r["id"] for r in recs]),
                                     operation=old_op or None, task_sha256=sha)
            if not session.mode:
                session.mode = self.conversation_mode("")
            spec_session.begin_operation(session, op_id=new_op, request_id=request_id,
                                         kind="edit")
            spec_session.save(session, self.tickets_root)
            self._bind(recs, session)
            if session.objective != old_objective:
                self._retitle_after_edit(sid, old_objective)
            with self._lock:
                old_thread = self._turns.get(sid)
                # A Stop of the superseded turn is that turn's, not the edit's: only a Stop
                # pressed from now on stops the edit's turn.
                self._turn_stops.discard(sid)
            if in_flight or (old_thread is not None and old_thread.is_alive()):
                self._start_turn(sid, superseding=True, after=old_thread)
            else:
                self._start_turn(sid)
            return 202, {**self.session_view(session),
                         "edited": {"message_id": session.turns[-1].mid,
                                    "revision": session.turns[-1].rev}}

    # Lets an automatic title follow an edited opening message: a title the person gave is
    #   kept; a stored automatic one made from the earlier text is cleared, so the title is
    #   made from the conversation again (harness.ui.conversation_list).
    def _retitle_after_edit(self, sid: str, old_objective: str) -> None:
        import contextlib

        from harness.decide import conversations

        # A title only: the edit itself is saved whatever happens here. Compared and cleared
        # in one change of the store, so a rename made meanwhile is kept.
        with contextlib.suppress(Exception):
            conversations.clear_automatic_title(self.tickets_root, sid, old_objective)

    # Handles POST /api/session/<sid>/planning-requests for a conversation paused at its
    # request allowance: {"approve": true, "request_id"} is the person's "Approve the larger
    # budget" (planning_requests.approve_more, recorded as theirs) and retries the saved
    # message; {"keep": true} keeps it stopped (nothing is sent). A resent request does it once.
    # Returns: retry_turn's answer, (200, view) for keep or a duplicate, 404, 409 when not
    #   paused there, 422 for neither choice.
    def planning_budget(self, sid: str, body: dict) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.subscription import planning_requests

        rid = str(body.get("request_id") or "")
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            op = session.operation or {}
            if rid and op.get("request_id") == rid:
                return 200, {**self.session_view(session), "duplicate": True}
            if op.get("failure") != "planning_requests" or op.get("state") != "failed":
                return 409, {"error": "This conversation is not paused at its planning "
                                      "requests; nothing was changed.",
                             "kind": "not_paused", "session": self.session_view(session)}
            if body.get("keep") is True:
                session.operation = {**op, "kept_stopped": True}
                spec_session.save(session, self.tickets_root)
                return 200, self.session_view(session)
            if body.get("approve") is not True:
                return 422, {"error": "say approve or keep", "kind": "input"}
            planning_requests.approve_more(self.tickets_root, sid, request_id=rid)
        return self.retry_turn(sid, rid)

    # Handles POST /api/session/<sid>/paid-backups: {"approve": true} is the person's explicit
    # "Allow" for this conversation's paid Task Planner backups up to its limit
    # (spec.approve_paid_backups; nothing else lets one take a turn). A turn that stopped for
    # want of it is retried; a resent request does it once.
    # Returns: (200, view) or retry_turn's answer; 404 unknown session; 422 without approve.
    def allow_paid_backups(self, sid: str, body: dict) -> tuple[int, dict]:
        from harness.agents import spec as spec_mod
        from harness.decide import spec_session

        if body.get("approve") is not True:
            return 422, {"error": "say approve", "kind": "input"}
        rid = str(body.get("request_id") or "")
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError as exc:
                return 404, {"error": str(exc)}
            op = session.operation or {}
            if rid and op.get("request_id") == rid:
                return 200, {**self.session_view(session), "duplicate": True}
            spec_mod.approve_paid_backups(session, self.config)
            spec_session.save(session, self.tickets_root)
            waiting = op.get("state") == "failed" and bool(op.get("approval"))
        if waiting:
            return self.retry_turn(sid, rid)
        return 200, self.session_view(session)

    # Runs _take_turn for the session's current operation in a daemon thread, recorded in
    # _turns by session. superseding: an edit (edit_message) ended the turn that was running,
    # whose thread here is after (None when none): the new turn's child starts only once that
    # turn's thread and process have ended, so two turns of one conversation never run at once.
    def _start_turn(self, sid: str, *, superseding: bool = False,
                    after: threading.Thread | None = None) -> None:
        from harness.decide import spec_session

        op_id = (spec_session.load(self.tickets_root, sid).operation or {}).get("id", "")

        # Waits out the superseded turn, then takes this one. A superseded turn that does not
        # end in time fails this one (nothing is sent) rather than run beside it; Stop pressed
        # while it waited stops it before anything is sent.
        def run() -> None:
            ended = self._superseded_ended(sid, after) if superseding else True
            with self._lock:
                stopped = sid in self._turn_stops
                if stopped or not ended:
                    self._turn_stops.discard(sid)
            if stopped or not ended:
                try:
                    with self._conv_lock:
                        s = spec_session.load(self.tickets_root, sid)
                        if (s.operation or {}).get("id") == op_id:
                            if stopped:
                                spec_session.end_operation(
                                    s, "interrupted", failure="stopped",
                                    error="You stopped this turn.",
                                    recovery="Nothing was sent for the edited message. Try "
                                             "again starts a new turn (a new model call).")
                            else:
                                spec_session.end_operation(
                                    s, "failed", failure="failed",
                                    error="The earlier answer did not stop in time, so your "
                                          "edited message was not sent.",
                                    recovery="Try again. Nothing was sent for the edited message.")
                            spec_session.save(s, self.tickets_root)
                finally:
                    with self._lock:
                        if self._turns.get(sid) is threading.current_thread():
                            self._turns.pop(sid, None)
                return
            self._take_turn(sid, op_id)

        t = threading.Thread(target=run if superseding else self._take_turn,
                             args=() if superseding else (sid, op_id),
                             name=f"spec-{sid}", daemon=True)
        with self._lock:
            self._turns[sid] = t
        t.start()

    # Takes a Designer conversation's turn (harness.workflow.designer): hands it the catalogue,
    # runs the sandboxed turn for one answer, and judges a proposal with Haskap's check
    # (designer.check) before anything of it is shown. A proposal the check sends back is
    # answered again in the same turn, at most designer.MAX_ATTEMPTS answers in all, while
    # the conversation's requests last, nobody pressed Stop and no edit superseded the turn.
    # Returns: (exit code, stderr) as run_spec_turn's; (5, designer.check_limit_line()) when
    #   every proposal was sent back.
    def _designer_turns(self, sid: str, op_id: str) -> tuple[int, str]:
        from harness.decide import spec_session
        from harness.subscription import planning_requests
        from harness.workflow import designer

        for _ in range(designer.MAX_ATTEMPTS):
            with self._conv_lock:
                s = spec_session.load(self.tickets_root, sid)
                if op_id and (s.operation or {}).get("id") != op_id:
                    return 0, ""
                designer.hand(s)
                spec_session.save(s, self.tickets_root)
            self._spawn_local.turn_op = op_id
            try:
                code, err = self.run_spec_turn(sid, mode=s.mode or None,
                                               repo=s.repo_path or None, max_turns=1)
            finally:
                self._spawn_local.turn_op = ""
            if code != 0:
                return code, err
            with self._conv_lock:
                s = spec_session.load(self.tickets_root, sid)
                if op_id and (s.operation or {}).get("id") != op_id:
                    return 0, ""
                outcome = designer.check(s, config=self._workflow_config(),
                                         config_path=self.config_path)
                spec_session.save(s, self.tickets_root)
            if outcome != "returned":
                return 0, ""
            with self._lock:
                if sid in self._turn_stops:
                    return 1, "stopped before Designer was asked again"
            if planning_requests.usage(self.tickets_root, sid)["left"] <= 0:
                return 4, planning_requests.pause_marker(self.tickets_root, sid)
        return 5, designer.check_limit_line()

    # How long an edit's turn waits for the turn it superseded to end: its stop's grace
    # and the time its thread takes to see it was superseded.
    SUPERSEDED_WAIT = TURN_STOP_GRACE + 30.0

    # Ends the superseded turn the way Stop does (SIGTERM, then whatever still runs after
    # TURN_STOP_GRACE is killed; a turn another window started, by its verified identity) and
    # waits until its thread has ended and no process of the conversation's turn is alive. A
    # process it starts meanwhile is ended too (and refuses to answer anyway, cmd_spec_turn).
    # It is not recorded as the owner's Stop: the edit's record says what happened to it.
    # Returns: True when it ended within SUPERSEDED_WAIT.
    def _superseded_ended(self, sid: str, thread: threading.Thread | None) -> bool:
        import time

        key = f"turn-{sid}"
        deadline = time.monotonic() + self.SUPERSEDED_WAIT
        ended: set[int] = set()
        other_window = True
        while time.monotonic() < deadline:
            with self._lock:
                proc = self._turn_procs.get(sid)
            if proc is not None and proc.poll() is None and id(proc) not in ended:
                ended.add(id(proc))
                threading.Thread(target=_end_process_tree, args=(proc, self.TURN_STOP_GRACE),
                                 name=f"stop-{sid}", daemon=True).start()
            alive = thread is not None and thread.is_alive()
            ident = self.live_identity(key)
            if ident is not None and proc is None and not alive and other_window:
                other_window = False
                if self.control.take(key):
                    self._begin_stop(key, ident, {"requested_at": time.time(),
                                                  "grace": self.TURN_STOP_GRACE})
            if not alive and ident is None:
                return True
            if thread is not None and alive:
                thread.join(0.1)
            else:
                time.sleep(0.1)
        return False

    # Runs the turn's child, then records how the turn ended (completed, interrupted by the
    # owner's Stop, or failed with its classification), after the child exits and before
    # this thread says it is done, so a reader never sees neither. No child starts when none
    # of a plan chain's models can answer (planner_blocker) or the conversation's model
    # requests are used up. A failure is recorded only on the operation it belongs to. Before
    # the child starts, the conversation is placed in its project (_place_for_turn).
    # Side effects: Saves the conversation; an authentication failure is recorded against
    #   the provider's key (provider_keys.record_rejection); wakes the project context index.
    def _take_turn(self, sid: str, op_id: str = "") -> None:
        from harness.decide import spec_session

        try:
            try:
                session = spec_session.load(self.tickets_root, sid)
                if op_id and (session.operation or {}).get("id") != op_id:
                    return        # superseded before it started (edit_message): nothing sent
                # A conversation whose models include a plan is not started
                # while none of its models can answer (every one at a limit,
                # signed out or disconnected): said at once with when it
                # resets, instead of a request that is certain to be refused.
                blocked = self.planner_blocker(session)
                from harness.subscription import planning_requests

                if blocked is not None:
                    from harness.agents.spec import PlannerStop

                    code, err = 4, PlannerStop.MARKER + json.dumps(blocked, sort_keys=True)
                elif planning_requests.usage(self.tickets_root, sid)["left"] <= 0:
                    # The conversation's model requests are used: nothing is
                    # started; the page offers the larger budget.
                    code, err = 4, planning_requests.pause_marker(self.tickets_root, sid)
                elif session.designer:
                    code, err = self._designer_turns(sid, op_id)
                else:
                    self._place_for_turn(session)
                    self._hand_workflows(sid)
                    self._spawn_local.turn_op = op_id
                    try:
                        code, err = self.run_spec_turn(sid, mode=session.mode or None,
                                                       repo=session.repo_path or None)
                    finally:
                        self._spawn_local.turn_op = ""
            except Exception as exc:  # noqa: BLE001 - recorded as the turn's failure
                code, err = 1, f"{type(exc).__name__}: {exc}"
            with self._conv_lock:
                try:
                    session = spec_session.load(self.tickets_root, sid)
                except spec_session.SessionError:
                    return
                if op_id and (session.operation or {}).get("id") != op_id:
                    return        # a later turn is the current one; this one ended long ago
                with self._lock:
                    stopped = sid in self._turn_stops
                    self._turn_stops.discard(sid)
                if code == 0:
                    spec_session.end_operation(session, "completed")
                elif stopped:
                    # The owner's Stop: on the record as theirs, not as a fault.
                    spec_session.end_operation(
                        session, "interrupted", failure="stopped",
                        error="You stopped this turn.",
                        recovery="What the agent saved before is kept, and nothing more was "
                                 "sent. Try again starts a new turn (a new model call).")
                else:
                    f = classify_turn_failure(code, err, session,
                                              self.allowance_for(session.mode))
                    spec_session.end_operation(session, "failed", **f)
                    if f["failure"] == "auth" and f["provider"]:
                        # The Providers page shows it against the key that
                        # was in place when this turn started, and only that.
                        from harness.runtime import provider_keys

                        provider_keys.record_rejection(
                            f["provider"], "during a conversation turn",
                            started_at=_epoch((session.operation or {}).get("started", "")))
                spec_session.save(session, self.tickets_root)
            if code == 0 and (session.revision or {}).get("state") in ("planned", "refused",
                                                                        "clarify"):
                # A revision turn's plan (or refusal, or question) goes to the run it
                # revises, and a plan starts the revision run (harness.record.revision).
                try:
                    self._revision_turn_ended(sid)
                except Exception as exc:  # noqa: BLE001 - said in the revision's view
                    print(f"the revision could not start after its plan: {exc}", file=sys.stderr)
        finally:
            with self._lock:
                if self._turns.get(sid) is threading.current_thread():
                    self._turns.pop(sid, None)
            # What the turn added is indexed for the project's other conversations.
            self.wake_context()

    # ---- Revisions after Request changes (harness.record.revision) -----------
    #
    # The person's Request changes on a run's candidate (harness.github.stages.request_changes,
    # recorded in its publication journal) starts a revision: the run's Task Planner
    # conversation plans it (a revision turn), then a new run of the lineage builds it from
    # the reviewed candidate (`harness resume --revision`). The run revised keeps its records
    # and its candidate; its revision journal says how far the revision got.

    # Starts the revision record asked for after Request changes on run_id's candidate.
    # Inputs: record is the changes_requested record (request_id, feedback, candidate_id,
    #   candidate_commit, candidate_tree); body may carry the person's request_limit and
    #   approve_larger_budget for a revision refused for budget before.
    # Returns: {"started": True, "phase": "planning", "revision", "session_id"}; for feedback
    #   that names nothing to change (revision.classify_feedback "vague", decided without a
    #   model) {"started": True, "phase": "clarifying", "revision", "clarification"}; the
    #   first answer again with "duplicate" for the same request, or {"started": False, "kind",
    #   "error", "recovery", ...}: busy (a revision of this run is under way), cap, budget
    #   (with "budget"), unsupported, no_planner, record, candidate_changed.
    # Side effects: Records revision_requested (with the feedback's clarity, and
    #   revision_not_started when it cannot start) in the run's revision journal; opens the
    #   Task Planner conversation for the revision and starts its turn, or opens a
    #   clarification conversation (_ask_to_clarify) and starts nothing.
    def start_revision(self, run_id: str, record: dict, body: dict | None = None) -> dict:
        from harness.record import revision as rev
        from harness.record import taken_up_candidate
        from harness.record.jsonl import read_tolerant

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return {"started": False, "kind": "record",
                    "error": "Only a run in the live runs directory can be revised."}
        run_dir = found[1]
        unsupported = reader.unsupported_note(run_dir)
        if unsupported is not None:
            # Made by an unsupported development version: never revised, and
            # nothing is written into its folder.
            return {"started": False, "kind": "record", "error": unsupported["sentence"]}
        rid = str((record or {}).get("request_id") or "")
        feedback = str((record or {}).get("feedback") or "").strip()
        if not rid:
            return {"started": False, "kind": "input",
                    "error": "A change request needs its request id."}

        # Records a refusal that leaves the change request open (revision_requested and
        # revision_not_started), so the run page says why after a reload too.
        # Returns: start_revision's refusal answer.
        def refuse(kind: str, error: str, recovery: str = "", number: int = 0,
                   cand: dict | None = None, **extra) -> dict:
            rev.append_journal(run_dir, {"event": "revision_requested", "request_id": rid,
                                         "revision": number or rev.number_of(run_dir) + 1,
                                         "feedback": feedback, "candidate": cand or {},
                                         "facts": {}, "session_id": ""})
            rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                         "kind": kind, "error": error, "recovery": recovery})
            return {"started": False, "kind": kind, "error": error,
                    **({"recovery": recovery} if recovery else {}), **extra}

        # Decided and recorded under the run's revision lock, so two requests at once (two
        # tabs) start one revision.
        with rev.locked(run_dir):
            reqs = rev.requests(rev.read(run_dir))
            same = next((r for r in reqs if r["request_id"] == rid), None)
            if same is not None:
                return {**self._revision_answer(run_dir, same), "duplicate": True}
            if not feedback:
                return refuse("input", "Describe what you want changed before this candidate "
                                       "can be approved.")
            # (Not journaled: the revision under way stays the one the page shows.)
            going = next((r for r in reversed(reqs) if self._revision_going(r)), None)
            if going is not None:
                return {"started": False, "kind": "busy",
                        "error": f"Revision {rev.shown_number(going['revision'])} of this "
                                 "candidate is already "
                                 "under way; nothing more was started.",
                        "revision": going["revision"]}
            rows = [r for r in read_tolerant(run_dir / "audit.jsonl").records
                    if isinstance(r, dict)]
            j = taken_up_candidate.judged(rows)
            cand = {"candidate_id": str(record.get("candidate_id") or j.get("candidate_id") or ""),
                    "branch": str(j.get("branch") or ""),
                    "commit": str(record.get("candidate_commit") or ""),
                    "tree": str(record.get("candidate_tree") or ""),
                    "base": str(j.get("base_sha") or "")}
            outcome = next((str(e.get("status") or "") for e in reversed(rows)
                            if e.get("event") == "ticket_outcome"), "")
            if j.get("commit") and (cand["commit"] != j.get("commit")
                                    or cand["tree"] != j.get("tree")):
                return refuse("candidate_changed", "This is not the candidate the run's records "
                                                   "judged; nothing was started.",
                              "Reload the page and request the changes again.", cand=cand)
            if not j.get("commit") and outcome != "awaiting_review":
                return refuse("candidate_changed", "This run has no reviewed result to revise; "
                                                   "nothing was started.",
                              "Reload the page and request the changes again.", cand=cand)
            number = rev.number_of(run_dir) + 1
            definition = workflow_def_saved(run_dir)
            budget = rev.budget(run_dir, definition)
            facts = rev.facts(run_dir, feedback=feedback, request_id=rid, revision=number,
                              budget_left=budget, annotation_ids=(body or {}).get("notes") or ())
            clarity = rev.classify_feedback(feedback, facts)
            base_rec = {"event": "revision_requested", "request_id": rid, "revision": number,
                        "feedback": feedback, "candidate": cand, "facts": facts,
                        "session_id": "", "clarity": clarity}
            # Feedback that names nothing to change asks the person first: no model and no
            # budget are used until they answer.
            vague = clarity["kind"] == "vague"
            why_not = self._revision_refusal(run_dir, rows, definition, budget, body,
                                             with_budget=not vague)
            if why_not is not None:
                rev.append_journal(run_dir, base_rec)
                rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                     **{k: why_not[k] for k in ("kind", "error")},
                                     **({"budget": budget} if why_not["kind"] == "budget" else {})})
                return {"started": False, "revision": number, **why_not}
            if (body or {}).get("request_limit") not in (None, "", 0):
                approved = self._revision_budget_record(rid, body)
                if "error" in approved:
                    return refuse("input", approved["error"], number=number, cand=cand)
            else:
                approved = None
            if vague:
                rev.append_journal(run_dir, base_rec)
                if approved:
                    rev.append_journal(run_dir, approved)
                req = next(r for r in rev.requests(rev.read(run_dir)) if r["request_id"] == rid)
                return self._ask_to_clarify(run_dir, req, rev.FIRST_QUESTION,
                                            rev.suggestions(facts), "haskap")
            sid, why = self._revision_session(run_id)
            if not sid:
                return refuse(why["kind"], why["error"], why.get("recovery", ""), number=number,
                              cand=cand, revision=number,
                              **({"anchor": why["anchor"]} if why.get("anchor") else {}))
            rev.append_journal(run_dir, {**base_rec, "session_id": sid})
            if approved:
                rev.append_journal(run_dir, approved)
            return self._begin_planning(run_dir, rid)

    # Returns why a revision of run_dir may not start now, as {"kind", "error", "recovery"},
    #   or None: the lineage's revision limit, a workflow it cannot revise, or (with_budget)
    #   too few model requests left (unless body gives the person's request_limit).
    def _revision_refusal(self, run_dir: Path, rows: list[dict], definition, budget: dict,
                          body: dict | None, *, with_budget: bool = True) -> dict | None:
        from harness.record import revision as rev

        capped = rev.cap_refusal(run_dir)
        if capped:
            return {"kind": "cap", "error": capped,
                    "recovery": "Approve this candidate as it is."}
        steps = (definition or {}).get("parameters", {}).get("steps") \
            if isinstance(definition, dict) else None
        from harness.record import artifacts

        if any(e.get("event") in ("loop_started", "loop_decision", "loop_outcome") for e in rows) \
                and not steps and not any(a["viewable"] for a in artifacts.listing(run_dir)):
            # Candidate revisions use the loop engine's reviewed candidate; viewable reports
            # use the same conversation and annotation path as every other result.
            return {"kind": "unsupported",
                    "error": "A loop workflow's candidate cannot be revised with Request changes "
                             "yet.", "recovery": "Approve it as it is, or start a new task."}
        start = next((e for e in rows if e.get("event") == "run_start"), {})
        if not start.get("ticket_path"):
            return {"kind": "unsupported",
                    "error": "This run was started without a task file, so it cannot be revised "
                             "with Request changes.",
                    "recovery": "Approve it as it is, or start a new task."}
        given = (body or {}).get("request_limit")
        if with_budget and given in (None, "", 0) and (
                budget["left"] is None or budget["left"] < budget["needed"]):
            return {"kind": "budget",
                    "error": (f"This task has {budget['left'] or 0} model requests left and a "
                              f"revision needs about {budget['needed']}. Nothing was started."),
                    "recovery": "Approve a larger budget for the revision, or approve this "
                                "candidate as it is."}
        return None

    # Returns the revision_budget record of the person's request_limit for request rid, or
    #   {"kind": "input", "error"} for a limit out of range.
    def _revision_budget_record(self, rid: str, body: dict) -> dict:
        from harness.cli import MAX_REQUEST_LIMIT

        try:
            lim = int(body.get("request_limit"))
        except (TypeError, ValueError):
            lim = -1
        if not 1 <= lim <= MAX_REQUEST_LIMIT:
            return {"kind": "input",
                    "error": f"the request limit must be between 1 and {MAX_REQUEST_LIMIT}"}
        return {"event": "revision_budget", "request_id": rid, "request_limit": lim,
                "approve_larger_budget": body.get("approve_larger_budget") is True,
                "by": "you, on the run page"}

    # Returns (the Task Planner conversation that plans a revision of run_id: the run's own
    #   conversation, else a new one on the Task Planner profile; "" when there is none,
    #   with {"kind", "error", "recovery"} saying why).
    def _revision_session(self, run_id: str) -> tuple[str, dict]:
        from harness.decide import spec_session

        sid = self._run_session(run_id)
        if sid:
            try:
                session = spec_session.load(self.tickets_root, sid)
            except spec_session.SessionError:
                sid = ""
            else:
                if self.session_view(session)["in_flight"]:
                    return "", {"kind": "busy", "error": "The Task Planner is still answering in "
                                                        "this task's conversation.",
                                "recovery": "Try again when it has answered."}
                return sid, {}
        chosen, why = self._planner_for(None)
        if chosen is None:
            return "", {"kind": "no_planner", "error": why or "No Task Planner is set up.",
                        "recovery": "Choose the Task Planner's model in Agent profiles, then "
                                    "request the changes again.",
                        "anchor": "#agent-profiles/spec"}
        start = reader.find_run([("live", self.runs_root)], run_id)
        repo = self.recorded_repo(start[1]) if start else str(self.config.repo_path)
        session = spec_session.Session(
            session_id=spec_session.new_session_id(), objective=f"Revise run {run_id}",
            repo_path=repo, mode=self.conversation_mode(""), planner=chosen,
            status="ready")
        spec_session.save(session, self.tickets_root)
        return session.session_id, {}

    # Opens request rid's revision turn in its conversation and starts it.
    # Returns: start_revision's answer.
    def _begin_planning(self, run_dir: Path, rid: str) -> dict:
        from harness.decide import spec_session
        from harness.record import revision as rev

        req = next((r for r in rev.requests(rev.read(run_dir)) if r["request_id"] == rid), None)
        # The latest facts recorded for it (a request refused before planning records
        # them when it is tried again).
        facts = next((r.get("facts") for r in reversed(rev.read(run_dir))
                      if r.get("event") in ("revision_requested", "revision_facts")
                      and r.get("request_id") == rid and r.get("facts")), None) or {}
        if req is None:
            return {"started": False, "kind": "record", "error": "No such revision request."}
        # After a clarification the feedback with the answers is a message of its own.
        answers = (req.get("clarification") or {}).get("answers") or []
        with self._conv_lock:
            try:
                session = spec_session.load(self.tickets_root, req["session_id"])
                spec_session.reopen_for_revision(
                    session, run_id=run_dir.name, request_id=rid, revision=req["revision"],
                    feedback=req["feedback"], facts=facts, facts_text=rev.facts_text(facts),
                    turn_id=f"{rid}-answer-{len(answers)}" if answers else "")
            except spec_session.SessionError as exc:
                rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                     "kind": "failed", "error": str(exc)})
                return {"started": False, "kind": "busy", "error": str(exc)}
            if not session.mode:
                session.mode = self.conversation_mode("")
            spec_session.begin_operation(session, op_id=_op_id(), request_id=rid,
                                         kind="revision")
            spec_session.save(session, self.tickets_root)
        rev.append_journal(run_dir, {"event": "revision_planning", "request_id": rid})
        self._start_turn(session.session_id)
        return {"started": True, "phase": "planning", "revision": req["revision"],
                "session_id": session.session_id}

    # Revisions that did not start for a reason that may pass (Try again starts them):
    # the Task Planner was busy or not set up, the run could not start or its working copy
    # was not found.
    RETRYABLE_NOT_STARTED = ("failed", "working_copy", "busy", "no_planner")

    # Returns: True while request req's revision is under way: waiting for clarification,
    #   planning, planned and not started, or started and its run not ended.
    def _revision_going(self, req: dict) -> bool:
        if req["phase"] == "clarifying":
            return True
        if req["phase"] in ("planning", "planned"):
            return self._planning_state(req)[0] in ("planning", "planned")
        if req["phase"] == "started" and req.get("run_id"):
            return self._revision_run_state(self._revision_latest(
                req["run_id"], req["revision"]))[0] in ("revising", "reviewing")
        return False

    # Returns (phase, error) of a request whose plan is not recorded: "planning" while its
    #   turn runs, "planned" or "plan_failed" when the conversation holds the turn's answer
    #   and the journal does not yet, "failed" with the turn's error when it failed or was
    #   interrupted.
    def _planning_state(self, req: dict) -> tuple[str, str]:
        from harness.decide import spec_session

        if req["phase"] == "planned":
            return "planned", ""
        try:
            session = spec_session.load(self.tickets_root, req["session_id"])
        except spec_session.SessionError as exc:
            return "failed", str(exc)
        r = session.revision or {}
        if r.get("request_id") != req["request_id"]:
            return "failed", "the conversation moved on to another request"
        # Planning until the turn has ended, also when its answer is already saved.
        op = self.effective_turn(session.session_id, session.operation, session.run_ids) or {}
        if op.get("state") == "running":
            return "planning", ""
        if r.get("state") == "planned":
            return "planned", ""
        if r.get("state") == "refused":
            return "plan_failed", str(r.get("error") or "")
        if r.get("state") == "clarify":
            # Asked, and not yet passed on (a restart in between): Try again passes it on.
            return "failed", "the Task Planner asked you a question that has not reached you yet"
        return "failed", str(op.get("error") or "the Task Planner's turn ended without a plan")

    # Returns (phase, outcome) of revision run run_id from its own record: "revising" until
    #   its first review, "reviewing" after, "ready" when it ended with a candidate awaiting
    #   approval, "no_change" when its builders found nothing to change, "stopped" when
    #   interrupted, paused with its work saved (reader.PAUSED_LABEL) or ended without its
    #   last records, "failed" with why (_unrecorded_end) when it ended before any record,
    #   else "failed". A run this window is still starting is "revising".
    def _revision_run_state(self, run_id: str) -> tuple[str, str]:
        from harness.record.jsonl import read_tolerant

        rows = [r for r in read_tolerant(self.runs_root / run_id / "audit.jsonl").records
                if isinstance(r, dict)]
        outcomes = [str(e.get("status") or "") for e in rows if e.get("event") == "ticket_outcome"]
        ended = any(e.get("event") == "run_end" for e in rows)
        if not ended:
            with self._lock:
                own = self.started.get(run_id)
                starting = run_id in self._revisions_starting
            alive = starting or (own is not None and own.process.poll() is None) or \
                self.live_identity(run_id) is not None
            if not alive and not rows:
                # Ended before its first record: failed, with what its process said.
                return "failed", self._unrecorded_end(run_id)
            if not alive:
                return "stopped", "its process ended without writing its record"
            last = next((e.get("event") for e in reversed(rows)
                         if e.get("event") in ("build", "verdict", "round_start")), "")
            return ("reviewing" if last == "verdict" or (last == "build" and any(
                e.get("event") == "verdict" for e in rows)) else "revising"), ""
        status = outcomes[-1] if outcomes else ""
        if status in ("awaiting_approval", "ready_for_pr"):
            return "ready", status
        if status == "no_change_needed":
            # Its builders found nothing to change: an answer, not a failure.
            return "no_change", ""
        if status in reader.PAUSED_LABEL:
            # Paused with its work saved (an agent's request limit, a plan limit): the
            # revision's run waits for a decision on its own page.
            return "stopped", reader.PAUSED_LABEL[status]
        if status == "interrupted" or not status:
            failed = next((e for e in rows if e.get("event") == "run_failed"), None)
            if failed is not None:
                return "failed", str(failed.get("detail") or failed.get("outcome") or "")
            return "stopped", status or "interrupted"
        return "failed", status

    # Returns why revision run run_id ended before it wrote any record: its exit status or the
    #   signal that ended it (known to the window that started it, process_state) and the last
    #   line of what it printed on stderr (bounded, redacted).
    def _unrecorded_end(self, run_id: str) -> str:
        import signal

        got = self.process_state(run_id)
        code = got.get("exit_code")
        how = ""
        if isinstance(code, int) and code > 0:
            how = f" (exit status {code})"
        elif isinstance(code, int) and code < 0:
            try:
                how = f" (ended by {signal.Signals(-code).name})"
            except ValueError:
                how = f" (ended by signal {-code})"
        said = [ln.strip() for ln in str(got.get("stderr") or "").splitlines() if ln.strip()]
        last = said[-1][:300] if said else ""
        return ("its process ended before it wrote any record" + how
                + (f": {last}" if last else ", and it printed nothing"))

    # Returns: run_id, or the latest run that resumes it as the same revision n (a resume of
    #   a stopped revision run), following resumes.
    def _revision_latest(self, run_id: str, n: int) -> str:
        from harness.record import lineage
        from harness.record import revision as rev

        for _ in range(lineage.LIMIT):
            later = [s for s in lineage.successors(self.runs_root / run_id)
                     if rev.number_of(self.runs_root / s) == n]
            if not later:
                break
            run_id = max(later, key=lambda s: (self.runs_root / s / "audit.jsonl").stat().st_mtime
                         if (self.runs_root / s / "audit.jsonl").exists() else 0)
        return run_id

    # Returns why change request rid of run_dir is closed, by the run's publication record as
    #   harness.github.record.approval_state reads it: "approved" (the person authorized the
    #   candidate they reviewed after it), "rejected", "superseded" (a later change request);
    #   "" while it is open, or when the record names no such request (a revision started
    #   outside the Approve tab).
    def _revision_closed(self, run_dir: Path, rid: str) -> str:
        from harness.github.record import approval_state, read_publication

        try:
            records = read_publication(run_dir.name)
        except (OSError, ValueError):
            return ""
        if not any(r.get("event") == "changes_requested" and r.get("request_id") == rid
                   for r in records):
            return ""
        ap = approval_state(records)
        if ap.get("state") == "rejected":
            return "rejected"
        rv = ap.get("revision") or {}
        if rv.get("request_id") != rid:
            return "superseded"
        return "" if rv.get("open") else "approved"

    # Returns: The words a closed change request's revision says, for _revision_closed's why.
    @staticmethod
    def _closed_words(why: str) -> str:
        said = {"approved": "you approved the candidate you reviewed instead",
                "rejected": "you rejected the candidate",
                "superseded": "a later change request replaced it"}.get(why, why)
        return f"The change request is closed: {said}. Nothing more is done for this revision."

    # Returns: start_revision's answer for request req as it stands.
    def _revision_answer(self, run_dir: Path, req: dict) -> dict:
        v = self._revision_state(run_dir, req)
        return {"started": v["phase"] not in ("failed", "needs_budget", "stopped", "withdrawn"),
                "phase": v["phase"], "revision": req["revision"], "session_id": req["session_id"],
                **({"run_id": req["run_id"]} if req.get("run_id") else {}),
                **({"clarification": v["clarification"]} if v.get("clarification") else {}),
                **({"kind": req["kind"], "error": req["error"]} if req.get("error") else {})}

    # Returns the page's view of request req's revision of run_dir (revision_view's fields
    #   but "of"). "clarification" is the clarification conversation of the request
    #   ({"session_id", "question", "suggestions", "asked", "source"}) when it has one.
    def _revision_state(self, run_dir: Path, req: dict) -> dict:
        from harness.record import revision as rev
        from harness.record import taken_up_candidate
        from harness.record.jsonl import read_tolerant

        n = req["revision"]
        out = {"revision": n, "feedback": req["feedback"], "request_id": req["request_id"],
               "session_id": req["session_id"], "plan": req.get("plan"),
               "child_run_id": req.get("run_id") or "", "candidate_id": "",
               "candidate_commit": "", "candidate_tree": "", "error": "", "recovery": "",
               "can_retry": False, "budget": None, "requested_at": req.get("requested_at", ""),
               "clarification": ({k: c.get(k) for k in ("session_id", "question", "suggestions",
                                                        "asked", "source")}
                                 if (c := req.get("clarification")) else None)}
        kept = (" The candidate you reviewed is kept as it was: you can approve it, or request "
                "changes again.")
        phase = req["phase"]
        if phase == "clarifying":
            out["recovery"] = ("Answer the question in the clarification conversation, or return "
                               "to the review without changes.")
        elif phase == "withdrawn":
            out["recovery"] = (str(req.get("error") or "").strip() + kept).strip()
        elif phase in ("planning", "planned"):
            phase, err = self._planning_state(req)
            if phase == "failed":
                out.update(error=err, can_retry=True,
                           recovery="Try again to ask the Task Planner again." + kept)
            elif phase == "plan_failed":
                phase = "failed"
                out.update(error=err, recovery="Request changes again with other words." + kept)
            elif phase == "planned":
                # Planned, its run not started (a restart in between): Try again starts it.
                out["can_retry"] = True
        elif phase == "plan_failed":
            phase = "failed"
            out.update(error=req.get("error") or "", recovery=kept.strip())
        elif phase == "not_started":
            if req.get("kind") == "budget":
                phase = "needs_budget"
                out.update(budget=req.get("budget"), error=req.get("error") or "",
                           recovery="Approve a larger budget for the revision." + kept)
            else:
                phase = "failed"
                said = str(req.get("recovery") or "").strip()
                out.update(error=req.get("error") or "",
                           recovery=(said + kept) if said else kept.strip(),
                           can_retry=req.get("kind") in self.RETRYABLE_NOT_STARTED)
        elif phase == "started":
            # The revision run, or the latest resume of it (the same revision continued).
            run = self._revision_latest(req["run_id"], n)
            out.update(child_run_id=run, first_run_id=req["run_id"])
            phase, said = self._revision_run_state(run)
            if phase == "ready":
                rows = [r for r in read_tolerant(self.runs_root / run / "audit.jsonl")
                        .records if isinstance(r, dict)]
                j = taken_up_candidate.judged(rows)
                out.update(candidate_id=str(j.get("candidate_id") or ""),
                           candidate_commit=str(j.get("commit") or ""),
                           candidate_tree=str(j.get("tree") or ""))
            elif phase == "failed" and not (self.runs_root / run / "audit.jsonl").exists():
                # Ended before its first record: there is no run to open.
                out.update(error=said, recovery=kept.strip())
            elif phase in ("failed", "stopped"):
                out.update(error=said, recovery=(
                    "Open the revision's run to see what happened"
                    + (" and resume it." if phase == "stopped" else ".") + kept))
        closed = (self._revision_closed(run_dir, req["request_id"])
                  if phase in ("needs_budget", "failed", "planned", "planning", "clarifying")
                  else "")
        if closed:
            # Closed before a revision run started: said as that, and nothing is offered.
            out.update(phase="closed", closed=closed, words=self._closed_words(closed),
                       can_retry=False, budget=None, error="", recovery="")
            return out
        # The number a person is shown: the first revision asked for is Revision 1.
        n = rev.shown_number(n)
        words = {
            "planning": "Changes requested. Haskap is revising the candidate: the Task Planner "
                        "is planning the changes.",
            "planned": "Changes requested. The Task Planner planned the revision; the builder "
                       "starts next.",
            "needs_budget": "Changes requested. The revision needs a larger budget before it "
                            "can start.",
            "revising": f"Changes requested. Haskap is revising the candidate (Revision {n}).",
            "reviewing": f"Changes requested. Revision {n} is being checked and reviewed.",
            "ready": f"Revision {n} is ready for your review in its own run.",
            "failed": f"Revision {n} did not finish.",
            "stopped": f"Revision {n} was stopped.",
            "no_change": f"Revision {n} found nothing to change.",
            "clarifying": "Changes requested. Waiting for clarification.",
            "withdrawn": "Closed without changes.",
        }[phase]
        if out["error"] and phase in ("failed", "stopped", "needs_budget"):
            words += " " + out["error"].rstrip(".") + "."
        out.update(phase=phase, words=words)
        return out

    # Returns the run page's revision view of run_id (shapes in harness.record.revision):
    #   the latest revision asked of this run with its phase, words, plan, child run and
    #   revised candidate, and "of" when this run is itself a revision; None when neither.
    def revision_view(self, run_id: str) -> dict | None:
        from harness.record import revision as rev
        from harness.record.jsonl import read_tolerant

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return None
        run_dir = found[1]
        of = rev.of_run(run_dir)
        if of:
            planned = next((e for e in read_tolerant(run_dir / "audit.jsonl").records
                            if isinstance(e, dict) and e.get("event") == "revision_planned"), {})
            of = {**of, "plan": planned.get("plan")}
        req = rev.latest(run_dir)
        if req is None:
            return {"revision": None, "of": of} if of else None
        return {**self._revision_state(run_dir, req), "of": of}

    # Returns the stage list of run_id's last approved Git operation or of the last revision
    #   asked of it, whichever came last (harness.ui.action_progress), or None when there is
    #   neither or it ended without one (a closed change request, an authorization a later
    #   decision ended before it started). Read-only.
    # Inputs: view is the revision view already read (revision_view), else it is read here.
    def action_progress(self, run_id: str, view: dict | None = None) -> dict | None:
        from datetime import datetime

        from harness.github.record import RUN_ID, lock_held, read_publication
        from harness.record import heartbeat
        from harness.record import revision as rev
        from harness.record.jsonl import read_tolerant
        from harness.ui import action_progress

        found = reader.find_run(self.roots, run_id)
        if found is None:
            return None
        run_dir = found[1]
        try:
            records = read_publication(run_id)
        except (OSError, ValueError):
            records = []
        auths = [r for r in records if r.get("event") == "authorized"]
        view = view if view is not None else self.revision_view(run_id)
        req = rev.latest(run_dir)
        if req is None and view and view.get("revision") is not None:
            req = {"request_id": view.get("request_id"), "revision": view.get("revision"),
                   "requested_at": view.get("requested_at", ""), "phase": view.get("phase")}

        # Seconds since the epoch of ISO time ts, 0 when it cannot be read.
        def when(ts) -> float:
            try:
                return datetime.fromisoformat(str(ts)).timestamp()
            except (TypeError, ValueError):
                return 0.0

        got = None
        if req is not None and view and view.get("revision") is not None and (
                not auths or when(auths[-1].get("ts")) < when(req.get("requested_at"))):
            child = str(view.get("child_run_id") or "")
            rows, beat, used = [], None, None
            if child and RUN_ID.fullmatch(child):
                child_dir = self.runs_root / child
                rows = [r for r in read_tolerant(child_dir / "audit.jsonl").records
                        if isinstance(r, dict)]
                beat = heartbeat.read(child_dir)
                usage = reader._request_usage(child_dir) or {}
                if usage.get("run") is not None:
                    used = {"used": usage.get("run"), "limit": usage.get("limit")}
            try:
                journal = rev.read(run_dir)
            except ValueError:
                journal = []
            # (revision_view reads a revision run that is not running as stopped, and a
            # planning turn that is not running as failed.)
            alive = str(view.get("phase") or "") in ("planning", "revising", "reviewing")
            got = action_progress.revision(req, view, journal, rows, alive=alive, heartbeat=beat,
                                           requests=used)
        if got is None and auths:
            with self._lock:
                publisher = self.publishing.get(run_id)
            code = publisher.poll() if publisher is not None else None
            got = action_progress.publication(
                records, alive=lock_held(run_id) or (publisher is not None and code is None),
                exited=code if publisher is not None and code is not None else None)
        return got

    # Handles POST /api/run/<id>/revision: {"action": "retry", "request_id"} retries the
    #   latest revision where it stopped (the Task Planner's turn, or starting the planned
    #   revision run); {"action": "approve_budget", "request_limit", "approve_larger_budget",
    #   "request_id"} is the person's larger budget for a revision refused for budget;
    #   {"action": "withdraw", "request_id"} closes a change request waiting for clarification
    #   without changes (withdraw_clarification).
    # Returns: (status, start_revision-shaped answer).
    def revision_action(self, run_id: str, body: dict) -> tuple[int, dict]:
        from harness.record import revision as rev

        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return 404, {"started": False, "error": f"no run {run_id!r}"}
        run_dir = found[1]
        action = str(body.get("action") or "")
        key = ("revision-action", str(body.get("request_id") or ""))
        with self._lock:
            if key[1] and key in self._requests:
                return 200, {**self._requests[key], "duplicate": True}
        req = rev.latest(run_dir)
        if req is None:
            return 409, {"started": False, "kind": "none", "error": "No revision was requested."}
        state = self._revision_state(run_dir, req)
        if state["phase"] == "closed":
            return 409, {"started": False, "kind": "closed", "error": state["words"]}
        if action == "approve_budget":
            if state["phase"] != "needs_budget":
                return 409, {"started": False, "kind": "not_needed",
                             "error": "This revision is not waiting for a budget."}
            approved = self._revision_budget_record(req["request_id"], body)
            if "error" in approved:
                return 400, {"started": False, **approved}
            with rev.locked(run_dir):
                rev.append_journal(run_dir, approved)
            if not req.get("session_id"):
                sid, why = self._revision_session(run_id)
                if not sid:
                    return 409, {"started": False, **why}
                with rev.locked(run_dir):
                    rev.append_journal(run_dir, {"event": "revision_session", "request_id": req["request_id"],
                                         "session_id": sid})
            got = (self._begin_planning(run_dir, req["request_id"]) if not req.get("plan")
                   else self._start_revision_run(run_dir, req["request_id"]))
        elif action == "retry":
            if not state["can_retry"]:
                return 409, {"started": False, "kind": "nothing_to_retry",
                             "error": "There is nothing to try again: " + state["words"]}
            if req["phase"] == "not_started" and not req.get("plan"):
                got = self._plan_again(run_dir, run_id, req)
            elif state["phase"] == "failed" and req["phase"] == "planning" \
                    and self._asked_unsent(req):
                # The Task Planner's question, passed on now: no model is asked again.
                got = self._after_revision_plan(run_dir, req["request_id"])
            elif state["phase"] == "failed" and req["phase"] in ("planning",):
                code, view = self.retry_turn(req["session_id"], str(body.get("request_id") or ""))
                got = {"started": code == 202, "phase": "planning", "revision": req["revision"],
                       **({} if code == 202 else {"error": view.get("error", ""),
                                                  "kind": view.get("kind", "")})}
            else:
                got = self._after_revision_plan(run_dir, req["request_id"])
        elif action == "withdraw":
            code, got = self.withdraw_clarification(run_dir, req["request_id"])
            if code != 200:
                return code, got
        else:
            return 400, {"started": False, "kind": "input", "error": f"no action {action!r}"}
        with self._lock:
            if key[1]:
                self._requests[key] = got
        return 200, got

    # Tries again a revision refused before its planning (the Task Planner busy or not set
    #   up, the run could not start): the same checks as start_revision, then its facts as
    #   they are now and the planning turn; a refusal again is recorded again.
    # Returns: start_revision-shaped answer.
    def _plan_again(self, run_dir: Path, run_id: str, req: dict) -> dict:
        from harness.record import revision as rev

        with rev.locked(run_dir):
            return self._plan_again_locked(run_dir, run_id, req)

    # _plan_again's work, with run_dir's revision lock already held (an answer to a
    #   clarification plans this way too, with its feedback and answers).
    # Returns: start_revision-shaped answer.
    def _plan_again_locked(self, run_dir: Path, run_id: str, req: dict) -> dict:
        from harness.record import revision as rev
        from harness.record.jsonl import read_tolerant

        rid = req["request_id"]
        rows = [r for r in read_tolerant(run_dir / "audit.jsonl").records
                if isinstance(r, dict)]
        definition = workflow_def_saved(run_dir)
        budget = rev.budget(run_dir, definition)
        why = self._revision_refusal(run_dir, rows, definition, budget,
                                     req.get("budget_approval") or {})
        sid, said = ("", {}) if why else self._revision_session(run_id)
        why = why or (said if not sid else None)
        if why is not None:
            rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                         "kind": why["kind"], "error": why["error"],
                                         "recovery": why.get("recovery", ""),
                                         **({"budget": budget} if why["kind"] == "budget"
                                            else {})})
            return {"started": False, "revision": req["revision"], **why}
        rev.append_journal(run_dir, {"event": "revision_facts", "request_id": rid,
                                     "facts": rev.facts(run_dir, feedback=req["feedback"],
                                                        request_id=rid,
                                                        revision=req["revision"],
                                                        budget_left=budget)})
        rev.append_journal(run_dir, {"event": "revision_session", "request_id": rid,
                                     "session_id": sid})
        return self._begin_planning(run_dir, rid)

    # After a revision turn of conversation sid ended: records the Task Planner's plan (or
    #   its refusal, or its question) in the run's revision journal and starts the revision
    #   run, once.
    def _revision_turn_ended(self, sid: str) -> None:
        from harness.decide import spec_session

        try:
            session = spec_session.load(self.tickets_root, sid)
        except spec_session.SessionError:
            return
        r = session.revision or {}
        if r.get("state") not in ("planned", "refused", "clarify") or not r.get("run_id"):
            return
        found = reader.find_run([("live", self.runs_root)], str(r["run_id"]))
        if found is not None:
            self._after_revision_plan(found[1], str(r.get("request_id") or ""))

    # Records the conversation's answer for request rid in run_dir's journal (when not yet)
    #   and, for a plan, starts the revision run; a question goes to the person in the
    #   request's clarification conversation (_ask_to_clarify). A clarification conversation
    #   of the request is told how its answer ended (_clarification_said).
    # Returns: start_revision-shaped answer.
    def _after_revision_plan(self, run_dir: Path, rid: str) -> dict:
        from harness.decide import spec_session
        from harness.record import revision as rev

        with rev.locked(run_dir):
            req = next((x for x in rev.requests(rev.read(run_dir)) if x["request_id"] == rid),
                       None)
            if req is None:
                return {"started": False, "kind": "record", "error": "No such revision request."}
            if req["phase"] == "planning":
                try:
                    session = spec_session.load(self.tickets_root, req["session_id"])
                except spec_session.SessionError as exc:
                    return {"started": False, "kind": "record", "error": str(exc)}
                r = session.revision or {}
                if r.get("request_id") != rid:
                    return {"started": False, "kind": "record",
                            "error": "the conversation holds another request's revision"}
                if r.get("state") == "refused":
                    rev.append_journal(run_dir, {"event": "revision_plan_failed", "request_id": rid,
                                         "kind": "refused", "error": str(r.get("error") or "")})
                    self._clarification_said(req, "refused", (
                        "The Task Planner did not plan this revision: "
                        + str(r.get("error") or "").strip().rstrip(".") + ". The candidate you "
                        "reviewed is kept as it was. Continue on the original run's Approve tab."))
                    return {"started": False, "kind": "refused", "revision": req["revision"],
                            "error": str(r.get("error") or "")}
                if r.get("state") == "clarify":
                    ask = r.get("clarify") or {}
                    return self._ask_to_clarify(run_dir, req, str(ask.get("question") or ""),
                                                list(ask.get("suggestions") or []), "planner")
                if r.get("state") != "planned":
                    return {"started": False, "kind": "planning", "revision": req["revision"],
                            "error": "the Task Planner has not planned it yet"}
                rev.append_journal(run_dir, {"event": "revision_planned", "request_id": rid,
                                     "revision": req["revision"], "plan": r.get("plan"),
                                     "plan_sha256": r.get("plan_sha256") or "",
                                     "ticket_path": r.get("ticket_path") or "",
                                     "ticket_sha256": r.get("ticket_sha256") or ""})
                self._clarification_said(req, "planned", (
                    f"The Task Planner planned Revision {rev.shown_number(req['revision'])} "
                    "from your answer. "
                    "It is built from the candidate you reviewed; follow it on the original "
                    "run's Approve tab."))
        return self._start_revision_run(run_dir, rid)

    # ---- Clarification of unclear feedback (harness.record.revision) ---------
    #
    # Feedback that names nothing to change (revision.classify_feedback, no model), or that
    # the Task Planner's revision turn asks about (RevisionPlanOut.clarify), opens a
    # clarification conversation: a new conversation linked to the run, its conversation,
    # the candidate and the change request. The run's revision waits ("clarifying"); the
    # change request stays open and the candidate stays as it was. The person's answer goes,
    # with the feedback, to the run's own revision turn (the same request and revision
    # number). At most revision.MAX_QUESTIONS questions are asked; after that, or when the
    # person returns to the review, the request closes without changes ("withdrawn") and
    # the candidate is offered again. No model turn runs in the clarification conversation.

    # Asks the person question about request req of run_dir, in the request's clarification
    #   conversation (opened now when it has none), with run_dir's revision lock held; at the
    #   question limit the request closes without changes instead (_withdraw_locked).
    # Inputs: source is "haskap" (Haskap's own question, no model) or "planner"; answer is
    #   the person's answer that led to it ((text, request id)), saved before the question.
    # Returns: {"started": True, "phase": "clarifying", "revision", "clarification"}, or
    #   _withdraw_locked's answer.
    # Side effects: Saves the clarification conversation; records revision_clarifying.
    def _ask_to_clarify(self, run_dir: Path, req: dict, question: str, suggestions: list,
                        source: str, answer: tuple[str, str] | None = None) -> dict:
        from harness.decide import spec_session
        from harness.record import revision as rev

        rid = req["request_id"]
        c = req.get("clarification") or {}
        asked = int(c.get("asked") or 0)
        if asked >= rev.MAX_QUESTIONS:
            return self._withdraw_locked(run_dir, req, "unclear", answer=answer,
                                         said=rev.unclear_words())
        question = " ".join(str(question or "").split()) or rev.FIRST_QUESTION
        suggestions = [str(x) for x in suggestions or [] if str(x).strip()][:4]
        sid, created = c.get("session_id") or "", False
        with self._conv_lock:
            session = None
            if sid:
                try:
                    session = spec_session.load(self.tickets_root, sid)
                except spec_session.SessionError:
                    session = None
            if session is None:
                session = spec_session.find_by_request(self.tickets_root, f"clarify-{rid}") \
                    or self._new_clarification(run_dir, req)
                created = True
            cl = dict(session.clarification)
            if answer is not None and spec_session.turn_for_request(session, answer[1]) is None:
                spec_session.append(session, "human", answer[0], request_id=answer[1])
                cl["exchanges"] = [*(cl.get("exchanges") or []),
                                   {"question": cl.get("question", ""), "answer": answer[0]}]
            spec_session.append(session, "spec", question)
            cl.update(asked=asked + 1, state="open", question=question, suggestions=suggestions,
                      source=source, closed_why="")
            session.clarification = cl
            session.status = spec_session.OPEN
            spec_session.save(session, self.tickets_root)
            sid = session.session_id
        rev.append_journal(run_dir, {"event": "revision_clarifying", "request_id": rid,
                                     "session_id": sid, "question": question,
                                     "suggestions": suggestions, "source": source,
                                     "asked": asked + 1})
        if created:
            self._link_clarification(sid, run_dir, req)
        return {"started": True, "phase": "clarifying", "revision": req["revision"],
                "session_id": req.get("session_id") or "",
                "clarification": {"session_id": sid, "question": question,
                                  "suggestions": suggestions, "asked": asked + 1,
                                  "source": source}}

    # Returns: A new clarification conversation (not saved) for request req of run_dir: titled
    #   from the task ("Changes to ..."), on the run's repository and mode, linked to the
    #   run, its conversation, the candidate and the request; it never runs a model turn.
    def _new_clarification(self, run_dir: Path, req: dict):
        from harness.decide import spec_session
        from harness.decide.ticket_doc import _headline
        from harness.record import revision as rev

        orig_sid = req.get("session_id") or self._run_session(run_dir.name)
        orig = None
        if orig_sid:
            try:
                orig = spec_session.load(self.tickets_root, orig_sid)
            except spec_session.SessionError:
                orig = None
        facts = self._request_facts(run_dir, req["request_id"])
        problem = str((facts.get("task") or {}).get("problem") or "")
        title = rev.clarification_title(_headline(problem) if problem.strip() else "") \
            or rev.clarification_title(getattr(orig, "objective", "") or "")
        if not title:
            files = [x.get("path") for x in facts.get("changed_files") or [] if x.get("path")]
            title = (f"Changes to {files[0].rsplit('/', 1)[-1]}" if files
                     else "Changes to the reviewed candidate")
        cand = req.get("candidate") or {}
        return spec_session.Session(
            session_id=spec_session.new_session_id(), objective=title,
            repo_path=(getattr(orig, "repo_path", "") or self.recorded_repo(run_dir) or ""),
            mode=(getattr(orig, "mode", "") or self.conversation_mode("")),
            request_id=f"clarify-{req['request_id']}", status=spec_session.OPEN,
            clarification={"run_id": run_dir.name, "request_id": req["request_id"],
                           "revision": req["revision"], "conversation_id": orig_sid or "",
                           "candidate": {k: str(cand.get(k) or "")
                                         for k in ("candidate_id", "commit", "tree")},
                           "feedback": req["feedback"], "asked": 0, "state": "open",
                           "closed_why": "", "exchanges": []})

    # Links clarification conversation sid to the run and the run's conversation in the
    #   conversations store (harness.decide.conversations.relate): the relation, the project
    #   of the run's conversation (unless automatic grouping is off), and the title as an
    #   automatic one (a title the person gives later wins). Never raises.
    def _link_clarification(self, sid: str, run_dir: Path, req: dict) -> None:
        from harness.decide import conversations, spec_session

        try:
            session = spec_session.load(self.tickets_root, sid)
            origin = (session.clarification or {}).get("conversation_id") or run_dir.name
            conversations.relate(self.tickets_root, sid, relation="clarification",
                                 of_kind="run", of_id=run_dir.name, origin=origin,
                                 title=session.objective)
        except Exception as exc:  # noqa: BLE001 - a link for the sidebar; the session has it too
            print(f"the clarification conversation was not linked: {exc}", file=sys.stderr)

    # Returns: The latest facts recorded for request rid of run_dir ({} when none).
    @staticmethod
    def _request_facts(run_dir: Path, rid: str) -> dict:
        from harness.record import revision as rev

        try:
            rows = rev.read(run_dir)
        except ValueError:
            return {}
        return next((r.get("facts") for r in reversed(rows)
                     if r.get("event") in ("revision_requested", "revision_facts")
                     and r.get("request_id") == rid and r.get("facts")), None) or {}

    # Closes request req of run_dir without changes, with run_dir's revision lock held: why
    #   is "withdrawn" (the person returned to the review) or "unclear" (the answers still did
    #   not say what to change). The candidate is offered again; nothing else changes.
    # Inputs: answer is the person's last answer ((text, request id)), saved first; said is
    #   what the clarification conversation tells them.
    # Returns: {"started": False, "phase": "withdrawn", "revision", "why", "words"}.
    # Side effects: Records revision_withdrawn; closes the clarification conversation.
    def _withdraw_locked(self, run_dir: Path, req: dict, why: str, *,
                         answer: tuple[str, str] | None = None, said: str = "") -> dict:
        from harness.record import revision as rev

        words = {"withdrawn": "You returned to the review without changes.",
                 "unclear": "Your answers did not say what to change."}[why]
        rev.append_journal(run_dir, {"event": "revision_withdrawn", "request_id": req["request_id"],
                                     "why": why, "words": words})
        self._clarification_said(req, why, said or (
            "You returned to the review without changes. Nothing was changed: the candidate "
            "you reviewed is offered again on the original run's Approve tab."), answer=answer)
        return {"started": False, "phase": "withdrawn", "revision": req["revision"], "why": why,
                "words": words}

    # Closes the clarification of change request rid of run_dir without changes, when the
    #   person chose "Return to the review without changes" (here or on the run page).
    # Returns: (200, _withdraw_locked's answer); (409, {"kind": "not_clarifying", "error"}) when
    #   the request is not waiting for clarification (nothing is closed then).
    def withdraw_clarification(self, run_dir: Path, rid: str) -> tuple[int, dict]:
        from harness.record import revision as rev

        with rev.locked(run_dir):
            req = next((r for r in rev.requests(rev.read(run_dir)) if r["request_id"] == rid),
                       None)
            if req is None:
                return 404, {"started": False, "kind": "record",
                             "error": "No such change request."}
            if req["phase"] == "withdrawn":
                return 200, {"started": False, "phase": "withdrawn", "revision": req["revision"],
                             "why": req.get("kind") or "withdrawn", "duplicate": True,
                             "words": req.get("error") or ""}
            state = self._revision_state(run_dir, req)
            if state["phase"] != "clarifying":
                return 409, {"started": False, "kind": "not_clarifying",
                             "error": "This change request is not waiting for clarification: "
                                      + state["words"]}
            return 200, self._withdraw_locked(run_dir, req, "withdrawn")

    # Tells request req's clarification conversation (when it has one) how the request went
    #   on, as Haskap's message, and closes it; answer ((text, request id)) is the person's
    #   last answer, saved first when it is not yet. Never raises.
    def _clarification_said(self, req: dict, why: str, words: str, *,
                            answer: tuple[str, str] | None = None) -> None:
        from harness.decide import spec_session

        sid = (req.get("clarification") or {}).get("session_id") or ""
        if not sid:
            return
        try:
            with self._conv_lock:
                session = spec_session.load(self.tickets_root, sid)
                cl = dict(session.clarification or {})
                if cl.get("state") == "closed" and answer is None:
                    return
                if answer is not None and spec_session.turn_for_request(session, answer[1]) is None:
                    spec_session.append(session, "human", answer[0], request_id=answer[1])
                    cl["exchanges"] = [*(cl.get("exchanges") or []),
                                       {"question": cl.get("question", ""), "answer": answer[0]}]
                spec_session.append(session, "spec", words)
                cl.update(state="closed", closed_why=why)
                session.clarification = cl
                spec_session.save(session, self.tickets_root)
        except spec_session.SessionError as exc:
            print(f"the clarification conversation was not told: {exc}", file=sys.stderr)

    # After a decision on run_dir's candidate (an approval, a rejection): a change request
    #   that waited for clarification is closed by it, and its clarification conversation
    #   says so. Never raises.
    def _clarification_decided(self, run_dir: Path) -> None:
        from harness.record import revision as rev

        try:
            with rev.locked(run_dir):
                req = rev.latest(run_dir)
                if req is None or req["phase"] != "clarifying":
                    return
                v = self._revision_state(run_dir, req)
                if v["phase"] == "closed":
                    self._clarification_said(req, str(v.get("closed") or "closed"), v["words"])
        except Exception as exc:  # noqa: BLE001 - the conversation's view says it too
            print(f"the clarification conversation was not told: {exc}", file=sys.stderr)

    # Returns: True when request req's planning conversation holds a question the Task
    #   Planner asked that is not yet recorded in the run's journal.
    def _asked_unsent(self, req: dict) -> bool:
        from harness.decide import spec_session

        try:
            r = spec_session.load(self.tickets_root, req["session_id"]).revision or {}
        except spec_session.SessionError:
            return False
        return r.get("request_id") == req["request_id"] and r.get("state") == "clarify"

    # Takes the person's answer text (request id request_id) in clarification conversation
    #   sid. An answer that still names nothing to change (revision.classify_feedback, no
    #   model) gets one follow-up question, then closes the request without changes; any
    #   other answer goes, with the earlier feedback and questions, to the run's own revision
    #   turn (the same request and revision number; the usual limits, budget and Task Planner
    #   checks apply). A resent request id changes nothing.
    # Returns: (202, the conversation's view); (200, ... "duplicate"); 400 for an empty answer
    #   or files; 404 for an unknown conversation or run; 409 when the conversation is not
    #   waiting for an answer (the request closed, or its answer is with the Task Planner).
    def clarification_answer(self, sid: str, text: str, request_id: str,
                             attachments: tuple = ()) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.record import revision as rev

        try:
            run_id = str(spec_session.load(self.tickets_root, sid).clarification.get("run_id"))
        except spec_session.SessionError as exc:
            return 404, {"error": str(exc)}
        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return 404, {"error": f"The run this conversation is about ({run_id}) is not here.",
                         "kind": "record"}
        run_dir = found[1]
        text = str(text or "").strip()
        with rev.locked(run_dir):
            with self._conv_lock:
                session = spec_session.load(self.tickets_root, sid)
                cl = dict(session.clarification)
                if spec_session.turn_for_request(session, request_id) is not None:
                    return 200, {**self.session_view(session), "duplicate": True}
                if attachments:
                    return 400, {"error": "Files cannot be sent here. Answer in words.",
                                 "kind": "input"}
                if not text:
                    return 400, {"error": "The message is empty.", "kind": "input"}
                if cl.get("state") != "open":
                    return 409, {"error": ("Your answer is with the Task Planner of the original "
                                           "task." if cl.get("state") == "answered" else
                                           "This change request is closed, so an answer here "
                                           "would not be read."),
                                 "kind": "not_waiting", "session": self.session_view(session)}
            req = next((r for r in rev.requests(rev.read(run_dir))
                        if r["request_id"] == cl.get("request_id")), None)
            if req is None:
                return 404, {"error": "No such change request.", "kind": "record"}
            state = self._revision_state(run_dir, req)
            if state["phase"] != "clarifying":
                self._clarification_said(req, state.get("closed") or state["phase"],
                                         state["words"] + " Your answer was not used.",
                                         answer=(text, request_id))
                session = spec_session.load(self.tickets_root, sid)
                return 409, {"error": state["words"], "kind": "closed",
                             "session": self.session_view(session)}
            facts = self._request_facts(run_dir, req["request_id"])
            if rev.classify_feedback(text, facts)["kind"] in ("vague", "empty"):
                self._ask_to_clarify(run_dir, req, rev.follow_up_question(facts),
                                     rev.suggestions(facts), "haskap",
                                     answer=(text, request_id))
            else:
                exchanges = [*(cl.get("exchanges") or []),
                             {"question": cl.get("question", ""), "answer": text}]
                original = str(cl.get("feedback") or req["feedback"])
                combined = rev.with_answers(original, exchanges)
                rev.append_journal(run_dir, {"event": "revision_clarified",
                                             "request_id": req["request_id"], "answer": text,
                                             "feedback": combined})
                if facts:
                    # The facts again with the feedback the plan follows now, also for a
                    # planning that waits for a budget first.
                    rev.append_journal(run_dir, {"event": "revision_facts",
                                                 "request_id": req["request_id"],
                                                 "facts": {**facts, "feedback": combined}})
                with self._conv_lock:
                    session = spec_session.load(self.tickets_root, sid)
                    spec_session.append(session, "human", text, request_id=request_id)
                    cl = dict(session.clarification)
                    cl.update(exchanges=exchanges, state="answered")
                    session.clarification = cl
                    spec_session.save(session, self.tickets_root)
                req = next(r for r in rev.requests(rev.read(run_dir))
                           if r["request_id"] == req["request_id"])
                got = self._plan_again_locked(run_dir, run_id, req)
                if got.get("started"):
                    said = ("Thank you. Your answer and your earlier feedback went to the Task "
                            "Planner of the original task, which plans Revision "
                            f"{rev.shown_number(req['revision'])} now. The candidate you reviewed is kept as it was.")
                else:
                    said = ("Your answer is recorded with the change request, but the revision "
                            "did not start: " + str(got.get("error") or "").rstrip(".") + ". "
                            + str(got.get("recovery") or "Continue on the original run's "
                                                         "Approve tab.").strip())
                with self._conv_lock:
                    session = spec_session.load(self.tickets_root, sid)
                    spec_session.append(session, "spec", said)
                    spec_session.save(session, self.tickets_root)
        return 202, self.session_view(spec_session.load(self.tickets_root, sid))

    # Handles POST /api/session/<sid>/clarification: {"action": "return"} is "Return to the
    #   review without changes" (withdraw_clarification for the request the conversation is
    #   about).
    # Returns: (status, withdraw_clarification's answer with the conversation's "session");
    #   400 for another action; 404 for a conversation that is not a clarification.
    def clarification_action(self, sid: str, body: dict) -> tuple[int, dict]:
        from harness.decide import spec_session

        try:
            cl = spec_session.load(self.tickets_root, sid).clarification
        except spec_session.SessionError as exc:
            return 404, {"error": str(exc)}
        if not cl:
            return 404, {"error": "This conversation is not a clarification.", "kind": "record"}
        if str(body.get("action") or "") != "return":
            return 400, {"error": f"no action {body.get('action')!r}", "kind": "input"}
        found = reader.find_run([("live", self.runs_root)], str(cl.get("run_id") or ""))
        if found is None:
            return 404, {"error": "The run this conversation is about is not here.",
                         "kind": "record"}
        code, got = self.withdraw_clarification(found[1], str(cl.get("request_id") or ""))
        return code, {**got, "session": self.session_view(
            spec_session.load(self.tickets_root, sid))}

    # Builds the clarification part of conversation session's view: the request it is about
    #   ({"run_id", "request_id", "revision", "candidate", "feedback", "question",
    #   "suggestions", "asked", "state", "closed_why"}), the revision's phase and words as
    #   the run reads them now, the original conversation ({"id", "title"} or None), the
    #   links (original conversation, the candidate's Review and Files tabs, the Approve tab),
    #   the run's revision history ([{"revision", "feedback", "phase", "run_id",
    #   "requested_at", "current"}]) and whether an answer or a return is possible now.
    # Returns: The dict, or None for a conversation that is not a clarification.
    def clarification_view(self, session) -> dict | None:
        from harness.decide import spec_session
        from harness.record import revision as rev

        cl = dict(session.clarification or {})
        if not cl:
            return None
        run_id = str(cl.get("run_id") or "")
        out = {k: cl.get(k) for k in ("run_id", "request_id", "revision", "candidate", "feedback",
                                       "question", "suggestions", "asked", "state", "closed_why")}
        out.update(phase="", words="", original=None, history=[], can_answer=False,
                   can_return=False,
                   links={"conversation": "", "review": f"#run/{run_id}/review",
                          "files": f"#run/{run_id}/files", "approve": f"#run/{run_id}/approve"})
        orig = str(cl.get("conversation_id") or "")
        if orig:
            try:
                o = spec_session.header(self.tickets_root, orig)
                # Titled as the sidebar titles it (harness.ui.run_naming).
                from harness.ui import run_naming

                try:
                    said = run_naming.conversation_title(self, orig)
                except Exception:  # noqa: BLE001 - a title, never a reason the view fails
                    said = str(o.get("objective") or "")[:160]
                out["original"] = {"id": orig, "title": said}
                out["links"]["conversation"] = f"#session/{orig}"
            except spec_session.SessionError:
                pass
        found = reader.find_run([("live", self.runs_root)], run_id)
        if found is None:
            return out
        try:
            reqs = rev.requests(rev.read(found[1]))
        except ValueError:
            reqs = []
        for r in reqs:
            out["history"].append({"revision": r["revision"], "phase": r["phase"],
                                   "feedback": rev._clip(r["feedback"], 240),
                                   "run_id": r.get("run_id") or "",
                                   "requested_at": r.get("requested_at", ""),
                                   "current": r["request_id"] == cl.get("request_id")})
        mine = next((r for r in reqs if r["request_id"] == cl.get("request_id")), None)
        if mine is not None:
            v = self._revision_state(found[1], mine)
            out.update(phase=v["phase"], words=v["words"])
            waiting = v["phase"] == "clarifying" and cl.get("state") == "open"
            out.update(can_answer=waiting, can_return=waiting)
            if cl.get("state") == "open" and not waiting:
                # Closed on the run page (approved, or a later request) since it was asked.
                out["state"] = "closed"
        return out

    # Starts the revision run of request rid (planned, or not started for a reason that may
    #   pass now): `harness resume --revision rid` under a new run id, reserved in the journal
    #   (revision_started) before its process starts, once.
    # Returns: {"started": True, "phase": "revising", "run_id", "revision"} or {"started":
    #   False, "kind", "error", ...} (recorded as revision_not_started).
    # Side effects: Spawns the revision run under run control, against the repository the
    #   run was made from.
    def _start_revision_run(self, run_dir: Path, rid: str) -> dict:
        from harness.pipeline import new_run_id
        from harness.record import revision as rev

        with rev.locked(run_dir):
            rows = rev.read(run_dir)
            req = next((x for x in rev.requests(rows) if x["request_id"] == rid), None)
            if req is None or not req.get("plan"):
                return {"started": False, "kind": "record", "error": "No planned revision."}
            if req["phase"] == "started":
                return {**self._revision_answer(run_dir, req), "duplicate": True}
            closed = self._revision_closed(run_dir, rid)
            if closed:
                # Approved or rejected since: no revision run starts for it.
                rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                             "kind": "closed", "error": self._closed_words(closed)})
                return {"started": False, "kind": "closed", "revision": req["revision"],
                        "error": self._closed_words(closed)}
            blocked = working_copy.blocks_resume(self.config, run_dir)
            if blocked:
                rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": rid,
                                     "kind": "working_copy", "error": blocked.get("error", "")})
                return {**blocked, "revision": req["revision"]}
            approved = next((x for x in reversed(rows) if x.get("event") == "revision_budget"
                             and x.get("request_id") == rid), None)
            new_id = new_run_id()
            # Starting from its revision_started on, until its process is in started: a
            # reader in between sees it starting, never ended (_revision_run_state).
            with self._lock:
                self._revisions_starting.add(new_id)
            rev.append_journal(run_dir, {"event": "revision_started", "request_id": rid,
                                 "revision": req["revision"], "run_id": new_id})
        try:
            extra = (["--request-limit", str(int(approved["request_limit"]))]
                     + (["--approve-larger-budget"] if approved.get("approve_larger_budget")
                        else [])
                     if approved else [])
            argv = self.cli_argv("resume", "--new-run-id", new_id, "--revision", rid, *extra,
                                 "--", run_dir.name, mode="", repo=self.recorded_repo(run_dir))
            try:
                proc, tail = self._spawn_controlled(new_id, argv, "resume")
            except Exception as exc:  # noqa: BLE001 - recorded: the candidate stays as it was
                with rev.locked(run_dir):
                    rev.append_journal(run_dir, {"event": "revision_not_started",
                                                 "request_id": rid, "kind": "failed",
                                                 "error": f"{type(exc).__name__}: {exc}"})
                return {"started": False, "kind": "failed", "revision": req["revision"],
                        "error": f"The revision run could not start: {exc}"}
            with self._lock:
                self.started[new_id] = StartedRun(run_id=new_id, process=proc, stderr=tail)
        finally:
            with self._lock:
                self._revisions_starting.discard(new_id)
        # The run revised's publication journal points at its revision
        # (harness.github.stages, where it provides it).
        try:
            from harness.github import stages as _stages

            note = getattr(_stages, "note_revision", None)
            if note is not None:
                note(run_dir.name, revision_run_id=new_id)
        except Exception:  # noqa: BLE001,S110 - a pointer; the journal above is the record
            pass
        return {"started": True, "phase": "revising", "run_id": new_id,
                "revision": req["revision"], "session_id": req["session_id"]}

    # ---- Library and storage (harness.record.library) ----------------------

    def library_answer(self, query) -> dict:
        from harness.ui import library_view

        return library_view.answer(self, search=str((query or {}).get("search") or ""),
                                   sort=str((query or {}).get("sort") or "recent"))

    def library_delete(self, body: dict) -> dict:
        from harness.ui import library_view

        return library_view.delete(self, body)

    def library_storage(self, body: dict | None = None) -> dict:
        from harness.ui import library_view

        if body is not None:
            return library_view.save_limit(body)
        return library_view.summary(self)

    def library_retry(self, run_id: str, body: dict) -> dict:
        from harness.ui import library_view

        return library_view.retry(self, run_id, body)

    # ---- Compute resources (harness.compute) --------------------------------

    def compute_answer(self) -> dict:
        from harness.compute import resources, settings

        return {"resources": resources.list_resources(settings.defaults())}

    def compute_action(self, resource_id: str, action: str, body: dict) -> dict:
        from harness.compute import resources, settings
        from harness.runtime import exec_hosts

        try:
            if action == "save":
                if resource_id != "local":
                    return {"ok": False, "error": "Only This PC has editable per-run limits."}
                settings.save_defaults(body)
            elif action == "check":
                resources.check_now(resource_id, limits=settings.defaults(),
                                    forbidden_roots=exec_hosts.agent_roots(self.config))
            elif action == "remove":
                if resource_id == "local":
                    return {"ok": False, "error": "This PC is always present."}
                exec_hosts.forget(resource_id)
            else:
                return {"ok": False, "error": "Choose save, check or remove."}
        except (TypeError, ValueError, OSError, exec_hosts.HostError) as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "resources": resources.list_resources(settings.defaults())}

    # ---- Execution hosts (harness.runtime.exec_hosts) ----------------------

    # Returns the execution hosts for the page: this computer (busy while a run this UI
    # started is going), every registered SSH host with which of needs it lacks, the setup
    # text, and which agent profiles use each capability.
    def hosts(self, needs: list[str] = ()) -> dict:
        from harness.runtime import exec_hosts

        with self._lock:
            busy = any(r.process.poll() is None for r in self.started.values())
        out = [exec_hosts.local(list(needs), busy=busy)]
        out += [exec_hosts.describe(h) for h in exec_hosts.load()]
        for h in out[1:]:
            h["missing"] = [n for n in needs if n not in h["capabilities"]] if h["capabilities"] else []
        from harness import catalog as cat_mod

        uses: dict[str, list[str]] = {}
        for p in cat_mod.catalog().profiles.values():
            for need in sorted(p.exec.host_needs):
                uses.setdefault(need, []).append(p.name)
        return {"hosts": out, "needs": list(needs), "setup": exec_hosts.SETUP, "uses": uses}

    # Applies "add", "trust", "rescan", "test" or "remove" to an SSH execution host, each
    # recorded by harness.runtime.exec_hosts (adding, rescanning and testing refuse a key
    # file in the agents' roots).
    # Returns: {"ok": True, "host"} or {"ok": False, "error"}.
    def host_action(self, hid: str, action: str, body: dict) -> dict:
        from harness.runtime import exec_hosts

        try:
            if action == "add":
                port = body.get("port", 22)
                return {"ok": True, "host": exec_hosts.add(
                    str(body.get("label") or ""), str(body.get("host") or "").strip(),
                    int(port) if str(port).isdigit() else -1, str(body.get("user") or "").strip(),
                    str(body.get("key_path") or ""),
                    forbidden_roots=exec_hosts.agent_roots(self.config))}
            if action == "trust":
                return {"ok": True, "host": exec_hosts.trust(hid, [str(f) for f in
                                                                 body.get("fingerprints") or []])}
            # The key file is checked again before each use, against the same roots.
            if action == "rescan":
                return {"ok": True, "host": exec_hosts.rescan(
                    hid, forbidden_roots=exec_hosts.agent_roots(self.config))}
            if action == "test":
                needs = [str(n) for n in body.get("needs") or []]
                return {"ok": True, "host": exec_hosts.test(
                    hid, needs, forbidden_roots=exec_hosts.agent_roots(self.config))}
            if action == "remove":
                exec_hosts.forget(hid)
                return {"ok": True}
        except exec_hosts.HostError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": f"no action {action!r}"}

    # ---- Providers (harness.runtime.provider_keys) ------------------------
    #
    # Keys are saved, deleted and checked by the module that owns them; this
    # process never returns one, logs one or passes one to a child.

    # Answers GET /api/providers: what the Model providers page shows, from local records
    # only (no request, no quota; harness.providers.connections builds each route entry):
    # {"cards", "providers" (the same entries flat), "permits" (each route's Use this
    # connection switch), "running" (runs and turns this UI is running)}. Each route carries
    # its web search line (search_view.card) and, for ChatGPT, can_connect (local only). No
    # variable name, key location, runtime version or claim that a model was tested. Keys
    # are saved, deleted and checked by harness.runtime.provider_keys; this process never
    # returns, logs or passes one to a child.
    def providers(self, local: bool = True) -> dict:
        from harness.providers import accounts, connections

        with self._lock:
            running = sum(1 for r in self.started.values() if r.process.poll() is None)
            turns = len(self._turns)
        rts = accounts.routes(cwd=Path.cwd())
        shown = connections.cards(rts, cwd=Path.cwd())
        from harness.ui import search_view

        for card in shown:
            for r in card["routes"]:
                if r["id"] == "chatgpt":
                    r["can_connect"] = local
                # Its web search, from the one search record (harness.ui.search_view).
                r["search"] = search_view.card(r["id"], rts)
        return {"cards": shown,
                "providers": [r for card in shown for r in card["routes"]],
                "permits": accounts.permissions(),
                "running": {"runs": running, "turns": turns}}

    # Returns one route entry as providers() shows it, or None for an unknown route.
    def route_view(self, pid: str) -> dict | None:
        from harness.providers import accounts, connections

        rts = accounts.routes(cwd=Path.cwd())
        r = rts.get(pid)
        return (connections.route_entry(r, rts, cwd=Path.cwd())
                if r is not None else None)

    # Handles POST /api/providers/<route>/try-again: a person's deliberate retry of a
    # connection at a usage limit that came with no reset time. Nothing is sent: the route
    # may take exactly one real attempt (its next call) through accounts.grant_retry, which
    # also keeps the pause after repeated refusals. "session" or "profile" in the body name
    # the agent chain the retry is for; a connection not in that chain is refused.
    # Returns: (200 or 409, {"ok", "granted", "error", "limit", "route"}); 404 for an
    #   unknown session or profile.
    def limit_try_again(self, pid: str, body: dict) -> tuple[int, dict]:
        from harness.providers import accounts
        from harness.runtime import agent_profiles as ap

        chain: list[str] | None = None
        if body.get("session"):
            from harness.agents import spec as spec_mod
            from harness.decide import spec_session

            try:
                session = spec_session.load(self.tickets_root, str(body["session"]))
            except spec_session.SessionError as exc:
                return 404, {"ok": False, "error": str(exc)}
            chain = [e["route"] for e in spec_mod.planner_chain(session)]
        elif body.get("profile"):
            pid_ = str(body["profile"])
            if pid_ not in ap.BY_ID:
                return 404, {"ok": False, "error": f"no agent profile {pid_!r}"}
            cfg = ap.get(pid_)
            chain = [e["route"] for e in (cfg.chain() if cfg else [])]
        if chain is not None and pid not in chain:
            return 409, {"ok": False, "granted": False, "limit": accounts.limit_of(pid),
                         "error": "That connection is not in this agent's chain, so trying it "
                                  "again would change nothing here."}
        # ``model``: an API key's refusal of that one model (``api_limits``).
        got = accounts.grant_retry(pid, model=str(body.get("model") or ""))
        return (200 if got["ok"] else 409), {**got, "route": self.route_view(pid)}

    # Returns the plans a failed turn stopped on, each with its limit as accounts.limit_state
    # reads it now (not as recorded when the turn failed), for Try again or when it returns.
    def limit_help(self, op: dict) -> list[dict]:
        from harness import providers
        from harness.providers import accounts

        out = []
        # (a turn's recorded stop is flattened into the operation: ``STOP_FIELDS``)
        for e in op.get("entries") or (op.get("stop") or {}).get("entries") or []:
            a = providers.adapter(str(e.get("route") or ""))
            if a is None or a.id not in accounts.LIMIT_ROUTES or any(
                    r["route"] == a.id for r in out):
                continue
            st = accounts.limit_of(a.id)
            out.append({"route": a.id, "name": a.name, "limit": st,
                        "reason": accounts.limit_reason(a, st) if st["limited"] else ""})
        return out

    # Handles POST /api/providers/<route>/quota (refresh, a provider read) and .../tier
    # ({"tier"}), through harness.providers.quota; nothing is read for a connection that is
    # not connected, turned off, disconnected or restricted (quota's own refusal).
    # Returns: (200, {"ok", "error"?, "quota", "route", "deduplicated"?}).
    def quota_action(self, pid: str, action: str, body: dict) -> tuple[int, dict]:
        from harness.providers import quota

        error, dedup = "", None
        try:
            if action == "quota":
                dedup = bool(quota.refresh(pid, cwd=Path.cwd()).get("deduplicated"))
            else:
                quota.set_tier(pid, str(body.get("tier") or ""), cwd=Path.cwd())
        except quota.QuotaError as exc:
            error = str(exc)
        out = {"ok": not error, "quota": quota.view(pid, cwd=Path.cwd()) if pid in quota.ROUTES
               else None, "route": self.route_view(pid)}
        if dedup is not None:
            out["deduplicated"] = dedup
        if error:
            out["error"] = error
        return 200, out

    # Returns the Kimi sign-in as the page shows it: the account (never a token or a user
    # id), a sign-in in progress, and where to approve it.
    def kimi_signin_view(self) -> dict:
        from harness.subscription import kimi_signin

        attempt = kimi_signin.view()
        public = {k: v for k, v in kimi_signin.public().items()
                  if k not in ("verified", "models_checked_at", "models")}
        return {**public, "attempt": attempt if attempt.get("status") == "pending" else None,
                "devices_url": kimi_signin.DEVICES_HELP, "console_url": kimi_signin.CONSOLE_URL}

    # Handles Kimi Code actions: sign-in with Continue with Kimi through Haskap's own Kimi
    # Code CLI server (harness.subscription.kimi_signin: signin/start, cancel, disconnect,
    # models) and the usage refresh (the shared bounded read, harness.providers.quota).
    # The server's token and the sign-in's credential stay on this computer; nothing here
    # returns them.
    # Returns: {"ok", ..., "signin"} for sign-in actions (a ServerError as ok False with its
    #   code); {"ok", Kimi usage fields, "error"?} otherwise.
    def kimi_code_action(self, action: str, body: dict) -> dict:
        from harness.providers import accounts
        from harness.providers import kimi_usage as ku
        from harness.subscription import kimi_server, kimi_signin

        if action.startswith("signin/"):
            try:
                if action == "signin/start":
                    out = kimi_signin.start(str(body.get("region") or "global"))
                elif action == "signin/cancel":
                    out = kimi_signin.cancel()
                elif action == "signin/disconnect":
                    out = accounts.disconnect("kimi-code")
                    if not out.get("removed"):
                        return {"ok": False, "error": out.get("error") or "Not signed out.",
                                "signin": self.kimi_signin_view()}
                elif action == "signin/models":
                    out = {"models": kimi_signin.refresh_models()}
                else:
                    return {"ok": False, "error": "no such action"}
            except kimi_server.ServerError as exc:
                return {"ok": False, "error": str(exc), "code": exc.code,
                        "detail": exc.detail[:20], "signin": self.kimi_signin_view()}
            return {"ok": True, **out, "signin": self.kimi_signin_view()}
        error = ""
        try:
            if action == "usage/refresh":
                # The one shared, bounded read (harness.providers.quota).
                from harness.providers import quota

                try:
                    quota.refresh("kimi-code", cwd=Path.cwd())
                except quota.QuotaError as exc:
                    raise ku.UsageError(exc.code, str(exc)) from None
        except ku.UsageError as exc:
            error = str(exc)
        from harness.providers import connections

        out = {"ok": not error,
               **connections.kimi_usage(cwd=Path.cwd())}
        if error:
            out["error"] = error
        return out

    # Returns Sign in with Claude as the page shows it: the account Claude Code reported
    # (never a token), a sign-in in progress, the usage settings URL, and, where relaying the
    # sign-in through Haskap's page is restricted, why and the terminal command to run instead.
    def claude_signin_view(self) -> dict:
        from harness.subscription import claude_signin

        public = {k: v for k, v in claude_signin.public().items()
                  if k not in ("verified", "checked_at", "auth_method")}
        out = {**public, "attempt": claude_signin.view(), "usage_url": claude_signin.USAGE_URL}
        if why := claude_signin.relay_refusal():
            # Sign-in is Claude Code's own, in a terminal on the execution
            # computer (docs/providers-policy.md#claude-sign-in-relayed-through-haskaps-page):
            # the page shows the command.
            out.update(relay=False, relay_reason=why, terminal=claude_signin.terminal_command(),
                       terminal_where=claude_signin.terminal_where())
        return out

    # Handles Sign in with Claude (harness.subscription.claude_signin): "signin/start" starts
    # Claude Code's own "claude auth login" where relaying is allowed (where it is
    # restricted nothing starts); "signin/code" passes the code Anthropic's page shows to
    # Claude Code's input and nowhere else; also signin/cancel, signin/disconnect and
    # signin/status.
    # Returns: {"ok", ..., "signin"}.
    # Side effects: After a code or status without error, fills empty agent-profile defaults.
    def claude_code_action(self, action: str, body: dict) -> dict:
        from harness.providers import accounts
        from harness.subscription import claude_code, claude_signin

        try:
            if action == "signin/start":
                out = claude_signin.start()
            elif action == "signin/code":
                code = body.get("code")
                out = claude_signin.submit(code if isinstance(code, str) else "")
                del code
            elif action == "signin/cancel":
                out = claude_signin.cancel()
            elif action == "signin/disconnect":
                out = accounts.disconnect("claude-code")
                if not out.get("removed"):
                    return {"ok": False, "error": out.get("error") or "Not signed out.",
                            "signin": self.claude_signin_view()}
            elif action == "signin/status":
                out = claude_signin.status()
            else:
                return {"ok": False, "error": "no such action"}
        except claude_code.Unavailable as exc:
            return {"ok": False, "error": str(exc), "signin": self.claude_signin_view()}
        if action in ("signin/code", "signin/status") and not out.get("error"):
            self.fill_profile_defaults()
        return {"ok": not out.get("error"), **out, "signin": self.claude_signin_view()}

    # Returns the Claude sign-in in progress, polled by the page.
    # Side effects: Fills empty agent profiles from new connections (fill_profile_defaults).
    def claude_signin_attempt(self) -> dict:
        from harness.subscription import claude_signin

        self.fill_profile_defaults()
        return {**claude_signin.view(), "signin": self.claude_signin_view()}

    # Returns one Kimi sign-in attempt as the page polls it.
    # Side effects: Once it is no longer pending, fills empty agent profiles.
    def kimi_signin_attempt(self, attempt_id: str) -> dict:
        from harness.subscription import kimi_signin

        out = kimi_signin.poll(attempt_id)
        if out.get("status") != "pending":
            self.fill_profile_defaults()
        return {**out, "signin": self.kimi_signin_view()} if out.get("status") != "pending" else out

    # Saves or replaces a route's key (harness.runtime.provider_keys.save) with the region
    # it was made on and its account identifiers (body "region", "ids"; "shared" when the
    # person confirmed a key already saved for the sibling route). Sends nothing to the
    # provider and ends the route's disconnection.
    # Returns: {"ok": True, "route", "provider"}, or {"ok": False, "error", "confirm":
    #   "shared"?} when refused.
    # Side effects: Writes the key file; fills empty agent-profile defaults.
    def provider_save(self, pid: str, key: str, body: dict | None = None) -> dict:
        from harness.runtime import provider_keys as pk

        body = body or {}
        ids = body.get("ids") if isinstance(body.get("ids"), dict) else None
        try:
            pk.save(pid, key, region=str(body.get("region") or "") or None, ids=ids,
                    shared=body.get("shared") is True)
        except pk.SharedKey as exc:
            return {"ok": False, "error": str(exc), "confirm": "shared"}
        except pk.KeyError_ as exc:
            return {"ok": False, "error": str(exc)}
        self.fill_profile_defaults()
        view = self.route_view(pid)
        return {"ok": True, "route": view, "provider": view}

    # Sets up the Local model connection (harness.providers.local_models) from Settings: the
    # server's ``address`` and ``models`` (a list, or one name a line), and its ``key`` only
    # when the server was started with one (saved in the key store; never returned). The
    # server is then asked for its model list (GET <address>/models, no model called).
    # Returns: {"ok", "check": what the server listed, "route", "provider"} or
    #   {"ok": False, "error"}.
    def local_setup(self, body: dict) -> dict:
        from harness.providers import accounts, local_models
        from harness.runtime import provider_keys as pk

        models = body.get("models")
        if isinstance(models, str):
            models = [m for m in models.replace(",", "\n").splitlines()]
        try:
            setup = local_models.save(str(body.get("address") or ""), models or ())
        except local_models.LocalModelError as exc:
            return {"ok": False, "error": str(exc)}
        key = str(body.get("key") or "")
        if key:
            try:
                pk.save(local_models.ADAPTER, key)
            except pk.KeyError_ as exc:
                return {"ok": False, "error": str(exc)}
        else:
            accounts.clear_disconnected(local_models.ADAPTER)
        check = local_models.check(setup.address, setup.models,
                                   key=key or pk.effective_key(local_models.ADAPTER)[0])
        view = self.route_view(local_models.ADAPTER)
        return {"ok": True, "check": check, "route": view, "provider": view}

    # Asks the saved local model server for its model list (no model called).
    # Returns: {"ok", "check", "route"}.
    def local_check(self) -> dict:
        from harness.providers import local_models

        check = local_models.check()
        return {"ok": check["ok"], "check": check,
                "route": self.route_view(local_models.ADAPTER)}

    # Disconnects one route (harness.providers.accounts.disconnect): the saved key, or the
    # runtime's own sign-out; no other route changes.
    # Returns: {"ok", ..., "route", "provider"}.
    def provider_disconnect(self, pid: str) -> dict:
        from harness.providers import accounts

        try:
            out = accounts.disconnect(pid)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        view = self.route_view(pid)
        return {"ok": bool(out["removed"]), **out, "route": view, "provider": view}

    # Refreshes a route's model list from the provider where it documents one (free: no
    # tokens, no inference); a route with no such list sends nothing.
    # Returns: {"ok", ..., "route"} or {"ok": False, "error"}.
    def provider_models(self, pid: str) -> dict:
        from harness.providers import accounts

        try:
            out = accounts.refresh_models(pid, cwd=Path.cwd())
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - a sign-in the provider refused, an unreachable CLI
            return {"ok": False, "error": str(exc)[:300], "route": self.route_view(pid)}
        return {"ok": True, **out, "route": self.route_view(pid)}

    # ---- Agent profiles (harness.runtime.agent_profiles) ------------------
    #
    # ``GET /api/agent-profiles`` -> ``{"profiles": [view], "groups": [name],
    # "connections": [{id, name, card, kind: "subscription"|"api", connected,
    # usable, status}]}``. A view is ``agent_profiles.view``: ``{id, name,
    # purpose, role, needs, lead, helper, children, group, saved:
    # {primary, backups, saved_at} | None, chain: [{slot, route, model,
    # available, reason, kind}]}``. Every profile starts with ``saved: None``
    # and nothing ever fills one: only ``PUT`` does, with the person's own
    # choices. A saved choice that later becomes unavailable stays, and its
    # chain entry says why.
    #
    # ``GET /api/agent-profiles/<id>/options`` -> ``{"options": [{route, model,
    # name, route_name, route_kind, family, available, state, kind,
    # incompatible, reason}]}``: every model on every connection, the usable
    # first, each unusable one with one short reason.
    #
    # ``PUT /api/agent-profiles/<id>`` ``{"primary": {route, model},
    # "backups": [{route, model}, ...]}`` -> ``200 {"ok": true, "profile":
    # view}``, or ``422 {"ok": false, "error", "problems": [{slot, message}]}``
    # with nothing written. ``DELETE`` clears the profile (``{"ok": true,
    # "profile": view}``). Saving authorises no spending.

    # Answers GET /api/agent-profiles: {"profiles" (agent_profiles.views, each with effective agent
    # settings, declared defaults, raw saved traits, web search and context management), "groups",
    # "connections", "positions", "setting_choices"}.
    # Every profile starts unsaved and only the person's own PUT fills one; a saved choice
    # that later becomes unavailable stays, and its chain entry says why.
    def agent_profiles(self) -> dict:
        from harness.providers import accounts, connections
        from harness.runtime import agent_profiles

        rts = accounts.routes()
        views = agent_profiles.views(rts=rts)
        groups: list[str] = []
        for v in views:
            if v["group"] not in groups:
                groups.append(v["group"])
        # Each profile's Web search (Auto, On, Off), kept apart from its models
        # (harness.runtime.search_settings), and whether its role has web tools.
        from harness.runtime import search_settings
        from harness.ui import search_settings_view

        web, capable = search_settings.current(), search_settings_view.capable_profiles()
        from harness.catalog import custom

        for v in views:
            pid = v["id"]
            v["web_search"] = {"mode": web.mode_of(pid), "saved": pid in web.profiles,
                               "default": search_settings.role_default(pid),
                               "capable": pid in capable}
            default_id = agent_profiles.base_of(pid) if v["custom"] else pid
            v["setting_defaults"] = {
                "web_search": search_settings.role_default(default_id),
                **{key: search_settings.declared_trait(default_id, key)
                   for key in search_settings.PROFILE_TRAITS}}
            own = custom.get(pid) if v["custom"] else None
            raw = {key: (getattr(own, key, "") if own is not None else
                         (web.profile_settings.get(pid) or {}).get(key, ""))
                   for key in search_settings.PROFILE_TRAITS}
            v["profile_settings"] = raw
            v.update(raw)
        # Each profile's Context management (Auto, Favor quality, Conserve
        # usage), kept apart from its models too, and what it means for each
        # model of its saved chain (harness.runtime.context_strategy).
        from harness.runtime import context_strategy

        ctx = context_strategy.current()
        for v in views:
            sv = v.get("saved") or {}
            chain = [x for x in [sv.get("primary"), *(sv.get("backups") or [])] if x]
            v["context_management"] = context_strategy.profile_view(v["id"], chain, ctx)
        from harness.catalog import agent_settings

        return {"profiles": views, "groups": groups, "connections": connections.connections(rts),
                "setting_choices": agent_settings.declarations(),
                # Every chain's positions: a primary and up to five backups.
                "positions": agent_profiles.POSITIONS,
                # The person's "spread reviewers across connections" choice; the page shows the
                # switch only when two or more connections are usable (reviewers can then differ).
                "spread_reviewers": agent_profiles.spread_reviewers()}

    # Answers GET /api/agent-profiles/<id>/options: every model on every connection, usable
    # first, each unusable one with a reason, and the saved chain's entry used now.
    # Returns: (200, {"options", "effective"}), or (404, error) for an unknown profile.
    def agent_profile_options(self, profile_id: str) -> tuple[int, dict]:
        from harness.providers import availability
        from harness.runtime import agent_profiles

        if profile_id not in agent_profiles.BY_ID:
            return 404, {"ok": False, "error": f"no agent profile {profile_id!r}"}
        from harness.providers import accounts

        rts = accounts.routes()
        # ``effective``: the saved chain's entry used now (``availability.effective``),
        # None with nothing saved or nothing eligible.
        return 200, {"options": availability.options(profile_id, rts=rts),
                     "effective": agent_profiles.view(profile_id, rts=rts)["effective"]}

    # Answers PUT /api/agent-profiles/<id>: saves the person's primary and backups through
    # agent_profiles.save after its checks. Saving authorises no spending.
    # Returns: (200, {"ok": True, "profile"}); (422, {"ok": False, "error", "problems"})
    #   with nothing written; (404, ...) for an unknown profile.
    def agent_profile_save(self, profile_id: str, body: dict) -> tuple[int, dict]:
        from harness.runtime import agent_profiles

        if profile_id not in agent_profiles.BY_ID:
            return 404, {"ok": False, "error": f"no agent profile {profile_id!r}"}
        backups = body.get("backups")
        if backups is None:
            backups = []
        if not isinstance(backups, list) or not isinstance(body.get("primary"), dict) or \
                not all(isinstance(b, dict) for b in backups):
            problems = [{"slot": "primary", "message": "Choose a primary model."}]
            return 422, {"ok": False, "error": problems[0]["message"], "problems": problems}
        try:
            agent_profiles.save(profile_id, body["primary"], backups)
        except agent_profiles.SelectionRefused as exc:
            return 422, {"ok": False, "error": str(exc), "problems": exc.problems}
        return 200, {"ok": True, "profile": agent_profiles.view(profile_id)}

    # Answers DELETE /api/agent-profiles/<id>: clears the profile.
    # Returns: (200, {"ok": True, "profile"}), or (404, ...) for an unknown profile.
    def agent_profile_clear(self, profile_id: str) -> tuple[int, dict]:
        from harness.runtime import agent_profiles

        if profile_id not in agent_profiles.BY_ID:
            return 404, {"ok": False, "error": f"no agent profile {profile_id!r}"}
        agent_profiles.clear(profile_id)
        return 200, {"ok": True, "profile": agent_profiles.view(profile_id)}

    # Duplicates a profile as a custom agent. A built-in copy keeps its source's effective
    # Communication and Interrupts, including saved overrides, rather than only its defaults.
    def agent_profile_duplicate(self, profile_id: str) -> tuple[int, dict]:
        from harness.catalog import custom
        from harness.runtime import agent_profiles, search_settings
        from harness.ui import custom_routes

        try:
            agent = custom.duplicate(profile_id)
            definition = agent_profiles.BY_ID.get(profile_id)
            if definition is not None and not definition.custom:
                settings = search_settings.current()
                agent = custom.update(agent.id, {
                    key: settings.trait_of(profile_id, key)
                    for key in search_settings.PROFILE_TRAITS})
        except KeyError:
            return 404, {"ok": False, "error": "not found"}
        except custom.AgentRefused as exc:
            return 422, {"ok": False, "problems": list(exc.problems or [])}
        return 200, {"ok": True, "agent": custom_routes._agent_view(self, agent.id)}

    # ---- Default setup (harness.runtime.profile_defaults) -----------------
    #
    # ``GET /api/profile-defaults`` (``include``, ``skip``) -> ``{"proposal": the
    # recommended setup for every profile (recommend's shape, each agent with its
    # ``action``: fill, update, keep, same, none), "changes", "kept",
    # "digest", "lines", "backups": [{name, taken_at, reason, changed,
    # profiles}], "notice": the one line after an automatic fill}``.
    # ``POST /api/profile-defaults/apply`` ``{"digest": the preview's,
    # "include": [customised profiles to replace too]}`` backs the saved
    # profiles up, then applies what the preview showed (``{"ok", "backup",
    # "changed", "kept"}``; 409 ``stale`` when it no longer matches);
    # ``POST /api/profile-defaults/restore`` ``{"backup": name}`` puts a
    # backup back (the profiles before it are backed up too).
    # ``POST /api/profile-defaults/notice-seen`` ``{"at": notice_at}`` marks
    # the notice shown, so it is said once.

    # Answers GET /api/profile-defaults: the recommended setup for every profile with each
    # agent's action, the changes, kept profiles, digest, lines, backups, notice, each
    # connection's last model-list refresh ("catalog") and the listed models Haskap does not
    # support yet (profile_defaults.summary). Finished runs not yet in the local model evidence
    # are counted first, within a short time budget (model_evidence.scan).
    def profile_defaults(self, include=(), skip=()) -> dict:
        from harness.runtime import profile_defaults

        out = profile_defaults.summary(include=include, skip=skip, runs_roots=[self.runs_root])
        return {"ok": True, **out}

    # Answers POST /api/catalog/refresh ``{"why": "user"|"expiry"|"connect"|"runtime",
    # "routes": [ids]?}``: refreshes what the connections offer from supported discovery only
    # (harness.providers.catalog_refresh: model-list reads, local compatibility checks; never
    # an inference request, never a switch or a profile).
    # Returns: (200, {"ok": True, **refresh's answer}); 400 for an unknown why.
    def catalog_refresh(self, body: dict) -> tuple[int, dict]:
        from harness.providers import catalog_refresh

        body = body if isinstance(body, dict) else {}
        why = body.get("why") if isinstance(body.get("why"), str) else "user"
        routes = body.get("routes")
        routes = [r for r in routes if isinstance(r, str)] if isinstance(routes, list) else None
        try:
            out = catalog_refresh.refresh(routes, why=why)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 200, {"ok": True, **out}

    # Answers POST /api/run-suggestions ``{"session": sid, "agents": [{"id", "profile",
    # "chain": [{"route", "model"}]}]}``: for this run only, a better suited chain for each agent
    # whose work this task changes (profile_defaults.suggest_for_run with the task's
    # requirements from the session's recommendation; never a paid API entry). Reads local
    # records only; writes nothing and sends nothing.
    # Returns: (200, {"ok": True, "suggestions": {agent id: {"chain", "why", "kind"}}}); {}
    #   suggestions when the task has no requirements; 404 for an unknown session.
    def run_suggestions(self, body: dict) -> tuple[int, dict]:
        from harness.decide import spec_session
        from harness.runtime import profile_defaults

        body = body if isinstance(body, dict) else {}
        try:
            session = spec_session.load(self.tickets_root, str(body.get("session") or ""))
        except spec_session.SessionError as exc:
            return 404, {"ok": False, "error": str(exc)}
        rec = session.recommendation or {}
        seats = [x for x in body.get("agents") or () if isinstance(x, dict)][:64]
        # Suggestions choose models; the separate Start/allowance approval is
        # still required before any API-billed request can be sent.
        got = profile_defaults.suggest_for_run(seats, rec.get("requirements"), allow_api=True)
        return 200, {"ok": True, "suggestions": got}

    # Applies the previewed default setup ("apply", only with the preview's digest, plus the
    # customised profiles ticked to replace and the changes unticked), or restores a backup
    # (any other action). profile_defaults backs the saved profiles up first.
    # Returns: (200, {"ok": True, ...}); 400 without a digest; 409 when refused or stale
    #   (the preview no longer matches); 404 for an unknown backup.
    def profile_defaults_action(self, action: str, body: dict) -> tuple[int, dict]:
        from harness.runtime import agent_profiles, profile_defaults

        if action == "apply":
            # Applied as previewed: ``digest`` is the preview's, ``include``
            # the customised profiles the owner ticked to replace too.
            body = body if isinstance(body, dict) else {}
            include = [str(x) for x in body.get("include") or () if isinstance(x, str)]
            # ``skip``: the changes the owner unticked in the preview.
            skip = [str(x) for x in body.get("skip") or () if isinstance(x, str)]
            expected = body.get("digest") if isinstance(body.get("digest"), str) else None
            if not expected:
                # Never applied unseen: the page shows the preview first.
                return 400, {"ok": False, "error": "Preview the recommended setup first."}
            try:
                out = profile_defaults.apply(by="ui", include=include, skip=skip, expected=expected)
            except agent_profiles.SelectionRefused as exc:
                return 409, {"ok": False, "error": str(exc), "problems": exc.problems}
            except profile_defaults.PreviewChanged as exc:
                return 409, {"ok": False, "error": str(exc), "stale": True}
            return 200, {"ok": True, "backup": out["backup"], "changed": len(out["changes"]),
                         "kept": len(out["kept"]) - len(out["unknown"]),
                         "unknown": len(out["unknown"]), "gaps": out["proposal"]["gaps"]}
        name = body.get("backup") if isinstance(body, dict) else None
        try:
            out = profile_defaults.restore(name if isinstance(name, str) else "", by="ui")
        except profile_defaults.RestoreError as exc:
            return 404, {"ok": False, "error": str(exc)}
        return 200, {"ok": True, "restored": out["restored"], "backup": out["backup"],
                     "changed": len(out["changes"])}

    # Fills the agent profiles that are still empty after a new connection
    # (profile_defaults.fill_new_connections; never a saved choice). A failure is printed
    # to stderr, never raised: the connection itself succeeded.
    def fill_profile_defaults(self) -> None:
        from harness.runtime import profile_defaults

        try:
            profile_defaults.fill_new_connections()
        except Exception as exc:  # noqa: BLE001 - the connection itself succeeded; filling is a convenience
            print(f"filling empty agent profiles after a new connection failed: "
                  f"{type(exc).__name__}", file=__import__("sys").stderr)

    # Answers POST /api/search/check {"connection"}: the person's Check again on a
    # subscription connection whose search the provider refused for its sign-in
    # (harness.research.refusals.check_again), one bounded search on that subscription, the
    # only search this page ever sends, one at a time per connection (_SEARCH_CHECKS).
    # Returns: (200, what the check found with the connection's search card); 422 for a
    #   connection that is not a subscription's; 409 when its search was not refused or a
    #   check of it is already running.
    def search_check_again(self, body: dict, session=None) -> tuple[int, dict]:
        from harness.providers import accounts
        from harness.research import refusals, routes
        from harness.ui import search_view

        conn = body.get("connection") if isinstance(body, dict) else None
        if not isinstance(conn, str) or conn not in routes.SUBSCRIPTION_ROUTES:
            return 422, {"ok": False, "error": "choose a subscription connection to check"}
        if routes.route_for(conn).status != routes.REFUSED:
            return 409, {"ok": False, "error": "this connection's search was not refused; "
                                               "nothing was sent"}
        with _SEARCH_CHECKS_LOCK:
            if conn in _SEARCH_CHECKS:
                return 409, {"ok": False, "error": "a check of this connection is running"}
            _SEARCH_CHECKS.add(conn)
        try:
            out = refusals.check_again(conn, session=session)
        finally:
            with _SEARCH_CHECKS_LOCK:
                _SEARCH_CHECKS.discard(conn)
        return 200, {**out, "search": search_view.card(conn, accounts.routes())}

    # ---- Workflow (coding/pipeline@1) -----------------------------------
    #
    # The page shows the team and budget from these and lets a person change
    # the supported parameters. Every check here is the backend's
    # (harness.workflow.definition); the run checks again before it starts.

    # Returns the config a run started from this UI would load (as cli_argv starts it): the
    # current target, its test command (an empty override is none; else the runner the
    # repository names) and mode (else the UI's own).
    # Errors: through load_config.
    def _workflow_config(self, mode: str = ""):
        from harness.config import load_config

        with self._lock:
            target, command = self.target_override, self.test_command_override
        # Loaded as the run this UI starts will load it (``cli_argv``): the
        # definition's settings digest covers the test command too.
        if not target:
            command = self.config.test_command if "--test-command" in self.target_args else None
        # An empty override is none, exactly as cli_argv reads it: choosing a
        # repository with the field left blank stores "". Then the runner the
        # repository names, as start_run uses it.
        command = command or self.detected_test_command(target or self.config.repo_path)
        return load_config(self.config_path, repo_path=target or self.config.repo_path,
                           mode=mode or self.config.mode, test_command=command)

    # Returns the agent library's profiles for the setup page (harness.ui.team.profiles),
    # each with the part it takes in the team parameters describe (the default stack when
    # none is given), and the agent classes. It names no model.
    def team(self, mode: str = "", parameters: dict | None = None) -> dict:
        from harness.ui import team
        from harness.workflow import stack as stack_mod

        cfg = self._workflow_config(mode)
        params = parameters or {"stack": list(stack_mod.DEFAULT), "builders": 1}
        return {"mode": cfg.mode, "profiles": team.profiles(params),
                "classes": list(team.CLASSES)}

    # Checks a complete definition (submitted), or resolves parameters into one (version 4,
    # the only version; any other version is refused), validates and compiles it, checks
    # each chain against the connections now (chain.validate, v4.availability_problems,
    # unread pictures of the task, acceptance criteria the plan cannot show met), and
    # attaches the search policy so the reviewed definition is the one Start runs.
    # Inputs: ticket_path, or the conversation session_id it came from, names the task;
    #   conversation is that conversation already read (start_run).
    # Returns: {"ok", "problems", and once the definition validates "definition", "usage",
    #   "sha256" (what Start sends back as reviewed_sha256), "request_limit" (held to a
    #   ceiling the person asked the Task Planner for, plan_view.requests_for), "plan" (the
    #   Proposed plan's words: plan_view.steps and plan_view.resources, and with a recorded
    #   Adjust plan "carry", plan_view.carry_over)}; with parameters.agents also "team"
    #   (built from the parameters as posted, valid or not) and problems as {path, message,
    #   code} ("not_configured" for a role with no model).
    def workflow_check(self, submitted=None, mode: str = "", *, parameters=None,
                       version: int | None = None, ticket_path: str = "",
                       session_id: str = "", conversation=None) -> dict:
        from harness.workflow import agents as team_agents
        from harness.workflow import definition as wf
        from harness.workflow import v4

        posted = parameters if parameters is not None else (
            submitted.get("parameters") if isinstance(submitted, dict) else None)
        with_agents = team_agents.uses_agents(posted)
        if with_agents and isinstance(posted, dict):
            # Who may search, from the settings now and this run's choices
            # (harness.research.search_policy): kept in the definition the
            # person reviews and starts, so Start refuses one that differs.
            from harness.research import search_policy

            posted = search_policy.attach(posted)
            if parameters is not None:
                parameters = posted
            else:
                submitted = {**submitted, "parameters": posted}
        cfg = None

        # Returns the problems as the page shows them (agents.problem_view).
        def shown(problems) -> list[dict]:
            return [team_agents.problem_view(p) for p in problems]

        # Returns the team view of the posted parameters with problems, notes and its web
        # search, or None without agents or before the config loaded.
        def team_for(problems, notes=()) -> dict | None:
            if not with_agents or cfg is None or not isinstance(posted, dict):
                return None
            from harness.catalog import agent_settings

            derived = agent_settings.attach(team_agents.derive(posted))
            out = team_agents.team_view(derived, problems=problems, notes=notes,
                                        ceiling=cfg.budget.run_usd)
            out["agent_settings"] = {aid: agent_settings.describe(row) for aid, row
                                     in derived["effective_agent_settings"].items()}
            out["review_warnings"] = list(derived["review_warnings"])
            out["setting_choices"] = agent_settings.declarations()
            # The team's web search, as on the setup answer (harness.workflow.v4.team_payload).
            from harness.ui import search_view

            try:
                out["search"] = search_view.team(derived)
            except Exception:  # noqa: BLE001 - a malformed team is said by its problems
                out["search"] = None
            return out

        try:
            cfg = self._workflow_config(mode)
            if parameters is not None and version not in (None, v4.VERSION):
                raise wf.WorkflowError([wf.Problem("version", (
                    f"only version {v4.VERSION} exists (version {version} was an earlier "
                    "build's)"))])
            resolved = (wf.validate(v4.resolve_parameters(parameters, cfg, self.config_path),
                                    cfg, self.config_path) if parameters is not None
                        else wf.validate(submitted, cfg, self.config_path))
            # Compiled too: a team the reviewer routing cannot cover is said
            # here, not first by the run that refuses it.
            compiled = wf.compile_config(resolved, cfg, self.config_path)
        except wf.WorkflowError as exc:
            out = {"ok": False, "problems": shown(exc.problems)}
            team = team_for(exc.problems)
            if isinstance(posted, dict):
                # The Proposed plan's words for a team that cannot start yet: its steps from
                # the parameters as posted (harness.ui.plan_view); Start says why it waits.
                from harness.ui import plan_view

                # Its request limit too, from the team as posted (the expected use of its
                # workflow, else the fallback): a plan that cannot start yet still says
                # what it would be given.
                limit = plan_view.posted_requests(posted, cfg, conversation, self.tickets_root,
                                                  session_id)
                if limit is not None:
                    out["request_limit"] = limit
                out["plan"] = {**plan_view.steps({"parameters": posted}),
                               **plan_view.resources(limit, team)}
            return {**out, "team": team} if team is not None else out
        # Where each agent would run: each entry of its chain, checked against
        # the connections now, here and again at Start and by the run's
        # supervisor, so nothing is moved to another connection without a word.
        from harness.agents import chain as chain_mod

        usage = chain_mod.validate(resolved)
        # The routes as they are now: connected, permitted, offering the
        # chosen models. Checked again by the run's supervisor at Start.
        # With the task's ticket (or the conversation it came from), a
        # picture attached to it that has not been read, or that changed
        # since, refuses Start as well.
        conv = conversation
        if session_id and conv is None:
            from harness.decide import spec_session

            try:
                conv = spec_session.load(self.tickets_root, session_id)
            except spec_session.SessionError:
                conv = None
        if conv is not None and not ticket_path:
            ticket_path = conv.ticket_path or ""
        problems = v4.availability_problems(resolved, tickets_root=self.tickets_root,
                                            ticket_path=ticket_path)
        notes = v4.start_notes(resolved)
        if ticket_path:
            # What shows each acceptance criterion met must be something this
            # plan produces: refused at Start, before any work, never found
            # at the end (harness.decide.criteria_plan).
            problems = [*problems, *self._criteria_problems(resolved, ticket_path)]
        team = team_for(problems, notes)
        # The digest of the resolved definition (what the run saves and
        # records), with it whether or not it can start now: the setup page
        # sends back the one it showed as Start's ``reviewed_sha256``.
        base = {"definition": resolved, "usage": usage, "sha256": wf.sha256(resolved)}
        # The run's default request limit, shown before Start
        # (harness.subscription.request_budget).
        try:
            from harness.subscription import request_budget

            base["request_limit"] = request_budget.for_new_run(resolved, compiled)
        except Exception:  # noqa: BLE001,S110 - the run computes it again at Start
            pass
        # The Proposed plan in words (harness.ui.plan_view): the steps this definition runs
        # and its resources, the request limit held to a ceiling the person asked for (it
        # only ever lowers it), and whether an approval given before Adjust plan carries over.
        from harness.ui import plan_view

        asked = plan_view.asked_requests(conv)
        if "request_limit" in base and asked > 0:
            base["request_limit"] = plan_view.requests_for(base["request_limit"], asked)
        base["plan"] = {**plan_view.steps(resolved),
                        **plan_view.resources(base.get("request_limit"), team)}
        if ticket_path:
            # A CAD plan says which criteria its CAD check measures (plan_view.cad_evidence).
            import contextlib

            from harness.decide import ticket_doc

            with contextlib.suppress(OSError, ValueError):
                said = plan_view.cad_evidence(resolved, ticket_doc.parse(
                    (self.tickets_root / Path(ticket_path).name).read_text(encoding="utf-8"))[0])
                if said:
                    base["plan"]["cad_evidence"] = said
        if conv is not None and conv.ticket_versions:
            base["plan"]["carry"] = plan_view.carry_over(conv, resolved)
        if team is not None:
            base["team"] = team
        if problems:
            return {"ok": False, **base, "problems": shown(problems)}
        return {"ok": True, **base, "problems": []}

    # Returns {path, message, code "criteria_infeasible"} for each acceptance criterion of
    # the task's file that the plan cannot show met (harness.decide.criteria_plan); [] when
    # the file cannot be read.
    def _criteria_problems(self, definition: dict, ticket_path: str) -> list[dict]:
        from harness.decide import criteria_plan, ticket_doc

        p = (self.tickets_root / Path(ticket_path).name)
        try:
            ticket, _ = ticket_doc.parse(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        found = [*criteria_plan.stated_problems(ticket),
                 *criteria_plan.problems(ticket, criteria_plan.of_definition(definition))]
        return [{"path": "Acceptance criteria", "message": m, "code": "criteria_infeasible"}
                for m in found]

    # Returns {"repo", "branch", "folder", "remote"} of the checkout a run's copy was made
    # from: its GitHub repository (None without a GitHub origin), branch, folder name and
    # whether it has an origin remote (its URL is never shown). Asked of git once per
    # checkout and cached.
    def _origin(self, origin: str) -> dict:
        from harness.github.remote import GITHUB_WEB, origin_url, repo_of
        from harness.runtime import host_git

        if not origin or not Path(origin).is_dir():
            return {"repo": None, "branch": "", "folder": "", "remote": False}
        with self._lock:
            cached = self._origins.get(origin)
        if cached is None:
            try:
                out = host_git.run(Path(origin), "symbolic-ref", "--short", "HEAD", timeout=30)
                branch = out.stdout.strip() if out.returncode == 0 else ""
                cached = {"repo": repo_of(Path(origin), base=self.github_git or GITHUB_WEB),
                          "branch": branch, "folder": Path(origin).name,
                          "remote": bool(origin_url(Path(origin)))}
            except Exception:  # noqa: BLE001 - a label, not a dependency
                cached = {"repo": None, "branch": "", "folder": Path(origin).name, "remote": None}
            with self._lock:
                self._origins[origin] = cached
        return dict(cached)

    # Returns where the run would publish: the GitHub repository of the checkout its working
    # copy came from (the one run_diff names and publish pushes to); None without a GitHub origin.
    def destination_of(self, run_dir: Path) -> str | None:
        return self._origin(reader.origin_of(run_dir))["repo"]

    # Returns the records behind one operation (or every audit record), read tolerantly and
    # with secrets removed (reader.records with a Redactor that also knows the asking
    # session), for the page's detail view.
    def records_view(self, run_dir: Path, op_id: str, *, session: str = "") -> dict:
        from harness.record import redaction

        cleaner = redaction.Redactor(redaction.known_secrets([session]))
        return reader.records(run_dir, op_id, redactor=cleaner)

    # Returns a run page's data with secrets removed from its free text the way the report's
    # are (harness.record.redaction.Redactor.free_text, also knowing the asking session):
    # only strings change, so counts, ids and the shape stay as read. fields limits it, for
    # a list of rows, to those keys of each row.
    def page_cleaned(self, payload, *, session: str = "", fields: tuple[str, ...] = ()):
        from harness.record import redaction

        cleaner = redaction.Redactor(redaction.known_secrets([session]))
        if not fields:
            return cleaner.free_text(payload)
        return [{**row, **{k: cleaner.free_text(row[k]) for k in fields if k in row}} for row in payload]

    # Builds the troubleshooting report of a run or a conversation (harness.ui.troubleshooting):
    # the same readable summary the page's Troubleshooting entry shows, plus, with events,
    # every audit record for the downloaded file. Built only from the records of the run (or
    # conversation) named, bound to it by its directory (or stored record); the checkout's
    # current branch is the one thing read from the present, and says so.
    # Returns: (200, the report with "redaction" (what was removed and REDACTION_CLAIM)),
    #   after a Redactor over the whole result removes key, token, link, code and header
    #   shapes, every key this server holds and the asking session; (404, error) for an
    #   unknown run, conversation or kind.
    def troubleshooting_report(self, kind: str, ident: str, *, session: str = "",
                               events: bool = True) -> tuple[int, dict]:
        import socket
        from datetime import UTC, datetime

        from harness import __version__
        from harness.decide import spec_session
        from harness.record import lineage, redaction
        from harness.ui import troubleshooting as ts

        base = {"report_version": ts.REPORT_VERSION, "kind": kind, "haskap_version": __version__,
                "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "execution_computer": socket.gethostname()}
        if kind == "run":
            found = reader.find_run(self.roots, ident)
            if found is None:
                return 404, {"error": f"no such run: {ident}"}
            source, run_dir = found
            unsupported = reader.unsupported_note(run_dir)
            if unsupported is not None:
                # Made by an unsupported development version: nothing of its
                # records is read into a report.
                return 200, {**base, "run_id": ident, "summary": None, "unsupported": True,
                             "error": unsupported["sentence"]}
            live, live_error = None, ""
            try:
                # As the page's own view of the run is corrected: a run this
                # server started whose process has exited is not running.
                live = self.reconcile(ident, reader.live_view(run_dir, destination=self.destination_of(run_dir)))
            except Exception as exc:  # noqa: BLE001 - a report is never refused for a view that cannot be built
                live_error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, (reader.UnreadableRun, ValueError, OSError)) else str(exc)
            ctx = self.run_context(run_dir, live) if live else {}
            wc = ((live or {}).get("outcome") or {}).get("working_copy") or {}
            checkout = {"repository": ctx.get("repo"), "branch": ctx.get("branch"),
                        "folder": ctx.get("origin") or wc.get("origin") or "",
                        "note": "read from the project folder now, not recorded with the run"} if ctx else None
            report = {**base, **ts.build_run(
                run_dir, source=source, live=live, live_error=live_error, checkout=checkout,
                successors=lineage.successors(run_dir, include_refused=True),
                with_events=events)}
            report["working_copy"] = report["summary"]["saved_work"].get("working_copy") or wc.get("path") or ""
            report["project_folder"] = (checkout or {}).get("folder") or ""
            report["state"] = (live or {}).get("state") or report["summary"]["state"]
            report["error"] = live_error or None
            seen = report["summary"]["integrity"]
            report["integrity"] = {**reader.integrity_of(run_dir), "state": seen["state"], "reasons": seen["reasons"],
                                   "validation": seen["validation"]}
            report["publication"] = reader.publication_of(run_dir)
            try:
                report["workflow"] = ctx.get("workflow") or reader.workflow_view(run_dir)
            except (ValueError, OSError) as exc:
                report["workflow"] = {"recorded": False, "note": f"the saved definition could not be read: {exc}"}
        elif kind == "session":
            try:
                s = spec_session.load(self.tickets_root, ident)
            except spec_session.UnsupportedSession:
                # Made by an unsupported development version: nothing of it is read.
                if ts.session_file(self.tickets_root, ident) is None:
                    return 404, {"error": f"no such conversation: {ident}"}
                return 200, {**base, "session_id": ident, "summary": None, "unsupported": True,
                             "error": ("This conversation was made by an unsupported development "
                                       "version and cannot be shown.")}
            except spec_session.SessionError as exc:
                found_file = ts.session_file(self.tickets_root, ident)
                if found_file is None:
                    return 404, {"error": str(exc)}
                report = {**base, **ts.unreadable_session(ident, str(exc), found_file)}
                return 200, redaction.Redactor(redaction.known_secrets([session])).value(report)
            view = self.session_view(s)
            runs = []
            for rid in s.run_ids:
                f = reader.find_run(self.roots, rid)
                runs.append(ts.run_brief(f[1], source=f[0]) if f else {"run_id": rid, "state": "no record here"})
            report = {**base, **ts.build_session(view, session=s, tickets_root=self.tickets_root, runs=runs)}
            # Bound to the record that was read: a file copied under another
            # name says whose conversation it is.
            report["binding"] = {"requested": ident, "record": s.session_id, "ok": s.session_id == ident}
            report["task_check_notes"] = [x.get("text") for x in view.get("turns") or []
                                          if x.get("who") == "system"]
            report["turns"] = [{"who": x.get("who"), "ts": x.get("ts"), "characters": len(x.get("text") or "")}
                               for x in view.get("turns") or []]
            report["ticket_path"] = view.get("ticket_path") or ""
            report["project_folder"] = view.get("repo_path") or ""
            report["activity"] = view.get("activity")
        else:
            return 404, {"error": "no such report"}
        cleaner = redaction.Redactor(redaction.known_secrets([session]))
        report = cleaner.value(report)
        report["redaction"] = {**cleaner.summary(), "claim": ts.REDACTION_CLAIM}
        return 200, report

    # Returns where a run works and what it may spend, for the run page's summary: the
    # GitHub repository, branch and folder of the checkout its copy was made from, and the
    # allowance its saved definition (or, without one, its run_end ledger) recorded, with
    # the workflow view.
    def run_context(self, run_dir: Path, live: dict) -> dict:
        from harness.record.jsonl import read_jsonl

        origin = str(((live.get("outcome") or {}).get("working_copy") or {}).get("origin") or "")
        where = {"repo": None, "branch": "", "folder": "", "remote": False, "origin": origin,
                 **self._origin(origin)}
        workflow = reader.workflow_view(run_dir)
        allowance, source = None, ""
        if workflow.get("recorded"):
            allowance, source = (workflow.get("budget") or {}).get("run_usd"), "workflow"
        else:
            try:
                ends = [e for e in read_jsonl(run_dir / "audit.jsonl") if e.get("event") == "run_end"]
            except ValueError:
                ends = []
            if ends and isinstance(ends[-1].get("spend"), dict):
                allowance, source = ends[-1]["spend"].get("usd_ceiling"), "ledger"
        return {**where, "allowance_usd": allowance, "allowance_source": source,
                "workflow": workflow}

    # Brings a managed GitHub clone up to date before a run starts from it (fetched and
    # fast-forwarded, never forced: local edits, commits or another branch stop it, through
    # harness.github.clones.ensure_clone). A repository that is not a managed clone is the
    # person's own and is not touched.
    # Returns: {"checked", "managed", "sha", "branch", "error"?, "recovery"?}.
    # Side effects: Network requests to GitHub and git fetches into the clone.
    def refresh_base(self, repo: Path) -> dict:
        from harness.github.auth import load_token
        from harness.github.client import GitHubError
        from harness.github.clones import ensure_clone
        from harness.runtime import host_git

        # Returns (HEAD's sha, the current branch) of the repository, ("", "") on error.
        def head() -> tuple[str, str]:
            try:
                # --verify: on an unborn branch plain rev-parse echoes "HEAD".
                out = host_git.run(repo, "rev-parse", "--verify", "--quiet", "HEAD", timeout=30)
                sha = out.stdout.strip() if out.returncode == 0 else ""
                branch = host_git.run(repo, "symbolic-ref", "--short", "HEAD",
                                      timeout=30).stdout.strip()
            except Exception:  # noqa: BLE001 - a label, not a dependency
                return "", ""
            return sha, branch

        try:
            rel = repo.resolve().relative_to(Path(self.clones_root).resolve())
        except ValueError:
            sha, branch = head()
            return {"checked": False, "managed": False, "sha": sha, "branch": branch}
        full_name = "/".join(rel.parts[:2])
        try:
            info = self._client().repo(full_name)
            token, _ = load_token()
            ensure_clone(full_name, info.default_branch, token=token,
                         root=self.clones_root, git_base=self.github_git, live=True)
        except GitHubError as exc:
            sha, branch = head()
            return {"checked": False, "managed": True, "sha": sha, "branch": branch,
                    **exc.to_json()}
        except Exception as exc:  # noqa: BLE001 - said as an unchecked base, never a dropped request
            sha, branch = head()
            return {"checked": False, "managed": True, "sha": sha, "branch": branch,
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                    "recovery": "check the GitHub connection and the repository, then start again"}
        sha, branch = head()
        return {"checked": True, "managed": True, "sha": sha, "branch": branch}

    # Launches "harness run" detached under run control, so closing the UI does not kill it,
    # once per request_id (a resent request returns the run it started).
    # Inputs: a ticket_path is confined to the tickets root (its name only); a conversation's
    #   task starts only at its current version (_superseded), and a spending approval
    #   (workflow.parameters.allowance_approved) counts only for approved_ticket_sha256, the
    #   digest of the task text the page showed, or of the version before the latest Adjust
    #   plan when plan_view.carry_over allows it (_carried_approval records it); a ceiling on
    #   requests the person asked the Task Planner for is passed as the run's request limit
    #   when the page sends none; reviewed_sha256 is the digest of the
    #   resolved definition the setup page showed; requirement_changes are the ticked test
    #   ids, with ticket_sha256 of the text shown; request_limit and approve_larger_budget
    #   become the run's request-limit flags (_request_limit_args).
    # Returns: {"run_id", "pid", "base"}, or a refusal {"error", "recovery", "kind"}: no
    #   target ("no_target"), an earlier task version ("task_superseded"), a managed clone
    #   that could not be brought up to date unless unchecked_base names its commit
    #   ("base_unchecked"), a stale approval ("approval_stale"), a definition that resolves
    #   to another digest than the reviewed one ("plan_changed"), a custom agent or
    #   workflow saved again, turned off or deleted since the plan was made
    #   ("snapshot_stale", run_build.stale_snapshot), unmeetable criteria
    #   ("criteria_infeasible"), or a request limit out of range.
    # Errors: ValueError for an unknown mode, a requirement change without a ticket, a
    #   definition that cannot run, or a ticket path that resolves outside the tickets root.
    # Side effects: Refreshes a managed GitHub clone (network) and spawns the run child with
    #   the checked definition, the reviewed digest (the run refuses any other) and the
    #   repository and test command a conversation recorded (else the UI's target).
    #   For a GitHub repository with no commits it names the connected account as the
    #   author of the run's empty base commit (_empty_base_author_args).
    def start_run(self, *, objective: str = "", ticket_path: str = "",
                  human_approved: bool = False, mode: str = "",
                  requirement_changes: tuple[str, ...] = (), ticket_sha256: str = "",
                  workflow: dict | None = None, request_id: str = "",
                  unchecked_base: str = "", approved_ticket_sha256: str = "",
                  reviewed_sha256: str = "", request_limit=None,
                  approve_larger_budget: bool = False) -> dict:
        from harness.config import available_modes
        from harness.decide import spec_session
        from harness.pipeline import new_run_id

        with self._lock:
            earlier = self._requests.get(("run", request_id)) if request_id else None
        if earlier is not None:
            return {**earlier, "duplicate": True}
        if mode and mode not in available_modes(self.config_path):
            raise ValueError(f"no such mode {mode!r}; committed modes are "
                             + ", ".join(available_modes(self.config_path)))
        repo, command, conv = None, None, None
        if ticket_path:
            found = spec_session.find_for_ticket(self.tickets_root,
                                                 self.tickets_root / Path(ticket_path).name)
            if found is not None:
                conv = spec_session.load(self.tickets_root, found.stem)
                stale = self._superseded(conv, ticket_path)
                if stale:
                    return stale
                if conv.repo_path and Path(conv.repo_path).is_dir():
                    repo, command = conv.repo_path, (conv.test_command
                                                     or self.detected_test_command(conv.repo_path))
        if repo is None:
            if not self.target_chosen():
                return {"error": "Choose a repository first.", "kind": "no_target",
                        "recovery": "Nothing is targeted until you pick one."}
            target = self.target_path()
            repo, command = (str(target) if target else None), (
                self.target_test_command() or self.detected_test_command(target))
        base = self.refresh_base(Path(repo)) if repo else {"checked": False, "sha": ""}
        if base.get("error") and unchecked_base != base.get("sha"):
            # Not started: the person decides whether a base that could not be
            # brought up to date is the one to build on, and names it.
            return {"error": "Could not bring the repository up to date before starting: "
                             + str(base["error"]), "recovery": base.get("recovery", ""),
                    "kind": "base_unchecked", "base": base}
        run_id = new_run_id()
        # The page's choice when it made one, the UI's own mode otherwise.
        argv = self.cli_argv("run", "--run-id", run_id, mode=mode or None, repo=repo,
                             test_command=command)
        argv += self._empty_base_author_args(repo)
        if ticket_path:
            # Confined to the tickets root: the UI starts runs on tickets the
            # spec agent wrote, not on an arbitrary path a request names.
            root = self.tickets_root.resolve()
            p = (root / Path(ticket_path).name).resolve()
            p.relative_to(root)
            argv += ["--ticket", str(p)]
            # Each approved id is one ticked box on the page, and the sha is
            # of the text the page showed. The run checks both.
            for test_id in requirement_changes:
                argv += ["--requirement-change", str(test_id)]
            if requirement_changes:
                argv += ["--ticket-sha256", ticket_sha256]
        elif requirement_changes:
            raise ValueError("a requirement change can only be approved for a ticket")
        if human_approved:
            argv.append("--human-approved")
        if workflow is not None and ticket_path and approved_ticket_sha256 \
                and _approves_spending(workflow):
            # The page names the version its approval was given on (a caller
            # that names none is judged by the superseded check above alone).
            from harness.decide.requirement_changes import ticket_sha256 as _sha

            shown = _sha(p.read_bytes())
            # An approval given on the version before the latest Adjust plan covers this one
            # only when plan_view.carry_over says so (no new paid route, the same or a lower
            # amount, a change that did not ask about spending); recorded on the conversation.
            carried = (self._carried_approval(conv, approved_ticket_sha256, shown, workflow,
                                              request_limit)
                       if conv is not None and approved_ticket_sha256 != shown else False)
            if approved_ticket_sha256 != shown and not carried:
                return {"error": "The spending approval was given for an earlier version of "
                                 "this task, so it does not cover this one.",
                        "recovery": "Review the paid routes and the allowance for this "
                                    "version of the task and approve them again.",
                        "kind": "approval_stale", "ticket_sha256": shown}
        if workflow is not None:
            # Checked here so a definition that cannot run is refused before a
            # process starts, and again by the run itself, which is authoritative.
            checked = self.workflow_check(workflow, mode, ticket_path=str(p) if ticket_path else "",
                                          conversation=conv)
            now = checked.get("sha256") or ""
            if reviewed_sha256 and checked.get("definition") and now != reviewed_sha256:
                # Not the plan the owner reviewed (the team, its models or the
                # stack resolve to another definition now): nothing starts.
                return {"error": "The team or its plan changed after you reviewed it, so "
                                 "nothing was started.",
                        "recovery": "Review the team and its graph again, then press Start.",
                        "kind": "plan_changed", "reviewed_sha256": reviewed_sha256,
                        "sha256": now}
            # A custom agent or workflow saved again, turned off or deleted
            # since the plan was made: the person starts what they last saw.
            from harness.record import run_build as _run_build

            stale = _run_build.stale_snapshot(checked.get("definition"))
            if stale:
                return {"error": "Nothing was started: what this plan uses changed after it "
                                 "was made.",
                        "recovery": " ".join(stale) + " Update the plan to use what is saved "
                                                      "now.",
                        "kind": "snapshot_stale", "changed": stale}
            infeasible = [x["message"] for x in checked.get("problems") or ()
                          if x.get("code") == "criteria_infeasible"]
            if infeasible:
                # Before any work: an acceptance criterion this plan cannot show
                # met would only be found unmeetable at the end.
                return {"error": "Nothing was started: this plan cannot show every acceptance "
                                 "criterion met. " + " ".join(m.rstrip(".") + "." for m in infeasible),
                        "recovery": "Ask the Task Planner to change what shows those criteria "
                                    "met, or choose a plan that can produce it.",
                        "kind": "criteria_infeasible", "problems": infeasible}
            if not checked["ok"]:
                raise ValueError("the workflow definition cannot run: " + "; ".join(
                    f"{p['path']}: {p['message']}" for p in checked["problems"]))
            argv += ["--workflow-json", json.dumps(checked["definition"])]
            if reviewed_sha256:
                # The run refuses, too, a definition with any other digest.
                argv += ["--reviewed-workflow-sha256", reviewed_sha256]
            # The run's request limit (harness.subscription.request_budget): its
            # default unless the person changed it; above the default only with
            # "Approve the larger budget", which the run records.
            limit_args = _request_limit_args(request_limit, approve_larger_budget,
                                             checked.get("request_limit") or None)
            if isinstance(limit_args, dict):
                return limit_args
            asked = checked.get("request_limit") or {}
            if not limit_args and isinstance(asked, dict) and asked.get("asked") \
                    and isinstance(asked.get("limit"), int):
                # A ceiling the person asked for: the run is given it, never more than its
                # own default (plan_view.requests_for).
                limit_args = ["--request-limit", str(asked["limit"])]
            argv += limit_args
        # Last, after `--`: an objective that starts with "--" is text, not a flag.
        if objective:
            argv += ["--", objective]
        # Same rule as every other spawn: nothing inherits a raw environment
        # (subprocess_env), and the run's artifacts are the record (stdout to
        # nowhere). Its stderr goes to a file beside its control record, for a
        # run that exits before writing its record (``spawn_run``).
        proc, tail = self._spawn_controlled(run_id, argv, "run")
        started = {"run_id": run_id, "pid": proc.pid, "base": base}
        if workflow is not None and conv is not None:
            # What the Proposed plan said when it was started, kept on the conversation
            # (harness.ui.plan_view.started_record): the card gives way to this record.
            started["plan_record"] = self._record_started_plan(
                conv.session_id, run_id, checked, limit_args)
        with self._lock:
            self.started[run_id] = StartedRun(run_id=run_id, process=proc, stderr=tail)
            if request_id:
                self._requests[("run", request_id)] = started
        self.wake_context()
        return started

    # Builds the parameters of a workflow made agent by agent that the Task Planner proposed
    # (recommendation "composed", harness.agents.spec.composed_of): Haskap's own by its id from
    # this build (harness.workflow.builtin_workflows; never the proposal's copy), refused while
    # this computer lacks what it needs; the planner's own steps as proposed. Either is
    # validated whole (custom_workflows.validate, with this computer's programs) and built by
    # custom_workflows.to_parameters, exactly as a saved workflow of the same steps; Haskap's
    # own carries its id and name from this build (parameters.custom_workflow, "builtin").
    # Returns: (parameters, "") or (None, why it cannot be used, in one or two sentences).
    def _composed_parameters(self, comp: dict, cfg) -> tuple[dict | None, str]:
        from harness.runtime import exec_hosts
        from harness.workflow import builtin_workflows as bw
        from harness.workflow import custom_workflows as cw

        wid = str(comp.get("id") or "")
        if wid:
            w = bw.get(wid)
            if w is None:
                return None, f"Haskap has no workflow {wid}."
            av = bw.availability(wid)
            if not av["ok"]:
                return None, f"{w['name']} cannot run on this computer. {av['why']}"
            body = dict(w["body"])
        else:
            from harness.agents.spec import PROPOSED_STEPS

            body = {"name": PROPOSED_STEPS, "description": "",
                    "stages": [dict(s) for s in comp.get("stages") or [] if isinstance(s, dict)],
                    "connections": [], "settings": {"web_research": "default",
                                                    "project_context": "default",
                                                    "approval": "required"}}
        try:
            got = cw.validate(body, config=cfg, config_path=self.config_path, for_run=True,
                              capabilities=exec_hosts.local_capabilities())
        except Exception as exc:  # noqa: BLE001 - said, never run unchecked
            return None, f"The proposed workflow could not be checked: {exc}"
        blocking = [p for p in got.get("problems") or ()
                    if p.get("blocks") == "save" or p.get("field") == "hosts"]
        if blocking:
            return None, "The proposed workflow cannot run: " + " ".join(
                str(p.get("message") or "").rstrip(".") + "." for p in blocking[:4])
        try:
            return cw.to_parameters(body, cfg, checked=True, builtin=wid), ""
        except cw.CustomWorkflowError as exc:
            return None, str(exc)

    # Keeps on conversation sid what the plan started as run run_id said (plan_view
    # started_record; Session.started_plans), under _conv_lock.
    # Returns: The record; None when the conversation cannot be read or written (the run
    #   has started all the same).
    def _record_started_plan(self, sid: str, run_id: str, checked: dict,
                             limit_args: list) -> dict | None:
        from harness.decide import spec_session
        from harness.ui import plan_view

        limit = None
        if "--request-limit" in limit_args:
            try:
                limit = int(limit_args[limit_args.index("--request-limit") + 1])
            except (ValueError, IndexError):
                limit = None
        try:
            with self._conv_lock:
                s = spec_session.load(self.tickets_root, sid)
                named = ((s.recommendation or {}).get("composed") or {}).get("name") or ""
                rec = plan_view.started_record(run_id, checked, limit, name=str(named))
                if s.ticket_path:
                    # The task version it started (its ticket file), so a later version made
                    # by Change task shows its own plan card.
                    rec["ticket"] = Path(s.ticket_path).name
                s.started_plans = [*s.started_plans, rec][-20:]
                spec_session.save(s, self.tickets_root)
        except (spec_session.SessionError, OSError) as exc:
            print(f"keeping the started plan failed: {type(exc).__name__}", file=sys.stderr)
            return None
        return rec

    # Returns a "task_superseded" refusal when ticket_path is not the conversation's current
    # task (replaced by "Change task", or being revised now), else None.
    def _superseded(self, conv, ticket_path: str) -> dict | None:
        want = (self.tickets_root / Path(ticket_path).name).resolve()
        current = Path(conv.ticket_path).resolve() if conv.ticket_path else None
        if current == want:
            return None
        earlier = next((v for v in conv.ticket_versions
                        if Path(v.get("path", "")).resolve() == want), None)
        if earlier is None:
            return None
        if earlier.get("withdrawn") == "message_edited":
            return {"error": "This task was written from a message you edited since, so it "
                             "was withdrawn.",
                    "recovery": "Open the conversation and use the task written from your "
                                "edited message.",
                    "kind": "task_superseded", "session_id": conv.session_id}
        return {"error": f"This is version {earlier.get('version', '?')} of the task, which "
                         "you changed since"
                         + ("" if current else "; the Task Planner is revising it now") + ".",
                "recovery": "Open the conversation's current task and start from there.",
                "kind": "task_superseded", "session_id": conv.session_id}

    # Says what a path is and whether a run could be pointed at it, with the same git checks
    # preflight runs (repo_target.check without probing the runner: probing executes the
    # target's own code, and this process holds the GitHub token). Every problem is listed.
    # Returns: {"path", "ok", "exists", "problems"}.
    def inspect_target(self, path: str, test_command: str = "") -> dict:
        from harness.decide import repo_target

        try:
            repo = Path(path).expanduser().resolve()
        except (OSError, ValueError) as exc:
            return {"path": path, "ok": False,
                    "problems": [{"check": "path", "detail": str(exc), "fix": ""}]}
        if not repo.is_dir():
            return {"path": str(repo), "ok": False, "exists": False,
                    "problems": [{"check": "path", "detail": "no such directory",
                                  "fix": "pick a directory that exists"}]}
        command = test_command or self.test_command_override or self.config.test_command
        # Git only, here: probing the runner executes the target's own code,
        # and this process holds the GitHub token.
        problems = repo_target.check(
            repo_path=repo, snapshot_root=Path(self.config.resolved_snapshot_root),
            archive_root=self.archive_root, test_command=command, allow_self=True,
            probe_runner=False)
        # The runner is not probed here: choosing a repository does not need
        # its tests configured. Setup shows how the task will be verified.
        return {"path": str(repo), "ok": not problems, "exists": True,
                "problems": [{"check": p.check, "detail": p.detail, "fix": p.fix}
                             for p in problems]}

    # Runs "harness check-target", which probes the test runner inside the sandbox, as a
    # child of this process (at most 120 seconds).
    # Returns: its problems, or one test_command_runs problem when the check itself fails.
    def _probe_runner(self, repo: Path, command: str) -> list:
        from harness.decide.repo_target import Problem

        argv = self.cli_argv("--repo", str(repo), "--test-command", command, "check-target",
                             "--snapshot-root", str(self.config.resolved_snapshot_root),
                             "--archive-root", str(self.archive_root), mode="")
        try:
            proc = subprocess.run(argv, cwd=str(Path.cwd()), env=subprocess_env(),
                                  capture_output=True, text=True, check=False, timeout=120)
            lines = [x for x in proc.stdout.splitlines() if x.startswith("[")]
            found = json.loads(lines[-1]) if lines else None
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
            found, proc = None, None
            why = f"{type(exc).__name__}: {exc}"
        if not isinstance(found, list):
            why = (why if proc is None else
                   ((proc.stderr or proc.stdout).strip().splitlines() or ["no output"])[-1])
            return [Problem("test_command_runs",
                            f"the test runner could not be checked in the sandbox: {why}",
                            "run `harness sandbox-check` to see why the sandbox fails")]
        return [Problem(p.get("check", ""), p.get("detail", ""), p.get("fix", ""))
                for p in found if isinstance(p, dict)]

    # Points later runs at a repository after inspect_target's checks (with test_command,
    # which replaces the config's for this target and is checked too); refused with the
    # problems otherwise. The path and test command are set together under the lock (cli_argv
    # reads them as a pair).
    # Side effects: With remember, keeps the choice for the next start
    #   (harness.runtime.ui_target: path, test command and the GitHub name and branch; never
    #   a token).
    def set_target(self, path: str, test_command: str = "", *, github: dict | None = None,
                   remember: bool = True) -> dict:
        test_command = (test_command or "").strip()
        found = self.inspect_target(path, test_command)
        found["test_command"] = test_command or self.config.test_command
        if not found["ok"]:
            return found
        # Together, under the lock: `cli_argv` reads them as a pair, and a run
        # started between the two writes would pair one repository with
        # another's test command.
        with self._lock:
            self.target_override = Path(found["path"])
            self.test_command_override = test_command
        if remember:
            self._remember_target(found["path"], test_command, github)
        return found

    # Keeps the repository chosen last for the next start (ui_target.remember; None:
    # ui_target.forget). A failure is printed to stderr; the choice stands for this window.
    def _remember_target(self, path: str | None, test_command: str = "",
                         github: dict | None = None) -> None:
        from harness.runtime import ui_target

        try:
            if path is None:
                ui_target.forget()
            else:
                ui_target.remember(path, test_command, github)
        except OSError as exc:
            print(f"keeping the chosen repository for the next start failed: "
                  f"{type(exc).__name__}", file=sys.stderr)

    # At start, chooses the repository chosen last on the page again when no --repo/--self
    # flag chose one, it is not a GitHub choice without a kept token, and it passes
    # set_target's checks.
    # Returns: {"path", "restored", "why"}, or None when nothing was kept.
    # Side effects: Sets target_restore for the page.
    def restore_target(self) -> dict | None:
        from harness.runtime import ui_target

        doc = ui_target.read()
        if doc is None:
            return None
        out = {"path": doc["path"], "restored": False, "why": ""}
        if self.target_args:
            out["why"] = "this window was started with its own repository"
        elif doc.get("github") and not self._github_token_kept():
            out["why"] = "GitHub is not connected"
        else:
            found = self.set_target(doc["path"], str(doc.get("test_command") or ""),
                                    remember=False)
            if found["ok"]:
                out["restored"] = True
            else:
                out["why"] = "; ".join(p["detail"] for p in found.get("problems") or []) \
                    or "it can no longer be chosen"
        self.target_restore = out
        return out

    # Tells whether a GitHub token is kept here (not checked against GitHub).
    def _github_token_kept(self) -> bool:
        try:
            from harness.github.auth import load_token

            return bool(load_token()[0])
        except Exception:  # noqa: BLE001 - a token that cannot be read is no connection
            return False

    # Lists the directories under path (the home directory by default), for choosing one
    # without typing it: directories only, never file contents; hidden ones left out except
    # those on the way to Haskap's projects and copies; at most 400 entries.
    # Returns: {"path", "parent", "entries": [{"name", "path", "is_repo"}]}, or {"path",
    #   "error", "entries": []}.
    def browse(self, path: str = "") -> dict:
        try:
            here = (Path(path).expanduser() if path else Path.home()).resolve()
            if not here.is_dir():
                here = here.parent
            # Hidden folders are left out, except the way to Haskap's own
            # projects and copies (haskap-data/projects).
            ours = {a for r in (self.config.resolved_project_root, self.config.resolved_copy_root)
                    for a in (Path(r).resolve(), *Path(r).resolve().parents)}
            entries = sorted(
                (d for d in here.iterdir() if d.is_dir()
                 and (not d.name.startswith(".") or d in ours)),
                key=lambda d: d.name.lower())[:400]
        except (OSError, ValueError) as exc:
            return {"path": str(path), "error": str(exc), "entries": []}
        return {
            "path": str(here),
            "parent": str(here.parent) if here.parent != here else "",
            "entries": [{"name": d.name, "path": str(d),
                         "is_repo": (d / ".git").exists()} for d in entries],
        }

    # Stops a run the way Ctrl+C does: one this UI started or one a window that has ended
    # started (harness.runtime.run_control). SIGTERM first (the run cancels its calls, writes
    # its interrupted outcome, run_end, postrun and archive, and "harness resume" continues
    # it); whatever still runs RUN_STOP_GRACE later is killed. The stop is written to the
    # control record first, so a window closed meanwhile leaves it to the next one. Only a
    # process known by its verified identity is signalled; a run another open window controls
    # is stopped there, one started from a terminal where it was started.
    # Returns: {"stopped": True, "pid", "detail", "already"?} or {"stopped": False, "reason",
    #   "kind"?}.
    def stop_run(self, run_id: str) -> dict:
        import time

        from harness.runtime import run_control

        with self._lock:
            started = self.started.get(run_id)
        if started is not None and started.process.poll() is not None:
            return {"stopped": False, "reason": "the run has already finished"}
        rec = self.control.read(run_id) if run_control.valid_key(run_id) else None
        if started is None and rec is None:
            return {"stopped": False,
                    "reason": "this run was not started from Haskap's page, so Haskap "
                              "does not know its process; stop it where it was started"}
        if rec is not None and not self.control.take(run_id):
            port = self.control.holder(run_id).get("port")
            return {"stopped": False, "kind": "controlled_elsewhere",
                    "reason": "another Haskap window"
                              + (f" (port {port})" if port else "")
                              + " is controlling this run; stop it there, or close that "
                                "window and this one takes the run over within seconds"}
        ident = self._identity(run_id, rec)
        if ident is None and started is not None and started.process.poll() is None:
            ident = run_control.identify(started.process.pid)
        if run_control.unverified(ident):
            return {"stopped": False, "kind": "unverified",
                    "reason": "Haskap cannot confirm which process is this run's, so it "
                              "signals none; stop it where it was started"}
        if not run_control.alive(ident):
            if rec is not None and not rec.get("done"):
                self._finish(run_id, rec, ident)
            return {"stopped": False, "reason": "the run has already finished"}
        # Decided and begun under one lock, on the record as it is now: Stop
        # pressed twice at once sends one SIGTERM and records one stop.
        with self._stop_lock:
            if rec is not None:
                rec = self.control.read(run_id) or rec
            stop = (rec or {}).get("stop")
            if stop or run_id in self._stopping:
                if stop and run_id not in self._stopping:
                    self._begin_stop(run_id, ident, stop)
                return {"stopped": True, "pid": ident.pid, "already": True,
                        "detail": "already stopping: the run is writing its record"}
            stop = {"requested_at": time.time(), "grace": self.RUN_STOP_GRACE,
                    "term_sent": False}
            if rec is not None:
                self.control.update(run_id, stop=stop)
            # SIGTERM now; whatever of it still runs after RUN_STOP_GRACE (a run
            # that hangs while it stops) is killed, rather than left "stopping".
            self._begin_stop(run_id, ident, stop)
        return {"stopped": True, "pid": ident.pid,
                "detail": "stopping: the run is writing its record, and "
                          "`harness resume` continues it"}

    # Corrects a run's live view by what only this process knows: a run this UI started
    # whose process has exited is not running (interrupted, lost, with the exit code); a
    # publish this UI started is in progress until its child exits, and one that exited
    # without a result failed. Adds the run's controls (control_view).
    # Returns: the same live dict, changed in place.
    def reconcile(self, run_id: str, live: dict) -> dict:
        from harness.record import operations

        proc = self.process_state(run_id)
        if proc.get("exited") and live.get("running"):
            live.update(running=False, state=operations.INTERRUPTED, liveness=operations.LOST)
            code = proc.get("exit_code")
            # Resumed from its record like a lost run (reader.phase_of).
            live["phase"] = {"phase": "blocked", "action": "resume", "lost": True, "next": (
                "The run's process " + (f"exited (code {code})" if code is not None else "ended")
                + " without recording an outcome. What it finished is kept; resume it to "
                  "continue.")}
        live["control"] = self.control_view(run_id, live, proc)
        with self._lock:
            publisher = self.publishing.get(run_id)
        pub = live.get("publication") or {"state": "none"}
        if (pub.get("approval") or {}).get("state") == "changes_requested":
            pub = self._with_revision(run_id, live, pub)
        # (A change request, a rejection or a decline ended the authorization: the child
        # refuses it and publishes nothing, so it is never shown as publishing.)
        decided = (pub.get("approval") or {}).get("state") in ("changes_requested",
                                                                "rejected") or pub.get("ended_by")
        if publisher is not None and not decided and (pub.get("state") not in ("published",
                                                                                 "failed")
                                      or pub.get("kind") == "interrupted"
                                      or (pub.get("state") == "failed"
                                          and publisher.poll() is None)):
            # (An authorization whose child has not yet taken the publish lock
            # reads as interrupted; while the child runs it is in progress, and
            # so does a failed one resumed (Try again) until its child records.)
            from harness.github.record import working_words

            code = publisher.poll()
            if code is None:
                live["publication"] = {**pub, "state": "in_progress",
                                       "step": pub.get("step") or "starting",
                                       "words": working_words(pub)}
                if pub.get("approval"):
                    # The approval state agrees (harness.github.record.approval_of).
                    live["publication"]["approval"] = {**pub["approval"], "state": "publishing",
                                                       "words": working_words(pub)}
                live["phase"] = {"phase": "working", "action": "",
                                 "next": working_words(pub)}
            elif pub.get("state") in ("none", "in_progress"):
                # Try again resumes its recorded authorization (harness.github.record
                # NEXT_STEP); with none recorded, a new approval.
                step = "resume" if pub.get("auth_id") else "approve_again"
                live["publication"] = {**pub, "state": "failed", "kind": "exited",
                                       "retryable": True, "next_step": step,
                                       "error": f"the publisher exited (code {code}) before "
                                                "recording a result",
                                       "recovery": "Try again. Nothing was pushed unless the "
                                                   "record says so."}
                if pub.get("approval"):
                    live["publication"]["approval"] = {
                        **pub["approval"], "state": "failed",
                        "words": "Publishing stopped: " + live["publication"]["error"]}
                live["phase"] = {"phase": "blocked", "action": step,
                                 "next": live["publication"]["recovery"]}
        return live

    # Returns each builder id this run used as the setup page named its slot (Builder A,
    # Builder B) with its model, from the run's own saved definition only; cached once a
    # definition is found.
    def builder_names(self, run_dir: Path) -> dict:
        from harness.workflow import agents
        from harness.workflow import definition as wf

        key = ("builders", str(run_dir))
        with self._lock:
            if key in self._summaries:
                return self._summaries[key]
        out: dict = {}
        try:
            saved = wf.load_saved(run_dir)
            for bid, b in agents.builder_ids_of((saved or {}).get("parameters") or {}).items():
                out[bid] = {"slot": b["slot"], "letter": b["letter"],
                            "name": f"Builder {b['letter']}" if b["count"] > 1 else "Builder",
                            "model": b["model"]}
        except Exception:  # noqa: BLE001 - names, not a dependency
            out = {}
        if out:         # a definition not written yet is asked again, not remembered as none
            with self._lock:
                self._summaries[key] = out
        return out

    # Returns what this process knows of a run's process: one it launched ({"pid",
    # "exited", "exit_code", "stderr" once exited}), or one a control record names by its
    # verified identity ("reattached"); {} when neither.
    def process_state(self, run_id: str) -> dict:
        from harness.runtime import run_control

        with self._lock:
            started = self.started.get(run_id)
        if started is None:
            rec = self.control.read(run_id) if run_control.valid_key(run_id) else None
            ident = self._identity(run_id, rec) if rec and rec.get("kind") != "turn" else None
            if ident is None:
                return {}
            gone = bool(rec.get("done")) or not run_control.alive(ident)
            # Its stderr, for a run that ended before writing its record.
            said = gone and not (self.runs_root / run_id / "audit.jsonl").exists()
            return {"pid": ident.pid, "exited": gone, "exit_code": None, "reattached": True,
                    **({"stderr": StderrFile(self.control.stderr_path(run_id)).text()}
                       if said else {})}
        code = started.process.poll()
        return {
            "pid": started.process.pid,
            "exited": code is not None,
            "exit_code": code,
            # What it printed on stderr, once it ended (bounded, redacted).
            **({"stderr": started.stderr.text()} if code is not None and started.stderr is not None
               else {}),
        }


# Returns the id a request names itself with when it is 8 to 64 characters of
# [A-Za-z0-9_-], else a fresh "req-<hex>" (a client that sends none gets no idempotency).
def _request_id(body: dict) -> str:
    import uuid
    rid = str(body.get("request_id") or "")
    return rid if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", rid) else f"req-{uuid.uuid4().hex}"


# Tells whether the agent's answer to the turn in progress is already saved: the
# conversation ended (ready, refused, exhausted) or awaits the person with a turn saved
# after the operation started.
def _answered(status: str, awaiting_human: bool, last_ts: str, op: dict | None) -> bool:
    if not op or op.get("state") != "running":
        return False
    if status in ("ready", "refused", "exhausted"):
        return True
    return bool(awaiting_human and last_ts and last_ts >= str(op.get("started") or ""))


# Why a person's message cannot be edited, by reason id (UIState.edit_target), with what to do.
_EDIT_REFUSALS = {
    "no_message": ("There is no message of yours to edit in this conversation.", ""),
    "not_latest": ("Only your latest message can be edited.", ""),
    "clarification": ("Messages in a clarification conversation cannot be edited.",
                      "Answer the question again in a new message."),
    "revision": (("This conversation is planning changes to a run, so its messages cannot "
                  "be edited."), "Use Request changes on the run instead."),
    "finished": ("This conversation has finished, so its messages cannot be edited.",
                 "Start a new conversation with it."),
    "run_started": (("A run started from the task this message led to, so the message "
                     "cannot change."),
                    "Start a new conversation, or use Request changes on the run."),
}


# Returns why the path guard refused a read, in a few words.
def _refusal_words(reason: str) -> str:
    if reason.startswith("path escapes the sandbox"):
        return "outside the repository"
    if "may hold credentials" in reason:
        return "may hold credentials"
    return reason.split(".")[0][:120]


# Returns a new turn operation id ("turn-<12 hex>").
def _op_id() -> str:
    import uuid
    return f"turn-{uuid.uuid4().hex[:12]}"


# Returns the seconds since an ISO time, or infinity when it does not parse.
def _age_of(iso: str | None) -> float:
    from datetime import UTC, datetime
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(str(iso))).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


# How a spec run's record ends, as the turn's state.
_SPEC_ENDING_STATE = {"spec_paused": "completed", "spec_ticket": "completed",
                      "spec_refused": "completed", "spec_no_ticket": "failed",
                      "run_interrupted": "interrupted"}


# Returns how the Task Planner run in run_dir ended, from its last ending event in
# audit.jsonl ({"state", "ended", "error"?, "recovery"?}), or None if it has not (or the
# log cannot be read). The record is the answer when another process ran the turn.
def _spec_run_ending(run_dir: Path) -> dict | None:
    from harness.record.jsonl import read_jsonl

    try:
        entries = read_jsonl(run_dir / "audit.jsonl")
    except (OSError, ValueError):
        return None
    for e in reversed(entries):
        state = _SPEC_ENDING_STATE.get(e.get("event"))
        if state is None:
            continue
        out = {"state": state, "ended": e.get("ts", "")}
        if state == "failed":
            out.update(error=str(e.get("detail") or e.get("reason") or "the turn failed"),
                       recovery="Try again.")
        if state == "interrupted":
            out.update(error="the turn was stopped before the agent answered",
                       recovery="Try again.")
        return out
    return None


_PROVIDER_NAME = {"anthropic": "Anthropic", "openai": "OpenAI", "glm": "Z.ai (GLM)", "zai": "Z.ai (GLM)", "kimi": "Kimi", "moonshot": "Kimi"}


# Returns the run's "--request-limit N" (with "--approve-larger-budget" when approved
# and above the default) for the limit a start page sent, [] for none, or the refusal to
# answer with: a number from 1 to MAX_REQUEST_LIMIT, at most the run ceiling, and above
# the limit given without asking only with "Approve the larger budget" (the run checks
# the same and records it).
# Inputs: default is request_budget.for_new_run's dict (or just the default limit).
def _request_limit_args(value, approved: bool, default) -> list[str] | dict:
    if value in (None, "", 0):
        return []
    from harness.cli import MAX_REQUEST_LIMIT

    info = default if isinstance(default, dict) else {"limit": default}
    base = info.get("limit") if isinstance(info.get("limit"), int) else None
    ask = info.get("approve_above") if isinstance(info.get("approve_above"), int) else base
    top = info.get("ceiling") if isinstance(info.get("ceiling"), int) else MAX_REQUEST_LIMIT
    try:
        lim = int(value)
    except (TypeError, ValueError):
        lim = -1
    if not 1 <= lim <= MAX_REQUEST_LIMIT:
        return {"error": f"the request limit must be between 1 and {MAX_REQUEST_LIMIT}",
                "kind": "input"}
    if lim > top:
        return {"error": f"A request limit of {lim} is above the most a run can be given "
                         f"({top}), so nothing was started.",
                "recovery": "Lower the limit, or raise Model requests per run in Settings → "
                            "Execution first.",
                "kind": "input", "ceiling": top}
    if ask is not None and lim > ask and not approved:
        return {"error": f"A request limit of {lim} is more than this run is given without "
                         f"your approval ({ask}; its default is {base}), so nothing was started.",
                "recovery": "Tick Approve the larger budget, or lower the limit.",
                "kind": "larger_budget", "default": base, "approve_above": ask}
    return ["--request-limit", str(lim)] + (["--approve-larger-budget"]
                                            if approved and base is not None
                                            and lim > base else [])


# Returns the question a step of the run in run_dir asked the person (plan_view.step_question),
# or None.
def _step_question(run_dir: Path) -> dict | None:
    from harness.ui import plan_view

    return plan_view.step_question(run_dir)


# Returns the pending question, typed approval and unacknowledged notices a run row carries.
def _interruption_summary(run_dir: Path) -> dict:
    from harness.record import interruptions

    out = {}
    if (question := _step_question(run_dir)) is not None:
        out["question"] = question
    waiting = interruptions.pending(run_dir)
    if (approval := next((r for r in waiting if r.get("kind") == "approval"), None)) is not None:
        out["approval_request"] = approval
    notices = [r for r in interruptions.notices(run_dir) if r.get("state") != "acknowledged"]
    if notices:
        out["notices"] = notices
    return out


# Returns the search connection a resume request asks for ({"connection", "reason" (300
# characters at most), "approve_usd"}), or None.
def search_choice(body: dict) -> dict | None:
    conn = str(body.get("search_connection") or "").strip() if isinstance(body, dict) else ""
    if not conn:
        return None
    return {"connection": conn, "reason": str(body.get("search_reason") or "")[:300],
            "approve_usd": body.get("search_approve_usd")}


# Returns (the resume's --search-* arguments, None) for the person's search choice,
# checked against the run's saved team and kept permissions now
# (harness.research.search_switch.check); or ([], the refusal to answer with). ([], None)
# without a choice.
def search_args(run_dir: Path, search: dict | None) -> tuple[list[str], dict | None]:
    if not search:
        return [], None
    from harness.research import search_switch

    _switch, why = search_switch.check(workflow_def_saved(Path(run_dir)), search["connection"],
                                       by="the run page", reason=search.get("reason") or "",
                                       approve_usd=search.get("approve_usd"))
    if why:
        return [], {"started": False, "kind": "input", "error": why[:1].upper() + why[1:] + ".",
                    "recovery": "choose another search connection, or keep the current one"}
    out = ["--search-connection", search["connection"], "--search-by", "the run page"]
    if search.get("reason"):
        out += ["--search-reason", search["reason"]]
    if search.get("approve_usd") not in (None, ""):
        out += ["--search-approve-usd", str(float(search["approve_usd"]))]
    return out, None


# Returns the run's saved workflow definition (definition.load_saved), or None.
def workflow_def_saved(run_dir: Path) -> dict | None:
    from harness.workflow import definition as wf
    return wf.load_saved(run_dir)


# Returns an ISO time as epoch seconds, or None when it does not parse.
def _epoch(iso: str) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


# Returns the stop a turn's process reported on its last line (the PlannerStop marker and
# its JSON: which models of the chain could not take the turn and why), or None.
def _planner_stop(line: str) -> dict | None:
    from harness.agents.spec import PlannerStop

    if not line.startswith(PlannerStop.MARKER):
        return None
    try:
        view = json.loads(line[len(PlannerStop.MARKER):])
    except ValueError:
        return None
    return view if isinstance(view, dict) else None


# Returns a time as a short sentence part: "at 14:05" today, "on 03 Oct at 14:05"
# otherwise (where the person viewing the page is, harness.ui.clock; "" for an invalid time).
def _at(epoch) -> str:
    from harness.ui import clock

    return clock.text(epoch, "at %H:%M", "on %d %b at %H:%M")


# Words a turn a plan stopped as the page shows it: what stopped it in one sentence
# naming the connection, the step that fixes it, and the failure kind the page acts on
# (plan_limit: retry after the reset or Try again when no reset time was given;
# plan_auth: reconnect; plan_interrupted: retry; planner_unavailable: no model of the
# chain can run now), each chain model kept with why it could not take the turn, and
# paid backups the person could allow.
# Returns: {"failure", "provider", "detail" (scrubbed), "error", "recovery", "stop"}.
def _plan_stop_failure(view: dict) -> dict:
    from harness.runtime.credentials import scrub
    from harness.workflow.resolve import _sentence

    who = {"designer": "Designer"}.get(
        str(view.get("agent") or ""), "Task Planner")
    rows = [r for r in view.get("entries") or [] if isinstance(r, dict)]
    plans = [r for r in rows if r.get("route_kind") == "subscription"]
    lead = plans[0] if plans else (rows[0] if rows else {})
    name = str(lead.get("route_name") or "The plan")
    stop = str(view.get("stop") or "unavailable")
    reset = view.get("reset_at")
    others = [r for r in rows if r is not lead]
    tail = ("" if not others else
            " " + "; ".join(f"{r.get('route_name')}: {_sentence(r.get('reason') or 'could not take over')}"
                            for r in others[:3]))
    detail = scrub("; ".join(f"{r.get('route_name')} {r.get('model')}: {r.get('reason')}"
                             for r in rows) or str(view.get("reason") or ""))
    carry = {"agent": view.get("agent") or "spec", "route": lead.get("route") or "",
             "route_name": name, "reset_at": reset,
             "entries": [{k: r.get(k) for k in ("route", "route_name", "route_kind", "model",
                                                "outcome", "kind", "reason", "reset_at")}
                         for r in rows][:6]}

    # The paid backups that could take over once the person allows them for
    # this conversation (``spec.paid_approval``): the page asks first.
    approval = [r for r in view.get("approval") or [] if isinstance(r, dict)][:5]

    # Returns the failure dict, adding the paid-backup offer to the recovery when there is one.
    def out(kind: str, error: str, recovery: str) -> dict:
        if approval:
            names = " or ".join(f"{r.get('route_name')}" for r in approval)
            recovery = (f"{names} can take over, billed per token, if you allow paid backups "
                        f"for this conversation. " + recovery)
        return {"failure": kind, "provider": lead.get("route") or "", "detail": detail,
                "error": error, "recovery": recovery,
                "stop": {**carry, **({"approval": approval} if approval else {})}}
    backup = ("add a backup model for the " + who + " in Agent profiles")
    if stop == "plan_limit":
        if not reset:
            # No time to wait for: only a person's Try again lets it take one
            # attempt (``accounts.grant_retry``), and the page offers it from
            # the limit as it stands then (``limit_help``).
            return out("plan_limit", f"The {who} could not answer: {name} has reached its "
                                     f"usage limit.{tail}",
                       f"{name} did not say when it resets. Choose Try again when you are "
                       f"ready: it allows one attempt and retries this saved message. Or {backup}.")
        return out("plan_limit", f"The {who} could not answer: {name} has reached its usage "
                                 f"limit.{tail}",
                   f"It resets {_at(reset)}. Retry this saved message after the limit resets, "
                   f"or {backup}.")
    if stop == "plan_auth":
        return out("plan_auth", f"The {who} could not answer: {name} needs to be signed in "
                                f"again.{tail}",
                   f"Reconnect {name} in Model providers, then retry this saved message.")
    if stop == "plan_interrupted":
        return out("plan_interrupted", f"The {who} could not answer: the connection to {name} "
                                       "was interrupted.",
                   "Retry this saved message. Nothing the turn started was lost: your message "
                   "is kept and nothing was billed per token.")
    reasons = "; ".join(f"{r.get('route_name')}: {_sentence(r.get('reason') or 'is not usable')}"
                        for r in rows[:4]) or _sentence(str(view.get("reason") or ""))
    return out("planner_unavailable",
               f"No model saved for the {who} can answer now. {reasons}".strip(),
               f"Reconnect it in Model providers, or choose other models for the {who} in "
               "Agent profiles, then retry this saved message.")


# Classifies a failed turn for the page from the last line of its stderr: the stop markers
# the turn's process writes (PlannerStop, planning_requests.MARKER), the call bound
# (exit 5 with PlannerStop.CALL_LIMIT), a timeout (exit 124), then the provider error's
# type names, status codes and a few fixed phrases, so an authentication failure is not
# taken for an outage, nor a rate limit for either.
# Inputs: allowance is the conversation's spending limit, for the sentence.
# Returns: {"failure", "provider", "detail" (scrubbed), "error", "recovery"} (with "stop"
#   for a plan stop); unrecognised failures keep the exit code and the last 15 lines,
#   scrubbed and bounded, as the detail.
def classify_turn_failure(code: int, err: str, session, allowance: float | None) -> dict:
    import re

    lines = [x.strip() for x in err.strip().splitlines() if x.strip()]
    last = (lines or ["the Task Planner's turn failed"])[-1]
    from harness.agents.spec import PlannerStop
    from harness.runtime.credentials import scrub

    stop = _planner_stop(last)
    if stop is not None:
        return _plan_stop_failure(stop)

    from harness.subscription import planning_requests

    if last.startswith(planning_requests.MARKER):
        # Paused before sending at the conversation's request allowance
        # (harness.subscription.planning_requests): the run page's words.
        try:
            pz = json.loads(last[len(planning_requests.MARKER):])
        except ValueError:
            pz = {}
        used, lim = pz.get("used"), pz.get("limit")
        return {"failure": "planning_requests", "provider": "", "detail": last,
                "error": f"Paused before sending: this conversation used its planning requests "
                         f"({used} of {lim} model requests).",
                "recovery": f"Nothing more was sent. Approve the larger budget to allow "
                            f"{pz.get('new_limit')} in all and retry your saved message, or keep "
                            "it stopped."}

    from harness.workflow import designer

    if code == 5 and last.startswith(designer.CHECK_LIMIT):
        # Every proposal of this message failed Haskap's check: none was shown.
        why = "; ".join((getattr(session, "designer", None) or {}).get("last_problems") or [])
        return {"failure": "designer_check", "provider": "", "detail": last,
                "error": "Designer's proposals did not pass Haskap's check, so none is shown"
                         + (f" (last problem: {why[:300].rstrip('.')})." if why else "."),
                "recovery": "Nothing more was sent. Try again asks Designer again (a new model "
                            "request), or say more about the workflow below."}

    if code == 5 and last.startswith(PlannerStop.CALL_LIMIT):
        n = last[len(PlannerStop.CALL_LIMIT):].strip()
        return {"failure": "call_limit", "provider": "", "detail": last,
                "error": f"Haskap stopped this turn after {n} Task Planner "
                         f"call{'' if n == '1' else 's'}, the most one message may take "
                         f"(HASKAP_PLANNER_MAX_CALLS={n}).",
                "recovery": "Nothing more was sent. Try again lets the Task Planner continue "
                            "(a new model call); or answer below."}

    detail = scrub(last)
    low = last.lower()
    m = re.search(r"\b(anthropic|openai|glm|zai|kimi|moonshot)(?:exception|/|\b)", low)
    # The names Z.ai and Moonshot appear under in an error are the connection
    # cards' own ids (``glm``, ``kimi``), which the credential help looks up.
    prov = {"zai": "glm", "moonshot": "kimi"}.get(m.group(1), m.group(1)) if m else ""
    if not prov:
        model = str(getattr(getattr(session, "spec_model", None), "model", "") or "")
        prov = model.split("/")[0] if "/" in model else ""
    name = _PROVIDER_NAME.get(prov, "The model provider")

    # Returns one classified failure dict.
    def out(kind: str, error: str, recovery: str) -> dict:
        return {"failure": kind, "provider": prov, "detail": detail, "error": error,
                "recovery": recovery}
    if code == 124:
        return out("timeout", "The agent's turn took too long and was stopped.",
                    "Reload in a minute to see anything it saved, then retry this saved message.")
    if "BudgetExceeded" in last or "spend ceiling" in last or "ceiling" in low:
        cap = f"${allowance:.2f}" if allowance is not None else "its limit"
        if "cannot start" in low:
            # Refused at admission (harness.record.budget): the call's worst
            # case does not fit what is left, and nothing was sent.
            return out("allowance", f"This conversation's API spending limit ({cap} in "
                                    f"{getattr(session, 'mode', '') or 'this'} mode) is too small "
                                    "for the Task Planner's next call on this model. Nothing was sent.",
                        "Start a new conversation with a larger API spending limit, or choose a "
                        "cheaper model for the Task Planner.")
        return out("allowance", f"This conversation has used its API spending limit ({cap} in "
                                f"{getattr(session, 'mode', '') or 'this'} mode).",
                    "Nothing more can be spent here. Start a new conversation if the task needs more.")
    if "authenticationerror" in low or "authentication_error" in low or re.search(r"\b401\b", low) \
            or "invalid x-api-key" in low or "api key is invalid" in low or "incorrect api key" in low \
            or "refused the key" in low or "rejected the key" in low:
        # The last two are how a saved chain says it ran out because a
        # connection refused its key (harness.agents.chain), which is this
        # failure whatever the provider's own wording was.
        return out("auth", f"{name} rejected the API key.",
                    (f"Update the {name} API key, then retry this saved message."
                              if prov in _PROVIDER_NAME else
                              "Update the API key, then retry this saved message."))
    if "ratelimiterror" in low or "rate_limit" in low or re.search(r"\b429\b", low):
        return out("rate_limit", f"{name} is limiting requests from this key.",
                    "Wait a few minutes, then retry this saved message.")
    if any(k in low for k in ("serviceunavailable", "internalservererror", "overloaded",
                              "apiconnectionerror", "503", "502", "529", "service unavailable")):
        return out("provider_unavailable", f"{name} did not answer.",
                    "Retry this saved message; if it keeps failing, the provider may be down.")
    if "timeout" in low:
        return out("timeout", f"{name} took too long to answer.",
                    "Retry this saved message.")
    # Nothing recognised it: what the process said last, bounded and redacted, and
    # how it exited, so the record itself says what went wrong (one line rarely
    # does: a traceback's last line, a log line written after the turn).
    detail = scrub(f"exit {code}: " + "\n".join(lines[-15:]))[-1900:]
    return out("failed", "The agent's turn failed.", recovery="Retry this saved message.")


# Answers one HTTP request. Every request is checked for a loopback Host header (or the
# remote-access address through the gateway) first, then the few public routes are
# answered, and everything else only with the owner's session (_locked); a POST, PUT or
# DELETE must also pass _write_is_same_site. "state" (the UIState) is set by serve() on
# a subclass.
class Handler(BaseHTTPRequestHandler):
    server_version = "haskap-ai-ui"
    state: UIState

    # ---- plumbing --------------------------------------------------------

    # Writes no access log (the harness keeps its own audit log).
    def log_message(self, fmt: str, *args) -> None:
        return  # the harness has an audit log; this does not need a second one

    # Reads the request line and headers (BaseHTTPRequestHandler); then the viewer's time zone
    # the page sent (harness.ui.clock.HEADER) holds for the clock times in sentences written
    # while this request is answered, none when it sent none.
    def parse_request(self) -> bool:
        ok = super().parse_request()
        from harness.ui import clock

        clock.use_zone(self.headers.get(clock.HEADER) if ok else None)
        return ok

    # Tells whether the request's Host header names a loopback host, or the remote-access
    # address while remote access is on and the request came through the gateway
    # (_via_gateway). Anything else is refused by the callers, so a page elsewhere cannot
    # rebind its own name onto this server.
    def _host_is_loopback(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in _LOOPBACK_HOSTS or self._via_gateway()

    # Tells whether the request is for the remote-access address, with remote access on, an
    # X-Forwarded-For header, a Host equal to the saved address, and a caller that is not a
    # sandboxed process (a run on this computer can reach this port and write its own
    # forwarding headers).
    def _via_gateway(self) -> bool:
        r = self.state.remote
        return bool(r.enabled and self.headers.get("X-Forwarded-For")
                    and (self.headers.get("Host") or "").lower() == r.netloc
                    and not self._caller().sandboxed)

    # Returns which process connected (harness.access.peers.of_connection), looked up once
    # per connection and only when asked.
    def _caller(self):
        if getattr(self, "_peer", None) is None:
            from harness.access import peers

            self._peer = peers.of_connection(self.connection)
        return self._peer

    # Tells whether any proxy forwarding header is present (the HTTPS gateway connects over
    # loopback, and these headers are how it shows).
    def _forwarded(self) -> bool:
        return any(self.headers.get(h) for h in _FORWARDING_HEADERS)

    # Tells whether the request comes from a browser on this computer connected directly: a
    # loopback Host and no forwarding header (an SSH tunnel counts, the gateway does not).
    # It never lets a request in by itself (every request still needs the owner's session,
    # or a setup grant for the setup routes); it is a further condition on a few routes:
    # setup (enrolling or recovering the owner), remote access (enable, disable, check),
    # execution host changes (all but test), and starting the ChatGPT sign-in.
    def _is_local(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in _LOOPBACK_HOSTS and not self._forwarded()

    # Returns why a write from another site is refused, or "" if it is not one. The loopback
    # bind and the Host check stop a remote address but not a page the user is visiting
    # from posting to 127.0.0.1 with a simple request (a text/plain body can be shaped into
    # JSON), so a write must look like the page's own fetch: an Origin, when sent, that is a
    # loopback host on this server's port (or the remote-access origin through the gateway),
    # never "null", and, unless json_body is False (a DELETE, which a cross-site page cannot
    # send without a preflight this server never answers), Content-Type application/json.
    def _write_is_same_site(self, *, json_body: bool = True) -> str:
        origin = self.headers.get("Origin")
        r = self.state.remote
        if origin and r.enabled and origin == r.origin and self.headers.get("X-Forwarded-For"):
            origin = None       # the remote-access address, through the gateway
        if origin and origin != "null":
            parsed = urlparse(origin)
            host = parsed.hostname or ""
            if host not in _LOOPBACK_HOSTS:
                return f"cross-site request from {host or origin!r}"
            # Loopback on another port is another site: a dev server an
            # agent started, say. Only this server's own pages may write.
            if parsed.port != self.server.server_address[1]:
                return f"cross-site request from port {parsed.port}"
        elif origin == "null":
            return "opaque origin"
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if json_body and ctype != "application/json":
            return f"a write must be application/json, not {ctype or 'nothing'!r}"
        return ""

    # Returns why a credential may not be entered over this request, or "": a request a
    # proxy forwarded is accepted only with remote access on and X-Forwarded-Proto https; a
    # direct loopback connection crossed no network.
    def _secret_transport(self) -> str:
        if not self.headers.get("X-Forwarded-For"):
            return ""
        if not self.state.remote.enabled:
            return "this request came through a proxy, and remote access is not enabled"
        if (self.headers.get("X-Forwarded-Proto") or "").lower() != "https":
            return "a key can be entered from another computer only over HTTPS"
        return ""

    # Sends payload with status and the headers every answer carries (no framing, no
    # sniffing, no referrer, the given Cache-Control) and policy as its
    # Content-Security-Policy when given. The status is kept for do_POST (_sent_status).
    def _send(self, status: int, payload: bytes, ctype: str, *, policy: str = "",
              cache: str = "no-store") -> None:
        self._sent_status = status
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        # Nothing here is meant to be embedded anywhere else, sniffed as
        # another type, or to leak its URL onward.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache)
        if policy:
            self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(payload)

    # Sends obj as a JSON answer with status.
    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, default=str).encode(), "application/json")

    # Sends payload as a file the browser saves (Content-Disposition attachment, the name
    # reduced to [A-Za-z0-9._-]), not stored by caches.
    def _download(self, payload: bytes, name: str, ctype: str) -> None:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    # Returns the request's JSON object, or {} when there is none, it is over MAX_BODY, or
    # it is not a JSON object.
    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        try:
            obj = json.loads(self.rfile.read(length))
        except ValueError:
            return {}
        return obj if isinstance(obj, dict) else {}

    # ---- routes ----------------------------------------------------------

    # Returns the owner session the request carries (X-Haskap-Session), or None.
    def _session_header(self) -> str | None:
        return self.headers.get(SESSION_HEADER)

    # Returns the setup grant the request carries (setup_routes.SETUP_HEADER), or None.
    def _setup_header(self) -> str | None:
        from harness.ui import setup_routes as sr

        return self.headers.get(sr.SETUP_HEADER)

    # Returns the browser's address for the sign-in rate limits: the gateway's
    # X-Forwarded-For for a request it forwarded to the remote-access address, else the
    # connection's; for the sign-in steps and forwarded requests the caller's PID namespace
    # is appended, so a sandboxed caller's failed sign-ins count against itself.
    def _client(self) -> str:
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd and self._via_gateway():
            return fwd
        address = self.client_address[0]
        if self.path.startswith("/api/auth/") or self._forwarded():
            ns = self._caller().namespace
            if ns:
                return f"{address}|{ns}"
        return address

    # Refuses a request without a valid owner session (UIState.authorised): every route but
    # the page, its assets, /healthz, the sign-in steps and the setup steps. The same check
    # applies on this computer, through the gateway and through a tunnel. The 401 answer
    # says nothing else (not whether sign-in is set up, not what exists).
    # Returns: True when the request was answered (refused), False when it may go on.
    def _locked(self) -> bool:
        if self.state.authorised(self._session_header(), client=self._client()):
            return False
        self._json(401, {"error": "Sign in to use Haskap.", "locked": True})
        return True

    # Answers the setup routes (harness.ui.setup_routes) only with a setup grant from a
    # local browser (setup_routes.authorize with _is_local): GET /api/setup/status, POST
    # /api/setup/owner, /resend and /verify; anything else is 404 and nothing else is opened.
    # The caller has already checked the Host and, for POST, the same-site rule.
    def _setup(self, method: str, path: str) -> None:
        from harness.ui import setup_routes as sr

        token = self._setup_header() or ""
        mode = sr.authorize(token, local=self._is_local())
        if not mode:
            return self._json(*sr.refused(sr.refusal(token, local=self._is_local())))
        origin = self._origin()
        if method == "GET":
            if path != "/api/setup/status":
                return self._json(404, {"error": "no such endpoint"})
            return self._json(200, sr.status(mode, token, origin=origin))
        body = self._body()
        if path == "/api/setup/owner":
            return self._json(*sr.submit(mode, token, body, client=self._client(),
                                         origin=origin))
        if path == "/api/setup/resend":
            return self._json(*sr.resend(mode, token, body))
        if path == "/api/setup/verify":
            return self._json(*sr.verify(mode, token, body, client=self._client(),
                                         user_agent=self.headers.get("User-Agent") or ""))
        return self._json(404, {"error": "no such endpoint"})

    # Returns the address the browser is on: the remote-access origin through the gateway;
    # behind a desktop app, the address its window opens (harness.runtime.desktop_host:
    # http://127.0.0.1:<published port>, which the backend's own Host header can differ
    # from, e.g. localhost); else "http://<Host header>". Only names the address in setup
    # status and code emails; no check uses it.
    def _origin(self) -> str:
        if self._via_gateway():
            return self.state.remote.origin
        from harness.runtime import desktop_host

        desktop = desktop_host.client_origin(self.server.server_address[1])
        if desktop and self._is_local():
            return desktop
        return f"http://{self.headers.get('Host') or ''}"

    # Answers GET /api/auth/status without a session (which screen a signed-out page shows,
    # and whether this request is signed in; never who the owner is).
    # Returns: True when answered.
    def _access_get(self, path: str, query: dict) -> bool:
        from harness.access import web as access_web

        del query
        if path == "/api/auth/status":
            # Which screen a signed-out page shows. Not who the owner is.
            from harness import desktop_host

            answer = {**access_web.public_status(),
                      "signed_in": self.state.authorised(self._session_header(), client=self._client())}
            # Behind a desktop app, how its menus replace ./setup.sh on the sign-in and setup
            # screens (harness.desktop_host); absent on a Linux installation.
            if (desktop := desktop_host.describe()) is not None:
                answer["desktop"] = desktop
            self._json(200, answer)
            return True
        return False

    # Answers the sign-in steps without a session (POST /api/auth/sign-in, verify, resend,
    # cancel, repair through harness.access.web); a pending sign-in is no session.
    # Returns: True when the path is under /api/auth/ (answered, 404 for an unknown step).
    def _access_post(self, path: str) -> bool:
        from harness.access import web as access_web

        if not path.startswith("/api/auth/"):
            return False
        access = access_web.default()
        body = self._body()
        if path == "/api/auth/sign-in":
            res = access.sign_in(body, client=self._client(), origin=self._origin())
        elif path == "/api/auth/verify":
            res = access.verify(body, client=self._client(),
                                user_agent=self.headers.get("User-Agent") or "")
        elif path == "/api/auth/resend":
            res = access.resend(body)
        elif path == "/api/auth/cancel":
            res = access.cancel(body)
        elif path == "/api/auth/repair":
            res = access.repair(body)
        else:
            res = access_web.Result(404, {"error": "no such endpoint"})
        self._json(res.status, res.body)
        return True

    # Answers OpenAI's sign-in callback at this server's own port, in the desktop app's
    # container only (openai_signin.app_callback): there the browser that signed in (the
    # system browser, without the owner's session) cannot reach any other port. The
    # attempt's state, PKCE verifier and ID-token checks authorise it, as they do at the
    # attempt's own listener elsewhere; the query (it carries a code) is never logged.
    # Returns: True when answered; False elsewhere (the path is then like any other).
    def _openai_callback(self, raw_query: str) -> bool:
        from harness.subscription import openai_signin

        if not openai_signin.app_callback():
            return False
        status, page = self.state.openai_callback(dict(parse_qsl(raw_query)))
        self._send(status, page, "text/html; charset=utf-8",
                   policy="default-src 'none'; style-src 'unsafe-inline'")
        return True

    # Answers every read. Checks the Host first (403 "loopback only"), then answers without a
    # session only /healthz, GET /api/auth/status, GET /api/setup/status (setup grant from
    # a local browser), the page (with PAGE_POLICY) and its assets (by name from
    # ASSET_FILES, versioned caching with ETag and 304). Everything else, an unknown path
    # included, needs the owner's session (_locked). Owner routes read records and settings
    # (meta, runs, GitHub, providers, agent profiles, defaults, settings, search, sign-in
    # attempts, hosts, planner, library, install, setup, teams, access, team, sessions,
    # attachments, tickets, a run's live view, graph (ETag/304), context and briefs, evidence,
    # diff, patch, records, tool output, its Git plan and status, its commit-message drafts,
    # troubleshooting summary and report download, and specialist artifacts). Run page data and records are passed through
    # UIState.page_cleaned or a Redactor (the asking session included); an artifact is served
    # only from the run's specialists/ folder or its report.md, resolved inside the run
    # directory, with a known suffix, at most 50 MiB.
    # Side effects: Some reads ask GitHub (/api/github, a run's diff, /git, and /git/status
    #   unless ?live=0), git (branches), or start a child (a conversation's /verification
    #   probes the test runner in the sandbox; a run's first /drafts starts a sandboxed
    #   "harness git-draft" child in the background).
    def do_GET(self) -> None:
        if not self._host_is_loopback():
            return self._json(403, {"error": "loopback only"})
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)

        if path == "/healthz":
            # Public and empty of detail: what the gateway's health check and
            # a reconnecting page need to know, that this server answers.
            return self._json(200, {"ok": True})

        if self._access_get(path, query):
            return None

        if path == "/api/setup/status":
            return self._setup("GET", path)

        # The page and its static files hold no data: the sign-in screen is
        # drawn from them, in the product's font, with its logo. Everything
        # the page shows after that comes through a route below the lock.
        if path in ("/", "/index.html"):
            return self._send(200, page_bytes(self.state.demo), "text/html; charset=utf-8",
                              policy=PAGE_POLICY)

        if path == "/favicon.ico" or path.startswith("/assets/"):
            name = "favicon.ico" if path == "/favicon.ico" else path[len("/assets/"):]
            found = ASSET_FILES.get(name)
            if found is None:
                return self._json(404, {"error": "no such asset"})
            # By version: the page's own (?v= its digest) kept for good; any
            # other asked again each time, 304 while unchanged.
            from harness.ui import asset_version

            cache, etag = asset_version.cache_policy(found, (query.get("v") or [""])[0])
            if (self.headers.get("If-None-Match") or "").strip() == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache)
                self.end_headers()
                return None
            body = found.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", _ASSET_TYPES[found.suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", cache)
            self.send_header("ETag", etag)
            self.end_headers()
            self.wfile.write(body)
            return None

        if path.startswith("/cad-frame/"):
            # The run page's model frame: fixed files, no data (the page sends it the model),
            # its own policy, embeddable by this server's page only (harness.ui.cad_model).
            from harness.ui import cad_model

            found = cad_model.frame_file(path[len("/cad-frame/"):])
            if found is None:
                return self._json(404, {"error": "no such file"})
            self.send_response(200)
            self.send_header("Content-Type", found[1])
            self.send_header("Content-Length", str(len(found[0])))
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Security-Policy", cad_model.FRAME_POLICY)
            self.end_headers()
            self.wfile.write(found[0])
            return None

        if path.startswith("/model3d-frame/"):
            # The Results tab's 3D viewer of a glTF result: fixed files and three.js pinned by
            # sha256, no data (the page sends it the model), sandboxed by its own policy (an
            # opaque origin, no network), embeddable by this server's page only
            # (harness.ui.model_frame).
            from harness.ui import model_frame

            found = model_frame.frame_file(path[len("/model3d-frame/"):])
            if found is None:
                return self._json(404, {"error": "no such file"})
            self.send_response(200)
            self.send_header("Content-Type", found[1])
            self.send_header("Content-Length", str(len(found[0])))
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            # Its opaque origin loads these module scripts as cross-origin requests.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Security-Policy", model_frame.policy())
            self.end_headers()
            self.wfile.write(found[0])
            return None

        if path.startswith("/pdf-frame/"):
            # The Results tab's PDF viewer: fixed files and pdf.js pinned by sha256, no data
            # (the page sends it the PDF), sandboxed by its own policy (an opaque origin, no
            # network, no worker), embeddable by this server's page only (harness.ui.pdf_view).
            from harness.ui import pdf_view

            found = pdf_view.frame_file(path[len("/pdf-frame/"):])
            if found is None:
                return self._json(404, {"error": "no such file"})
            self.send_response(200)
            self.send_header("Content-Type", found[1])
            self.send_header("Content-Length", str(len(found[0])))
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            # Its opaque origin loads these module scripts as cross-origin requests.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Security-Policy", pdf_view.POLICY)
            self.end_headers()
            self.wfile.write(found[0])
            return None

        if path.startswith("/result-frame/"):
            # A run's web or game build in the run page's frame (harness.ui.result_view): only
            # with a short-lived token a signed-in request made for that one result, read only,
            # never to a sandboxed process, sandboxed by its own policy (an opaque origin, no
            # network), embeddable by this server's page only.
            from harness.ui import result_view

            if self._caller().sandboxed:
                return self._json(403, {"error": "not for a sandboxed process"})
            rest = path[len("/result-frame/"):]
            status, body, ctype = result_view.frame_file(rest)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            # The frame's opaque origin loads its own scripts, modules and WebAssembly as
            # cross-origin requests: allowed for these files only (the token is the secret).
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Security-Policy", result_view.frame_policy(
                self.headers.get("Host") or "", rest))
            self.end_headers()
            self.wfile.write(body)
            return None

        if path == "/auth/callback" and self._openai_callback(url.query):
            return None

        # Everything else needs the owner's session, including a path that
        # does not exist: a signed-out browser learns nothing from the answer.
        if self._locked():
            return None

        # The catalog pages, Settings > Approval and a run's Results (harness.ui.entries_routes);
        # the new Task Planner, Designer and group chat (harness.ui.agents_routes).
        from harness.ui import agents_routes, entries_routes

        if entries_routes.get(self, path, query) or agents_routes.get(self, path, query):
            return None

        if path == "/api/voice/status":
            # Whether voice input is ready here (harness.voice.route.status): a read, so a page
            # being drawn sends nothing but GETs.
            from harness.voice import route as voice_route

            return self._json(*voice_route.status())

        if path == "/api/system/checks":
            if not self._is_local():
                return self._json(403, {"error": "System checks are available on the execution computer only."})
            from harness.runtime import system_checks
            return self._json(200, system_checks.snapshot())

        if path == "/api/meta":
            # Which repository this instance will build in. Two UIs on two
            # projects look identical otherwise, and the run button is the
            # last place to find out you are pointed at the wrong one.
            from harness.github.remote import GITHUB_WEB, repo_of
            # Nothing is targeted until someone chooses it. The config's
            # default is not a choice (for this repository it is the
            # harness itself), so it is not offered as one.
            target = self.state.target_path()
            import socket

            from harness import VERSION_LABEL
            from harness import desktop_host as desktop_wording
            from harness.catalog.enforcement import known_models, model_info
            from harness.runtime import desktop_host

            return self._json(200, {
                "version": VERSION_LABEL,
                "repo_path": str(target) if target else "",
                "demo": self.state.demo,
                # The catalogue's names, so a page never guesses one from an id.
                "model_names": {m: model_info(m).get("name") or m for m in known_models()},
                # The execution computer, by name: a browser on another
                # device must not read "this computer" as itself.
                # Behind the desktop app's container the host name is the container's
                # id; the page then says "the execution computer" (desktop_host).
                "host_name": desktop_host.display_host_name(socket.gethostname()),
                # "container", "native" or "": whether a desktop app's window, not a
                # browser, shows this page (harness.runtime.desktop_host.kind).
                "desktop_host": desktop_host.kind(),
                "repo_chosen": self.state.target_chosen(),
                # The repository chosen last that this start could not choose
                # again, and why (``restore_target``); None otherwise.
                "repo_not_restored": ({k: self.state.target_restore[k] for k in ("path", "why")}
                                      if (self.state.target_restore or {}).get("why")
                                      and not self.state.target_chosen() else None),
                # Against the GitHub this UI publishes to, as everywhere else.
                "repo_github": (repo_of(Path(target), base=self.state.github_git or GITHUB_WEB)
                                if target and Path(target).is_dir() else None),
                # `owner/name` when the target is a managed GitHub clone: a
                # local repository, available whether or not GitHub is
                # connected (the page says the two apart).
                "repo_clone_of": (self.state._managed_clone_of(Path(target))
                                  if target else None),
                "repo_branch": self._branch_of(Path(target)) if target else "",
                # Outcome statuses, their short label and their sentence:
                # `ready_for_pr` is a key, not a thing to show anyone.
                "statuses": reader.status_table(),
                "role_names": reader.role_name_table(),
                # Agent profiles' display names by id ("lead-researcher": "Lead
                # Researcher"): a run's agents are named as its profiles are.
                "profile_names": reader.profile_name_table(),
                # Milestone and operation states on the run page (harness.ui.story).
                "step_states": story.STATE_TABLE,
                # Behind a desktop app, the menu actions that replace ./setup.sh and its
                # subcommands (harness.desktop_host); None on a Linux installation.
                "desktop": desktop_wording.describe(),
            })

        if path == "/api/runs":
            return self._json(200, {"runs": self.state.page_cleaned(
                self._run_list(), session=self._session_header() or "",
                fields=("objective", "label", "reason", "error", "display_label"))})

        if path == "/api/github":
            return self._json(200, self.state.github_status())

        if path == "/api/github/repos":
            return self._json(200, self.state.github_repos())

        if path == "/api/providers":
            return self._json(200, self.state.providers(local=self._is_local()))

        if path.startswith("/api/custom/"):
            # Custom agents and workflows (harness.ui.custom_routes).
            from harness.ui import custom_routes

            return self._json(*custom_routes.answer(self.state, "GET", path, {}))

        if path == "/api/agent-profiles":
            return self._json(200, self.state.agent_profiles())

        if path == "/api/profile-defaults":
            # ``include``: the customised profiles ticked to be replaced too.
            include = [x for x in (query.get("include") or [""])[0].split(",") if x]
            skip = [x for x in (query.get("skip") or [""])[0].split(",") if x]
            return self._json(200, self.state.profile_defaults(include, skip))

        if path.startswith("/api/agent-profiles/") and path.endswith("/options"):
            return self._json(*self.state.agent_profile_options(
                path[len("/api/agent-profiles/"):-len("/options")]))

        if path == "/api/request-settings":
            # Settings → Execution: the ceiling of a run's default request
            # limit (harness.runtime.request_settings). Reads a local file.
            from harness.runtime import request_settings

            return self._json(200, {"settings": request_settings.current().view()})
        if path == "/api/token-settings":
            # Settings → Execution: the token limits (harness.runtime.token_settings),
            # with how each connection holds them. Reads a local file.
            from harness.runtime import token_settings
            from harness.subscription import token_enforcement

            return self._json(200, {"settings": token_settings.current().view(),
                                    "routes": token_enforcement.routes_view()})

        if path == "/api/library/items":
            query = parse_qs(url.query)
            return self._json(200, self.state.library_answer(
                {key: values[0] for key, values in query.items() if values}))
        if path == "/api/library/storage":
            return self._json(200, self.state.library_storage())
        if path == "/api/risk-checker":
            from harness.runtime import download_scope

            return self._json(200, {"enabled": download_scope.enabled()})

        if path == "/api/web-search":
            # Settings → Models & usage and each profile's Web search
            # (harness.ui.search_settings_view): local records only.
            from harness.ui import search_settings_view

            return self._json(200, search_settings_view.view())

        if path == "/api/providers/claude-code/signin/attempt":
            return self._json(200, self.state.claude_signin_attempt())

        if path.startswith("/api/providers/kimi-code/signin/attempt/"):
            return self._json(200, self.state.kimi_signin_attempt(
                path[len("/api/providers/kimi-code/signin/attempt/"):]))

        if path.startswith("/api/subscriptions/openai/attempt/"):
            return self._json(200, self.state.subscription_attempt(
                path[len("/api/subscriptions/openai/attempt/"):]))

        if path == "/api/hosts":
            needs = [n for n in (query.get("needs") or [""])[0].split(",") if n]
            return self._json(200, self.state.hosts(needs))

        if path == "/api/planner":
            # "catalog": the connection a new conversation's Task Planner runs on
            # (harness.ui.plan_runs.catalog_connection), "" when today's planner answers.
            from harness.ui import plan_runs

            opts = self.state.planner_options()
            if isinstance(opts, dict):
                opts = {**opts, "catalog": plan_runs.catalog_connection(opts.get("selected"))}
            return self._json(200, opts)

        if path == "/api/library":
            import contextlib

            from harness.ui import team as team_mod

            caps = set()
            with contextlib.suppress(Exception):
                caps = set((self.state.hosts([])["hosts"] or [{}])[0].get("capabilities") or [])
            return self._json(200, team_mod.library(capabilities=caps))

        if path == "/api/install":
            # What ./setup.sh installed and what sign-in uses, for the page
            # that ends setup and for Settings; never a secret.
            from harness import install

            port = self.server.server_address[1]
            answer = {"components": [c.view() for c in install.components()],
                      "steps": install.config_steps(port)}
            from harness.runtime import app_install

            if app_install.available() and self._is_local():
                # The native Mac app installs components from its page (POST /api/install).
                answer["app_install"] = app_install.snapshot()
            return self._json(200, answer)

        if path == "/api/install/job":
            from harness.runtime import app_install

            if not app_install.available():
                return self._json(404, {"error": "not found"})
            if not self._is_local():
                return self._json(403, {"error": "Installs are available in the Haskap app on this Mac only."})
            return self._json(200, app_install.snapshot())

        if path == "/api/setup":
            # Returns the first value of a query parameter, or default.
            def one(name, default=""):
                return (query.get(name) or [default])[0]
            try:
                n = int(one("builders", "0")) or None
                option = int(one("option", "-1"))
                option = option if option >= 0 else None
            except ValueError:
                n = None
                option = None
            # Who leads, as "builder:lead-builder,research:lead-researcher"; absent
            # means the Task Planner's proposal (or none), present (even empty)
            # means exactly this.
            variants = None
            raw = parse_qs(url.query, keep_blank_values=True).get("variants")
            if raw is not None:
                variants = {k.strip(): v.strip() for k, _, v in
                            (x.partition(":") for x in raw[0].split(",")) if k.strip() and v.strip()}
            # The workflows, in order, as "prepare,implement,..."; absent
            # means the Task Planner's proposal (or the default stack).
            raw_stack = parse_qs(url.query, keep_blank_values=True).get("stack")
            return self._json(200, self.state.setup(
                one("session"), n, variants=variants, continuation=one("continuation"),
                stack=[x.strip() for x in raw_stack[0].split(",") if x.strip()]
                if raw_stack is not None else None,
                custom_workflow=one("custom_workflow"), option=option))

        if path == "/api/teams":
            from harness.runtime import saved_teams
            return self._json(200, {"teams": saved_teams.list_teams()})

        if path == "/api/compute":
            return self._json(200, self.state.compute_answer())

        if path == "/api/access":
            return self._json(200, self.state.access(local=self._is_local(),
                                                     current=self._session_header()))

        if path == "/api/team":
            try:
                return self._json(200, self.state.team((query.get("mode") or [""])[0]))
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": f"cannot load the team: {exc}"})

        if path.startswith(("/api/run/", "/api/session/")) and path.endswith(("/report", "/troubleshooting")):
            # Troubleshooting: the readable summary the page shows
            # (/troubleshooting) and the same thing with every record, as a
            # file to save (/report). Both are built from the one run's or
            # conversation's own records, redacted, and behind the owner's
            # sign-in like every other read.
            kind = "run" if path.startswith("/api/run/") else "session"
            tail = "/report" if path.endswith("/report") else "/troubleshooting"
            ident = path[len(f"/api/{kind}/"):-len(tail)]
            status, report = self.state.troubleshooting_report(
                kind, ident, session=self._session_header() or "", events=tail == "/report")
            if status != 200 or tail == "/troubleshooting":
                return self._json(status, report)
            return self._download(json.dumps(report, indent=1, default=str).encode(),
                                  f"haskap-{kind}-{ident}-report.json", "application/json")

        if path.startswith("/api/run/") and path.endswith("/interruptions"):
            run_id = path[len("/api/run/"):-len("/interruptions")]
            return self._json(200, self.state.interruptions_answer(run_id))

        if path.startswith("/api/run/") and path.endswith("/board"):
            run_id = path[len("/api/run/"):-len("/board")]
            return self._json(200, self.state.board_answer(run_id))

        if path.startswith("/api/run/") and path.endswith("/preview"):
            run_id = path[len("/api/run/"):-len("/preview")]
            return self._json(200, self.state.preview_answer(run_id))

        if path.startswith("/api/run/") and path.endswith("/preview-content"):
            run_id = path[len("/api/run/"):-len("/preview-content")]
            try:
                target, meta = self.state.preview_content(
                    run_id, str((query.get("artifact") or [""])[0]),
                    int((query.get("version") or ["0"])[0]))
            except (ValueError, OSError) as exc:
                return self._json(404, {"error": str(exc)})
            media = meta["media"] if meta["media"] != "model/step" else "application/octet-stream"
            if media == "text/markdown":
                media = "text/plain; charset=utf-8"
            return self._send(200, target.read_bytes(), media, cache="max-age=60")

        if path.startswith("/api/run/") and path.endswith("/artifact"):
            # A specialist's evidence, read from inside the run's own record
            # directory only: screenshots, traces, steps and logs.
            run_id = path[len("/api/run/"):-len("/artifact")]
            found = reader.find_run(self.state.roots, run_id)
            if found is None:
                return self._json(404, self._not_written_yet(run_id))
            rel = (query.get("path") or [""])[0]
            root = Path(found[1]).resolve()
            target = (root / rel).resolve()
            kinds = {".png": "image/png", ".json": "application/json; charset=utf-8",
                     ".log": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                     ".md": "text/plain; charset=utf-8", ".zip": "application/zip"}
            if (not rel or root not in target.parents or target.suffix not in kinds
                    or not (target.is_relative_to(root / "specialists") or target == root / "report.md")
                    or not target.is_file() or target.stat().st_size > 50 << 20):
                return self._json(404, {"error": "no such artifact in this run"})
            return self._send(200, target.read_bytes(), kinds[target.suffix], cache="max-age=60")

        if path.startswith("/api/run/") and path.endswith("/revision"):
            # The revision asked of this run and, for a revision run, what it revises
            # (UIState.revision_view). Read-only.
            run_id = path[len("/api/run/"):-len("/revision")]
            return self._json(200, self.state.revision_view(run_id) or {"revision": None})

        if path.startswith("/api/run/") and path.endswith("/action-progress"):
            # The stages of the run's last approved Git operation or revision, from their
            # records and the liveness of the process doing it (UIState.action_progress), for
            # the Approve tab's stage indicator. Read-only.
            run_id = path[len("/api/run/"):-len("/action-progress")]
            try:
                got = self.state.action_progress(run_id)
            except Exception:  # noqa: BLE001 - a view, never a reason the page fails
                got = None
            return self._json(200, {"progress": got})

        if path.startswith("/api/run/") and path.endswith("/live"):
            # The lane view. Read-only: it opens the run's files and returns
            # what they say right now. A finished
            # run answers with its outcome; there is nothing to replay.
            run_id = path[len("/api/run/"):-len("/live")]
            found = reader.find_run(self.state.roots, run_id)
            if found is None:
                return self._json(404, self._not_written_yet(run_id))
            # The owner's approval mode, applied once the run's checks have finished (before
            # the view is read, so it shows the result) and said on the page
            # (harness.ui.approval_mode). Never raises.
            from harness.ui import approval_mode

            mode_view = approval_mode.settle(self.state, run_id, found[1])
            try:
                live = self.state.reconcile(run_id, reader.live_view(
                    found[1], destination=self.state.destination_of(found[1])))
                live["approval_mode"] = mode_view
                # How many results its catalog entries recorded (the Results tab,
                # harness.ui.result_view).
                from harness.ui import result_view

                live["results_count"] = len(result_view.recorded(found[1]))
                # Acceptance criteria and what covers each (harness.ui.completeness_view).
                from harness.ui import completeness_view

                completeness_view.apply(live, found[1])
                # Each criterion's evidence state, documentation results and scope
                # classes (harness.ui.evidence_view), for the Review tab.
                live["evidence"] = self.state.evidence_report(found[1])
                context = self.state.run_context(found[1], live)
                context["builders"] = self.state.builder_names(found[1])
                # A run that refused to start: its recorded reason, not a fault.
                from harness.ui import fault_view

                live["refused"] = fault_view.refused_of(found[1])
                # Its conversation, number and relation, and the breadcrumb's title and
                # project, as the sidebar names them (harness.ui.run_naming).
                from harness.ui import run_naming

                try:
                    live["naming"] = run_naming.for_run(self.state, run_id)
                    # Its conversation (or its own entry) in Trash or deleted: it takes no
                    # write but Stop, and the page says why (conversation_care.run_hold).
                    from harness.ui import conversation_care

                    live["conversation_hold"] = conversation_care.run_hold(self.state, run_id)
                    # A run its refusal names (a working copy held by another run) is named
                    # as the sidebar names it, not by its id.
                    if live["refused"] and live["refused"].get("detail"):
                        live["refused"]["detail"] = run_naming.named_text(
                            self.state, live["refused"]["detail"])
                except Exception:  # noqa: BLE001 - a name, never a reason the page fails
                    live["naming"] = live.get("naming")
                # A loop run's workflow and where it stands, for its header and
                # its Pause button (harness.ui.context_view).
                from harness.ui import context_view

                live["loop"] = context_view.loop_of(found[1])
                context_view.with_names(live, found[1])
                # A revision after Request changes: the one asked of this run, and what
                # this run revises when it is one (UIState.revision_view).
                try:
                    live["revision"] = self.state.revision_view(run_id)
                except Exception:  # noqa: BLE001 - a view, never a reason the page fails
                    live["revision"] = None
                # The stages of the last approved Git operation or revision
                # (UIState.action_progress), for the Approve tab's stage indicator.
                try:
                    live["action_progress"] = self.state.action_progress(
                        run_id, view=live["revision"])
                except Exception:  # noqa: BLE001 - a view, never a reason the page fails
                    live["action_progress"] = None
                # A paused or interrupted run whose working copy is not where
                # it was: the page's Locate and Restore (harness.ui.working_copy).
                if found[0] == "live":
                    live["working_copy_recovery"] = working_copy.panel_for(
                        self.state.config, found[1], live)
                    # The original moved on since the pause: said, and starting
                    # again from it offered as its own choice (harness.runtime.newer_base).
                    from harness.runtime import newer_base

                    try:
                        live["origin_moved"] = newer_base.notice(found[1], live)
                    except Exception:  # noqa: BLE001 - a notice, never a reason the page fails
                        live["origin_moved"] = None
                    from harness.record.statuses import (
                        RESUMABLE,
                        RESUMABLE_WITH_APPROVAL,
                    )

                    # What a resume would do, by resume-preview's computation: the
                    # page's resume notes and whether it would start at all.
                    status = (live.get("outcome") or {}).get("status") or ""
                    # A run whose process ended without an outcome is resumed too.
                    lost = bool((live.get("phase") or {}).get("lost"))
                    if not live.get("running") and (
                            lost or status in RESUMABLE | RESUMABLE_WITH_APPROVAL):
                        from harness.ui import resume_words

                        live["resume_preview"] = resume_words.summary(found[1], self.state.config_path)
                        # The search connection a resume would use, and what the
                        # person may choose instead (harness.research.search_switch).
                        try:
                            from harness.research import search_switch

                            saved_def = workflow_def_saved(found[1])
                            live["search_switch"] = ({
                                **search_switch.choices(saved_def),
                                "history": [{k: e.get(k) for k in (
                                    "run_id", "from_name", "to_name", "by", "reason", "at")}
                                    for e in search_switch.history(found[1])]}
                                if saved_def else None)
                        except Exception:  # noqa: BLE001 - offered only when it can be said
                            live["search_switch"] = None
                    # An approved resume not applied yet: whether this UI's resume of
                    # it is running, or ended before writing its record (and what it
                    # printed), so the page offers to start it again or withdraw it.
                    for k in ("continuation", "checkpoint"):
                        dec = ((live.get(k) or {}).get("decision") or {}) if isinstance(
                            live.get(k), dict) else {}
                        if dec.get("state") == "approved" and dec.get("approval_id"):
                            live[k]["resume_child"] = self.state.resume_child(dec["approval_id"])
                from harness.ui import preview

                live["preview"] = preview.view(found[1])
                return self._json(200, self.state.page_cleaned(
                    {**live, "context": context}, session=self._session_header() or ""))
            except reader.UnreadableRun as exc:
                # A historical run still has what its archive recorded about
                # it; the page shows that beside the reason it cannot open. A run
                # an unsupported development version made shows only that.
                note = reader.unreadable_note(found[1], exc.__cause__ or exc)
                if note["kind"] == "unsupported":
                    return self._json(422, {"error": note["sentence"], "summary": None,
                                            "unreadable": note})
                return self._json(422, self.state.page_cleaned(
                    {"error": str(exc), "summary": reader.summary_from_marker(found[1]),
                     "unreadable": note},
                    session=self._session_header() or ""))
            except ConnectionError:
                raise         # the browser left while the answer was sent: nothing to say
            except (KeyError, TypeError, OSError) as exc:
                # A record whose shape this reader does not expect (a row
                # missing a field) is as unreadable as one from another
                # version: said on the page, with Troubleshooting still open,
                # not a failed request.
                return self._json(422, {"error": f"the run's records could not be read ({type(exc).__name__}: {exc})",
                                        "summary": reader.summary_from_marker(found[1])})

        if path.startswith("/api/run/") and ("/context" in path[len("/api/run/"):]):
            # What a long run is working from (harness.ui.context_view): its goal,
            # verified and unresolved work, checkpoints, sessions, handoffs and
            # context sizes, and a brief as Haskap sent it. Read from the run's
            # files only; nothing here asks a model.
            from harness.ui import context_view

            run_id, _, tail = path[len("/api/run/"):].partition("/context")
            found = reader.find_run(self.state.roots, run_id) if "/" not in run_id else None
            if found is None:
                return self._json(404, {"error": f"no run {run_id!r}"})
            unsupported = reader.unsupported_note(found[1])
            if unsupported is not None:
                return self._json(422, {"error": unsupported["sentence"], "run_id": run_id,
                                        "unreadable": unsupported})
            if tail == "":
                return self._json(200, self.state.page_cleaned(
                    context_view.view(found[1]), session=self._session_header() or ""))
            if tail.startswith("/brief/") and tail.count("/") == 2:
                return self._json(*context_view.brief(found[1], tail[len("/brief/"):]))
            return self._json(404, {"error": "no such endpoint"})

        if path.startswith("/api/run/") and path[len("/api/run/"):].partition("/")[2] in (
                "git", "git/status"):
            # The Git stages (UIState.git_plan, git_status): what the Approve tab offers,
            # and where the publication stands (live from GitHub unless ?live=0).
            run_id, _, tail = path[len("/api/run/"):].partition("/")
            if tail == "git":
                return self._json(*self.state.git_plan(run_id))
            return self._json(*self.state.git_status(
                run_id, live=(query.get("live") or ["1"])[0] != "0"))

        if path.startswith("/api/run/") and path.endswith("/drafts"):
            # The commit message and pull request text of the gated candidate: the records'
            # own text at once, a model's draft made in the background on first request
            # and kept (UIState.git_drafts).
            run_id = path[len("/api/run/"):-len("/drafts")]
            return self._json(*self.state.git_drafts(
                run_id, "get", {"candidate": (query.get("candidate") or [""])[0]}))

        if path.startswith("/api/run/") and path.endswith("/graph"):
            run_id = path[len("/api/run/"):-len("/graph")]
            found = reader.find_run(self.state.roots, run_id)
            if found is None:
                return self._json(404, {"error": f"no run {run_id!r}"})
            # The Graph view (harness.ui.run_graph): read-only, from the run's
            # records. Its version is the ETag; asked again with it, a run that
            # has not changed answers 304 with no body.
            from harness.ui import run_graph

            try:
                graph = run_graph.build(found[1], destination=self.state.destination_of(found[1]))
                # Each agent's requests per call, as its calls recorded it.
                from harness.subscription import request_bounds

                recorded = {str(e.get("role")): e["request_bound"]
                            for e in reader._raw_audit(found[1])
                            if e.get("event") == "plan_call" and e.get("request_bound")}
                request_bounds.annotate(graph, recorded=recorded)
                # Each agent's context tab, the loop owner's line and the loop's
                # strip (harness.ui.context_view); then the version, so a change
                # to any annotation is a new ETag.
                from harness.ui import context_view

                context_view.annotate(graph, found[1])
                run_graph.restamp(graph)
            except reader.UnreadableRun as exc:
                return self._json(422, {"error": str(exc)})
            except (KeyError, TypeError, OSError) as exc:
                return self._json(422, {"error": f"the run's records could not be read "
                                                 f"({type(exc).__name__}: {exc})"})
            etag = f'"{graph["version"]}"'
            if (self.headers.get("If-None-Match") or "").strip() == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return None
            payload = json.dumps(self.state.page_cleaned(
                graph, session=self._session_header() or ""), default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("ETag", etag)
            self.end_headers()
            self.wfile.write(payload)
            return None

        if path.startswith("/api/run/"):
            rest = path[len("/api/run/"):]
            run_id, _, tail = rest.partition("/")
            found = reader.find_run(self.state.roots, run_id)
            if found is None:
                return self._json(404, {"error": f"no such run: {run_id}"})
            source, run_dir = found
            unsupported = reader.unsupported_note(run_dir)
            if unsupported is not None:
                # Made by an unsupported development version: none of its
                # records, diffs or evidence is served, only that.
                return self._json(422, {"error": unsupported["sentence"], "run_id": run_id,
                                        "unreadable": unsupported})
            if tail == "revision-diff":
                # A revision run's change since the candidate it revises (read only).
                return self._json(200, self.state.revision_diff(run_dir))
            if tail == "diff":
                branch = (query.get("branch") or [""])[0]
                return self._json(200, self.state.branch_diff(run_dir, branch) if branch
                                  else self.state.run_diff(run_dir))
            if tail == "patch":
                # The complete diff as a file: what the page shows may be cut.
                patch, why = self.state.full_patch(run_dir, (query.get("branch") or [""])[0])
                if why:
                    return self._json(422, {"error": why})
                return self._send(200, patch.encode("utf-8"), "text/x-diff; charset=utf-8")
            if tail == "records":
                # Records as written, with secrets removed like the report's.
                return self._json(200, self.state.records_view(
                    run_dir, (query.get("op") or ["all"])[0], session=self._session_header() or ""))
            if tail == "tool-output":
                return self._json(200, reader.tool_output(run_dir, (query.get("span") or [""])[0]))
            if tail == "model" or tail.startswith("model/"):
                # The Model view: the CAD check's model of a candidate, its viewer data and
                # pictures (harness.ui.cad_model); read only.
                from harness.ui import cad_model

                status, body, kind = cad_model.route(run_dir, tail, query)
                if kind == "json":
                    return self._json(status, body)
                return self._send(status, body, kind, cache="private, max-age=60")
            try:
                view = reader.build_view(run_dir, source=source).to_json()
            except reader.UnreadableRun as exc:
                # 422, not 500: the request is fine, the artifact is not. The
                # reader refuses to guess at a log it cannot read, and the UI
                # says so rather than the server falling over.
                return self._json(422, {"error": str(exc), "run_id": run_id,
                                        "unreadable": True})
            view["process"] = self.state.process_state(run_id)
            publication = reader.publication_of(run_dir)
            view["publication"] = publication
            destination = self.state.destination_of(run_dir)
            view["integrity"] = reader.integrity_of(run_dir)
            code = reader.code_checks(run_dir)
            view["phase"] = reader.fault_resume(run_dir, view.get("decision", {}).get("status", ""),
                                                reader.phase_of(view.get("decision", {}).get("status", ""),
                                            running=bool(view.get("running")),
                                            publication=publication,
                                            liveness=view.get("liveness", "live"),
                                            record_only=reader.is_record_only(run_dir),
                                            integrity=view.get("integrity"),
                                            destination=destination, code=code),
                                                source=view.get("source", "live"))
            view["phase"] = reader.earlier_build(run_dir, view["phase"])
            # A pause at a token limit, said as that (harness.ui.token_pause).
            from harness.ui import token_pause

            view["phase"] = token_pause.phase(run_dir, view.get("decision", {}).get("status", ""),
                                              view["phase"])
            # Already resumed by a later run: pointed to, never resumed twice.
            view["phase"] = reader.resumed_later(run_dir, view["phase"])
            view["eligibility"] = (None if reader.is_record_only(run_dir) else reader.eligibility(
                view.get("decision", {}).get("status", ""), integrity=view.get("integrity"),
                destination=destination, code=code))
            # Acceptance criteria not shown met: the same label as the live view.
            from harness.ui import completeness_view

            completeness_view.apply(view, run_dir)
            view["evidence"] = self.state.evidence_report(run_dir)
            return self._json(200, self.state.page_cleaned(view, session=self._session_header() or ""))

        if path == "/api/browse":
            return self._json(200, self.state.browse(
                (query.get("path") or [""])[0]))

        if path == "/api/conversations":
            # The sidebar's light list: titles, Projects and relations, from session header
            # lines and run audit heads only (harness.ui.conversation_list).
            from harness.ui import conversation_list
            return self._json(200, self.state.page_cleaned(
                conversation_list.listing(self.state), session=self._session_header() or ""))

        if path.startswith("/api/project/") and path.endswith("/context"):
            # A project's shared context: its switch, the index's readiness and its knowledge
            # (harness.ui.project_context_view).
            from harness.ui import project_context_view
            found = project_context_view.answer_get(self.state, path, query)
            if found is not None:
                return self._json(*found)

        if path in ("/api/trash", "/api/conversation-settings",
                    "/api/conversation-settings/preview"):
            # Trash and the conversation settings (harness.ui.conversation_care).
            from harness.ui import conversation_care
            return self._json(*conversation_care.answer_get(self.state, path, query))

        if path == "/api/sessions":
            from harness.decide import spec_session
            rows = spec_session.listing(self.state.tickets_root)
            for row in rows:
                op = self.state.effective_turn(
                    row["session_id"], row.get("operation"), row.get("run_ids") or [],
                    answered=_answered(row.get("status", ""), bool(row.get("awaiting_human")),
                                       row.get("last_turn_ts", ""), row.get("operation")))
                row["turn"] = op
                row["in_flight"] = bool(op and op.get("state") == "running")
            return self._json(200, {"sessions": rows})

        if path == "/api/attachments/kinds":
            from harness.decide import attachments

            return self._json(200, attachments.kinds_view(self.state.config.attachments.limits()))
        if path.startswith("/api/attachments/"):
            return self._json(*self.state.attachment_view(path[len("/api/attachments/"):]))

        if path.startswith("/api/session/") and path.endswith("/stream"):
            # The agent's reply as it is written; polled while a turn runs.
            return self._json(*self.state.turn_stream(
                path[len("/api/session/"):-len("/stream")],
                turn=(query.get("turn") or [""])[0], after=(query.get("after") or ["0"])[0]))

        if path.startswith("/api/session/") and path.endswith("/verification"):
            from harness.decide import spec_session
            sid = path[len("/api/session/"):-len("/verification")]
            try:
                return self._json(200, self.state.verification(
                    spec_session.load(self.state.tickets_root, sid)))
            except spec_session.SessionError as exc:
                return self._json(404, {"error": str(exc)})

        if path.startswith("/api/session/"):
            from harness.decide import spec_session
            sid = path[len("/api/session/"):]
            try:
                # A read. Loading a session never advances it and never costs
                # anything: that is what makes reconnecting safe.
                return self._json(200, self.state.session_view(
                    spec_session.load(self.state.tickets_root, sid)))
            except spec_session.SessionError as exc:
                # Deleted permanently, or never there: said so, with the runs it kept
                # (harness.ui.conversation_care.gone_view).
                from harness.ui import conversation_care

                return self._json(404, conversation_care.gone_view(self.state, sid, str(exc)))

        if path == "/api/ticket":
            return self._ticket((query.get("path") or [""])[0])

        return self._json(404, {"error": "no such endpoint"})

    # Answers a write (_do_post), then, when it succeeded and may have changed what the
    # project context index holds (a conversation, a project or a run: CONTEXT_WRITES), wakes
    # the index (UIState.wake_context). The index is never built in this thread.
    def do_POST(self) -> None:
        self._sent_status = 0
        try:
            self._do_post()
        finally:
            path = urlparse(self.path).path
            if 200 <= self._sent_status < 300 and path.startswith(CONTEXT_WRITES):
                self.state.wake_context()

    # Answers every write. Checks the Host (403), then the same-site rule (403), then answers
    # the sign-in steps (/api/auth/*) and the setup steps (/api/setup/*) without a session,
    # then requires the owner's session (_locked) for every other path. Further conditions:
    # remote access enable/disable/check, execution host changes (except test) and the
    # ChatGPT connect need _is_local (403 otherwise); a provider key or a GitHub token needs
    # _secret_transport (403 otherwise). Each action's write is made by the module that owns
    # it: attachments, the target, runs and resumes (spawned children), saved teams (never
    # with a spending approval or the run's search permissions), run, request, token,
    # search and context settings, account and session management (harness.access.web),
    # remote access, hosts, provider keys, switches, quota and sign-ins, subscriptions,
    # continuation, newer-base, working-copy, profile-defaults and checkpoint decisions,
    # stack and plan previews, workflow checks, steering and Pause of a live running run
    # (refused while another window controls it), Stop, the targeted criterion check, the
    # Git stages (validate-branch, preview, authorize, decline, request-changes,
    # approve-local, resume; authorize and resume
    # spawn "harness publish --authorization"; POST /api/run/<id>/publish answers 404),
    # commit-message drafts (save, regenerate), GitHub connect, disconnect and select, and
    # conversation messages, retries, stops and settings, and the person's corrections of a
    # project's knowledge (harness.ui.project_context_view). The Claude sign-in code is cleared
    # from the parsed body after it is handed on.
    def _do_post(self) -> None:
        if not self._host_is_loopback():
            return self._json(403, {"error": "loopback only"})
        refusal = self._write_is_same_site()
        if refusal:
            return self._json(403, {"error": refusal})
        path = urlparse(self.path).path
        # How a session is made, so answered without one; same-site like every
        # other write (above).
        if self._access_post(path):
            return None
        if path.startswith("/api/setup/"):
            return self._setup("POST", path)
        if self._locked():
            return None
        if path == "/api/system/checks":
            if not self._is_local():
                return self._json(403, {"error": "System checks are available on the execution computer only."})
            body = self._body()
            from harness.runtime import system_checks
            try:
                return self._json(*system_checks.start(body.get("kind", "")))
            except (ValueError, TypeError):
                return self._json(400, {"error": "Choose installation checks or the full test suite."})
        if path == "/api/install":
            # The native Mac app's in-app install of one component (harness.runtime.app_install):
            # a component id only, run by the backend, refused while runs or turns are under way.
            if not self._is_local():
                return self._json(403, {"error": "Installs are available in the Haskap app on this Mac only."})
            body = self._body()
            from harness.runtime import app_install
            cid = body.get("component") if isinstance(body, dict) else None
            return self._json(*app_install.start(cid if isinstance(cid, str) else "",
                                                 busy=self.state.work_under_way()))
        if path == "/api/system/removal-helper":
            if not self._is_local():
                return self._json(403, {"error": "Download removal instructions on the execution computer."})
            # A source download only. The backend cannot uninstall its desktop
            # host through the VM and never executes this helper.
            helper = HERE.parents[1] / "desktop/uninstall.py"
            if not helper.is_file():
                return self._json(404, {"error": "This installation does not include the removal helper."})
            return self._json(200, {"filename": "haskap-uninstall.py", "source": helper.read_text()})
        if path == "/api/attachments":
            # JSON like every other write (the same-site rule above depends on
            # it), with the file base64-encoded; read here, before the small
            # JSON body parser, and only up to the configured size.
            return self._json(*self.state.upload_attachment(
                int(self.headers.get("Content-Length") or 0), self.rfile))
        if path == "/api/voice/transcribe":
            # Voice input (harness.voice.route): JSON like every other write, the clip
            # base64-encoded; read there, before the small JSON body parser, up to its limit.
            from harness.voice import route as voice_route

            return self._json(*voice_route.answer(
                int(self.headers.get("Content-Length") or 0), self.rfile))
        if path.startswith("/api/agent-profiles/") and path.endswith("/duplicate"):
            from harness.ui import custom_routes

            custom_routes.read_body(self.headers, self.rfile)
            pid = path[len("/api/agent-profiles/"):-len("/duplicate")]
            return self._json(*self.state.agent_profile_duplicate(pid))
        if path.startswith("/api/custom/"):
            # Custom agents and workflows (harness.ui.custom_routes); read here, before the
            # small JSON body parser, as an import file may be larger.
            from harness.ui import custom_routes

            return self._json(*custom_routes.answer(
                self.state, "POST", path, custom_routes.read_body(self.headers, self.rfile)))
        body = self._body()

        # Trash, restore, permanent deletion, Pin and the conversation settings; a write to a
        # conversation in Trash refused; a conversation's explicit actions recorded as its
        # activity (harness.ui.conversation_care). None: the request goes on below.
        from harness.ui import conversation_care
        cared = conversation_care.answer_post(self.state, path, body)
        if cared is not None:
            return self._json(*cared)

        # Settings > Approval and a result's frame (harness.ui.entries_routes); the new Task
        # Planner, Designer and group chat (harness.ui.agents_routes).
        from harness.ui import agents_routes, entries_routes

        if entries_routes.post(self, path, body) or agents_routes.post(self, path, body):
            return None

        if path.startswith("/api/attachments/") and path.endswith("/remove"):
            return self._json(*self.state.remove_attachment(
                path[len("/api/attachments/"):-len("/remove")]))

        if path == "/api/target":
            # Refused here on the same rules preflight applies, so the
            # browser cannot select a target the CLI would reject.
            found = self.state.set_target(str(body.get("path") or ""),
                                          str(body.get("test_command") or ""))
            return self._json(200 if found["ok"] else 400, found)

        if path == "/api/run":
            objective = str(body.get("objective") or "").strip()
            ticket_path = str(body.get("ticket_path") or "").strip()
            if not objective and not ticket_path:
                return self._json(
                    400, {"error": "an objective or a ticket path is required"})
            mode = str(body.get("mode") or "").strip()
            if not isinstance(body.get("workflow"), dict):
                # A run from the page is the team its setup page showed and the
                # person approved: with none, nothing would say which models run
                # or whether spending was approved.
                return self._json(400, {"error": "cannot start: a run needs a team; "
                                                 "choose one on the setup page"})
            try:
                return self._json(200, self.state.start_run(
                    objective=objective, ticket_path=ticket_path,
                    human_approved=bool(body.get("human_approved")),
                    mode=mode,
                    requirement_changes=tuple(str(i) for i in
                                              body.get("requirement_changes") or ()),
                    ticket_sha256=str(body.get("ticket_sha256") or ""),
                    workflow=body.get("workflow") if "workflow" in body else None,
                    request_id=str(body.get("request_id") or ""),
                    unchecked_base=str(body.get("unchecked_base") or ""),
                    approved_ticket_sha256=str(body.get("approved_ticket_sha256") or ""),
                    reviewed_sha256=str(body.get("reviewed_sha256") or ""),
                    request_limit=body.get("request_limit"),
                    approve_larger_budget=body.get("approve_larger_budget") is True))
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": f"cannot start: {exc}"})

        if path in ("/api/teams/save", "/api/teams/forget"):
            from harness.runtime import saved_teams
            from harness.workflow import v4

            if path.endswith("/forget"):
                return self._json(200, {"ok": saved_teams.forget(str(body.get("id") or ""))})
            # Saved only as the server resolves it: a team that does not
            # validate and compile (no definition) is refused with its
            # problems, never stored to fail later. A team of agents that
            # validates is stored even when it cannot start now (a
            # connection, the allowance: v4.availability_problems): using it
            # checks it again against the connections then.
            mode = str(body.get("mode") or "")
            version = body.get("version") if isinstance(body.get("version"), int) else None
            checked = self.state.workflow_check(None, mode, parameters=body.get("parameters"),
                                                version=version)
            if not checked["ok"] and not (version == v4.VERSION and checked.get("definition")):
                return self._json(200, {"ok": False, "problems": checked["problems"]})
            # An approval to spend belongs to one run: a saved team never
            # carries it (nor, for a team of agents, a model nobody chose for it:
            # its agents are the chains this page showed).
            kept = {**checked["definition"]["parameters"], "allowance_approved": False} \
                if "allowance_approved" in checked["definition"]["parameters"] \
                else checked["definition"]["parameters"]
            # Nor this run's search permissions: an override of a profile's
            # Off is for one run, and the next run's are worked out again.
            kept = {k: v for k, v in kept.items() if k not in ("search_overrides",
                                                               "search_policy")}
            try:
                team = saved_teams.save(str(body.get("name") or ""),
                                        checked["definition"]["mode"], kept)
            except ValueError as exc:
                return self._json(200, {"ok": False, "problems": [{"path": "name",
                                                                   "message": str(exc)}]})
            return self._json(200, {"ok": True, "team": team})

        if path == "/api/request-settings":
            # Saves the ceiling only; it approves no run's larger budget.
            from harness.runtime import request_settings

            out = request_settings.save(body)
            return self._json(200 if out["ok"] else 422, out)
        if path == "/api/token-settings":
            # Saves the token limits; sends nothing to any provider.
            from harness.runtime import token_settings

            out = token_settings.save(body)
            return self._json(200 if out["ok"] else 422, out)

        if path in ("/api/context-management/profile", "/api/context-management/preview"):
            # Each agent's Context management: saved apart from its models,
            # or what a mode would mean for a chain not yet saved (any
            # length). Nothing is sent to a provider.
            from harness.runtime import agent_profiles as _ap
            from harness.runtime import context_strategy

            prof = body.get("profile") if isinstance(body, dict) else None
            if not isinstance(prof, str) or prof not in _ap.BY_ID:
                return self._json(404, {"ok": False, "error": f"no agent profile {prof!r}"})
            mode = body.get("mode")
            if path.endswith("/profile"):
                out = context_strategy.save_profile(prof, mode if isinstance(mode, str) else "")
                return self._json(200 if out["ok"] else 422, out)
            chain = body.get("chain") if isinstance(body.get("chain"), list) else []
            return self._json(200, {"ok": True, "positions": context_strategy.positions(
                prof, [x if isinstance(x, dict) else {} for x in chain],
                mode=mode if mode in context_strategy.MODES else None)})

        if path == "/api/agent-profiles/spread-reviewers":
            # Settings → Agent profiles: the "spread reviewers across connections" switch. A local
            # record only (no provider is contacted). Separation is never weakened by it.
            from harness.runtime import agent_profiles

            on = bool(body.get("on"))
            agent_profiles.set_spread_reviewers(on)
            return self._json(200, {"ok": True, "spread_reviewers": on})

        if path == "/api/agent-settings/profile":
            # A built-in profile's Downloads, Communication and Interrupts; a local settings write only.
            from harness.ui import search_settings_view

            return self._json(*search_settings_view.save_profile_settings(body))

        if path == "/api/library/delete":
            try:
                return self._json(200, self.state.library_delete(body))
            except ValueError as exc:
                return self._json(409, {"ok": False, "error": str(exc)})
        if path == "/api/library/storage":
            try:
                return self._json(200, self.state.library_storage(body))
            except ValueError as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
        if path == "/api/risk-checker":
            from harness.runtime import download_scope

            try:
                return self._json(200, download_scope.set_enabled(body.get("enabled")))
            except TypeError as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
        if path.startswith("/api/library/retry/"):
            run_id = path[len("/api/library/retry/"):]
            return self._json(200, self.state.library_retry(run_id, body))

        if path in ("/api/web-search", "/api/web-search/profile"):
            # Saving sends nothing to a provider and starts no search.
            from harness.ui import search_settings_view

            return self._json(*(search_settings_view.save_profile(body)
                                if path.endswith("/profile") else search_settings_view.save(body)))

        if path == "/api/search/check":
            return self._json(*self.state.search_check_again(body))

        if path.startswith("/api/access/"):
            action = path[len("/api/access/"):]
            from harness.access import web as access_web
            from harness.runtime import remote_access

            current = self._session_header() or ""
            if action in ("revoke", "sign-out"):
                # The owner manages their own sessions from any of their
                # signed-in browsers; "all" signs every one out.
                res = (access_web.sign_out(current) if action == "sign-out"
                       else access_web.revoke(current, str(body.get("device") or "")))
                return self._json(res.status, {"ok": res.status == 200, **res.body})
            if action in ("account", "account/verify", "account/resend"):
                # A new password or address: the current password and codes
                # emailed to the stored address (and, for a new address, to
                # it too), bound to this browser's session.
                access = access_web.default()
                res = (access.change_start(current, body, client=self._client(),
                                           origin=self._origin()) if action == "account" else
                       access.change_verify(current, body, client=self._client())
                       if action == "account/verify" else
                       access.change_resend(current, body, client=self._client()))
                return self._json(res.status, {"ok": res.status == 200, **res.body})
            if action in ("enable", "disable", "check", "gateway") and not self._is_local():
                return self._json(403, {"error": "only a browser on the execution computer, "
                                                 "connected directly, can change remote access"})
            if action == "enable":
                from harness.runtime import desktop_host

                unavailable = desktop_host.remote_access_unavailable()
                if unavailable:
                    return self._json(200, {"ok": False, "error": unavailable})
                try:
                    r = remote_access.enable(str(body.get("origin") or ""))
                except ValueError as exc:
                    return self._json(200, {"ok": False, "error": str(exc)})
                # A browser there signs in as everywhere else: the owner's
                # password and an emailed code. Nothing to register.
                del r
                return self._json(200, {"ok": True,
                                        **self.state.access(local=True, current=current)})
            if action == "disable":
                remote_access.disable()
                return self._json(200, {"ok": True, **self.state.access(local=True, current=current)})
            if action == "check":
                r = self.state.remote
                if not r.enabled:
                    return self._json(200, {"ok": False, "detail": "Browser access from other devices is off."})
                return self._json(200, remote_access.check_gateway(
                    r.origin, str(body.get("ca_file") or "")))
            if action == "gateway":
                # Saves the gateway's Caddyfile; a file the person edited is left as it is.
                r = self.state.remote
                if not r.enabled:
                    return self._json(200, {"ok": False, "detail": "Browser access from other devices is off."})
                return self._json(200, remote_access.save_caddyfile(r.origin, getattr(self.state, "port", 8765)))
            return self._json(404, {"error": "no such action"})

        if path.startswith("/api/compute/"):
            resource_id, _, action = path[len("/api/compute/"):].partition("/")
            if not self._is_local():
                return self._json(403, {"error": "only a browser on the execution computer, connected directly, can "
                                                 "change compute resources"})
            return self._json(200, self.state.compute_action(resource_id, action, body))

        if path == "/api/hosts/add" or path.startswith("/api/hosts/"):
            rest = path[len("/api/hosts/"):].split("/")
            hid, action = ("", "add") if rest == ["add"] else (rest + [""])[:2]
            if action != "test" and not self._is_local():
                return self._json(403, {"error": "only a browser on the execution computer, connected directly, can "
                                                 "change execution hosts"})
            return self._json(200, self.state.host_action(hid, action, body))

        if path in ("/api/providers/kimi-code/usage/refresh",
                    "/api/providers/kimi-code/signin/start", "/api/providers/kimi-code/signin/cancel",
                    "/api/providers/kimi-code/signin/disconnect",
                    "/api/providers/kimi-code/signin/models"):
            # Kimi's device-code sign-in returns to no address of Haskap's: it
            # can be approved from a browser on any device, and every call to
            # the Kimi Code CLI is made here, on the execution computer.
            action = path[len("/api/providers/kimi-code/"):]
            return self._json(200, self.state.kimi_code_action(action, body))

        if path in ("/api/providers/claude-code/signin/start",
                    "/api/providers/claude-code/signin/code",
                    "/api/providers/claude-code/signin/cancel",
                    "/api/providers/claude-code/signin/disconnect",
                    "/api/providers/claude-code/signin/status"):
            # Anthropic's page shows a code instead of returning to an address
            # of Haskap's, so the sign-in works from a browser on any device;
            # Claude Code runs here, on the execution computer. The body of
            # .../code is the code: read once, handed on, never kept.
            action = path[len("/api/providers/claude-code/"):]
            out = self.state.claude_code_action(action, body)
            body.clear()
            return self._json(200, out)

        if path in ("/api/providers/local/setup", "/api/providers/local/check"):
            # Settings, Model providers, Local model: its server's address and models (and
            # a key only for a server started with one), then a read of its model list.
            if path.endswith("/check"):
                return self._json(200, self.state.local_check())
            refusal = self._secret_transport() if body.get("key") else ""
            if refusal:
                return self._json(403, {"error": refusal})
            return self._json(200, self.state.local_setup(body))
        if path.startswith("/api/providers/"):
            parts = path[len("/api/providers/"):].split("/")
            if len(parts) != 2 or parts[1] not in ("key", "delete", "disconnect", "models",
                                                    "switch", "try-again", "quota", "tier"):
                return self._json(404, {"error": "no such provider action"})
            pid, action = parts
            if action == "try-again":
                return self._json(*self.state.limit_try_again(pid, body))
            if action in ("quota", "tier"):
                # ``quota``: read the subscription's tier and quota now through
                # its provider's metadata path (no model request), bounded and
                # shared (harness.providers.quota). ``tier``: the owner says
                # which plan the account has, where no read reports it.
                return self._json(*self.state.quota_action(pid, action, body))
            if action == "switch":
                # Use this connection: one route's switch, ``{"on": bool}``.
                # Nothing is sent to any provider and no credential or profile
                # changes.
                from harness.providers import accounts

                on = body.get("on")
                try:
                    # Turning off returns once every process of this
                    # installation has applied it (harness.runtime.switchgate):
                    # after this answer no request is admitted through it.
                    accounts.set_permitted(pid, on)
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
                from harness.runtime import switchgate

                applied = switchgate.last(pid) if on is False else None
                return self._json(200, {"ok": True, "route": self.state.route_view(pid),
                                        "routes": [r.view() for r in accounts.routes().values()],
                                        **({"applied": applied} if applied else {})})
            if action == "key":
                refusal = self._secret_transport()
                if refusal:
                    return self._json(403, {"error": refusal})
                return self._json(200, self.state.provider_save(pid, str(body.get("key") or ""),
                                                                 body))
            if action in ("delete", "disconnect"):
                return self._json(200, self.state.provider_disconnect(pid))
            return self._json(200, self.state.provider_models(pid))

        if path.startswith("/api/subscriptions/"):
            action = path[len("/api/subscriptions/"):]
            if action not in ("openai/connect", "openai/disconnect"):
                return self._json(404, {"error": "no such action"})
            if action == "openai/connect" and not self._is_local():
                # OpenAI returns to 127.0.0.1 on the computer that started the
                # sign-in: a browser elsewhere would land on its own address.
                return self._json(403, {"error": "connect from a browser on the execution "
                                                 "computer: OpenAI returns to this computer's "
                                                 "own address after sign-in"})
            return self._json(200, self.state.subscription_action(
                action, body, port=self.server.server_address[1]))

        if path.startswith("/api/run/") and path.endswith("/model/pick"):
            from harness.ui import cad_model

            run_id = path[len("/api/run/"):-len("/model/pick")]
            found = reader.find_run(self.state.roots, run_id)
            if found is None:
                return self._json(404, {"error": "no such run"})
            code, out = cad_model.pick(found[1], str(body.get("record") or ""),
                                       dict(body.get("ray") or {}), dict(body.get("state") or {}))
            return self._json(code, out)

        if path.startswith("/api/run/") and path.endswith("/interruptions"):
            run_id = path[len("/api/run/"):-len("/interruptions")]
            return self._json(200, self.state.interruption_action(run_id, body))

        if path.startswith("/api/run/") and path.endswith("/board"):
            run_id = path[len("/api/run/"):-len("/board")]
            return self._json(200, self.state.board_post_action(run_id, body))

        if path.startswith("/api/run/") and path.endswith("/annotations"):
            run_id = path[len("/api/run/"):-len("/annotations")]
            try:
                return self._json(200, self.state.annotation_action(run_id, body))
            except (TypeError, ValueError) as exc:
                return self._json(422, {"ok": False, "error": str(exc)})

        if path.startswith("/api/run/") and path.endswith("/person-review"):
            run_id = path[len("/api/run/"):-len("/person-review")]
            try:
                return self._json(200, self.state.person_review_action(run_id, body))
            except (TypeError, ValueError) as exc:
                return self._json(422, {"ok": False, "error": str(exc)})

        if path.startswith("/api/run/") and path[len("/api/run/"):].partition("/")[2] in (
                "git/validate-branch", "git/preview", "git/authorize", "git/decline",
                "git/resume", "git/request-changes", "git/feedback", "git/approve-local"):
            # The Git stages: each operation is authorized on its own (UIState.git_*).
            run_id, _, tail = path[len("/api/run/"):].partition("/")
            act = {"git/validate-branch": self.state.git_validate_branch,
                   "git/preview": self.state.git_preview,
                   "git/authorize": self.state.git_authorize,
                   "git/decline": self.state.git_decline,
                   "git/request-changes": self.state.git_request_changes,
                   "git/feedback": self.state.git_feedback,
                   "git/approve-local": self.state.git_approve_local,
                   "git/resume": self.state.git_resume}[tail]
            return self._json(*act(run_id, body if isinstance(body, dict) else {}))

        if path.startswith("/api/run/") and path.endswith("/continuation"):
            run_id = path[len("/api/run/"):-len("/continuation")]
            return self._json(200, self.state.continuation_action(run_id, body))

        if path.startswith("/api/run/") and path.endswith("/revision"):
            # A revision after Request changes: try again where it stopped, or approve
            # the larger budget it needs (UIState.revision_action).
            run_id = path[len("/api/run/"):-len("/revision")]
            return self._json(*self.state.revision_action(
                run_id, body if isinstance(body, dict) else {}))

        if path.startswith("/api/run/") and path.endswith("/newer-base"):
            # Start again from the original's newer commit: previewed, then
            # started as a new run on exactly what was approved.
            run_id = path[len("/api/run/"):-len("/newer-base")]
            return self._json(200, self.state.newer_base_action(run_id, body))

        if path.startswith("/api/run/") and path.endswith("/working-copy"):
            # Locate a paused run's moved working copy, or restore its verified
            # snapshot into a new folder (harness.ui.working_copy).
            run_id = path[len("/api/run/"):-len("/working-copy")]
            return self._json(200, working_copy.action(self.state.config, self.state.runs_root,
                                                       run_id, body))

        if path == "/api/run-suggestions":
            # "Suggested for this task" on the setup page: run-only, writes nothing.
            return self._json(*self.state.run_suggestions(body))

        if path in ("/api/profile-defaults/apply", "/api/profile-defaults/restore"):
            # Apply recommended setup / Restore previous profiles
            # (harness.runtime.profile_defaults): the profiles are backed up first.
            return self._json(*self.state.profile_defaults_action(path.rsplit("/", 1)[1], body))

        if path == "/api/profile-defaults/notice-seen":
            # The Agent profiles page showed the line about the last automatic fill
            # ``{"at": its event's stamp}``: said once, gone after a reload.
            from harness.runtime import profile_defaults

            at = body.get("at") if isinstance(body, dict) else None
            return self._json(200, {"ok": profile_defaults.notice_seen(at)})

        if path == "/api/catalog/refresh":
            # Refresh availability: model lists and compatibility, no inference.
            return self._json(*self.state.catalog_refresh(body))

        if path in ("/api/stack/check", "/api/plan/graph"):
            # A stack checked, or a plan drawn: computed only, nothing sent to a
            # provider and nothing written (harness.ui.plan_preview).
            from harness.ui import plan_preview

            if path == "/api/stack/check":
                return self._json(*plan_preview.stack_check(body))
            if isinstance(body, dict) and body.get("review") is True:
                # The setup page's "View graph": the run Start would start,
                # checked as Start checks it (harness.ui.review_graph).
                from harness.ui import review_graph

                return self._json(*review_graph.answer(self.state, body))
            try:
                cfg = self.state._workflow_config(str(body.get("mode") or "")
                                                  if isinstance(body, dict) else "")
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": f"cannot load the configuration: {exc}"})
            return self._json(*plan_preview.plan_graph(body, cfg, self.state.config_path))

        if path == "/api/workflow/check":
            try:
                return self._json(200, self.state.workflow_check(
                    body.get("definition"), str(body.get("mode") or ""),
                    parameters=body.get("parameters") if "parameters" in body else None,
                    version=body.get("version") if isinstance(body.get("version"), int) else None,
                    session_id=str(body.get("session") or "")))
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": f"cannot check: {exc}"})

        if path.startswith("/api/run/") and ("/checkpoint/" in path):
            # Approving more for a paused run, or ending it and keeping the
            # work: bound to its latest checkpoint, recorded once
            # (harness.record.checkpoints), then the resume is started.
            run_id, _, action = path[len("/api/run/"):].partition("/checkpoint/")
            return self._json(200, self.state.checkpoint_action(run_id, action, body))

        if path.startswith("/api/run/") and path.endswith("/steer"):
            # A person's instruction to a running run (harness.delegation.steering).
            from harness.delegation import steering

            run_id = path[len("/api/run/"):-len("/steer")]
            found = reader.find_run(self.state.roots, run_id) if "/" not in run_id else None
            if found is None or found[0] != "live":
                return self._json(404, {"error": f"no run {run_id!r}"})
            # Only a run that is running reads instructions; one that ended, or
            # an archived one, would keep a line nothing ever acts on.
            if not reader.build_view(found[1]).running:
                return self._json(409, {"error": "only a running run takes instructions"})
            from harness.runtime import run_control

            if run_control.valid_key(run_id) and self.state.control.held_elsewhere(run_id):
                # One window controls a run (harness.runtime.run_control).
                return self._json(409, {"kind": "controlled_elsewhere",
                                        "error": "another Haskap window is controlling this "
                                                 "run; send the instruction there"})
            try:
                rec = steering.append(found[1], str(body.get("action") or ""),
                                      node_id=str(body.get("node_id") or ""),
                                      text=str(body.get("text") or ""), by="owner")
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(200, {"ok": True, "instruction": rec})

        if path.startswith("/api/run/") and path.endswith("/pause"):
            # Pause a running loop at its next safe point: a request the loop
            # engine reads before each step (harness.loop.engine.request_pause);
            # it lets calls under way finish, saves a checkpoint and ends
            # paused_by_owner, which Resume continues.
            from harness.ui import context_view

            run_id = path[len("/api/run/"):-len("/pause")]
            found = reader.find_run(self.state.roots, run_id) if "/" not in run_id else None
            if found is None or found[0] != "live":
                return self._json(404, {"error": f"no run {run_id!r}"})
            loop = context_view.loop_of(found[1])
            if loop is None or loop["ended"] or not reader.build_view(found[1]).running:
                return self._json(409, {"paused": False,
                                        "reason": "only a running loop can be paused"})
            from harness.runtime import run_control

            if run_control.valid_key(run_id) and self.state.control.held_elsewhere(run_id):
                # One window controls a run (harness.runtime.run_control).
                return self._json(409, {"paused": False, "kind": "controlled_elsewhere",
                                        "reason": "another Haskap window is controlling this "
                                                  "run; pause it there"})
            from harness.loop import engine as loop_engine

            loop_engine.request_pause(found[1])
            return self._json(200, {"paused": True, "detail": "it pauses at the next safe point"})

        if path.startswith("/api/run/") and path.endswith("/stop"):
            run_id = path[len("/api/run/"):-len("/stop")]
            return self._json(200, self.state.stop_run(run_id))

        if path.startswith("/api/run/") and path.endswith("/resume"):
            run_id = path[len("/api/run/"):-len("/resume")]
            return self._json(200, self.state.resume_run(run_id, str(body.get("request_id") or ""),
                                                         body.get("extend_minutes"),
                                                         body.get("more_requests"),
                                                         search=search_choice(body),
                                                         request_limit=body.get("request_limit"),
                                                         approved_plan=str(
                                                             body.get("approved_plan") or ""),
                                                         approve_larger=body.get(
                                                             "approve_larger") is True,
                                                         approve_larger_budget=body.get(
                                                             "approve_larger_budget") is True,
                                                         answer=str(body.get("answer") or "")))

        if path.startswith("/api/run/") and path.endswith("/criterion-check"):
            # The objective check of one acceptance criterion, run now on the gated
            # candidate without restarting the run (UIState.criterion_check).
            run_id = path[len("/api/run/"):-len("/criterion-check")]
            return self._json(200, self.state.criterion_check(run_id, body))

        if path.startswith("/api/run/") and path.endswith("/drafts/regenerate"):
            run_id = path[len("/api/run/"):-len("/drafts/regenerate")]
            return self._json(*self.state.git_drafts(run_id, "regenerate", body))

        if path.startswith("/api/run/") and path.endswith("/drafts"):
            # The person's commit message and pull request text, kept exactly as written.
            run_id = path[len("/api/run/"):-len("/drafts")]
            return self._json(*self.state.git_drafts(run_id, "save", body))

        if path == "/api/github/connect":
            # A token is a credential: entered over a connection that crossed
            # no network, or HTTPS through the gateway, like a provider key.
            refusal = self._secret_transport()
            if refusal:
                return self._json(403, {"error": refusal})
            return self._json(200, self.state.github_connect(str(body.get("token") or "")))

        if path == "/api/github/disconnect":
            return self._json(200, self.state.github_disconnect())

        if path == "/api/github/select":
            found = self.state.github_select(str(body.get("full_name") or "").strip(),
                                             str(body.get("test_command") or ""))
            return self._json(200 if found.get("ok") else 400, found)

        if path == "/api/session":
            planner = body.get("planner") if isinstance(body.get("planner"), dict) else None
            # Started from a project: in that project, as the person's own choice, before its
            # first turn runs (open_conversation).
            code, opened = self.state.open_conversation(
                str(body.get("objective") or "").strip(), str(body.get("mode") or "").strip(),
                _request_id(body), **_attached(body), planner=planner,
                project_id=str(body.get("project_id") or ""),
                workflow=str(body.get("workflow") or ""),
                designer=body.get("designer") if isinstance(body.get("designer"), dict) else None)
            return self._json(code, opened)

        if path.startswith("/api/project/") and path.endswith("/knowledge"):
            # The person's correction, exclusion, outdated mark, removal or restore of one item
            # of a project's knowledge (harness.ui.project_context_view).
            from harness.ui import project_context_view
            found = project_context_view.answer_post(self.state, path, body)
            if found is not None:
                return self._json(*found)

        if path.startswith(("/api/conversation/", "/api/project/")) or path in (
                "/api/projects", "/api/projects/settings"):
            from harness.ui import conversation_list
            answered = conversation_list.post(self.state, path, body)
            if answered is not None:
                return self._json(*answered)

        if path.startswith("/api/session/") and path.endswith("/turn"):
            sid = path[len("/api/session/"):-len("/turn")]
            return self._json(*self.state.answer(
                sid, str(body.get("text") or "").strip(), _request_id(body), **_attached(body)))

        if path.startswith("/api/session/") and path.endswith("/designer"):
            # Approve on a proposal Designer made and Haskap's check passed
            # (harness.workflow.designer.approve).
            sid = path[len("/api/session/"):-len("/designer")]
            return self._json(*self.state.designer_action(sid, body))

        if path.startswith("/api/session/") and path.endswith("/clarification"):
            sid = path[len("/api/session/"):-len("/clarification")]
            return self._json(*self.state.clarification_action(sid, body))

        if path.startswith("/api/session/") and path.endswith("/change-task"):
            sid = path[len("/api/session/"):-len("/change-task")]
            return self._json(*self.state.change_task(
                sid, str(body.get("text") or "").strip(), _request_id(body), **_attached(body),
                plan=body.get("plan") if isinstance(body.get("plan"), dict) else None))

        if path.startswith("/api/session/") and path.endswith("/planning-requests"):
            sid = path[len("/api/session/"):-len("/planning-requests")]
            return self._json(*self.state.planning_budget(
                sid, {**body, "request_id": _request_id(body)}))
        if path.startswith("/api/session/") and path.endswith("/retry"):
            sid = path[len("/api/session/"):-len("/retry")]
            return self._json(*self.state.retry_turn(sid, _request_id(body)))
        if path.startswith("/api/session/") and path.endswith("/edit"):
            sid = path[len("/api/session/"):-len("/edit")]
            return self._json(*self.state.edit_message(sid, body, _request_id(body)))
        if path.startswith("/api/session/") and path.endswith("/paid-backups"):
            sid = path[len("/api/session/"):-len("/paid-backups")]
            return self._json(*self.state.allow_paid_backups(
                sid, {**body, "request_id": _request_id(body)}))

        if path.startswith("/api/session/") and path.endswith("/stop"):
            sid = path[len("/api/session/"):-len("/stop")]
            return self._json(*self.state.stop_turn(sid))

        if path.startswith("/api/session/") and path.endswith("/test-command"):
            sid = path[len("/api/session/"):-len("/test-command")]
            return self._json(*self.state.set_session_test_command(
                sid, str(body.get("command") or "")))

        if path.startswith("/api/session/") and path.endswith("/exclude-reference"):
            sid = path[len("/api/session/"):-len("/exclude-reference")]
            try:
                page = int(body.get("page"))
            except (TypeError, ValueError):
                return self._json(400, {"error": "page must be a number", "kind": "input"})
            return self._json(*self.state.exclude_reference(sid, str(body.get("file") or ""), page))

        if path.startswith("/api/session/") and path.endswith("/recheck"):
            sid = path[len("/api/session/"):-len("/recheck")]
            return self._json(*self.state.recheck_ticket(sid))

        return self._json(404, {"error": "no such endpoint"})

    # Answers PUT and DELETE on /api/agent-profiles/<id> and /api/custom/* with the same
    # checks as every other write: loopback Host (403), same-site (a DELETE checks only the
    # Origin), and the owner session (_locked); nothing is answered without them. PUT saves
    # the person's chain (UIState.agent_profile_save); DELETE clears it; the custom paths go
    # to harness.ui.custom_routes.
    def _profile_write(self, method: str) -> None:
        if not self._host_is_loopback():
            return self._json(403, {"error": "loopback only"})
        refusal = self._write_is_same_site(json_body=method != "DELETE")
        if refusal:
            return self._json(403, {"error": refusal})
        path = urlparse(self.path).path
        if self._locked():
            return None
        if path.startswith("/api/custom/"):
            # Custom agents and workflows (harness.ui.custom_routes).
            from harness.ui import custom_routes

            body = custom_routes.read_body(self.headers, self.rfile) if method == "PUT" else {}
            return self._json(*custom_routes.answer(self.state, method, path, body))
        prefix = "/api/agent-profiles/"
        if not path.startswith(prefix) or "/" in path[len(prefix):] or len(path) == len(prefix):
            return self._json(404, {"error": "no such endpoint"})
        pid = path[len(prefix):]
        if method == "PUT":
            return self._json(*self.state.agent_profile_save(pid, self._body()))
        return self._json(*self.state.agent_profile_clear(pid))

    # Answers PUT through _profile_write.
    def do_PUT(self) -> None:
        return self._profile_write("PUT")

    # Answers DELETE through _profile_write.
    def do_DELETE(self) -> None:
        return self._profile_write("DELETE")

    # ---- handlers --------------------------------------------------------

    # Builds the run list: each row of _run_rows with its publication, integrity,
    # eligibility, phase (with gate, token pause, refusal and loop words) and candidate
    # standing, corrected by what this process knows (UIState.reconcile), and named
    # (harness.ui.run_naming: conversation, number, relation). An unreadable run
    # is one unreadable row; agents can write any run's files, and the list is how every
    # other run is reached.
    def _run_list(self) -> list[dict]:
        rows = self._run_rows()
        for row in rows:
            d = next((d for _, d in [(s, r / row["run_id"]) for s, r in self.state.roots]
                      if (d / "audit.jsonl").exists()), None)
            # One unreadable run is one unreadable row: agents can write any
            # run's files, and the list is how every other run is reached.
            try:
                publication = reader.publication_of(d) if d is not None else {"state": "none"}
                record_only = (self.state.record_only_for(d) if d is not None
                               and row.get("status") in reader.PUBLISHABLE else True)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                publication, record_only = {"state": "none"}, True
                row["status"], row["error"] = "unreadable", str(exc)[:200]
                # Said as what is true of it (a damaged line, another version), not
                # as one fixed sentence: the page and Troubleshooting say the same.
                if d is not None and not row.get("unreadable"):
                    row["unreadable"] = reader.unreadable_note(d, exc.__cause__ or exc)
            if d is not None and str(row.get("historical") or "").startswith("its log is unreadable") \
                    and row.get("status") != "unreadable":
                # An archived run whose summary says how it ended but whose log has a
                # damaged line: said as what is true of it, whatever its summary says.
                row["status"] = "unreadable"
                row["unreadable"] = reader.unreadable_note(d)
            row["publication"] = publication
            publishable = d is not None and row.get("status") in reader.PUBLISHABLE
            row["integrity"] = reader.integrity_of(d) if publishable else None
            destination = (self.state.destination_of(d) if publishable
                           else reader.UNKNOWN_DESTINATION)
            code = reader.code_checks(d) if publishable else None
            row["eligibility"] = (reader.eligibility(row["status"], integrity=row["integrity"],
                                                     destination=destination, code=code)
                                  if publishable and not record_only else None)
            row["phase"] = reader.phase_of(row.get("status", ""), running=bool(row.get("live")),
                                           publication=publication,
                                           liveness=row.get("liveness", "live"),
                                           record_only=record_only,
                                           integrity=row["integrity"],
                                           destination=destination,
                                           unreadable=row.get("unreadable"), code=code,
                                           history=bool(row.get("historical")))
            row["phase"] = reader.earlier_build(d, row["phase"])
            # A gate ending on which no check refused the change, as the run page says it.
            row["phase"] = reader.gate_ending_of(d, row.get("status", ""), row["phase"])
            # A pause at a token limit, said as that (harness.ui.token_pause).
            from harness.ui import token_pause

            row["phase"] = token_pause.phase(d, row.get("status", ""), row["phase"])
            if row.get("status") == "paused_limit" and d is not None and not row.get("live"):
                # Set to resume by itself at a known reset: a wait, not a decision of
                # the person's (the sidebar says "Waiting until 14:20").
                from harness.subscription import continuation

                row["waits_until"] = continuation.waits_until(d)
            from harness.record import statuses

            if d is not None and not row.get("live") and row.get("source") == "live" \
                    and row.get("status") in statuses.RESUMABLE | statuses.RESUMABLE_WITH_APPROVAL:
                # No resume of it would start, whatever the person does (another version's
                # run, its decision used): not listed as waiting for them.
                from harness.ui import resume_words

                row["resume_unrecoverable"] = bool(resume_words.summary(
                    d, self.state.config_path).get("unrecoverable"))
            if row.get("status") == "run_failed" and d is not None:
                # A run that refused to start says so, not "Failed".
                from harness.ui import fault_view

                if fault_view.refused_of(d) is not None:
                    row["phase"] = {**row["phase"], "label": "Did not start (refused)"}
            if d is not None and row.get("status") in (
                    "escalated_round_cap", "escalated_deadline", "escalated_request_bound"):
                # A loop that stopped at one of its bounds: its own words, as its
                # header says them (harness.ui.context_view), not a build's.
                from harness.ui import context_view

                lo = (context_view.loop_of(d) or {}).get("outcome") or {}
                if lo.get("kind") == "resources_exhausted":
                    row["phase"] = {**row["phase"], "label": lo["words"], "loop": lo["kind"]}
            fixed = self.state.reconcile(row["run_id"], {
                "running": bool(row.get("live")), "publication": publication,
                "phase": row["phase"], "state": row.get("state", ""),
                "status": row.get("status", "")})
            row.update(live=fixed["running"], publication=fixed["publication"],
                       phase=fixed["phase"], state=fixed.get("state") or row.get("state", ""))
            if publishable:
                from harness.ui import completeness_view, standing

                completeness_view.apply(row, d)
                # Where its candidate stands, as its page says it (harness.ui.standing).
                row["standing"] = standing.of(d, status=row["status"], phase=row["phase"],
                                              eligibility=row["eligibility"],
                                              publication=publication, code=code)
        # Each run's conversation, number, relation and where its work continues, named as
        # every view names it (harness.ui.run_naming).
        from harness.ui import run_naming

        try:
            run_naming.name_rows(self.state, rows)
        except Exception as exc:  # noqa: BLE001 - names, never a reason the list fails
            print(f"the runs were not named: {exc}", file=sys.stderr)
        return rows

    # Returns one row per run directory, live and archived: an archived run from its
    # marker's stored summary (else built once from its log and kept in memory), a live one
    # from its view; a run that cannot be read is an "unreadable" row.
    def _run_rows(self) -> list[dict]:
        out = []
        for source, d in reader.run_dirs(self.state.roots):
            # An archived run is finished, so its row is fixed and was written
            # into the marker when it was archived. Reading that costs one
            # small JSON per run; rebuilding the view costs a parse of every
            # span, prompts and responses included, to render a status and a
            # number. At thousands of runs that is the difference between a
            # listing and a wait of several seconds.
            if source == "archive":
                stored = reader.summary_from_marker(d)
                # Made by an unsupported development version: listed as that only,
                # never from its stored summary.
                unsupported = reader.unsupported_note(d) if stored is not None else None
                if unsupported is not None:
                    out.append({
                        "run_id": d.name, "source": source, "live": False,
                        "liveness": "unreadable", "objective": "", "label": "",
                        "status": "unreadable", "reason": unsupported["sentence"],
                        "unreadable": unsupported,
                        "started": "", "ended": "", "cost_usd": 0.0,
                        "has_spec": False, "rounds": 0, "alerts": 0,
                    })
                    continue
                if stored is not None:
                    out.append({**stored, "run_id": d.name, "source": source,
                                "live": False, "liveness": "finished",
                                # Listed, never approvable: why, said at list
                                # time instead of on opening it.
                                "historical": reader.historical_reason(d),
                                # A marker without `label` carries the
                                # objective only; the row still has a name.
                                "label": stored.get("label") or stored.get("objective", ""),
                                "efficacy_exempt": stored.get("efficacy_exempt", "")})
                    continue
                # No stored summary in the marker: built from the log once and
                # kept in memory. An archived run does not change, and the UI
                # does not write a summary back into it.
                built = self.state.summary_for(d)
                if built is not None:
                    out.append({**built, "run_id": d.name, "source": source,
                                "live": False, "liveness": "finished"})
                    continue
                # No usable summary: deleted mid-read, never archived with one,
                # or the marker is damaged. Listed, not guessed at.
                out.append({
                    "run_id": d.name, "source": source, "live": False,
                    "liveness": "unreadable", "objective": "", "label": "",
                    "status": "unreadable",
                    "reason": "no readable archive.json summary",
                    "unreadable": reader.unreadable_note(
                        d, other="Its archive has no readable summary."),
                    "started": "", "ended": "", "cost_usd": 0.0,
                    "has_spec": False, "rounds": 0, "alerts": 0,
                })
                continue
            try:
                view = reader.build_view(d, source=source)
            except reader.UnreadableRun as exc:
                # One unreadable run must not take the whole list with it. It
                # is listed as unreadable, which is the honest rendering.
                out.append({
                    "run_id": d.name, "source": source, "live": False,
                    "liveness": "unreadable", "objective": "", "label": "",
                    "status": "unreadable", "reason": str(exc),
                    "unreadable": reader.unreadable_note(d, exc.__cause__ or exc),
                    "started": "", "ended": "", "cost_usd": 0.0,
                    "has_spec": False, "rounds": 0, "alerts": 0,
                })
                continue
            out.append({
                "run_id": view.run_id,
                "source": source,
                "live": view.running,
                "liveness": view.liveness,
                "objective": view.objective[:200],
                "label": view.label[:200],
                "efficacy_exempt": view.efficacy_exempt,
                "status": view.decision.status,
                "reason": view.decision.reason,
                "started": view.started,
                "ended": view.ended,
                "cost_usd": view.cost_usd,
                "has_spec": view.spec is not None,
                "spec_turn_of": view.spec_turn_of,
                "session_id": view.session_id,
                "resumed_from": view.resumed_from,
                "state": view.state,
                "rounds": len(view.rounds),
                "alerts": len(view.alerts),
                "usd": view.spend.get("usd"),
                # Generic agent questions, approval requests and important notices.
                **_interruption_summary(d),
            })
        return out

    # Returns a checkout's current branch, or "" (git is asked each time).
    @staticmethod
    def _branch_of(checkout: Path) -> str:
        from harness.runtime import host_git

        if not checkout.is_dir():
            return ""
        try:
            out = host_git.run(checkout, "symbolic-ref", "--short", "HEAD", timeout=30)
        except Exception:  # noqa: BLE001 - a label, not a dependency
            return ""
        return out.stdout.strip() if out.returncode == 0 else ""

    # Returns the 404 body for a run with no record: "no run" unless this UI started it (or a
    # control record names it); then whether it is still starting, or that it exited first
    # with what it printed on stderr (bounded, redacted).
    def _not_written_yet(self, run_id: str) -> dict:
        state = self.state.process_state(run_id)
        if not state:
            return {"error": f"no run {run_id!r}"}
        if not state.get("exited"):
            return {"error": "starting: the run has not written its record yet",
                    "starting": True}
        said = str(state.get("stderr") or "")
        if said:
            # Its own words, as it printed them (bounded and redacted).
            return {"error": f"the run exited (code {state.get('exit_code')}) before writing its "
                             "record. What it printed:", "printed": said,
                    "recovery": "fix what it names, then try again from the run's page"}
        return {"error": f"the run exited (code {state.get('exit_code')}) before writing its "
                         "record, so nothing here says why",
                "recovery": "run the same task from a terminal with `harness run` to see the "
                            "reason, or check `harness preflight`"}

    # Answers GET /api/ticket: a ticket the Task Planner wrote, confined to the tickets root
    # (its name only, resolved inside it; read with jsonl.read_text_safely, at most 1 MiB),
    # with the sha256 of exactly the text shown (approving a requirement change sends it
    # back), its declared requirement changes, its parsed fields and attachments.
    # Returns: through _json: 200; 400 without a path; 404 when it cannot be read.
    def _ticket(self, raw: str) -> None:
        if not raw:
            return self._json(400, {"error": "path required"})
        root = self.state.tickets_root.resolve()
        try:
            p = (root / Path(raw).name).resolve()
            p.relative_to(root)
            text = read_text_safely(p, cap=1 << 20)
        except (OSError, ValueError):
            return self._json(404, {"error": "no such ticket"})
        # The sha of exactly what is shown, and what it declares. Approving a
        # requirement change sends this sha back; the run refuses a file that
        # differs from it (harness.decide.requirement_changes).
        from harness.decide import ticket_doc
        from harness.decide.requirement_changes import ticket_sha256

        fields: dict = {}
        try:
            parsed, notes = ticket_doc.parse(text)
            declared = [c.model_dump() for c in parsed.requirement_changes]
            problem = ""
            # What the setup page renders; the text above stays the record.
            heading = re.search(r"^#\s+[^:\n]+:\s*(.+)$", text, re.MULTILINE)
            fields = {"id": parsed.id, "title": heading.group(1).strip() if heading else "",
                      "problem": parsed.problem, "definition_of_done": parsed.definition_of_done,
                      "expected_files": list(parsed.expected_files), "notes": notes,
                      "new_files": list(parsed.new_files), "new_symbols": list(parsed.new_symbols),
                      "external_names": list(parsed.external_names),
                      "protected_files": list(parsed.protected_files),
                      "limitations": list(parsed.limitations),
                      # A loop's inputs, held fixed for the whole run.
                      "constraints": list(parsed.constraints),
                      "evaluator": (parsed.evaluator.model_dump(mode="json")
                                    if parsed.evaluator is not None else None),
                      "rubric": parsed.rubric,
                      **_criteria_fields(parsed),
                      "revises": ticket_doc.revision_of(text),
                      **self.state.ticket_attachments(p, parsed, notes)}
        except ticket_doc.TicketDocError as exc:
            declared, problem = [], str(exc)
        return self._json(200, {"path": str(p), "text": text,
                                "sha256": ticket_sha256(text.encode("utf-8")),
                                "requirement_changes": declared, "problem": problem,
                                "fields": fields})


# Returns a ticket's acceptance criteria as the task pages show them (each with its id)
# and where they came from ("listed", or split from the definition of done), the same
# list the completeness check judges (completeness.criteria_of).
def _criteria_fields(ticket) -> dict:
    from harness.decide import completeness

    found, source = completeness.criteria_of(ticket)
    return {"acceptance_criteria": [{"id": c.id, "text": c.text} for c in found],
            "criteria_source": source}


# Returns a task's text (its name under tickets_root, at most 20,000 characters) for the
# Auto web search rules, or None without one or when it cannot be read.
def _ticket_text(tickets_root, ticket_path: str) -> str | None:
    if not ticket_path:
        return None
    try:
        return (Path(tickets_root) / Path(ticket_path).name).read_text(encoding="utf-8")[:20000]
    except (OSError, UnicodeDecodeError):
        return None


# Tells whether a posted team carries the person's approval to spend: allowance_approved
# set and an allowance above $0 as execution reads it (chain.approved_allowance).
def _approves_spending(workflow: dict) -> bool:
    from harness.agents import chain

    params = workflow.get("parameters") if isinstance(workflow, dict) else None
    return isinstance(params, dict) and params.get("allowance_approved") not in (None, False) \
        and chain.approved_allowance(params) > 0


# Returns the attachment ids and acknowledged partial reads a request names: strings
# only, at most 20 of each.
def _attached(body: dict) -> dict:
    ids = body.get("attachments") or []
    ack = body.get("acknowledge_partial") or []
    ok = lambda xs: tuple(str(x) for x in xs if isinstance(x, str))[:20] if isinstance(xs, list) else ()
    return {"attachments": ok(ids), "acknowledged": ok(ack)}


# The UI's threaded HTTP server. Shut down or closed, it stops the continuation scheduler
# (which reads whatever environment is current at each scan, so outliving its server in
# one process it would act on another's places), ends its Task Planner turns
# (UIState.stop_turns), then UIState.stop_control (releases every
# run this window controls, ends its drafting children and the SSH hosts' shared connections).
class _UIServer(ThreadingHTTPServer):
    # A browser that closed its connection before the answer was sent (a reload, a
    # closed tab) is routine: nothing is logged. Any other error is logged as before.
    def handle_error(self, request, client_address) -> None:
        import sys

        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)

    # Stops the continuation scheduler, then UIState.stop_turns and UIState.stop_control.
    def _stop_continuations(self) -> None:
        from harness.runtime import app_install, system_checks

        system_checks.cancel()
        app_install.cancel()
        state = getattr(self.RequestHandlerClass, "state", None)
        sched = getattr(state, "continuations", None)
        if sched is not None:
            sched.stop()
        # Its Task Planner turns end with it (none starts after), and its runs are let go, for
        # another window to take over.
        if state is not None and hasattr(state, "stop_turns"):
            state.stop_turns()
        if state is not None and hasattr(state, "stop_control"):
            state.stop_control()

    # Stops serving, then stops the scheduler and releases the runs.
    def shutdown(self) -> None:
        try:
            super().shutdown()
        finally:
            self._stop_continuations()

    # Closes the socket, then stops the scheduler and releases the runs.
    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self._stop_continuations()


# Builds the UI server on 127.0.0.1:port (never 0.0.0.0), not yet serving: restores the
# repository chosen last, starts the continuation scheduler, the run-control scan and the
# conversation cleanup (conversation_care.Sweeper),
# removes what drafting calls and Task Planner turns of an ended window left
# (drafts.remove_leftovers, drafting.remove_leftovers), and fills empty agent profiles from subscriptions connected since Haskap last looked
# (profile_defaults.fill_new_connections); a
# failure of those is printed to stderr. Every request but the public routes needs the
# owner's session (Handler._locked); there is no way to start it without that.
# Returns: the server (call serve_forever on it).
# Errors: OSError through the socket bind (a port in use).
def serve(*, config: PipelineConfig, config_path: Path, tickets_root: Path,
          port: int = 8765, target_args: Sequence[str] = ()) -> ThreadingHTTPServer:
    state = UIState(config, config_path, tickets_root, target_args)
    # The repository chosen last on the page, chosen again (``restore_target``).
    try:
        state.restore_target()
    except Exception as exc:  # noqa: BLE001 - the page asks for a repository as before
        print(f"choosing the last repository again failed: {type(exc).__name__}", file=sys.stderr)
    handler = type("BoundHandler", (Handler,), {"state": state})
    # 127.0.0.1, never 0.0.0.0: only this computer, and a gateway or a tunnel
    # on it, can connect; signing in is still required of each of them.
    httpd = _UIServer(("127.0.0.1", port), handler)
    httpd.daemon_threads = True
    state.port = httpd.server_address[1]
    state.start_continuations()
    # The runs earlier windows started: reconciled now, and every few seconds
    # (harness.runtime.run_control).
    state.start_control()
    # Trash's retention and automatic cleanup of inactive conversations: now, and every
    # hour (harness.ui.conversation_care.Sweeper).
    from harness.ui import conversation_care

    state.conversation_sweeper = conversation_care.Sweeper(state)
    state.conversation_sweeper.start()
    # The project context index (harness.context.project_indexer): its first pass in the
    # background, then when woken after a change (UIState.wake_context) and every minute;
    # never on a page read.
    try:
        from harness.context import project_indexer

        state.context_indexer = project_indexer.Indexer(state)
        state.context_indexer.start()
    except Exception as exc:  # noqa: BLE001 - retrieval then says the index is not ready
        state.context_indexer = None
        print(f"starting the project context index failed: {type(exc).__name__}", file=sys.stderr)
    # What drafting calls and Task Planner turns of a window that ended left in the runs
    # folder, when their process is verified gone (harness.github.drafts.remove_leftovers).
    try:
        from harness.github import drafts

        drafts.remove_leftovers(Path(config.runs_root))
        from harness.workflow import drafting

        drafting.remove_leftovers(Path(config.runs_root))
    except Exception as exc:  # noqa: BLE001 - a tidy-up, never a reason not to start
        print(f"removing what interrupted drafting left failed: {type(exc).__name__}",
              file=sys.stderr)
    # A subscription connected while no Haskap window was looking (on a new
    # data root: every one already signed in) fills the empty profiles as a
    # sign-in on the page does.
    try:
        from harness.runtime import profile_defaults

        profile_defaults.fill_new_connections()
    except Exception as exc:  # noqa: BLE001 - a convenience; a run's Start says what is missing
        print(f"filling empty agent profiles failed: {type(exc).__name__}", file=sys.stderr)
    return httpd
