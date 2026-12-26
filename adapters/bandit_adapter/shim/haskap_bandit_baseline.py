# adapters/bandit_adapter/shim/haskap_bandit_baseline.py
# Purpose: Runs inside Bandit's jail (with the system's python3, standard library only) for its
#   "baseline" entry point: Bandit's own bandit-baseline (bandit/cli/baseline.py, its baseline
#   extra, GitPython), unmodified, on a clone of the working copy in the scratch, so its two
#   `git reset --hard` (the parent commit, then back) and its report in the folder it starts
#   in touch nothing of the person's. As upstream does, it is refused for a working copy with
#   uncommitted changes to its tracked files (GitPython's is_dirty, checked here on the working
#   copy itself, as the clone has none); the clone holds the working copy's commits, so it
#   compares HEAD with HEAD's parent. `bandit` and `git` are on its PATH (a bandit command of
#   the run's own, running Bandit's pinned source with its locked dependencies).
#   For each report asked (json first: the findings are made from it), bandit-baseline is run
#   with that -f, and the bandit_baseline_result.<format> it writes is moved to its place; then
#   Bandit's SARIF of the current commit, every issue, is written for the runner to keep to
#   the issues that report gives (adapters/bandit_adapter/runner.py, _baseline_findings).
# Used by: adapters/bandit_adapter/runner.py (the launch of its baseline entry point).
#
#   python3 -I haskap_bandit_baseline.py --workspace WS --clone DEST --python PY --bin DIR
#       --git GIT --report FORMAT=PATH [--report ...] --sarif PATH -- BANDIT_ARGS ...
#
# Exit codes: the first bandit-baseline run's own status (0 nothing new, 1 new issues, 2 an
#   error of its own), unless it ran and a later run did not, then that run's status; 2 when
#   the working copy is not a git repository or has uncommitted changes, or the clone fails.

from __future__ import annotations

import os
import shutil
import subprocess
import sys

RAN = (0, 1)


# How bandit-baseline is started: as its module; on Windows with its one call of the program
#   "bandit" made as `python -m bandit`, since Windows starts only a program file by name (the
#   shell script written beside it elsewhere is not one).
BASELINE = (["-c", ("import subprocess, sys\n"
             "real = subprocess.check_output\n"
             "def run(cmd, *a, **k):\n"
             "    if cmd and cmd[0] == 'bandit':\n"
             "        cmd = [sys.executable, '-m', 'bandit', *cmd[1:]]\n"
             "    return real(cmd, *a, **k)\n"
             "subprocess.check_output = run\n"
             "sys.argv[0] = 'bandit-baseline'\n"
             "from bandit.cli.baseline import main\n"
             "sys.exit(main())\n")]
            if sys.platform == "win32" else ["-m", "bandit.cli.baseline"])


def _git(git: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([git, *args], check=False, capture_output=True, text=True)


# Returns: Its exit code (above).
def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: haskap_bandit_baseline.py --workspace WS ... -- BANDIT_ARGS ...",
              file=sys.stderr)
        return 2
    opts, args = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    got: dict[str, str] = {}
    reports: list[tuple[str, str]] = []
    for flag, value in zip(opts[::2], opts[1::2], strict=False):
        if flag == "--report" and "=" in value:
            fmt, path = value.split("=", 1)
            reports.append((fmt, path))
        elif flag in ("--workspace", "--clone", "--python", "--bin", "--git", "--sarif"):
            got[flag[2:]] = value
        else:
            print(f"haskap_bandit_baseline.py: unknown option {flag!r}", file=sys.stderr)
            return 2
    if len(got) != 6 or not reports or len(opts) % 2:
        print("haskap_bandit_baseline.py: an option is missing", file=sys.stderr)
        return 2
    ws, dest, git = got["workspace"], got["clone"], got["git"]
    if _git(git, "-C", ws, "rev-parse", "--git-dir").returncode != 0:
        print("Bandit baseline must be called from a git project root: the working copy is "
              "not a git repository", file=sys.stderr)
        return 2
    # GitPython's is_dirty(): staged or unstaged changes to tracked files (untracked ones
    # are not counted).
    for diff in (("diff", "--cached", "--quiet"), ("diff", "--quiet")):
        if _git(git, "-C", ws, "--no-optional-locks", *diff).returncode != 0:
            print("Current working directory is dirty and must be resolved (bandit-baseline "
                  "compares the last commit with its parent: commit or stash the changes)",
                  file=sys.stderr)
            return 2
    print("Haskap: copying your last commit and its parent", flush=True)
    shutil.rmtree(dest, ignore_errors=True)
    if sys.platform == "win32":
        # Git for Windows lists a local repository's refs through git-upload-pack, which it
        # starts with its own MSYS sh, and MSYS does not run in Windows' sandbox: the commits
        # are carried in a bundle instead, which git reads and writes itself.
        bundle = dest + ".bundle"
        cloned = _git(git, "-C", ws, "bundle", "create", bundle, "--all")
        if cloned.returncode == 0:
            cloned = _git(git, "clone", "--quiet", bundle, dest)
        if os.path.exists(bundle):
            os.remove(bundle)
    else:
        cloned = _git(git, "clone", "--quiet", "--no-hardlinks", ws, dest)
    if cloned.returncode != 0:
        print(f"the working copy could not be cloned: {cloned.stderr.strip()}", file=sys.stderr)
        return 2
    os.makedirs(got["bin"], exist_ok=True)
    bandit = os.path.join(got["bin"], "bandit")
    with open(bandit, "w", encoding="utf-8") as f:
        f.write(f'#!/bin/sh\nexec "{got["python"]}" -m bandit "$@"\n')
    os.chmod(bandit, 0o755)
    env = {**os.environ, "GIT_PYTHON_GIT_EXECUTABLE": git,
           "PATH": os.pathsep.join([got["bin"], os.path.dirname(git),
                                    os.environ.get("PATH", "/usr/bin:/bin")])}
    status = None
    print("Haskap: Bandit scans the parent, then your last commit", flush=True)
    for fmt, path in reports:
        result = os.path.join(dest, f"bandit_baseline_result.{fmt}")
        code = subprocess.run([got["python"], *BASELINE, *args, "-f", fmt],
                              cwd=dest, env=env, check=False).returncode
        if os.path.isfile(result):
            shutil.move(result, path)
        if status is None:
            status = code
            if code not in RAN:
                return code
        elif code not in RAN:
            print(f"haskap_bandit_baseline.py: its {fmt} report did not finish (status {code})",
                  file=sys.stderr)
            return code
    print("Haskap: the new findings are kept", flush=True)
    code = subprocess.run([got["python"], "-m", "bandit", *args, "-f", "sarif",
                           "-o", got["sarif"]], cwd=dest, env=env, check=False).returncode
    if code not in RAN:
        print(f"haskap_bandit_baseline.py: its SARIF did not finish (status {code})",
              file=sys.stderr)
        return code
    return status or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
