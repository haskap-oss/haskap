# tests/entries/test_keys_only_at_signin.py
# Purpose: A key that a service takes in a request's body is put in where the service signs in and nowhere else
#   (harness.entries.intercept: Service.body): each account's sign-in as its documentation or its own program writes it, and
#   never a message, a file or a record, which the service would keep and show to others.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import json
import struct
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from harness.custom_entries import accounts as own
from harness.custom_entries.refusals import CustomRefused
from harness.entries import accounts, intercept
from tests.entries.test_machine_keys import _connect, _manifest, _Svc, _WayOut

REAL, SHOWN = "real-key-0123456789-abcdefgh", "shown-key-9876543210-hgfedcb"
JSON, FORM = "application/json", "application/x-www-form-urlencoded"

# (account, address, what signs in there): a body in JSON, a form (a str), or a websocket's message ("wss").
SIGN_INS = [
    ("elevenlabs", "wss/v1/text-to-speech/v1/stream-input?model_id=m", {"text": " ", "xi_api_key": SHOWN}),
    ("tavily", "/search", {"query": "q", "api_key": SHOWN}), ("tavily", "/extract", {"urls": ["u"], "api_key": SHOWN}),
    ("blender-mcp-premium", "/functions/v1/premium/activate", {"license_key": SHOWN, "device_name": "pc"}),
    ("matomo", "/index.php", urlencode({"module": "API", "token_auth": SHOWN})),
    ("matomo", "/stats/index.php", urlencode({"module": "API", "token_auth": SHOWN})),
    ("matomo", "/matomo.php", {"requests": ["?idsite=1"], "token_auth": SHOWN}),
    ("indexnow", "/indexnow", {"host": "h", "key": SHOWN, "urlList": ["u"]}),
    ("modelslab", "/api/v6/images/text2img", {"key": SHOWN, "prompt": "p"}), ("modelslab", "/api/v6/images/fetch/12", {"key": SHOWN}),
    ("discord", "wss/?v=10&encoding=json", {"op": 2, "d": {"token": SHOWN, "intents": 1}}),
    ("discord", "wss/?v=10&encoding=json", {"op": 6, "d": {"token": SHOWN, "session_id": "s", "seq": 1}}),
    ("hermes-dingtalk", "/v1.0/oauth2/accessToken", {"appKey": "k", "appSecret": SHOWN}),
    ("hermes-dingtalk", "/v1.0/gateway/connections/open", {"clientId": "k", "clientSecret": SHOWN}),
    ("qwen-dingtalk", "/v1.0/gateway/connections/open", {"clientId": "k", "clientSecret": SHOWN}),
    ("hermes-feishu", "/open-apis/auth/v3/tenant_access_token/internal", {"app_id": "a", "app_secret": SHOWN}),
    ("hermes-feishu", "/callback/ws/endpoint", {"AppID": "a", "AppSecret": SHOWN}),
    ("qwen-feishu", "/open-apis/auth/v3/app_access_token", {"app_id": "a", "app_secret": SHOWN}),
    ("qwen-feishu", "/callback/ws/endpoint", {"AppID": "a", "AppSecret": SHOWN}),
    ("hermes-matrix", "/_matrix/client/v3/login", {"type": "m.login.password", "password": SHOWN}),
    ("hermes-matrix", "/_matrix/client/v3/keys/device_signing/upload", {"auth": {"type": "m.login.password", "password": SHOWN}}),
    ("hermes-mattermost", "wss/api/v4/websocket", {"seq": 1, "action": "authentication_challenge", "data": {"token": SHOWN}}),
    ("hermes-qqbot", "/app/getAppAccessToken", {"appId": "1", "clientSecret": SHOWN}),
    ("qwen-qqbot", "/app/getAppAccessToken", {"appId": "1", "clientSecret": SHOWN}),
    ("hermes-teams", "/tenant-1/oauth2/v2.0/token", urlencode({"client_secret": SHOWN, "grant_type": "client_credentials"})),
    ("azure-app", "/tenant-1/oauth2/v2.0/token", urlencode({"client_secret": SHOWN, "grant_type": "client_credentials"})),
    ("hermes-wecom", "wss/", {"cmd": "aibot_subscribe", "body": {"bot_id": "b", "secret": SHOWN}}),
    ("qwen-wecom", "wss/", {"cmd": "aibot_subscribe", "body": {"bot_id": "b", "secret": SHOWN}}),
    ("lhci-github-app", "/githubAppPostStatusCheck", {"slug": "a/b", "token": SHOWN}),
    ("amplitude-api", "/2/httpapi", {"api_key": SHOWN, "events": []}), ("amplitude-api", "/batch", {"api_key": SHOWN, "events": []}),
    ("amplitude-api", "/identify", urlencode({"api_key": SHOWN, "identification": "[]"})),
    ("hotjar", "/v1/oauth/token", urlencode({"client_id": "c", "client_secret": SHOWN})),
    ("kit", "/v3/forms/1/subscribe", {"api_key": SHOWN, "email": "e"}), ("kit", "/v3/broadcasts", {"api_secret": SHOWN, "subject": "s"}),
    ("mixpanel", "/track", [{"event": "a", "properties": {"token": SHOWN}}, {"event": "b", "properties": {"token": SHOWN}}]),
    ("mixpanel", "/engage", [{"$token": SHOWN, "$set": {}}]), ("mixpanel", "/engage", {"$token": SHOWN, "$set": {}}),
    ("mixpanel", "/groups", [{"$token": SHOWN, "$group_key": "c"}]), ("mixpanel", "/groups", {"$token": SHOWN, "$group_key": "c"}),
    ("snov", "/v1/oauth/access_token", {"client_id": "c", "client_secret": SHOWN}),
    ("zoominfo", "/authenticate", {"username": "u", "password": SHOWN}),
    ("deepl", "/v2/translate", urlencode({"auth_key": SHOWN, "text": "t"})),
    ("lamin", "/functions/v1/get-jwt-v1", {"api_key": SHOWN}),
]


