# adapters/lighthouse_ci_adapter/shim/haskap_lhci.py
# Purpose: "Check how it looks" with Lighthouse CI, unmodified: runs its documented commands
#   on the pinned Node, `lhci collect` over the static site folder (served by its own static
#   server on this jail's loopback, Lighthouse run once per page in the pinned Chrome Headless
#   Shell) and `lhci assert` with its own recommended preset, in a working folder of its own
#   (the site's lighthouserc copied there when its run honours it; nothing is uploaded unless
#   the task asks). Then writes what it found: Lighthouse's category scores per page
#   (OUT/lighthouse.json) and each failed assertion as a SARIF 2.1.0 result
#   (OUT/findings.sarif.json): its level from the preset's (error: error; warn: warning),
#   located by the page's file in the site folder.
# Used by: adapters/lighthouse_ci_adapter/runner.py (run inside the entry's jail with the
#   system Python: python3 -I haskap_lhci.py ...).
#
# With the task's "lhci-upload:" options it then runs `lhci upload` (to the person's own LHCI
# server, temporary-public-storage or the filesystem), its build read from the site's git
# repository. With --serve it runs its server (`lhci server`, its SQLite database in the
# entry's home) until stopped, first checking the pages and uploading the build to it when
# asked (--check). With --github-status (the task's github-status: line) its upload also posts
# each page's result as a GitHub status check on the build's commit, as `lhci upload` posts
# them, once the person says yes: the question (Haskap's ask socket) shows the repository,
# the commit and each status it would post; only then is its token given to `lhci upload`
# (LHCI_GITHUB_TOKEN or LHCI_GITHUB_APP_TOKEN, with its GitHub API host or app URL on its
# command line: on a GitHub Enterprise Server, its API there);
# otherwise it uploads without one, so none is posted. What was decided is
# kept in OUT/upload/github-status.json.
#
# Exit codes: 0 collected and asserted (findings or not); 3 nothing could be collected; 4 no
# page to check; 5 its upload failed; 1 anything else.

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

PRESET = "lighthouse:recommended"
LEVELS = {"error": "error", "warn": "warning"}
# The avatar of a build made up for its own server (Gravatar's default image, as its
# build-context.js links one for an author with no email).
GRAVATAR_DEFAULT = "https://www.gravatar.com/avatar/00000000000000000000000000000000.jpg?d=identicon"


# The secrets of the run (the person's tokens and password), given only to `lhci upload`.
SECRETS = ("HASKAP_LHCI_GITHUB_TOKEN", "HASKAP_LHCI_GITHUB_APP_TOKEN", "LHCI_TOKEN",
           "LHCI_BASIC_AUTH__PASSWORD", "LHCI_GITHUB_TOKEN", "LHCI_GITHUB_APP_TOKEN")
# Haskap's questions are at most 4000 characters (harness.entries.ask_person.MAX_QUESTION).
MAX_QUESTION = 3800


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


# Runs ``cmd`` as subprocess.run does with its output kept (``timeout`` in seconds, ``kw`` its other
#   arguments), its standard output's lines passed on as it prints them, for the live graph.
# Returns: Its subprocess.CompletedProcess.
# Errors: subprocess.TimeoutExpired past ``timeout``.
def run_told(cmd: list[str], timeout: int, **kw) -> subprocess.CompletedProcess:
    import tempfile
    import threading

    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                                text=True, encoding="utf-8", errors="replace", **kw)
        late = threading.Event()
        timer = threading.Timer(timeout, lambda: (late.set(), proc.kill()))
        timer.start()
        lines = []
        try:
            for line in proc.stdout:
                lines.append(line)
                print(line, end="", flush=True)
            code = proc.wait()
        finally:
            timer.cancel()
        if late.is_set():
            raise subprocess.TimeoutExpired(cmd, timeout)
        err.seek(0)
        return subprocess.CompletedProcess(cmd, code, "".join(lines), err.read())


# Returns: This process's environment without the run's secrets (for collect, assert, its
#   server and the browser they start).
def quiet_env() -> dict[str, str]:
    import os

    return {k: v for k, v in os.environ.items() if k not in SECRETS}


# Returns: A page's file in the site folder from the URL Lighthouse CI's server gave it.
def page_of(url: str) -> str:
    path = unquote(urlparse(url).path).lstrip("/")
    return path or "index.html"


