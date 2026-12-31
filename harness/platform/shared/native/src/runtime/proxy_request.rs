// harness/platform/shared/native/src/runtime/proxy_request.rs
// Purpose: What Haskap's model proxy does with each request it gets: which kind it is by its path and grant, and, for
//   a model's, everything from its grant to its answer. In order, each refusal recorded and nothing sent: whose grant
//   it is and whether that may send on this path; whether its connection may send now (harness.runtime.dispatch_gate);
//   the tools its provider would run itself; what it is changed to for its provider (translated, its notes added, its
//   fields as that provider takes them); the run's request limit; and what it is reserved at within the run's spending
//   limit and the day's cap on keys, or, on a plan, its call's request bound.
//   A request that failed with no answer keeps its reservation. An answer is accounted for (runtime/proxy_answer.rs)
//   and passed on, in the protocol its client reads.
// Used by: harness/runtime/proxy.py (_Handler), through harness/platform/shared/native/src/lib.rs.

use std::sync::LazyLock;

use pyo3::exceptions::{PyAttributeError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use regex::Regex;

use crate::data::{Any, Dict, as_dict, call, dict, is, is_bool, string};
use crate::py::{self, Text, loads, or};
use crate::runtime::proxy::{
    Body, Raw, ask_stream, cap_thinking, drop_fields, drop_schema_keywords, join_system_messages,
    move_limit, named_in, one_output_per_call, rename_model, sampling_of, set_local_sampling,
    written,
};
use crate::runtime::proxy_admit::{Admitted, past_bound};
use crate::runtime::proxy_answer::{Sent, account, document, relay};
use crate::runtime::proxy_ask::{
    Ask, DAY, Flow, Lost, PROXY, SEARCHES, answer, answer_with, dollars, error_body, flag,
    if_there, json_kind, lost, none, refuse, say, text_of, tokens, unless, unless_raised, words_of,
};
use crate::runtime::{proxy_media as media, proxy_send as send};

const PROVIDERS: &str = "harness.providers";
const LOCAL_MODELS: &str = "harness.providers.local_models";
const MESSAGES: &str = "harness.providers.chat_messages";
const TRANSLATION: &str = "harness.providers.translation";
pub const OPENROUTER: &str = "harness.providers.openrouter";
const RELAY: &str = "harness.subscription.claude_relay";
const REHOST: &str = "harness.entries.rehost";
const KEY_SEARCH: &str = "harness.providers.search.key_search";

// ---- which kind of request it is

// Runs ``work`` with this thread marked busy, so a stopping proxy can end its request and wait for its record
// (ProxyState.cut_upstream).
fn busy<'py>(handler: &Any<'py>, work: impl FnOnce() -> PyResult<()>) -> PyResult<()> {
    let state = handler.getattr("state")?;
    state.call_method1("busy", (true,))?;
    let done = work();
    state.call_method1("busy", (false,))?;
    done
}

// Handles one request that came as ``ask`` says.
fn handled<'py>(handler: &Any<'py>, how: impl FnOnce(&mut Ask<'py>) -> Flow<()>) -> PyResult<()> {
    let mut ask = Ask::new(handler)?;
    ask.whose()?;
    let ended = how(&mut ask);
    ask.finish(ended)
}

fn not_found(handler: &Any<'_>) -> PyResult<()> {
    let py = handler.py();
    let body = error_body(py, &"not found".into())?;
    if_there(py, answer(handler, 404, json_kind(py), &body))
}

#[pyfunction]
fn post(handler: &Any<'_>) -> PyResult<()> {
    busy(handler, || {
        let py = handler.py();
        if call(py, SEARCHES, "claims", (handler,))?.is_truthy()? {
            // A web search on an entry's search grant.
            call(py, SEARCHES, "handle", (handler,))?;
            return Ok(());
        }
        handled(handler, posted)
    })
}

fn posted(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    if send::chatgpt_service(&ask.path) {
        return send::chatgpt(ask);
    }
    let gemini = py.import("harness.runtime.gemini")?;
    let made = gemini.getattr("resource_of")?.call1((&ask.route,))?;
    if !made.is_none() {
        return media::gemini_resource(ask, &made);
    }
    let made = gemini.getattr("parse_path")?.call1((&ask.route,))?;
    if !made.is_none() {
        let own = match &ask.given {
            // (A Gemini client's own model requests, on another connection, are translated for it.)
            Some(grant) => {
                is(&grant.getattr("client")?, "gemini")
                    && grant.getattr("adapter")?.ne(gemini.getattr("PAYER")?)?
            }
            None => false,
        };
        if !own {
            return media::gemini(ask, &made.get_item(1)?, made.get_item(3)?.is_truthy()?);
        }
    }
    let route = |module: &str, name: &str| py.import(module)?.getattr(name);
    let grant = ask.given.clone().unwrap_or_else(|| none(py));
    if call(py, KEY_SEARCH, "is_fixed", (&grant, &ask.route))?.is_truthy()? {
        call(
            py,
            KEY_SEARCH,
            "handle_fixed",
            (&ask.handler, &grant, &ask.route),
        )?;
        return Ok(());
    }
    let mut on_openrouter = false;
    if let Some(grant) = &ask.given {
        let adapter = grant.getattr("adapter")?;
        let kind = call(
            py,
            "harness.runtime.native_media",
            "kind_of",
            (&adapter, &ask.route),
        )?;
        if kind.is_truthy()? {
            return media::native(ask, &kind);
        }
        on_openrouter = is(&adapter, "openrouter");
    }
    let speech = route("harness.runtime.cloud_tts", "PATH")?;
    if speech.call_method1("match", (&ask.route,))?.is_truthy()? {
        return media::google_speech(ask);
    }
    if route("harness.runtime.speech", "ROUTE")?.eq(&ask.route)? {
        return media::speech(ask);
    }
    if route("harness.runtime.transcription", "ROUTE")?.eq(&ask.route)? {
        return media::transcription(ask);
    }
    if route("harness.runtime.embeddings", "ROUTES")?.contains(&ask.route)? {
        return media::embeddings(ask);
    }
    if on_openrouter && ask.route.is("/images") {
        return media::openrouter_native(ask);
    }
    if route("harness.runtime.images", "ROUTES")?.contains(&ask.route)? {
        return media::pictures(ask);
    }
    model(ask)
}

