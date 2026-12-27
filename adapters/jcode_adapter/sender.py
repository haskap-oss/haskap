# adapters/jcode_adapter/sender.py
# Purpose: What jcode's tools reach outside their jail, done by Haskap on this computer
#   (harness.entries.senders), each asking the person first: actions in their own browser
#   (person_browser), their Gmail and Google Calendar (google_account), its report to its maintainer
#   (feedback), their Mac (mac_computer), and its own build for later runs (selfdev, whose crates
#   are fetched without asking).
# Used by: harness.entries.senders (SENDERS, for jcode's runs).

from __future__ import annotations

from adapters.jcode_adapter import (
    feedback,
    google_account,
    mac_computer,
    person_browser,
    selfdev,
)

SENDERS = {"jcode-browser": person_browser.act, "jcode-google": google_account.ask_google,
           "jcode-feedback": feedback.report, "jcode-crates": selfdev.crates,
           "jcode-build": selfdev.use_build, "jcode-mac": mac_computer.act}
