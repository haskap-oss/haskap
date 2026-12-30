# dev/tools/trial/seed_disposable_repo.py
# Purpose: Pushes the trial template (scripts/trial/template/) as the first commit of an empty GitHub repository.
# Used by: run directly (`python scripts/trial/seed_disposable_repo.py OWNER/NAME`); no Makefile target.
#   tests/github/test_github_publish.py loads it by file path.
#
# The module docstring below is kept: main() uses its first paragraph as the
# argparse description (--help).
"""Put the trial template into an empty GitHub repository you created for it.

    python scripts/trial/seed_disposable_repo.py OWNER/NAME [--dry-run]

Runs outside the sandbox (it needs the token, like `harness publish`), and
only against a repository with **no commits**: it refuses anything else, so
it cannot overwrite real work. The token is the one ``harness.github.auth.load_token``
finds: an exported `GITHUB_TOKEN`, else the one connected in the UI (the
`github-token` file in Haskap's configuration folder). It reaches git through
its environment, never the command line.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from harness.github import identity
from harness.github.auth import git_auth_env, load_token, redact
from harness.github.client import GitHubClient, GitHubError
from harness.github.remote import git_url, is_full_name
from harness.runtime.run_env import subprocess_env

TEMPLATE = Path(__file__).resolve().parent / "template"


# Seeds an empty GitHub repository with the trial template: checks the
# token, push access and that repo has no commits, then (unless --dry-run)
# copies the template into a temporary directory, commits it as the connected
# account (harness.github.identity) and pushes it to the default branch, the token only in git's
# environment (auth.git_auth_env()).
# Returns: 0 when GitHub reports the pushed commit (or after a dry run), 1 when
#   it reports another, 2 on a refusal.
# Errors: TokenPlacementError through load_token() (a token in a file the
#   sandbox can read); RuntimeError from a failed git command, with the token
#   redacted.
# Side effects: Network (GitHub API and git push).
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repo", help="OWNER/NAME of the empty repository")
    ap.add_argument("--dry-run", action="store_true", help="check everything, push nothing")
    ap.add_argument("--github-api", default="https://api.github.com", help=argparse.SUPPRESS)
    ap.add_argument("--github-git", default="https://github.com", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if not is_full_name(args.repo):
        print(f"not a repository name: {args.repo!r}", file=sys.stderr)
        return 2
    token, source = load_token()
    if not token:
        print("no GitHub token: connect one in the UI first", file=sys.stderr)
        return 2
    client = GitHubClient(token, api=args.github_api)
    try:
        viewer = client.viewer()
        repo = client.repo(args.repo)
        if not repo.can_push:
            print(f"@{viewer.login} cannot push to {args.repo}", file=sys.stderr)
            return 2
        if not client.is_empty(args.repo):
            print(f"{args.repo} already has commits; refusing to touch it. Create a new, "
                  "empty repository for the trial.", file=sys.stderr)
            return 2
    except GitHubError as exc:
        print(f"{exc} -- {exc.recovery}", file=sys.stderr)
        return 2
    who = identity.resolve(viewer)
    if who is None:
        print("GitHub does not say whose this token is, so nothing can be committed", file=sys.stderr)
        return 2
    branch = repo.default_branch or "main"
    print(f"@{viewer.login} (token from {source}) -> {args.repo}, empty, "
          f"{'private' if repo.private else 'public'}, default branch {branch}")
    if args.dry_run:
        print("dry run: nothing pushed")
        return 0
    work = Path(tempfile.mkdtemp(prefix="haskap-trial-seed-"))
    try:
        shutil.copytree(TEMPLATE, work / "repo", ignore=shutil.ignore_patterns(
            "__pycache__", ".pytest_cache"))
        # Runs git in the temporary repository with the token in its environment.
        # Returns: git's stripped stdout.
        # Errors: Raises RuntimeError with git's stderr, the token redacted.
        def git(*a):
            r = subprocess.run(["git", "-C", str(work / "repo"), *a], capture_output=True,
                               text=True, check=False,
                               env={**subprocess_env(cwd=work), **git_auth_env(token),
                                    **identity.commit_env(who, f"@{int(time.time())} +0000")})
            if r.returncode:
                raise RuntimeError(redact(r.stderr.strip(), token))
            return r.stdout.strip()

        git("init", "-q", "-b", branch)
        git("add", "-A")
        git("commit", "-qm", "durations: a tiny library that reads and writes durations")
        git("push", "-q", git_url(args.repo, base=args.github_git), f"HEAD:refs/heads/{branch}")
        sha = git("rev-parse", "HEAD")
        remote = client.branch_sha(args.repo, branch)
        print(f"pushed {sha[:12]} to {args.repo}:{branch}"
              + ("" if remote == sha else f" -- but GitHub reports {remote}"))
        return 0 if remote == sha else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
