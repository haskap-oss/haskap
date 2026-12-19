# adapters/lighthouse_ci_adapter/runner.py
# Purpose: How Haskap starts Lighthouse CI as a catalog entry (its pinned npm release with
#   Lighthouse 13.6.0, unmodified, on the pinned Node, in the pinned Chrome Headless Shell)
#   and reads how it ended. The site is the ``site`` folder, else the working copy; the
#   adapter's program (shim/haskap_lhci.py, on the system's python3) runs `lhci collect` and
#   `lhci assert` (its documented commands; its own static server on the jail's loopback, its
#   recommended preset, never `lhci upload`) in a working folder of its own in the scratch,
#   and writes the scores and the failed assertions as SARIF, and Lighthouse's full report of
#   each page (its HTML and JSON). In a person's own run the site's own lighthouserc (.json,
#   .yml, .js) is read as lhci reads it, and the task's "lhci-collect:" and "lhci-assert:"
#   lines give their options (--numberOfRuns=3, --settings.preset=desktop,
#   --settings.onlyCategories=performance, --preset=lighthouse:no-pwa, --budgetsFile...).
#   Acting as a check (RunContext.as_check) neither is read: its recommended preset decides.
#   A task's "lhci-upload:" lines upload the results as `lhci upload` does: to the person's own
#   LHCI server (its address and project token from their LHCI server account), to
#   temporary-public-storage (Google's public report links), or to the filesystem (the
#   outputs folder); the build is read from the site's git repository (else the working
#   copy's); the person's LHCI server is reached at its address's own port (network
#   .account_ports), one on this computer's loopback forwarded into the jail. A "target" input
#   (the person's own app, http://127.0.0.1:3000/: network.target: app) is checked as its
#   first page, its jail reaching exactly that address, on any port, a private or this
#   computer's address too. A task's "github-status:" line has its upload post each page's
#   result as a GitHub status check on the build's commit, as `lhci upload` posts them:
#   "github-status: account" on the person's GitHub account (its token as LHCI_GITHUB_TOKEN,
#   to api.github.com), "github-status: app" on their Lighthouse CI GitHub App token
#   (LHCI_GITHUB_APP_TOKEN, to the app's own service), "github-status: enterprise" on their
#   GitHub Enterprise Server account (its token as LHCI_GITHUB_TOKEN, to its server's API,
#   https://<host>/api/v3, as --githubApiHost; its host reached by network.account_ports, a
#   name on their private network too); the shim first asks the person, with
#   what it would post, and gives the token to `lhci upload` only on their yes. Its server
#   entry point runs `lhci server` (its SQLite database in its home) for the person to open
#   through Haskap's preview, first checking the site, pages or app it is given and uploading
#   the build to it.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import sys
from pathlib import Path

from adapters._shared import scanner
from adapters._shared.jail_path import jail_path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_lhci.py"
PYTHON = "/usr/bin/python3"
NODE = "node/node.exe" if sys.platform == "win32" else "node/bin/node"
BROWSER = ("browser/chrome-headless-shell.exe" if sys.platform == "win32"
           else "browser/chrome-headless-shell")
LHCI = "node_modules/@lhci/cli/src/cli.js"
# The most pages it checks (Lighthouse runs once per page).
MAX_PAGES = 10
NONE, NOTHING, UPLOAD_FAILED = 3, 4, 5
# Its options the task may not give: what Haskap sets for the run (its browser, the site, its
# upload); and its rc file names, as lhci finds them.
REFUSED = ("--chromePath", "--staticDistDir", "--url", "--upload.target", "--config")
# Its upload's options the task may not give: the person's server token and password (their
# LHCI server account's), where its filesystem target writes (the outputs folder), and its
# GitHub status checks (a code host's, posted with a GitHub token).
UPLOAD_REFUSED = ("--token", "--basicAuth.password", "--outputDir", "--githubToken",
                  "--githubAppToken", "--githubApiHost", "--githubAppUrl", "--config")
# Its server's options the task may not give: its port and its storage (its SQLite database
# in its home).
SERVER_REFUSED = ("--port", "-p", "--host", "--storage.storageMethod", "--storage.sqlDialect",
                  "--storage.sqlDatabasePath", "--storage.sqlConnectionUrl", "--config")
# Its server's port (`lhci server`'s own default), served through Haskap's preview.
SERVER_PORT = 9001
# The variables `lhci upload` reads the person's LHCI server account from (its LHCI_ options:
# serverBaseUrl, token, basicAuth.username and basicAuth.password).
SERVER_ACCOUNT = ("LHCI_SERVER_BASE_URL", "LHCI_TOKEN", "LHCI_BASIC_AUTH__USERNAME",
                  "LHCI_BASIC_AUTH__PASSWORD")