// Reads or deletes one of Google's Interactions or Voices. Returns: Whether the path is one.
fn gemini_read(handler: &Any<'_>) -> PyResult<bool> {
    let route = string(&handler.getattr("path")?)?.before("?");
    let made = call(
        handler.py(),
        "harness.runtime.gemini",
        "resource_of",
        (route,),
    )?;
    if made.is_none() {
        return Ok(false);
    }
    handled(handler, |ask| media::gemini_resource(ask, &made))?;
    Ok(true)
}

#[pyfunction]
fn delete(handler: &Any<'_>) -> PyResult<()> {
    if gemini_read(handler)? {
        return Ok(());
    }
    not_found(handler)
}

// Answers a GET: OpenAI's Realtime API, one of ChatGPT's services, one of Google's Interactions or Voices, a listing of
// models, or a web search in SearxNG's shape on an entry's search grant; anything else is 404 and sends nothing.
#[pyfunction]
fn get(handler: &Any<'_>) -> PyResult<()> {
    let py = handler.py();
    let path = string(&handler.getattr("path")?)?;
    let upgrade = py::get(&handler.getattr("headers")?, "Upgrade")?;
    let realtime = py.import("harness.runtime.realtime")?.getattr("ROUTES")?;
    if realtime.contains(path.before("?"))?
        && crate::data::text(&upgrade)?
            .lower(py)?
            .contains("websocket")
    {
        return busy(handler, || handler.call_method0("_realtime").map(drop));
    }
    if send::chatgpt_service(&path) {
        return busy(handler, || handled(handler, send::chatgpt));
    }
    if gemini_read(handler)? || openrouter_listing(handler)? || model_listing(handler)? {
        return Ok(());
    }
    if !call(py, SEARCHES, "claims_get", (handler,))?.is_truthy()? {
        return not_found(handler);
    }
    busy(handler, || {
        call(py, SEARCHES, "handle_searxng", (handler,)).map(drop)
    })
}

// Returns: ``ask`` with a grant that may send now, or None.
fn with_grant<'py>(handler: &Any<'py>) -> PyResult<Option<Ask<'py>>> {
    let mut ask = Ask::new(handler)?;
    ask.whose()?;
    let ended = match &ask.given {
        Some(grant) => ask
            .state
            .call_method1("refusal_of", (grant,))?
            .is_truthy()?,
        None => true,
    };
    Ok((!ended).then_some(ask))
}

// Answers a model listing on a grant that has the run's model: that model alone, with its limits (proxy.model_row),
// sent nowhere. Returns: Whether the GET was one.
fn model_listing(handler: &Any<'_>) -> PyResult<bool> {
    let py = handler.py();
    let route = string(&handler.getattr("path")?)?.before("?").cut_end('/');
    if !route.is("/v1/models") && !route.is("/models") {
        return Ok(false);
    }
    let Some(ask) = with_grant(handler)?.filter(|a| flag(a.grant(), "model").unwrap_or(false))
    else {
        return Ok(false);
    };
    let row = call(py, PROXY, "model_row", (ask.grant(),))?;
    let body =
        written(dict!(py, {"object" => "list", "data" => PyList::new(py, [row])?}).as_any())?;
    if_there(py, answer(handler, 200, json_kind(py), &body))?;
    Ok(true)
}

// OpenRouter's public listings a tool may read: its models, its picture models, and one model's endpoints.
static LISTING: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^/(models|images/models)(/[A-Za-z0-9._:~-]+){0,3}/?$").unwrap());

// Answers one of them (what a tool whose openrouter.ai is intercepted reads to choose its parameters) on a grant on the
// OpenRouter connection while that may send: fetched with no key, as they are public and cost nothing, and recorded.
// Returns: Whether the GET was one.
fn openrouter_listing(handler: &Any<'_>) -> PyResult<bool> {
    let route = string(&handler.getattr("path")?)?.before("?");
    if !LISTING.is_match(&route.seen()) {
        return Ok(false);
    }
    let Some(mut ask) = with_grant(handler)? else {
        return Ok(false);
    };
    if !is(&ask.grant().getattr("adapter")?, "openrouter") {
        return Ok(false);
    }
    let ended = fetch_listing(&mut ask);
    ask.finish(ended)?;
    Ok(true)
}

