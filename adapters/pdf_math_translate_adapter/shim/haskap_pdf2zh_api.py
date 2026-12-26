# adapters/pdf_math_translate_adapter/shim/haskap_pdf2zh_api.py
# Purpose: Serves PDFMathTranslate's HTTP API as its docs start it (docs/APIS.md: "pdf2zh
#   --flask" and "pdf2zh --celery worker", its backend extra): its Flask app on loopback port
#   11008 and the Celery worker that runs each translation it is given, both its own command
#   line, unmodified, on the pinned installation. Their queue is Celery's own file-system
#   transport in ``queue`` (its CELERY_BROKER "filesystem://", set by the runner, in place of
#   the Redis server its default names): messages written to data_out/ and read from data_in/,
#   one folder here (data_out a link to data_in, a junction on Windows), so what the API sends
#   the worker reads; its
#   results in Celery's file-system result backend (CELERY_RESULT, a file:// folder). Both are
#   stopped together, and it exits 0 when it is stopped. Each translation it makes is kept in
#   OUT as it is finished (<task id>-mono.pdf and <task id>-dual.pdf, read from its results), so
#   a run that is stopped keeps them. On Windows the worker is Celery's own command for the same
#   app (celery --app pdf2zh.backend:celery_app worker, what `pdf2zh --celery worker` runs) with
#   its solo pool: its default prefork pool does not run on Windows.
# Used by: adapters/pdf_math_translate_adapter/runner.py (the api entry point), run with the
#   installation's Python: python haskap_pdf2zh_api.py QUEUE OUT.

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    queue = Path(argv[1])
    (queue / "data_in").mkdir(parents=True, exist_ok=True)
    (queue / "control").mkdir(exist_ok=True)
    if not (queue / "data_out").exists():
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str((queue / "data_in").resolve()), str(queue / "data_out"))
        else:
            (queue / "data_out").symlink_to("data_in")
    own = [sys.executable, "-m", "pdf2zh.pdf2zh"]
    if sys.platform == "win32":
        worker = subprocess.Popen([sys.executable, "-m", "celery", "--app",
                                   "pdf2zh.backend:celery_app", "worker", "--pool", "solo"],
                                  cwd=queue)
    else:
        # (Its worker translates: it says each of its steps as it begins.)
        steps = str(Path(__file__).resolve().with_name("haskap_pdf2zh_steps.py"))
        worker = subprocess.Popen([sys.executable, steps, "--celery", "worker"], cwd=queue)
    api = subprocess.Popen([*own, "--flask"], cwd=queue)
    signalled = []

    def stop(*_a) -> None:
        for p in (api, worker):
            if p.poll() is None:
                p.terminate()

    def on_signal(*_a) -> None:
        signalled.append(True)
        stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    results = Path(os.environ.get("CELERY_RESULT", "").removeprefix("file://") or queue)
    kept: set[str] = set()
    while api.poll() is None and worker.poll() is None:
        keep(results, Path(argv[2]), kept)
        time.sleep(1)
    ended = api if api.poll() is not None else worker
    stop()
    for p in (api, worker):
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
    keep(results, Path(argv[2]), kept)
    if signalled:
        return 0
    print(f"pdf2zh's {'API' if ended is api else 'worker'} ended with status "
          f"{ended.returncode}", file=sys.stderr)
    return 1

# Writes each successful translation in Celery's file-system result backend ``results`` (its
# celery-task-meta-<id> files, decoded by Celery's own serializer) into ``out`` as
# <id>-mono.pdf and <id>-dual.pdf, once each (``kept``: the result files done).
def keep(results: Path, out: Path, kept: set[str]) -> None:
    from kombu.serialization import loads

    for meta in sorted(results.glob("celery-task-meta-*")):
        if meta.name in kept:
            continue
        try:
            doc = loads(meta.read_bytes(), "application/json", "utf-8")
        except Exception:  # noqa: BLE001, S112 - a result it cannot read is left out
            continue
        got = doc.get("result") if isinstance(doc, dict) else None
        if doc.get("status") in ("FAILURE", "REVOKED"):
            kept.add(meta.name)
        if doc.get("status") != "SUCCESS" or not isinstance(got, (list, tuple)) or len(got) != 2:
            continue
        kept.add(meta.name)
        task = meta.name.removeprefix("celery-task-meta-")
        out.mkdir(parents=True, exist_ok=True)
        for name, pdf in zip(("mono", "dual"), got):
            if isinstance(pdf, bytes) and pdf[:5] == b"%PDF-":
                (out / f"{task}-{name}.pdf").write_bytes(pdf)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
