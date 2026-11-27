# adapters/ai_scientist_v3_adapter/shim/haskap_agsci_inspect.py
# Purpose: Serves AI-Scientist-v3's run inspector (`agsci inspect start`: its own backend,
#   apps/run_inspector/backend's create_app, serving its API and its built frontend, as its
#   apps/run_inspector/launcher.py does) on loopback in the jail, for the person to open in their
#   browser while the run lasts (manifest sandbox.preview). Its frontend is the one Haskap built
#   at install from the pinned source (install.node_builds: <installation>/inspector/dist), as
#   `agsci inspect build` would; the results it shows are the folder given (an earlier run's
#   outputs, or several). Upstream is imported unchanged from the pinned source.
# Used by: adapters/ai_scientist_v3_adapter/runner.py (the "inspect" entry point; this folder is
#   on PYTHONPATH inside the jail, run as ``python -m haskap_agsci_inspect``).
#   Runs under the entry's own Python.

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Serve AI-Scientist-v3's run inspector.")
    ap.add_argument("--source", required=True, type=Path, help="its pinned source")
    ap.add_argument("--results", required=True, type=Path, help="the results it shows")
    ap.add_argument("--dist", required=True, type=Path, help="its built frontend")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    if not (args.dist / "index.html").is_file():
        print(f"its built frontend is not at {args.dist}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(args.source))
    import uvicorn
    from apps.run_inspector.backend.app import create_app

    # Its launcher's own defaults (its AgentLens address among them).
    app = create_app(results_root=args.results.resolve(), frontend_dist=args.dist.resolve(),
                     agentlens_base_url="http://127.0.0.1:8787")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "inspector.json").write_text(json.dumps(
        {"port": args.port, "results": str(args.results), "state": "served"}), encoding="utf-8")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