fn fetch_listing(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    ask.start("openrouter")?;
    let may = ask
        .decision("openrouter")?
        .is_ok_and(|d| flag(&d, "ok").unwrap_or(false));
    let mut base = crate::data::text(&py::get(
        &py.import(PROXY)?.getattr("UPSTREAM")?,
        "openrouter",
    )?)?;
    if base.is_empty() {
        let adapter = call(py, PROVIDERS, "adapter", ("openrouter",))?;
        if !adapter.is_none() {
            base = adapter.call_method1("endpoint", ("",))?.extract()?;
        }
    }
    if !may || base.is_empty() || send::out_of_reach(py, &base)? {
        return refuse(403, "OpenRouter may not be reached now; not sent");
    }
    let headers = dict!(py, {"Accept" => "application/json", "User-Agent" => "Haskap"});
    let web = py.import("urllib.request")?;
    let given = dict!(py, {"headers" => headers});
    let req = web
        .getattr("Request")?
        .call((say![base, ask.path],), Some(&given))?;
    let fetched = || {
        let got = web
            .getattr("urlopen")?
            .call((req,), Some(&dict!(py, {"timeout" => 30})))?;
        let status = got.getattr("status")?;
        let out = got.call_method1("read", (16 * 1024 * 1024,));
        got.call_method0("close")?;
        PyResult::Ok((status, out?))
    };
    let (status, out) = match fetched() {
        Ok(got) => got,
        Err(e)
            if e.matches(py, py.import("urllib.error")?.getattr("HTTPError")?)
                .unwrap_or(false) =>
        {
            let e = e.value(py);
            (e.getattr("code")?, e.call_method1("read", (1024 * 1024,))?)
        }
        Err(e) => match lost(py, &e)? {
            Lost::Unanswered => {
                return refuse(502, say!["upstream unreachable: ", words_of(py, &e)?]);
            }
            Lost::NotSent { .. } => return Err(e.into()),
        },
    };
    ask.set("status", &status)?;
    ask.set("calculated_usd", 0.0)?;
    ask.record()?;
    let out: Raw<'_> = out.cast_into().map_err(PyErr::from)?;
    Ok(if_there(
        py,
        answer(&ask.handler, &status, json_kind(py), &out),
    )?)
}

// ---- a model's request

// A model's request on its way.
pub struct Model<'py> {
    pub adapter: Any<'py>,
    // The connection it goes to, and the protocol it is in now.
    pub provider: Any<'py>,
    protocol: Any<'py>,
    // The path it is sent on, where a translation gave it another.
    path: Option<Text>,
    pub body: Body<'py>,
    // How its answer goes back to a client that speaks another protocol: a Chat Completions client's of Messages
    // (chat_messages.Stream), or what harness.entries.rehost read of another client's request, sent as Chat
    // Completions, or as Messages.
    bridge: Option<Any<'py>>,
    translated: Option<Any<'py>>,
    via_messages: bool,
    // The pictures the provider's own image tool may make: {"taken", "price"}.
    pub pictures: Option<Any<'py>>,
}

fn py_text<'py>(py: Python<'py>, text: &str) -> Any<'py> {
    PyString::new(py, text).into_any()
}

// Returns: Whether ``e`` says a request could not be read: it is no JSON, or nests too deep.
fn unparsed(e: &PyErr, py: Python<'_>) -> bool {
    e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py)
}

fn unread<T>(py: Python<'_>, e: &PyErr) -> Flow<T> {
    refuse(
        400,
        say!["the request could not be read: ", words_of(py, e)?],
    )
}

