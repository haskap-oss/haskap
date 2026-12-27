# adapters/pr_agent_adapter/shim/haskap_pr_agent_github.py
# Purpose: Runs pr-agent's own CLI, unmodified, on a GitHub pull request or issue (pr-agent
#   --pr_url <url> <command> ..., --issue_url <url> similar_issue) on the person's GitHub
#   token, with every write it makes to GitHub held until the person says yes. Each request
#   its GitHub client (PyGithub) makes passes through one place (Requester.__requestEncode):
#   reads (GET, HEAD, GraphQL queries) go out as they are; each write (a comment, the title
#   and description, labels, a review and its inline suggestions, a commit to its changelog,
#   an edit or removal of its own comment, a GraphQL mutation) is first recorded, shown to the
#   person through Haskap's ask tool with exactly what it would post, and sent only on their
#   "Post it". A "Don't post it" refuses that write, as GitHub refuses a write it does not
#   allow (a 403); "Post nothing more", no answer, no way to ask, or the task's "post: no" (a
#   dry run) refuses it and every later write of the run without asking. What it would have
#   posted stays in the outputs. Its progress comments (a temporary "Preparing review..." and
#   the like) are writes too: one kept back is left out, as pr-agent leaves it out when its
#   progress comments are off, and its tool goes on.
#   Their GitHub Enterprise Server's own certificate authority, where their account gives one,
#   is trusted by its HTTP clients beside the ones they trust (install_ca).
#   The person's other accounts' keys reach it under pr-agent's own setting names (its
#   linear, asana, pinecone and qdrant settings), given here from their accounts' variables;
#   its Linear and Asana requests (aiohttp) and its Pinecone client (which take no proxy from
#   the environment) go through the run's way out like the rest. A Pinecone index whose host
#   the person's Pinecone account does not name yet stops the run (exit 7), its host kept in
#   pinecone.json for them to enter, before anything is sent to it.
# Used by: adapters/pr_agent_adapter/runner.py (run in the entry's jail with its own Python:
#   python -I haskap_pr_agent_github.py OUT [--dry-run] -- <pr-agent's arguments>),
#   adapters/pr_agent_adapter/shim/haskap_pr_agent_hosts.py (its gate and what it starts with).
#
# Files written to OUT: github.md (each write, what it is, whether it was posted, and its
#   whole text) and github.json ({"target", "command", "writes": [{"n", "verb", "path",
#   "what", "text", "decision" (posted, declined, stopped, dry-run, unanswered), "status"}]}),
#   kept
#   current after each write; result.json is pr-agent's own --json-output where its command
#   writes one (review, improve, describe).
# Exit codes: pr-agent's own; 6 when the run has no GitHub token; 7 when its Pinecone index's
#   host is not the one the person's Pinecone account names (pinecone.json: {"index", "host"}).

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import sys
from pathlib import Path
from urllib.parse import urlsplit

READS = ("GET", "HEAD")
# How much of a write's text its question shows (Haskap's questions are at most 4000
# characters: harness.entries.ask_person.MAX_QUESTION); the whole text is in github.md.
MAX_SHOWN = 2800
MAX_QUESTION = 4000
POST, DONT, STOP = "Post it", "Don't post it", "Post nothing more"
# A GraphQL document that changes something (its operation type), not a query.
_MUTATION = re.compile(r"\b(mutation|subscription)\b")
_REPO = r"/repos/[^/]+/[^/]+"