# Returns: The SARIF 2.1.0 log of ``failed`` (lhci assert's assertion results).
def sarif(failed: list[dict]) -> dict:
    rules, results = {}, []
    for a in failed:
        audit = str(a.get("auditId") or a.get("name") or "assertion")
        rules[audit] = {"id": audit, "shortDescription": {"text": str(a.get("auditTitle")
                                                                       or audit)}}
        what = (f"{a.get('auditTitle') or audit}: {a.get('name')} was {a.get('actual')}, "
                f"expected {a.get('operator')} {a.get('expected')}")
        results.append({"ruleId": audit, "level": LEVELS.get(str(a.get("level")), "warning"),
                        "message": {"text": what},
                        "locations": [{"physicalLocation": {"artifactLocation": {
                            "uri": page_of(str(a.get("url") or ""))}}}]})
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "Lighthouse CI",
                                          "informationUri": "https://github.com/GoogleChrome/lighthouse-ci",
                                          "rules": list(rules.values())}},
                      "results": results}]}


# Returns: Each page's category scores from the reports lhci collect saved in ``lhci_dir``.
def scores(lhci_dir: Path) -> list[dict]:
    out = []
    for p in sorted(lhci_dir.glob("lhr-*.json")):
        try:
            lhr = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"page": page_of(str(lhr.get("finalDisplayedUrl")
                                        or lhr.get("requestedUrl") or "")),
                    "lighthouse": lhr.get("lighthouseVersion"),
                    "scores": {k: (v or {}).get("score")
                               for k, v in (lhr.get("categories") or {}).items()}})
    return out