fn model(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    let route = ask.route.clone();
    let (mut adapter, mut provider) = (none(py), none(py));
    let (mut bridged, mut crossed, mut via_messages) = (false, false, false);
    let mut relayed = none(py);
    if let Some(grant) = ask
        .given
        .as_ref()
        .filter(|g| flag(g, "adapter").unwrap_or(false))
    {
        adapter = call(py, PROVIDERS, "adapter", (grant.getattr("adapter")?,))?;
        relayed = call(py, PROXY, "relayed_protocol", (grant, &route))?;
        if !adapter.is_none() {
            // Which translation it takes is harness.providers.translation's to say: Chat Completions sent as Messages
            // and answered as Chat Completions (``bridged``: an OpenAI-compatible client on an Anthropic key), or an
            // entry's client whose protocol its provider does not speak (``crossed``): read in its own, sent as Chat
            // Completions, or then as Messages (``via_messages``), its answer coming back the same steps.
            let rehosted = flag(grant, "rehost")?;
            let as_messages = is(
                &call(py, TRANSLATION, "way", (&adapter, &route))?,
                "messages",
            );
            let chat = route.is("/chat/completions");
            bridged = !rehosted && chat && as_messages;
            let client = call(py, REHOST, "protocol_of", (&route,))?.is_truthy()?;
            crossed = !rehosted
                && !chat
                && client
                && flag(grant, "entry_id")?
                && call(py, TRANSLATION, "translated", (&adapter, &route))?.is_truthy()?
                && !relayed.is_truthy()?;
            via_messages = crossed && as_messages;
            let spoken = adapter
                .call_method1("protocol_for", (&route,))?
                .is_truthy()?;
            if spoken || relayed.is_truthy()? || bridged || crossed || (rehosted && client) {
                provider = adapter.getattr("id")?;
            }
        }
    } else {
        provider = call(py, PROXY, "classify_route", (&ask.path,))?;
        if !provider.is_none() {
            adapter = call(py, PROVIDERS, "adapter", (&provider,))?;
        }
    }
    let mut named = provider.clone();
    if !named.is_truthy()? {
        named = match &ask.given {
            Some(grant) => or(&grant.getattr("adapter")?, "<unknown>")?,
            None => py_text(py, "<unknown>"),
        };
    }
    ask.start(named)?;
    let refused = say!["route not permitted: ", route];
    if ask.given.is_none() && call(py, PROXY, "classify_route", (&ask.path,))?.is_none() {
        return refuse(403, refused);
    }
    ask.check_grant()?;
    ask.check_cap()?;
    if provider.is_none() || adapter.is_none() {
        // An unrecognised route, or one its adapter does not speak: the case this refuses on purpose.
        return refuse(403, refused);
    }
    let mut protocol = adapter.call_method1("protocol_for", (&route,))?;
    if bridged {
        protocol = py_text(py, "openai_chat");
    } else if !protocol.is_truthy()? {
        protocol = relayed.clone();
        if !protocol.is_truthy()? {
            protocol = call(py, "harness.providers.wire", "protocol_of", (&provider,))?;
        }
    }
    let grant = ask.grant().clone();

    // The one dispatch decision, with the connection as it is now (never a copy): one no longer supported, restricted
    // by the provider's rules, turned off or disconnected, or a paid entry behind a primary without the approved
    // allowance, is refused here, unsent. The request is sent under a lease that decides again as its bytes go, so one
    // turned off between here and there is refused there. The call ends on a failure the chain reads as the
    // connection's, and moves to its next eligible entry or pauses.
    let rehost = grant.getattr("rehost")?;
    // Sent by the plan's own runtime (a relayed or re-hosted entry's request), or by a model client through this proxy.
    let mode = if rehost.is_truthy()? || relayed.is_truthy()? {
        "runtime"
    } else {
        "client"
    };
    let id = adapter.getattr("id")?;
    let got = ask.decide(&id, &grant.getattr("purpose")?, mode);
    let decision = match unless_raised(py, got, "harness.runtime.switchgate", "Unknown")? {
        Ok(decision) => decision,
        Err(e) => {
            unreached(ask, &provider, 503)?;
            return refuse(503, say![words_of(py, &e)?, "; not sent"]);
        }
    };
    let plan = is(&decision.getattr("billing")?, "subscription");
    ask.set("billing", if plan { "subscription" } else { "api" })?;
    if !flag(&decision, "ok")? {
        return ask.turned_down(&adapter, &decision);
    }
    if ask.dropped(&id)? {
        // Disconnected while this proxy ran and connected again since: the key it held was dropped, and the new one is
        // for a new process (the next run, or this run resumed by the person: a new run).
        return ask.turned_off(&adapter, true);
    }
    if rehost.is_truthy()? && py.import(REHOST)?.getattr("PLANS")?.contains(&rehost)? {
        return on_plan(ask, &adapter);
    }

    // The pinned Claude Code's own request on its plan from a machine (proxy.MARKED_RELAY): in its own shape, or refused
    // unsent before the plan's sign-in is read.
    let mut shaped = None;
    if relayed.is_truthy()?
        && py
            .import(PROXY)?
            .getattr("MARKED_RELAY")?
            .contains(&provider)?
    {
        let raw = ask.read()?;
        let handler = &ask.handler;
        let asked = (
            handler.getattr("command")?,
            handler.getattr("path")?,
            handler.getattr("headers")?,
            &raw,
        );
        let why = call(py, RELAY, "refusal", asked)?;
        if why.is_truthy()? {
            return refuse(403, say![string(&why)?, "; not sent"]);
        }
        shaped = Some(raw);
    }
    let local = is(&provider, "local");
    let mut key = ask.key(&provider)?;
    if local {
        // A local model's server: its address from Settings, a key only when one is saved; a model Haskap runs is
        // started here first when it does not run (harness.local_llm.server), and gets no key.
        let why = call(py, LOCAL_MODELS, "prepare", ())?;
        if why.is_truthy()? || !call(py, LOCAL_MODELS, "base_url", ())?.is_truthy()? {
            let why = or(
                &why,
                "the local model server is not set up (Settings, Models)",
            )?;
            return refuse(502, say![string(&why)?, "; not sent"]);
        }
        let none_sent = call(py, LOCAL_MODELS, "haskap_way", ())?.is_truthy()?;
        key = if none_sent {
            py_text(py, "")
        } else {
            or(&key, "")?
        };
    } else if !key.is_truthy()? && shaped.is_some() {
        let why = or(
            &call(py, RELAY, "why", ())?,
            "the Claude plan's sign-in cannot be read",
        )?;
        return refuse(502, say![string(&why)?, "; not sent"]);
    } else if !key.is_truthy()? {
        return refuse(502, say!["no upstream key for ", string(&provider)?]);
    }

    let raw = shaped.map_or_else(|| ask.read(), Ok)?;
    let mut request = Model {
        adapter,
        provider,
        protocol,
        path: None,
        body: Body::new(raw),
        bridge: None,
        translated: None,
        via_messages,
        pictures: None,
    };
    let names = names_of(&grant)?;
    if !names.is_empty() && !request.body.is_empty() {
        request.body.edit(|doc| rename_model(doc, &names))?;
    }
    // The model it names, recorded even for a request refused before it is priced.
    let serves = text_of(&request.adapter, "serves")?;
    ask.set(
        "model",
        named_in(request.body.object()?.as_ref(), &serves.seen())?,
    )?;
    request.prepare(ask, bridged, rehost.is_truthy()? || crossed)?;
    request.send(ask, &key, plan, local)
}

// Returns: The names its client may use for the run's models ({name: model}).
fn names_of<'py>(grant: &Any<'py>) -> PyResult<Dict<'py>> {
    let names = PyDict::new(grant.py());
    for held in ["model_names", "role_models"] {
        if let Some(held) = grant
            .getattr_opt(held)?
            .filter(|h| h.is_truthy().unwrap_or(false))
        {
            names.update(held.cast()?)?;
        }
    }
    Ok(names)
}

// Notes for the call that its connection answered with ``status``, or did not answer.
fn unreached(ask: &Ask<'_>, provider: &Any<'_>, status: i64) -> PyResult<()> {
    let given = (provider, status, ask.py.None());
    ask.note_failure(call(
        ask.py,
        "harness.providers.limits",
        "classify_http",
        given,
    )?)
}

