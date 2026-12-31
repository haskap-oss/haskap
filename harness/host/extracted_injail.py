# harness/host/extracted_injail.py
# Purpose: The program an extracted agent's host node runs INSIDE its entry's jail (copied,
#   unchanged, into the node's folder as hx_extracted.py by harness.host.extracted, beside
#   copies of the reference executor's own files). It runs the agent's loop with
#   harness.extract.executor exactly as its spec says, and nothing else: its prompts and
#   tools are the spec's; its model requests go to Haskap's proxy through the jail's one way
#   out with the run's grant token, through the model client the spec names (LiteLLM, the
#   entry's own pinned copy, as the original's are); every command it runs is first asked of
#   Haskap's risk check (adapters/_shared/injail/risk_client.py) and, refused, is not run and
#   the model is told why; commands run in the jail as the spec's tool says. It writes the
#   trajectory (every message, the exit status and submission) to the node's outputs folder
#   and exits 0 when the flow ended at an end whose outcome is completed, else 1 (2 when it
#   could not start).
#   An agent that speaks OpenAI's Responses API (Codex CLI's turn; client kind "responses")
#   runs on harness.extract.responses_agent instead: its requests are streamed to the run's
#   proxy by ResponsesClient (the standard library's HTTP client, the grant token as the
#   bearer), every command (a direct one or a code-mode script's) is asked of Haskap's
#   risk check through the spec's PreToolUse hook (the entry's own hook script, which it
#   refuses to start without), and its commands inherit the jail's environment as Codex
#   passes it on under the adapter's settings (the spec's env_policy: every variable but
#   those the adapter excludes, the grant's among them) and never the variable its model
#   client reads the grant token from, whatever the spec says: the grant token never
#   reaches a command (nor the code-mode host or apply_patch it starts). It writes the entry's summary output as the original's -o does (the spec's
#   end node says what: for Codex the last agent message when the turn completed, an empty
#   file when it failed), and its trajectory to the node's record folder; it exits 0 when the
#   turn completed, else 1 (2 when it could not start).
# Used by: harness.host.extracted (staged into a node's folder and started by the entry
#   broker under the entry's own Python, or the system's python3 for a Responses agent).
#   Imports only the standard library at the top; the staged executor (and its staged
#   libraries), LiteLLM and risk_client once the staged paths are on sys.path.
#
# Started as: <python> -I hx_extracted.py <staged folder>; the staged folder holds
# request.json: {"inputs", "settings", "client": {"kind": "litellm", "model", "api_base",
# "cache_control": [words] or []} or {"kind": "responses", "url", "key_env"} (an address may be
# the name of the variable that holds it, "{env:NAME}": address),
# "trajectory": <path>, "last_message": <path> or "" (responses), "shared": <the in-jail
# helpers' folder>, "credit": {...}}.

from __future__ import annotations

import copy
import fnmatch
import http.client
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

# What a refused command's output says (the same words the entries' own shims use).
REFUSED = ("Haskap's safety check did not allow this command, so it was not run: {reason}")
REFUSED_INFO = "refused by Haskap's safety check"
TRAJECTORY_FORMAT = "haskap-extracted/1"
# The status a Responses request is given when no answer arrived (the connection failed):
# a 5xx, which the spec's transport policy re-sends, as Codex re-sends on a connection error.
NO_ANSWER = 599
# How long a Responses stream may be silent before it counts as cut (Codex's own stream idle
# timeout, model-provider-info: 300 s).
STREAM_IDLE_S = 300
# Codex's default exclusions (codex-rs/protocol/src/shell_environment.rs: *KEY*, *SECRET*,
# *TOKEN*, any case), applied to a command's environment only for a spec with no policy.
COMMAND_ENV_EXCLUDES = ("*KEY*", "*SECRET*", "*TOKEN*")


# Returns: ``messages`` with an ephemeral cache-control mark on the last one only, as
#   LiteLLM's "default_end" setting has the client put it (mini-swe-agent's
#   models/utils/cache_control.py: each mark cleared, the last message's text made a
#   one-part list carrying it; a tool message carries it on itself).
def default_end(messages: list[dict]) -> list[dict]:
    out = copy.deepcopy(messages)
    for m in out:
        if isinstance(m.get("content"), list) and len(m["content"]) == 1:
            m["content"][0].pop("cache_control", None)
        m.pop("cache_control", None)
    if not out:
        return out
    last = out[-1]
    if last.get("content") is None:
        last["cache_control"] = {"type": "ephemeral"}
        return out
    if not isinstance(last["content"], list):
        last["content"] = [{"type": "text", "text": last["content"],
                            "cache_control": {"type": "ephemeral"}}]
    else:
        last["content"][0]["cache_control"] = {"type": "ephemeral"}
    if last.get("role") == "tool":
        last["content"][0].pop("cache_control", None)
        last["cache_control"] = {"type": "ephemeral"}
    return out


