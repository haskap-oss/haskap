# adapters/lychee_adapter/runner.py
# Purpose: How Haskap starts lychee as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: offline (only links to the working copy's own files are checked; nothing is
#   fetched), or for its check-web entry point its web links too, through the run's
#   public-web way out (its proxy variables; at most 8 at a time); links to headings
#   checked too, no cache, its JSON summary written to the outputs folder. In a person's own
#   run it starts in the working copy, so its lychee.toml and .lycheeignore are read as lychee
#   reads them; the task's "url:" lines name sites or pages it checks instead (check-web: a
#   site, a sitemap, a page), and "lychee:" lines give its other options (--base-url,
#   --root-dir, --exclude, --include, --accept, --remap, --header, --fallback-extensions,
#   --index-files, --max-redirects, --timeout, --user-agent, --suggest...); with the person's
#   GitHub account connected, its token is lychee's (GITHUB_TOKEN), so github.com links are
#   checked on it. The task's "formats:" line adds its other reports beside the JSON summary,
#   in reports/: markdown (what lychee-action posts), junit, detailed and compact (its
#   --format; one format a run, so it runs once for each: adapters/_shared/injail/each_format.py).
#   A "target" input (check-web) names the person's own app or intranet page
#   (http://127.0.0.1:3000/), the one private or loopback origin its jail may reach besides the
#   public web (network.target: app), checked first and confirmed by the person at approval. Its mail checks (check-web: lychee: --include-mail, or include_mail in its
#   lychee.toml) ask each address's mail server as lychee does (its mailify-lib: the domain's
#   MX look-up, then EHLO, MAIL FROM and RCPT TO on port 25, no message sent), through the way
#   out (manifest network.mail: the MX look-up by its resolver, port 25 to the mail servers it
#   named only, or a domain literal's own public address, user@[address], each recorded); refused while the way out cannot carry them. Acting as a
#   check (RunContext.as_check) it starts in its scratch, so a lychee.toml or .lycheeignore
#   the repository holds (which can exclude links) is not read. Its broken links are also
#   written as SARIF 2.1.0 (each an error, by the file it is in), so it can act as a check
#   (harness.checks.findings).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format
from harness.entries.contract import Outcome

REPORT = "links.json"
# Its other reports a formats: line may ask for (its --format), in the outputs' reports/
# folder: {name: the file's extension}; json is the findings' own summary (REPORT).
REPORTS = "reports"
FORMATS = {"markdown": "md", "junit": "junit.xml", "detailed": "detailed.txt",
           "compact": "compact.txt"}
# lychee's own exit codes: 0 every link works, 2 some are broken (the check ran either way);
# 1 an unexpected error, 3 its configuration could not be read.
RAN = frozenset({0, 2})
FINDS = "lychee finds the links to check"
FAILED = {1: "an unexpected error", 3: "its configuration could not be read"}
# Its options the task may not give: the run's report; and, acting as a check, what would read
# a configuration or leave links out.
REFUSED = ("--output", "-o", "--format", "-f", "--mode", "--cache", "--github-token")
CHECK_REFUSED = ("--config", "-c", "--exclude", "--exclude-path", "--exclude-all-private",
                 "--exclude-private", "--exclude-link-local", "--exclude-loopback",
                 "--include", "--accept", "--remap", "--offline", "--scheme", "-s")


