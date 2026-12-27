# adapters/pr_agent_adapter/shim/haskap_pr_agent_hosts.py
# Purpose: Runs pr-agent's own CLI, unmodified, on the person's merge or pull request on a code host
#   other than GitHub (GitLab, Bitbucket Cloud or Data Center, Gitea or Forgejo, Gerrit, Azure
#   DevOps, AWS CodeCommit), on their account there, asking them before anything is posted as its
#   GitHub mode does (haskap_pr_agent_github.py, whose gate this uses): every write is recorded,
#   shown to them in full and sent only on their "Post it". Each of those hosts' clients makes its
#   requests through one of three places, and each is held there:
#   * the requests library (GitLab's, Bitbucket's, Gitea's and Azure DevOps' clients, and Gerrit's
#     patch server): HTTPAdapter.send. Reads go out as they are; a write the person does not say yes
#     to is answered here with the 403 a host gives for a write it does not allow;
#   * botocore (CodeCommit): each operation that is not a read;
#   * Gerrit's ssh command: its `gerrit review`, the only one that writes.
#   Its model's own requests (at Haskap's proxy) are not the host's and pass.
#   For Gerrit it also gives pr-agent's git and ssh the person's key, kept in a private file of the
#   run, the server's known host key and the run's way out (ssh_setup).
# Used by: adapters/pr_agent_adapter/runner.py (run in the entry's jail with its own Python: python -I
#   haskap_pr_agent_hosts.py OUT [--dry-run] -- <pr-agent's arguments>, with HASKAP_CODE_HOST naming
#   pr-agent's provider).
#
# Files written to OUT: posts.md and posts.json, as github.md and github.json (haskap_pr_agent_github
#   .py says what they hold); result.json, pr-agent's own --json-output.
# Exit codes: pr-agent's own.

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent


