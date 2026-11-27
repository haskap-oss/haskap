<!-- adapters/osv_scanner_mcp_adapter/brief.md
Purpose: What OSV-Scanner MCP's host is told before the task: how to audit the working copy's
  dependencies with OSV-Scanner's MCP tools and where the report goes. {outputs} is filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# OSV-Scanner here

You have **OSV-Scanner 2.7.0**'s own MCP server (named `osv`), with three tools:

* `scan_vulnerable_dependencies`: scans the paths you give for lockfiles, manifests and SBOMs
  and asks osv.dev's live database about every dependency version it finds. Give `paths` as
  absolute paths, `recursive` true for a whole project, and `ignore_glob_patterns` (required;
  `[]` for none: this version of OSV-Scanner takes them but does not apply them, so leave
  test fixtures out of your report yourself).
* `get_vulnerability_details`: an advisory's full OSV record by its ID (`vuln_id`), with its
  severity, affected versions and the versions that fix it.
* `ignore_vulnerability`: OSV-Scanner's instructions for an `osv-scanner.toml` that ignores a
  vulnerability. It changes nothing itself.

The working copy is your current folder.

1. **Scan it**: run `pwd` for its absolute path, then call `scan_vulnerable_dependencies` with
   that path in `paths`, `ignore_glob_patterns` `[]` and `recursive` true. The project's own
   `osv-scanner.toml` files apply, as they would anywhere.
2. **Read the report**: find the project's real lockfiles (leave out test fixtures and
   examples) and the vulnerable packages in each. Call `get_vulnerability_details` on the ones
   whose severity, reach or fix you need to know.
3. **Prioritise**: say which vulnerabilities to fix first and why (severity, whether the
   package is a direct dependency, whether a fixed version exists), and how to fix each:
   the version to upgrade to, or why there is none yet.

Write the report to `{outputs}/vulnerabilities.md`: each lockfile scanned, each vulnerable
package with its version, the vulnerability IDs and their aliases, severity, the fixed
version, and your order of priority.

**"No issues found" needs checking.** OSV-Scanner's scan tool also says it when osv.dev could
not be reached (the failure is only in its own log). Before you report that nothing was
found, call `get_vulnerability_details` with `GHSA-43w2-9j62-hq99` (a long-published
advisory): if it returns the advisory, osv.dev answered and the scan's result stands (say so,
with the lockfiles in the working copy); if it fails, write that the dependencies could not be
checked because osv.dev could not be reached, never that they have no vulnerabilities.

Do not change the working copy unless the task asks you to. When it does, upgrade the
dependency the task names, or, to accept a vulnerability the person chose to accept, write
the `osv-scanner.toml` that `ignore_vulnerability` describes, with their reason.

The scan reaches osv.dev, deps.dev, Maven Central and Go's module proxy only; any other host (a private registry
a manifest names) is refused, so what only it could resolve is left out. For a `go.mod` it
also runs Go call analysis with the Go here (fetching the module's dependencies from Go's
module proxy): it lists only the vulnerabilities whose code the project calls, and counts the
rest ("Hiding N number of vulnerabilities deemed unimportant"): those are the ones its code
does not call. Report the listed ones, and say how many it found uncalled. Never write
findings the tools did not return.

## The task
