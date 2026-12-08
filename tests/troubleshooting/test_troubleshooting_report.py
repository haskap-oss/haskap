# tests/troubleshooting/test_troubleshooting_report.py
# Purpose: Checks the redaction a troubleshooting report and a run page's text go through
#   (harness.record.redaction): every secret shape is removed, in nested records and free text,
#   ordinary text is kept, and the counts say what was removed and never the values.
# Used by: pytest (scripts/run_tests.py collects it).
# Planted keys, tokens, links, codes, headers and sessions never survive. No provider is
#   contacted: the planted values are stand-ins (tests.support.trouble_world).

from __future__ import annotations

import json
import random
import re

import pytest

from harness.record import redaction
from tests.support import trouble_world as tw

# --------------------------------------------------------------------- helpers


# Yields every string in obj, dict keys included.
def _every_string(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _every_string(k)
            yield from _every_string(v)
    elif isinstance(obj, list | tuple):
        for v in obj:
            yield from _every_string(v)


# ------------------------------------------------------------------ redaction

SECRET_TEXTS = {
    "zai key": f"key {tw.ZAI_KEY} here",
    "env dump unquoted": f"ZAI_API_KEY={tw.ZAI_KEY}\nANTHROPIC_AUTH_TOKEN=PlantedAuthTokenValue0123456789",
    "export quoted": f"export OPENAI_API_KEY='{tw.OPENAI_KEY}'",
    "authorization header": "Authorization: Bearer PlantedBearerValue0123456789abcdef",
    "x-haskap-session": f"X-Haskap-Session: {tw.SESSION_ID}",
    "setup link": tw.SETUP_LINK,
    "hx grant": "grant token hx-PlantedGrantTokenAbCdEfGhIjKlMnOp",
    "kimi key": "sk-kimi-PlantedKimiKeyAbCdEfGhIjKlMn",
    "anthropic key": tw.ANTHROPIC_KEY,
    "oauth access": "sk-ant-oat01-" + "PlantedOauthAccess0123456789" * 2,
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.PlantedJwtSignatureAbCdEfGhIjKlMnOp",
    "github": "ghp_" + "PlantedGithubToken0123456789abcdefghij",
    "private key": "-----BEGIN PRIVATE KEY-----\nPlantedPrivateKeyBody0123456789\nmoreKeyBody\n-----END PRIVATE KEY-----",
    "json-escaped password": 'password = \\"PlantedPasswordValue0123\\"',
    "json in a string": '{"api_key": "PlantedJsonApiKey0123456789", "n": 1}',
    "url query": "https://x.test/cb?access_token=PlantedUrlToken0123456789&state=open",
    "mail code": tw.MAIL_TEXT,
    "cookie": "Cookie: haskap_session=PlantedCookieValue0123456789abcd",
    "basic auth url": "https://user:PlantedPassword01@example.test/path",
    "code, no space before the colon": "code: 654321",
    "code with an equals sign": "Code=135790",
    "use code to sign in": "Use 246801 to sign in",
    "otp": "OTP 975310",
    "bare session assignment": f"session={tw.SESSION_HEX}",
    "sid in a cookie header": f"Set-Cookie: theme=dark; sid={tw.SESSION_HEX}; Path=/; HttpOnly",
    "session word then id": f"owner session {tw.SESSION_HEX} signed in",
}
# What each plants, as the substring that must be gone.
SECRET_CORES = {
    "zai key": tw.ZAI_KEY, "env dump unquoted": "PlantedAuthTokenValue", "export quoted": tw.OPENAI_KEY,
    "authorization header": "PlantedBearerValue", "x-haskap-session": tw.SESSION_ID,
    "setup link": "PlantedSetupToken", "hx grant": "PlantedGrantToken", "kimi key": "PlantedKimiKey",
    "anthropic key": tw.ANTHROPIC_KEY, "oauth access": "PlantedOauthAccess", "jwt": "PlantedJwtSignature",
    "github": "PlantedGithubToken", "private key": "PlantedPrivateKeyBody",
    "json-escaped password": "PlantedPasswordValue", "json in a string": "PlantedJsonApiKey",
    "url query": "PlantedUrlToken", "mail code": "482913", "cookie": "PlantedCookieValue",
    "basic auth url": "PlantedPassword01",
    "code, no space before the colon": "654321", "code with an equals sign": "135790",
    "use code to sign in": "246801", "otp": "975310", "bare session assignment": tw.SESSION_HEX,
    "sid in a cookie header": tw.SESSION_HEX, "session word then id": tw.SESSION_HEX,
}
BENIGN = [
    "ZAI_API_KEY: missing", "basic authentication is enabled", "Authorization: required",
    "token_ceiling=30000000", "tokens_in 4000, tokens_out 1200",
    "sha256 2036cba14dd1d1a3a2b53256531610d9a45f8bd0f264f9a0534b8620b5e17898",
    "call-c3a8d07aa20d", "https://api.test/pulls?state=open", "builder-a.h1 finished", "run-881a739c7b05",
    "model glm-coding/glm-5.3 on GLM Coding Plan", "rate limit (HTTP 429, code 1302)",
]


# Checks that each planted secret shape is removed from free text and the surrounding text
#   is kept.
@pytest.mark.parametrize("name", sorted(SECRET_TEXTS))
def test_each_secret_shape_is_removed_from_free_text(name):
    out = redaction.redact(f"before {SECRET_TEXTS[name]} after")
    assert SECRET_CORES[name] not in out, out
    assert out.startswith("before ") and "redacted" in out


# Checks that ordinary text that looks like secrets (missing keys, counts, digests, ids,
#   error codes) is left unchanged.
def test_ordinary_text_is_left_alone():
    for text in BENIGN:
        assert redaction.redact(text) == text, text


# A Z.ai key is <hex id>.<secret>. The legacy "Compatible" id was 32 lowercase hex;
# a newer "Coding Plan"/"Standard" id may be longer and mixed case. Both shapes are
# redacted. A bare hex git sha or md5 with no dot is an identifier a report keeps.
ZAI_KEY_SHAPES = {
    "legacy 32 lowercase hex": "0123456789abcdef0123456789abcdef.LegacyCompatibleSecret01",
    "new longer mixed-case hex": "0123456789ABCDEF0123456789abcdef0123456789ABCDEF.CodingPlanSecret0123",
}
ZAI_NOT_KEYS = [
    "git sha 2036cba14dd1d1a3a2b53256531610d9a45f8bd0 is fine",
    "md5 0123456789abcdef0123456789abcdef verified",
]


# Checks that a Z.ai key is redacted in both the legacy and a plausible new (longer,
#   mixed-case id) shape.
@pytest.mark.parametrize("name", sorted(ZAI_KEY_SHAPES))
def test_a_zai_key_is_redacted_in_the_legacy_and_the_new_shape(name):
    key = ZAI_KEY_SHAPES[name]
    out = redaction.redact(f"key {key} here")
    assert key not in out and "[redacted zai_key]" in out


# Checks that a bare hex id with no dot (a git sha, an md5) is not taken for a Z.ai key.
@pytest.mark.parametrize("text", ZAI_NOT_KEYS)
def test_a_bare_hex_id_with_no_dot_is_not_taken_for_a_zai_key(text):
    assert redaction.redact(text) == text


# Where a sign-in code stands is not always next to the word "code": a mail
# puts it alone on a line, or in a sentence of its own. Each of these loses its
# digits, and the text around them stays.
CODE_SHAPES = {
    "no space before the colon": ("code: 654321", "654321"),
    "no space at all": ("code:654321", "654321"),
    "equals sign": ("Code=123456", "123456"),
    "use code to sign in": ("Use 123456 to sign in", "123456"),
    "otp": ("OTP 123456", "123456"),
    "passcode in brackets": ("your passcode (123456)", "123456"),
    "the code then a sentence": ("The code 123456 expires in 10 minutes", "123456"),
    "grouped by a space": ("Your Haskap sign-in code is 123 456", "123 456"),
    "grouped by a hyphen": ("login code 1234-5678", "1234-5678"),
    "eight digits": ("verification: 12345678", "12345678"),
    "alone on its own line": ("Haskap sign-in\n\n  482913\n\nIf you did not request this, ignore it.", "482913"),
    "alone on a line of a mail without the word code": (
        "Subject: Your Haskap access\n\n482913\n\nThis expires in 10 minutes. Do not share it.", "482913"),
    "inside a JSON text": ('{"subject": "sign-in code", "body": "654321"}', "654321"),
}
# Logs, ids, counts, versions and error codes that a sign-in word nearby must
# not damage: every one of these comes back exactly as it went in.
KEPT_AS_WRITTEN = [
    "exit code 1", "HTTP status code: 404", "exit code 137", "returned code 500",
    "process returned code 500 during the login check", "status code: 404 from the verify call",
    "listening on port 8766 for sign-in", "login at http://127.0.0.1:8766/ is ready", "localhost:8766 login",
    "verify run-881a739c7b05 finished", "tokens: 1234567", "tokens: 1234567 used by the login check",
    "tokens_in=4000 tokens_out=1200 (verify)", "login check 12345 files verified",
    "sha256 2036cba14dd1d1a3a2b53256531610d9a45f8bd0f264f9a0534b8620b5e17898 verified",
    "version 1.2.3 of the login helper", "2026-10-09 login ok", "login at 2026-10-09T12:00:00Z took 3456 ms",
    "verify build 1234567", "fix login bug 12345", "login ticket T-12345", "verify pid 12345",
    "timestamp 1728489600 login", "login 20261009 snapshot", "coverage 98.5% on 12345 lines (verify)",
    "1,234,567 bytes verified", "commit 12345678 verify", "verify v2.10.1234",
    "rate limit (HTTP 429, code 1302)", "login failed with error code 1302",
    "session: restarting", "session=none", "session_id=spec-aaaaaaaaaaaa", "the session continued",
    "verify 4096 bytes of the login page", "verified 12345 files",
]
SESSION_SHAPES = [
    "session={s}", "sid={s}", "session_id={s}", "Set-Cookie: theme=dark; sid={s}; Path=/; HttpOnly",
    "Cookie: a=b; session={s}", "GET /api/run?sid={s}", '{{"session": "{s}"}}', "owner session {s} signed in",
    "localStorage haskap_session {s}", "X-Haskap-Session: {s}",
]


# Checks that a sign-in code is removed in every written form and only its digits are
#   replaced.
@pytest.mark.parametrize("name", sorted(CODE_SHAPES))
def test_a_sign_in_code_goes_however_it_is_written(name):
    text, code = CODE_SHAPES[name]
    out = redaction.redact(text)
    assert code not in out, out
    # Only the digits went: the words around them are still what they were.
    assert re.sub(r"\[redacted code\]", code, out) == text


# Checks that logs, ids, counts, versions and error codes near sign-in words keep their
#   digits.
@pytest.mark.parametrize("text", KEPT_AS_WRITTEN)
def test_ordinary_logs_ids_counts_and_error_codes_keep_their_digits(text):
    assert redaction.redact(text) == text


# Checks that a session id in each shape is removed by the shape alone, with no known
#   session.
@pytest.mark.parametrize("shape", SESSION_SHAPES)
def test_a_session_id_goes_whoever_it_belongs_to(shape):
    # No signed-in session is known to the redactor here: the shape alone removes it.
    text = shape.format(s=tw.SESSION_HEX)
    assert tw.SESSION_HEX not in redaction.Redactor().text(text)


# Checks that a plain word after "session" is not taken for a session id.
def test_a_plain_word_after_the_word_session_is_not_taken_for_an_id():
    for text in ("session=restarted", "session: restarting soon", "the session is over", "session continues"):
        assert redaction.redact(text) == text


# Builds a random nested record (dicts, lists, scalars) with planted secrets in values, list
#   items and free text, and values that must survive.
# Returns: (the record, the name of the first planted secret or None).
def _plant(rng: random.Random, depth: int = 0):
    secrets = list(SECRET_TEXTS)
    kind = rng.random()
    if depth > 3 or kind < 0.35:
        base = rng.choice(["fine", "call-1234", "2036cba14dd1d1a3a2b53256531610d9a45f8bd0f264f9a0534b8620b5e17898", 12, 3.5, None, True])
        if rng.random() < 0.6:
            name = rng.choice(secrets)
            return f"{rng.choice(['error: ', 'said ', '', 'detail=\"'])}{SECRET_TEXTS[name]} trailing", name
        return base, None
    if kind < 0.7:
        out, planted = {}, []
        for i in range(rng.randint(1, 4)):
            key = rng.choice(["detail", "message", "api_key", "authorization", "token", "reasoning", f"k{i}", "headers"])
            v, p = _plant(rng, depth + 1)
            out[key] = v
            if p:
                planted.append(p)
        return out, planted[0] if planted else None
    out, planted = [], []
    for _ in range(rng.randint(1, 4)):
        v, p = _plant(rng, depth + 1)
        out.append(v)
        if p:
            planted.append(p)
    return out, planted[0] if planted else None


# Checks over 400 seeded random records that no planted secret survives redaction, the
#   result is still valid JSON of the same shape, and enough secrets were planted.
def test_secrets_planted_at_any_depth_never_survive_and_the_shape_does():
    rng = random.Random(20261009)
    checked = 0
    for _ in range(400):
        record, _first = _plant(rng)
        text = json.dumps(record, default=str)
        planted = {n for n, t in SECRET_TEXTS.items() if t in text or t.replace("\\", "\\\\") in text}
        cleaner = redaction.Redactor()
        out = cleaner.value(record)
        dumped = json.dumps(out)
        json.loads(dumped)                                  # still a valid document
        for name in planted:
            assert SECRET_CORES[name] not in dumped, (name, dumped[:300])
        assert type(out) is type(record) or record is None or isinstance(record, str | int | float | bool)
        checked += len(planted)
    assert checked > 200, "the generator planted enough to mean something"


# Checks that values under secret-naming keys are redacted whatever they look like, while
#   token counts, digests, codes and session ids under other keys are kept.
def test_a_value_under_a_key_that_names_a_secret_goes_whatever_it_looks_like():
    out = redaction.Redactor(()).value({"api_key": "plain words only", "headers": {"Authorization": "x", "X-Api-Key": "yy",
                                                                                 "accept": "json"},
                                        "refresh_token": 12345678, "tokens_in": 4000, "input_tokens": 12,
                                        "sha256": "ab" * 32, "code": "1302", "session_id": "spec-1234abcd",
                                        "verification_code": "482913"})
    assert out["api_key"].startswith("[redacted") and out["headers"]["Authorization"].startswith("[redacted")
    assert out["headers"]["X-Api-Key"].startswith("[redacted") and out["headers"]["accept"] == "json"
    assert out["refresh_token"].startswith("[redacted") and out["verification_code"].startswith("[redacted")
    assert out["tokens_in"] == 4000 and out["input_tokens"] == 12
    assert out["sha256"] == "ab" * 32 and out["code"] == "1302" and out["session_id"] == "spec-1234abcd"


# Checks that a secret held by this process's credential store is removed wherever it
#   appears and counted under known_secret.
def test_a_secret_this_process_holds_goes_wherever_it_appears_whatever_its_shape(monkeypatch):
    from harness.runtime import credentials

    odd = "correct horse battery staple 9"
    monkeypatch.setitem(credentials._SECRETS, "SOME_CUSTOM_PROVIDER_KEY", odd)
    cleaner = redaction.Redactor(redaction.known_secrets())
    out = cleaner.value({"detail": f"the provider echoed {odd} back", "nested": [{"x": odd.upper() + odd}]})
    assert odd not in json.dumps(out)
    assert cleaner.summary()["by_rule"]["known_secret"] == 2


# Checks that the redaction summary counts removals by rule and holds no removed value.
def test_the_counts_say_what_was_removed_and_never_the_values():
    cleaner = redaction.Redactor()
    cleaner.value({"a": SECRET_TEXTS["zai key"], "b": [SECRET_TEXTS["setup link"], tw.MAIL_TEXT]})
    s = cleaner.summary()
    assert s["values_removed"] == 3 and set(s["by_rule"]) >= {"zai_key", "setup_link", "verification_code"}
    assert tw.ZAI_KEY not in json.dumps(s)
