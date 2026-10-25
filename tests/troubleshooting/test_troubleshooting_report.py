# tests/troubleshooting/test_troubleshooting_report.py
# Purpose: Checks the troubleshooting summary and report read from what runs recorded
#   (harness.ui.troubleshooting): what failed, where and on what; binding to the run or
#   conversation asked for; recorded history only; tolerant reading of damaged or older
#   records; and redaction of every secret shape.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/troubleshooting/test_report_keeps_evidence.py imports _raw and _runs.
# The summary names the agent, model and connection of each failure from the run's own
#   records and is the same thing the downloaded report carries. Another run's records never
#   appear in a report; a restarted run names the one it continues; a directory holding
#   another run's records says so. Settings changed or unavailable afterwards cannot change
#   it. An older schema, an unfinished last line, a damaged line, or a missing or unreadable
#   file each render what exists, say what is missing and never invent or rewrite anything.
#   Planted keys, tokens, links, codes, headers and sessions, in nested records and free
#   text, never reach the page or the file. No provider is contacted: every run directory is
#   written by the harness's own writers from stand-in names (tests.support.trouble_world).

from __future__ import annotations

import hashlib
import json
import random
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.record import redaction
from harness.ui import troubleshooting as ts
from tests.support import signin
from tests.support import trouble_world as tw
from tests.support.github_world import get

# --------------------------------------------------------------------- helpers


# Returns: the UI's runs root.
def _runs(ui) -> Path:
    return Path(ui["state"].runs_root)


