# harness/extract/responses_agent.py
# Purpose: The reference executor for an extracted agent that speaks OpenAI's Responses API
#   (Codex CLI's turn): the ops of its flow (build the first input items from the profile
#   of the chosen model, take a model turn with the transport and stream retry policies of
#   the spec, the server's Retry-After deciding a server-directed error and how long a retry
#   waits, an error rule's item (the content filter's guidance) added to the history
#   before its retry, route on what the model sent, run the tool calls in order through the
#   spec's hooks and tools, check the context window and compact it (a compaction error
#   retried, ended or, overflowing, retried with the oldest history item left out), end; the
#   last-message file its end leaves: last_message), on top of
#   harness.extract.executor's walk of the flow. Every prompt, tool schema, request field,
#   output format and error text it uses is read from the spec; the tools themselves run as
#   the spec names them: commands through bash as unified exec runs them (sessions, yield,
#   output truncation; on Windows PowerShell, as the pinned Codex runs them there), patches through the pinned binary's own apply_patch, hooks as the
#   configured commands with the spec's payload, code-mode scripts through the pinned
#   code-mode host (harness.extract.code_mode).
# Used by: harness.extract.wire (fidelity), tests/extract/test_codex_extraction.py. A host
#   (harness/host) can use it as the reference semantics of these ops.

from __future__ import annotations

import fnmatch
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import StrictUndefined, Template

from harness.extract import agentspec
from harness.extract.executor import (
    Executor,
    Result,
    SpecError,
    _confine,
    _Failed,
    _kill_group,
    confined_abi,
    confined_child,
)
from harness.extract.responses_standin import Reply, retry_after

BYTES_PER_TOKEN = 4
# Where a hook command's {adapters} points: this checkout's adapters folder.
ADAPTERS = Path(__file__).resolve().parents[2] / "adapters"


# --- text budgets (codex-rs/utils/string/src/truncate.rs, utils/output-truncation) ----------

# Returns: The approximate token count of ``text`` (UTF-8 bytes / 4, rounded up).
def approx_tokens(text: str) -> int:
    return (len(text.encode("utf-8")) + BYTES_PER_TOKEN - 1) // BYTES_PER_TOKEN


# Returns: (head, tail) of ``text`` within ``left`` and ``right`` bytes, on character
#   bounds.
def _split(text: str, left: int, right: int) -> tuple[str, str]:
    data = text.encode("utf-8")
    tail_start_target = max(0, len(data) - right)
    prefix_end, suffix_start, started, i = 0, len(data), False, 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if i + n <= left:
            prefix_end = i + n
        elif i >= tail_start_target and not started:
            suffix_start, started = i, True
        i += n
    suffix_start = max(suffix_start, prefix_end)
    return data[:prefix_end].decode("utf-8"), data[suffix_start:].decode("utf-8")


# Returns: ``text`` cut to about ``max_tokens`` tokens in its middle, with Codex's marker.
def truncate_middle_tokens(text: str, max_tokens: int) -> str:
    size = len(text.encode("utf-8"))
    budget = max_tokens * BYTES_PER_TOKEN
    if not text or (max_tokens > 0 and size <= budget):
        return text
    if budget == 0:
        return f"…{(size + 3) // 4} tokens truncated…"
    left = budget // 2
    head, tail = _split(text, left, budget - left)
    return f"{head}…{(size - budget + 3) // 4} tokens truncated…{tail}"


# Returns: ``text`` within ``max_tokens`` with Codex's warning header when it was cut.
def formatted_truncate(text: str, max_tokens: int) -> str:
    if len(text.encode("utf-8")) <= max_tokens * BYTES_PER_TOKEN:
        return text
    return (f"Warning: truncated output (original token count: {approx_tokens(text)})\n"
            f"Total output lines: {len(text.splitlines())}\n\n"
            f"{truncate_middle_tokens(text, max_tokens)}")


# --- arguments, as serde_json reads them --------------------------------------------------

class ArgsError(ValueError):
    pass


# Returns: serde_json's position wording of ``index`` in ``text``.
def _pos(text: str, index: int) -> str:
    before = text[:index]
    line = before.count("\n") + 1
    col = index - (before.rfind("\n") + 1)
    return f"line {line} column {col}"