# Where its status checks go (upload.js: DEFAULT_GITHUB_API_HOST, GITHUB_APP_STATUS_CHECK_URL),
# given on its command line whenever Haskap gives it a token, so no lighthouserc sends the
# token elsewhere.
GITHUB_API = "https://api.github.com"
GITHUB_APP_URL = ("https://us-central1-lighthouse-infrastructure.cloudfunctions.net/"
                  "githubAppPostStatusCheck")
# The "github-status:" line's words: whose token posts them.
GITHUB_BY = {"account": "account", "on": "account", "yes": "account", "app": "app",
             "enterprise": "enterprise", "ghe": "enterprise"}
RC_FILES = ("lighthouserc.json", ".lighthouserc.json", "lighthouserc.yml", ".lighthouserc.yml",
            "lighthouserc.yaml", ".lighthouserc.yaml", "lighthouserc.js", ".lighthouserc.js",
            "lighthouserc.cjs")


# Returns: The git repository the site's builds are read from: the site folder's own, else
#   the working copy's; None when neither is one.
def build_repo(ctx, site: Path) -> Path | None:
    return next((p for p in (site, ctx.workspace) if (p / ".git").exists()), None)


# Returns: The person's own app the run's "target" input names (its whole text, an http(s)
#   address: the one address its jail may reach besides the public web, network.target: app),
#   or None without one.
# Errors: ValueError for a target that is not a web address.
def target_page(ctx) -> str | None:
    import re

    given = (getattr(ctx, "inputs", None) or {}).get("target")
    if given is None:
        return None
    url = Path(given).read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"https?://[^/\s?#]+(?:[/?#]\S*)?", url):
        raise ValueError(f"its target is your app's address (http://127.0.0.1:3000/), "
                         f"not {url[:80]!r}")
    return url


# Returns: The pages it checks instead of a site folder: the target app's address first, then
#   the task's url: lines (at most MAX_PAGES).
def pages(ctx) -> list[str]:
    from adapters.axe_core_adapter.runner import web_pages

    target = target_page(ctx)
    return ([target] if target else []) + [u for u in web_pages(ctx) if u != target]


# Returns: (its shim's arguments, the environment) for the task's "github-status:" line: whose
#   token posts its status checks ("account": the person's GitHub account, its token kept as
#   HASKAP_LHCI_GITHUB_TOKEN; "app": their Lighthouse CI GitHub App token, as
#   HASKAP_LHCI_GITHUB_APP_TOKEN; "enterprise": their GitHub Enterprise Server account's token,
#   as HASKAP_LHCI_GITHUB_TOKEN, its server's API and host given to the shim), where they go,
#   and the git repository whose commit they are on; ([], {}) without the line.
# Errors: ValueError for a line it cannot read, an upload target that posts none, no git
#   repository, or the account not connected.
def github_status(ctx, uploading: list[str], repo: Path | None) -> tuple[list[str], dict]:
    import re

    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*github-status:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if m is None:
        return [], {}
    by = GITHUB_BY.get(m.group(1).lower())
    if by is None:
        raise ValueError("a github-status: line says whose token posts the status checks: "
                         "account (your GitHub account), app (your Lighthouse CI GitHub "
                         "App token) or enterprise (your GitHub Enterprise Server account), "
                         f"not {m.group(1)!r}")
    target = next((o.split("=", 1)[1] if "=" in o else nxt for o, nxt in
                   zip(uploading, [*uploading[1:], ""]) if o.split("=", 1)[0] == "--target"),
                  "lhci")
    if not uploading or target == "filesystem":
        raise ValueError("its GitHub status checks are posted by its upload to your LHCI "
                         "server or temporary-public-storage: add an lhci-upload: "
                         "--target=lhci or --target=temporary-public-storage line")
    if repo is None:
        raise ValueError("its GitHub status checks are posted on your site's commit: the site "
                         "(or the working copy) must be a git repository whose origin is on "
                         + ("your GitHub Enterprise Server" if by == "enterprise"
                            else "github.com"))
    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    if by == "enterprise":
        host, api = github_enterprise_api(saved)
        return ["--github-status", "enterprise", "--github-api", api,
                "--github-host", host], {"HASKAP_LHCI_GITHUB_TOKEN": saved["GH_ENTERPRISE_TOKEN"]}
    if by == "account":
        if not saved.get("GH_TOKEN"):
            raise ValueError("its GitHub status checks need your GitHub account (a token "
                             "that may write commit statuses): connect it on Lighthouse "
                             "CI's page")
        env = {"HASKAP_LHCI_GITHUB_TOKEN": saved["GH_TOKEN"]}
    else:
        if not saved.get("LHCI_GITHUB_APP_TOKEN"):
            raise ValueError("its GitHub App status checks need the token the Lighthouse CI "
                             "GitHub App gave you: connect it on Lighthouse CI's page")
        env = {"HASKAP_LHCI_GITHUB_APP_TOKEN": saved["LHCI_GITHUB_APP_TOKEN"]}
    return ["--github-status", by, "--github-api", GITHUB_API,
            "--github-app-url", GITHUB_APP_URL], env