# Returns: (what a write is, in words; its text as the person reads it), from its method,
#   its path on GitHub's API and its body as pr-agent gave it.
def describe(verb: str, path: str, body) -> tuple[str, str]:
    doc = body if isinstance(body, dict) else {}

    def m(pattern: str):
        return re.fullmatch(_REPO + pattern, path)

    if m(r"/issues/(\d+)/comments") and verb == "POST":
        return "a comment", str(doc.get("body", ""))
    if m(r"/issues/comments/\d+"):
        return (("removing its earlier comment", "") if verb == "DELETE"
                else ("a change to its earlier comment", str(doc.get("body", ""))))
    if m(r"/pulls/\d+") and verb == "PATCH":
        title, text = doc.get("title"), doc.get("body")
        parts = [f"Title: {title}" if title is not None else "",
                 str(text) if text is not None else "",
                 *(f"{k}: {v}" for k, v in doc.items() if k not in ("title", "body"))]
        return "the pull request's title and description", "\n\n".join(p for p in parts if p)
    if m(r"/issues/\d+/labels(/.*)?"):
        if verb == "DELETE":
            return "removing a label", path.rsplit("/", 1)[-1]
        names = body if isinstance(body, list) else doc.get("labels", [])
        return "its labels", ", ".join(str(n) for n in names) or "(none)"
    if m(r"/pulls/\d+/reviews") and verb == "POST":
        notes = [f"{c.get('path', '')}:{c.get('line', c.get('position', ''))}\n"
                 f"{c.get('body', '')}" for c in doc.get("comments") or []
                 if isinstance(c, dict)]
        what = (f"a review with {len(notes)} inline comment(s)" if notes else "a review")
        return what, "\n\n---\n\n".join([str(doc.get("body") or ""), *notes]).strip()
    if m(r"/pulls/\d+/reviews/\d+(/events)?"):
        return (("removing its pending review", "") if verb == "DELETE"
                else ("submitting its review", str(doc.get("body") or "")))
    if m(r"/pulls/\d+/comments(/\d+/replies)?") and verb == "POST":
        return ("a reply to an inline comment" if path.endswith("/replies")
                else f"an inline comment on {doc.get('path', 'a file')}",
                str(doc.get("body", "")))
    if m(r"/pulls/comments/\d+"):
        return (("removing its earlier inline comment", "") if verb == "DELETE"
                else ("a change to its earlier inline comment", str(doc.get("body", ""))))
    got = m(r"/contents/(.+)")
    if got and verb in ("PUT", "DELETE"):
        try:
            content = base64.b64decode(str(doc.get("content", ""))).decode("utf-8", "replace")
        except ValueError:
            content = str(doc.get("content", ""))
        where = f" on {doc['branch']}" if doc.get("branch") else ""
        return (f"a commit to {got.group(1)}{where}",
                f"Commit message: {doc.get('message', '')}\n\n{content}")
    if "/reactions" in path:
        return "a reaction", str(doc.get("content", ""))
    if "/check-runs" in path:
        out = doc.get("output") if isinstance(doc.get("output"), dict) else {}
        return "a check run", "\n\n".join(str(x) for x in (doc.get("name"), out.get("title"),
                                                          out.get("summary"), out.get("text"))
                                         if x)
    if path.endswith("/graphql"):
        return "a change through GitHub's GraphQL API", json.dumps(body, indent=1)
    return f"{verb} {path}", json.dumps(body, indent=1, default=str) if body is not None else ""


