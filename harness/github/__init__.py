# harness/github/__init__.py
# Purpose: Package for publishing to GitHub: token, client, clones, the candidate checks and the Git stages.
# Used by: harness.cli, harness.ui.server, harness.ui.reader, harness.ui.story,
#   harness.record.redaction, harness.github.stages and scripts.demo_walkthrough
#   (`from harness.github import ...`),
#   and every importer of one of its modules.
#
# Nothing else in the harness calls GitHub. A run works on a local clone and
# leaves its candidate on a branch in a local working copy; this package turns
# an approved candidate into the commit, branch, pull request or merge the
# person authorizes, and gets a repository onto this machine in the first place:
#   * auth: where the token lives (a 0600 file, or an exported GITHUB_TOKEN),
#     and how it reaches git without appearing in an argv.
#   * client: the REST calls, over an injectable transport.
#   * access: what the token can do with a selected repository.
#   * remote: owner/name from a remote URL, and the push and clone URL.
#   * clones: a managed local clone per repository, kept current.
#   * cleanroom: git on an agent-writable copy, from a clean bare repository.
#   * publish: the candidate checks the stages reuse (it publishes nothing).
#   * stages: the user-controlled stages after review, each its own
#     authorization: prepare the final commit, push it to a branch (or, as an
#     advanced choice, the default branch), open a draft or ready pull
#     request, mark a draft ready for review, merge it.
#   * feedback: what GitHub reports on an open pull request (failed checks,
#     unresolved review comments, conflicts), and the chosen items quoted as a
#     change request; it writes nothing to GitHub.
#   * branches: feature branch names, checked and suggested.
#   * drafts: the commit message and pull request texts, drafted, edited and
#     approved.
#   * record: the run's publication record.
