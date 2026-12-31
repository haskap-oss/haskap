// harness/platform/shared/native/src/runtime/proxy_send.rs
// Purpose: How Haskap's model proxy sends a request on, to its provider or to one of ChatGPT's own services: where it
//   goes, which of the client's headers go with it, the credential put in place of its grant, and what its answer is.
//   A redirect is never followed (it would carry the key elsewhere), and a local-only process reaches this computer
//   alone.
// Used by: runtime/proxy_request.rs, harness/runtime/proxy.py (_Handler._forward).

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::{Any, Dict, call, dict, string};
use crate::py::{Text, get, loads, or, said};
use crate::runtime::proxy::{Raw, aardvark_allowed, apps_listing, apps_refusal, unreadable};
use crate::runtime::proxy_ask::{
    Ask, Flow, Lost, PROXY, answer_with, error_body, if_there, lost, none, refuse, say, text_of,
    words_of,
};

const GUARD: &str = "harness.runtime.egress_guard";

// Codex Security's Cloud API and ChatGPT's Apps server (harness/runtime/proxy.py says what each is for).
pub const AARDVARK: &str = "/aardvark";
pub const APPS: &str = "/chatgpt-apps/backend-api";

// How a request that was sent was answered.
enum Answered<'py> {
    // With its status, its body (or the open answer) and its headers.
    With(Any<'py>, Any<'py>, Any<'py>),
    // With a redirect of this status, which was not followed.
    Elsewhere(i64),
    // Not sent: this process reaches only this computer.
    Local(Text),
}

// Sends ``request`` through Haskap's one way out. Returns: How it was answered; ``open`` says of an answer whether it is
//   passed on as it arrives, not read whole.
// Errors: What urllib raises where no answer came.
fn answered<'py>(
    request: Any<'py>,
    named: &Dict<'py>,
    open: impl FnOnce(&Any<'py>) -> PyResult<bool>,
) -> PyResult<Answered<'py>> {
    let py = request.py();
    let guard = py.import(GUARD)?;
    named.set_item("redirects", false)?;
    let got = match guard.getattr("urlopen")?.call((request,), Some(named)) {
        Ok(got) => got,
        Err(e) if e.matches(py, py.import("urllib.error")?.getattr("HTTPError")?)? => {
            let e = e.value(py);
            let code = e.getattr("code")?;
            let status: i64 = code.extract()?;
            if (300..400).contains(&status) {
                e.call_method0("close")?;
                return Ok(Answered::Elsewhere(status));
            }
            return Ok(Answered::With(
                code,
                e.call_method0("read")?,
                e.getattr("headers")?,
            ));
        }
        Err(e) if e.matches(py, guard.getattr("LocalOnlyRefused")?)? => {
            return Ok(Answered::Local(string(&e.value(py).getattr("reason")?)?));
        }
        Err(e) => return Err(e),
    };
    let (status, headers) = (got.getattr("status")?, got.getattr("headers")?);
    if open(&got)? {
        return Ok(Answered::With(status, got, headers));
    }
    let out = got.call_method0("read");
    got.call_method0("close")?;
    Ok(Answered::With(status, out?, headers))
}

fn request<'py>(
    py: Python<'py>,
    url: &Text,
    body: Option<&Any<'py>>,
    method: &Any<'py>,
) -> PyResult<Any<'py>> {
    let named = dict!(py, {"data" => body, "method" => method});
    py.import("urllib.request")?
        .getattr("Request")?
        .call((url,), Some(&named))
}

// Returns: ``held.get(key)`` as a text, "" for none.
fn named_text<'py>(held: &Any<'py>, key: &str) -> PyResult<Text> {
    crate::data::text(&get(held, key)?)
}

// Returns: Whether this process reaches this computer alone and ``url`` is not on it.
pub fn out_of_reach(py: Python<'_>, url: &Text) -> PyResult<bool> {
    const PATHS: &str = "harness.paths";
    Ok(call(py, PATHS, "local_only", ())?.is_truthy()?
        && !call(py, PATHS, "is_loopback", (url,))?.is_truthy()?)
}