# Returns: The shim ``name`` beside this one, loaded by its path (this program runs isolated).
def _beside(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


github = _beside("haskap_pr_agent_github")

# Each provider (pr-agent's config.git_provider): the service, and the person's account, in words.
HOSTS = {"gitlab": ("GitLab", "GitLab account"),
         "bitbucket": ("Bitbucket", "Bitbucket account"),
         "bitbucket_server": ("Bitbucket", "Bitbucket account"),
         "gitea": ("Gitea", "Gitea account"),
         "gerrit": ("Gerrit", "Gerrit account"),
         "azure": ("Azure DevOps", "Azure DevOps account"),
         "codecommit": ("AWS CodeCommit", "AWS account")}
# The class of each of them, whose progress comments may be kept back (hold_progress).
CLASSES = {"gitlab": "GitLabProvider", "bitbucket": "BitbucketProvider",
           "bitbucket_server": "BitbucketServerProvider", "gitea": "GiteaProvider",
           "gerrit": "GerritProvider", "azure": "AzureDevopsProvider",
           "codecommit": "CodeCommitProvider"}
# The account's field holding its server's own certificate authority, trusted beside the usual ones.
CA_FILES = {"gitlab": "GITLAB_CA_FILE", "bitbucket_server": "BITBUCKET_CA_FILE",
            "gitea": "GITEA_CA_FILE", "azure": "AZURE_DEVOPS_CA_FILE"}
READS = ("GET", "HEAD", "OPTIONS")
# What a write is by its address, the first that matches (its verb first where that decides).
KINDS = ((r"/award_emoji|/reactions", "a reaction"),
         (r"/repository/files/([^/?]+)|/contents/(.+)", "a commit to {}"),
         (r"/labels(/.*)?$", "its labels"),
         (r"/draft_notes", "a draft inline comment"),
         (r"/reviews(/.*)?$", "a review"),
         (r"/(notes|comments|threads|discussions)(/.*)?$", "a comment"),
         (r"/(merge_requests|pullrequests|pull-requests|pulls)/\d+$",
          "the pull request's title and description"),
         (r"/patch$", "a suggested change saved on your patch server"))


# Returns: The text a person reads in one write's body, wherever its host puts it.
def text_of(doc) -> str:
    if isinstance(doc, list):
        return "\n\n---\n\n".join(t for t in map(text_of, doc) if t)
    if not isinstance(doc, dict):
        return "" if doc is None else str(doc)
    said = []
    if doc.get("title") is not None:
        said.append(f"Title: {doc['title']}")
    if doc.get("commit_message"):
        said.append(f"Commit message: {doc['commit_message']}")
    for key in ("body", "note", "text", "raw", "description", "comment", "afterContent"):
        if isinstance(doc.get(key), str):
            said.append(doc[key])
    if isinstance(doc.get("content"), dict):
        said.append(text_of(doc["content"]))
    elif isinstance(doc.get("content"), str):
        content = doc["content"]
        if doc.get("encoding") == "base64":
            try:
                content = base64.b64decode(content).decode("utf-8", "replace")
            except ValueError:
                pass
        said.append(content)
    if isinstance(doc.get("comments"), list):
        said.append(text_of(doc["comments"]))
    for key in ("labels", "add_labels", "name"):
        if doc.get(key):
            names = doc[key] if isinstance(doc[key], list) else [doc[key]]
            said.append("Labels: " + ", ".join(
                str(n.get("name", n) if isinstance(n, dict) else n) for n in names))
    if doc.get("status") is not None:
        said.append(f"Status: {doc['status']}")
    where = place_of(doc)
    if where:
        said.insert(0, where)
    return "\n\n".join(s for s in said if s)


# Returns: "file:line" of an inline comment's body, "" for one that is on no line.
def place_of(doc: dict) -> str:
    for spot in (doc.get("position"), doc.get("inline"), doc.get("anchor"), doc.get("location"),
                 doc.get("threadContext"), doc if "new_position" in doc else None):
        if not isinstance(spot, dict):
            continue
        path = spot.get("new_path") or spot.get("path") or spot.get("filePath")
        end = spot.get("rightFileStart")
        line = (spot.get("new_line") or spot.get("to") or spot.get("line")
                or spot.get("new_position") or (end.get("line") if isinstance(end, dict) else None)
                or spot.get("filePosition"))
        if path:
            return f"{path}:{line}" if line else str(path)
    return ""


# Returns: (what a write is, in words; its text as the person reads it), as the GitHub mode's
#   describe does for GitHub's own addresses.
def describe(verb: str, path: str, body) -> tuple[str, str]:
    text = text_of(body)
    for pattern, what in KINDS:
        got = re.search(pattern, path)
        if not got:
            continue
        if "{}" in what:
            what = what.format(unquote(next((g for g in got.groups() if g), "a file")))
            if isinstance(body, dict) and body.get("branch"):
                what += f" on {body['branch']}"
        elif what == "a comment" and place_of(body if isinstance(body, dict) else {}):
            what = "an inline comment"
        if verb == "DELETE":
            return f"removing {what.replace('a ', 'its earlier ', 1)}", text
        if what == "a comment" and verb in ("PUT", "PATCH"):
            return "a change to its earlier comment", text
        return what, text
    return f"{verb} {path}", text or (json.dumps(body, indent=1, default=str) if body else "")


# The gate of one of those code hosts.
class HostGate(github.Gate):
    file = "posts"

    def __init__(self, provider: str, *args) -> None:
        self.service, self.account = HOSTS[provider]
        super().__init__(*args)

    @staticmethod
    def described(verb: str, path: str, body) -> tuple[str, str]:
        return describe(verb, path, body)

    # Returns: "" when the write may go out, else why it is kept back.
    def why_not(self, w: dict) -> str:
        return {"posted": "", "dry-run": "a dry run (post: no)", "declined": "the person said no",
                "stopped": "the person said to post nothing more",
                "unanswered": "no answer came from the person"}[w["decision"]]


# Returns: A request's body as its host reads it (its JSON, else its text; None for none).
def body_of(body):
    if body is None or hasattr(body, "read") or hasattr(body, "__next__"):
        return None if body is None else "(a file)"
    raw = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    try:
        return json.loads(raw)
    except ValueError:
        return raw


# Holds every write the requests library would send, but its model's own (at ``model``, "host:port").
def hold_requests(gate: HostGate, model: str) -> None:
    import requests
    from requests.adapters import HTTPAdapter

    send = HTTPAdapter.send

    def held(self, request, *args, **kwargs):
        verb, body = (request.method or "GET").upper(), body_of(request.body)
        if verb in READS or urlsplit(request.url).netloc == model \
                or not gate.is_write(verb, request.url, body):
            return send(self, request, *args, **kwargs)
        w = gate.decide(verb, request.url, body)
        why = gate.why_not(w)
        if not why:
            got = send(self, request, *args, **kwargs)
            gate.sent(w, got.status_code)
            return got
        said = f"Not posted by Haskap: {why}."
        got = requests.Response()
        got.status_code, got.reason, got.url, got.request = 403, "Forbidden", request.url, request
        got.headers["Content-Type"] = "application/json"
        got.encoding = "utf-8"
        got._content = json.dumps({"message": said, "error": {"message": said},
                                   "errors": [{"message": said}]}).encode()
        return got

    HTTPAdapter.send = held


# Holds every CodeCommit operation that changes something.
def hold_botocore(gate: HostGate) -> None:
    from botocore.client import BaseClient
    from botocore.exceptions import ClientError

    call = BaseClient._make_api_call

    def held(self, name, params):
        if re.match(r"(Get|List|Describe|BatchGet)", name):
            return call(self, name, params)
        shown = {k[:1].lower() + k[1:]: v for k, v in params.items()}
        w = gate.decide("POST", f"https://codecommit/{'comments' if 'Comment' in name else name}",
                        shown)
        why = gate.why_not(w)
        if why:
            raise ClientError({"Error": {"Code": "AccessDenied",
                                         "Message": f"Not posted by Haskap: {why}."}}, name)
        got = call(self, name, params)
        gate.sent(w, 200)
        return got

    BaseClient._make_api_call = held


# Holds each review message pr-agent sends Gerrit over ssh, and has its git and ssh sign in with the
# person's key (``config``, ssh_setup).
def hold_gerrit(gate: HostGate, config: Path) -> None:
    from pr_agent.git_providers import gerrit_provider

    call, add = gerrit_provider._call, gerrit_provider.add_comment

    # Each of its commands, its ssh ones with the run's own settings.
    def called(*command, **kwargs):
        if command[0] == "ssh":
            command = ("ssh", "-F", str(config), *command[1:])
        return call(*command, **kwargs)

    def add_comment(url, refspec, message):
        w = gate.decide("POST", f"ssh://{url.host}/changes/{refspec.split('/', 2)[-1]}/comments",
                        {"body": message})
        why = gate.why_not(w)
        if why:
            raise PermissionError(f"Not posted by Haskap: {why}.")
        got = add(url, refspec, message)
        gate.sent(w, 200)
        return got

    gerrit_provider._call, gerrit_provider.add_comment = called, add_comment


# Writes the ssh settings of a Gerrit run into ``scratch``: the person's key alone, the server's host
# key in ``known`` (kept in the entry's home: the one their account gives, else the first the server
# shows, which a later run then holds it to), and the way there through the run's way out.
# Returns: The settings file, which its git is given too.
def ssh_setup(scratch: Path, known: Path) -> Path:
    key = os.environ.pop("GERRIT_SSH_KEY_FILE", "")
    given = os.environ.pop("GERRIT_HOST_KEY", "").strip()
    folder = scratch / "ssh"
    folder.mkdir(mode=0o700, exist_ok=True)
    mine = folder / "key"
    # (OpenSSH wants a key file ending in a new line, readable by its owner alone.)
    text = Path(key).read_text(encoding="utf-8") if key else ""
    mine.touch(mode=0o600)
    mine.write_text(text.replace("\r\n", "\n").rstrip("\n") + "\n", encoding="utf-8")
    at = urlsplit(os.environ.get("GERRIT__URL", ""))
    if given:
        fields = given.split()
        # A whole known_hosts line, or the key alone ("ssh-ed25519 AAAA...").
        line = given if fields and not fields[0].startswith(("ssh-", "ecdsa-", "sk-")) else (
            f"[{at.hostname}]:{at.port} {given}" if at.port not in (None, 22)
            else f"{at.hostname} {given}")
        known = folder / "known_hosts"
        known.write_text(line + "\n", encoding="utf-8")
    connect = shlex.join([sys.executable, "-I", str(HERE / "haskap_way_out.py")])
    config = folder / "config"
    config.write_text(
        f"Host *\n  IdentityFile \"{mine}\"\n  IdentitiesOnly yes\n  IdentityAgent none\n"
        f"  BatchMode yes\n  UserKnownHostsFile \"{known}\"\n  GlobalKnownHostsFile none\n"
        f"  StrictHostKeyChecking {'yes' if given else 'accept-new'}\n"
        f"  ProxyCommand {connect} %h %p\n", encoding="utf-8")
    os.environ["GIT_SSH_COMMAND"] = shlex.join(["ssh", "-F", str(config)])
    return config


# Lets each progress comment of ``provider`` be kept back as pr-agent leaves one out when they are
# off (publish_comment returns None): its tool goes on to its result.
def hold_progress(gate: HostGate, provider: str) -> None:
    import pr_agent.git_providers as providers
    from pr_agent.tools.progress_comment import build_progress_comment

    kind = getattr(providers, CLASSES[provider])
    publish = kind.publish_comment

    def publish_comment(self, comment, is_temporary=False, *args, **kwargs):
        try:
            progress = bool(is_temporary) or comment == build_progress_comment()
        except (AttributeError, KeyError, TypeError, ValueError):
            progress = bool(is_temporary)
        if not progress:
            return publish(self, comment, is_temporary, *args, **kwargs)
        gate.progress, before = True, len(gate.writes)
        try:
            return publish(self, comment, is_temporary, *args, **kwargs)
        except Exception:
            if any(w["decision"] != "posted" for w in gate.writes[before:]):
                return None
            raise
        finally:
            gate.progress = False

    kind.publish_comment = publish_comment


def main(argv: list[str] | None = None) -> int:
    out, dry, args = github.arguments(sys.argv[1:] if argv is None else argv)
    provider = os.environ["HASKAP_CODE_HOST"]
    scratch = Path(os.environ.get("TMPDIR") or "/tmp")
    github.install_ca(scratch, CA_FILES.get(provider, ""), HOSTS[provider][0])
    github.find_pr_agent()
    if provider == "gitea":
        # Haskap's own client of Gitea's API, by the name pr-agent asks for it.
        sys.path.append(str(HERE / "gitea"))
    target, command, args = github.with_result(out, args)
    gate = HostGate(provider, out, target, command, dry, github.ask_person)
    hold_requests(gate, urlsplit(os.environ.get("OPENAI__API_BASE", "")).netloc)
    if provider == "codecommit":
        hold_botocore(gate)
    if provider == "gerrit":
        hold_gerrit(gate, ssh_setup(scratch, Path(os.environ["HASKAP_KNOWN_HOSTS"])))
    hold_progress(gate, provider)
    github.install_accounts(out)
    return github.run_cli(gate, args)


if __name__ == "__main__":
    sys.exit(main())