# GitHub Enterprise Cloud with data residency's hosts (<subdomain>.ghe.com: its API at
# https://api.<host>, not under /api/v3).
GHE_CLOUD = ".ghe.com"


# Returns: (the server's host, as its repositories' remotes name it; its REST API's address,
#   as `lhci upload --githubApiHost` takes it: https://<host>[:port]/api/v3, the address
#   upload.js's own option description means "when using on a GitHub Enterprise server", or
#   https://api.<host> for a .ghe.com one) of the person's GitHub Enterprise Server account
#   (GH_HOST, its GH_PORT). The host is reached on that port through the run's way out
#   (network.account_ports GH_HOST), a name on their private network too.
# Errors: ValueError when the account is not connected or its host is not a plain host name.
def github_enterprise_api(saved: dict[str, str]) -> tuple[str, str]:
    import re

    host = re.sub(r"^https?://", "", (saved.get("GH_HOST") or "").strip().lower())
    host = host.split("/", 1)[0].rstrip(".")
    if not host or not saved.get("GH_ENTERPRISE_TOKEN"):
        raise ValueError("its GitHub Enterprise status checks need your GitHub Enterprise "
                         "Server account (its host and a token that may write commit "
                         "statuses): connect it on Lighthouse CI's page")
    host, _, port = host.partition(":")
    port = port or (saved.get("GH_PORT") or "").strip()
    if host == "github.com" or not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
                                                r"(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", host) \
            or (port and not (port.isdigit() and 0 < int(port) < 65536)):
        raise ValueError("your GitHub Enterprise account's host is your server's name "
                         f"(github.example.com), not {host[:80]!r}")
    at = host if not port or port == "443" else f"{host}:{port}"
    if host.endswith(GHE_CLOUD):
        return host, f"https://api.{at}"
    return host, f"https://{at}/api/v3"