# Returns: (``body`` as it leaves the gate for ``account``'s service at ``at``, what was put in).
def _sent(account: str, at: str, body, ctype: str = "") -> tuple[str, list]:
    swap, used = SimpleNamespace(account=account, service=intercept.SERVICES[account], placeholder=SHOWN, value=REAL, kind="text"), []
    text = body if isinstance(body, str) else json.dumps(body)
    ws = at.startswith("wss")
    taking = intercept._taking([swap], at[3:] if ws else at, ws)
    return intercept._body(text.encode(), ctype or (FORM if isinstance(body, str) else JSON), taking, used).decode(), used


@pytest.mark.parametrize(("account", "at", "body"), SIGN_INS, ids=[f"{a} {p}" for a, p, _b in SIGN_INS])
def test_each_account_signs_in_as_its_service_says(account, at, body):
    sent, used = _sent(account, at, body)
    was = body if isinstance(body, str) else json.dumps(body)
    assert sent == was.replace(SHOWN, REAL) and REAL in sent and set(used) == {(account, "body")}


def test_every_account_with_a_key_in_a_body_is_among_them():
    assert {a for a, s in intercept.SERVICES.items() if s.body} == {a for a, _p, _b in SIGN_INS}
    assert set(accounts.ACCOUNTS) >= {a for a, _p, _b in SIGN_INS}


# The same words anywhere else: another address, one that only looks like the sign-in's, a file, deeper in the body.
@pytest.mark.parametrize(("account", "at", "body"), SIGN_INS, ids=[f"{a} {p}" for a, p, _b in SIGN_INS])
def test_it_is_put_in_nowhere_else(account, at, body):
    path, _, query = at.removeprefix("wss").partition("?")
    others = ["/upload/files", path + "#x", path + "/../x", "/x/.." + path, path.replace("/", "//", 1), path + "%20", path + ";x"]
    for other in others:
        if account != "matomo" or not other.startswith("//"):
            assert SHOWN in _sent(account, other + ("?" + query if query else ""), body)[0], other
    if at.startswith("wss"):
        assert SHOWN in _sent(account, path, body)[0]                                     # (A request, no websocket.)
    upload = f"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a\"\r\n\r\n{json.dumps(body)}\r\n--B--\r\n"
    assert _sent(account, at, upload, "multipart/form-data; boundary=B") == (upload, [])
    assert _sent(account, at, upload, JSON) == (upload, [])
    for inside in ({"note": body}, [[body]], {"text": json.dumps(body)}):
        assert _sent(account, at, inside, JSON) == (json.dumps(inside), [])


