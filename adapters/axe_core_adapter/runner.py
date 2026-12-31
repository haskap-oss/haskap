# adapters/axe_core_adapter/runner.py
# Purpose: How Haskap starts axe-core as a catalog entry (its pinned npm release, unmodified,
#   with puppeteer-core's pinned release driving the pinned Chrome Headless Shell, on the
#   pinned Node) and reads how it ended. The pages are the HTML files of the ``pages`` folder,
#   else of the working copy (hidden folders and node_modules left out, at most MAX_PAGES),
#   opened as files with every request off this computer refused; the adapter's program
#   (shim/haskap_axe.mjs) injects axe-core's own axe.min.js into each and runs axe.run(), as
#   axe-core's documentation shows, and writes its results and its violations as SARIF.
#   The project's own rules and checks (the task's "configure:" lines, each a file of the
#   pages folder or the working copy) go to axe.configure() in each page before axe.run(), as
#   its API documents: a .json file is axe.configure's object (rules, checks, standards,
#   branding, disableOtherRules, noHtml, a reporter's name, locale), a .js file a script the
#   page runs after axe-core (one that calls axe.configure itself, with check functions of its
#   own). Acting as a check (RunContext.as_check), none is read: the checked project cannot
#   turn its rules off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters._shared import scanner
from adapters._shared.injail import plain_file
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_axe.mjs"
# Where the pinned browser and axe-core's own script are in the installation.
BROWSER = ("browser/chrome-headless-shell.exe" if sys.platform == "win32"
           else "browser/chrome-headless-shell")
AXE = "node_modules/axe-core/axe.min.js"
SUFFIXES = (".html", ".htm")
MAX_PAGES = 50
# The program's exit codes: 0 every page checked, 2 some, 3 none, 4 no page.
SOME, NONE, NOTHING = 2, 3, 4
PARTLY = "some pages could not be checked (axe-results.json says which)"


# Returns: The pages under ``folder`` (HTML files, no hidden folder, no node_modules, no
#   link), relative, sorted, at most MAX_PAGES.
def pages_in(folder: Path) -> list[str]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink() and not any(
                s.startswith(".") or s == "node_modules" for s in rel.parts):
            out.append(rel.as_posix())
    return out[:MAX_PAGES]


# Where the pinned Node is in the installation (its manifest's install.data).
NODE = "node/node.exe" if sys.platform == "win32" else "node/bin/node"


# Returns: The public web pages the task names ("url: https://…", one a line, at most
#   MAX_PAGES), or [].
# Errors: ValueError for an address that is not http:// or https://.
def web_pages(ctx) -> list[str]:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    urls = re.findall(r"^\s*url:\s*(\S+)\s*$", text, re.MULTILINE)
    for u in urls:
        if not re.match(r"^https?://[^/\s]+", u):
            raise ValueError(f"{u!r} is not a web page's address (http:// or https://)")
    return urls[:MAX_PAGES]


# Returns: The person's own app the run's "target" input names (an http(s) address, the one
#   address its jail may reach besides the public web: network.target: app), or None. So axe can
#   check a running app (a dev server, a page behind a sign-in) that has no HTML file on disk.
# Errors: ValueError for a target that is not a web address.
def target_page(ctx) -> str | None:
    import re

    given = (getattr(ctx, "inputs", None) or {}).get("target")
    if given is None:
        return None
    url = Path(given).read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"https?://[^/\s?#]+(?:[/?#]\S*)?", url):
        raise ValueError(f"its target is your app's address (http://127.0.0.1:3000/), not {url[:80]!r}")
    return url