impl<'py> Model<'py> {
    fn speaks(&self, protocol: &str) -> bool {
        is(&self.protocol, protocol)
    }

    // Goes on as a request in ``protocol``, on ``path``.
    fn becomes(&mut self, protocol: &str, path: &str, doc: Any<'py>) {
        self.protocol = py_text(doc.py(), protocol);
        self.path = Some(path.into());
        self.body = Body::of(doc);
    }

    // Reads it as its client's protocol says, refuses what its entry may not ask its provider for, adds its step's
    // notes, and makes it the request its provider takes.
    fn prepare(&mut self, ask: &mut Ask<'py>, bridged: bool, translate: bool) -> Flow<()> {
        let py = ask.py;
        if bridged {
            // Read as Chat Completions and sent on as the Messages request it means; from here on it is an Anthropic
            // request like any other, and only its answer goes back translated.
            let mut read = || {
                let doc = self.body.loaded()?;
                let given = as_dict(&doc).unwrap_or_else(|| PyDict::new(py));
                PyResult::Ok((doc, call(py, MESSAGES, "request", (given,))?))
            };
            let (doc, request) = match read() {
                Err(e) if unparsed(&e, py) || e.is_instance_of::<PyTypeError>(py) => {
                    return unread(py, &e);
                }
                read => read?,
            };
            let options = as_dict(&py::get(&doc, "stream_options")?);
            let usage = options.map(|o| py::get(&o, "include_usage")).transpose()?;
            let usage = usage.is_some_and(|usage| is_bool(&usage, true));
            let stream = py.import(MESSAGES)?.getattr("Stream")?;
            self.bridge = Some(stream.call((), Some(&dict!(py, {"include_usage" => usage})))?);
            self.becomes("anthropic_messages", "/v1/messages", request);
        }
        if translate {
            self.protocol = call(py, REHOST, "protocol_of", (&ask.route,))?;
        }
        self.check_tools(ask)?;
        ask.steer(&string(&self.protocol)?.seen(), &mut self.body)?;
        if translate {
            self.translate(ask)?;
        }
        Ok(())
    }

    // Refuses the tools its provider would run itself (its web search, code execution...) that its entry is not
    // allowed: invisible to the sandbox and the network rules, they are never quietly taken out. What an allowed one may
    // cost is held for it.
    fn check_tools(&mut self, ask: &mut Ask<'py>) -> Flow<()> {
        let py = ask.py;
        let grant = ask.grant().clone();
        let allowed = grant.getattr("hosted_tools")?;
        if allowed.is_none() {
            return Ok(());
        }
        let protocol = string(&self.protocol)?;
        let found = self.body.hosted_tools(&protocol.seen())?;
        let Some(mut asked) = found else {
            return refuse(400, text_of(py.import(PROXY)?.as_any(), "UNREADABLE")?);
        };
        if self.speaks("openai_chat")
            && is(&self.provider, "openrouter")
            && !asked.contains(&"web_search")
        {
            // Every way it searches the web.
            let doc = self.body.loaded()?;
            if call(py, OPENROUTER, "asks_search", (doc,))?.is_truthy()? {
                asked.push("web_search");
            }
        }
        refuse_barred(ask, &asked, &allowed, false)?;
        if asked.contains(&"image_generation") {
            // Its own image tool, for an entry that makes images: each picture it may make reserved at the most one
            // costs, and charged for each it made.
            let bound = call(py, "harness.runtime.images", "hosted_bound", ())?;
            if bound.is_none() {
                return refuse(
                    400,
                    "no price is pinned for the provider's image tool; not sent",
                );
            }
            self.pictures = Some(bound);
        }
        if asked.contains(&"web_search") {
            // Its own web search: bounded per request so its cost can be reserved, and counted from the answer.
            let raw = self.body.bytes()?;
            let given = (&ask.state, &grant, &self.protocol, &self.provider, &raw);
            let got = call(py, SEARCHES, "admit_hosted", given)?;
            let (body, searches, why) = got.extract::<(Raw<'py>, Any<'py>, Text)>()?;
            ask.searches = Some(searches).filter(|s| s.is_truthy().unwrap_or(false));
            unless(400, why)?;
            if !body.is(&raw) {
                self.body = Body::new(body);
            }
        }
        Ok(())
    }

    // Sends an entry's request whose client speaks another protocol than its connection as Chat Completions, and that as
    // Messages where the connection speaks nothing else.
    fn translate(&mut self, ask: &Ask<'py>) -> Flow<()> {
        let py = ask.py;
        let mut read = || {
            let doc = self.body.loaded()?;
            let given = as_dict(&doc).unwrap_or_else(|| PyDict::new(py));
            let req = call(py, REHOST, "parse", (&self.protocol, given, &ask.route))?;
            // (A Gemini client's model is named in its path.)
            let model = call(
                py,
                PROXY,
                "_client_model",
                (ask.grant(), req.getattr("model")?),
            )?;
            req.setattr("model", model)?;
            PyResult::Ok((doc, req))
        };
        let (doc, req) = match unless_raised(py, read(), REHOST, "RehostError") {
            Ok(Ok(read)) => read,
            Ok(Err(e)) => return unread(py, &e),
            Err(e) if unparsed(&e, py) => return unread(py, &e),
            Err(e) => return Err(e.into()),
        };
        let mut chat = call(py, REHOST, "to_chat", (&req, doc))?;
        self.translated = Some(req);
        if self.via_messages {
            let got = call(py, MESSAGES, "request", (chat,));
            chat = match unless_raised(py, got, MESSAGES, "TranslationError")? {
                Ok(messages) => messages,
                Err(e) => return unread(py, &e),
            };
            self.becomes("anthropic_messages", "/v1/messages", chat);
            return Ok(());
        }
        let limit = py::get(&chat, "max_tokens")?;
        self.becomes("openai_chat", "/chat/completions", chat);
        if limit.is_truthy()? && !flag(&self.adapter, "output_limit_field")? {
            // The provider's own field for the limit (OpenAI's models refuse max_tokens and take max_completion_tokens);
            // one that documents max_tokens has it written so when it is reserved.
            self.body.edit(|doc| {
                crate::providers::wire::set_output_limit(&self.protocol, doc, &limit).map(|()| true)
            })?;
        }
        Ok(())
    }

