# adapters/spec_kit_adapter/shim/haskap_specify.py
# Purpose: Runs spec-kit's specify command inside its jail exactly as its console script
#   does (specify_cli:main, its pyproject's [project.scripts] entry) with the arguments it
#   is given. The console script itself cannot be started: its first line names the Python
#   of the folder the environment was built in before it was moved into place.
#   With --commands FILE (a JSON list of specify command lines), runs each in turn in this
#   process, as specify's own main would, stopping at the first that fails (its exit status
#   is the run's): no program is started for them.
#   With --workflow FILE (the runner's plan: {"before": [command lines], "run": the
#   `workflow run` or `workflow resume` command line, "run_id", "state", "record"}), runs the
#   "before" commands the same way, then the workflow with its standard input, output and
#   error on a pseudo-terminal of its own: its gates (GateStep) read a terminal and pause the
#   run without one. Each time a gate waits for its choice (its "Choose [1-N]: " prompt), the
#   gate's message and options, as it printed them, are asked of the person through Haskap's
#   ask tool (adapters/_shared/injail/haskap_ask_mcp.py, on HASKAP_ASK_SOCKET), the options
#   as the only choices, and their choice is typed in. When no answer comes, the terminal is
#   given an end of input, on which the gate takes its own safe verdict (its reject option).
#   A workflow's "github" step asks GitHub through Haskap's sender (github_by_haskap), and the
#   sign-ins of its catalogs are out of reach while a workflow runs (sign_ins).
#   Everything it writes to the terminal is passed on to this program's own output. Its
#   record ("record") holds each gate asked and the run's state (its engine's state.json).
#   On Windows, which has no pseudo-terminal, the workflow runs with a stand-in for one as its
#   standard input (Console: it says it is a terminal, and each line a gate reads is the
#   person's choice, asked the same way), its output read for each gate's prompt.
#   On Windows, specify's writes (a temporary file, then os.replace over its place) are given
#   a few seconds when the virus scanner still holds the file it has just written
#   (patient_replace).
# Used by: adapters/spec_kit_adapter/runner.py (the launch it prepares), on the entry's own
#   venv/bin/python.
#
#   venv/bin/python -I haskap_specify.py init --here ...
#   venv/bin/python -I haskap_specify.py --commands specify-commands.json
#   venv/bin/python -I haskap_specify.py --workflow specify-workflow.json

import codecs
import json
import os
import re
import sys
import threading

# The prompt a gate waits at (specify_cli/workflows/step/gate/__init__.py, GateStep._prompt).
PROMPT = re.compile(r"Choose \[1-(\d+)\]: $")
OPTION = re.compile(r"^\s*\[(\d+)\] (.*)$")
# Haskap's ask tool's limits (harness.entries.ask_person: MAX_QUESTION, MAX_CHOICES,
# MAX_LABEL).
MAX_QUESTION = 4000
MAX_CHOICES = 8
MAX_LABEL = 200
# What is kept of the terminal's output to read a gate from.
TAIL = 256 * 1024
# How specify says that a step of its workflow begins (specify_cli/workflows/command_run.py).
STEP = "  \u25b8 ["


# Returns: ``text`` with each step's line on a line of its own, for Haskap to see it: an agent's
#   answer just before it need not end its line. ``fresh`` says whether a line begins at ``text``.
def steps_on_lines(text: bytes, fresh: bool) -> bytes:
    mark = STEP.encode()
    first, *rest = text.split(mark)
    out = first
    for part in rest:
        begins = out.endswith(b"\n") if out else fresh
        out += (b"" if begins else b"\n") + mark + part
    return out


# Windows' sharing violation: another process (the virus scanner reading a file just written)
# has the file open.
SHARING_VIOLATION = 32


# Returns: A replacement for os.replace (``replace``) that, when Windows refuses with a sharing
#   violation, tries again for up to ``wait_s`` seconds, as the file's reader lets it go.
# Errors: The last OSError, once ``wait_s`` has passed or for any other error.
def patient_replace(replace, wait_s: float = 10.0, sleep=None):
    import time

    sleep = sleep or time.sleep

    def patient(src, dst, *args, **kwargs):
        waited = 0.0
        while True:
            try:
                return replace(src, dst, *args, **kwargs)
            except OSError as exc:
                if getattr(exc, "winerror", None) != SHARING_VIOLATION or waited >= wait_s:
                    raise
            sleep(0.1)
            waited += 0.1
    return patient


