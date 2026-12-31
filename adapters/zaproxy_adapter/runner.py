# adapters/zaproxy_adapter/runner.py
# Purpose: How Haskap starts OWASP ZAP (from its pinned Docker image, through Haskap's
#   container engine) and reads how it ended: its passive baseline scan ("scan"), its full
#   active scan ("full": attack payloads, for the person's own app), its API scan of an OpenAPI,
#   SOAP or GraphQL definition ("api": a URL, or a "definition:" file), or its Automation
#   Framework on a plan of the person's ("automation": a "plan:" YAML file). The task's "url:"
#   line names the target and "zap:" lines give its scan scripts' other options (-c rules.conf,
#   -m minutes, -j for its AJAX spider, -a alpha rules, -n a context for an authenticated scan,
#   -U a user, -z ZAP options, -T, -D...), files they name copied from the working copy or the
#   Library into its container; its JSON, HTML, Markdown and XML reports are kept. The shim
#   (shim/zaproxy_shim/__main__.py) runs inside the entry's jail with docker-py, talks to the
#   container engine over its socket, starts ZAP in its container, and converts ZAP's JSON
#   report to SARIF 2.1.0 in the outputs folder. Its daemon ("daemon": zap.sh -daemon, its API
#   and the API's web UI, on its own API key the run makes unless the task gives one) and its
#   desktop GUI ("gui": through the image's Webswing) are servers the person opens in Haskap's
#   preview, on the jail's loopback port the shim serves, every connection carried into ZAP's
#   container (shim/zaproxy_shim/relay.py). Every ZAP is given the container's one way out as
#   its upstream proxy, so it reaches the person's app (the run's confirmed target) and nothing
#   else. A "task" input, beside the target, may carry the zap: lines, so the target stays
#   the app's address alone. Its intercepting proxy ("proxy"): ZAP's daemon (or, with a
#   "view: gui" line, its GUI) whose proxy port is exposed to this computer's loopback for the
#   run alone (LaunchPlan.exposed_port, harness.entries.inbound), for the person to point their
#   own browser at, ZAP's root certificate kept in the outputs (zap-root-ca.pem) for them to
#   trust, the same on every run (its private key kept in the entry's home, root_ca: made by
#   ZAP once, loaded with its own -certload each run); what their browser asks for ZAP reaches
#   through the run's way out, the public web by its rules (the entry point's web: public),
#   every connection recorded.
# On Windows (``WINDOWS``) there is no container engine: ZAP runs natively in the entry's own
#   jail, from its own release on its pinned Java (install.extra windows-x64: zap/ and jre/ of
#   its installation), started as java.exe -jar (never zap.bat). Its scans run ZAP's Automation
#   Framework on a plan the shim writes, which takes these of its scan scripts' options:
#   WINDOWS_OPTIONS (-m spider minutes, -T passive scan minutes, -z ZAP's own options, -I and -s,
#   which change nothing there); the others drive its Linux container's scripts and are refused.
#   Its GUI (Webswing, from the Docker image) has no Windows form. Its upstream proxy is the
#   jail's way out (HASKAP_ZAP_WAY_OUT, named as the jail's forwarder port is named, which the
#   Windows jail rewrites to its own).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import sys
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import LaunchPlan

HERE = Path(__file__).resolve().parent
REPORT = "zap-report.json"