class LiteLLMClient:
    """The model client a spec whose llm_config names LiteLLM is run with: one
    litellm.completion per request (the client's own retries off: the executor makes the
    retries the spec states), its error raised as the executor's ModelHTTPError with the
    HTTP status, its answer read into the executor's Answer with the cost LiteLLM finds (0
    when it finds none)."""

    # ``standin`` is the executor's module of Answer, ToolCall and ModelHTTPError.
    def __init__(self, standin, *, model: str, api_base: str,
                 cache_control: list[str] | tuple = ()) -> None:
        self.s = standin
        self.model, self.api_base = model, api_base
        self.cache = any(w in model.lower() for w in cache_control)

    # Returns: The Answer to ``messages`` with ``tools`` and ``settings`` (model kwargs).
    # Errors: ModelHTTPError with the status of a failed request (500 when it has none).
    def request(self, messages: list[dict], tools: list[dict], settings: dict):
        import litellm

        sent = default_end(messages) if self.cache else messages
        try:
            r = litellm.completion(model=self.model, messages=sent, tools=tools,
                                   api_base=self.api_base, max_retries=0, **settings)
        except Exception as exc:  # noqa: BLE001 - every failure is an HTTP error to the loop
            status = getattr(exc, "status_code", None)
            raise self.s.ModelHTTPError(status if isinstance(status, int) else 500,
                                        str(exc)[:2000]) from None
        try:
            cost = float(litellm.cost_calculator.completion_cost(r, model=self.model))
        except Exception:  # noqa: BLE001 - an unpriced model counts as 0, as upstream
            cost = 0.0
        choice = r.choices[0]
        msg = choice.message
        calls = tuple(self.s.ToolCall(id=str(t.id), name=str(t.function.name),
                                      arguments=t.function.arguments or "")
                      for t in (getattr(msg, "tool_calls", None) or ()))
        usage = r.usage.model_dump() if getattr(r, "usage", None) is not None else {}
        return self.s.Answer(content=msg.content, tool_calls=calls,
                             finish_reason=str(choice.finish_reason or ""), usage=usage,
                             model=str(getattr(r, "model", "") or self.model),
                             cost=cost if cost > 0 else 0.0)


# Returns: A shell (the executor's LocalShell) that asks Haskap's risk check with ``ask``
#   before each command and runs only an allowed one.
def checked_shell(executor, ask):
    class CheckedShell(executor.LocalShell):

        def run(self, command: str, *, cwd: str, env: dict, timeout: int,
                error_text: str) -> dict:
            allowed, reason = ask(command, cwd)
            if not allowed:
                return {"output": REFUSED.format(reason=reason), "returncode": 1,
                        "exception_info": REFUSED_INFO}
            return super().run(command, cwd=cwd, env=env, timeout=timeout,
                               error_text=error_text)

    shell = CheckedShell()
    # The variables the entry's model client reads its grant token from (its launch names them
    # in HASKAP_CLIENT_ONLY): never a command's.
    shell.hidden = client_only()
    # Each in a Landlock domain of its own, so none can read this process's start environment
    # or memory (or pid 1's, or the forwarder's) through /proc.
    shell.confine = True
    return shell


# Returns: The proxy's address ``given`` in the request, a variable's name in it ("{env:NAME}")
#   replaced by that variable's value: on Windows the jail puts the way out's real port in its
#   environment only, never in a file.
def address(given: str, env=None) -> str:
    env = os.environ if env is None else env
    return re.sub(r"\{env:([A-Z0-9_]+)\}", lambda m: env[m.group(1)], given)


# Returns: The variables HASKAP_CLIENT_ONLY names (comma-separated) in ``env``.
def client_only(env=None) -> tuple[str, ...]:
    raw = str((os.environ if env is None else env).get("HASKAP_CLIENT_ONLY") or "")
    return tuple(n.strip() for n in raw.split(",") if n.strip())


# Returns: ``env`` as the spec's shell environment ``policy`` (tools_runtime.unified_exec.
#   env_policy: Codex's create_env under the adapter's settings) passes it to a command, a
#   variable matching one of its patterns (case-insensitive globs) left out; with no policy,
#   everything but a variable whose name matches *KEY*, *SECRET* or *TOKEN*. Whatever the
#   policy, the variables ``client_only`` names (the one the model client reads the grant
#   token from) are left out too: the grant is never a command's.
def command_env(env, policy: dict | None = None, client_only=()) -> dict:
    if policy is None:
        patterns = list(COMMAND_ENV_EXCLUDES)
    else:
        patterns = [] if policy.get("ignore_default_excludes", True) else \
            list(policy.get("default_excludes") or ())
        patterns += list(policy.get("exclude") or ())
    hidden = {str(n) for n in client_only if n}
    return {k: v for k, v in env.items() if k not in hidden
            and not any(fnmatch.fnmatchcase(k.upper(), str(p).upper()) for p in patterns)}