# Returns: axe.run's options and context from the task's lines (as its API documents them):
#   "tags: wcag2aa, wcag21aa" (runOnly tags), "only-rules: color-contrast, label" (runOnly
#   rules), "rules: region=off, color-contrast=on" (rules turned off or on), "include: main",
#   "exclude: .ads" (its context's selectors), "result-types: violations, incomplete",
#   "iframes: no", and "locale: fr" (its own translation, from the installation's locales/).
# Errors: ValueError for a locale it does not ship, or a line it cannot read.
def axe_options(ctx) -> dict:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""

    def line(key: str) -> list[str]:
        m = re.search(rf"^\s*{key}:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
        return [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []

    run: dict = {}
    if line("tags"):
        run["runOnly"] = {"type": "tag", "values": line("tags")}
    elif line("only-rules"):
        run["runOnly"] = {"type": "rule", "values": line("only-rules")}
    rules = {}
    for r in line("rules"):
        rule, _, state = r.partition("=")
        if state.lower() not in ("on", "off"):
            raise ValueError(f"a rules: line turns a rule on or off (region=off), not {r!r}")
        rules[rule.strip()] = {"enabled": state.lower() == "on"}
    if rules:
        run["rules"] = rules
    if line("result-types"):
        run["resultTypes"] = line("result-types")
    if line("iframes") and line("iframes")[0].lower() in ("no", "off", "false"):
        run["iframes"] = False
    out: dict = {"run": run}
    if line("include") or line("exclude"):
        out["context"] = {"include": line("include") or ["html"],
                          **({"exclude": line("exclude")} if line("exclude") else {})}
    locale = line("locale")
    if locale:
        f = ctx.install_dir / Path(AXE).parent / "locales" / f"{locale[0]}.json"
        if not re.fullmatch(r"[a-zA-Z_-]{2,8}", locale[0]) or not f.is_file():
            raise ValueError(f"axe-core ships no locale {locale[0]!r}")
        out["locale"] = json.loads(f.read_text(encoding="utf-8"))
    return out


# Returns: The project's own axe.configure() calls the task's "configure:" lines name (one
#   file a line, or several comma-separated), in order: {"config": <its object>} for a .json
#   file, {"script": <its path>} for a .js file; each a file of ``roots`` (the pages folder,
#   then the working copy), never a link or a path out of it.
# Errors: ValueError for a file that is not there, not inside one of ``roots``, not a JSON
#   object, or of another kind; any while acting as a check.
def configure_files(ctx, roots: tuple[Path, ...]) -> list[dict]:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    names = [n.strip() for m in re.finditer(r"^\s*configure:\s*(.+?)\s*$", text,
                                            re.MULTILINE | re.IGNORECASE)
             for n in m.group(1).split(",") if n.strip()]
    if names and not scanner.honours_project(ctx):
        raise ValueError("acting as a check, axe-core reads no rules of the checked project's "
                         "(a configure: line)")
    out = []
    for name in names:
        found = where = top = None
        for root in roots:
            f = (root / name).resolve()
            if f.is_relative_to(root.resolve()) and f.is_file() and not (root / name) \
                    .is_symlink():
                found, where, top = f, root / name, root
                break
        if found is None:
            raise ValueError(f"configure: {name!r} is not a file of the pages or the working "
                             "copy")
        if found.suffix.lower() == ".json":
            try:
                config = json.loads(plain_file.read_text(found, within=top))
            except ValueError as exc:
                raise ValueError(f"configure: {name} is not JSON ({exc})") from None
            if not isinstance(config, dict):
                raise ValueError(f"configure: {name} is not axe.configure's object")
            out.append({"config": config, "file": name})
        elif found.suffix.lower() in (".js", ".cjs"):
            out.append({"script": str(where), "file": name})
        else:
            raise ValueError(f"configure: {name} is neither a .json nor a .js file")
    return out


class _Runner:

    # Returns: The launch of the program over the pages, on the pinned Node, in the pinned
    #   browser, axe-core's script and Puppeteer read from the installation.
    # Errors: ValueError when there is no page, or something pinned is missing.
    def prepare(self, ctx):
        given = ctx.inputs.get("pages")
        root = Path(given) if given is not None else ctx.workspace
        if not root.is_dir():
            raise ValueError(f"its pages must be a folder: {root}")
        # The public pages the task names ("url: https://…", one a line), read through the
        # entry's public-web way out (the program's --web: they and what they load may come
        # from the public web, every connection through the run's gate); else the HTML files
        # of its pages folder, opened as files with every request off this computer refused
        # (no --web).
        # Your own running app (the "target" input: network.target: app), then the public pages
        # the task names; else the HTML files of the pages folder.
        target = target_page(ctx)
        urls = web_pages(ctx)
        pages = ([target] if target else []) + [u for u in urls if u != target]
        pages = pages or pages_in(root)
        if not pages:
            raise ValueError(f"there is no page to check: no HTML file in {root}")
        program = ctx.install_dir / NODE
        for p, what in ((program, "Node"), (ctx.install_dir / BROWSER, "Chrome Headless Shell"),
                        (ctx.install_dir / AXE, "axe-core")):
            if not p.is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        listed = ctx.scratch / "pages.json"
        listed.write_text(json.dumps(pages), encoding="utf-8")
        options = ctx.scratch / "axe-options.json"
        configure = configure_files(ctx, (root, ctx.workspace) if root != ctx.workspace
                                    else (root,))
        options.write_text(json.dumps({**axe_options(ctx),
                                       **({"configure": configure} if configure else {})}),
                           encoding="utf-8")
        argv = [str(program), str(SHIM), "--pages", str(listed), "--root", str(root),
                "--axe", str(ctx.install_dir / AXE), "--browser",
                str(ctx.install_dir / BROWSER), "--modules", str(ctx.install_dir),
                "--out", str(ctx.outputs_dir), "--options", str(options),
                *(("--web", "1") if (urls or target) else ())]
        ro = [SHIM.parent, *((root,) if root != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every page (or some) was checked and its findings are SARIF;
    #   failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        out = scanner.interpret(ctx, returncode, outputs, problems, name="axe-core",
                                noun="accessibility violations", ran=frozenset({0, SOME}),
                                failed_why={NONE: "no page could be checked",
                                            NOTHING: "there was no page to check"})
        if out.status == "completed" and returncode == SOME:
            return Outcome(status="completed", outputs=out.outputs,
                           problems=(PARTLY,), detail=out.detail)
        return out


RUNNER = _Runner()