    // Changes its fields to what its provider takes. Returns: Whether it asks for a stream, and which settings of a
    //   local model the person set.
    fn fit(&mut self, ask: &Ask<'py>, local: bool) -> PyResult<(bool, Vec<Any<'py>>)> {
        let (py, a) = (ask.py, self.adapter.clone());
        let chat = self.speaks("openai_chat");
        let names = |name: &str| {
            a.getattr(name)?
                .try_iter()?
                .map(|n| n?.extract())
                .collect::<PyResult<Vec<String>>>()
        };
        if self.speaks("openai_responses") {
            self.body.edit(|doc| one_output_per_call(doc.as_any()))?;
        }
        let unknown = names("undocumented_fields")?;
        if !unknown.is_empty() {
            self.body.edit(|doc| drop_fields(doc, &unknown))?;
        }
        let mut set = Vec::new();
        if chat {
            let keywords = names("tool_schema_unsupported")?;
            if !keywords.is_empty() {
                self.body.edit(|doc| drop_schema_keywords(doc, &keywords))?;
            }
            if !flag(&a, "output_limit_field")? && !flag(ask.grant(), "rehost")? {
                self.body.edit(move_limit)?;
            }
            if flag(&a, "one_system_message")? {
                self.body.edit(join_system_messages)?;
            }
            if local {
                // The person's settings for this model, before the thinking guard: a budget they set adds a reasoning
                // field, so the guard below leaves it be.
                self.body.edit(|doc| {
                    set = set_local_sampling(doc)?;
                    Ok(!set.is_empty())
                })?;
            }
            if flag(&a, "cap_thinking")? {
                let field: Text = call(py, LOCAL_MODELS, "thinking_budget_field", ())?.extract()?;
                if !field.is_empty() {
                    let window: i64 = call(py, LOCAL_MODELS, "window", ())?.extract()?;
                    self.body
                        .edit(|doc| cap_thinking(doc, &field.seen(), window))?;
                }
            }
        }
        let (asks, tools) = (!flag(&a, "reports_stream_usage")?, flag(&a, "tool_stream")?);
        let mut stream = false;
        let protocol = self.protocol.clone();
        self.body.edit(|doc| {
            let changed;
            (stream, changed) = ask_stream(&protocol, doc, asks, tools)?;
            Ok(changed)
        })?;
        Ok((stream, set))
    }