class ResponsesClient:
    """The model client of a Responses agent: one streamed POST of the request body to the
    run's proxy per request, with the profile's headers and the grant token as the bearer,
    read as Codex reads the stream (each output item as it is done, then completed, failed
    or incomplete; a stream that ends or goes silent before is cut), into the executor's
    Reply. An HTTP error is a Reply with its status, error and response headers (a
    Retry-After among them); no answer at all, NO_ANSWER.
    The model each response names is kept (``models``)."""

    # ``reply``: the executor's Reply class.
    def __init__(self, reply, *, url: str, token: str, idle_s: float = STREAM_IDLE_S) -> None:
        self.Reply, self.url, self.token, self.idle_s = reply, url, token, idle_s
        self.models: list[str] = []
        self.sent = 0

    # Returns: The Reply to ``body`` sent with ``headers``.
    def request(self, body: dict, headers: dict | None = None):
        u = urlsplit(self.url)
        data = json.dumps(body).encode()
        sent = {**(headers or {}), "Authorization": f"Bearer {self.token}",
                "Content-Length": str(len(data))}
        self.sent += 1
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=self.idle_s)
        try:
            try:
                conn.request("POST", u.path or "/", body=data, headers=sent)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                return self.Reply(status=NO_ANSWER, error={
                    "message": f"no answer: {type(exc).__name__}: {exc}"[:500]})
            if resp.status != 200:
                raw = resp.read()
                try:
                    err = json.loads(raw).get("error")
                except (ValueError, AttributeError):
                    err = None
                if not isinstance(err, dict):
                    err = {"message": raw.decode("utf-8", "replace")[:2000]}
                # With the server's advice (Retry-After), which decides whether some errors
                # are tried again.
                return self.Reply(status=resp.status, error=err,
                                  headers={k.lower(): v for k, v in resp.getheaders()})
            return self._stream(resp)
        finally:
            conn.close()

    # Returns: The Reply a 200 stream ``resp`` gives.
    def _stream(self, resp):
        items: list = []
        usage = {"input_tokens": 0, "output_tokens": 0}
        completed, failed, incomplete, rid, model = False, None, "", "", ""
        data: list[str] = []
        try:
            while True:
                line = resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text.startswith("data:"):
                    data.append(text[5:].lstrip(" "))
                    continue
                if text or not data:
                    continue
                try:
                    ev = json.loads("\n".join(data))
                except ValueError:
                    break  # a garbled stream ends as cut
                data = []
                kind = ev.get("type")
                r = ev.get("response") or {}
                rid = str(r.get("id") or rid)
                model = str(r.get("model") or model)
                if kind == "response.output_item.done" and isinstance(ev.get("item"), dict):
                    items.append(ev["item"])
                elif kind == "response.completed":
                    completed = True
                    u = r.get("usage") or {}
                    usage = {**u, "input_tokens": int(u.get("input_tokens") or 0),
                             "output_tokens": int(u.get("output_tokens") or 0)}
                    break
                elif kind == "response.failed":
                    failed = dict(r.get("error") or {})
                    break
                elif kind == "response.incomplete":
                    incomplete = str((r.get("incomplete_details") or {}).get("reason")
                                     or "unknown")
                    break
        except (OSError, http.client.HTTPException):
            pass  # silent or broken: cut
        self.models.append(model)
        return self.Reply(items=tuple(items), completed=completed and failed is None,
                          failed=failed, incomplete=incomplete, usage=usage, response_id=rid)


# Writes the trajectory ``req`` names: ``info`` and ``messages``.
def _write_trajectory(req: dict, info: dict, messages: list) -> None:
    Path(req["trajectory"]).write_text(json.dumps(
        {"trajectory_format": TRAJECTORY_FORMAT, "info": info, "messages": messages},
        indent=1, ensure_ascii=False), encoding="utf-8", errors="backslashreplace")


# Writes ``text`` to the last-message file ``req`` names, when it names one and ``text`` is
# not None (the original writes none).
def _write_last_message(req: dict, text: str | None) -> None:
    if req.get("last_message") and text is not None:
        Path(req["last_message"]).write_text(text, encoding="utf-8", errors="backslashreplace")


