# adapters/osv_scanner_adapter/__init__.py
# Purpose: The adapter for OSV-Scanner (catalog_upstream/osv-scanner, Apache-2.0), Google's dependency
#   vulnerability scanner, run as itself from its project's own pinned release build: it
#   reads the working copy's lockfiles and manifests, read-only, and asks osv.dev's live
#   database (deps.dev resolving what a manifest leaves unpinned) through an allow-list of
#   exactly those hosts. The scanner is pinned; its findings are osv.dev's at run time.
#   It calls no model.