class _Runner:

    def prepare(self, ctx):
        import re
        from pathlib import Path

        # Its web links too (check-web), through the run's public-web way out (the broker
        # sets its proxy variables); else offline.
        web = ctx.entry_point.id == "check-web"
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "lychee", REFUSED + (() if own else CHECK_REFUSED))
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        urls = re.findall(r"^\s*url:\s*(https?://\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
        if urls and not web:
            raise ValueError("a url: line names a page on the web: its check-web entry point "
                             "checks it")
        if web and any(o.lower() in ("--include-mail", "--include-mail=true")
                       for o in options) and not mail_ready(ctx.entry.manifest):
            raise ValueError("lychee's mail checks (--include-mail) need its way out to carry "
                             "them (MX look-ups and port 25 to those mail servers: manifest "
                             "network.mail), which this Haskap does not have yet")
        # The person's own app or intranet page, confirmed by them (network.target: app), is
        # checked first: lychee reaches that one private or loopback origin through the gate.
        target = target_app(ctx) if web else None
        asked = asked_formats(ctx, FORMATS, name="lychee")
        targets = ([target] if target else []) + (urls or scanner.targets(
            ctx, str(ctx.workspace)))
        common = [scanner.program(ctx), *(() if web else ("--offline",)), "--include-fragments",
                  "--no-progress", "--cache=false", "--max-concurrency", "8", *options]
        env = scanner.env(ctx)
        if web:
            from harness.entries import accounts

            token = accounts.env_for(ctx.entry.manifest).get("GH_TOKEN", "")
            if token:
                env["GITHUB_TOKEN"] = token
        chdir = ctx.workspace if own else ctx.scratch
        # What its jail says of its steps, for its graph (adapters/_shared/said.py): lychee
        # itself says nothing of them, and -v would change its report.
        checked = [*(() if urls else ("lychee checked the links to files",)),
                   *(("lychee checked the web links",) if web else ()),
                   "lychee wrote its findings"]
        if not asked:
            argv = [*common, "--format", "json", "--output", str(ctx.outputs_dir / REPORT),
                    *targets]
            return said.plan(scanner.plan(ctx, argv, env, chdir=chdir), [FINDS], checked, RAN)
        # Its other reports, as the task's formats: line asks, in reports/: each its own run,
        # its JSON summary first (the findings), through the shim that runs it once per format.
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        command = [*common, "--format", "{format}", "--output", "{report}", *targets]
        runs = [("json", str(ctx.outputs_dir / REPORT), []),
                *((n, str(folder / f"lychee.{FORMATS[n]}"), []) for n in asked)]
        argv = each_format(command, runs, RAN)
        return said.plan(scanner.plan(ctx, argv, env, chdir=chdir, ro=(SHIM,)), [FINDS],
                         checked, RAN)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode not in RAN:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"lychee exited with status {returncode}"
                           + (f": {why}" if why else "."))
        # Its findings as SARIF are written below, from its summary.
        problems = tuple(p for p in problems if p != "findings: not produced")
        report = [o for o in outputs if o.path.name == REPORT]
        try:
            data = json.loads(report[0].path.read_text(encoding="utf-8")) if report else None
        except (OSError, ValueError):
            data = None
        if problems or not isinstance(data, dict) or not isinstance(data.get("errors"), int):
            return Outcome(status="failed", outputs=outputs,
                           problems=problems or (f"{REPORT}: not lychee's JSON summary",),
                           detail="lychee ran but its report is not usable.")
        broken, total = data["errors"], data.get("total", 0)
        (ctx.outputs_dir / scanner.FINDINGS).write_text(
            json.dumps(sarif(data, ctx.workspace), indent=1), encoding="utf-8")
        outputs, problems = collect_outputs.collect(ctx)
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="lychee ran but its findings could not be written.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"lychee checked {total} links: {broken} broken.")


# Returns: The person's own app or intranet page the run's "target" input names (its first
#   non-empty line, an http(s) address: the one private or loopback origin its jail may reach
#   besides the public web, network.target: app), or None without one.
# Errors: ValueError for a target that is not a web address.
def target_app(ctx) -> str | None:
    import re
    from pathlib import Path

    given = (getattr(ctx, "inputs", None) or {}).get("target")
    if given is None:
        return None
    url = next((ln.strip() for ln in Path(given).read_text(encoding="utf-8").splitlines()
                if ln.strip()), "")
    if not re.fullmatch(r"https?://[^/\s?#]+(?:[/?#]\S*)?", url):
        raise ValueError(f"its target is your app's address (http://127.0.0.1:3000/), "
                         f"not {url[:80]!r}")
    return url


# Returns: Whether manifest ``m``'s way out carries lychee's mail checks (network.mail: its MX
#   look-ups, and port 25 to the mail servers they name).
def mail_ready(m) -> bool:
    return bool(getattr(getattr(m, "network", None), "mail", False))


# Returns: lychee's JSON summary ``data`` as a SARIF 2.1.0 log: each broken link of its
#   error_map a result of level error, located in the file it is in (relative to
#   ``workspace`` when inside it) at its line when lychee gives one.
def sarif(data: dict, workspace) -> dict:
    import contextlib
    import re
    from pathlib import Path

    base = Path(workspace).resolve()

    # A path in the working copy, by its path in it (with /); any other as it is.
    def inside(text: str) -> str:
        if Path(text).is_absolute():
            with contextlib.suppress(ValueError):
                return Path(text).relative_to(base).as_posix()
        return text

    results = []
    for where, links in sorted((data.get("error_map") or {}).items()):
        uri = inside(str(where))
        for link in links if isinstance(links, list) else ():
            if not isinstance(link, dict):
                continue
            status = link.get("status")
            why = (status.get("text") or status.get("details") if isinstance(status, dict)
                   else status) or "broken"
            loc = {"artifactLocation": {"uri": uri}}
            span = link.get("span")
            if isinstance(span, dict) and isinstance(span.get("line"), int):
                loc["region"] = {"startLine": span["line"]}
            # A link into the working copy, by its path in it (not the run's own folder).
            # (A Windows file URL is file:///C:/..., its path after the third slash.)
            url = inside(re.sub(r"^/(?=[A-Za-z]:)", "", str(link.get("url") or "")
                                .removeprefix("file://")))
            results.append({"ruleId": "broken-link", "level": "error",
                            "message": {"text": f"{url}: {why}"},
                            "locations": [{"physicalLocation": loc}]})
    return {"version": scanner.SARIF_VERSION,
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "lychee", "rules": [
                {"id": "broken-link", "shortDescription": {"text": "A link that is broken"},
                 "defaultConfiguration": {"level": "error"}}]}},
                      "results": results}]}


RUNNER = _Runner()
