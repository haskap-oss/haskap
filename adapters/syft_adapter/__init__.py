# adapters/syft_adapter/__init__.py
# Purpose: The adapter for syft (catalog_upstream/syft, Apache-2.0), a software bill of
#   materials generator run as itself from its project's own pinned release build: it lists
#   the packages the working copy's manifests and lockfiles name, read-only and offline, and
#   writes the list as SPDX JSON and CycloneDX JSON. It calls no model.
