# adapters/hermes_agent_adapter/history_schema.py
# Purpose: What Hermes Agent itself makes for its session history (history.sql, word for word): the history Haskap keeps
#   is always a file made of these, into which rows are copied, never a file a run left, which can be built to keep
#   whoever opens it busy for ever, or to refuse what others write in it (sessions.py).
#   When the pinned version changes, history.sql is made anew from it (tests/entries/test_hermes_agent_history.py says
#   when), and a history kept before is copied into a new one as the first run with it starts (VERSION).
# Used by: adapters/hermes_agent_adapter/sessions.py. Standard library only.

from __future__ import annotations

import hashlib
import re
from pathlib import Path

_TEXT = Path(__file__).with_name("history.sql").read_text(encoding="utf-8")
_PARTS = dict(re.findall(r"^-- \[(\w+)\]\n(.*?)(?=^-- \[|\Z)", _TEXT, re.MULTILINE | re.DOTALL))
TABLES, INDEXES, TRIGGERS, SEARCH = (_PARTS[name] for name in ("tables", "indexes", "triggers", "search"))
# Its two indexes of words, and what it notes of them, and of repairs that a history made now does not need.
WORDS = ("messages_fts", "messages_fts_trigram")
NUMBERS = {"fts_storage_version": "3", "message_uid_backfill": "1"}
# What tells a history made of these from one made of others. (Its first number: how sessions.py fills it.)
VERSION = "1-" + hashlib.sha256(_TEXT.encode()).hexdigest()[:16]