// Sends a request upstream with its route's credential: to ``provider``'s entry in UPSTREAM for the region saved with
// ``key``, else to its official address there, on the handler's own path.
// Inputs: ``named`` holds what differs from a model's request read whole: "stream", "auth", "purpose", "method",
//   "content_type", "extra_headers", "strip_base" (the end of the address that is only its OpenAI-compatible API's),
//   "key_header" (the header another of its APIs takes the key in) and "base_url" (that API's address).
// Returns: Its answer's status, body (or, for a stream that was asked for, the open answer) and headers. A redirect is
//   answered 502; what may not leave this computer, or has no address, 403, unsent.
// Errors: switchgate.Refused or switchgate.Unknown before a byte is written; urllib's where no answer came.
#[pyfunction]
pub fn forward<'py>(
    handler: &Any<'py>,
    provider: &Any<'py>,
    key: &Any<'py>,
    body: &Raw<'py>,
    named: &Dict<'py>,
) -> PyResult<(Any<'py>, Any<'py>, Any<'py>)> {
    let py = handler.py();
    let proxy = py.import(PROXY)?;
    let given = |name: &str| PyResult::Ok(named.get_item(name)?.unwrap_or_else(|| none(py)));
    let instead = |status: i64, why: &Text| {
        PyResult::Ok((
            status.into_pyobject(py)?.into_any(),
            error_body(py, why)?.into_any(),
            none(py),
        ))
    };
    let state = handler.getattr("state")?;
    let adapter =
        Some(call(py, "harness.providers", "adapter", (provider,))?).filter(|a| !a.is_none());
    let name = string(provider)?;

    // The key's own region (Moonshot's and Z.ai's international and China platforms are separate accounts), saved with
    // it: its endpoint and no other. A region this build does not know sends nothing.
    let saved = state.call_method1("settings_of", (provider, key))?;
    let region = named_text(&saved, "region")?;
    let official: Text = match &adapter {
        Some(a) => a.call_method1("endpoint", (&region,))?.extract()?,
        None => Text::default(),
    };
    if !region.is_empty() && official.is_empty() {
        let region = region.into_pyobject(py)?.repr()?;
        let why = say![
            "no endpoint for the region ",
            string(region.as_any())?,
            " saved with this key; not sent"
        ];
        return instead(403, &why);
    }
    let slot = if region.is_empty() {
        name.clone()
    } else {
        say![name, ":", region]
    };
    let mut base = crate::data::text(&given("base_url")?)?;
    if base.is_empty() {
        base = named_text(&proxy.getattr("UPSTREAM")?, &slot.seen())?;
    }
    if base.is_empty() {
        base = official.clone();
    }
    if base.is_empty() {
        base = proxy.getattr("plan_base")?.call1((provider,))?.extract()?;
    }
    if base.is_empty() && name.is("local") {
        // The person's own server, at the address saved in Settings (read now), or the one Haskap started.
        base = call(py, "harness.providers.local_models", "base_url", ())?.extract()?;
    }
    if out_of_reach(py, &base)? {
        // A local-only process (the demo, isolated development state) whose provider stand-in is named by the
        // loopback-only endpoint override goes there, with the adapter's own path.
        let local = call(
            py,
            "harness.runtime.provider_keys",
            "_override_base",
            (&slot,),
        )?;
        if local.is_truthy()? && adapter.is_some() {
            let path: Text = call(py, "urllib.parse", "urlsplit", (&official,))?
                .getattr("path")?
                .extract()?;
            base = say![string(&local)?, path.cut_end('/')];
        }
    }
    let other = crate::data::text(&given("strip_base")?)?;
    if let Some(kept) = base.as_ref().strip_suffix(other.as_ref()) {
        base = Text::part(kept);
    }
    let url = say![base, string(&handler.getattr("path")?)?];
    if out_of_reach(py, &url)? {
        // A demo or stand-in pointed at a real provider by mistake (403 is a documented refusal, counted at $0).
        return instead(
            403,
            &"this instance only reaches local stand-ins; the request was not sent".into(),
        );
    }

    let method = or(&given("method")?, "POST")?;
    let sends = ["POST", "PUT", "PATCH"]
        .iter()
        .any(|m| crate::data::is(&method, m));
    let req = request(py, &url, sends.then_some(body.as_any()), &method)?;
    let header = |name: &Any<'py>, value: &Any<'py>| req.call_method1("add_header", (name, value));
    req.call_method1(
        "add_header",
        (
            "Content-Type",
            or(&given("content_type")?, "application/json")?,
        ),
    )?;
    let client = handler.getattr_opt("headers")?.filter(|h| !h.is_none());
    // The headers a relayed plan's own client sends, passed on as they came.
    let own = get(&proxy.getattr("PLAN_RELAY_HEADERS")?, &name.seen())?;
    if let (Some(a), Some(client)) = (&adapter, &client) {
        // The few client headers its route documents for a request's features (Anthropic's ``anthropic-beta``); nothing
        // else the client sent is passed on.
        for names in [
            a.getattr("client_headers")?,
            given("extra_headers")?,
            own.clone(),
        ] {
            for name in crate::data::items(&names)? {
                let value = client.call_method1("get", (&name,))?;
                let line = said(Some(&value))?;
                if !line.is_empty() && !line.contains("\n") && !line.contains("\r") {
                    header(&name, &value)?;
                }
            }
        }
    }
    let sent = match &adapter {
        Some(a) => a.call_method1("headers", (key, &saved))?,
        None => {
            let agent = call(py, "harness.providers.wire", "user_agent", ())?;
            let bearer = say!["Bearer ", string(key)?];
            dict!(py, {"Authorization" => bearer, "User-Agent" => agent}).into_any()
        }
    };
    // Another of its APIs may take the key in a header of its own (Gemini's x-goog-api-key).
    let key_header = Some(given("key_header")?).filter(|h| h.is_truthy().unwrap_or(false));
    let key_header = key_header.filter(|_| key.is_truthy().unwrap_or(false));
    // A relayed client is known as itself: the request is its own, not Haskap's.
    let itself = match &client {
        Some(client) => own.is_truthy()? && get(client, "User-Agent")?.is_truthy()?,
        None => false,
    };
    for (name, value) in sent.cast::<PyDict>()?.copy()?.iter() {
        let which = string(&name)?;
        let bearer = key_header.is_some() && which.is("Authorization");
        if !bearer && !(itself && which.as_ref().eq_ignore_ascii_case(b"user-agent")) {
            header(&name, &value)?;
        }
    }
    if let Some(name) = key_header {
        header(&name, key)?;
    }

    // It is written under a lease on its connection's switch (harness.runtime.switchgate): read when the bytes go, never
    // before; with the generation its key was read under and the key's fingerprint, so a key from before a Disconnect is
    // refused even once the connection is made again.
    let mut fingerprint = none(py);
    if key.is_truthy()? {
        fingerprint = call(py, "harness.runtime.provider_keys", "fingerprint", (key,))?;
    }
    let by = dict!(py, {
        "generation" => state.getattr("generations")?.call_method1("get", (provider,))?,
        "fingerprint" => fingerprint, "purpose" => or(&given("purpose")?, "model")?, "auth" => given("auth")?,
        "mode" => "client",
    });
    let lease = proxy.getattr("_dispatch_lease")?;
    let lease = py
        .import("functools")?
        .getattr("partial")?
        .call((lease, provider), Some(&by))?;
    req.setattr("_haskap_state", &state)?;
    req.setattr("_haskap_lease", lease)?;
    let ways = (
        proxy.getattr("_TrackedHTTP")?,
        proxy.getattr("_TrackedHTTPS")?,
    );
    let timeout = match &adapter {
        Some(a) => a.getattr("answer_timeout")?,
        None => 300i64.into_pyobject(py)?.into_any(),
    };
    let streams = given("stream")?.is_truthy()?;
    let got = answered(
        req,
        &dict!(py, {"timeout" => timeout, "handlers" => ways}),
        |answer| {
            // An error, or an answer that came back whole although a stream was asked for, is read whole like any other. A
            // streamed answer that names no type (OpenAI's on a ChatGPT plan, observed 2026-11-14) is still the stream asked
            // for, and anything in it that is not an event ends it as garbled.
            let kind = named_text(&answer.getattr("headers")?, "Content-Type")?;
            Ok(streams
                && answer.getattr("status")?.eq(200)?
                && (kind.contains("text/event-stream") || kind.is_empty()))
        },
    )?;
    match got {
        Answered::With(status, out, headers) => Ok((status, out, headers)),
        Answered::Elsewhere(status) => instead(
            502,
            &say![
                "the provider answered with a redirect (HTTP ",
                status.to_string(),
                "); it was not followed, so the key went nowhere else"
            ],
        ),
        Answered::Local(why) => instead(403, &why),
    }
}