    // Counts and reserves it, sends it, and answers its client. ``plan`` says whether a plan pays for it.
    fn send(mut self, ask: &mut Ask<'py>, key: &Any<'py>, plan: bool, local: bool) -> Flow<()> {
        let py = ask.py;
        let (stream, set) = self.fit(ask, local)?;
        ask.take_one()?;
        let admitted = if plan {
            self.count(ask)?
        } else {
            self.reserve(ask)?
        };
        let Admitted {
            refusal,
            input,
            price,
            charges,
        } = admitted;
        if !refusal.is_empty() {
            ask.uncount()?;
            return refuse(400, refusal);
        }
        if local && self.speaks("openai_chat") {
            // From the final body, so the record shows the sampling it was really sent with.
            let sampling = match self.body.object()? {
                Some(doc) => sampling_of(&doc, set)?,
                None => PyDict::new(py),
            };
            ask.set("sampling", sampling)?;
        }
        let grant = ask.grant().clone();
        let purpose = grant.getattr("purpose")?;
        let mut day = None;
        if is(&purpose, "search") {
            // A paid search counts in the day's spending at its estimate from here on, so searches at once cannot run
            // past the cap together.
            let held = call(py, DAY, "hold", (ask.call().getattr("reserved_usd")?,))?;
            let (held, why) = held.extract::<(Any<'py>, Text)>()?;
            if !why.is_empty() {
                ask.uncount()?;
                ask.tell_ledger(&dollars(py, 0.0)?)?;
                if let Some(ledger) = ask.ledger()? {
                    ledger.call_method1("refuse", (grant.getattr("call_id")?, &why))?;
                }
                return refuse(400, why);
            }
            day = Some(held).filter(|h| h.is_truthy().unwrap_or(false));
        }
        let written_at = py.import(PROXY)?.getattr("_dispatched")?;
        written_at.setattr("at", py.None())?;
        let on_its_way = |ask: &Ask<'py>, sent: bool| match &ask.searches {
            Some(searches) => searches.set_item("sent", sent),
            None => Ok(()),
        };
        on_its_way(ask, true)?;
        let sending = dict!(py, {"stream" => stream, "purpose" => &purpose});
        let body = self.body.bytes()?;
        let got = ask
            .forward(self.path.as_ref(), &self.provider, key, &body, &sending)
            .and_then(|got| {
                ask.set("sent_mono", written_at.getattr("at")?)?;
                ask.gave_notes()?;
                Ok(got)
            });
        let (status, out, headers) = match got {
            Ok(got) => got,
            Err(e) => match lost(py, &e)? {
                Lost::NotSent { unknown } => {
                    // Turned off after it was decided, before a byte was written: what was reserved for it is released at
                    // nothing, and so is its request-limit slot.
                    on_its_way(ask, false)?;
                    ask.uncount()?;
                    if plan {
                        ask.state
                            .call_method1("sent_on_plan", (grant.getattr("call_id")?, false))?;
                    } else {
                        ask.tell_ledger(&dollars(py, 0.0)?)?;
                    }
                    if let Some(day) = day {
                        call(py, DAY, "settle", (day, 0.0))?;
                    }
                    if unknown {
                        unreached(ask, &self.provider, 503)?;
                        return refuse(503, say![words_of(py, &e)?, "; not sent"]);
                    }
                    return ask.turned_down(&self.adapter, &e.value(py).getattr("decision")?);
                }
                Lost::Unanswered => {
                    // It was on its way: its notes count as given (each is kept, so the client's retry carries it again
                    // where it was given). Whatever the provider billed for it is unknown, so its reservation, its worst
                    // case, stays counted against the call (and a paid search's in the day's spending).
                    ask.gave_notes()?;
                    if !plan {
                        ask.tell_ledger(&none(py))?;
                    }
                    ask.set("usage_unknown", is(&purpose, "search"))?;
                    if flag(&ask.state, "stopping")? {
                        return refuse(502, "the run ended before the provider answered");
                    }
                    unreached(ask, &self.provider, 502)?;
                    return refuse(502, say!["upstream unreachable: ", words_of(py, &e)?]);
                }
            },
        };
        let sent = Sent {
            provider: self.provider.clone(),
            protocol: self.protocol.clone(),
            price,
            plan,
            bridge: self.bridge.clone(),
            input,
            day,
            pictures: self.pictures.clone(),
            charges,
        };
        // (The body it was sent with is not kept while its answer comes.)
        self.body = Body::new(PyBytes::new(py, b""));
        drop(body);
        let out: Raw<'py> = match out.cast_into() {
            Ok(out) => out,
            Err(open) => return relay(ask, &sent, open.into_inner()),
        };
        let code: i64 = status.extract()?;
        account(
            ask,
            &sent,
            code,
            &document(&out)?,
            Some(&out),
            &headers,
            None,
        )?;
        let (code, out, kind) = self.answered(code, out)?;
        let mut head = vec![("Content-Type", kind)];
        if code >= 400 && flag(&self.adapter, "forwards_retry_after")? && !headers.is_none() {
            let wait = py::get(&headers, "Retry-After")?;
            if wait.is_truthy()? {
                head.push(("Retry-After", wait.str()?.into_any()));
            }
        }
        Ok(answer_with(&ask.handler, code, &head, &out)?)
    }

    // Returns: An answer as its client reads it: its status, its body and its type.
    fn answered(&self, status: i64, out: Raw<'py>) -> PyResult<(i64, Raw<'py>, Any<'py>)> {
        let py = out.py();
        let translated = || -> PyResult<(i64, Raw<'py>, Any<'py>)> {
            let told = |name: &str| {
                PyResult::Ok(call(py, MESSAGES, name, (status, &out))?.cast_into::<PyBytes>()?)
            };
            if self.bridge.is_some() {
                let out = if status == 200 {
                    written(&call(py, MESSAGES, "answer", (loads(&out)?,))?)?
                } else {
                    told("error")?
                };
                return Ok((status, out, json_kind(py)));
            }
            let Some(req) = &self.translated else {
                return Ok((status, out.clone(), json_kind(py)));
            };
            if status == 200 {
                let mut chat = loads(&out)?;
                if self.via_messages {
                    chat = call(py, MESSAGES, "answer", (chat,))?;
                }
                let turn = call(py, REHOST, "from_chat", (req, chat))?;
                let (_, out, kind) =
                    call(py, REHOST, "encode", (req, turn))?
                        .extract::<(Any<'py>, Raw<'py>, Any<'py>)>()?;
                return Ok((status, out, kind));
            }
            // The provider's error in the client's own protocol; a prompt longer than the model's window as each
            // client's own provider says it, which the client reads to compact its conversation (Claude Code) or to stop
            // on a full window (Codex).
            let messages = req
                .getattr("protocol")?
                .eq(py.import(REHOST)?.getattr("MESSAGES")?)?;
            Ok((
                status,
                told(if messages {
                    "messages_error"
                } else {
                    "responses_error"
                })?,
                json_kind(py),
            ))
        };
        match translated() {
            Err(e)
                if (self.bridge.is_some() || status == 200)
                    && (e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyAttributeError>(py)
                        || e.is_instance_of::<PyTypeError>(py)) =>
            {
                let why = "the provider's answer could not be translated".into();
                Ok((502, error_body(py, &why)?, json_kind(py)))
            }
            told => told,
        }
    }
}

// Refuses the tools of ``asked`` its entry is not allowed. ``plan`` says a plan's own client answers, which no provider's
// web search reaches.
fn refuse_barred<'py>(ask: &Ask<'py>, asked: &[&str], allowed: &Any<'py>, plan: bool) -> Flow<()> {
    ask.set("hosted_tools", asked.to_vec())?;
    let mut barred = Vec::new();
    for tool in asked {
        if allowed.is_none() || !allowed.contains(*tool)? {
            barred.push(*tool);
        }
    }
    if plan && barred.is_empty() && asked.contains(&"web_search") {
        barred.push(
            "web_search (a provider's own web search does not reach a plan's own client; this entry's searches go \
             through Haskap's search service)",
        );
    }
    if barred.is_empty() {
        return Ok(());
    }
    refuse(
        400,
        say![
            "provider-hosted tools are not allowed for this entry: ",
            barred.join(", ")
        ],
    )
}

