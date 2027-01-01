# harness/host/live_driving.py
# Purpose: Where a run and Haskap meet while Haskap drives it live:
#   after each step of the plan the run waits a moment for Haskap to look at what came of it, then
#   goes on, or stops for its plan to be changed. A step of a route that runs beside others is
#   looked at the same way, while the others go on, and its route's plan is changed without
#   stopping them. The run's half (wait) and Haskap's (waiting, claim,
#   answer), in files of the run's folder, and the record of what Haskap decided (log, rows).
# Used by: harness.host.graph and harness.host.routes (wait, take_route), harness.haskap_agents.driving (Haskap's half),
#   harness.ui.run_changes (reroute), harness.ui.host_runs (rows, on the run's page),
#   tests/host/test_live_driving.py.
#
# Files, in <run>/host/driving/:
#   <n>.json          a step ended and the run waits: {"n", "at", "type", "status", "outcome",
#                     "next", "trail", "asked"}, and for a step of a route "route" (its title),
#                     "path" ([its routes node, its id]) and "patch" (what the route changed)
#   <n>.claimed       Haskap is looking at it
#   <n>.asked         the person is asked about a change to its route: it waits as long as they take
#   <n>.answer.json   its answer: {"go": "on" | "pause" | "change" (its route's plan was changed)}
#   log.jsonl         what it decided, a line each: {"ts", "at", "kind" (on | note | plan | stop |
#                     limit | late), "words", ...}
#   route.json        {"after", "to"}: a changed plan goes on at ``to``; taken when the run resumes
#   route-<after>.json   the same in a route, taken as it goes on
#
# Nobody there to look (Haskap's window closed) never holds a run: unclaimed for CLAIM_SECONDS, or
# unanswered for ANSWER_SECONDS, it goes on as planned, and the record says so. A pause or a stop the
# person asks for ends the wait at once.

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path

from harness.platform import native
from harness.runtime import damaged

# (harness/platform/shared/native/src/host/runs.rs)
_runs = native.part("runs")
FOLDER = Path("host") / "driving"
CLAIM_SECONDS = 20.0
# (Once nobody came, the steps after it wait only this long.)
ALONE_SECONDS = 3.0
ANSWER_SECONDS = 900.0
POLL_SECONDS = 0.25
_MU = threading.Lock()
_last = 0


