# adapters/jcode_adapter/sender.py
# Purpose: What jcode's tools reach outside their jail, done by Haskap on this computer
#   (harness.entries.senders), each asking the person first: actions in their own browser
#   (person_browser), their Gmail and Google Calendar (google_account), its report to its maintainer
#   (feedback), their Mac (mac_computer), its voice and its Jev decisions (voice: the keys added here, the
#   microphone and the speakers used only on their yes), what its ambient mode tells and asks them
#   (ambient; what they write back in Telegram, Discord or an email, which is off: replies), and its own build for later runs (selfdev, whose crates
#   are fetched without asking).
# Used by: harness.entries.senders (SENDERS, for jcode's runs).

from __future__ import annotations

from adapters.jcode_adapter import (
    ambient,
    feedback,
    google_account,
    mac_computer,
    person_browser,
    replies,
    selfdev,
    voice,
)

SENDERS = {"jcode-browser": person_browser.act, "jcode-google": google_account.ask_google,
           "jcode-feedback": feedback.report, "jcode-crates": selfdev.crates,
           "jcode-build": selfdev.use_build, "jcode-mac": mac_computer.act,
           "jcode-voice": voice.ask_voice, "jcode-message": ambient.message,
           "jcode-permission": ambient.permission, "jcode-replies": replies.for_cycle}
