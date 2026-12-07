# harness/subscription/request_bounds.py
# Purpose: The model requests one call of an agent that drives a browser may be given.
# Used by: harness.catalog.custom (limits_max: the most a person may set on such an agent).
# A browser agent spends one request per page action, so its bound is its catalog profile's
# own (else BROWSER_REQUESTS_DEFAULT), never above BROWSER_REQUESTS_CAP.

from __future__ import annotations

BROWSER_ROLES = ("browser_acceptance", "visual_inspector")
BROWSER_REQUESTS_DEFAULT = 120
BROWSER_REQUESTS_CAP = 400