# Returns: (status, headers, body) of a GET of path, whatever the status. session None uses
#   the signed-in session; "" sends no session header.
def _raw(ui, path: str, *, session: str | None = None):
    headers = signin.headers(ui["session"]) if session is None else ({"X-Haskap-Session": session} if session else {})
    req = urllib.request.Request(ui["base"] + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


# Returns: the run's downloaded report.
# Errors: Raises AssertionError unless the status is 200.
def _report(ui, run_id: str) -> dict:
    status, _headers, body = _raw(ui, f"/api/run/{run_id}/report")
    assert status == 200, body[:300]
    return json.loads(body)


# Returns: the run's troubleshooting endpoint answer.
def _summary(ui, run_id: str) -> dict:
    return get(ui, f"/api/run/{run_id}/troubleshooting")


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


PLANTED = [tw.ZAI_KEY, tw.OPENAI_KEY, tw.ANTHROPIC_KEY, tw.SESSION_ID, "PlantedSetupTokenAbCdEfGhIjKlMnOpQrStUvWxYz",
           "482913"]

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


# Checks that no planted secret or the signed-in session id reaches the report, the
#   troubleshooting summary or the raw records, and that the report still says who failed on
#   what.
def test_a_planted_run_reaches_neither_the_page_nor_the_file_with_a_secret(ui):
    tw.planted_secrets(_runs(ui))
    # The signed-in session id, written into a record with no header name
    # around it: only knowing it can remove it.
    log = _runs(ui) / "run-secrets" / "audit.jsonl"
    with open(log, "a") as fh:
        fh.write(json.dumps({"ts": tw.at(9), "run_id": "run-secrets", "event": "steering_applied", "action": "note",
                             "text": f"copied from the browser: {ui['session']}"}) + "\n")
    for path in ("/api/run/run-secrets/report", "/api/run/run-secrets/troubleshooting",
                 "/api/run/run-secrets/records?op=all"):
        status, _h, body = _raw(ui, path)
        assert status == 200, path
        text = body.decode()
        for secret in [*PLANTED, ui["session"]]:
            assert secret not in text, (path, secret)
        json.loads(text)
    rep = _report(ui, "run-secrets")
    assert rep["redaction"]["values_removed"] >= 8 and "claim" in rep["redaction"]
    # What it kept is still useful: who failed, on what, with the key gone.
    prob = {p["kind"]: p for p in rep["summary"]["what_failed"]}
    assert prob["agent_failed"]["agent"] == "builder-a" and "AuthenticationError" in prob["agent_failed"]["message"]
    assert prob["provider_error"]["connection"] == "GLM API" and prob["provider_error"]["http_status"] == 401


# Checks that raw records on request are redacted, name a damaged line, and are redacted
#   when read by operation too.
def test_raw_records_on_request_are_redacted_and_tolerant_of_a_damaged_line(ui):
    run = tw.planted_secrets(_runs(ui))
    with open(run / "audit.jsonl", "a") as fh:
        fh.write("{not json at all\n")
    body = get(ui, "/api/run/run-secrets/records?op=all")
    assert body["damaged"]["audit.jsonl"][0]["why"] == "is not JSON"
    assert PLANTED[0] not in json.dumps(body) and len(body["audit"]) > 5
    by_op = get(ui, "/api/run/run-secrets/records?op=agent:builder:builder-a:candidate-a:1")
    assert tw.OPENAI_KEY not in json.dumps(by_op)


# ------------------------------------------------------------------- binding

# Checks that each report is bound to its own run and holds nothing of another, is served as
#   an attachment with the run's name, and that unknown or path-like run ids answer 404.
def test_a_report_is_the_report_of_the_run_asked_for_and_of_no_other(ui):
    tw.mixed_team_completed(_runs(ui))
    tw.plan_limit_pause(_runs(ui))
    a, b = _report(ui, "run-mixed"), _report(ui, "run-limit")
    assert a["run_id"] == "run-mixed" and b["run_id"] == "run-limit"
    assert a["binding"]["ok"] and b["binding"]["ok"]
    text_a, text_b = json.dumps(a), json.dumps(b)
    assert "run-limit" not in text_a and "glm-coding" not in text_a
    assert "run-mixed" not in text_b and "claude-sonnet-5" not in text_b and "gpt-5.6-terra" not in text_b
    status, headers, _body = _raw(ui, "/api/run/run-limit/report")
    assert headers["Content-Disposition"] == 'attachment; filename="haskap-run-run-limit-report.json"'
    for bad in ("run-nope", "..", "..%2F..%2Fetc", "run-mixed%2F..%2Frun-limit", "run-mixed/x"):
        status, _h, _b = _raw(ui, f"/api/run/{bad}/report")
        assert status == 404, bad


# Checks that records naming another run in a run's directory make the binding not ok,
#   listed and named in the gaps, while the directory decides the report's run.
def test_records_in_a_directory_that_name_another_run_are_flagged_not_trusted(ui):
    run = tw.mixed_team_completed(_runs(ui))
    lines = (run / "audit.jsonl").read_text().splitlines()
    swapped = [json.dumps({**json.loads(x), "run_id": "run-someone-else"}) if i % 7 == 3 else x
               for i, x in enumerate(lines)]
    (run / "audit.jsonl").write_text("\n".join(swapped) + "\n")
    rep = _report(ui, "run-mixed")
    assert rep["run_id"] == "run-mixed", "the directory decides whose report it is"
    assert rep["binding"]["ok"] is False and "run-someone-else" in rep["binding"]["record_run_ids"]
    assert any("another run" in g for g in rep["summary"]["gaps"])


# Checks that a restarted run names its origin, the origin names its restart, and the
#   restart does not borrow the origin's agents.
def test_a_restarted_run_names_its_origin_and_the_origin_names_its_restarts(ui):
    tw.mixed_team_completed(_runs(ui))
    tw.restarted(_runs(ui), origin="run-mixed")
    again, origin = _report(ui, "run-resumed"), _report(ui, "run-mixed")
    assert again["summary"]["resumed"]["from"] == "run-mixed"
    assert origin["summary"]["resumed"]["resumed_by"] == ["run-resumed"]
    assert origin["summary"]["recovery"]["already_resumed_as"] == ["run-resumed"]
    assert again["run_id"] == "run-resumed"
    assert "claude-sonnet-5" not in json.dumps(again["summary"]["agents"]), \
        "the restarted run does not borrow its origin's agents"


# Checks that reports fetched concurrently for three runs are each bound to their own run
#   and name no other.
def test_concurrent_reports_for_different_runs_never_mix(ui):
    import threading

    tw.mixed_team_completed(_runs(ui))
    tw.plan_limit_pause(_runs(ui))
    tw.nested_delegation(_runs(ui))
    seen: dict[str, list] = {}

    # Fetches rid's report eight times into seen.
    def fetch(rid):
        for _ in range(8):
            seen.setdefault(rid, []).append(_report(ui, rid))

    threads = [threading.Thread(target=fetch, args=(r,)) for r in ("run-mixed", "run-limit", "run-nested")]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    for rid, reports in seen.items():
        assert len(reports) == 8 and all(r["run_id"] == rid and r["binding"]["ok"] for r in reports), rid
        others = {"run-mixed", "run-limit", "run-nested"} - {rid}
        assert not any(o in json.dumps(r["summary"]) for r in reports for o in others), rid


# Saves a Task Planner conversation with a recorded planner on the OpenAI API and spend,
#   with kw overriding fields.
# Returns: the saved session.
def _session(ui, sid="spec-aaaaaaaaaaaa", **kw):
    from harness.decide import spec_session

    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=sid, objective="fix totals", status="open",
                             turns=[spec_session.Turn("human", "fix the totals bug", "2026-10-08T12:00:00Z", "t1")],
                             repo_path="/home/owner/widgets", run_ids=kw.pop("run_ids", []),
                             planner={"model": "openai/gpt-5.6-terra", "route": "openai", "route_name": "OpenAI API",
                                      "route_kind": "api", "allowance_usd": 3.0, "authorized_at": "2026-10-08T11:59:00Z"},
                             spend_usd=0.42, **kw)
    spec_session.save(s, tickets)
    return s