# Runs a staged Responses agent (Codex CLI's turn) once. Returns: the exit status.
def main_responses(staged: Path, req: dict) -> int:
    from harness.extract import agentspec, responses_agent
    from harness.extract.executor import SpecError
    from harness.extract.responses_standin import Reply

    shared = Path(req["shared"])
    # The spec's hook commands name {adapters}: the folder the in-jail helpers are in.
    responses_agent.ADAPTERS = shared.parents[1]
    risk = os.environ.get("HASKAP_RISK_SOCKET", "")
    doc = agentspec.load(staged / "spec.json")
    hooks = (doc["metadata"]["haskap"]["settings"].get("hooks") or {}).get("default") or []
    checked = any(g.get("event") == "PreToolUse" and g.get("hooks")
                  and "pretooluse_hook.py" in json.dumps(g["hooks"]) for g in hooks)
    if not risk or not checked or not (shared / "pretooluse_hook.py").is_file():
        print("Haskap's command check is not reachable here, so the agent was not started",
              file=sys.stderr)
        return 2
    client = req["client"]
    model = ResponsesClient(Reply, url=address(client["url"]),
                            token=os.environ.get(client["key_env"], ""))
    policy = (doc["metadata"]["haskap"].get("tools_runtime") or {}).get(
        "unified_exec", {}).get("env_policy")
    settings = {**req["settings"],
                # (On Windows the values held for the entry's MCP servers too: theirs alone.)
                "command_env": command_env(os.environ, policy, (
                    client["key_env"], *(n for n in os.environ if n.startswith("HASKAP_MCP_"))))}
    info = {"agent": req.get("credit") or {}}
    try:
        ex = responses_agent.ResponsesExecutor(doc, model, settings=settings,
                                               hook_env={"HASKAP_RISK_SOCKET": risk})
    except SpecError as exc:
        print(f"the spec cannot run: {exc}", file=sys.stderr)
        return 2
    try:
        result = ex.run(req["inputs"])
    except Exception as exc:  # noqa: BLE001 - recorded, and the run fails
        info.update(exit_status="failed", error=f"{type(exc).__name__}: {exc}"[:2000],
                    requests=model.sent, models=model.models)
        _write_last_message(req, responses_agent.last_message(doc, "failed", ""))
        _write_trajectory(req, info, ex.state.get("history", []))
        print(f"{doc.get('name') or doc.get('id')}: failed ({info['error']})")
        return 1
    done = result.exit_status == "completed"
    submission = ex.state.get("last_agent_message") or ""
    info.update(exit_status=result.exit_status, error=result.error, path=result.path,
                decisions=[[bp, arm, n] for (bp, arm), n in sorted(result.decisions.items())],
                requests=model.sent, models=model.models)
    if done:
        info["summary"] = submission
    # The last-message file as the original leaves it (its end node's: the last agent message
    # when it completed; an empty file when it failed, for Codex).
    _write_last_message(req, responses_agent.last_message(doc, result.exit_status, submission))
    _write_trajectory(req, info, ex.state.get("history", []))
    print(f"{doc.get('name') or doc.get('id')}: {result.exit_status}"
          + (f" ({result.error})" if result.error else ""))
    return 0 if done else 1


# Runs the staged agent once. Returns: the process's exit status.
def main(argv: list[str]) -> int:
    staged = Path(argv[1])
    req = json.loads((staged / "request.json").read_text(encoding="utf-8"))
    sys.path[:0] = [str(staged), str(staged / "lib"), str(req["shared"])]
    # It holds the grant token (its environment, its model client): no other process of the
    # jail may read its environment or memory (confine.not_dumpable).
    import confine

    confine.not_dumpable()
    if (req.get("client") or {}).get("kind") == "responses":
        return main_responses(staged, req)
    from risk_client import ask

    from harness.extract import agentspec, executor, standin

    doc = agentspec.load(staged / "spec.json")
    client = req["client"]
    if client.get("kind") != "litellm":
        print(f"no model client {client.get('kind')!r}", file=sys.stderr)
        return 2
    model = LiteLLMClient(standin, model=client["model"], api_base=address(client["api_base"]),
                          cache_control=client.get("cache_control") or ())
    try:
        result = executor.Executor(doc, model, settings=req["settings"],
                                   shell=checked_shell(executor, ask)).run(req["inputs"])
    except executor.SpecError as exc:
        print(f"the spec cannot run: {exc}", file=sys.stderr)
        return 2
    info = {"exit_status": result.exit_status, "submission": result.submission,
            "outcome": result.outcome, "error": result.error, "path": result.path,
            "agent": req.get("credit") or {}}
    Path(req["trajectory"]).write_text(json.dumps(
        {"trajectory_format": TRAJECTORY_FORMAT, "info": info,
         "messages": result.messages}, indent=1, ensure_ascii=False), encoding="utf-8", errors="backslashreplace")
    print(f"{doc.get('name') or doc.get('id')}: {result.exit_status}"
          + (f" ({result.error})" if result.error else ""))
    return 0 if result.outcome == "completed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
