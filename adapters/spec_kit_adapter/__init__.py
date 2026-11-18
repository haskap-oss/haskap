# adapters/spec_kit_adapter/__init__.py
# Purpose: The adapter for spec-kit (catalog_upstream/spec-kit, MIT), GitHub's toolkit for spec-driven
#   development, run as itself: its specify command, built from the pinned source into an
#   environment of hash-locked wheels, sets up a project for spec-driven development
#   (spec-kit's templates, scripts and its /speckit commands or skills for a coding agent)
#   in the working copy. It calls no model.
# Used by: harness.entries.registry (adapters/index.yaml lists "spec-kit").
