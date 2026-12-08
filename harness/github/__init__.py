# harness/github/__init__.py
# Purpose: Package for publishing to GitHub: token, client, clones and a host run's publishing.
# Used by: harness.cli, harness.ui.server, harness.host.publish, harness.record.redaction
#   (`from harness.github import ...`), and every importer of one of its modules.
#
# Nothing else in the harness calls GitHub. A host run works on a local clone; its approved
# change is published by harness.host.publish through this package, and this package gets a
# repository onto this machine in the first place:
#   * auth: where the token lives (a 0600 file, or an exported GITHUB_TOKEN),
#     and how it reaches git without appearing in an argv.
#   * client: the REST calls, over an injectable transport.
#   * access: what the token can do with a selected repository.
#   * remote: owner/name from a remote URL, and the push and clone URL.
#   * clones: a managed local clone per repository, kept current.
#   * publishing, identity: a host run's pull request and the commit's author.
#   * feedback: what GitHub reports on an open pull request (failed checks,
#     unresolved review comments, conflicts); it writes nothing to GitHub.
#   * branches: feature branch names, checked and suggested.
#   * record: an earlier run's publication record, read by project context.