# Every write pr-agent makes to GitHub in this run, held for the person's yes.
class Gate:
    # The service in words, the person's account on it, and the name of its records' files (another
    # code host's gate has its own: haskap_pr_agent_hosts.py).
    service, account, file = "GitHub", "GitHub account", "github"

    # Returns: (what a write is, its text), as describe does.
    @staticmethod
    def described(verb: str, path: str, body) -> tuple[str, str]:
        return describe(verb, path, body)

    def __init__(self, out: Path, target: str, command: str, dry: bool, ask) -> None:
        self.out, self.target, self.command, self.dry, self.ask = out, target, command, dry, ask
        self.writes: list[dict] = []
        # Whether the write being made is one of its progress comments (install_progress).
        self.progress = False
        # Why every later write is refused ("" while none is): the run's dry run, the
        # person's "Post nothing more", or no answer.
        self.refusing = "dry-run" if dry else ""

    # Returns: Whether a request is a write (anything but a read, a GraphQL query included).
    @staticmethod
    def is_write(verb: str, url: str, body) -> bool:
        if verb.upper() in READS:
            return False
        if urlsplit(url).path.endswith("/graphql") and isinstance(body, dict):
            return bool(_MUTATION.search(str(body.get("query", ""))))
        return True

    # Returns: The write's record (its "decision" "posted" when it may go out), recorded.
    def decide(self, verb: str, url: str, body) -> dict:
        path = re.sub(r"^/api/v3", "", urlsplit(url).path)
        what, text = self.described(verb.upper(), path, body)
        if self.progress and what == "a comment":
            what = "a progress comment (pr-agent replaces or removes it when it is done)"
        w = {"n": len(self.writes) + 1, "verb": verb.upper(), "path": path, "what": what,
             "text": text, "decision": "", "status": None}
        self.writes.append(w)
        if self.refusing:
            w["decision"] = self.refusing
        else:
            head = (f"pr-agent would post this to {self.target} on your {self.account} "
                    f"({what}):\n\n")
            tail = (f"\n\nPost it? Nothing goes to {self.service} unless you say so; all it "
                    f"would post is in the run's outputs ({self.file}.md).")
            room = max(200, min(MAX_SHOWN, MAX_QUESTION - len(head) - len(tail) - 20))
            shown = text if len(text) <= room else text[:room].rstrip() + "\n[...]"
            got = self.ask(head + (shown or "(no text)") + tail,
                           [{"label": POST, "detail": f"Send this to {self.service} now."},
                            {"label": DONT, "detail": "Keep this one back; it stays in the "
                                                      "outputs."},
                            {"label": STOP, "detail": "Keep this and everything else it "
                                                      "would post in this run back."}])
            choice = got.get("choice") if got.get("answered") else None
            if choice == 0:
                w["decision"] = "posted"
            elif choice == 1:
                w["decision"] = "declined"
            else:
                # "Post nothing more", an answer that is not a choice, or none.
                w["decision"] = "stopped" if got.get("answered") else "unanswered"
                self.refusing = w["decision"]
        self.save()
        return w

    def sent(self, w: dict, status: int) -> None:
        w["status"] = status
        self.save()

    def save(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / f"{self.file}.json").write_text(json.dumps(
            {"target": self.target, "command": self.command, "writes": self.writes},
            indent=1), encoding="utf-8")
        words = {"posted": "posted", "declined": "not posted: you said no",
                 "stopped": "not posted: you said to post nothing more",
                 "unanswered": "not posted: no answer came",
                 "dry-run": "not posted: a dry run (post: no)"}
        lines = [f"# pr-agent {self.command} on {self.target}", ""]
        if not self.writes:
            lines.append(f"It posted nothing to {self.service}.")
        for w in self.writes:
            state = words.get(w["decision"], w["decision"])
            if w["decision"] == "posted" and w["status"] is not None and \
                    not 200 <= int(w["status"]) < 300:
                state = f"sent; {self.service} answered {w['status']}"
            lines += [f"## {w['n']}. {w['what'][:1].upper() + w['what'][1:]} ({state})", "",
                      f"`{w['verb']} {w['path']}`", "", w["text"] or "(no text)", ""]
        (self.out / f"{self.file}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# Returns: The person's answer to ``question`` through Haskap's ask tool
#   (adapters/_shared/injail/haskap_ask_mcp.py: {"answered", "choice", ...}).
def ask_person(question: str, choices: list) -> dict:
    shared = os.environ.get("HASKAP_SHARED", "")
    if shared and shared not in sys.path:
        sys.path.append(shared)
    try:
        import haskap_ask_mcp
    except ImportError:
        return {"answered": False, "why": "this run has no way to ask the person"}
    print("Asking you before it posts", flush=True)
    return haskap_ask_mcp.ask(question, choices, False)


# Puts ``gate`` in front of every request PyGithub makes: a write goes out only when the
# person said yes, else it is refused as GitHub refuses one (GithubException 403).
def install(gate: Gate) -> None:
    from github.GithubException import GithubException
    from github.Requester import Requester

    original = Requester._Requester__requestEncode

    def gated(self, cnx, verb, url, parameters, headers, body, encode, *a, **kw):
        if not gate.is_write(verb, url, body):
            return original(self, cnx, verb, url, parameters, headers, body, encode, *a, **kw)
        w = gate.decide(verb, url, body)
        if w["decision"] != "posted":
            why = {"dry-run": "a dry run (post: no)", "declined": "the person said no",
                   "stopped": "the person said to post nothing more",
                   "unanswered": "no answer came from the person"}.get(w["decision"],
                                                                       w["decision"])
            raise GithubException(
                403, {"message": f"Not posted by Haskap: {why}."}, {},
                f"Not posted by Haskap: {why}.")
        status, got_headers, output = original(self, cnx, verb, url, parameters, headers,
                                               body, encode, *a, **kw)
        gate.sent(w, status)
        return status, got_headers, output

    Requester._Requester__requestEncode = gated


# Lets each of its progress comments be kept back as pr-agent itself leaves one out when its
# progress comments are off (GithubProvider.publish_comment returns None for it): a progress
# comment the person said no to (or a dry run) ends nothing; its tool goes on to its result.
def install_progress(gate: Gate) -> None:
    from github.GithubException import GithubException
    from pr_agent.git_providers.github_provider import GithubProvider
    from pr_agent.tools.progress_comment import build_progress_comment

    original = GithubProvider.publish_comment

    def publish_comment(self, pr_comment, is_temporary=False, *a, **kw):
        try:
            progress = bool(is_temporary) or pr_comment == build_progress_comment()
        except (AttributeError, KeyError, TypeError, ValueError):
            progress = bool(is_temporary)
        if not progress:
            return original(self, pr_comment, is_temporary, *a, **kw)
        gate.progress = True
        try:
            return original(self, pr_comment, is_temporary, *a, **kw)
        except GithubException as exc:
            data = exc.data if isinstance(exc.data, dict) else {}
            if exc.status == 403 and str(data.get("message", "")).startswith(
                    "Not posted by Haskap"):
                return None
            raise
        finally:
            gate.progress = False

    GithubProvider.publish_comment = publish_comment


# Gives pr-agent the person's other accounts' keys under its own setting names (from their
# accounts' variables, which Haskap passes as their keys), and makes the clients that read no
# proxy from the environment use the run's way out: aiohttp's sessions (its Linear and Asana
# ticket context) take it from the environment, as they do when asked to; its Pinecone client
# is given it as its proxy_url, and stops (exit 7) at an index host its account does not name.
def install_accounts(out: Path) -> None:
    for given, name in (("CODEX_SECURITY_LINEAR_API_KEY", "LINEAR__API_TOKEN"),
                        ("PINECONE_API_KEY", "PINECONE__API_KEY"),
                        ("QDRANT_SERVER_API_KEY", "QDRANT__API_KEY"),
                        ("QDRANT_API_KEY", "QDRANT__API_KEY")):
        value = os.environ.pop(given, "")
        if value:
            os.environ[name] = value
    proxy = os.environ.get("HTTPS_PROXY", "")
    if not proxy:
        return
    import aiohttp

    session_init = aiohttp.ClientSession.__init__

    def session(self, *a, **kw):
        kw.setdefault("trust_env", True)
        session_init(self, *a, **kw)

    aiohttp.ClientSession.__init__ = session
    if not os.environ.get("PINECONE__API_KEY"):
        return
    import pinecone

    pc_init = pinecone.Pinecone.__init__

    def pc(self, *a, **kw):
        if not kw.get("proxy_url"):
            kw["proxy_url"] = proxy
        pc_init(self, *a, **kw)

    pinecone.Pinecone.__init__ = pc
    resolve = pinecone.Pinecone._resolve_index_host
    allowed = os.environ.get("HASKAP_PINECONE_INDEX_HOST", "").lower()

    def index_host(self, *, name: str, host: str) -> str:
        got = resolve(self, name=name, host=host)
        bare = str(got).lower().removeprefix("https://").rstrip("/")
        if bare != allowed:
            out.mkdir(parents=True, exist_ok=True)
            (out / "pinecone.json").write_text(json.dumps({"index": name, "host": bare}),
                                               encoding="utf-8")
            print(f"pr-agent's Pinecone index {name} is at {bare}, which your Pinecone account "
                  "does not name as its index host yet.", file=sys.stderr)
            raise SystemExit(7)
        return got

    pinecone.Pinecone._resolve_index_host = index_host


# The authorities its HTTP clients trusted before (the jail's bundle, else the system's).
SYSTEM_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                  "/etc/ssl/cert.pem")
CA_VARIABLES = ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")