@pytest.mark.parametrize(("account", "body"), [
    ("discord", {"op": 3, "d": {"token": SHOWN}}), ("hermes-mattermost", {"action": "user_typing", "data": {"token": SHOWN}}),
    ("hermes-wecom", {"cmd": "aibot_send_msg", "body": {"secret": SHOWN}})])
def test_a_websockets_other_messages_are_given_none(account, body):
    assert _sent(account, "wss/", body) == (json.dumps(body), [])


# What is beside the key is sent as it was written, however it is written.
def test_the_rest_of_the_body_stays_as_it_is():
    odd = ('\n{ "a" : 1e400, "token" : "%s" ,"b":[ ],"c":{}, "d":"\\u00e9 \\"token\\": \\"x\\"","client_secret":"%s", "password"\t:\t"%s","e":1.0E5}' % ((SHOWN,) * 3))
    assert _sent("hermes-matrix", "/_matrix/client/r0/login", odd, JSON)[0] == odd.replace(f'"password"\t:\t"{SHOWN}"', f'"password"\t:\t"{REAL}"')
    for broken in ("", "{", '{"password": "' + SHOWN + '"', "[" * 100_000, f'{{"password": "{SHOWN}", "a": ' + "[" * 100_000):
        assert _sent("hermes-matrix", "/_matrix/client/v3/login", broken, JSON) == (broken, [])


@pytest.fixture
def g(tmp_path, monkeypatch):
    saved = {"discord": {"DISCORD_BOT_TOKEN": REAL, "DISCORD_ALLOWED_USERS": "1"},
             "hermes-matrix": {"MATRIX_HOMESERVER": "https://matrix.example", "MATRIX_ACCESS_TOKEN": "a-token-0123456789-abcd", "MATRIX_PASSWORD": "pass-" + REAL}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(saved)))
    svc = _Svc(tmp_path, ("discord.com", "gateway.discord.gg", "matrix.example"))
    out = _WayOut(tmp_path, svc.port)
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(svc.cafile))
    plan = intercept.plan(_manifest("p", list(saved)))
    gate = intercept.KeyGate(out.path, plan.swaps, parent=tmp_path)
    (tmp_path / "gate-ca.pem").write_bytes(gate.ca_pem)
    yield SimpleNamespace(gate=gate, svc=svc, out=out, given=plan.given["p"], ca=str(tmp_path / "gate-ca.pem"))
    for x in (gate, out, svc):
        x.close()


# Through the gate: an upload and a message with the stand-in in them arrive so, the sign-in with the key.
def test_what_a_service_keeps_never_holds_the_key(g):
    def asked(host: str, line: str, ctype: str, body: str, *more: str) -> str:
        t = _connect(g, host)
        t.sendall("\r\n".join([f"{line} HTTP/1.1", f"Host: {host}", f"Content-Type: {ctype}", *more, f"Content-Length: {len(body)}", "", body]).encode())
        assert t.recv(64).startswith(b"HTTP/1.1 200")
        t.close()
        return g.svc.seen[-1].decode()

    bot, pw = g.given["DISCORD_BOT_TOKEN"], g.given["MATRIX_PASSWORD"]
    upload = f'--B\r\nContent-Disposition: form-data; name="files[0]"; filename="a.json"\r\n\r\n{{"token":"{bot}"}}\r\n--B--\r\n'
    got = asked("discord.com", "POST /api/v10/channels/1/messages", "multipart/form-data; boundary=B", upload, f"Authorization: Bot {bot}")
    assert f"Authorization: Bot {REAL}" in got and got.endswith(upload)
    kept = json.dumps({"msgtype": "m.text", "body": "hi", "password": pw})
    for line in ("PUT /_matrix/client/v3/rooms/!r/send/m.room.message/login", "POST /_matrix/media/v3/upload", "POST /_matrix/client/v3/x/../login"):
        assert asked("matrix.example", line, JSON, kept).endswith(kept), line
    assert asked("matrix.example", "POST /_matrix/client/v3/login", JSON, kept).endswith(kept.replace(pw, "pass-" + REAL))