class _Scan:
    """A JSON reader that fails with serde_json's messages and positions."""

    def __init__(self, text: str) -> None:
        self.t, self.i = text, 0

    # Raises the ArgsError ``what`` at the current (or given) position.
    def err(self, what: str, at: int | None = None):
        raise ArgsError(f"{what} at {_pos(self.t, self.i if at is None else at)}")

    # Skips whitespace.
    def ws(self) -> None:
        while self.i < len(self.t) and self.t[self.i] in " \t\r\n":
            self.i += 1

    # Returns: the next non-space character, or '' at the end.
    def peek(self) -> str:
        self.ws()
        return self.t[self.i] if self.i < len(self.t) else ""

    # Returns: the next JSON value.
    def value(self, ctx: str = "a value"):
        c = self.peek()
        if not c:
            self.err(f"EOF while parsing {ctx}")
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        if c == '"':
            return self.string()
        m = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?").match(self.t, self.i)
        if m and m.group(0):
            self.i = m.end()
            return json.loads(m.group(0))
        for word, v in (("true", True), ("false", False), ("null", None)):
            if self.t.startswith(word, self.i):
                self.i += len(word)
                return v
            if word.startswith(self.t[self.i:]) and self.t[self.i:]:
                self.i = len(self.t)
                self.err("EOF while parsing a value")
        self.i += 1
        self.err("expected value")

    # Returns: the JSON string starting here.
    def string(self) -> str:
        start = self.i
        self.i += 1
        while self.i < len(self.t):
            c = self.t[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == '"':
                self.i += 1
                return json.loads(self.t[start:self.i])
            self.i += 1
        self.err("EOF while parsing a string")

    # Returns: the object starting here, each member as (value, start, end, the key's end).
    def obj(self) -> dict:
        self.i += 1
        out: dict = {}
        if self.peek() == "}":
            self.i += 1
            return out
        while True:
            c = self.peek()
            if not c:
                self.err("EOF while parsing an object")
            if c != '"':
                self.i += 1
                self.err("key must be a string")
            key = self.string()
            key_end = self.i
            c = self.peek()
            if not c:
                self.err("EOF while parsing an object")
            if c != ":":
                self.i += 1
                self.err("expected `:`")
            self.i += 1
            start = self.i
            out[key] = (self.value(), start, self.i, key_end)
            c = self.peek()
            if not c:
                self.err("EOF while parsing an object")
            self.i += 1
            if c == "}":
                return out
            if c != ",":
                self.err("expected `,` or `}`")

    # Returns: the array starting here.
    def arr(self) -> list:
        self.i += 1
        out = []
        if self.peek() == "]":
            self.i += 1
            return out
        while True:
            out.append(self.value())
            c = self.peek()
            if not c:
                self.err("EOF while parsing a list")
            self.i += 1
            if c == "]":
                return out
            if c != ",":
                self.err("expected `,` or `]`")


# Returns: how serde_json names the kind of ``v`` in an invalid-type error.
def _kind(v) -> str:
    if isinstance(v, bool):
        return f"boolean `{str(v).lower()}`"
    if isinstance(v, int):
        return f"integer `{v}`"
    if isinstance(v, float):
        return f"floating point `{v}`"
    if isinstance(v, str):
        return f"string {json.dumps(v)}"
    if v is None:
        return "null"
    return "sequence" if isinstance(v, list) else "map"


_EXPECT = {"string": "a string", "bool": "a boolean", "u64": "u64", "i32": "i32",
           "usize": "usize", "strings": "a sequence"}


# Returns: whether ``v`` is of the Rust type ``rust``.
def _typed(v, rust: str) -> bool:
    if rust == "string":
        return isinstance(v, str)
    if rust == "bool":
        return isinstance(v, bool)
    if rust in ("u64", "usize"):
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0
    if rust == "i32":
        return isinstance(v, int) and not isinstance(v, bool) and -2**31 <= v < 2**31
    if rust == "strings":
        return isinstance(v, list) and all(isinstance(x, str) for x in v)
    return True


# Returns: The arguments ``text`` holds as a struct with ``fields`` ({name: {type, required,
#   optional, default}}) reads them: unknown keys ignored (refused when ``deny_unknown``, as
#   serde's deny_unknown_fields does), defaults filled.
# Errors: ArgsError with serde_json's message for bad JSON, a wrong type, an unknown field
#   (``deny_unknown``) or a missing field.
def parse_args(text: str, fields: dict, *, deny_unknown: bool = False) -> dict:
    s = _Scan(text)
    s.ws()
    if s.peek() != "{":
        value = s.value()
        s.err(f"invalid type: {_kind(value)}, expected struct")
    members = s.obj()
    if s.peek():
        s.i += 1
        s.err("trailing characters")
    out = {}
    for name, (value, _start, end, key_end) in members.items():
        f = fields.get(name)
        if f is None:
            if deny_unknown:
                raise ArgsError(f"unknown field `{name}`, {_one_of(list(fields))} "
                                f"at {_pos(text, key_end)}")
            continue
        if value is None and f.get("optional"):
            out[name] = None
            continue
        if not _typed(value, f["type"]):
            raise ArgsError(f"invalid type: {_kind(value)}, expected {_EXPECT[f['type']]} "
                            f"at {_pos(text, end)}")
        out[name] = value
    for name, f in fields.items():
        if name in out:
            continue
        if f.get("required"):
            raise ArgsError(f"missing field `{name}` at {_pos(text, s.i)}")
        out[name] = f.get("default")
    return out


# Returns: serde's words for the fields a struct expects (its OneOf).
def _one_of(names: list[str]) -> str:
    quoted = [f"`{n}`" for n in names]
    if not quoted:
        return "there are no fields"
    if len(quoted) == 1:
        return f"expected {quoted[0]}"
    if len(quoted) == 2:
        return f"expected {quoted[0]} or {quoted[1]}"
    return "expected one of " + ", ".join(quoted)


# --- unified exec ---------------------------------------------------------------------------

@dataclass
class _Process:
    proc: subprocess.Popen
    fd: int  # where its output is read from
    buf: bytearray = field(default_factory=bytearray)
    read_to: int = 0
    master: int | None = None  # the PTY's controlling side, when it has one
    done: threading.Event = field(default_factory=threading.Event)

    # Reads the process's output until it closes, then marks it done.
    def pump(self) -> None:
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                break
            self.buf += chunk
        self.proc.wait()
        self.done.set()


# Where Codex looks for PowerShell when PATH has none (shell-command/src/shell_detect.rs).
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
# What Codex puts before every PowerShell command (shell-command/src/powershell.rs).
UTF8_OUTPUT = "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}\n"


# Returns: The program Codex runs as shell ``name``: a "powershell" is PowerShell 7 where it is
#   installed, else Windows PowerShell (get_powershell_shell); any other as PATH has it by its
#   file name, else as named.
def shell_program(name: str) -> str:
    if re.split(r"[\\/]", name)[-1].lower() in ("powershell", "pwsh"):
        return (shutil.which("pwsh") or (PWSH if os.path.isfile(PWSH) else None)
                or shutil.which("powershell") or POWERSHELL)
    return shutil.which(os.path.basename(name)) or name


# Returns: The command line that runs ``command`` in ``shell`` (Shell.derive_exec_args): a
#   PowerShell's with UTF-8 output asked for first, cmd.exe's, or a POSIX shell's.
def shell_argv(shell: str, command: str, login: bool) -> list[str]:
    name = re.split(r"[\\/]", shell)[-1].lower().removesuffix(".exe")
    if name in ("powershell", "pwsh"):
        if not command.lstrip().startswith(UTF8_OUTPUT):
            command = UTF8_OUTPUT + command
        return [shell, *([] if login else ["-NoProfile"]), "-Command", command]
    if name == "cmd":
        return [shell, "/c", command]
    return [shell, "-lc" if login else "-c", command]


class UnifiedExec:
    """Commands as Codex's unified exec runs them: ``shell_argv`` in its own session
    (pipes, stdin closed, stderr joined to stdout; or a PTY), waited on up to the yield time;
    one still running is kept under a random session id for write_stdin."""

    def __init__(self, shell: str, env: dict, home: str) -> None:
        self.shell, self.env, self.home = shell, env, home
        self.sessions: dict[int, _Process] = {}

    # Returns: the _Process of ``argv`` started in ``cwd`` (in a PTY when ``tty``).
    def start(self, argv: list[str], cwd: str, tty: bool) -> _Process:
        # Each command in a Landlock domain of its own (confined), as the original's run through
        # its confined login shell.
        if tty and sys.platform == "win32":
            from harness.runtime import windows_terminal

            proc = windows_terminal.Program(argv, cwd=cwd, env=self.env)
            p = _Process(proc, proc.shown, master=proc.typed)
        elif tty:
            import pty  # POSIX only; imported here so this module imports on Windows too

            master, slave = pty.openpty()
            proc = subprocess.Popen(argv, cwd=cwd, env=self.env, stdin=slave, stdout=slave,
                                    stderr=slave, start_new_session=True, close_fds=True,
                                    preexec_fn=confined_child())  # noqa: PLW1509 - no threads touched
            os.close(slave)
            p = _Process(proc, master, master=master)
        else:
            proc = subprocess.Popen(argv, cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True, preexec_fn=confined_child())  # noqa: PLW1509
            p = _Process(proc, proc.stdout.fileno())
        threading.Thread(target=p.pump, daemon=True).start()
        return p

    # Returns: (new output, exit code or None) after waiting up to ``ms``.
    @staticmethod
    def collect(p: _Process, ms: int) -> tuple[str, int | None]:
        p.done.wait(ms / 1000)
        if p.done.is_set():
            time.sleep(0.01)
        out = bytes(p.buf[p.read_to:])
        p.read_to = len(p.buf)
        code = p.proc.returncode if p.done.is_set() else None
        return out.decode("utf-8", errors="replace"), code

    # Returns: a new random session id under which ``p`` is kept.
    def keep(self, p: _Process) -> int:
        while True:
            sid = random.randrange(1_000, 100_000)
            if sid not in self.sessions:
                self.sessions[sid] = p
                return sid

    # Kills every process still kept.
    def close(self) -> None:
        for p in self.sessions.values():
            try:
                _kill_group(p.proc)
            except (OSError, subprocess.SubprocessError):
                pass
        self.sessions.clear()


# Returns: a unified exec output as Codex words it (header lines, then the output).
def _exec_text(fmt: dict, *, chunk: str, wall: float, code: int | None, session: int | None,
               original: int | None, output: str) -> str:
    parts = []
    if chunk:
        parts.append(fmt["chunk"].replace("{chunk_id}", chunk))
    parts.append(fmt["wall_time"].replace("{seconds}", f"{wall:.4f}"))
    if code is not None:
        parts.append(fmt["exited"].replace("{exit_code}", str(code)))
    if session is not None:
        parts.append(fmt["running"].replace("{session_id}", str(session)))
    if original is not None:
        parts.append(fmt["original_tokens"].replace("{count}", str(original)))
    parts.append(fmt["output"])
    return "\n".join(parts) + "\n" + output


# --- hooks ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class HookResult:
    blocked: bool
    reason: str = ""
    ran: int = 0


# Runs the hooks of ``event`` whose matcher matches ``tool`` (or one of ``aliases``) with
# ``payload`` on standard input, each as ``/bin/sh -c command``, or on Windows as Codex runs one
# in its session's shell, PowerShell ({python}: the Python this runs on).
# Returns: The HookResult: blocked when one exits 2 with a reason on stderr.
def run_hooks(hooks: list, event: str, tool: str, aliases: list, payload: dict, env: dict,
              cwd: str) -> HookResult:
    ran = 0
    for group in hooks:
        if group.get("event") != event:
            continue
        matcher = group.get("matcher") or ""
        if matcher and not any(re.search(matcher, n) for n in [tool, *aliases]):
            continue
        for h in group.get("hooks") or []:
            ran += 1
            command = h["command"]
            for name, value in (("{adapters}", str(ADAPTERS)), ("{python}", sys.executable)):
                command = command.replace(
                    name, value.replace("'", "''") if sys.platform == "win32" else value)
            argv = [shell_program("powershell"), "-NoProfile", "-Command", command] \
                if sys.platform == "win32" else ["/bin/sh", "-c", command]
            try:
                r = subprocess.run(argv, input=json.dumps(payload),
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd, env=env,
                                   timeout=int(h.get("timeout") or 600), check=False,
                                   preexec_fn=confined_child())
            except subprocess.TimeoutExpired:
                continue
            reason = r.stderr.strip()
            if r.returncode == 2 and reason:
                return HookResult(True, reason, ran)
    return HookResult(False, "", ran)


# --- the executor ---------------------------------------------------------------------------

# Returns: The host's IANA time zone as Codex reads it (TZ when it names one, else the zone
#   /etc/localtime links to; on Windows the one its own ICU gives), or "UTC".
def local_timezone() -> str:
    tz = os.environ.get("TZ", "").lstrip(":")
    if "/" in tz and not tz.startswith("/"):
        return tz
    if sys.platform == "win32":
        import ctypes

        name, error = ctypes.create_unicode_buffer(128), ctypes.c_int()
        try:
            length = ctypes.WinDLL("icu.dll").ucal_getDefaultTimeZone(name, len(name),
                                                                      ctypes.byref(error))
        except (OSError, AttributeError):
            return "UTC"
        return name.value if length > 0 and error.value <= 0 else "UTC"
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        return "UTC"
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else "UTC"


# Returns: a time-ordered UUID, the shape of Codex's own item ids.
def _uuid7() -> str:
    ms = int(time.time() * 1000)
    rnd = uuid.uuid4().int
    v = (ms << 80) | (0x7 << 76) | ((rnd >> 64) & 0xFFF) << 64 | (0b10 << 62) | (rnd & (2**62 - 1))
    return str(uuid.UUID(int=v))


class ResponsesExecutor(Executor):
    """harness.extract.executor's walk with the ops of a Responses-API agent."""

    # ``hook_env``: the environment hook commands run with (e.g. HASKAP_RISK_SOCKET).
    def __init__(self, doc: dict, model, *, hook_env: dict | None = None, **kw) -> None:
        super().__init__(doc, model, **kw)
        self.hook_env = dict(hook_env or {})
        self.profile: dict = {}
        self.slug = ""
        self.thread_id = _uuid7()
        self.exec: UnifiedExec | None = None
        # The environment every program it starts for the model gets (_op_begin).
        self.command_env: dict | None = None
        self.code_mode = None
        self.reply: Reply | None = None
        self._quiet = 0

    # --- helpers ------------------------------------------------------------------------------

    def _t(self, name: str) -> str:
        return self.templates[name]

    # Returns: ``value`` with its $render, $text, $tools and $id leaves filled in.
    def _render_leaf(self, value):
        if isinstance(value, dict) and "$render" in value:
            return Template(value["$render"], undefined=StrictUndefined,
                            keep_trailing_newline=True).render(**self._context_vars())
        if isinstance(value, dict) and "$text" in value:
            name = value["$text"]
            return self.templates[self.profile["instructions"] if name == "$instructions"
                                  else name]
        if isinstance(value, dict) and "$tools" in value:
            return [self._tool_schema(t) for t in value["$tools"]]
        if isinstance(value, dict) and "$id" in value:
            prefix = value["$id"]
            return f"{prefix}_{_uuid7() if prefix != 'at' else uuid.uuid4()}"
        if isinstance(value, dict):
            return {k: self._render_leaf(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._render_leaf(v) for v in value]
        return value

    # Returns: the variables the context items are rendered with.
    def _context_vars(self) -> dict:
        s = self.settings
        return {"task": self._inputs.get("task", ""), "cwd": s["cwd"],
                "codex_home": s["codex_home"], "shell": s["shell_name"],
                "current_date": s["current_date"] or time.strftime("%Y-%m-%d"),
                "timezone": s["timezone"] or local_timezone(), "model": self.slug}

    # Returns: the wire schema of tool component ``tid``.
    def _tool_schema(self, tid: str) -> dict:
        return self.comps[tid]["metadata"]["haskap"]["wire_schema"]

    # Chooses the model's profile as Codex looks a model up in its catalogue.
    def _select(self) -> None:
        models = self.meta["models"]
        slug = str(self.settings["model"]).split("/", 1)[-1] if self.settings.get(
            "strip_provider") else str(self.settings["model"])
        self.slug = slug
        best = ""
        for cand in models["catalogue"]:
            if slug.startswith(cand) and len(cand) > len(best):
                best = cand
        if not best and "/" in slug:
            ns, rest = slug.split("/", 1)
            if "/" not in rest and re.fullmatch(r"[A-Za-z0-9_-]+", ns or "-"):
                for cand in models["catalogue"]:
                    if rest.startswith(cand) and len(cand) > len(best):
                        best = cand
        pid = models["catalogue"][best] if best else models["fallback"]
        self.profile = self.meta["profiles"][pid]
        self._record([("model.profile", pid if pid in ("fallback",) else
                       self.profile["kind"])])

    # Returns: the input items of the next request.
    def _history(self) -> list:
        return self.state["history"]

    # Returns: the request body of the next model request (``compact``: the compaction one,
    #   over ``history`` when given: the turn's with items left out).
    def _body(self, *, compact: bool = False, history: list | None = None) -> dict:
        p = self.profile
        body = {"model": self.slug}
        if p["instructions_placement"] == "instructions":
            body["instructions"] = self._t(p["instructions"])
        body["input"] = json.loads(json.dumps(self._history() if history is None else history))
        if compact:
            # A compaction request offers no tools: in code mode its tool list item is left
            # out (or, as the spec says, kept with no tools in it).
            if self.meta["compaction"].get("tool_list") == "left_out":
                body["input"] = [i for i in body["input"] if i.get("type") != "additional_tools"]
            for item in body["input"]:
                if item.get("type") == "additional_tools":
                    item["tools"] = []
            body["input"].append(json.loads(json.dumps(self.meta["compaction"]["prompt_item"])))
        if p["tools_placement"] == "tools":
            body["tools"] = [] if compact else [self._tool_schema(t) for t in p["tools"]]
        for k, v in p["request"].items():
            body[k] = json.loads(json.dumps(v))
        if compact:
            body["parallel_tool_calls"] = False
        body["prompt_cache_key"] = self.thread_id
        body["client_metadata"] = {"session_id": self.thread_id}
        return body

    # One request with the transport layer's retries (5xx re-sent as is), each resend
    # recorded at ``bp`` (model.reply, or context.compaction for a compaction request).
    def _send(self, body: dict, bp: str = "model.reply") -> Reply:
        policy = self.meta["retry"]["transport"]
        attempt = 0
        while True:
            r = self.model.request(body, dict(self.profile.get("headers") or {}))
            if r.status < 500 or attempt >= policy["max_retries"]:
                return r
            attempt += 1
            kind = self._classify(r)[1]
            self._record([(bp, "retry" if bp != "model.reply" else f"retry:{kind}")])
            self.sleep(self._delay(r, policy, attempt))

    # Returns: how long to wait before retry number ``attempt`` after Reply ``r``: the
    #   server's Retry-After when it gave one, else ``policy``'s backoff.
    def _delay(self, r: Reply, policy: dict, attempt: int) -> float:
        advised = retry_after(r)
        if advised is not None:
            return advised
        return policy["base_delay_ms"] * 2 ** (attempt - 1) / 1000

    # Returns: ("ok"|"retry"|"fatal", the error kind) for Reply ``r``.
    def _classify(self, r: Reply) -> tuple[str, str]:
        rule = self._rule(r)
        return rule["then"], rule["kind"]

    # Returns: the spec's rule Reply ``r`` falls under (error_rule).
    def _rule(self, r: Reply) -> dict:
        return error_rule(self.meta["retry"]["errors"], r)

    # Returns: whether Reply ``r`` overflowed the context window by one of ``codes`` (on a
    #   failed response or an HTTP 400).
    @staticmethod
    def _overflowed(r: Reply, codes) -> bool:
        if r.failed is not None:
            return str(r.failed.get("code") or "") in codes
        return r.status == 400 and str((r.error or {}).get("code") or "") in codes

    # Returns: an output item as it is kept in history (and sent back).
    def _echo(self, item: dict) -> dict:
        """An output item as it is kept in history (and sent back)."""
        t = item.get("type")
        keep = self.meta["history_items"].get(t)
        if keep is None:
            return dict(item)
        out = {}
        for k in keep["fields"]:
            if k in item:
                out[k] = item[k]
            elif k in keep.get("defaults", {}):
                out[k] = keep["defaults"][k]
        if t == "message":
            out["content"] = [{kk: p[kk] for kk in keep["content_fields"] if kk in p}
                              for p in item.get("content") or []]
        return out

    # --- ops ----------------------------------------------------------------------------------

    def _op_begin(self, node, h) -> None:
        self._start = self.clock()
        self._select()
        rt = self.meta["tools_runtime"]["unified_exec"]
        # The commands' environment as the spec's shell environment policy passes it on
        # (whatever the host gave as command_env: never a variable it excludes).
        env = env_policy(dict(self.settings.get("command_env") or {}), rt.get("env_policy"))
        env.update(rt["env"])
        env.setdefault("PATH", os.environ.get("PATH", "/usr/bin:/bin"))
        env.setdefault("HOME", self.settings["codex_home"])
        # As Haskap's confined shell says, in the original's, which Landlock ABI confines it.
        env[_confine().CONFINED_ENV] = str(confined_abi())
        self.command_env = env
        shell = self.settings["shell_program"]
        self.exec = UnifiedExec(shell_program(shell) if sys.platform == "win32" else shell,
                                env, env["HOME"])

    # Op: the first input items, from the profile's context.
    def _op_init_context(self, node, h) -> None:
        items = self.meta["contexts"][self.profile["context"]]
        self.state["history"] = self._render_leaf(json.loads(json.dumps(items)))
        self.state["initial_count"] = len(self.state["history"])

    # Op: one model request with the stream retry policy; keeps its items and calls.
    def _op_sample(self, node, h) -> None:
        policy = self.meta["retry"]["stream"]
        self.state["n_requests"] += 1
        body = self._body()
        r = self._send(body)
        verdict, kind = self._classify(r)
        self.state["calls"] = []
        self.state["stream_error"] = ""
        self.state["end_turn_false"] = False
        if verdict == "fatal":
            self._record([("model.reply", f"stop:{kind}")])
            raise _Failed(kind, f"HTTP {r.status}" if r.status != 200 else kind)
        last_text = None
        for item in r.items:
            kept = self._echo(item)
            self._history().append(kept)
            if item.get("type") in ("function_call", "custom_tool_call"):
                self.state["calls"].append(item)
            elif item.get("type") == "message" and item.get("role") == "assistant":
                last_text = "".join(p.get("text", "") for p in item.get("content") or []
                                    if p.get("type") == "output_text")
            elif item.get("type") not in ("reasoning", "message"):
                self._record([("output.item", "not_offered")])
        # An error whose rule records an item (the content filter's guidance) adds it to the
        # history before the retry is decided.
        record = self._rule(r).get("record")
        if record is not None:
            self._history().append(self._render_leaf(json.loads(json.dumps(record))))
        if verdict == "retry":
            self.state["stream_retries"] += 1
            if self.state["stream_retries"] > policy["max_retries"]:
                self._record([("model.reply", f"stop:{kind}")])
                raise _Failed(kind, kind)
            self._record([("model.reply", f"retry:{kind}")])
            self.state["stream_error"] = kind
            self.sleep(self._delay(r, policy, self.state["stream_retries"]))
            return
        self._record([("model.reply", "completed" if kind == "completed"
                       else f"follow_up:{kind}")])
        self.state["stream_retries"] = 0
        self.state["last_total_tokens"] = int(r.usage["input_tokens"]) + int(
            r.usage["output_tokens"])
        self.state["after_model"] = len(self._history())
        if kind != "completed":
            self.state["end_turn_false"] = True
        self.state["last_agent_message"] = last_text

    # Op: where the turn goes after a response (rules over calls and stream errors).
    def _op_route(self, node, h) -> str:
        self.state["n_calls"] = len(self.state["calls"])
        return self._rules(h)

    # Op: whether the context window is full (rules over the token estimate).
    def _op_token_status(self, node, h) -> str:
        tail = self._history()[self.state.get("after_model", 0):]
        est = sum(approx_tokens(json.dumps(i, separators=(",", ":"))) for i in tail)
        self.state["context_tokens"] = self.state["last_total_tokens"] + est
        self.state["auto_compact_limit"] = int(self.profile["auto_compact_token_limit"])
        return self._rules(h)

    # Op: runs the response's calls in order and keeps one output each.
    def _op_run_tool_calls(self, node, h) -> None:
        outputs = []
        for call in self.state["calls"]:
            outputs.append(self._run_call(call))
            for note in (self.code_mode.take_notes() if self.code_mode is not None else []):
                self._record([("code_mode.notify", "sent")])
                outputs.append({"type": "custom_tool_call_output", "id": f"ctco_{_uuid7()}",
                                "call_id": call["call_id"], "name": call.get("name"),
                                "output": note})
        self._history().extend(outputs)
        self.state["calls"] = []

    # Op: the compaction request and the history that replaces the turn's.
    def _op_compact(self, node, h) -> None:
        comp = self.meta["compaction"]
        tries = 0
        # The history the compaction request is built from: the turn's, until an overflow
        # leaves its oldest item (after the request's prefix) out.
        local = None
        prefix = int(self.profile.get("prefix_items", 0))
        while True:
            r = self._send(self._body(compact=True, history=local), "context.compaction")
            verdict, kind = self._classify(r)
            if verdict == "ok":
                break
            hist = self._history() if local is None else local
            # (The compaction prompt is one more item of its input.)
            if comp.get("trim_codes") and self._overflowed(r, comp["trim_codes"]) \
                    and len(hist) - prefix + 1 > 1:
                self._record([("context.compaction", "trimmed")])
                local = _without_first(hist, prefix)
                tries = 0
                continue
            if verdict == "fatal" or tries >= self.meta["retry"]["stream"]["max_retries"]:
                self._record([("context.compaction", "failed")])
                raise _Failed(kind, "compaction failed")
            self._record([("context.compaction", "retry")])
            tries += 1
            self.sleep(self._delay(r, self.meta["retry"]["stream"], tries))
        self._record([("context.compaction", "summarised")])
        summary = ""
        for item in r.items:
            if item.get("type") == "message" and item.get("role") == "assistant":
                summary = "".join(p.get("text", "") for p in item.get("content") or [])
        initial = self._render_leaf(json.loads(json.dumps(
            self.meta["contexts"][self.profile["context"]])))
        n_ctx = len(initial) - 1  # the context items before the task message
        users = [i for i in self._history()[self.state["initial_count"] - 1:]
                 if i.get("type") == "message" and i.get("role") == "user"
                 and not self._is_summary(i)]
        summary_item = {"type": "message", "id": f"msg_{_uuid7()}", "role": "user",
                        "content": [{"type": "input_text",
                                     "text": self._t(comp["summary_prefix"]) + "\n" + summary}]}
        hist = initial[:n_ctx] + users + [summary_item]
        self.state["history"] = hist
        self.state["initial_count"] = n_ctx + 1
        self.state["after_model"] = len(hist)
        self.state["last_total_tokens"] = 0

    # Returns: whether ``item`` is an earlier compaction summary.
    def _is_summary(self, item: dict) -> bool:
        text = "".join(p.get("text", "") for p in item.get("content") or [])
        return text.startswith(self._t(self.meta["compaction"]["summary_prefix"]))

    # Op: the end; closes what the run started.
    def _op_finish(self, node, h) -> str:
        self._record([("turn.end", h["exit_status"])])
        if self.exec is not None:
            self.exec.close()
        if self.code_mode is not None:
            self.code_mode.close()
        return h["exit_status"]

    # --- tools --------------------------------------------------------------------------------

    def _output_item(self, call: dict, output) -> dict:
        kind = "custom_tool_call_output" if call["type"] == "custom_tool_call" else \
            "function_call_output"
        prefix = "ctco" if kind == "custom_tool_call_output" else "fco"
        return {"type": kind, "id": f"{prefix}_{_uuid7()}", "call_id": call["call_id"],
                "output": output}

    # Returns: the output item of ``call``, dispatched as Codex's tool router does.
    def _run_call(self, call: dict) -> dict:
        disp = self.meta["dispatch"]
        offered = {self.comps[t]["metadata"]["haskap"]["wire_schema"]["name"]: t
                   for t in self.profile["tools"]}
        name = call.get("name", "")
        tid = offered.get(name)
        tool = self.comps[tid]["metadata"]["haskap"] if tid else None
        wire_type = (tool or {}).get("wire_schema", {}).get("type")
        if tool is None or (call["type"] == "custom_tool_call") != (wire_type == "custom"):
            arm = "unsupported_custom" if call["type"] == "custom_tool_call" else "unsupported"
            self._record([("tool.dispatch", arm)])
            return self._output_item(call, disp[arm].replace("{name}", name))
        self._record([("tool.dispatch", tool["implementation"])])
        try:
            text = getattr(self, "_tool_" + tool["implementation"])(call, tool)
        except ArgsError as e:
            self._record([("tool.arguments", "invalid")])
            text = disp["bad_arguments"].replace("{error}", str(e))
        return self._output_item(call, text)

    # Returns: the blocked text when a PreToolUse hook refuses the call, else None.
    def _hook(self, call: dict, tool_name: str, aliases: list, tool_input: dict) -> str | None:
        hooks = self.settings.get("hooks") or []
        payload = {"session_id": self.thread_id, "turn_id": self.thread_id,
                   "transcript_path": None, "cwd": self.settings["cwd"],
                   "hook_event_name": "PreToolUse", "model": self.slug,
                   "permission_mode": "bypassPermissions", "tool_name": tool_name,
                   "tool_input": tool_input, "tool_use_id": call["call_id"]}
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **self.hook_env}
        r = run_hooks(hooks, "PreToolUse", tool_name, aliases, payload, env, self.settings["cwd"])
        if not r.ran:
            return None
        if not r.blocked:
            self._record([("hook.pre_tool_use", "allowed")])
            return None
        self._record([("hook.pre_tool_use", "blocked")])
        return self.meta["dispatch"]["hook_blocked"].replace("{reason}", r.reason).replace(
            "{command}", str(tool_input.get("command", "")))

    # Tool: exec_command.
    def _tool_unified_exec(self, call: dict, tool: dict) -> str:
        args = parse_args(call.get("arguments") or "", tool["argument_fields"])
        self._record([("tool.arguments", "valid")])
        blocked = self._hook(call, "Bash", [], {"command": args["cmd"]})
        if blocked is not None:
            return blocked
        rt = self.meta["tools_runtime"]["unified_exec"]
        env_id = args.get("environment_id")
        if env_id is not None and env_id not in rt["environments"]:
            self._record([("exec.start", "unknown_environment")])
            return rt["unknown_environment"].replace("{environment_id}", str(env_id))
        if args.get("sandbox_permissions") in rt["escalating"]:
            self._record([("exec.start", "escalation_rejected")])
            return rt["escalation_rejected"]
        intercepted = self._intercept_apply_patch(args["cmd"], call)
        if intercepted is not None:
            return intercepted
        try:
            out, code, session, wall = self._exec_core(args)
        except _ToolFailed as e:
            return str(e)
        return self._exec_output(out, code, session, wall, args.get("max_output_tokens"))

    # Runs the command of ``args`` as unified exec does.
    # Returns: (output so far, exit code or None, session id or None, seconds waited).
    # Errors: _ToolFailed with the model's text when it cannot start.
    def _exec_core(self, args: dict) -> tuple[str, int | None, int | None, float]:
        rt = self.meta["tools_runtime"]["unified_exec"]
        cwd = self.settings["cwd"]
        if args.get("workdir"):
            cwd = os.path.join(cwd, args["workdir"])
        if not os.path.isdir(cwd):
            self._record([("exec.start", "failed")])
            raise _ToolFailed(rt["spawn_failed"])
        login = args["login"] if args.get("login") is not None else rt["login_by_default"]
        if login and rt.get("login_refused"):
            raise _ToolFailed(rt["login_refused"])
        shell = shell_program(args["shell"]) if args.get("shell") else self.exec.shell
        argv = shell_argv(shell, args["cmd"], login)
        yield_ms = min(max(int(args["yield_time_ms"]), rt["min_command_yield_ms"]),
                       rt["max_yield_ms"])
        t0 = time.monotonic()
        p = self.exec.start(argv, cwd, bool(args.get("tty")))
        out, code = self.exec.collect(p, yield_ms)
        wall = time.monotonic() - t0
        session = None
        if code is None:
            session = self.exec.keep(p)
            self._record([("exec.result", "running")])
        else:
            self._record([("exec.result", "exited_zero" if code == 0 else "exited_nonzero")])
        return out, code, session, wall

    # Returns: a command's output as exec_command and write_stdin show it.
    def _exec_output(self, out: str, code, session, wall: float, max_tokens) -> str:
        rt = self.meta["tools_runtime"]["unified_exec"]
        limit = int(self.profile["truncation_tokens"])
        tokens = min(int(max_tokens), limit) if max_tokens is not None else min(
            rt["default_max_output_tokens"], limit)
        text = formatted_truncate(out, tokens)
        self._record([("exec.output", "truncated" if text != out else "whole")])
        return _exec_text(rt["format"], chunk=_chunk_id(), wall=wall, code=code,
                          session=session, original=approx_tokens(out), output=text)

    # Returns: The code-mode result of a command (what a script's tools.exec_command gets).
    def _exec_json(self, args: dict) -> dict:
        try:
            out, code, session, wall = self._exec_core(args)
        except _ToolFailed as e:
            from harness.extract.code_mode import _NestedError

            raise _NestedError(str(e)) from e
        return self._exec_result_json(out, code, session, wall, args.get("max_output_tokens"))

    @staticmethod
    def _exec_result_json(out, code, session, wall, max_tokens) -> dict:
        result: dict = {"chunk_id": _chunk_id(), "wall_time_seconds": wall}
        if code is not None:
            result["exit_code"] = code
        if session is not None:
            result["session_id"] = session
        result["original_token_count"] = approx_tokens(out)
        result["output"] = formatted_truncate(out, int(max_tokens)) if max_tokens is not None \
            else out
        return result

    # Tool: write_stdin.
    def _tool_write_stdin(self, call: dict, tool: dict) -> str:
        args = parse_args(call.get("arguments") or "", tool["argument_fields"])
        self._record([("tool.arguments", "valid")])
        try:
            out, code, session, wall = self._write_stdin_core(args)
        except _ToolFailed as e:
            return str(e)
        return self._exec_output(out, code, session, wall, args.get("max_output_tokens"))

    # Writes to the session of ``args`` and waits as write_stdin does.
    # Returns: (new output, exit code or None, session id or None, seconds waited).
    # Errors: _ToolFailed for a session that does not exist.
    def _write_stdin_core(self, args: dict) -> tuple[str, int | None, int | None, float]:
        rt = self.meta["tools_runtime"]["unified_exec"]
        sid = int(args["session_id"])
        p = self.exec.sessions.get(sid)
        if p is None:
            self._record([("write_stdin.session", "unknown")])
            raise _ToolFailed(rt["unknown_session"].replace("{session_id}", str(sid)))
        self._record([("write_stdin.session", "known")])
        y = max(int(args["yield_time_ms"]), rt["min_yield_ms"])
        y = min(max(y, rt["min_empty_yield_ms"]), rt["max_background_ms"]) if not args["chars"] \
            else min(y, rt["max_yield_ms"])
        t0 = time.monotonic()
        if args["chars"]:
            try:
                os.write(p.master if p.master is not None else p.proc.stdin.fileno(),
                         args["chars"].encode())
            except (OSError, AttributeError):
                pass
        out, code = self.exec.collect(p, y)
        wall = time.monotonic() - t0
        if code is not None:
            del self.exec.sessions[sid]
            self._record([("exec.result", "exited_zero" if code == 0 else "exited_nonzero")])
        else:
            self._record([("exec.result", "running")])
        return out, code, (None if code is not None else sid), wall

    # Returns: the code-mode result of write_stdin.
    def _write_stdin_json(self, args: dict) -> dict:
        try:
            out, code, session, wall = self._write_stdin_core(args)
        except _ToolFailed as e:
            from harness.extract.code_mode import _NestedError

            raise _NestedError(str(e)) from e
        return self._exec_result_json(out, code, session, wall, args.get("max_output_tokens"))

    # Returns: (applied, output or error text) of ``patch`` applied in ``cwd`` by the pinned
    #   binary.
    def _apply_patch(self, patch: str, cwd: str) -> tuple[bool, str]:
        program = self.settings.get("apply_patch_program")
        if not program:
            raise SpecError("apply_patch needs the pinned binary (apply_patch_program)")
        r = subprocess.run([program, self.meta["tools_runtime"]["apply_patch"]["argv1"], patch],
                           cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
                           env=self.command_env, preexec_fn=confined_child())
        if r.returncode == 0:
            return True, r.stdout
        text = r.stderr.strip()
        for pattern, repl in self.meta["tools_runtime"]["apply_patch"].get("cli_errors") or []:
            text = re.sub(pattern, repl, text, flags=re.DOTALL)
        return False, text

    # Tool: apply_patch (freeform).
    def _tool_apply_patch(self, call: dict, tool: dict) -> str:
        rt = self.meta["tools_runtime"]["apply_patch"]
        ok, text = self._apply_patch(call.get("input") or "", self.settings["cwd"])
        if not ok:
            self._record([("apply_patch.result", "verification_failed")])
            return rt["failed"].replace("{error}", text)
        self._record([("apply_patch.result", "applied")])
        return rt["applied"].replace("{output}", text)

    # Returns: the output of an apply_patch heredoc run by exec_command, or None for any
    #   other command.
    def _intercept_apply_patch(self, cmd: str, call: dict) -> str | None:
        rt = self.meta["tools_runtime"]["apply_patch"]
        m = re.fullmatch(rt["heredoc"], cmd, flags=re.DOTALL)
        if not m:
            return None
        cwd = os.path.join(self.settings["cwd"], m.group("dir")) if m.group("dir") else \
            self.settings["cwd"]
        ok, text = self._apply_patch(m.group("patch"), cwd)
        self._record([("exec.intercept", "apply_patch")])
        if not ok:
            return rt["failed"].replace("{error}", text)
        return _exec_text(self.meta["tools_runtime"]["unified_exec"]["format"], chunk="",
                          wall=0.0, code=None, session=None, original=None,
                          output=rt["applied"].replace("{output}", text))

    # Returns: the run's code-mode session, started on first use.
    def _code_mode(self):
        from harness.extract import code_mode

        if self.code_mode is None:
            self.code_mode = code_mode.Session(self, self.settings.get("code_mode_host_program"))
        return self.code_mode

    # Tool: exec (code mode).
    def _tool_code_mode_exec(self, call: dict, tool: dict):
        return self._code_mode().execute(call, tool)

    # Tool: wait (code mode).
    def _tool_code_mode_wait(self, call: dict, tool: dict):
        return self._code_mode().wait(call, tool)

    # Tool: request_user_input_async (accepted at once).
    def _tool_user_input_async(self, call: dict, tool: dict) -> str:
        parse_args(call.get("arguments") or "", tool["argument_fields"] or {})
        return tool["answer"]

    # Tool: send_message_to_user_async (accepted at once, the turn going on; an empty message
    # is refused).
    def _tool_send_message_async(self, call: dict, tool: dict) -> str:
        args = parse_args(call.get("arguments") or "", tool["argument_fields"] or {},
                          deny_unknown=bool(tool.get("deny_unknown_fields")))
        if not str(args.get("message") or "").strip():
            return tool["empty"]
        return tool["answer"]

    # Runs a script's nested tool call, recording no arms (the model sees only the script's
    # output). Returns: its code-mode result. Errors: code_mode._NestedError.
    def _nested_call(self, name: str, kind: str, payload):
        from harness.extract import code_mode

        self._quiet += 1
        try:
            return code_mode.nested_call(self, name, kind, payload)
        finally:
            self._quiet -= 1

    # Records branch arms, except during a script's nested calls.
    def _record(self, pairs) -> None:
        if not self._quiet:
            super()._record(pairs)


class _ToolFailed(Exception):
    """A tool call failed with the text the model is shown."""


# Returns: The rule of a spec's error rules ``errs`` (metadata.haskap.retry.errors) Reply ``r``
#   falls under ({"then": "ok", "kind": "completed"} for a completed answer). A rule the
#   server's advice changes (``with_retry_after``: Codex's server-directed errors, retried
#   only when the server says when) takes that verdict when ``r`` carries a Retry-After.
def error_rule(errs: dict, r: Reply) -> dict:
    rule = _matched_rule(errs, r)
    if rule.get("with_retry_after") and retry_after(r) is not None:
        return {**rule, "then": rule["with_retry_after"]}
    return rule


def _matched_rule(errs: dict, r: Reply) -> dict:
    if r.status != 200:
        code = str((r.error or {}).get("code") or "")
        typ = str((r.error or {}).get("type") or "")
        for rule in errs["http"]:
            if rule.get("status") not in (None, r.status):
                continue
            if rule.get("status_at_least") and r.status < rule["status_at_least"]:
                continue
            if "codes" in rule and code not in rule["codes"] and typ not in rule["codes"]:
                continue
            return rule
        return errs["http_otherwise"]
    if r.failed is not None:
        code = str(r.failed.get("code") or "")
        for rule in errs["failed"]:
            if code in rule["codes"]:
                return rule
        return errs["failed_otherwise"]
    if r.incomplete:
        return errs["incomplete"].get(r.incomplete, errs["incomplete"]["*"])
    if not r.completed:
        return errs["closed_early"]
    return {"then": "ok", "kind": "completed"}


# Returns: ``env`` as the spec's shell environment ``policy`` passes it to a command (Codex's
#   create_env: inherit all, the default exclusions unless ignored, then the policy's own
#   exclusions, each a case-insensitive glob); ``env`` unchanged with no policy.
def env_policy(env: dict, policy: dict | None) -> dict:
    if not policy:
        return dict(env)
    patterns = [] if policy.get("ignore_default_excludes", True) else \
        list(policy.get("default_excludes") or ())
    patterns += list(policy.get("exclude") or ())
    return {k: v for k, v in env.items()
            if not any(fnmatch.fnmatchcase(k.upper(), p.upper()) for p in patterns)}


# Returns: ``history`` without its item at ``index`` and, when that item is a call or a call's
#   output, its counterpart (as Codex's history drops its oldest item:
#   core/src/context_manager/history.rs remove_first_item).
def _without_first(history: list, index: int) -> list:
    out = list(history)
    if index >= len(out):
        return out
    removed = out.pop(index)
    call_id = removed.get("call_id")
    t = str(removed.get("type") or "")
    if call_id is not None and t.endswith("call") != t.endswith("_output"):
        mate = (lambda i: str(i.get("type") or "").endswith("_output")) if t.endswith("call") \
            else (lambda i: str(i.get("type") or "").endswith("call"))
        out = [i for i in out if not (i.get("call_id") == call_id and mate(i))]
    return out


def _chunk_id() -> str:
    return "".join(random.choice("0123456789abcdef") for _ in range(6))


# Returns: What the original's last-message file holds after a turn of ``doc`` that ended with
#   ``exit_status`` (its end node's ``last_message``): ``submission`` (the last agent message),
#   a fixed text (''), or None when the file is not written.
def last_message(doc: dict, exit_status: str, submission: str) -> str | None:
    for c in (doc.get("$referenced_components") or {}).values():
        h = (c.get("metadata") or {}).get("haskap") or {}
        if c.get("component_type") == "EndNode" and h.get("exit_status") == exit_status:
            rule = h.get("last_message")
            if rule == "last_agent_message":
                return submission
            return rule if isinstance(rule, str) else None
    return None


# Returns: The Result of running ``doc`` on ``inputs`` with ``model`` (a ScriptedResponses),
#   with ``settings`` over the spec's defaults (cwd, codex_home, model...).
def run(doc: dict, model, inputs: dict, *, settings: dict, **kw) -> Result:
    if agentspec.validate(doc):
        raise SpecError("the spec is not valid")
    ex = ResponsesExecutor(doc, model, settings=settings, **kw)
    result = ex.run(inputs)
    result.messages = ex.state.get("history", [])
    result.submission = ex.state.get("last_agent_message") or ""
    return result