# Returns: What became of its GitHub status checks (OUT/upload/github-status.json, written by
#   the shim), as a sentence; "" when none were asked for.
def github_said(out: Path) -> str:
    import json

    try:
        got = json.loads((out / "upload" / "github-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    n, where = len(got.get("statuses") or []), got.get("repository") or "GitHub"
    return {"posted": f"Its {n} GitHub status check{'s' if n != 1 else ''} went to {where} "
                      "(upload/upload.log has GitHub's answer).",
            "declined": "You chose not to post its GitHub status checks.",
            "unanswered": "Its GitHub status checks were not posted: no answer came.",
            "no GitHub repository": "Its GitHub status checks were not posted: the build's "
                                    "repository has no GitHub origin (on github.com, or a "
                                    "remote on your GitHub Enterprise Server ending in .git) "
                                    "or commit.",
            "nothing to post": "It had no GitHub status check to post.",
            }.get(str(got.get("decision")), "Its GitHub status checks were not posted.")


class _Runner:

    # Returns: The launch of its server (`lhci server`) on SERVER_PORT, its SQLite database
    #   and project kept in its home, until the run is stopped; given a site folder or url:
    #   lines, it first checks those pages and uploads the build to it.
    def _server(self, ctx):
        from harness.entries import homes

        home = homes.home(ctx.entry.id)
        home.mkdir(parents=True, exist_ok=True)
        given = ctx.inputs.get("site")
        site = Path(given) if given is not None else ctx.workspace
        urls = pages(ctx)
        argv = [PYTHON, "-I", str(SHIM), "--serve", "--node", str(ctx.install_dir / NODE),
                "--lhci", str(ctx.install_dir / LHCI),
                "--browser", str(ctx.install_dir / BROWSER), "--site", str(site),
                "--pages", str(MAX_PAGES), "--work", str(ctx.scratch / "lhci"),
                "--out", str(ctx.outputs_dir), "--port", str(SERVER_PORT),
                "--db", str(home / "lhci.db"), "--project", str(home / "project.json"),
                "--name", site.name or "My site",
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)),
                *(a for u in urls[:MAX_PAGES] for a in ("--url", u)),
                *(("--check",) if urls or given is not None else ()),
                *(f"--server-opt={o}" for o in scanner.task_options(ctx, "lhci-server",
                                                                       SERVER_REFUSED))]
        for name, flag in (("lhci-collect", "--collect-opt"), ("lhci-assert", "--assert-opt")):
            argv += [f"{flag}={o}" for o in scanner.task_options(ctx, name, REFUSED)]
        repo = build_repo(ctx, site)
        if repo is not None:
            argv += ["--repo", str(repo)]
        env = scanner.env(ctx, CHROME_PATH=str(ctx.install_dir / BROWSER),
                          PATH=jail_path((ctx.install_dir / NODE).parent, git=True),
                          LHCI_NO_LIGHTHOUSERC="1")
        ro = [SHIM.parent, *((site,) if site != ctx.workspace else ())]
        import dataclasses

        plan = scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch)
        return dataclasses.replace(plan, rw=(*plan.rw, home))

    # Returns: The launch of the program over the site, everything pinned read from the
    #   installation.
    # Errors: ValueError when there is no page, or something pinned is missing.
    def prepare(self, ctx):
        for rel, what in ((NODE, "Node"), (BROWSER, "Chrome Headless Shell"),
                          (LHCI, "Lighthouse CI")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "server":
            return self._server(ctx)
        given = ctx.inputs.get("site")
        site = Path(given) if given is not None else ctx.workspace
        if not site.is_dir():
            raise ValueError(f"its site must be a folder: {site}")
        # The person's own app (its target input), and the public pages the task names
        # ("url: https://…", one a line), read through the entry's public-web way out; else
        # the pages of its site folder.
        urls = pages(ctx)
        if not urls and not any(p.suffix.lower() == ".html" for p in site.rglob("*")
                                if p.is_file()):
            raise ValueError(f"there is no page to check: no HTML file in {site}")
        argv = [PYTHON, "-I", str(SHIM), "--node", str(ctx.install_dir / NODE),
                "--lhci", str(ctx.install_dir / LHCI),
                "--browser", str(ctx.install_dir / BROWSER), "--site", str(site),
                "--pages", str(MAX_PAGES), "--work", str(ctx.scratch / "lhci"),
                "--out", str(ctx.outputs_dir),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)),
                *(a for u in urls[:MAX_PAGES] for a in ("--url", u))]
        if scanner.honours_project(ctx):
            for name, flag in (("lhci-collect", "--collect-opt"), ("lhci-assert", "--assert-opt")):
                for o in scanner.task_options(ctx, name, REFUSED):
                    argv += [f"{flag}={o}"]
            rc = next((site / n for n in RC_FILES if (site / n).is_file()), None)
            if rc is not None:
                argv += ["--rc", str(rc)]
        # Its upload, when the task asks for one ("lhci-upload: --target=lhci", or
        # --target=temporary-public-storage or filesystem): never while acting as a check.
        uploading = scanner.task_options(ctx, "lhci-upload", UPLOAD_REFUSED) \
            if scanner.honours_project(ctx) else []
        account: dict[str, str] = {}
        repo = build_repo(ctx, site)
        # Its GitHub status checks, when the task's github-status: line asks (never while
        # acting as a check: it uploads nothing then).
        posting, secret = github_status(ctx, uploading, repo) \
            if scanner.honours_project(ctx) else ([], {})
        argv += posting
        account.update(secret)
        if uploading:
            argv += [f"--upload-opt={o}" for o in uploading]
            if repo is not None:
                argv += ["--repo", str(repo)]
            if not any(o in ("--target=temporary-public-storage", "--target=filesystem")
                       for o in uploading):
                from harness.entries import accounts

                saved = accounts.env_for(ctx.entry.manifest)
                account.update({k: saved[k] for k in SERVER_ACCOUNT if saved.get(k)})
                if "LHCI_TOKEN" not in account:
                    raise ValueError("its upload to your LHCI server needs your server's "
                                     "project token: connect your LHCI server on Lighthouse "
                                     "CI's page")
        # Lighthouse CI starts Lighthouse as `node` from PATH: the pinned one, first.
        env = scanner.env(ctx, CHROME_PATH=str(ctx.install_dir / BROWSER),
                          PATH=jail_path((ctx.install_dir / NODE).parent, git=True),
                          **account)
        ro = [SHIM.parent, *((site,) if site != ctx.workspace else ())]
        return scanner.plan(ctx, argv, env, ro=ro, chdir=ctx.scratch)

    # Returns: Completed when it collected and asserted and its findings are SARIF; failed
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "server":
            from harness.entries.contract import Outcome

            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="Lighthouse CI's server was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Lighthouse CI's server ended with status {returncode}.")
        if returncode == UPLOAD_FAILED:
            from harness.entries.contract import Outcome

            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="Lighthouse CI checked the pages, but its upload failed "
                                  "(upload/upload.log says why).")
        outcome = scanner.interpret(ctx, returncode, outputs, problems, name="Lighthouse CI",
                                    noun="failed assertions",
                                    failed_why={NONE: "Lighthouse could not check any page",
                                                NOTHING: "there was no page to check"})
        said = github_said(ctx.outputs_dir)
        if said:
            import dataclasses

            outcome = dataclasses.replace(outcome, detail=f"{outcome.detail} {said}")
        return outcome


RUNNER = _Runner()