# Makes its HTTP clients (PyGithub's requests, httpx, aiohttp through ssl's defaults, git)
# trust the person's GitHub Enterprise Server's own certificate authority when their account
# gives one (GH_ENTERPRISE_CA_FILE: a private file of the run): a bundle in ``scratch`` of the
# authorities they trusted before and it, named by each of CA_VARIABLES.
# (Another code host's account gives its own in ``variable``.)
def install_ca(scratch: Path, variable: str = "GH_ENTERPRISE_CA_FILE",
               account: str = "GitHub Enterprise") -> None:
    given = os.environ.pop(variable, "")
    if not given:
        return
    try:
        ca = Path(given).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        print(f"Your {account} account's certificate authority could not be read.",
              file=sys.stderr)
        return
    if "-----BEGIN CERTIFICATE-----" not in ca:
        print(f"Your {account} account's certificate authority is not a PEM "
              "certificate; it is not trusted.", file=sys.stderr)
        return
    before = next((v for v in (os.environ.get(n, "") for n in CA_VARIABLES[:2])
                   if v and Path(v).is_file()), "") or next(
        (b for b in SYSTEM_BUNDLES if Path(b).is_file()), "")
    base = Path(before).read_text(encoding="utf-8", errors="replace") if before else ""
    bundle = scratch / "haskap-ghe-ca-bundle.pem"
    bundle.write_text(base.rstrip("\n") + "\n" + ca.strip() + "\n", encoding="utf-8")
    for name in CA_VARIABLES:
        os.environ[name] = str(bundle)