# Its scan scripts' options the task may not give: the run's reports and container.
REFUSED = ("-t", "-J", "-r", "-w", "-x", "-d", "--autooff")
# The options whose value is a file: copied into its container, named there by its own name.
FILE_OPTIONS = ("-c", "-n", "--hook", "-u")
API_FORMATS = ("openapi", "soap", "graphql")
# Its daemon's and GUI's zap.sh options the task may not give (Haskap sets its mode and where
# it listens), and those whose value is a file (copied into its container by its own name).
SERVER_REFUSED = ("-daemon", "-cmd", "-host", "-autorun", "-dir", "-installdir")
SERVER_FILE_OPTIONS = ("-session", "-configfile", "-certload")
SERVERS = ("daemon", "gui", "proxy")
# Ports a server may not take: the way out's in the jail and the container, Webswing's own
# (the GUI's, which serves on it), and those under 1024 (which the preview does not serve).
WAY_OUT_PORT = 18080
# Its proxy's root certificate authority, kept in its home across runs (manifest sandbox.home:
# harness.entries.homes) as ZAP itself writes it with -certfulldump (its certificate and its
# private key, PEM) and loads it with -certload: made by ZAP on its first proxy run, the same
# on every later one, so the person's browser trusts it once. A new one is made when it has
# less than MIN_CA_LEFT left (ZAP makes it good for a year) or cannot be read.
ROOT_CA = "zap-root-ca-key.pem"
MIN_CA_LEFT_S = 86400
WINDOWS = sys.platform == "win32"
# Windows: its scan scripts' options its Automation Framework plan takes (with a value, or not),
# and its installation's ZAP release and Java (install.extra windows-x64).
WINDOWS_OPTIONS = {"-m": True, "-T": True, "-z": True, "-I": False, "-s": False}
WINDOWS_ZAP = ("zap", "zap-2.17.0.jar")
WINDOWS_JAVA = ("jre", "bin", "java.exe")


# Returns: The scan options ``options`` as Windows' native ZAP takes them (WINDOWS_OPTIONS).
# Errors: ValueError naming one it does not take, or a number that is not one.
def windows_options(options: list[str]) -> list[str]:
    i = 0
    while i < len(options):
        a = options[i]
        if a not in WINDOWS_OPTIONS:
            raise ValueError(f"on Windows ZAP's scans run its Automation Framework natively, "
                             f"which takes {', '.join(WINDOWS_OPTIONS)} of its scan options, "
                             f"not {a}")
        if WINDOWS_OPTIONS[a]:
            if i + 1 >= len(options):
                raise ValueError(f"ZAP's {a} needs a value")
            if a in ("-m", "-T") and not options[i + 1].isdigit():
                raise ValueError(f"ZAP's {a} takes a number of minutes")
            i += 1
        i += 1
    return list(options)


# Returns: The URL the task names (a "url:" line, else its first http(s) address).
# Errors: ValueError when it names none.
def target_url(text: str) -> str:
    import re

    m = re.search(r"^\s*(?:url|target):\s*(https?://\S+)\s*$", text,
                  re.MULTILINE | re.IGNORECASE) or re.search(r"https?://\S+", text)
    if not m:
        raise ValueError("ZAP needs a target URL (a url: line)")
    return (m.group(1) if m.lastindex else m.group(0)).rstrip(").,;")


# Returns: The file of the working copy or the person's Library ``name`` names.
# Errors: ValueError when it is neither.
def given_file(ctx, name: str) -> Path:
    library = (ctx.inputs or {}).get("library")
    for root in (ctx.workspace, *((Path(library),) if library is not None else ())):
        path = (Path(root) / name).resolve()
        if path.is_relative_to(Path(root).resolve()) and path.is_file():
            return path
    raise ValueError(f"{name!r} is not a file of the working copy or your Library")


# Returns: How its proxy's ZAP gets its root certificate authority, the same across its runs:
#   {"ca_load": the one kept in its home (ROOT_CA)} while it is good for MIN_CA_LEFT_S more,
#   else {"ca_keep": where ZAP's new one is kept, "ca_new": why a new one ("first", "expiring",
#   "unreadable")}.
def root_ca(ctx) -> dict:
    import time

    from harness.entries import homes
    from harness.runtime import anchored

    kept = homes.home(ctx.entry.id) / ROOT_CA
    why = "first"
    if kept.is_file():
        why = "unreadable"
        try:
            from cryptography import x509

            # (Its jail writes there: no link one left is followed.)
            data = anchored.read_bytes(kept.parent, kept.name) or b""
            cert = x509.load_pem_x509_certificate(data)
            if b"PRIVATE KEY-----" in data:
                if cert.not_valid_after_utc.timestamp() - time.time() > MIN_CA_LEFT_S:
                    return {"ca_load": str(kept)}
                why = "expiring"
        except (OSError, ValueError):
            pass
    return {"ca_keep": str(kept), "ca_new": why}


