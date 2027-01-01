# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_review.py
# Purpose: "Review this change" with Ralph Orchestrator, unmodified: gives its reviewers the
#   change, runs its loop (`ralph run`, its documented headless command, on the hat
#   collection adapters/ralph_orchestrator_adapter/runner.py wrote), and checks what the
#   loop left. In the review folder (Ralph's workspace, in the run's scratch):
#   * change.diff: the diff given, else the working copy's uncommitted changes (untracked
#     files included), else its last commit; read with git under settings that run nothing
#     of the reviewed repository's own (its filter drivers, external diff and text
#     conversion commands, file system monitor are off);
#   * working-copy: a link to the working copy (on Windows a junction, made by the runner
#     before the jail: a sandboxed process may make a mount point only to a folder it may
#     write), which its jail binds read-only;
#   * PROMPT.md: the objective, the task and what the change is.
#   Then the loop: each reviewer hat writes .ralph/review/<id>.json and .md, the coordinator
#   .ralph/review/verdict.json and report.md. The coordinated verdict is checked (accept,
#   revise or reject; its findings each with a severity and a summary) and written to
#   OUT/verdict.json, with each reviewer's own verdict and what each of Ralph's iterations
#   reported (its agent, model requests, tokens), and the report to OUT/report.md.
# Used by: adapters/ralph_orchestrator_adapter/runner.py (run inside the entry's jail with
#   the system Python: python3 -I haskap_ralph_review.py ...).
#
# Exit codes: 0 a valid verdict is in OUT; 2 the loop ended without one; 1 anything else.
# Its record (why it failed, Ralph's exit status) is RECORD.

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import threading
from pathlib import Path

# Haskap's in-jail helpers, beside every adapter's own; and this folder's own.
sys.path += [str(Path(__file__).resolve().parents[2] / "_shared" / "injail"),
             str(Path(__file__).resolve().parent)]
import limit_watch
from haskap_ralph_build import say_iterations

VERDICTS = ("accept", "revise", "reject")
SEVERITIES = ("critical", "major", "minor")
# Git with nothing of the user's or the system's configuration, never waiting for a person,
# taking no lock in the (read-only) repository.
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat"}
# The most of a diff the reviewers are given (the rest is cut, and the cut is said).
MAX_DIFF = 2_000_000


# Returns: git's output for ARGS in REPO under SAFE settings, and its exit status.
def _git(repo: Path, safe: list[str], *args: str) -> tuple[str, int]:
    # (Read as bytes: as text, a lone carriage return in a file would become a line of the patch without a mark.)
    out = subprocess.run(["git", "-C", str(repo), *safe, *args], capture_output=True,
                         env={**os.environ, **GIT_ENV}, stdin=subprocess.DEVNULL, check=False)
    return out.stdout.decode("utf-8", "replace"), out.returncode


# Returns: The -c settings that keep git from running any program the repository at REPO
#   configures while it diffs: every filter driver it names emptied and not required, its
#   file system monitor off, and the repository trusted whoever owns it (it is read only).
def safe_settings(repo: Path) -> list[str]:
    safe = ["-c", "core.fsmonitor=false", "-c", "safe.directory=*",
            "-c", "core.attributesFile=/dev/null"]
    listed, _ = _git(repo, safe, "config", "-z", "--get-regexp", r"^filter\.")
    for row in listed.split("\0"):
        key = row.split("\n", 1)[0]
        m = re.fullmatch(r"filter\.(.+)\.(clean|smudge|process|required)", key)
        if m:
            name = m.group(1)
            safe += ["-c", f"filter.{name}.clean=", "-c", f"filter.{name}.smudge=",
                     "-c", f"filter.{name}.process=", "-c", f"filter.{name}.required=false"]
    return safe


# Returns: (the diff of WORKSPACE's change, where it came from): its uncommitted changes
#   against HEAD with every untracked file as added, else its last commit; ("", "none")
#   when it is not a git working copy or has no commit.
def workspace_change(workspace: Path) -> tuple[str, str]:
    if not (workspace / ".git").exists():
        return "", "none"
    safe = safe_settings(workspace)
    flags = ["--no-ext-diff", "--no-textconv", "--no-color"]
    head, code = _git(workspace, safe, "rev-parse", "--verify", "-q", "HEAD")
    if code != 0 or not head.strip():
        return "", "none"
    parts = [_git(workspace, safe, "diff", *flags, "HEAD", "--")[0]]
    untracked, _ = _git(workspace, safe, "ls-files", "-z", "--others", "--exclude-standard")
    for name in filter(None, untracked.split("\0")):
        # An untracked file as added (exit 1: the files differ).
        parts.append(_git(workspace, safe, "diff", *flags, "--no-index", "--",
                          "/dev/null", name)[0])
    text = "".join(parts)
    if text.strip():
        return text, "the working copy's uncommitted changes"
    shown, _ = _git(workspace, safe, "show", *flags, "--format=commit %H%n%n%B", "HEAD")
    return shown, "the working copy's last commit"


