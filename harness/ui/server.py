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
CONTEXT_WRITES = ("/api/session", "/api/conversation/", "/api/project/", "/api/projects")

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
        # Sign-ins in progress (harness.subscription.openai_signin), by id. (The scheduler that
        # resumed loop runs paused at a plan limit went with the run page, M13 S4.)
        self._attempts: dict[str, object] = {}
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


    # ---- Git stages (harness.github.stages) ------------------------------
    #
    # After review, each Git operation is its own authorization: prepare the
    # final commit, push it to a branch, open a pull request, mark a draft pull
    # request ready for review, merge it, or (an advanced choice) commit directly
    # to the default branch; a decline is recorded too. The page reads
    # the plan, previews the exact sentence, records the authorization here,
    # and the publish child carries it out (`harness publish --authorization`).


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
                short = _shorten_path(target, roots) if target else ""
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
            # A clarification of Request changes on a loop run (gone with the run page): it
            # makes no model request.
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
                # A clarification of Request changes on a loop run, which went with the run
                # page: kept to read.
                return 409, {"error": "This clarification belongs to a run that is no longer "
                                      "shown here; it is kept to read."}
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
        from harness.record import run_dirs

        for _source, d in run_dirs.run_dirs(self.roots):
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


    # Revisions that did not start for a reason that may pass (Try again starts them):
    # the Task Planner was busy or not set up, the run could not start or its working copy
    # was not found.
    RETRYABLE_NOT_STARTED = ("failed", "working_copy", "busy", "no_planner")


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
            models = [m for part in models.split(",") for m in part.splitlines()]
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

    # Builds the troubleshooting report of a conversation (harness.ui.troubleshooting): the same
    # readable summary the page's Troubleshooting entry shows, for the page and the downloaded
    # file. Built only from the record of the conversation named, bound to it by its stored
    # record; the runs it led to are named, with whether their folder is still here and whether
    # they are still going.
    # Returns: (200, the report with "redaction" (what was removed and REDACTION_CLAIM)),
    #   after a Redactor over the whole result removes key, token, link, code and header
    #   shapes, every key this server holds and the asking session; (404, error) for an
    #   unknown conversation or kind.
    def troubleshooting_report(self, kind: str, ident: str, *,
                               session: str = "") -> tuple[int, dict]:
        import socket
        from datetime import UTC, datetime

        from harness import __version__
        from harness.decide import spec_session
        from harness.record import redaction, run_dirs
        from harness.ui import troubleshooting as ts

        base = {"report_version": ts.REPORT_VERSION, "kind": kind, "haskap_version": __version__,
                "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "execution_computer": socket.gethostname()}
        if kind == "session":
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
                f = run_dirs.find_run(self.roots, rid)
                runs.append({"run_id": rid, "source": f[0],
                             "state": "running" if run_dirs.is_running(f[1]) else "ended"}
                            if f else {"run_id": rid, "state": "no record here"})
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


# Shortens an absolute path for a turn's activity row: relative to the longest of roots that
# contains it, else its last three segments after "…/"; a relative path is returned as is.
def _shorten_path(path: str, roots: Sequence[str] = ()) -> str:
    if not path.startswith("/"):
        return path
    for root in sorted((r for r in roots if r), key=len, reverse=True):
        root = root.rstrip("/")
        if path == root or path.startswith(root + "/"):
            return path[len(root):].lstrip("/") or "."
    parts = [p for p in path.split("/") if p]
    return path if len(parts) <= 3 else "…/" + "/".join(parts[-3:])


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
                # Behind a desktop app, the menu actions that replace ./setup.sh and its
                # subcommands (harness.desktop_host); None on a Linux installation.
                "desktop": desktop_wording.describe(),
            })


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

        if path == "/api/compute":
            return self._json(200, self.state.compute_answer())

        if path == "/api/access":
            return self._json(200, self.state.access(local=self._is_local(),
                                                     current=self._session_header()))


        if path.startswith("/api/session/") and path.endswith(("/report", "/troubleshooting")):
            # A conversation's Troubleshooting: the readable summary the page shows
            # (/troubleshooting) and the same thing as a file to save (/report). Both are built
            # from the one conversation's own record, redacted, and behind the owner's sign-in
            # like every other read.
            tail = "/report" if path.endswith("/report") else "/troubleshooting"
            ident = path[len("/api/session/"):-len(tail)]
            status, report = self.state.troubleshooting_report(
                "session", ident, session=self._session_header() or "")
            if status != 200 or tail == "/troubleshooting":
                return self._json(status, report)
            return self._download(json.dumps(report, indent=1, default=str).encode(),
                                  f"haskap-session-{ident}-report.json", "application/json")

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
                workflow=str(body.get("workflow") or ""))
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

    # Cancels the system checks and app installs, then UIState.stop_turns and
    # UIState.stop_control.
    def _stop_continuations(self) -> None:
        from harness.runtime import app_install, system_checks

        system_checks.cancel()
        app_install.cancel()
        state = getattr(self.RequestHandlerClass, "state", None)
        # Its Task Planner turns end with it (none starts after), and its runs are let go, for
        # another window to take over.
        if state is not None and hasattr(state, "stop_turns"):
            state.stop_turns()
        if state is not None and hasattr(state, "stop_control"):
            state.stop_control()

    # Stops serving, then releases the runs.
    def shutdown(self) -> None:
        try:
            super().shutdown()
        finally:
            self._stop_continuations()

    # Closes the socket, then releases the runs.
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