# Checks that a historical Kimi run keeps the model, connection, billing and family it was
#   recorded with.
def test_a_historical_run_keeps_the_identity_it_was_recorded_with(ui):
    tw.historical_kimi(_runs(ui))
    s = _report(ui, "run-kimi")["summary"]
    by = {a["agent"]: a for a in s["agents"]}
    # It ran on Kimi Code through the Kimi sign-in (kimi_via=signin), and is
    # named as that, never as the membership key it did not use.
    assert (by["builder-a"]["model"], by["builder-a"]["connection"], by["builder-a"]["billing"]) == (
        "kimi-code/kimi-for-coding", "Kimi Code (Kimi sign-in)", "subscription")
    assert (by["builder-b"]["model"], by["builder-b"]["connection"], by["builder-b"]["billing"]) == (
        "kimi/kimi-k2", "Kimi Platform API", "api")
    assert by["builder-a"]["family"] == "moonshot", "its own family, not one inferred from what is connected today"


# Checks that a conversation report is bound to the conversation, shows its recorded Task
#   Planner and spend and the state of each run it led to, and that unknown or path-like ids
#   answer 404.
def test_a_conversation_report_is_its_own_and_reads_its_own_record(ui):
    tw.mixed_team_completed(_runs(ui))
    s = _session(ui, run_ids=["run-mixed", "run-gone"])
    rep = json.loads(_raw(ui, f"/api/session/{s.session_id}/report")[2])
    assert rep["conversation_id"] == s.session_id and rep["binding"] == {
        "requested": s.session_id, "record": s.session_id, "ok": True}
    tp = rep["summary"]["task_planner"]
    assert tp["model"] == "openai/gpt-5.6-terra" and tp["connection"] == "OpenAI API" and tp["allowance_usd"] == 3.0
    assert rep["summary"]["spending"]["spent_usd"] == 0.42
    runs = {r["run_id"]: r for r in rep["summary"]["runs"]}
    assert runs["run-mixed"]["state"] == "completed" and runs["run-gone"]["state"] == "no record here"
    assert _raw(ui, "/api/session/spec-bbbbbbbbbbbb/report")[0] == 404
    assert _raw(ui, "/api/session/..%2Fx/report")[0] == 404


# Checks that a conversation file copied under another name reports the conversation its
#   record names, with the binding not ok.
def test_a_conversation_file_copied_under_another_name_says_whose_it_is(ui):
    s = _session(ui)
    root = Path(ui["state"].tickets_root) / "sessions"
    (root / "spec-cccccccccccc.jsonl").write_bytes((root / f"{s.session_id}.jsonl").read_bytes())
    rep = json.loads(_raw(ui, "/api/session/spec-cccccccccccc/report")[2])
    assert rep["conversation_id"] == s.session_id, "the record decides"
    assert rep["binding"] == {"requested": "spec-cccccccccccc", "record": s.session_id, "ok": False}


