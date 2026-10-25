# harness/specialists/launch.py
# Purpose: The launch contract: how a candidate's application starts for the browser roles.
# Used by: harness.specialists.browser, harness.specialists.engine, harness.loop.engine
#   (from_command), scripts/live_check.py, scripts/plan_check.py, scripts/plan_probe.py.

# Nobody is asked for a start command: the launch is resolved from each candidate (resolve)
# and bound to its revision and execution environment (bind). Sources, in order: the
# builder's declaration in its completion (harness.agents.schemas.LaunchOut: each service's
# runtime, working directory, arguments, environment names, port and readiness route); else
# the project's own declarations (native: Procfile, package.json, Django manage.py,
# docker-compose, a pyproject script of a web project); else, only for a base revision
# (base=True), a plain static site with no server code. File names alone (hints) never
# decide a candidate's launch; they only appear in the words of a missing launch.
# validate() checks a launch against the tree without running anything;
# harness.specialists.browser starts and probes it in the browser sandbox. A loop's protected
# rubric names the application it screenshots by command, port and page (from_command).

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

CONTRACT = 1
RUNTIMES = ("python", "node", "static", "other")
MAX_SERVICES = 4
MAX_ARGS = 64
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PLACEHOLDER = re.compile(r"\{(port|url)(?::([a-z][a-z0-9-]{0,30}))?\}")
# Interpreters named by path: the run's own environment is `python`; a path
# would start another interpreter, without what the run installed.
_INTERPRETER = re.compile(r"(^|/)(python[0-9.]*|node|nodejs)$")
_WEB_DEPS = ("django", "flask", "fastapi", "starlette", "uvicorn", "gunicorn", "aiohttp",
             "bottle", "tornado", "sanic", "quart", "litestar", "falcon", "streamlit", "dash")