// One of ChatGPT's own services that Codex Security's entry alone reaches here, on the person's ChatGPT sign-in.
struct Service {
    name: &'static str,
    // What reaches it, as the refusal of any other entry says.
    uses: &'static str,
    timeout: i64,
    // The client's headers sent on, and the answer's passed back.
    sends: &'static [&'static str],
    answers: &'static [&'static str],
}

const CLOUD: Service = Service {
    name: "Codex Security's Cloud",
    uses: "only Codex Security's Cloud commands reach its Cloud API here; not sent",
    timeout: 120,
    sends: &["Content-Type", "Accept"],
    answers: &[
        "Content-Type",
        "Retry-After",
        "Codex-Security-Private-Import-Providers",
    ],
};

const CONNECTORS: Service = Service {
    name: "ChatGPT's Apps server",
    uses: "only Codex Security's Cloud reads reach ChatGPT's Apps server here; not sent",
    timeout: 300,
    sends: &[
        "Content-Type",
        "Accept",
        "Mcp-Session-Id",
        "Mcp-Protocol-Version",
        "X-OpenAI-Product-Sku",
        "originator",
        "User-Agent",
    ],
    answers: &["Content-Type", "Mcp-Session-Id"],
};

// Returns: Whether ``path`` is one of those services'.
pub fn chatgpt_service(path: &Text) -> bool {
    [AARDVARK, APPS]
        .iter()
        .any(|at| path.starts_with(&format!("{at}/")))
}