# Checks that a Task Planner turn's failure detail is classified and cleaned by the same
#   redaction (a Z.ai key and an authorization header removed).
def test_a_turns_error_detail_is_cleaned_of_the_shapes_the_report_cleans():
    from harness.ui import server

    # Minimal conversation stand-in with no saved model and the balanced mode.
    class Session:
        spec_model = None
        mode = "balanced"

    out = server.classify_turn_failure(
        1, f"litellm.AuthenticationError: GLMException 401 bad key {tw.ZAI_KEY}; Authorization: Bearer "
           "PlantedBearerValue0123456789abcdef", Session(), 3.0)
    assert out["failure"] == "auth" and out["provider"] == "glm" and out["error"].startswith("Z.ai (GLM)")
    assert tw.ZAI_KEY not in out["detail"] and "PlantedBearerValue" not in out["detail"]


# Checks that an unreadable conversation file still gets a report marked unreadable, with
#   its header, evidence digest and gaps.
def test_a_conversation_file_this_version_cannot_open_still_gets_a_report(ui):
    root = Path(ui["state"].tickets_root) / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    (root / "spec-dddddddddddd.jsonl").write_text(
        json.dumps({"v": 4, "session_id": "spec-dddddddddddd", "status": "closed", "spend_usd": 1.5}) + "\nnot json\n")
    status, _h, body = _raw(ui, "/api/session/spec-dddddddddddd/report")
    rep = json.loads(body)
    assert status == 200 and rep["unreadable"] and rep["header"]["status"] == "closed"
    # The gap is said, not inferred: the file is marked unreadable and its evidence still listed.
    assert rep["evidence"][0]["sha256"] and rep["summary"]["gaps"], rep["summary"]


# -------------------------------------------------------- tolerant readers

