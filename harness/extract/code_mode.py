# harness/extract/code_mode.py
# Purpose: Code mode for the reference executor (harness.extract.responses_agent): runs a
#   model's `exec` scripts and `wait` calls through the pinned Codex's own code-mode host
#   (codex-code-mode-host, V8), speaking its framed protocol on standard input and output
#   (a 4-byte little-endian length, then JSON: codex-rs/code-mode-protocol/src/host) as
#   Codex's client does: the handshake, one session, session/execute and session/wait, and
#   the host's delegate requests (each nested tool call is run by the executor's own tools,
#   through the same hooks; each notify() becomes one more output of the call). Its answers
#   become the call's output exactly as Codex words them (status, wall time, the script's
#   content, "Script error:"), as the spec's code_mode runtime says.
# Used by: harness.extract.responses_agent (the code_mode_exec and code_mode_wait tools).

from __future__ import annotations

import json
import re
import struct
import subprocess
import time

from harness.extract.responses_agent import ArgsError, formatted_truncate, parse_args


class CodeModeError(RuntimeError):
    pass


class Session:
    """One code-mode host process and session, for one run of the executor."""

    def __init__(self, ex, program: str | None) -> None:
        if not program:
            raise CodeModeError("code mode needs the pinned codex-code-mode-host")
        self.ex = ex
        self.rt = ex.meta["tools_runtime"]["code_mode"]
        # (In the commands' environment: nothing the spec's policy keeps from them, so never
        # the grant token.)
        from harness.extract.executor import confined_child

        self.proc = subprocess.Popen([program, "--listen", "stdio"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=getattr(ex, "command_env", None),
                                     # (In a Landlock domain of its own, as a command.)
                                     preexec_fn=confined_child())  # noqa: PLW1509
        self.next_id = 0
        self.session_id = "hx-session"
        self.notes: list[str] = []
        self._send({"type": "connection/hello", "supportedVersions": [1],
                    "requiredCapabilities": [],
                    "optionalCapabilities": sorted(self.rt["optional_capabilities"])})
        hello = self._read()
        if hello.get("type") != "connection/ready":
            raise CodeModeError(f"the code-mode host refused the handshake: {hello}")
        self._operation({"method": "session/open", "sessionId": self.session_id})

    # --- framing ------------------------------------------------------------------------------

    def _send(self, message: dict) -> None:
        data = json.dumps(message).encode()
        self.proc.stdin.write(struct.pack("<I", len(data)) + data)
        self.proc.stdin.flush()

    # Returns: the next message from the host.
    def _read(self) -> dict:
        head = self.proc.stdout.read(4)
        if len(head) < 4:
            raise CodeModeError("the code-mode host closed its output")
        (n,) = struct.unpack("<I", head)
        return json.loads(self.proc.stdout.read(n))

    # Sends operation ``request`` and answers the host's delegate requests until the
    # operation's final answer (``final``: the message type that ends it).
    # Returns: The final message's ok value.
    def _operation(self, request: dict, final: str = "operation/response") -> dict:
        self.next_id += 1
        rid = self.next_id
        self._send({"type": "operation/request", "id": rid, "request": request})
        while True:
            msg = self._read()
            kind = msg.get("type")
            if kind == "delegate/request":
                self._delegate(msg)
                continue
            if msg.get("id") != rid or kind not in ("operation/response",
                                                     "execute/initialResponse"):
                continue
            result = msg.get("result") or {}
            if result.get("status") != "ok":
                raise CodeModeError(str(result.get("message") or "code-mode operation failed"))
            value = result.get("value") or {}
            if kind == final:
                return value
            if final == "operation/response":
                return value

    # --- the host's requests -------------------------------------------------------------------

    def _delegate(self, msg: dict) -> None:
        req = msg.get("request") or {}
        if req.get("type") == "notification/send":
            self.notes.append(str(req.get("text") or ""))
            value = {"type": "notification/delivered"}
            self._send({"type": "delegate/response", "id": msg["id"],
                        "result": {"status": "ok", "value": value}})
            return
        inv = req.get("invocation") or {}
        try:
            result = self.ex._nested_call((inv.get("tool_name") or {}).get("name", ""),
                                          inv.get("tool_kind"), inv.get("input"))
            answer = {"status": "ok", "value": {"type": "tool/result", "result": result}}
        except _NestedError as e:
            answer = {"status": "error", "message": str(e)}
        self._send({"type": "delegate/response", "id": msg["id"], "result": answer})

    # --- the tools -----------------------------------------------------------------------------

    def _output(self, response: dict, max_tokens: int | None):
        (variant, body), = response.items()
        items = [{"type": "input_text", "text": c.get("text", "")}
                 for c in body.get("content_items") or [] if c.get("type") == "input_text"]
        status = {"Yielded": f"Script running with cell ID {body.get('cell_id')}",
                  "Terminated": "Script terminated"}.get(
            variant, "Script completed" if body.get("error_text") is None else "Script failed")
        self.ex._record([("code_mode.script", {"Yielded": "running",
                                               "Terminated": "terminated"}.get(
            variant, "completed" if body.get("error_text") is None else "failed"))])
        if body.get("error_text") is not None:
            items.append({"type": "input_text", "text": f"Script error:\n{body['error_text']}"})
        limit = int(max_tokens) if max_tokens is not None else self.rt["default_max_output_tokens"]
        joined = "\n".join(i["text"] for i in items)
        if items and len(joined.encode("utf-8")) > limit * 4:
            items = [{"type": "input_text", "text": formatted_truncate(joined, limit)}]
        seconds = round(int(body.get("code_mode_host_duration_ns") or 0) / 1e9, 1)
        header = {"type": "input_text",
                  "text": f"{status}\nWall time {seconds:.1f} seconds\nOutput:\n"}
        out = [header, *items]
        return out[0]["text"] if len(out) == 1 else out

    # Runs the model's `exec` call ``call``.
    # Returns: Its output (a string, or content items).
    def execute(self, call: dict, tool: dict):
        source = call.get("input") or ""
        if not source.strip():
            self.ex._record([("code_mode.script", "source_invalid")])
            return self.rt["empty_source"]
        yield_ms = max_tokens = None
        errors = self.rt["pragma_errors"]
        first, _, rest = source.partition("\n")
        m = re.match(r"\s*// @exec:(.*)$", first)
        if m:
            problem = ""
            if not rest.strip():
                problem = errors["no_source"]
            else:
                try:
                    pragma = json.loads(m.group(1).strip() or "null")
                except ValueError:
                    pragma = None
                if not isinstance(pragma, dict):
                    problem = errors["not_object"]
                else:
                    extra = [k for k in pragma if k not in ("yield_time_ms", "max_output_tokens")]
                    if extra:
                        problem = errors["unknown_key"].replace("{key}", extra[0])
                    yield_ms = pragma.get("yield_time_ms")
                    max_tokens = pragma.get("max_output_tokens")
            if problem:
                self.ex._record([("code_mode.script", "source_invalid")])
                return problem
        self.notes = []
        value = self._operation({"method": "session/execute", "sessionId": self.session_id,
                                 "request": {"tool_call_id": call["call_id"],
                                             "enabled_tools": tool["nested_tools"],
                                             "source": source, "yield_time_ms": yield_ms,
                                             "max_output_tokens": max_tokens}},
                                final="execute/initialResponse")
        return self._output(value, max_tokens)

    # Runs the model's `wait` call ``call``.
    # Returns: Its output.
    def wait(self, call: dict, tool: dict):
        args = parse_args(call.get("arguments") or "", tool["argument_fields"])
        if args.get("terminate"):
            value = self._operation({"method": "session/terminate", "sessionId": self.session_id,
                                     "cellId": args["cell_id"]})
        else:
            value = self._operation({"method": "session/wait", "sessionId": self.session_id,
                                     "request": {"cell_id": args["cell_id"],
                                                 "yield_time_ms": int(args["yield_time_ms"])}})
        outcome = value.get("outcome") or value
        if "MissingCell" in outcome:
            self.ex._record([("code_mode.wait", "missing")])
            response = outcome["MissingCell"]
        elif "LiveCell" in outcome:
            self.ex._record([("code_mode.wait", "live")])
            response = outcome["LiveCell"]
        else:
            response = outcome
        return self._output(response, args.get("max_tokens"))

    # Returns: The texts the last script sent with notify(), once.
    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    # Ends the session and the host.
    def close(self) -> None:
        try:
            self._send({"type": "operation/request", "id": self.next_id + 1, "request": {
                "method": "session/shutdown", "sessionId": self.session_id}})
        except OSError:
            pass
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class _NestedError(Exception):
    """A nested tool call failed: the script's promise is rejected with this message."""


# The nested tools of a script, run by the executor ``ex`` as its own tools are.
# Returns: The tool's code-mode result (JSON).
# Errors: _NestedError with the text the model would have been shown.
def nested_call(ex, name: str, kind: str, payload) -> object:
    rt = ex.meta["tools_runtime"]
    if name == "curr_time":
        return {"current_time": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
    if name == "apply_patch":
        ok, text = ex._apply_patch(str(payload or ""), ex.settings["cwd"])
        if not ok:
            raise _NestedError(rt["apply_patch"]["failed"].replace("{error}", text))
        return {}
    fields = ex.meta["code_mode_nested_fields"].get(name)
    if fields is None:
        raise _NestedError(ex.meta["dispatch"]["unsupported"].replace("{name}", name))
    text = json.dumps(payload if payload is not None else {}, separators=(",", ":"))
    try:
        args = parse_args(text, fields)
    except ArgsError as e:
        raise _NestedError(ex.meta["dispatch"]["bad_arguments"].replace("{error}", str(e))) \
            from e
    if name == "exec_command":
        blocked = ex._hook({"call_id": "exec-nested"}, "Bash", [], {"command": args["cmd"]})
        if blocked is not None:
            raise _NestedError(blocked)
        return ex._exec_json(args)
    if name == "write_stdin":
        return ex._write_stdin_json(args)
    raise _NestedError(ex.meta["dispatch"]["unsupported"].replace("{name}", name))