# Returns: 0 when ``args``' pages were collected and asserted and what they found written to
#   its outputs folder (scores, the failed assertions as SARIF, Lighthouse's full reports); 3
#   nothing could be collected; 4 no page to check; 1 anything else.
def check(args) -> int:
    if not args.url and not any(args.site.rglob("*.html")):
        print("there is no page to check", file=sys.stderr)
        return 4
    args.work.mkdir(parents=True, exist_ok=True)
    if args.rc is not None:
        import shutil

        shutil.copyfile(args.rc, args.work / args.rc.name)
    common = [args.node, args.lhci]
    what = ([f"--url={u}" for u in args.url] if args.url else
            [f"--staticDistDir={args.site}", f"--maxAutodiscoverUrls={args.pages}"])
    if args.url:
        _say(f"addresses to check: {len(args.url)}")
    collect = run_told(
        [*common, "collect", *what, *(() if args.rc is not None or any(
            o.startswith("--numberOfRuns") for o in args.collect_opt) else ("--numberOfRuns=1",)),
         f"--chromePath={args.browser}",
         "--settings.chromeFlags=--no-sandbox --disable-gpu --no-first-run",
         *args.collect_opt],
        timeout=args.timeout, cwd=args.work, env=quiet_env())
    (args.work / "collect.log").write_text(collect.stdout + collect.stderr, encoding="utf-8")
    lhci_dir = args.work / ".lighthouseci"
    found = scores(lhci_dir)
    if collect.returncode != 0 or not found:
        print((collect.stdout + collect.stderr).strip()[-2000:], file=sys.stderr)
        return 3
    # Its recommended preset, unless the site's lighthouserc or the task's options assert
    # otherwise.
    preset = () if args.rc is not None or any(
        o.startswith(("--preset", "--assertions", "--budgetsFile", "--assertMatrix"))
        for o in args.assert_opt) else (f"--preset={PRESET}",)
    _say("comparing the audits with its assertions")
    assert_run = subprocess.run(
        [*common, "assert", *preset, *args.assert_opt], cwd=args.work, env=quiet_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=args.timeout, check=False)
    try:
        failed = json.loads((lhci_dir / "assertion-results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failed = None
    if not isinstance(failed, list):
        print((assert_run.stdout + assert_run.stderr).strip()[-2000:], file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    # Lighthouse's own full reports of each page (its JSON and HTML), as lhci collect saved them.
    import shutil

    (args.out / "reports").mkdir(exist_ok=True)
    for p in sorted(lhci_dir.glob("lhr-*")):
        if p.suffix in (".json", ".html") and p.is_file():
            shutil.copyfile(p, args.out / "reports" / p.name)
    (args.out / "lighthouse.json").write_text(json.dumps(
        {"preset": PRESET, "pages": found, "failed_assertions": len(failed)}, indent=1),
        encoding="utf-8")
    (args.out / "findings.sarif.json").write_text(json.dumps(sarif(failed), indent=1),
                                                  encoding="utf-8")
    print(json.dumps({"pages": len(found), "failed_assertions": len(failed)}))
    return 0


# Returns: The environment `lhci upload` reads its build's context in (its build-context.js):
#   the git repository at ``repo`` (its commit, branch, message, author and ancestor, read by
#   its own git commands with nothing of this computer's git configuration), else, with
#   ``made_up`` (a site that is no repository, uploaded to its own server), a build of this
#   moment's own on branch main.
def build_context(repo: Path | None, made_up: bool) -> dict[str, str]:
    import os

    env = {**quiet_env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    for k in ("LHCI_TOKEN", "LHCI_BASIC_AUTH__PASSWORD"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if repo is not None and (repo / ".git").exists():
        env["GIT_DIR"] = str(repo / ".git")
    elif made_up:
        import hashlib
        from datetime import UTC, datetime

        now = datetime.now(UTC).replace(microsecond=0)
        env.update({
            "LHCI_BUILD_CONTEXT__CURRENT_HASH": hashlib.sha1(now.isoformat().encode()).hexdigest(),
            "LHCI_BUILD_CONTEXT__COMMIT_TIME": now.isoformat(),
            "LHCI_BUILD_CONTEXT__CURRENT_BRANCH": "main",
            "LHCI_BUILD_CONTEXT__COMMIT_MESSAGE": "Checked in Haskap",
            "LHCI_BUILD_CONTEXT__AUTHOR": "Haskap",
            "LHCI_BUILD_CONTEXT__AVATAR_URL": GRAVATAR_DEFAULT})
    return env


# Runs `lhci upload` with ``opts`` on what ``args``' check collected (its .lighthouseci), in
# the build context build_context gives; its output and the links it wrote (links.json, for
# temporary-public-storage) are kept in OUT/upload/.
# Returns: lhci upload's exit status.
def upload(args, opts: list[str], made_up: bool = False,
           github: dict[str, str] | None = None) -> int:
    dest = args.out / "upload"
    dest.mkdir(parents=True, exist_ok=True)
    if any(o in ("--target=filesystem",) for o in opts) or (
            "--target" in opts and opts[opts.index("--target") + 1:][:1] == ["filesystem"]):
        opts = [*opts, f"--outputDir={dest / 'reports'}"]
    env = build_context(args.repo, made_up)
    if github:
        # Its status checks' token, and where they go (on its command line, over any
        # lighthouserc's), given only on the person's yes.
        env.update({k: v for k, v in github.items() if not k.startswith("--")})
        opts = [*opts, *(f"{k}={v}" for k, v in github.items() if k.startswith("--"))]
    done = subprocess.run([args.node, args.lhci, "upload", *opts], cwd=args.work,
                          env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=args.timeout, check=False)
    (dest / "upload.log").write_text(done.stdout + done.stderr, encoding="utf-8")
    links = args.work / ".lighthouseci" / "links.json"
    if links.is_file():
        import shutil

        shutil.copyfile(links, dest / "links.json")
    if done.returncode != 0:
        print((done.stdout + done.stderr).strip()[-2000:], file=sys.stderr)
    return done.returncode


# Returns: The GitHub repository (owner/name) of ``repo``'s origin, as its build-context.js
#   getGitHubRepoSlug(apiHost) reads it (`git remote -v`): a github.com remote; else, with
#   ``api`` (its GitHub Enterprise Server's API address, --githubApiHost), a remote on that
#   address's host (and port) ending in .git, by upload.js's own pattern; and its commit
#   (`git rev-list --no-merges -n1 HEAD`); ("", "") when it has none.
def github_target(repo: Path | None, api: str = "") -> tuple[str, str]:
    import re

    if repo is None:
        return "", ""
    env = build_context(repo, False)

    def git(*a: str) -> str:
        got = subprocess.run(["git", *a], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=60, check=False)
        return got.stdout if got.returncode == 0 else ""

    line = next((x for x in git("remote", "-v").split("\n") if x.startswith("origin")), "")
    remote = re.match(r"^origin\s+(\S+)\s+", line)
    url = remote.group(1) if remote else ""
    slug = None
    if "github.com" in url:
        slug = re.search(r"github\.com.([^/]+/[^/]+?)(\.git|$)", url)
        slug = slug.group(1) if slug else None
    if slug is None and url and api and "github.com" not in api:
        # (Its RegExp is made of the host unescaped, as upload.js makes it.)
        at = re.search(r"://(.*?)(/|$)", api)
        found = re.search(f"{at.group(1)}(:|\\/)([^/]+\\/.+)\\.git", url) if at else None
        slug = found.group(2) if found else None
    return (slug or ""), git("rev-list", "--no-merges", "-n1", "HEAD").strip()


# Returns: The status checks its upload would post, one a page as upload.js's
#   runGithubStatusCheck makes them ({"context", "state", "description"}): from its failed
#   assertions (failure with any error-level one), else each page's category scores.
def github_statuses(lhci_dir: Path) -> list[dict]:
    from urllib.parse import urlsplit

    def label(url: str) -> str:
        import re

        u = urlsplit(url)
        return re.sub(r":[0-9]{3,5}/", ":PORT/", (u.path + (f"#{u.fragment}" if u.fragment
                                                          else "")) or url)

    try:
        results = json.loads((lhci_dir / "assertion-results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        results = []
    out = []
    if isinstance(results, list) and results:
        urls = sorted({str(r.get("url") or "") for r in results if isinstance(r, dict)}, key=len)
        for url in urls:
            group = [r for r in results if isinstance(r, dict) and str(r.get("url")) == url]
            errors = [r for r in group if r.get("level") == "error" and not r.get("passed")]
            warns = [r for r in group if r.get("level") == "warn" and not r.get("passed")]
            out.append({"context": f"lhci/url{label(url)}",
                        "state": "failure" if errors else "success",
                        "description": (f"Failed {len(errors)} assertion(s)" if errors else
                                        "Passed" + (f" with {len(warns)} warning(s)"
                                                    if warns else ""))})
        return out
    seen = set()
    for p in sorted(lhci_dir.glob("lhr-*.json")):
        try:
            lhr = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        url = str(lhr.get("finalDisplayedUrl") or lhr.get("finalUrl") or "")
        if url in seen:
            continue
        seen.add(url)
        cats = ", ".join(f"{c.get('title')}: {round((c.get('score') or 0) * 100)}"
                         for c in (lhr.get("categories") or {}).values())
        out.append({"context": f"lhci/url{label(url)}", "state": "success",
                    "description": cats})
    return out


# Returns: The person's answer to ``question`` through Haskap's ask socket (HASKAP_ASK_SOCKET:
#   {"answered", "choice", ...}, as adapters/_shared/injail/haskap_ask_mcp.py asks), or
#   {"answered": False, "why"} when the run has no way to ask.
def ask_person(question: str, choices: list[str]) -> dict:
    import os
    import socket

    path = os.environ.get("HASKAP_ASK_SOCKET", "")
    if not path:
        return {"answered": False, "why": "this run has no way to ask the person"}
    doc = {"op": "ask", "question": question[:MAX_QUESTION], "choices": choices,
           "other": False}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(path)
            s.sendall(json.dumps(doc).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return {"answered": False, "why": f"Haskap could not be asked ({exc})"}
    return got if isinstance(got, dict) else {"answered": False, "why": "no answer"}


# Returns: What `lhci upload` is given for its GitHub status checks ({variable: token,
#   "--githubApiHost" or "--githubAppUrl": where}), once the person said yes to the statuses
#   it would post on ``args.repo``'s GitHub commit; {} otherwise. What was asked and decided
#   is written to OUT/upload/github-status.json.
def confirm_github(args) -> dict[str, str]:
    import os

    by = args.github_status
    token = os.environ.get("HASKAP_LHCI_GITHUB_APP_TOKEN" if by == "app"
                           else "HASKAP_LHCI_GITHUB_TOKEN", "")
    slug, commit = github_target(args.repo, args.github_api if by == "enterprise" else "")
    statuses = github_statuses(args.work / ".lighthouseci")
    record = {"by": by, "repository": slug, "commit": commit, "statuses": statuses}
    given: dict[str, str] = {}
    if not token:
        record["decision"] = "no token"
    elif not slug or "/" not in slug or not commit:
        record["decision"] = "no GitHub repository"
    elif not statuses:
        record["decision"] = "nothing to post"
    else:
        who = ("your GitHub account" if by == "account" else
               f"your GitHub Enterprise Server account ({args.github_host})"
               if by == "enterprise" else
               "the Lighthouse CI GitHub App (through its own service, "
               + args.github_app_url.split("/")[2] + ")")
        lines = "\n".join(f"- {s['context']}: {s['state']} ({s['description']})"
                          for s in statuses)
        got = ask_person(
            f"Post Lighthouse CI's results as GitHub status checks on {slug}, commit "
            f"{commit[:12]}, as {who}?\n\n{lines}",
            ["Post them", "Don't post"])
        choice = got.get("choice") if got.get("answered") else None
        record["decision"] = ("posted" if choice == 0 else
                              "declined" if got.get("answered") else "unanswered")
        if choice == 0:
            if by == "account":
                given = {"LHCI_GITHUB_TOKEN": token, "--githubApiHost": args.github_api}
            elif by == "enterprise":
                # Its server's API, where upload.js posts each status
                # (<api>/repos/<slug>/statuses/<commit>).
                given = {"LHCI_GITHUB_TOKEN": token, "--githubApiHost": args.github_api}
            else:
                given = {"LHCI_GITHUB_APP_TOKEN": token, "--githubAppUrl": args.github_app_url}
    dest = args.out / "upload"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "github-status.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    return given


# Returns: Whether something answers on loopback ``port`` within ``seconds``.
def _listening(port: int, seconds: float) -> bool:
    import socket
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.3)
    return False


# Returns: The build token of its server's project (created the first time, as `lhci wizard`
#   creates one: POST /v1/projects), kept in the file ``path`` (0600) with its admin token.
def project_token(port: int, path: Path, name: str) -> str:
    import os
    import urllib.request

    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))["token"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/projects", method="POST",
        data=json.dumps({"name": name, "externalUrl": "", "baseBranch": "main",
                         "slug": ""}).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        project = json.loads(r.read())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"id": project.get("id"), "name": project.get("name"),
                   "token": project["token"], "adminToken": project.get("adminToken")}, fh)
    return project["token"]


# Serves its own server (`lhci server`, its SQLite database ``args.db``) on ``args.port``
# until it is stopped; with pages to check (``args.check``), first checks them and uploads
# the build to it (its project made the first time, as `lhci wizard` makes one).
# Returns: its server's exit status, or the check's or upload's when either failed.
def serve(args) -> int:
    server = subprocess.Popen(
        [args.node, args.lhci, "server", f"--port={args.port}", "--storage.storageMethod=sql",
         "--storage.sqlDialect=sqlite", f"--storage.sqlDatabasePath={args.db}",
         *args.server_opt], cwd=args.db.parent, env=quiet_env(), stdin=subprocess.DEVNULL)
    if not _listening(args.port, 120):
        server.terminate()
        return server.wait() or 1
    _say("its server is open")
    if args.check:
        code = check(args)
        if code == 0:
            _say("uploading the build to its server")
            token = project_token(args.port, args.project, args.name)
            code = upload(args, ["--target=lhci", f"--serverBaseUrl=http://127.0.0.1:{args.port}",
                                 f"--token={token}"], made_up=True)
        if code != 0:
            server.terminate()
            server.wait()
            return code
        print("Uploaded the build to its server.", flush=True)
    return server.wait()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--lhci", required=True)
    ap.add_argument("--browser", required=True)
    ap.add_argument("--site", required=True, type=Path)
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--timeout", type=int, default=1500)
    # Public pages to check instead of the site folder (its collect --url, each repeated).
    ap.add_argument("--url", action="append", default=[])
    # Its own options for collect, assert, upload and server (the task's), each one argument.
    ap.add_argument("--collect-opt", action="append", default=[])
    ap.add_argument("--assert-opt", action="append", default=[])
    ap.add_argument("--upload-opt", action="append", default=[])
    ap.add_argument("--server-opt", action="append", default=[])
    # The site's own lighthouserc (copied into the working folder, where lhci reads it).
    ap.add_argument("--rc", type=Path, default=None)
    # The git repository an upload's build is read from (the site's or the working copy's).
    ap.add_argument("--repo", type=Path, default=None)
    # Its server: its port, database, project file and name, and whether it first checks.
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--project", type=Path)
    ap.add_argument("--name", default="My site")
    # Its GitHub status checks: whose token posts them (account or app), and where they go.
    ap.add_argument("--github-status", choices=("account", "app", "enterprise"), default="")
    # The person's GitHub Enterprise Server's host (github-status: enterprise).
    ap.add_argument("--github-host", default="")
    ap.add_argument("--github-api", default="https://api.github.com")
    ap.add_argument("--github-app-url", default="")
    args = ap.parse_args(argv)
    if args.serve:
        return serve(args)
    code = check(args)
    if code == 0 and args.upload_opt:
        github = confirm_github(args) if args.github_status else {}
        if upload(args, args.upload_opt, github=github) != 0:
            return 5
    return code


if __name__ == "__main__":
    sys.exit(main())
