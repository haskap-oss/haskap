# adapters/gptr_mcp_adapter/shim/haskap_gptr_mcp.py
# Purpose: GPT Researcher MCP's own server (server.py of catalog_upstream/gptr-mcp, unmodified)
#   served over stdio inside its host's jail, as its README's "mcp run server.py" starts it: its
#   folder first on the import path, server.py imported, and its FastMCP server (``mcp``) run
#   on stdio. Its tools (conduct_research, write_report, get_research_sources,
#   get_research_context), its research:// resource and its research_query prompt are its own.
#   From its host's jail it is given only what GPT Researcher reads from its environment: its
#   OpenAI route under its own names (a route variable the host's own client reads too reaches
#   the host only as HASKAP_TOOL__<name>, harness.entries.run.with_routes; given its own name
#   here, as the host's shell gives it to each command), none of its host's own grant (the
#   variables HASKAP_CLIENT_ONLY names are removed first), its Tavily key from the person's
#   account (TAVILY_API_KEY, put in the host's jail by Haskap), and NLTK's data folder in its
#   HOME (nothing is downloaded there: the jail reaches no NLTK host). And its stdout is the MCP
#   protocol's alone, as an MCP server's stdio must be: what GPT Researcher prints there itself
#   (each report as its model streams it, its scraper's name) is written to stderr instead,
#   beside its logging, while the protocol is written to the real stdout (mcp's stdio_server
#   writes to sys.stdout.buffer). Nothing else is changed.
# Used by: the gptr-mcp skill pack's MCP server (its manifest pack.mcp, started by its host
#   agent: harness.entries.packs.mcp_servers), tests/entries/test_gptr_mcp_adapter.py.
#
#   haskap_gptr_mcp.py SOURCE
#
# SOURCE is the pinned upstream copy. Run by its environment's Python with -I; standard library
# only until server.py is imported. stdout is the MCP protocol (its logging is on stderr).

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

PREFIX = "HASKAP_TOOL__"


# sys.stdout for the server: text printed goes to stderr; its buffer (where mcp's stdio
# transport writes the protocol) is the real stdout's.
class _PrintsToStderr:

    def __init__(self, real) -> None:
        self.buffer = real.buffer

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name: str):
        return getattr(sys.stderr, name)


# Names tiktoken's encodings in LiteLLM's wheel (TIKTOKEN_CACHE_DIR) where its environment has
# them, when the folder its manifest names is not there: the manifest names Linux's and macOS's
# lib/python3.12/site-packages, and Windows keeps them in Lib\site-packages. Nothing imported.
def tiktoken_cache() -> None:
    if Path(os.environ.get("TIKTOKEN_CACHE_DIR") or "").is_dir():
        return
    spec = importlib.util.find_spec("litellm")
    if spec is None or not spec.origin:
        return
    found = Path(spec.origin).parent / "litellm_core_utils" / "tokenizers"
    if found.is_dir():
        os.environ["TIKTOKEN_CACHE_DIR"] = str(found)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not (Path(argv[1]) / "server.py").is_file():
        print("usage: haskap_gptr_mcp.py SOURCE (gptr-mcp's pinned source)", file=sys.stderr)
        return 2
    for name in os.environ.pop("HASKAP_CLIENT_ONLY", "").split(","):
        if name.strip():
            os.environ.pop(name.strip(), None)
    for key in [k for k in os.environ if k.startswith(PREFIX)]:
        value = os.environ.pop(key)
        if key[len(PREFIX):]:
            os.environ[key[len(PREFIX):]] = value
    home = Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or "/tmp")
    os.environ.setdefault("NLTK_DATA", str(home / ".cache" / "nltk_data"))
    tiktoken_cache()
    # As mcp's own `mcp run server.py` imports it: its folder first, then the file.
    source = Path(argv[1]).resolve()
    sys.path.insert(0, str(source))
    sys.stdout = _PrintsToStderr(sys.__stdout__)
    spec = importlib.util.spec_from_file_location("server", source / "server.py")
    server = importlib.util.module_from_spec(spec)
    sys.modules["server"] = server
    spec.loader.exec_module(server)
    server.mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