# Makes LINK lead to folder TARGET: a symbolic link; on Windows a junction (a symbolic link
# there needs a privilege that no jail has).
def link_folder(target: Path, link: Path) -> None:
    if sys.platform == "win32":
        junction(target, link)
    else:
        link.symlink_to(target, target_is_directory=True)


# Makes LINK, a new folder, a junction (a mount point) leading to folder TARGET, by the file
# system's own call (FSCTL_SET_REPARSE_POINT), which a mount point needs no privilege for:
# Python's _winapi.CreateJunction first turns on a privilege (SeRestorePrivilege) that a
# jail's token cannot, and fails there. LINK is not left behind when it fails.
def junction(target: Path, link: Path) -> None:
    import ctypes
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD,
                              w.HANDLE)
    k.DeviceIoControl.argtypes = (w.HANDLE, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
                                  w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p)
    k.CloseHandle.argtypes = (w.HANDLE,)
    full = os.path.abspath(target)
    # The reparse data of a mount point: its NT name, then the name it shows.
    sub, shown = ("\\??\\" + full).encode("utf-16-le"), full.encode("utf-16-le")
    data = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(shown)) + sub + b"\0\0" + shown \
        + b"\0\0"
    buf = struct.pack("<IHH", 0xA0000003, len(data), 0) + data  # IO_REPARSE_TAG_MOUNT_POINT
    os.mkdir(link)
    try:
        # GENERIC_WRITE, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        h = k.CreateFileW(str(link), 0x40000000, 0, None, 3, 0x02000000 | 0x00200000, None)
        if h in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            done = w.DWORD()
            if not k.DeviceIoControl(h, 0x000900A4, buf, len(buf), None, 0, ctypes.byref(done),
                                     None):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k.CloseHandle(h)
    except BaseException:
        os.rmdir(link)
        raise


# Returns: The diff at DIFF: the file itself, or a folder's .diff and .patch files in order.
def given_change(diff: Path) -> str:
    if diff.is_file():
        return diff.read_text(encoding="utf-8", errors="replace")
    files = sorted(p for p in diff.rglob("*") if p.is_file() and p.suffix in (".diff", ".patch"))
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in files)


# Returns: The files a diff touches.
def files_of(diff: str) -> list[str]:
    names = re.findall(r"^diff --git a/(\S+) b/(\S+)", diff, re.MULTILINE)
    return sorted({b if b != "dev/null" else a for a, b in names}
                  | set(re.findall(r"^\+\+\+ b/(\S+)", diff, re.MULTILINE)))


# Returns: The text of the file at PATH, "" for none.
def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[:100_000]
    except OSError:
        return ""


# Returns: The object in the JSON file at PATH, or None.
def _json(path: Path) -> dict | None:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


# Returns: FINDINGS (a reviewer's or the coordinator's) as a list of findings, each with a
#   severity of SEVERITIES (an unknown one read as minor), a summary, and where it is.
def findings_of(findings) -> list[dict]:
    out = []
    for f in findings if isinstance(findings, list) else []:
        if not isinstance(f, dict) or not str(f.get("summary") or "").strip():
            continue
        sev = str(f.get("severity") or "").strip().lower()
        line = f.get("line")
        row = {"severity": sev if sev in SEVERITIES else "minor",
               "file": str(f.get("file") or ""),
               "line": line if isinstance(line, int) and not isinstance(line, bool) else None,
               "summary": str(f["summary"]).strip()}
        if isinstance(f.get("reviewers"), list):
            row["reviewers"] = [str(r) for r in f["reviewers"]]
        out.append(row)
    return out


