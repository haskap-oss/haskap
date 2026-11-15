# harness/decide/checks/__init__.py
# Purpose: The earlier place of the deterministic checks (dependency changes, dependency status, secret scan), kept for the old system until it is deleted.
# Used by: harness.pipeline and harness.agents.sdk_stages (the re-exported names);
#   harness.decide.execution_evidence, harness.record.{claims,escalation_facts},
#   harness.ui.{dependency_view,run_graph} import its dependency_status submodule.
# The checks moved to harness.checks (deps, secrets, dependency_status); their earlier names
# here are those modules themselves (deps and secrets are imported here, so they stay this
# package's attributes as before). Re-exports the dependency-change extractor and the secret
# scanner; dependency_status is imported as a submodule.

from harness.decide.checks.deps import DependencyChange, extract_dependency_changes
from harness.decide.checks.secrets import SecretFinding, scan_secrets

__all__ = [
    "DependencyChange",
    "SecretFinding",
    "extract_dependency_changes",
    "scan_secrets",
]