# A websocket's first message, and a request that only says it is one.
@pytest.mark.parametrize(("op", "key"), [(2, REAL), (3, None)])
def test_a_websockets_sign_in_takes_it_and_no_other_message(g, op, key):
    bot = g.given["DISCORD_BOT_TOKEN"]
    said = json.dumps({"op": op, "d": {"token": bot}}).encode()
    t = _connect(g, "gateway.discord.gg")
    up = "GET /?v=10 HTTP/1.1\r\nHost: gateway.discord.gg\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
    t.sendall(f"{up}\r\n".encode())
    assert t.recv(4096).startswith(b"HTTP/1.1 101")
    t.sendall(b"\x81" + (bytes([0x80 | len(said)]) if len(said) < 126 else b"\xfe" + struct.pack("!H", len(said))) + b"\0\0\0\0" + said)
    assert t.recv(64).endswith(b"ok")
    t.close()
    assert json.loads(g.svc.frames[-1])["d"]["token"] == (key or bot)
    t = _connect(g, "discord.com")
    body = json.dumps({"op": 2, "d": {"token": bot}})
    t.sendall(f"POST /api/v10/x HTTP/1.1\r\nHost: discord.com\r\nUpgrade: websocket\r\nContent-Type: {JSON}\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
    t.recv(64)
    t.close()
    assert g.svc.seen[-1].decode().endswith(body)


@pytest.mark.parametrize("row", ["login password", "op=2 token", "/login", "wss", "", "/login a..b", "/login a b"])
def test_an_address_that_says_nothing_is_refused(row):
    with pytest.raises(ValueError, match="is no address with a field"):
        intercept.places((row,))


# A custom entry's own account names its sign-in the same way; one made before that, its field alone, goes on as it was, but
#   for uploads and what is deeper in a body.
def test_a_custom_entrys_own_account():
    row = {"id": "my-crm", "name": "My CRM", "what": "Reads your contacts.", "fields": [{"env": "CRM_KEY", "label": "Key"}], "hosts": ["api.crm.example"]}
    for body, where in ((["/login key"], {"/login": REAL, "/notes": SHOWN}), (["key"], {"/login": REAL, "/notes": REAL})):
        service = own.declared([{**row, "body": body}])[1]["my-crm"].service
        swap = SimpleNamespace(account="c", service=service, placeholder=SHOWN, value=REAL, kind="text")
        for at, key in where.items():
            taking = intercept._taking([swap], at)
            assert json.loads(intercept._body(json.dumps({"key": SHOWN, "n": {"key": SHOWN}}).encode(), JSON, taking, [])) == {"key": key, "n": {"key": SHOWN}}
            assert intercept._body(SHOWN.encode(), "multipart/form-data; boundary=B", taking, []) == SHOWN.encode()
    with pytest.raises(CustomRefused):
        own.declared([{**row, "body": ["login key"]}])


# Mixpanel's /import takes the project's token as a user's name, in the header.
def test_a_token_that_is_a_users_name_goes_on_being_put_in():
    swap, used = SimpleNamespace(account="mixpanel", service=intercept.SERVICES["mixpanel"], placeholder=SHOWN, value=REAL, kind="text", headers=()), []
    said = intercept._header("Authorization", "Basic " + base64.b64encode(f"{SHOWN}:".encode()).decode(), [swap], used)
    assert base64.b64decode(said.removeprefix("Basic ")) == f"{REAL}:".encode() and used == [("mixpanel", "header")]
