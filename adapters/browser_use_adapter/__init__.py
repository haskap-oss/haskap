# adapters/browser_use_adapter/__init__.py
# Purpose: The adapter for browser-use (catalog_upstream/browser-use, MIT), the browser agent that does
#   a task on websites by writing Python against the browser's DevTools Protocol: run
#   unmodified through its library API, its browser the pinned Chrome Headless Shell in a jail
#   of its own behind Haskap's browser relay (harness.runtime.browser_relay), its model the
#   run's at Haskap's proxy.
# Used by: harness.entries.registry (this folder is the entry's adapter).
