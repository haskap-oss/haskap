# harness/decide/checks/__init__.py
# Purpose: Package of deterministic checks (dependency changes, dependency status, secret scan) that never call a model.
# Used by: harness.pipeline and harness.agents.sdk_stages (the re-exported names);
#   harness.decide.execution_evidence, harness.loop.judge, harness.record.{claims,escalation_facts},
#   harness.ui.{dependency_view,run_graph} import its dependency_status submodule.
# Re-exports the dependency-change extractor and the secret scanner; dependency_status
# is imported as a submodule.

from harness.decide.checks.deps import DependencyChange, extract_dependency_changes
from harness.decide.checks.secrets import SecretFinding, scan_secrets

__all__ = [
    "DependencyChange",
    "SecretFinding",
    "extract_dependency_changes",
    "scan_secrets",
]