# What `specify init` does, by its own tracker's names, as said when each begins.
INIT_STEPS = {"integration": "Installing your agent's commands",
              "shared-infra": "Adding the templates and scripts",
              "constitution": "Writing the constitution",
              "workflow": "Adding its workflow"}


# Has `specify init` say each of its steps as its own tracker first moves it (its live tree is
# drawn only on a terminal), so the run's graph follows it.
def say_init_steps() -> None:
    from specify_cli._console import StepTracker

    update = StepTracker._update

    def said(self, key, *args, **kw):
        told = self.__dict__.setdefault("_haskap_told", set())
        if key in INIT_STEPS and key not in told:
            told.add(key)
            print(INIT_STEPS[key], file=sys.__stdout__, flush=True)
        return update(self, key, *args, **kw)

    StepTracker._update = said


# Has a workflow's "github" step (a label on an issue or a pull request) ask GitHub through Haskap's
# sender on the person's computer (sender.py), which asks them before it puts the label on, in the
# place of the person's own `gh`, which no jail has.
def github_by_haskap() -> None:
    from specify_cli.workflows.step import github as step

    def api(root, endpoint, *, labels=None):
        shared = os.environ.get("HASKAP_SHARED", "")
        if shared and shared not in sys.path:
            sys.path.append(shared)
        import haskap_ask_mcp

        got = haskap_ask_mcp.request({"op": "send", "sender": "github", "url": endpoint,
                                      "labels": labels})
        if not got.get("sent"):
            raise ValueError(str(got.get("text") or got.get("why") or "no answer came"))
        return json.loads(got["text"])

    step._api = api


# Its catalogs' sign-ins (the runner's write_auth: ~/.specify/auth.json), as this process found them.
_SIGN_INS: dict = {}


# Keeps those sign-ins in their file only while ``needed``: in a workflow's run they are not, whose
# agents' commands could read them there.
def sign_ins(needed: bool) -> None:
    path = os.path.join(os.path.expanduser("~"), ".specify", "auth.json")
    if "text" not in _SIGN_INS:
        try:
            with open(path, encoding="utf-8") as f:
                _SIGN_INS["text"] = f.read()
        except OSError:
            _SIGN_INS["text"] = ""
    if os.path.lexists(path):
        os.unlink(path)
    if needed and _SIGN_INS["text"]:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                       encoding="utf-8") as f:
            f.write(_SIGN_INS["text"])