// ---- a re-hosted entry's request

// Answers a re-hosted entry's request with one turn of its plan conversation (harness.entries.rehost): checked like any
// request first, counted as plan usage, recorded with the turn's tokens. Nothing is sent to a provider by this proxy:
// the plan's own runtime makes the request.
fn on_plan<'py>(ask: &mut Ask<'py>, adapter: &Any<'py>) -> Flow<()> {
    let py = ask.py;
    let grant = ask.grant().clone();
    let raw = ask.read()?;
    let mut body = if raw.as_bytes().is_empty() {
        Body::of(PyDict::new(py).into_any())
    } else {
        Body::new(raw)
    };
    let Some(doc) = body.object()? else {
        return refuse(400, "the request is not a JSON object");
    };
    let names = names_of(&grant)?;
    if !names.is_empty()
        && let Some(model) = names.get_item(doc.get_item("model")?)?
    {
        doc.set_item("model", model)?;
        body = Body::of(doc.clone().into_any());
    }
    let protocol = call(py, REHOST, "protocol_of", (&ask.handler.getattr("path")?,))?;
    let named = string(&protocol)?;
    if ask.steer_doc(&named.seen(), &doc)? {
        body = Body::of(doc.clone().into_any());
    }
    let Some(asked) = body.hosted_tools(&named.seen())? else {
        return refuse(400, text_of(py.import(PROXY)?.as_any(), "UNREADABLE")?);
    };
    refuse_barred(ask, &asked, &grant.getattr("hosted_tools")?, true)?;
    let refused = |e: &PyErr| -> Flow<()> {
        let status: u16 = e.value(py).getattr("status")?.extract()?;
        refuse(status, words_of(py, e)?)
    };
    let got = call(
        py,
        REHOST,
        "parse",
        (&protocol, &doc, &ask.handler.getattr("path")?),
    );
    let req = match unless_raised(py, got, REHOST, "RehostError") {
        Ok(Ok(req)) => req,
        Ok(Err(e)) => return refused(&e),
        Err(e) if unparsed(&e, py) => return unread(py, &e),
        Err(e) => return Err(e.into()),
    };
    // (A Gemini client names its model in its path: the name it was given stands for the run's model.)
    let model = call(py, PROXY, "_client_model", (&grant, req.getattr("model")?))?;
    req.setattr("model", &model)?;
    let mut full = Text::default();
    if model.is_truthy()? {
        full = say![text_of(adapter, "serves")?, "/", string(&model)?];
    }
    ask.set("model", full)?;
    ask.take_one()?;
    let why = past_bound(ask, adapter)?;
    if !why.is_empty() {
        ask.uncount()?;
        return refuse(400, why);
    }
    let conversation = ask.state.call_method1("conversation", (&grant, &req))?;
    let lock = conversation.getattr("lock")?;
    lock.call_method0("__enter__")?;
    let turn = conversation.call_method1("answer", (&req,));
    lock.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    let turn = match unless_raised(py, turn, REHOST, "RehostError") {
        Ok(Ok(turn)) => turn,
        Ok(Err(e)) => return refused(&e),
        Err(e) => {
            let broker = py.import("harness.subscription.broker")?;
            if !e
                .matches(py, broker.getattr("PlanSessionError")?)
                .unwrap_or(false)
            {
                return Err(e.into());
            }
            return refuse(
                502,
                say!["the plan session did not start: ", words_of(py, &e)?],
            );
        }
    };
    ask.gave_notes()?;
    let told = call(py, REHOST, "encode", (&req, &turn))?;
    let (doc, out, kind) = told.extract::<(Any<'py>, Raw<'py>, Any<'py>)>()?;
    ask.set("status", 200)?;
    ask.set(
        "answered_model",
        crate::data::text(&py::get(&doc, "model")?)?,
    )?;
    let (prompt, output) = (turn.getattr("prompt")?, turn.getattr("output")?);
    ask.set("usage", tokens(&prompt, &output)?)?;
    ask.set("tokens", prompt.add(output)?)?;
    ask.record()?;
    Ok(if_there(py, answer(&ask.handler, 200, kind, &out))?)
}

// Refuses a request whose grant and record ``grant`` and ``call`` are for a dispatch decision that is no (the Realtime
// API's).
#[pyfunction]
fn refused<'py>(
    handler: &Any<'py>,
    adapter: &Any<'py>,
    grant: Any<'py>,
    call: Any<'py>,
    decision: &Any<'py>,
) -> PyResult<()> {
    let ask = Ask::of(handler, grant, call)?;
    let ended = ask.turned_down(adapter, decision);
    ask.finish(ended)
}

#[pymodule(name = "proxy_request")]
pub mod part {
    #[pymodule_export]
    use super::{delete, get, post, refused};
    #[pymodule_export]
    use crate::runtime::proxy_admit::day_cap;
    #[pymodule_export]
    use crate::runtime::proxy_ask::{
        content_length, follow, presented_token, reject, wait_while_held,
    };
    #[pymodule_export]
    use crate::runtime::proxy_send::forward;
    #[pymodule_export]
    const AARDVARK_ROUTE: &str = crate::runtime::proxy_send::AARDVARK;
    #[pymodule_export]
    const APPS_ROUTE: &str = crate::runtime::proxy_send::APPS;
}