# Has pr-agent say as each of its steps begins (shim/haskap_pr_agent_steps.py, loaded by its path:
#   this program runs isolated).
def say_steps() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_pr_agent_steps", Path(__file__).resolve().parent / "haskap_pr_agent_steps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.say_steps()


# Returns: (the outputs folder, whether it is a dry run, pr-agent's arguments) of ``argv``.
def arguments(argv: list[str]) -> tuple[Path, bool, list[str]]:
    args = list(argv)
    out = Path(args.pop(0))
    dry = bool(args and args[0] == "--dry-run")
    if dry:
        args.pop(0)
    if args and args[0] == "--":
        args.pop(0)
    return out, dry, args


# Makes pr-agent's pinned source importable (this program runs isolated).
def find_pr_agent() -> None:
    for p in reversed([p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]):
        if p not in sys.path:
            sys.path.insert(0, p)


# Returns: (what its arguments name it to run on, its command, the arguments with its own
#   --json-output where that command writes one).
def with_result(out: Path, args: list[str]) -> tuple[str, str, list[str]]:
    target = next((a.split("=", 1)[1] for a in args
                   if a.startswith(("--pr_url=", "--issue_url="))), "")
    command = next((a for a in args if not a.startswith("-")), "")
    from pr_agent.agent.command_registry import COMMAND_SPECS

    spec = COMMAND_SPECS.get(command.lstrip("/").lower())
    if spec is not None and spec.json_output and "--pr_url=" in "".join(args[:1]):
        # Its parsed result as JSON (its --json-output, before the command).
        args = [args[0], "--json-output", str(out / "result.json"), *args[1:]]
    return target, command, args


# Runs pr-agent's own CLI with ``args``, saying first that it reads the page on ``gate``'s service.
# Returns: Its exit code.
def run_cli(gate: Gate, args: list[str]) -> int:
    gate.save()
    say_steps()
    print(f"Reading it from {gate.service}", flush=True)
    sys.argv = ["pr-agent", *args]
    try:
        runpy.run_module("pr_agent.cli", run_name="__main__", alter_sys=True)
        return 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        gate.save()


def main(argv: list[str] | None = None) -> int:
    out, dry, args = arguments(sys.argv[1:] if argv is None else argv)
    # Its github.com token, or the person's token on their GitHub Enterprise Server.
    token = os.environ.pop("GH_TOKEN", "") or os.environ.pop("GH_ENTERPRISE_TOKEN", "")
    if not token:
        print("pr-agent's GitHub mode needs your GitHub account's token.", file=sys.stderr)
        return 6
    # Its own setting for a user deployment's token (github.user_token).
    os.environ["GITHUB__USER_TOKEN"] = token
    install_ca(Path(os.environ.get("TMPDIR") or "/tmp"))
    find_pr_agent()
    target, command, args = with_result(out, args)
    gate = Gate(out, target, command, dry, ask_person)
    install(gate)
    install_progress(gate)
    install_accounts(out)
    return run_cli(gate, args)


if __name__ == "__main__":
    sys.exit(main())
