# adapters/jcode_adapter/sender.py
# Purpose: What jcode's tools reach outside their jail, done by Haskap on this computer
#   (harness.entries.senders), each asking the person first: actions in their own browser
#   (person_browser).
# Used by: harness.entries.senders (SENDERS, for jcode's runs).

from __future__ import annotations

from adapters.jcode_adapter import person_browser

SENDERS = {"jcode-browser": person_browser.act}