// Answers a request to one of them (a path chatgpt_service names): refused unsent without a live grant of an entry that
// may use it, for a request its pinned client does not make, or without the person's ChatGPT plan; else sent with their
// access token and account id in place of the grant and of any account the client named. Every one is recorded.
pub fn chatgpt<'py>(ask: &mut Ask<'py>) -> Flow<()> {
    let py = ask.py;
    let proxy = py.import(PROXY)?;
    let method = string(&ask.handler.getattr("command")?)?;
    let apps = ask.path.starts_with(&format!("{APPS}/"));
    let service = if apps { CONNECTORS } else { CLOUD };
    ask.start("chatgpt")?;
    ask.set("billing", "subscription")?;
    let body = ask.read()?;
    ask.check_grant()?;
    if !proxy
        .getattr("AARDVARK_ENTRIES")?
        .contains(ask.grant().getattr("entry_id")?)?
    {
        return refuse(403, service.uses);
    }
    let (base, sub, lists) = if apps {
        let lists = connector_message(ask, &method, &body)?;
        (
            get(&proxy.getattr("APPS_UPSTREAM")?, "apps")?,
            "/ps/mcp".into(),
            lists,
        )
    } else {
        let sub = Text::part(&ask.route.as_ref()[AARDVARK.len()..]);
        let query = ask
            .path
            .cut_at(b'?')
            .map(|(_, query)| query)
            .unwrap_or_default();
        if !aardvark_allowed(&method.seen(), &sub.seen())
            || (!query.is_empty() && !method.is("GET"))
        {
            let why = " is not a request Codex Security's Cloud publication makes; not sent";
            return refuse(403, say![method, " ", sub, why]);
        }
        let path = if query.is_empty() {
            sub
        } else {
            say![sub, "?", query]
        };
        (
            get(&proxy.getattr("AARDVARK_UPSTREAM")?, "aardvark")?,
            path,
            false,
        )
    };
    let key = proxy.getattr("plan_token")?.call1(("chatgpt",))?;
    let account = call(py, "harness.subscription.openai_signin", "account_id", ())?;
    if !key.is_truthy()? || !account.is_truthy()? {
        return refuse(403, text_of(proxy.as_any(), "AARDVARK_CONNECT")?);
    }
    let url = say![string(&base)?.cut_end('/'), sub];
    let sends = method.is("POST").then_some(body.as_any());
    let req = request(py, &url, sends, method.clone().into_pyobject(py)?.as_any())?;
    let header = |name: &str, value: Any<'py>| req.call_method1("add_header", (name, value));
    for name in service.sends {
        let value = ask.header(name)?;
        if value.is_truthy()? {
            header(name, value.str()?.into_any())?;
        }
    }
    header(
        "Authorization",
        say!["Bearer ", string(&key)?].into_pyobject(py)?.into_any(),
    )?;
    header("ChatGPT-Account-ID", account)?;
    if !apps {
        header(
            "User-Agent",
            call(py, "harness.providers.wire", "user_agent", ())?,
        )?;
    }
    let got = answered(req, &dict!(py, {"timeout" => service.timeout}), |_| {
        Ok(false)
    });
    let (status, out, headers) = match got {
        Ok(Answered::With(status, out, headers)) => (status, out, headers),
        Ok(Answered::Elsewhere(code)) => {
            let (what, end) = (" answered with a redirect (HTTP ", "); it was not followed");
            return refuse(502, say![service.name, what, code.to_string(), end]);
        }
        Ok(Answered::Local(why)) => return refuse(403, why),
        Err(e) => match lost(py, &e)? {
            Lost::Unanswered => {
                return refuse(502, say![service.name, " unreachable: ", words_of(py, &e)?]);
            }
            Lost::NotSent { .. } => return Err(e.into()),
        },
    };
    let mut out: Raw<'py> = out.cast_into().map_err(PyErr::from)?;
    let code: i64 = status.extract()?;
    let has = |name: &str| {
        if headers.is_none() {
            Ok(none(py))
        } else {
            get(&headers, name)
        }
    };
    if lists && (200..300).contains(&code) {
        out = apps_listing(&out, &crate::data::text(&has("Content-Type")?)?.seen())?;
    }
    ask.set("status", &status)?;
    if code >= 400 {
        ask.set("reason", say![service.name, " answered ", code.to_string()])?;
    }
    ask.record()?;
    let mut back = Vec::new();
    for name in service.answers {
        let value = has(name)?;
        if value.is_truthy()? {
            back.push((*name, value));
        }
    }
    let told = answer_with(&ask.handler, &status, &back, &out);
    Ok(if_there(py, told)?)
}