# Returns: specify's exit status for ``args`` (0 when it returned without one).
def _specify(args: list[str]) -> int:
    from specify_cli import main

    if args[:1] == ["workflow"]:
        github_by_haskap()
    sys.argv = ["specify", *args]
    try:
        code = main()
    except SystemExit as stop:
        code = stop.code
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def main_commands(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        commands = json.load(f)
    return _run_all(commands)


def _run_all(commands) -> int:
    say_init_steps()
    for args in commands:
        print("specify " + " ".join(args), flush=True)
        code = _specify([str(a) for a in args])
        if code != 0:
            return code
    return 0


# Returns: (the gate's message, its options) from the terminal's output ``text``, which ends
#   at its prompt for a choice among ``n`` options.
def read_gate(text: str, n: int) -> tuple[str, list[str]]:
    start = text.rfind("┌─ Gate")
    body: list[str] = []
    for line in text[start:].split("\n")[1:] if start >= 0 else []:
        s = line.strip()
        if s.startswith("└"):
            break
        if s.startswith("│"):
            s = s[1:]
            body.append(s.removeprefix(" "))
    options = []
    for line in body[-n:] if n else []:
        m = OPTION.match(line)
        options.append(m.group(2) if m else line.strip())
    message = "\n".join(body[:-n] if n else body).strip()
    return message, options


# Returns: Haskap's ask tool's answer to ``question`` (choices ``choices``, ``other``).
def _ask(question: str, choices: list, other: bool) -> dict:
    shared = os.environ.get("HASKAP_SHARED", "")
    if shared and shared not in sys.path:
        sys.path.append(shared)
    try:
        import haskap_ask_mcp
    except ImportError:
        return {"answered": False, "why": "this run has no way to ask the person"}
    return haskap_ask_mcp.ask(question, choices, other)


# Returns: The option among ``options`` the person chose by ``got`` (Haskap's ask tool's
#   answer), or None.
def chosen(got: dict, options: list[str]) -> str | None:
    if not got.get("answered"):
        return None
    i = got.get("choice")
    if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(options) \
            and len(options) <= MAX_CHOICES and all(len(o) <= MAX_LABEL for o in options):
        return options[i]
    said = str(got.get("answer") or "").strip().lower()
    for o in sorted(options, key=len, reverse=True):
        if said == o.lower() or said.startswith(o.lower() + " ") or said == str(
                options.index(o) + 1):
            return o
    return None


# Asks the person the gate at the end of ``text`` (``n`` options).
# Returns: (what to type at its prompt, the record of the question).
def answer_gate(text: str, n: int, asker=_ask) -> tuple[bytes, dict]:
    message, options = read_gate(text, n)
    question = ("spec-kit's workflow is waiting at a review gate:\n\n"
                + (message or "Review required."))
    if len(question) > MAX_QUESTION:
        question = question[:MAX_QUESTION - 1] + "…"
    as_choices = len(options) <= MAX_CHOICES and all(len(o) <= MAX_LABEL for o in options)
    if as_choices:
        got = asker(question, options, False)
    else:
        got = asker(question + "\n\nAnswer with one of: " + ", ".join(options), [], True)
    choice = chosen(got, options)
    record = {"message": message, "options": options, "choice": choice,
              "answered": bool(got.get("answered")), "by": got.get("by"),
              **({} if choice else {"why": got.get("why") or "no option was chosen"})}
    # No choice: the end of input, on which the gate takes its own safe verdict.
    return ((choice + "\n").encode() if choice else b"\x04"), record


class Relay(threading.Thread):
    """Passes the terminal's output on and answers each gate's prompt (see the header)."""

    def __init__(self, master: int, out: int, asker=_ask) -> None:
        super().__init__(daemon=True)
        self.master, self.out, self.asker = master, out, asker
        self.gates: list[dict] = []

    def run(self) -> None:
        decode = codecs.getincrementaldecoder("utf-8")("replace")
        tail, fresh = "", True
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                break
            if not data:
                break
            _write_all(self.out, steps_on_lines(data, fresh))
            fresh = data.endswith(b"\n")
            tail = (tail + decode.decode(data))[-TAIL:]
            m = PROMPT.search(tail)
            if m:
                reply, record = answer_gate(tail, int(m.group(1)), self.asker)
                self.gates.append(record)
                tail = ""
                note = (f"\n[Haskap: you chose {record['choice']!r}]\n" if record["choice"]
                        else f"\n[Haskap: no choice came ({record['why']})]\n")
                _write_all(self.out, note.encode())
                fresh = True
                try:
                    os.write(self.master, reply)
                except OSError:
                    break


def _write_all(fd: int, data: bytes) -> None:
    while data:
        try:
            n = os.write(fd, data)
        except OSError:
            return
        data = data[n:]


# Runs specify with ``args`` on a pseudo-terminal of its own, its gates asked of the person.
# Returns: (its exit status, the gates asked).
def run_on_terminal(args: list[str]) -> tuple[int, list[dict]]:
    import fcntl
    import struct
    import termios

    master, slave = os.openpty()
    attrs = termios.tcgetattr(slave)
    # Its output as written (no CR added) and no echo of what is typed in.
    attrs[1] &= ~termios.OPOST
    attrs[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 120, 0, 0))
    sys.stdout.flush()
    sys.stderr.flush()
    out = os.dup(1)
    saved = [os.dup(fd) for fd in (0, 1, 2)]
    for fd in (0, 1, 2):
        os.dup2(slave, fd)
    if sys.stdin is None:
        sys.stdin = open(0, encoding="utf-8", closefd=False)  # noqa: SIM115 - fd 0 itself
    relay = Relay(master, out)
    relay.start()
    try:
        code = _specify(args)
    finally:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
        for fd, s in zip((0, 1, 2), saved):
            os.dup2(s, fd)
            os.close(s)
        os.close(slave)
        relay.join(timeout=30)
        os.close(out)
    return code, relay.gates


