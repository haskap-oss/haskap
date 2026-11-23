# adapters/trivy_adapter/__init__.py
# Purpose: The adapter for trivy (catalog_upstream/trivy, Apache-2.0), run as itself from its
#   project's own pinned release build for its misconfiguration scan only: its built-in checks
#   over the working copy's Dockerfiles, Kubernetes manifests, Terraform, CloudFormation and
#   Helm charts, read-only and offline, written as SARIF. It calls no model.