// Refuses what is not a message of an MCP session that Codex Security's findings skill holds with ChatGPT's connectors
// (proxy.apps_refusal), and records which it is.
// Returns: Whether it asks for their tools, whose list is filtered.
fn connector_message<'py>(ask: &Ask<'py>, method: &Text, body: &Raw<'py>) -> Flow<bool> {
    let py = ask.py;
    let route = &ask.route;
    if !method.is("POST") || !route.is(&format!("{APPS}/ps/mcp")) || ask.path.contains("?") {
        return refuse(
            403,
            say![
                method,
                " ",
                route,
                " is not Codex's Apps connection; not sent"
            ],
        );
    }
    let doc = match loads(body) {
        Err(e) if unreadable(&e, py) => none(py),
        doc => doc?,
    };
    let why = apps_refusal(&doc)?;
    let said = crate::data::as_dict(&doc);
    let rpc = said
        .as_ref()
        .map(|d| d.get_item("method"))
        .transpose()?
        .flatten();
    let asks = |what: &str| rpc.as_ref().is_some_and(|rpc| crate::data::is(rpc, what));
    let mut at = say![
        route,
        "#",
        rpc.as_ref().map_or_else(|| Ok(Text::default()), string)?
    ];
    if asks("tools/call")
        && let Some(params) = said
            .as_ref()
            .and_then(|d| crate::data::dict_at(d, "params").ok())
    {
        let tool = get(&params, "name")?;
        if tool.is_truthy()? {
            at = say![at, "/", string(&tool)?];
        }
    }
    ask.set("route", at)?;
    if !why.is_empty() {
        return refuse(403, say![why, "; not sent"]);
    }
    Ok(asks("tools/list"))
}