class _ConsoleOut:
    """Windows: this process's output as specify writes it, its tail kept to read a gate from."""

    def __init__(self, real, console) -> None:
        self._real, self._console = real, console

    def write(self, s):
        fresh = not self._console.tail or self._console.tail.endswith("\n")
        self._console.tail = (self._console.tail + s)[-TAIL:]
        self._real.write(steps_on_lines(s.encode("utf-8", "surrogatepass"), fresh).decode(
            "utf-8", "surrogatepass"))
        return len(s)

    def __getattr__(self, name):
        return getattr(self._real, name)


class Console:
    """Windows' form of the pseudo-terminal (which Windows has none of): specify's own input,
    which says it is a terminal, so its gates ask rather than pause; each line a gate reads
    (input(), its "Choose [1-N]: " prompt) is the person's choice, asked through Haskap's ask
    tool as on a terminal (answer_gate), or the end of input when none comes."""

    def __init__(self, asker=_ask) -> None:
        self.asker = asker
        self.tail = ""
        self.gates: list[dict] = []

    def isatty(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def readline(self, size: int = -1) -> str:
        m = PROMPT.search(self.tail)
        if not m:
            return ""
        reply, record = answer_gate(self.tail, int(m.group(1)), self.asker)
        self.gates.append(record)
        self.tail = ""
        note = (f"\n[Haskap: you chose {record['choice']!r}]\n" if record["choice"]
                else f"\n[Haskap: no choice came ({record['why']})]\n")
        sys.stdout.write(note)
        return "" if reply == b"\x04" else reply.decode()

    def read(self, size: int = -1) -> str:
        return ""

    def close(self) -> None:
        pass


# Windows: runs specify with ``args`` in this process with Console as its input and its output
# read for gates (its gates asked of the person, as run_on_terminal).
# Returns: (its exit status, the gates asked).
def run_on_console(args: list[str], asker=_ask) -> tuple[int, list[dict]]:
    console = Console(asker)
    saved = (sys.stdin, sys.stdout)
    sys.stdin, sys.stdout = console, _ConsoleOut(sys.stdout, console)
    try:
        code = _specify(args)
    finally:
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        sys.stdin, sys.stdout = saved
    return code, console.gates


# Returns: Whether a program started with ``args`` (Popen's, ``shell``, ``executable``,
#   ``env``) is one of Haskap's agent wrappers in the folder ``agents``.
def is_agent(args, shell, executable, env, agents: str) -> bool:
    import shutil

    if shell or executable is not None or isinstance(args, (str, bytes)) or not args:
        return False
    prog = os.fsdecode(args[0])
    if "/" not in prog and os.sep not in prog:
        prog = shutil.which(prog, path=(env if env is not None else os.environ).get("PATH"))
        if prog is None:
            return False
    return os.path.dirname(os.path.realpath(prog)) == os.path.realpath(agents)


# Starts its steps' agents (Haskap's wrappers in ``agents``, which read the run's grant token
# from the environment) with no input from the workflow's terminal, and every other program
# spec-kit starts without the variables holding the
# token (HASKAP_CLIENT_ONLY) and in a Landlock domain of its own nested below this process
# (adapters/_shared/injail/confine.py), so none of them (its workflow's shell steps, a
# project's hook scripts) has the token or can read it from this process's /proc environ.
# Returns: The Landlock ABI that confines them (0 where the kernel cannot).
def keep_grant_to_agents(agents: str) -> int:
    import inspect
    import subprocess

    shared = os.environ.get("HASKAP_SHARED", "")
    if shared and shared not in sys.path:
        sys.path.append(shared)
    import confine

    if not confine.client_only():
        return 0
    # Windows has no preexec_fn (Popen refuses one) and no Landlock: this process, which holds
    # the grant, is opened by no other process of its AppContainer instead
    # (confine.protect_process), and the others start without the grant's variables.
    windows = sys.platform == "win32"
    if windows:
        confine.protect_process()
    child = None if windows else confine.prepared()
    init = subprocess.Popen.__init__
    signature = inspect.signature(init)

    def guarded_init(self, *args, **kw):
        bound = signature.bind(self, *args, **kw)
        a = bound.arguments
        if is_agent(a.get("args"), a.get("shell"), a.get("executable"), a.get("env"), agents):
            # Its agents read nothing of the workflow's terminal (the gates' answers are typed
            # into it), as an agent CLI given a prompt reads nothing of a terminal: their input
            # ends at once (relayed to an agent in a jail of its own, a terminal would never
            # end, and `codex exec` would wait for it).
            if a.get("stdin") is None:
                a["stdin"] = subprocess.DEVNULL
        else:
            env = a.get("env")
            a["env"] = confine.without_client_only(dict(os.environ if env is None else env))
            own = a.get("preexec_fn")
            if child is None:
                pass
            elif own is None:
                a["preexec_fn"] = child
            else:
                def both():
                    child()
                    own()
                a["preexec_fn"] = both
        init(*bound.args, **bound.kwargs)

    subprocess.Popen.__init__ = guarded_init
    return 0 if child is None or getattr(child, "unconfined", False) else confine.abi()


# What its terminal says first.
HELLO = """Spec Kit on your project. Type its commands as you would after `specify`. For example:
  workflow run speckit -i spec="..."   write the spec, the plan and the tasks, and build it
  workflow list                        the workflows of your project
  extension search                     what can be added to it
  integration list                     the agents it can be set up for
Your agents run its workflows' steps. `help` lists every command, `exit` closes the terminal."""


# Returns: Why ``words`` (a specify command) is not run in its terminal, or "".
def not_here(words: list[str]) -> str:
    if words[:2] == ["self", "upgrade"]:
        return "Haskap keeps Spec Kit at the version it checked: it is not upgraded here."
    if words[:1] == ["mcp"]:
        return "That serves another program over its input and output, which is this terminal."
    return ""


# Its terminal: `specify init` with its own choices first when the project is not set up, the task's
# further commands, then those the person types, each a specify of its own (this program again, --one) with its agents'
# grant kept to them.
def main_terminal(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    shared = os.environ.get("HASKAP_SHARED", "")
    if shared and shared not in sys.path:
        sys.path.append(shared)
    import command_prompt

    before = plan.get("before") or []
    program = [sys.executable, "-I", os.path.abspath(__file__), "--one", plan["agents"]]

    # Returns: ``words``, its catalogs' sign-ins in place for them unless they run a workflow.
    def ready(words: list[str]) -> list[str]:
        sign_ins(words[:2] not in (["workflow", "run"], ["workflow", "resume"]))
        return words

    ran = [{"command": " ".join(c), "status": command_prompt.run([*program, *ready(c)])}
           for c in before[:-1]]
    ran += command_prompt.prompt("specify", program, hello=HELLO, first=(before or [[]])[-1],
                                 refused=not_here, change=ready)
    with open(plan["record"], "w", encoding="utf-8") as f:
        json.dump({"commands": ran}, f, indent=1, ensure_ascii=False)
    return 0


def main_workflow(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("agents"):
        keep_grant_to_agents(plan["agents"])
    code = _run_all(plan.get("before") or [])
    sign_ins(False)
    gates: list[dict] = []
    why = ""
    if code == 0:
        args = [str(a) for a in plan["run"]]
        print("specify " + " ".join(args[:3]), flush=True)
        code, gates = run_on_console(args) if sys.platform == "win32" else run_on_terminal(args)
    else:
        why = f"setting the project up first exited with status {code}"
    state = {}
    try:
        with open(plan["state"], encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        why = why or "its run left no state"
    record = {"run_id": plan.get("run_id"), "exit": code, "gates": gates, "state": state,
              **({"why": why} if why else {})}
    os.makedirs(os.path.dirname(plan["record"]), exist_ok=True)
    with open(plan["record"], "w", encoding="utf-8") as f:
        json.dump(record, f, indent=1, ensure_ascii=False)
    return code


if __name__ == "__main__":
    if sys.platform == "win32":
        os.replace = patient_replace(os.replace)
    if sys.argv[1:2] == ["--commands"]:
        sys.exit(main_commands(sys.argv[2]))
    if sys.argv[1:2] == ["--workflow"]:
        sys.exit(main_workflow(sys.argv[2]))
    if sys.argv[1:2] == ["--terminal"]:
        sys.exit(main_terminal(sys.argv[2]))
    if sys.argv[1:2] == ["--one"]:
        keep_grant_to_agents(sys.argv[2])
        sys.exit(_specify(sys.argv[3:]))
    from specify_cli import main

    say_init_steps()
    sys.argv[0] = "specify"
    sys.exit(main())
