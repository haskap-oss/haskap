# adapters/strix_adapter/shim/haskap_strix.py
# Purpose: Starts Strix's own `strix` command (strix.interface.main, unmodified, from its pinned
#   source) in this process, with what Haskap keeps around it:
#   * the run's grant and the person's accounts' keys stay in this process (grant_guard): no program
#     it starts (an MCP server of the person's --mcp-config) can read them, and Strix does not
#     write them into its settings file;
#   * an MCP server it would start as a program is first checked by Haskap's supervisor, as a
#     command is; one refused is skipped, as Strix skips one that does not connect;
#   * the name it gives its run, or the run it goes on with, is noted for Haskap (HASKAP_STRIX_RUN);
#   * its web viewer (`strix view`) opens for the one browser that reaches it, the run's live
#     preview, with the session its printed link gives.
# Used by: adapters/strix_adapter/runner.py, shim/haskap_strix_tui.py. Runs under the entry's own
#   Python.
#
#   python haskap_strix.py ARGS...          (as `strix ARGS...`)

from __future__ import annotations

import os
import shlex
import sys

SHARED = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, "_shared",
                      "injail")


# Keeps the grant and the keys in this process; Strix's settings still read them here.
def guarded() -> None:
    sys.path.append(SHARED)
    import grant_guard

    grant_guard.install()
    from pydantic_settings import EnvSettingsSource
    from pydantic_settings.sources.utils import parse_env_vars

    def _load_env_vars(self):
        names = os.environ.get("HASKAP_CLIENT_ONLY", "").split(",")
        held = {n: os.environ[n] for n in names if n and n in os.environ}
        return parse_env_vars({**os.environ, **held}, self.case_sensitive, self.env_ignore_empty,
                              self.env_parse_none_str)

    EnvSettingsSource._load_env_vars = _load_env_vars
    import strix.config
    import strix.config.loader

    strix.config.persist_current = strix.config.loader.persist_current = lambda: None


# Has each MCP server Strix would start as a program checked first.
def checked_servers() -> None:
    from risk_client import ask
    from strix.tools.mcp import client

    real = client._QuietMCPServerStdio.create_streams

    def create_streams(self):
        line = shlex.join([self.params.command, *(self.params.args or [])])
        allowed, reason = ask(line, os.environ.get("HASKAP_STRIX_FOLDER") or os.getcwd())
        if not allowed:
            print(f"The MCP server {self.name} was not started: Haskap's safety check did not allow "
                  f"{line!r}: {reason}", file=sys.stderr)
            raise PermissionError(f"Haskap's safety check did not allow this server: {reason}")
        # (A relative path in it is the working copy's.)
        self.params.cwd = self.params.cwd or os.environ.get("HASKAP_STRIX_FOLDER")
        return real(self)

    client._QuietMCPServerStdio.create_streams = create_streams


# Notes which of the runs in ./strix_runs/ is this one's, as Strix names it.
def noted_run() -> None:
    import strix.interface.scan_setup as setup

    real = setup.prepare_run

    def prepare_run(args):
        try:
            return real(args)
        finally:
            if getattr(args, "run_name", None):
                with open(os.environ["HASKAP_STRIX_RUN"], "w", encoding="utf-8") as f:
                    f.write(args.run_name)

    # (In each module of its that has it already; one loaded later takes it from scan_setup.)
    for module in list(sys.modules.values()):
        if getattr(module, "__name__", "").startswith("strix.") and getattr(module, "prepare_run", None) is real:
            module.prepare_run = prepare_run


# Lets the browser that opens the viewer's page in: only the run's live preview reaches it.
def open_viewer() -> None:
    from strix.interface.viewer import cli, server

    real = server.serve

    def serve(*args, **kwargs):
        httpd, url, token = real(*args, **kwargs)
        handler = httpd.RequestHandlerClass

        class Opened(handler):
            def do_GET(self):
                if self.path in ("/", "/index.html") and not self._has_session():
                    self.send_response(302)
                    self.send_header("Location", server.authorized_url("", token))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                super().do_GET()

        httpd.RequestHandlerClass = Opened
        return httpd, url, token

    server.serve = cli.serve = serve


def main(args: list[str]) -> None:
    guarded()
    if args[:1] == ["view"]:
        open_viewer()
    else:
        checked_servers()
        noted_run()
    # (By its full name: the package gives its `main` function under the module's own name.)
    from strix.interface.main import main as strix

    sys.argv = ["strix", *args]
    strix()


if __name__ == "__main__":
    main(sys.argv[1:])
