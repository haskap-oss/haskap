# harness/ui/language_routes.py
# Purpose: Settings, System, Language (harness.runtime.language): GET /api/language gives the
#   choice, the language in force and the list; POST /api/language {language} saves it.
# Used by: harness.ui.server (after the owner's session is checked), page/language.js.

from __future__ import annotations

from harness.runtime import language


# Answers GET /api/language. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/language":
        return False
    handler._json(200, language.view())
    return True


# Answers POST /api/language {language: "auto" | <code>}. Returns: True when it answered.
def post(handler, path: str, body) -> bool:
    if path != "/api/language":
        return False
    value = body.get("language") if isinstance(body, dict) else None
    handler._json(*language.save(value))
    return True