# Returns: A number no other step of a run waits with: steps of routes are waited for side by side,
#   where how many have run tells none apart.
def number() -> int:
    global _last
    with _MU:
        _last = max(_last + 1, time.time_ns() // 1000)
        return _last


def _dir(run_dir: Path) -> Path:
    return Path(run_dir) / FOLDER


def _read(path: Path) -> dict | None:
    from harness.host import run_files

    doc = run_files.read_json(path)
    return doc if isinstance(doc, dict) else None


def _write(path: Path, doc: dict) -> None:
    from harness.host import run_files

    path.parent.mkdir(parents=True, exist_ok=True)
    run_files.write_json(path, doc)


# ---------------------------------------------------------------- the run's half

# Waits for Haskap to look at the step ``ask`` describes ({"n", "at", "type", "status", "outcome",
#   "next", "trail"}); ``cut()`` says the person asked for a pause meanwhile.
# Returns: "on" to go on as planned, "pause" to stop for the plan to be changed, "change" when
#   the plan of the step's route was changed (take_route says where it goes on), or "cut" when the
#   person's pause ended the wait.
def wait(run_dir: Path, ask: dict, cut=lambda: False) -> str:
    d, n = _dir(run_dir), int(ask["n"])
    began = time.monotonic()
    before = rows(run_dir)
    alone = bool(before) and before[-1].get("kind") == "late" and bool(before[-1].get("alone"))
    _write(d / f"{n}.json", {**ask, "asked": time.time()})
    try:
        while True:
            got = _read(d / f"{n}.answer.json")
            if got is not None:
                return got["go"] if got.get("go") in ("pause", "change") else "on"
            if cut():
                return "cut"
            if (d / f"{n}.asked").exists():
                time.sleep(POLL_SECONDS)
                continue
            took = time.monotonic() - began
            claimed = (d / f"{n}.claimed").exists()
            if took > (ANSWER_SECONDS if claimed else ALONE_SECONDS if alone else CLAIM_SECONDS):
                log(run_dir, {"at": ask["at"], "kind": "late", "words": "", "alone": not claimed})
                return "on"
            time.sleep(POLL_SECONDS)
    finally:
        with contextlib.suppress(OSError):
            (d / f"{n}.json").unlink()


def _route_file(run_dir: Path, after: str) -> Path:
    return _dir(run_dir) / (f"route-{after}.json" if after else "route.json")


# Returns: Where a changed plan goes on ({"after", "to"}), once; None when it was not changed. In a
#   route, ``after`` is the step it ran last.
def take_route(run_dir: Path, after: str = "") -> dict | None:
    p = _route_file(run_dir, after)
    got = _read(p)
    with contextlib.suppress(OSError):
        p.unlink()
    return got if got and got.get("after") and got.get("to") else None


# ---------------------------------------------------------------- Haskap's half

# Returns: The folders in ``root`` (the host runs) of the driven runs a process is running now.
def running(root: Path) -> list[Path]:
    return [p for p in _runs.having(root, "live.json") if (_read(p / "host" / "run.json") or {}).get("live")]


# Returns: The folders in ``root`` of the runs that stopped for their plan to be changed.
def stopped_for_a_change(root: Path) -> list[Path]:
    out = []
    for p in _runs.having(root, "proposals.json"):
        st = _read(p / "host" / "status.json") or {}
        if st.get("status") == "paused" and st.get("reason") == "plan":
            out.append(p)
    return out


# Returns: The step run ``run_dir`` waits for Haskap to look at, not claimed yet, or None.
def waiting(run_dir: Path) -> dict | None:
    d = _dir(run_dir)
    if not d.is_dir():
        return None
    for p in sorted(d.glob("[0-9]*.json"), reverse=True):
        if p.name.endswith(".answer.json"):
            continue
        got = _read(p)
        if got is not None and not (d / f"{got.get('n')}.claimed").exists():
            return got
    return None


# Returns: The steps run ``run_dir`` waits at that Haskap is looking at now.
def looks(run_dir: Path) -> list[str]:
    d = _dir(run_dir)
    return [str((_read(p) or {}).get("at") or "") for p in sorted(d.glob("[0-9]*.json"))
            if not p.name.endswith(".answer.json") and (d / f"{p.stem}.claimed").exists()
            and not (d / f"{p.stem}.asked").exists()] if d.is_dir() else []


# Returns: Whether run ``run_dir`` waits at a step Haskap is looking at now.
def looking(run_dir: Path) -> bool:
    return bool(looks(run_dir))


# Takes step ``n`` to look at. Returns: False when it was taken already.
def claim(run_dir: Path, n: int) -> bool:
    try:
        with open(_dir(run_dir) / f"{int(n)}.claimed", "x", encoding="utf-8"):
            return True
    except OSError:
        return False


# Has step ``n`` wait until the person has answered what is asked about its route.
def held(run_dir: Path, n: int) -> None:
    (_dir(run_dir) / f"{int(n)}.asked").touch()


# Lets the run go on from step ``n`` ("on"; "change": on its route's new plan), or stop there for
#   its plan to be changed ("pause").
def answer(run_dir: Path, n: int, go: str) -> None:
    _write(_dir(run_dir) / f"{int(n)}.answer.json", {"go": go if go in ("pause", "change") else "on"})


# Has the run go on at ``to`` (after ``after``) when it resumes; with ``route``, the route whose
#   step ``after`` is, as soon as it goes on.
def reroute(run_dir: Path, after: str, to: str, *, route: bool = False) -> None:
    _write(_route_file(run_dir, after if route else ""), {"after": after, "to": to})


# Records what Haskap decided (the module header's log.jsonl).
def log(run_dir: Path, row: dict) -> None:
    from harness.record import jsonl

    p = _dir(run_dir) / "log.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    jsonl.append(p, {"ts": round(time.time(), 3), **row})


# Returns: What Haskap decided in run ``run_dir``, oldest first ([] when it drove nothing).
def rows(run_dir: Path) -> list[dict]:
    try:
        lines = (_dir(run_dir) / "log.jsonl").read_bytes().split(b"\n")
    except OSError:
        return []
    out = []
    for k, ln in enumerate(lines, 1):
        if not ln.strip():
            continue
        try:
            d = json.loads(ln)
        except (ValueError, RecursionError) as why:
            # (The last line may still be being written.)
            if k < len(lines):
                damaged.left_out(why)
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


__all__ = ("answer", "claim", "held", "log", "looking", "looks", "number", "reroute", "rows", "take_route", "wait", "waiting")