# Checks that reading a damaged run writes, rewrites and creates nothing in its directory,
#   names the damaged line in records, gaps and evidence, shows what is readable, and leads
#   with read-only wording and no action.
def test_a_damaged_line_is_skipped_named_and_the_file_is_left_exactly_as_it_was(ui):
    run = tw.damaged(_runs(ui))
    # Returns: each file of the run with its sha256 and modification time.
    def snapshot():
        return {str(p.relative_to(run)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                for p in sorted(run.rglob("*")) if p.is_file()}

    before = snapshot()
    rep = _report(ui, "run-damaged")
    _summary(ui, "run-damaged")
    get(ui, "/api/run/run-damaged/records?op=all")
    assert snapshot() == before, "reading wrote nothing, rewrote nothing and created nothing in the run's directory"
    before = (before["audit.jsonl"][0],)
    after = (snapshot()["audit.jsonl"][0],)
    assert before == after
    assert rep["records"]["audit"]["damaged_lines"] == [6]
    assert rep["audit_damaged_lines"] == [{"line": 6, "why": "is not JSON"}]
    assert any("damaged line" in g for g in rep["summary"]["gaps"])
    assert {a["agent"] for a in rep["summary"]["agents"]} == {"builder-a", "builder-b"}, "what is readable is shown"
    ev = next(e for e in rep["evidence"] if e["file"] == "audit.jsonl")
    assert ev["damaged_lines"] == [6] and ev["sha256"] == before[0]
    assert "damaged" in rep["summary"]["recovery"]["what_to_do"]
    assert "approved, published or resumed" in rep["summary"]["headline"], "said first, as the run list says it"
    assert rep["summary"]["recovery"]["action"] == "" and rep["summary"]["status"] == "unreadable"


# Checks that an unfinished last line reads as a running log, not damage, and the agent
#   shows no end recorded.
def test_an_unfinished_last_line_is_a_running_log_not_a_damaged_one(ui):
    tw.running(_runs(ui))
    rep = _report(ui, "run-live")
    s = rep["summary"]
    assert s["running"] is True and s["state"] == "running"
    assert any("unfinished line" in g for g in s["gaps"]) and not any("damaged" in g for g in s["gaps"])
    assert rep["records"]["audit"]["unfinished_last_line"] is True and rep["records"]["audit"]["damaged_lines"] == []
    assert [a["agent"] for a in s["agents"]] == ["builder-a"] and s["agents"][0]["outcome"] == "no end recorded"


# Checks that a run of another schema (an unsupported development version's) gets a report
#   with the unsupported sentence and nothing read from its records, and that its records
#   are kept as written.
def test_an_unsupported_schema_report_reads_nothing_of_its_records(ui):
    from harness.record import run_build

    run = tw.old_schema(_runs(ui))
    before = (run / "audit.jsonl").read_bytes()
    rep = _report(ui, "run-old")
    assert rep["summary"] is None and rep["unsupported"] is True and rep["error"] == run_build.SENTENCE
    assert "audit_records" not in rep and "candidates" not in rep
    assert "openai/gpt-4o" not in json.dumps(rep), "nothing of the record is shown"
    assert (run / "audit.jsonl").read_bytes() == before


# Checks that an empty or binary log still yields a report with a headline and no agents.
def test_a_log_with_nothing_readable_still_yields_a_report(ui):
    for name, content in (("run-empty", ""), ("run-binary", "\x00\x01\x02 not a log\n\xff\xfe\n")):
        d = _runs(ui) / name
        d.mkdir(parents=True)
        (d / "audit.jsonl").write_text(content, errors="ignore")
        rep = _report(ui, name)
        assert rep["run_id"] == name and rep["summary"]["headline"], name
        assert rep["summary"]["agents"] == []


# Checks that an unreadable workflow file and a log replaced by a symbolic link (never
#   followed) are named in the gaps and evidence, and the rest is still read.
def test_an_unreadable_or_replaced_file_is_named_and_does_not_stop_the_report(ui):
    run = tw.mixed_team_completed(_runs(ui))
    (run / "workflow.json").write_text("{ this is not json")
    (run / "proxy.jsonl").unlink()
    (run / "proxy.jsonl").symlink_to("/etc/hostname")           # a link, never followed
    rep = _report(ui, "run-mixed")
    gaps = " ".join(rep["summary"]["gaps"])
    ev = {e["file"]: e for e in rep["evidence"]}
    # Each file is named among the gaps, and its evidence entry carries the problem.
    assert "workflow.json" in gaps and "proxy.jsonl" in gaps, gaps
    assert ev["workflow.json"]["problem"] and ev["proxy.jsonl"]["problem"]
    assert ev["proxy.jsonl"]["present"] and "not a regular file" in ev["proxy.jsonl"]["problem"]
    assert "problem" in ev["workflow.json"]
    assert rep["summary"]["agents"], "the rest is still read"


# Checks that harness audit prints a damaged run's records and the skipped line, fails for
#   an unknown run without creating its directory, prints a summary with --summary, and does
#   not change the log.
def test_the_audit_command_reads_tolerantly_and_creates_nothing(tmp_path, monkeypatch, capsys):
    from harness import cli

    runs = tmp_path / "runs"
    run = tw.damaged(runs)
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {"runs_root": runs})())
    assert cli.main(["audit", "run-damaged"]) == 0
    out = capsys.readouterr()
    assert out.out.count('"event"') > 12 and "1 damaged line(s) were skipped (line 6)" in out.err
    assert cli.main(["audit", "run-typo"]) == 1
    assert "run-typo" in capsys.readouterr().err and not (runs / "run-typo").exists(), \
        "a read does not make a run directory"
    assert cli.main(["audit", "run-damaged", "--summary"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["run_id"] == "run-damaged" and summary["summary"]["agents"]
    assert (run / "audit.jsonl").read_text().count("this line was cut") == 1


# ------------------------------------------------------ the summary's content

# Checks, with today's settings readers made to fail, that the summary names each agent's
#   model, connection, billing and family from its recorded calls, with the spend and
#   approved allowance.
def test_the_summary_names_each_agent_its_model_connection_and_billing_from_its_calls(ui, monkeypatch):
    tw.mixed_team_completed(_runs(ui))
    # Settings today say something else, or nothing: the report must not look.
    from harness.providers import accounts
    from harness.runtime import agent_profiles as profiles

    # Errors: Always raises AssertionError (the report consulted today's settings).
    def boom(*a, **kw):
        raise AssertionError("the troubleshooting report consulted today's settings")

    monkeypatch.setattr(accounts, "routes", boom)
    monkeypatch.setattr(profiles, "views", boom, raising=False)
    monkeypatch.setattr(profiles, "saved", boom, raising=False)
    monkeypatch.setattr(profiles, "get", boom, raising=False)
    s = _report(ui, "run-mixed")["summary"]
    by = {a["agent"]: a for a in s["agents"]}
    assert (by["builder-a"]["model"], by["builder-a"]["connection"], by["builder-a"]["billing"]) == (
        "anthropic/claude-sonnet-5", "Claude subscription", "subscription")
    assert (by["builder-b"]["model"], by["builder-b"]["connection"], by["builder-b"]["billing"]) == (
        "openai/gpt-5.6-terra", "OpenAI API", "api")
    assert by["builder-a"]["family"] == "anthropic" and by["builder-b"]["family"] == "openai"
    assert {r["slot"]: r["connection"] for r in s["routes_started_on"]} == {
        "builder-a": "Claude subscription", "builder-b": "OpenAI API"}
    assert s["spending"]["spent_usd"] == 0.12 and s["contributing_families"] == ["anthropic", "openai"]
    assert s["spending"]["approved_at_start"]["approved"] == 5.0


# Checks that a plan-limit pause names the failing agent, model, connection and billing, a
#   headline in names, the recovery action, the billing move to paused, the verified
#   checkpoint, the limit's reset and the saved work.
def test_a_plan_limit_pause_says_what_failed_where_what_is_saved_and_what_can_be_done(ui):
    tw.plan_limit_pause(_runs(ui))
    s = _summary(ui, "run-limit")["summary"]
    first = s["what_failed"][0]
    assert (first["kind"], first["agent"], first["model"], first["connection"], first["billing"]) == (
        "plan_limit", "builder-a", "glm-coding/glm-5.3", "GLM Coding Plan", "subscription")
    assert "usage_limit" in first["message"]
    assert s["state"] == "stopped" and s["status"] == "paused_limit"
    assert "Builder" in s["headline"] and "GLM-5.3" in s["headline"] and "GLM Coding Plan" in s["headline"]
    assert "builder-a" not in s["headline"] and "glm-coding/" not in s["headline"], "names, not identifiers"
    assert s["recovery"]["action"] == "continue_limit" and s["recovery"]["what_to_do"]
    assert s["recovery"]["as_of"] == "when this report was made"
    [move] = [t for t in s["transitions"] if t["kind"] == "billing"]
    assert move["to"]["label"] == "paused" and move["failure"]["kind"] == "usage_limit"
    cp = s["checkpoints"][0]
    assert cp["verified"] is True and cp["content"]["provider"] == "glm-coding"
    assert any(l["connection"] == "GLM Coding Plan" and l["reset_at"] for l in s["limits"])
    assert s["saved_work"]["completed_roles"] == 0 and s["saved_work"]["checkpoints"] == 1


# Checks that an edited checkpoint is shown as it is and marked not verified.
def test_a_checkpoint_that_no_longer_matches_its_recorded_digest_is_said_not_trusted(ui):
    run = tw.plan_limit_pause(_runs(ui))
    (run / "checkpoints" / "1.json").write_text('{"n": 1, "kind": "plan_limit", "provider": "someone-else"}\n')
    cp = _report(ui, "run-limit")["summary"]["checkpoints"][0]
    assert cp["verified"] is False and cp["content"]["provider"] == "someone-else", "shown as it is, and marked"


# Checks that a chain fallback is shown with its from and to entries, cause, allowance and
#   the checks that applied, both models in the order they ran, and the failure as handled.
def test_a_fallback_along_the_saved_chain_is_shown_with_its_cause_and_checks(ui):
    tw.chain_fallback(_runs(ui))
    s = _report(ui, "run-chain")["summary"]
    [move] = [t for t in s["transitions"] if t["kind"] == "chain"]
    assert move["outcome"] == "switched" and move["agent"] == "builder-a"
    assert (move["from"]["model"], move["from"]["connection"]) == ("glm-coding/glm-5.3", "GLM Coding Plan")
    assert (move["to"]["model"], move["to"]["connection"]) == ("glm/glm-5.3", "GLM API")
    assert move["cause"] == "GLM Coding Plan usage limit" and move["allowance_admitted"] is True
    assert set(move["checks"]) == {"capability", "availability", "spending"}, "a check that did not apply is not listed"
    agent = s["agents"][0]
    assert [x["model"] for x in agent["ran_on"]] == ["glm-coding/glm-5.3", "glm/glm-5.3"], "both, in the order they ran"
    assert "glm/glm-5.3" in s["what_failed"][0]["handled"], "handled by moving the work to the next entry"
    assert "handled" in s["headline"]
    assert any(t["kind"] == "billing" and t["to"]["label"] == "api_fallback" for t in s["transitions"])


# Checks that an exhausted chain lists each entry with its outcome and reason, is listed
#   once among the failures, and leads the headline by name.
def test_an_exhausted_chain_names_each_entry_and_why_it_could_not_run_the_work(ui):
    tw.chain_exhausted(_runs(ui))
    s = _report(ui, "run-exhausted")["summary"]
    [x] = s["chain_exhausted"]
    assert x["agent"] == "builder-a" and x["limit"] is True and x["action"] == "paused" and x["reset_at"]
    assert [(e["model"], e["connection"], e["outcome"]) for e in x["entries"]] == [
        ("glm-coding/glm-5.3", "GLM Coding Plan", "failed"), ("glm/glm-5.3", "GLM API", "skipped")]
    assert x["entries"][1]["failed_checks"] == ["spending"] and "allowance" in x["entries"][1]["reason"]
    kinds = [p["kind"] for p in s["what_failed"]]
    assert kinds == ["chain_exhausted"], "the same stop is not listed twice"
    assert s["what_failed"][0]["label"] in s["headline"] and "builder-a" not in s["headline"]


# Checks that nested helpers form a tree under the agent that asked, each with its model,
#   connection, billing, family and status, and that a failed helper is listed as failed,
#   not resumable.
def test_nested_helpers_show_each_ones_model_connection_family_and_what_asked_for_it(ui):
    tw.nested_delegation(_runs(ui))
    d = _report(ui, "run-nested")["summary"]["delegation"]
    assert d["count"] == 3 and d["deepest"] == 2 and d["families"] == ["anthropic", "openai", "zai"]
    [root] = d["tree"]
    assert root["agent"] == "builder-a"
    kids = {n["id"]: n for n in root["children"]}
    assert set(kids) == {"h1", "h2"}
    assert (kids["h1"]["model"], kids["h1"]["connection"], kids["h1"]["billing"], kids["h1"]["family"]) == (
        "openai/gpt-5.6-terra", "OpenAI API", "api", "openai")
    assert (kids["h2"]["model"], kids["h2"]["connection"]) == ("glm-coding/glm-5.3", "GLM Coding Plan")
    [grand] = kids["h2"]["children"]
    assert grand["id"] == "h2.1" and grand["status"] == "failed" and grand["connection"] == "Anthropic API"
    assert kids["h1"]["integrated"] is True
    assert d["checkpoint"]["failed"] == ["h2.1"] and d["checkpoint"]["resumable"] == []
    assert any(p["kind"] == "helper" and p["agent"] == "h2.1" for p in _report(ui, "run-nested")["summary"]["what_failed"])


# Checks that the pictures the run keeps and where picture bytes went come from the records,
#   and that a request carrying picture bytes to a text-only model is warned about.
def test_how_a_picture_was_read_and_where_its_bytes_went_is_recorded_not_assumed(ui):
    run = tw.vision_run(_runs(ui))
    s = _report(ui, "run-vision")["summary"]
    [pic] = s["vision"]["pictures"]
    assert (pic["file"], pic["attachment"], pic["state"], pic["sha256"]) == (
        "screenshot.png", "att-1", "shown to the Task Planner", "a" * 64)
    assert "warning" not in s["vision"]
    assert s["vision"]["request_images_by_model"] == {"openai/gpt-5.6-terra": 1}
    # A request that carried picture bytes to a text-only family is called out.
    tw.jsonl_append(run, "requests.jsonl", {"run_id": "run-vision", "role": "builder", "provider": "glm",
                                            "model": "glm/glm-5.3", "images": ["att-1"], "request_id": "req-3"})
    warned = _report(ui, "run-vision")["summary"]["vision"]
    assert "glm/glm-5.3" in warned["warning"]


# Checks that later spending approvals are listed with their states and amounts, without
#   idempotency keys, and the checkpoint's decision is shown.
def test_later_approvals_of_more_spending_are_listed_with_their_amounts(ui):
    run = tw.plan_limit_pause(_runs(ui))
    tw.jsonl_append(run, "authorisations.jsonl",
                    {"state": "approved", "approval_id": "ap-1", "checkpoint_id": "cp1-aaaaaaaaaa", "amount_usd": 4.0,
                     "envelope_before": 40.0, "envelope_after": 44.0, "ts": tw.T0.timestamp() + 60, "key": "idem-1"},
                    {"state": "applied", "approval_id": "ap-1", "checkpoint_id": "cp1-aaaaaaaaaa", "amount_usd": 4.0,
                     "new_run_id": "run-resumed", "ts": tw.T0.timestamp() + 90})
    s = _report(ui, "run-limit")["summary"]
    assert [(a["state"], a["amount_usd"]) for a in s["spending"]["approvals"]] == [("approved", 4.0), ("applied", 4.0)]
    assert "idem-1" not in json.dumps(s), "an idempotency key is not part of the story"
    assert s["checkpoints"][0]["decision"]["state"] == "applied"


# Checks that the span log's hash chain is verified and that a modified span makes it a
#   listed integrity problem.
def test_the_span_log_chain_is_verified_and_a_modified_span_is_a_problem(ui):
    run = tw.mixed_team_completed(_runs(ui))
    tw.spans(run, {"span_id": "s1", "model": "anthropic/claude-sonnet-5", "provider": "anthropic"},
             {"span_id": "s2", "model": "openai/gpt-5.6-terra", "provider": "openai"})
    ok = _report(ui, "run-mixed")["summary"]["integrity"]["spans_chain"]
    assert ok["ok"] is True and "2 spans" in ok["detail"]
    lines = (run / "spans.jsonl").read_text().splitlines()
    (run / "spans.jsonl").write_text("\n".join([lines[0].replace("claude-sonnet-5", "claude-opus-5"), lines[1]]) + "\n")
    rep = _report(ui, "run-mixed")
    assert rep["summary"]["integrity"]["spans_chain"]["ok"] is False
    assert any(p["kind"] == "integrity" and "hash chain" in p["label"] for p in rep["summary"]["what_failed"])


# Checks that the evidence list carries each file's sha256 as on disk, its record counts and
#   absent files.
def test_the_evidence_list_carries_each_files_digest_as_it_is_on_disk(ui):
    run = tw.chain_fallback(_runs(ui))
    rep = _report(ui, "run-chain")
    ev = {e["file"]: e for e in rep["evidence"]}
    assert ev["audit.jsonl"]["sha256"] == hashlib.sha256((run / "audit.jsonl").read_bytes()).hexdigest()
    assert ev["audit.jsonl"]["records"] == rep["records"]["audit"]["count"] > 5
    assert ev["proxy.jsonl"]["records"] == 1 and ev["workflow.json"]["present"] is False
    assert rep["records"]["audit"]["by_event"]["chain_transition"] == 1


# Checks that the troubleshooting summary carries no audit records while the download
#   carries all of them, with the same summary.
def test_the_summary_alone_is_small_and_the_download_carries_every_record(ui):
    tw.mixed_team_completed(_runs(ui))
    summary, report = _summary(ui, "run-mixed"), _report(ui, "run-mixed")
    assert "audit_records" not in summary and len(report["audit_records"]) == report["records"]["audit"]["count"]
    assert summary["summary"] == report["summary"] or summary["summary"].keys() == report["summary"].keys()
    assert summary["run_id"] == report["run_id"] == "run-mixed"


# Checks that every kind of run's report downloads as uncached JSON with the run's file
#   name, belongs to the run, and carries the current report version.
@pytest.mark.parametrize("scenario", ["mixed_team_completed", "plan_limit_pause", "chain_fallback", "chain_exhausted",
                                      "nested_delegation", "vision_run", "running", "damaged",
                                      "planted_secrets"])
def test_every_kind_of_run_makes_a_report_that_downloads_and_belongs_to_it(ui, scenario):
    run = getattr(tw, scenario)(_runs(ui))
    status, headers, body = _raw(ui, f"/api/run/{run.name}/report")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert headers["Content-Disposition"] == f'attachment; filename="haskap-run-{run.name}-report.json"'
    assert headers["Cache-Control"] == "no-store"
    rep = json.loads(body)
    assert rep["run_id"] == run.name and rep["kind"] == "run" and rep["summary"]["headline"]
    assert rep["report_version"] == ts.REPORT_VERSION and rep["binding"]["ok"] is True


# Checks that the report, summary and raw records answer 401 without a session or with an
#   invalid one.
def test_the_report_needs_the_owner_session(ui):
    tw.mixed_team_completed(_runs(ui))
    for path in ("/api/run/run-mixed/report", "/api/run/run-mixed/troubleshooting", "/api/run/run-mixed/records?op=all"):
        assert _raw(ui, path, session="")[0] == 401, path
        assert _raw(ui, path, session="not-a-session")[0] == 401, path