# Returns: (the verdict at PATH checked and made plain, "") or (None, why it is not one).
def checked_verdict(path: Path) -> tuple[dict | None, str]:
    got = _json(path)
    if got is None:
        return None, "the coordinator left no verdict (.ralph/review/verdict.json) as JSON"
    verdict = str(got.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        return None, f"the coordinator's verdict {got.get('verdict')!r} is not one of " \
                     + ", ".join(VERDICTS)
    return {"verdict": verdict, "summary": str(got.get("summary") or "").strip(),
            "findings": findings_of(got.get("findings"))}, ""


# Returns: What each of Ralph's iterations reported (its agent, model requests, tokens,
#   cost), from its events files in RALPH_DIR.
def iterations(ralph_dir: Path) -> list[dict]:
    rows = []
    for events in sorted(ralph_dir.glob("events-*.jsonl")):
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
                if e.get("topic") != "iteration.summary":
                    continue
                p = json.loads(e.get("payload") or "{}")
            except (ValueError, AttributeError):
                continue
            rows.append({"iteration": e.get("iteration"), "backend": p.get("backend"),
                         **{k: p[k] for k in ("num_turns", "input_tokens", "output_tokens",
                                              "cost_usd", "duration_ms") if k in p}})
    return rows


# Returns: The report the coordinator wrote at PATH, or one made from VERDICT (said so).
def report_text(path: Path, verdict: dict) -> str:
    try:
        text = path.read_text(encoding="utf-8")
        if text.strip():
            return text
    except OSError:
        pass
    lines = ["# Review", "", f"**Verdict:** {verdict['verdict']}", "", verdict["summary"], "",
             "## Findings", ""]
    for f in verdict["findings"]:
        where = f"{f['file']}:{f['line']}" if f["line"] else f["file"]
        lines.append(f"- **{f['severity']}** {where}: {f['summary']}")
    lines += ["", "_The coordinator wrote no report; this one is made from its verdict._"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ralph", required=True)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--task", required=True, type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--review", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--record", required=True, type=Path)
    ap.add_argument("--diff", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=3500)
    ap.add_argument("--meter", default="")
    args = ap.parse_args(argv)

    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    record: dict = {"exit": None}
    status = 1
    try:
        review = args.review
        (review / ".ralph" / "review").mkdir(parents=True, exist_ok=True)
        if args.diff is not None:
            diff, source = given_change(args.diff), "the diff given"
        else:
            diff, source = workspace_change(args.workspace)
        files = files_of(diff)
        if len(diff) > MAX_DIFF:
            diff = diff[:MAX_DIFF] + "\n[... the rest of the diff is cut here ...]\n"
        (review / "change.diff").write_text(diff, encoding="utf-8", newline="")
        link = review / "working-copy"
        if not os.path.lexists(link):
            link_folder(args.workspace.resolve(), link)
        record["change"] = {"source": source, "files": files}
        what = (f"The change ({source}) is in `change.diff`, touching "
                f"{len(files)} files: {', '.join(files[:40])}" if diff.strip() else
                "There is no diff: review the working copy in `working-copy/` as a whole.")
        prompt = review / "PROMPT.md"
        prompt.write_text(
            "# Review this change\n\nWhat the change is for:\n\n"
            + args.task.read_text(encoding="utf-8").strip() + "\n\n" + what + "\n\n"
            "Its paths are relative to the working copy in `working-copy/` "
            f"({args.workspace}), which is read-only.\n", encoding="utf-8")
        log = args.record.with_name("ralph.log")
        with open(log, "wb") as out:
            ended = threading.Event()
            teller = threading.Thread(target=say_iterations, args=(log, ended), daemon=True)
            teller.start()
            try:
                record["exit"], limited = limit_watch.run(
                    [args.ralph, "run", "-c", str(args.config), "-a", "--skip-preflight",
                     "-P", str(prompt)], args.meter, args.timeout, cwd=review,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            finally:
                ended.set()
                teller.join(timeout=5)
        ralph_dir = review / ".ralph"
        record["iterations"] = iterations(ralph_dir)
        reviewers = []
        for r in plan["reviewers"]:
            own = _json(ralph_dir / "review" / f"{r['id']}.json") or {}
            v = str(own.get("verdict") or "").strip().lower()
            reviewers.append({"id": r["id"], "lens": r["lens"].split(":")[0],
                              "agent": r["host"], "model": r["model"],
                              "connection": r.get("connection") or "",
                              "verdict": v if v in VERDICTS else None,
                              "findings": len(findings_of(own.get("findings")))})
        verdict, why = checked_verdict(ralph_dir / "review" / "verdict.json")
        if verdict is None:
            tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
            record["why"] = limited or (f"{why}; Ralph exited with {record['exit']}"
                                        + (f" ({' / '.join(tail)[:400]})" if tail else ""))
            status = 2
            if limited:
                # The reviews written by then, kept as they are.
                args.out.mkdir(parents=True, exist_ok=True)
                kept = [f"## {r['lens']} ({r['agent']})\n\n" + text for r in reviewers
                        if (text := _text(ralph_dir / "review" / f"{r['id']}.md"))]
                (args.out / "report.md").write_text(
                    f"# Review, stopped early\n\n{limited[:1].upper()}{limited[1:]}. No verdict was coordinated.\n\n"
                    + ("\n\n".join(kept) or "No review was written by then.") + "\n",
                    encoding="utf-8")
        else:
            c = plan["coordinator"]
            verdict.update({
                "reviewers": reviewers,
                "coordinator": {"agent": c["host"], "model": c["model"],
                                "connection": c.get("connection") or ""},
                # A reviewer stricter than the coordinated verdict.
                "dissent": [r["id"] for r in reviewers if r["verdict"] and
                            VERDICTS.index(r["verdict"]) > VERDICTS.index(verdict["verdict"])],
                "change": record["change"],
                "loop": {"ralph_exit": record["exit"], "iterations": record["iterations"]}})
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / "verdict.json").write_text(json.dumps(verdict, indent=2),
                                                   encoding="utf-8")
            (args.out / "report.md").write_text(
                report_text(ralph_dir / "review" / "report.md", verdict), encoding="utf-8")
            record["verdict"] = verdict["verdict"]
            status = 0
    except Exception as exc:
        record["why"] = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        args.record.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps({k: record.get(k) for k in ("exit", "verdict", "why") if k in record}))
    return status


if __name__ == "__main__":
    sys.exit(main())