# Returns the prefix of the environment names a service's address is given under: the name
# upper-cased with other characters as "_" (backend -> BACKEND, for BACKEND_URL/BACKEND_PORT).
def env_name(service: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", service.upper())


# Returns the environment names Haskap gives the service own: HOST, its port variable
# (port_env, default PORT), and <NAME>_URL and <NAME>_PORT for every service of the launch.
def provided(services: list[dict], own: dict) -> set[str]:
    out = {"HOST", own.get("port_env") or "PORT"}
    for s in services:
        out |= {f"{env_name(s['name'])}_URL", f"{env_name(s['name'])}_PORT"}
    return out


# ------------------------------------------------------------------ shapes

# Returns v as a list of strings ([] for None); None when it is not a list of strings.
def _str_list(v: Any) -> list[str] | None:
    if v is None:
        return []
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return list(v)
    return None


# Converts a builder's launch answer (a pydantic model or a dict of that shape) to a launch.
# Returns: (launch, problems). launch is {"services": [...], "open": {"service", "path"}},
#   or None when the answer is not an object or names no service. Fields that are not lists
#   of strings are reported in problems and taken as []. The opened service defaults to the
#   first; the opened path to that service's readiness route, else "/".
def normalise(declared: Any) -> tuple[dict | None, list[str]]:
    if hasattr(declared, "model_dump"):
        declared = declared.model_dump()
    if not isinstance(declared, dict):
        return None, ["the launch is not an object"]
    raw = declared.get("services")
    if not isinstance(raw, list) or not raw:
        return None, ["the launch names no service"]
    problems: list[str] = []
    services = []
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            problems.append(f"service {i + 1} is not an object")
            continue
        argv, prep, build, env = (_str_list(s.get("argv")), _str_list(s.get("prepare")),
                                  _str_list(s.get("build")),
                                  _str_list(s.get("environment", s.get("env"))))
        name = str(s.get("name") or "").strip()
        label = f"service {name or i + 1}"
        for what, v in (("argv", argv), ("prepare", prep), ("build", build), ("environment", env)):
            if v is None:
                problems.append(f"{label}: {what} must be a list of strings")
        services.append({
            "name": name, "runtime": str(s.get("runtime") or "").strip(),
            "cwd": str(s.get("working_directory", s.get("cwd")) or ".").strip() or ".",
            "argv": argv or [], "port_env": str(s.get("port_env", "PORT") or "").strip(),
            "ready_path": str(s.get("readiness_path", s.get("ready_path")) or "").strip(),
            "env": env or [], "prepare": prep or [], "build": build or []})
    opened = declared.get("open") if isinstance(declared.get("open"), dict) else {}
    launch = {"services": services,
              "open": {"service": str(declared.get("open_service") or opened.get("service") or "").strip(),
                       "path": str(declared.get("open_path") or opened.get("path") or "").strip()}}
    if not launch["open"]["service"] and services:
        launch["open"]["service"] = services[0]["name"]
    if not launch["open"]["path"]:
        first = next((s for s in services if s["name"] == launch["open"]["service"]), None)
        launch["open"]["path"] = (first or {}).get("ready_path") or "/"
    return launch, problems


# Whether name is a program in the installed, pin-checked toolchains' folders
# (toolchains.path_entries, pnpm included).
def _has_tool(name: str) -> bool:
    import os
    import shutil

    from harness.runtime import toolchains

    entries = toolchains.path_entries(pnpm_too=True)
    return bool(entries) and shutil.which(name, path=os.pathsep.join(entries)) is not None


# Says why a service step cannot run the pinned pnpm. Nothing is run.
# Inputs: step is "start", "prepare" or "build"; where is the service's working directory
#   (None when invalid: the tree root is used).
# Returns: problems in words; [] when the step does not involve pnpm or passes. Refused: a
#   preparation that runs pnpm inside another command; any pnpm step when the pinned pnpm
#   is not installed; a pnpm preparation other than "pnpm install|i ... --frozen-lockfile";
#   the problems dep_files.pnpm_install reads from the tree (lockfile, workspace, escapes);
#   a lockfile version not in config/toolchains.yaml's pnpm "lockfiles".
def _pnpm_problem(tree: Path, where: Path | None, step: str, cmd: list[str]) -> list[str]:
    from harness.runtime import dep_files, dep_set, toolchains
    from harness.specialists import deps

    if not cmd:
        return []
    if cmd[0] != "pnpm":
        if step == "prepare" and deps.runs_pnpm_inside(cmd):
            return [("its preparation runs pnpm inside another command; Haskap installs a pnpm "
                     "project only with pnpm install --frozen-lockfile as the step itself "
                     "(prepare: [\"pnpm\", \"install\", \"--frozen-lockfile\"])")]
        return []
    decl = toolchains.declared().get("pnpm") or {}
    if not _has_tool("pnpm"):
        why = (f"the pinned pnpm {decl['version']} is not installed on this computer "
               "(./setup.sh install pnpm installs it, checked against its pinned digests)"
               if decl.get("version") else "config/toolchains.yaml pins no pnpm")
        return [(f"it runs pnpm, which the browser sandbox does not have: {why}; or commit a "
                 "package-lock.json for npm ci")]
    if step != "prepare":
        return []
    if cmd[1:2] not in (["install"], ["i"]) or "--frozen-lockfile" not in cmd:
        return [(f"its preparation runs {' '.join(cmd)[:80]!r}; Haskap installs a pnpm project "
                 "only from exactly its lockfile: pnpm install --frozen-lockfile")]
    top = tree.resolve()
    here = where if where is not None else tree
    got = dep_files.pnpm_install(
        dep_set.text_reader(tree), here.resolve().relative_to(top).as_posix(), cmd[2:],
        pinned=str(decl.get("version") or ""),
        escapes=lambda d: not (tree / d).resolve().is_relative_to(top))
    out = list(got.problems)
    takes = [str(v) for v in decl.get("lockfiles") or []]
    if got.lock is not None and got.lock.version not in takes:
        out.append(f"pnpm-lock.yaml is lockfile version {got.lock.version}, and the pinned pnpm "
                   f"{decl['version']} installs only lockfile version {' and '.join(takes)} with "
                   "--frozen-lockfile (it refuses an older one as not compatible): update the "
                   "lockfile with pnpm 9 or later (pnpm install) and commit it")
    return out


# Returns tree/rel, or None when rel is empty, absolute, contains ".." or a backslash, resolves
# (symbolic links followed) outside the tree, or cannot be resolved.
def _inside(tree: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or "\\" in rel or any(p == ".." for p in rel.split("/")):
        return None
    p = (tree / rel)
    try:
        if not p.resolve().is_relative_to(tree.resolve()):
            return None
    except OSError:
        return None
    return p


# Checks a launch against the tree it is to start from. Nothing is run.
# Inputs: require_ready False accepts a service without a readiness route (project-declared
#   launches, which answer readiness by any HTTP answer).
# Returns: problems in words a builder can act on; [] when there are none. Checked: service
#   count, names, runtime, working directory inside the tree, a command (none for static),
#   argument sizes, prepare/build shape, pnpm use (_pnpm_problem), interpreters named by
#   path, {port:name}/{url:name} placeholders, the port variable or {port}, the readiness
#   route, environment names (each must be one Haskap provides), and the page to open.
def validate(launch: dict, tree: Path, *, require_ready: bool = True) -> list[str]:
    tree = Path(tree)
    services = launch.get("services") or []
    out: list[str] = []
    if not services:
        return ["the launch names no service"]
    if len(services) > MAX_SERVICES:
        out.append(f"the launch names {len(services)} services; at most {MAX_SERVICES} are started")
    names = [s.get("name", "") for s in services]
    for s in services:
        name = s.get("name", "")
        label = f"service {name!r}"
        if not _NAME.match(name):
            out.append(f"{label}: a name is lower-case letters, digits and '-', starting with a letter")
        if names.count(name) > 1:
            out.append(f"{label}: two services have this name")
        rt = s.get("runtime", "")
        if rt not in RUNTIMES:
            out.append(f"{label}: runtime {rt!r} is not one of {', '.join(RUNTIMES)}")
        where = _inside(tree, s.get("cwd") or ".")
        if where is None:
            out.append(f"{label}: working directory {s.get('cwd')!r} is not a path inside the repository")
        elif not where.is_dir():
            out.append(f"{label}: working directory {s.get('cwd')!r} does not exist in this candidate")
        argv = s.get("argv") or []
        if rt == "static":
            if argv:
                out.append(f"{label}: a static service has no command; Haskap serves its "
                           "working directory")
        elif not argv or not argv[0].strip():
            out.append(f"{label}: no command (argv) says how it starts")
        if len(argv) > MAX_ARGS or any(len(a) > 2000 or "\0" in a for a in argv):
            out.append(f"{label}: the command is too long")
        for step in ("prepare", "build"):
            cmd = s.get(step) or []
            if cmd and (len(cmd) > MAX_ARGS or not cmd[0].strip()):
                out.append(f"{label}: the {step} step is not a command")
        for step, cmd in (("start", argv), ("prepare", s.get("prepare") or []),
                          ("build", s.get("build") or [])):
            out += [f"{label}: {words}" for words in _pnpm_problem(tree, where, step, cmd)]
            if cmd and cmd[0].startswith("/") and _INTERPRETER.search(cmd[0]):
                out.append(f"{label}: {cmd[0]} names an interpreter by its path; write "
                           f"{'python' if 'python' in cmd[0] else 'node'}, which is the run's own")
        for a in [*argv, *(s.get("prepare") or []), *(s.get("build") or [])]:
            for m in _PLACEHOLDER.finditer(a):
                if m.group(2) and m.group(2) not in names:
                    out.append(f"{label}: {m.group(0)} names no service of this launch")
        port_env = s.get("port_env", "")
        if port_env and not _ENV.match(port_env):
            out.append(f"{label}: port_env {port_env!r} is not an environment variable name")
        if rt != "static" and not port_env and not any("{port}" in a for a in argv):
            out.append(f"{label}: it is not given a port: name the variable it reads (port_env) "
                       "or write {port} in its arguments")
        ready = s.get("ready_path", "")
        if (ready or require_ready) and (not ready.startswith("/") or "://" in ready
                                         or len(ready) > 300 or " " in ready):
            out.append(f"{label}: readiness route {ready!r} must be a path on the service, "
                       "starting with /")
        bad = [n for n in s.get("env") or [] if not _ENV.match(n) or "=" in n]
        if bad:
            out.append(f"{label}: environment requirements are names only, not {bad[0][:40]!r}")
        missing = [n for n in s.get("env") or [] if _ENV.match(n)
                   and n not in provided(services, s)]
        if missing:
            out.append(f"{label}: it needs {', '.join(sorted(missing))}, which the browser sandbox "
                       "does not provide (it has no credentials or outside configuration); give "
                       "a safe local default or derive it from the provided names (HOST, "
                       + ", ".join(sorted(provided(services, s) - {"HOST"})) + ")")
    opened = launch.get("open") or {}
    if opened.get("service") not in names:
        out.append(f"the service to open, {opened.get('service')!r}, is not one of the launch's")
    path = opened.get("path") or ""
    if not path.startswith("/") or "://" in path:
        out.append(f"the page to open, {path!r}, must be a path starting with /")
    return out


# ------------------------------------------------------------------ the project

# Returns the file's text (undecodable bytes replaced) cut to cap characters; "" when unreadable.
def _read(p: Path, cap: int = 200_000) -> str:
    try:
        return p.read_text(errors="replace")[:cap]
    except OSError:
        return ""


# Returns the runtime a command's program names: "python", "node" or "other".
def _runtime_of(argv: list[str]) -> str:
    head = Path(argv[0]).name if argv else ""
    if head.startswith("python") or head in ("gunicorn", "uvicorn", "flask", "hypercorn",
                                             "daphne", "waitress-serve", "streamlit"):
        return "python"
    if head in ("node", "npm", "npx", "yarn", "pnpm"):
        return "node"
    return "other"


# Whether pyproject.toml or the first five requirements*.txt files name a web framework (_WEB_DEPS).
def _python_web_project(tree: Path) -> bool:
    text = (_read(tree / "pyproject.toml") + "\n".join(
        _read(p) for p in sorted(tree.glob("requirements*.txt"))[:5])).lower()
    return any(re.search(rf"(^|[\s\"'\[,]){d}\b", text) for d in _WEB_DEPS)


# Returns the launch the project's own configuration declares, with its "evidence" lines, or
# None. The first found of: Procfile web process, package.json script, Django manage.py,
# docker-compose services built from the repository, a pyproject script of a web project.
def native(tree: Path) -> dict | None:
    tree = Path(tree)
    found = (_procfile(tree) or _package_json(tree) or _django(tree) or _compose(tree)
             or _pyproject(tree))
    if found is None:
        return None
    launch, evidence = found
    return {**launch, "evidence": evidence}


# Returns one service of a project-declared launch: port in PORT, no readiness route, no
# environment requirements.
def _service(name, runtime, argv, *, cwd=".", prepare=(), build=()) -> dict:
    # A project declares no readiness route: the service is ready once it
    # answers HTTP at all ("" -> any answer at /), which says it is up without
    # claiming any page is right.
    return {"name": name, "runtime": runtime, "cwd": cwd, "argv": list(argv), "port_env": "PORT",
            "ready_path": "", "env": [], "prepare": list(prepare), "build": list(build)}


# Returns a launch of one service, opened at "/".
def _one(service: dict) -> dict:
    return {"services": [service], "open": {"service": service["name"], "path": "/"}}


# Returns (launch, evidence) for a Procfile's web process, run as "bash -c <line>"; None
# without one.
def _procfile(tree: Path):
    for line in _read(tree / "Procfile").splitlines():
        key, _, cmd = line.partition(":")
        if key.strip() == "web" and cmd.strip():
            cmd = cmd.strip()
            try:
                runtime = _runtime_of(shlex.split(cmd))
            except ValueError:
                runtime = "other"
            # Procfile commands are shell lines reading $PORT, as on a host.
            return _one(_service("web", runtime, ["bash", "-c", cmd])), [f"Procfile web: {cmd[:120]}"]
    return None


# Returns (launch, evidence) for package.json's start, dev or serve script (the first
# present), prepared with dep_set.node_install's lockfile install and built with
# "npm run build" when it has a build script; None without such a script or valid JSON.
def _package_json(tree: Path):
    try:
        pkg = json.loads(_read(tree / "package.json") or "null")
    except ValueError:
        return None
    if not isinstance(pkg, dict):
        return None
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    name = next((n for n in ("start", "dev", "serve") if scripts.get(n)), "")
    if not name:
        return None
    # Installed from exactly its lockfile: npm ci, or pnpm install
    # --frozen-lockfile, which refuses a lockfile out of sync.
    from harness.runtime import dep_set

    lock, install = dep_set.node_install(tree)
    s = _service("web", "node", ["npm", "run", name], prepare=install,
                 build=["npm", "run", "build"] if scripts.get("build") else [])
    ev = [f"package.json scripts.{name}: {str(scripts[name])[:100]}"]
    if lock:
        ev.append(f"{lock}: {' '.join(install)} before it starts")
    if scripts.get("build"):
        ev.append(f"package.json scripts.build: {str(scripts['build'])[:100]}")
    return _one(s), ev


# Returns (launch, evidence) for Django's "manage.py runserver 127.0.0.1:{port} --noreload"
# when manage.py mentions django; None otherwise.
def _django(tree: Path):
    if (tree / "manage.py").is_file() and "django" in _read(tree / "manage.py").lower():
        return (_one(_service("web", "python", ["python", "manage.py", "runserver",
                                                "127.0.0.1:{port}", "--noreload"])),
                ["manage.py (Django)"])
    return None


# Returns (launch, evidence) for the services of the first compose file found that are built
# from the repository and have a command, run directly (no container) in their build
# context with each published container port in the command replaced by {port}; at most
# MAX_SERVICES. None without such services or when the file is not valid YAML.
def _compose(tree: Path):
    import yaml

    for fname in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"):
        text = _read(tree / fname)
        if not text:
            continue
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        services = []
        evidence = []
        for name, svc in sorted(((doc or {}).get("services") or {}).items()):
            if not isinstance(svc, dict):
                continue
            build = svc.get("build")
            ctx = build if isinstance(build, str) else (build or {}).get("context") if isinstance(build, dict) else None
            cmd = svc.get("command")
            if not ctx or not cmd:
                continue
            argv = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
            ports = [str(p).split(":")[-1].split("/")[0] for p in svc.get("ports") or []]
            # The container's port in the command becomes the one Haskap gives.
            argv = [re.sub(rf"(?<![0-9])({'|'.join(map(re.escape, ports))})(?![0-9])", "{port}", a)
                    if ports else a for a in argv]
            sname = re.sub(r"[^a-z0-9-]", "-", str(name).lower())[:30] or "web"
            if not sname[0].isalpha():
                sname = "s-" + sname[:28]
            import posixpath

            services.append(_service(sname, _runtime_of(argv), argv,
                                     cwd=posixpath.normpath(str(ctx))))
            evidence.append(f"{fname} service {name}: {' '.join(argv)[:100]}")
        if services:
            front = next((s for s in services if s["name"] in ("web", "frontend", "app")), services[0])
            return {"services": services[:MAX_SERVICES],
                    "open": {"service": front["name"], "path": "/"}}, evidence
    return None


# Returns (launch, evidence) for the single [project.scripts] entry of a Python web project,
# run as "python -c" importing and calling its target; None when there is not exactly one
# entry, the project is not a web project, or the target is not a plain dotted name.
def _pyproject(tree: Path):
    import tomllib

    try:
        doc = tomllib.loads(_read(tree / "pyproject.toml") or "")
    except tomllib.TOMLDecodeError:
        return None
    scripts = ((doc.get("project") or {}).get("scripts") or {})
    if len(scripts) != 1 or not _python_web_project(tree):
        return None
    (name, target), = scripts.items()
    mod, _, func = str(target).partition(":")
    if not re.match(r"^[A-Za-z_][\w.]*$", mod) or (func and not re.match(r"^[A-Za-z_][\w.]*$", func)):
        return None
    code = (f"import sys; from {mod} import {func.split('.')[0]} as _m; sys.exit(_m"
            + "".join(f".{p}" for p in func.split(".")[1:]) + "())") if func else f"import {mod}"
    return (_one(_service("web", "python", ["python", "-c", code])),
            [f"pyproject.toml [project.scripts] {name} = {target} (a web project)"])


# ------------------------------------------------------------------ file names

# Files that are usually a server, whose presence makes an index.html beside
# them no evidence that serving files is the application.
_SERVER_FILES = ("serve.py", "server.py", "app.py", "main.py", "wsgi.py", "asgi.py",
                 "manage.py", "server.js", "server.mjs", "main.go")


# Returns up to twelve file names that suggest how the application is served: index.html in
# common folders and usual server files (marked "(reads PORT)" when they mention PORT).
# Kept in every launch record (hints) and named in the words of a missing launch; they decide
# nothing except a base revision's static site (_static_only).
def hints(tree: Path) -> list[str]:
    tree = Path(tree)
    out = []
    for where in ("", "public/", "static/", "web/", "site/", "dist/", "frontend/"):
        if (tree / where / "index.html").is_file():
            out.append(f"{where}index.html")
    for name in _SERVER_FILES:
        for p in sorted(tree.glob(f"*/{name}"))[:3] + ([tree / name] if (tree / name).is_file() else []):
            if p.is_file():
                rel = str(p.relative_to(tree))
                out.append(rel + (" (reads PORT)" if "PORT" in _read(p, 50_000) else ""))
    return out[:12]


# Returns the folder of a plain static site ("." for the root): exactly one index.html hint, no
# server file hint and no package.json; "" otherwise.
def _static_only(tree: Path) -> str:
    found = [h for h in hints(tree) if h.endswith("index.html")]
    servers = [h for h in hints(tree) if not h.endswith("index.html")]
    if len(found) != 1 or servers or (tree / "package.json").is_file():
        return ""
    return found[0][:-len("index.html")].rstrip("/") or "."


# ------------------------------------------------------------------ resolution

# Resolves the launch for a tree.
# Inputs: declared is the builder's launch answer, if any; base True means a revision no
#   builder declared anything for, where a plain static site is served as found.
# Returns: a launch record {contract, status (resolved | missing | invalid), source (builder
#   | project | inferred | ""), services, open, evidence, problems, hints, from_run}. A
#   builder's declaration, when given, is used even when invalid; the project's own is
#   validated without requiring a readiness route.
def resolve(tree: Path, declared: Any = None, *, base: bool = False) -> dict:
    tree = Path(tree)
    found_hints = hints(tree)
    rec: dict = {"contract": CONTRACT, "status": "missing", "source": "", "services": [],
                 "open": {}, "evidence": [], "problems": [], "hints": found_hints, "from_run": ""}
    if declared:
        launch, problems = normalise(declared)
        if launch is not None:
            rec.update(services=launch["services"], open=launch["open"])
        problems += validate(launch, tree) if launch is not None and not problems else []
        rec.update(source="builder", evidence=["the builder's completion states the launch"],
                   problems=problems, status="invalid" if problems else "resolved")
        return rec
    proj = native(tree)
    if proj is not None:
        problems = validate(proj, tree, require_ready=False)
        rec.update(source="project", services=proj["services"], open=proj["open"],
                   evidence=proj["evidence"], problems=problems,
                   status="invalid" if problems else "resolved")
        return rec
    if base:
        folder = _static_only(tree)
        if folder:
            svc = {"name": "site", "runtime": "static", "cwd": folder, "argv": [], "port_env": "",
                   "ready_path": "", "env": [], "prepare": [], "build": []}
            rec.update(source="inferred", services=[svc], open={"service": "site", "path": "/"},
                       evidence=[f"{folder}/index.html and no server code: served as static files"
                                 if folder != "." else
                                 "index.html and no server code: served as static files"],
                       status="resolved")
            return rec
    rec["problems"] = [missing_words(found_hints)]
    return rec


# Returns why no launch was found, naming the sources read and the file names found.
def missing_words(found: list[str]) -> str:
    return ("nothing states how this application starts: the builder's completion has no "
            "`launch`, and the project declares none Haskap reads (a Procfile web process, a "
            "package.json start/dev/serve script, Django's manage.py, docker-compose services "
            "built from the repository, a pyproject script of a web project)"
            + (f". Found {', '.join(found)}, which does not say how it starts" if found else ""))


# Converts a start command as a loop rubric's `app` names it (a shell command, the port it
# listens on, the page to open, optional prepare and build commands) to a launch of one
# service "app" (source "command"), which the browser session checks with validate() like
# any other. The service gets the port named when it is one from 1024 to 65535 (PORT says it
# too), else a port Haskap picks; it is ready when it answers HTTP.
# Returns: the launch record, or None when app is not a mapping or names no command.
def from_command(app: Any) -> dict | None:
    if not isinstance(app, dict) or not str(app.get("command") or "").strip():
        return None

    # Returns a shell command as an argv ("bash -c"); [] for none.
    def sh(key: str) -> list[str]:
        cmd = str(app.get(key) or "").strip()
        return ["bash", "-c", cmd] if cmd else []

    port = app.get("port")
    fixed = port if isinstance(port, int) and not isinstance(port, bool) \
        and 1024 <= port <= 65535 else 0
    path = str(app.get("path") or "/")
    svc = {"name": "app", "runtime": "other", "cwd": ".", "argv": sh("command"),
           "port_env": "PORT", "ready_path": "", "env": [], "prepare": sh("prepare"),
           "build": sh("build"), **({"fixed_port": fixed} if fixed else {})}
    return {"contract": CONTRACT, "status": "resolved", "source": "command", "services": [svc],
            "open": {"service": "app", "path": path if path.startswith("/") else "/" + path},
            "evidence": ["the start command is given (app)"],
            "problems": [], "hints": []}


# Describes the execution environment a launch is bound to.
# Returns: {"python": {env (label, <tree> or <tree>/<candidate>), interpreter, version,
#   scope (when set), packages (digest from run_python.identity)}} for the current
#   run_python environment, or a python entry naming the computer's python3 when there is
#   none; plus "node": {version, pinned} when a service's runtime is node.
def environment(services: list[dict] | None = None) -> dict:
    from harness.runtime import run_python, toolchains

    # The candidate's own when the launch is resolved for one (run_python.use).
    rp = run_python.current()
    out: dict = {"python": ({"env": rp.label, "interpreter": str(rp.python),
                             "version": run_python._version(rp),
                             **({"scope": rp.scope} if rp.scope else {}),
                             "packages": run_python.identity(rp).get("packages", "")}
                            if rp is not None else
                            {"env": "", "interpreter": "python3 on this computer (the run has no "
                                                       "environment of its own)", "version": ""})}
    if any(s.get("runtime") == "node" for s in services or []):
        n = toolchains.node()
        out["node"] = {"version": n["version"] if n else "", "pinned": bool(n)}
    return out


# Returns a copy of rec with revision, candidate_id, round and environment (services_env, else
# environment() for its services).
def bind(rec: dict, *, revision: str, candidate_id: str, round_no: int,
         services_env: dict | None = None) -> dict:
    return {**rec, "revision": revision, "candidate_id": candidate_id, "round": round_no,
            "environment": services_env if services_env is not None
            else environment(rec.get("services"))}


# Whether recorded launch a applies to binding b: the same non-empty revision and the same
# Python environment label; or a names a run-level environment (<tree>, no scope) and b one
# of that tree's candidate environments (<tree>/<candidate>), which is made from it.
def same_binding(a: dict, b: dict) -> bool:
    was = ((a.get("environment") or {}).get("python") or {})
    now = ((b.get("environment") or {}).get("python") or {})
    same_env = was.get("env") == now.get("env") or (
        bool(was.get("env")) and "/" not in str(was["env"]) and not was.get("scope")
        and str(now.get("env") or "").startswith(str(was["env"]) + "/"))
    return bool(a.get("revision")) and a.get("revision") == b.get("revision") and same_env