class _Runner:

    def prepare(self, ctx):
        import json
        import re

        mode = ctx.entry_point.id
        given = [ctx.inputs.get(k) for k in ("target", "task")]
        task = ctx.inputs.get("target")
        if task is None and mode in ("scan", "full"):
            raise ValueError("ZAP needs the address of your app, such as http://127.0.0.1:3000/")
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        text = "\n".join(Path(t).read_text(encoding="utf-8") for t in given if t is not None)
        files: list[str] = []
        plan: dict = {"mode": mode}
        if mode in SERVERS:
            plan.update(self._server(ctx, files))
        elif mode == "automation":
            m = re.search(r"^\s*plan:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
            if not m:
                raise ValueError("its automation entry point needs a plan: line (its plan's "
                                 "YAML file, in the working copy or your Library)")
            plan["plan"] = str(given_file(ctx, m.group(1)))
            files.append(plan["plan"])
        else:
            definition = re.search(r"^\s*definition:\s*(\S+)\s*$", text,
                                   re.MULTILINE | re.IGNORECASE)
            plan["target"] = "" if mode == "api" and definition else target_url(text)
            options = scanner.task_options(ctx, "zap", REFUSED)
            if WINDOWS:
                options = windows_options(options)
            # A file an option names (a context, a rule configuration, a hook) goes into its
            # container by its own name.
            out = []
            for i, a in enumerate(options):
                if i and options[i - 1] in FILE_OPTIONS:
                    f = given_file(ctx, a)
                    files.append(str(f))
                    a = f.name
                out.append(a)
            plan["options"] = out
            if mode == "api":
                m = re.search(r"^\s*format:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
                plan["format"] = (m.group(1).lower() if m else "openapi")
                if plan["format"] not in API_FORMATS:
                    raise ValueError(f"ZAP's API scan reads {', '.join(API_FORMATS)}")
                # An API definition of the working copy or the Library, by its name.
                if definition:
                    f = given_file(ctx, definition.group(1))
                    files.append(str(f))
                    plan["target"] = f"/zap/wrk/{f.name}"
                    if WINDOWS:
                        # Its Automation Framework scans the API at an address: the task's
                        # url: line, the definition read from its file.
                        plan["definition"] = f.name
                        plan["target"] = target_url(text)
        plan["files"] = files
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        plan_file = ctx.scratch / "zap-plan.json"
        plan_file.write_text(json.dumps(plan, indent=1), encoding="utf-8")
        # (Its shim by its file: -I leaves PYTHONPATH out, so -m would not find it.)
        argv = (str(python), "-I", str(HERE / "shim" / "zaproxy_shim" / "__main__.py"),
                str(plan_file), str(ctx.outputs_dir))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(HERE / "shim"),
            "DOCKER_HOST": "unix:///run/haskap-docker.sock",
        }
        if WINDOWS:
            # Its own ZAP and Java (install.extra windows-x64), and its upstream proxy: the
            # jail's way out, named by Linux's port, which the Windows jail rewrites to its own.
            del env["DOCKER_HOST"]
            env.update({"HASKAP_ZAP_JAVA": str(ctx.install_dir.joinpath(*WINDOWS_JAVA)),
                        "HASKAP_ZAP_JAR": str(ctx.install_dir.joinpath(*WINDOWS_ZAP)),
                        "HASKAP_ZAP_WAY_OUT": f"127.0.0.1:{WAY_OUT_PORT}"})
        library = (ctx.inputs or {}).get("library")

        # (The interpreter its environment runs on, where it is not in the installation.)
        interpreter = install.interpreter_root(ctx.install_dir)
        # (Its home, where its proxy's root certificate is kept: root_ca. Written only by the run that makes
        # it: your browser may trust the one that is there.)
        loads, keeps = ((Path(plan[k]).parent,) if plan.get(k) else () for k in ("ca_load", "ca_keep"))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim", ctx.workspace,
                              *((Path(library),) if library is not None else ()),
                              *((interpreter,) if interpreter is not None else ()), *loads),
                          rw=(ctx.outputs_dir, ctx.scratch, *keeps),
                          exposed_port=int(plan.get("proxy_port") or 0))

    # Returns: The plan's fields for its daemon or GUI: the port the person opens (its daemon's
    #   -port, else ZAP's own 8080; the GUI's Webswing on 8080, ZAP behind it on its -port,
    #   else 8090), its API key (one the run makes, unless the task gives api.key or
    #   api.disablekey), and its zap.sh options, the files they name added to ``files``.
    # Errors: ValueError for an option Haskap sets, a port it cannot serve, or a file that is
    #   not the working copy's or the Library's.
    def _server(self, ctx, files: list[str]) -> dict:
        import secrets

        options = scanner.task_options(ctx, "zap", SERVER_REFUSED)
        out, port = [], None
        i = 0
        while i < len(options):
            a = options[i]
            if a == "-port" and i + 1 < len(options):
                if not options[i + 1].isdigit():
                    raise ValueError("ZAP's -port takes a number")
                port = int(options[i + 1])
                i += 2
                continue
            if i and options[i - 1] in SERVER_FILE_OPTIONS:
                f = given_file(ctx, a)
                files.append(str(f))
                a = f.name
            out.append(a)
            i += 1
        gui = ctx.entry_point.id == "gui" or (
            ctx.entry_point.id == "proxy" and self._proxy_gui(ctx))
        if gui and WINDOWS:
            raise ValueError("ZAP's GUI is served through Webswing from its Linux container, "
                             "which Windows does not have: its daemon and proxy run here")
        if port is not None and not (1024 <= port <= 65535) or port == WAY_OUT_PORT \
                or (gui and port == 8080):
            raise ValueError(f"ZAP cannot listen on port {port} here: the preview serves ports "
                             f"from 1024, and {WAY_OUT_PORT} is the run's way out"
                             + (" (8080 is Webswing's own)" if gui else ""))
        keyed = any(o.startswith(("api.key=", "api.disablekey=")) for o in out)
        plan = {"options": out, "port": 8080 if gui else (port or 8080),
                **({"zap_port": port} if gui and port else {}),
                **({} if keyed else {"apikey": secrets.token_hex(16)})}
        if ctx.entry_point.id == "proxy":
            # ZAP's own proxy port (its daemon's, or the GUI's ZAP behind Webswing), which
            # the person's browser is pointed at; served as the rest is, and exposed.
            plan.update(serve="gui" if gui else "daemon",
                        proxy_port=(port or 8090) if gui else plan["port"])
            if "-certload" not in out:
                # Its root certificate, the same across its runs (unless the task loads one).
                plan.update(root_ca(ctx))
        target = ctx.inputs.get("target")
        if target is not None:
            # The app it may reach (the run's confirmed target), named for the person.
            plan["target"] = target_url(Path(target).read_text(encoding="utf-8"))
        return plan

    # Returns: Whether the task asks its proxy for ZAP's GUI (a "view: gui" line) rather than
    #   its daemon.
    def _proxy_gui(self, ctx) -> bool:
        import re

        text = "\n".join(Path(t).read_text(encoding="utf-8") for t in
                         (ctx.inputs.get(k) for k in ("target", "task")) if t is not None)
        return bool(re.search(r"^\s*view:\s*gui\s*$", text, re.MULTILINE | re.IGNORECASE))

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") in SERVERS:
            from harness.entries.contract import Outcome

            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="ZAP's server was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"ZAP's server ended with status {returncode} "
                                  "(zap-output.txt says why).")
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="ZAP", noun="findings",
                                 ran=frozenset({0}),
                                 failed_why={1: "ZAP could not start or reach the target"})


RUNNER = _Runner()
