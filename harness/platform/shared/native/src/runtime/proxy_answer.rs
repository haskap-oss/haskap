// harness/platform/shared/native/src/runtime/proxy_answer.rs
// Purpose: What Haskap's model proxy does with an answer: counts its tokens, charges it, notes how it failed, and
//   records it; and passes a streamed one on as it arrives, accounted for from its own events.
//   The cost of a stream is on the ledger before the event that makes the answer whole is passed on, so a role that
//   finishes on its last event is settled against the cost, not a reservation. One that is not a whole answer (it
//   ended before its protocol's end, had an event that is not JSON, or finished abnormally) ends in an error event its
//   client raises on. Where the client goes away, the rest is still read for its usage.
// Used by: runtime/proxy_request.rs, through which harness/runtime/proxy.py calls it.

use pyo3::exceptions::{PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

use crate::data::{Any, call, dict, string};
use crate::entries::signals::thousands;
use crate::providers::wire::{self, StreamTally};
use crate::py::{Text, get, loads};
use crate::runtime::proxy::{Raw, unreadable, written};
use crate::runtime::proxy_ask::{
    Ask, DAY, Flow, LIMIT, SEARCHES, dollars, flag, head, none, number, past, rounded, say,
    text_of, unprocessed,
};
use crate::runtime::proxy_state::counted;

const ZAI: &str = "harness.providers.zai";
const CLASSIFY: &str = "harness.subscription.classify";

// What a request was sent with that its answer is accounted by.
pub struct Sent<'py> {
    pub provider: Any<'py>,
    pub protocol: Any<'py>,
    // Its price (None for a plan's, and for a model that has none).
    pub price: Any<'py>,
    // Whether a plan pays for it.
    pub plan: bool,
    // For a Chat Completions request sent as Messages: the translator of its stream (chat_messages.Stream).
    pub bridge: Option<Any<'py>>,
    // Its input as it was measured, for an answer that reports none.
    pub input: i64,
    // The hold of a paid search in the day's spending (key_spend_cap.hold).
    pub day: Option<Any<'py>>,
    // The pictures the provider's own image tool may make: {"taken", "price"}.
    pub pictures: Option<Any<'py>>,
    // An OpenRouter request's charges beyond its tokens.
    pub charges: Any<'py>,
}

impl<'py> Sent<'py> {
    // Returns: The protocol its client reads.
    fn client_protocol(&self) -> Any<'py> {
        match &self.bridge {
            Some(bridge) => PyString::new(bridge.py(), "openai_chat").into_any(),
            None => self.protocol.clone(),
        }
    }
}

// Returns: What the JSON ``out`` holds, None where it is none.
pub fn document<'py>(out: &Raw<'py>) -> PyResult<Any<'py>> {
    match loads(out) {
        Err(e) if unreadable(&e, out.py()) => Ok(none(out.py())),
        got => got,
    }
}

// Returns: ``n`` with a comma between its thousands.
pub fn grouped(n: i64) -> String {
    thousands(&n.into())
}

// Returns: ``a * b``, each nothing where Python takes it for false.
fn times<'py>(a: &Any<'py>, b: &Any<'py>) -> PyResult<Any<'py>> {
    let factor = |x: &Any<'py>| {
        if x.is_truthy()? {
            Ok(x.clone())
        } else {
            dollars(x.py(), 0.0)
        }
    };
    factor(a)?.mul(factor(b)?)
}

// Accounts for an answer: ``doc`` as it was read (None: no JSON), ``out`` as it came (made from ``doc`` where that is
// a stream's). ``ended`` is how a stream failed that is not a whole answer.
pub fn account<'py>(
    ask: &Ask<'py>,
    sent: &Sent<'py>,
    status: i64,
    doc: &Any<'py>,
    out: Option<&Raw<'py>>,
    headers: &Any<'py>,
    ended: Option<Any<'py>>,
) -> PyResult<()> {
    let (py, record, grant) = (ask.py, ask.call(), ask.grant());
    ask.set("status", status)?;
    ask.set("tokens", wire::total_tokens(doc)?)?;
    if let Some(searches) = &ask.searches {
        // The provider's own searches: what the answer reports is counted, the rest given back to the run.
        let out = out.map_or_else(|| written(doc), |out| Ok(out.clone()))?;
        call(
            py,
            SEARCHES,
            "settle_hosted",
            (&ask.state, searches, record, out),
        )?;
    }
    ask.set("answered_model", wire::answered_model(doc)?)?;
    ask.set("refusal", wire::refusal(&sent.protocol, doc)?)?;
    let limits = "harness.providers.limits";
    let reset = call(py, limits, "reset_from_headers", (headers,))?;
    let failure = call(
        py,
        limits,
        "classify_http",
        (&sent.provider, status, doc, reset),
    )?;
    let failure = Some(failure).filter(|f| !f.is_none()).or(ended);
    let mut failed = false;
    if let Some(failure) = &failure {
        let view = failure.call_method0("view")?;
        failed = view.is_truthy()?;
        ask.set("failure", view)?;
    }
    ask.state
        .call_method1("answered", (grant.getattr("call_id")?, failure, failed))?;
    if sent.plan {
        count_plan(ask, sent, status, doc)?;
    } else {
        charge(ask, sent, status, doc)?;
    }
    let id = grant.getattr("grant_id")?;
    call(
        py,
        "harness.runtime.output_allowance",
        "answered",
        (id, record),
    )?;
    // Its tokens in the run's ledger (the input allowance, harness.subscription.token_enforcement): as reported, or its
    // measured input when the answer reported none.
    let usage = record.getattr("usage")?;
    let reported = usage.is_truthy()?;
    let input = if reported {
        // (``prompt`` holds the cached part: wire.Counts.)
        number(&usage, "prompt")?
    } else {
        let read = status < 400 || flag(record, "usage_unknown")?;
        (if read { sent.input } else { 0 })
            .into_pyobject(py)?
            .into_any()
    };
    let (output, cached) = if reported {
        (number(&usage, "output")?, number(&usage, "cache_read")?)
    } else {
        (
            0i64.into_pyobject(py)?.into_any(),
            0i64.into_pyobject(py)?.into_any(),
        )
    };
    let basis = if reported { "reported" } else { "estimate" };
    let tokens =
        dict!(py, {"input" => &input, "output" => &output, "cached" => cached, "basis" => basis});
    let id = record.getattr("request_id")?;
    py.import(LIMIT)?
        .getattr("note_tokens")?
        .call((id,), Some(&tokens))?;
    let mut route = grant.getattr("adapter")?;
    if !route.is_truthy()? {
        route = sent.provider.clone();
    }
    if sent.plan && status != 0 {
        // Haskap's own count of what the plan was used for.
        let told = dict!(py, {
            "requests" => 1, "input_tokens" => reported.then_some(input), "output_tokens" => reported.then_some(output),
        });
        let note = py
            .import("harness.providers.usage_windows")?
            .getattr("note")?;
        match note.call((&route, none(py)), Some(&told)) {
            Err(e)
                if !(e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)) =>
            {
                return Err(e);
            }
            _ => {}
        }
    }
    let state = switch_since(&route)?;
    ask.set("in_flight_when_turned_off", state.is("off"))?;
    ask.set("in_flight_when_disconnected", state.is("disconnected"))?;
    ask.record()
}

// Returns: The switch of ``route`` now, for a request sent while it was on; "on" when it cannot be read.
fn switch_since(route: &Any<'_>) -> PyResult<Text> {
    let py = route.py();
    let gate = py.import("harness.runtime.switchgate")?;
    if !route.is_truthy()? {
        return Ok("on".into());
    }
    match gate.getattr("state_of")?.call1((route,)) {
        Err(e) if e.matches(py, gate.getattr("Unknown")?)? => Ok("on".into()),
        got => string(&got?),
    }
}

// Notes a plan's answer: its tokens, and whether its output limit cut it. It costs no dollars.
fn count_plan<'py>(ask: &Ask<'py>, sent: &Sent<'py>, status: i64, doc: &Any<'py>) -> PyResult<()> {
    let counts = wire::usage(&sent.protocol, doc)?;
    ask.set("truncated", wire::truncated(&sent.protocol, doc)?)?;
    ask.set("usage_unknown", counts.is_none() && status < 400)?;
    if let Some((prompt, read, write, hour, output)) = counts {
        let usage = counted(ask.py, prompt, read, output)?;
        usage.set_item("cache_write", write.add(hour)?)?;
        ask.set("usage", usage)?;
    }
    Ok(())
}

// Charges an answer a key pays for: what it used is charged, an error's too; without usage one refused before any work
// costs nothing, and of any other it is not known (None: its reservation stays counted).
fn charge<'py>(ask: &Ask<'py>, sent: &Sent<'py>, status: i64, doc: &Any<'py>) -> PyResult<()> {
    let (py, record) = (ask.py, ask.call());
    let prices = "harness.record.prices";
    let usage = call(py, prices, "usage_from_response", (&sent.provider, doc))?;
    let mut cost = if unprocessed(status) {
        dollars(py, 0.0)?
    } else {
        none(py)
    };
    ask.set("truncated", wire::truncated(&sent.provider, doc)?)?;
    if !usage.is_none() {
        let written = usage
            .getattr("cache_write")?
            .add(usage.getattr("cache_write_1h")?)?;
        let counts = counted(
            py,
            usage.getattr("prompt")?,
            usage.getattr("cache_read")?,
            usage.getattr("output")?,
        )?;
        counts.set_item("cache_write", written)?;
        ask.set("usage", counts)?;
        // The provider's own searches, at their pinned price.
        let searches = record.getattr("searches")?;
        let each = match &ask.searches {
            Some(held) => get(held, "price")?,
            None => none(py),
        };
        if crate::data::is(&sent.provider, "openrouter") {
            // What OpenRouter reports it charged for all of it, else its usage at the pinned prices.
            let module = "harness.providers.openrouter";
            cost = call(py, module, "reported_cost", (doc,))?;
            if cost.is_none() {
                let each = if each.is_truthy()? {
                    each
                } else {
                    dollars(py, 0.0)?
                };
                let of = (&sent.price, &usage, &sent.charges, searches, each);
                cost = call(py, module, "cost", of)?;
            }
        } else {
            cost = if sent.price.is_none() {
                dollars(py, 0.0)?
            } else {
                sent.price.call_method1("cost", (&usage,))?
            };
            if ask.searches.is_some() {
                cost = cost.add(times(&searches, &each)?)?;
            }
        }
        if let Some(pictures) = &sent.pictures {
            // Those its image tool made, each at the most one costs; a stream's tally does not list them, so it is
            // charged as reserved.
            let mut made = call(py, "harness.runtime.images", "hosted_made", (doc,))?;
            if made.is_none() {
                made = pictures.get_item("taken")?;
            }
            cost = cost.add(times(&made, &pictures.get_item("price")?)?)?;
        }
        ask.set("calculated_usd", rounded(&cost, 6)?)?;
        ask.set("exceeded", past(&cost, &record.getattr("reserved_usd")?)?)?;
    }
    ask.set("usage_unknown", cost.is_none())?;
    ask.charge_ledger(&cost)?;
    // In the day's spending on keys, what is not known counts as it was reserved.
    let counts = if cost.is_none() {
        record.getattr("reserved_usd")?
    } else {
        cost
    };
    match &sent.day {
        Some(day) => call(py, DAY, "settle", (day, counts))?,
        None => call(py, DAY, "add", (counts,))?,
    };
    Ok(())
}

// Returns: The error event that ends a stream which finished with ``why``, as its client's protocol says it.
fn finish_event<'py>(protocol: &Any<'py>, why: &Text) -> PyResult<Raw<'py>> {
    let py = protocol.py();
    let failure = call(py, ZAI, "finish_failure", (why,))?;
    let (message, code) = if failure.is_none() {
        (say!["the stream ended with ", why], why.clone())
    } else {
        (
            failure.getattr("detail")?.extract()?,
            failure.getattr("code")?.extract()?,
        )
    };
    stream_error(protocol, &message, &code)
}

fn stream_error<'py>(protocol: &Any<'py>, message: &Text, code: &Text) -> PyResult<Raw<'py>> {
    let py = protocol.py();
    wire::stream_error(
        protocol,
        &message.into_pyobject(py)?,
        &code.into_pyobject(py)?,
    )
}

// Returns: Whether ``stop`` is a finish reason of an answer that ended abnormally (wire.ABNORMAL_FINISH).
fn abnormal(stop: &Text) -> bool {
    [
        "network_error",
        "model_context_window_exceeded",
        "sensitive",
    ]
    .iter()
    .any(|why| stop.is(why))
}

// A streamed answer on its way to its client.
struct Relay<'a, 'py> {
    ask: &'a mut Ask<'py>,
    sent: &'a Sent<'py>,
    // The provider's open answer, and what it answered with.
    answer: Any<'py>,
    status: i64,
    headers: Any<'py>,
    tally: StreamTally,
    accounted: bool,
    // The client's side, None once it has gone.
    client: Option<Any<'py>>,
    // What broke the connection to the provider.
    broke: Text,
}

impl<'py> Relay<'_, 'py> {
    // Returns: Whether the stream is not a whole answer. (Its client has a provider's own error event already.)
    fn unfinished(&self) -> bool {
        self.tally.garbled || (self.tally.error.is_none() && !self.tally.ended)
    }

    fn zai(&self) -> bool {
        ["glm", "glm-coding"]
            .iter()
            .any(|id| crate::data::is(&self.sent.provider, id))
    }

    // Returns: The failure of a stream that is not a whole answer.
    fn unfinished_failure(&self) -> PyResult<Any<'py>> {
        let py = self.ask.py;
        let garbled = self.tally.garbled;
        if self.zai() && !garbled {
            return call(py, ZAI, "finish_failure", ("network_error",));
        }
        let (detail, code) = if garbled {
            (
                "the provider's stream had an event that is not JSON; nothing after it can be relied on",
                "stream_garbled",
            )
        } else {
            (
                "the provider's stream ended before the end its protocol documents; what arrived is not known to be \
                 the whole answer",
                "stream_unfinished",
            )
        };
        let outage = py.import(CLASSIFY)?.getattr("OUTAGE")?;
        call(py, CLASSIFY, "Failure", (outage, detail, none(py), code))
    }

    // Accounts for the stream, once.
    fn account(&mut self) -> PyResult<()> {
        if self.accounted {
            return Ok(());
        }
        self.accounted = true;
        let py = self.ask.py;
        let tally = &self.tally;
        let broke = if self.broke.is_empty() {
            Text::default()
        } else {
            say![" (", self.broke, ")"]
        };
        let (mut why, mut ended) = (Text::default(), None);
        if abnormal(&tally.stop) {
            why = say![
                "the stream ended abnormally (finish_reason ",
                tally.stop,
                "); the client was given an error, not an answer"
            ];
            ended = Some(call(py, ZAI, "finish_failure", (&tally.stop,))?);
        } else if tally.garbled {
            ended = Some(self.unfinished_failure()?);
            why = "the stream had an event that is not JSON; nothing after it was passed on and the client was given \
                   an error, not an answer"
                .into();
        } else if let Some(error) = &tally.error {
            let message: Text = wire::error_message(error.bind(py).as_any())?.extract()?;
            let message = if message.is_empty() {
                "no detail".into()
            } else {
                message
            };
            why = say!["the stream ended with an error: ", message];
        } else if self.unfinished() {
            ended = Some(self.unfinished_failure()?);
            let usage = if tally.r#final {
                ""
            } else {
                " (before the provider reported its usage)"
            };
            why = say![
                "the stream ended before the end its protocol documents",
                usage,
                broke,
                "; the client was given an error, not an answer"
            ];
        } else if !tally.r#final {
            why = say![
                "the stream ended before the provider reported its usage",
                broke
            ];
        }
        if !why.is_empty() {
            self.ask.set("reason", why)?;
        }
        let doc = tally.answer(py)?.into_any();
        let ended = ended.filter(|e| !e.is_none());
        account(
            self.ask,
            self.sent,
            self.status,
            &doc,
            None,
            &self.headers,
            ended,
        )
    }

    // Writes ``data`` to the client; after an error it is taken as gone, and nothing more is written.
    fn pass(&mut self, data: &[u8]) -> PyResult<()> {
        let Some(client) = self.client.as_ref().filter(|_| !data.is_empty()) else {
            return Ok(());
        };
        let py = client.py();
        let write = || {
            client.call_method1("write", (PyBytes::new(py, data),))?;
            client.call_method0("flush")
        };
        match write() {
            Err(e) if e.is_instance_of::<PyOSError>(py) => self.client = None,
            wrote => drop(wrote?),
        }
        Ok(())
    }

    // Returns: An event as the client reads it (nothing, for some of a bridged stream's).
    fn translated(&self, event: Raw<'py>) -> PyResult<Raw<'py>> {
        match &self.sent.bridge {
            Some(bridge) => Ok(bridge.call_method1("event", (event,))?.cast_into()?),
            None => Ok(event),
        }
    }

    fn head(&mut self) -> PyResult<()> {
        let handler = self.ask.handler.clone();
        let py = handler.py();
        let kind = crate::py::or(&get(&self.headers, "Content-Type")?, "text/event-stream")?;
        let fresh = PyString::new(py, "no-cache").into_any();
        let status = self.status.into_pyobject(py)?.into_any();
        match head(
            &handler,
            &status,
            &[("Content-Type", kind), ("Cache-Control", fresh)],
        ) {
            Err(e) if e.is_instance_of::<PyOSError>(py) => {}
            told => {
                told?;
                self.client = Some(handler.getattr("wfile")?);
            }
        }
        Ok(())
    }

    // Returns: The next bytes of the stream, None at its end or where the connection breaks.
    fn next(&mut self) -> PyResult<Option<Raw<'py>>> {
        let py = self.ask.py;
        match self.answer.call_method1("read1", (65536,)) {
            Ok(data) if data.is_truthy()? => Ok(Some(data.cast_into()?)),
            Ok(_) => Ok(None),
            Err(e) => {
                let http = py.import("http.client")?.getattr("HTTPException")?;
                if !e.is_instance_of::<PyOSError>(py) && !e.matches(py, http)? {
                    return Err(e);
                }
                let kind: Text = e.get_type(py).getattr("__name__")?.extract()?;
                let said = say![kind, ": ", string(e.value(py).as_any())?];
                let cut = pyo3::types::PySlice::new(py, 0, 200, 1);
                self.broke = said.into_pyobject(py)?.get_item(cut)?.extract()?;
                Ok(None)
            }
        }
    }

    fn run(&mut self) -> PyResult<()> {
        let py = self.ask.py;
        while let Some(data) = self.next()? {
            let events = self.tally.feed(py, data.as_bytes())?;
            if events.is_empty() {
                continue;
            }
            if abnormal(&self.tally.stop) {
                // Its usage is still the run's cost, but a client library may read the event as a normal stop and take
                // half an answer for the whole one: it is given an error instead.
                self.account()?;
                let error = finish_event(&self.sent.client_protocol(), &self.tally.stop)?;
                return self.pass(error.as_bytes());
            }
            if self.tally.garbled {
                // Nothing from here on is passed on (a client library may drop everything after such a line, the error
                // that ends the stream too), but the rest is still read for the usage it reports.
                continue;
            }
            if self.tally.r#final && self.tally.ended {
                self.account()?;
            }
            let mut ready = Vec::new();
            for event in events {
                ready.extend_from_slice(self.translated(event)?.as_bytes());
            }
            self.pass(&ready)?;
        }
        let rest = self.tally.rest(py)?;
        if abnormal(&self.tally.stop) {
            return Ok(());
        }
        let unfinished = self.unfinished();
        self.account()?;
        let last = if !unfinished {
            self.translated(rest)?
        } else if self.zai() && !self.tally.garbled {
            // (A fragment of an event the stream broke off in is not passed on: it would run into the error event.)
            finish_event(&self.sent.client_protocol(), &"network_error".into())?
        } else {
            let code = if self.tally.garbled {
                "stream_garbled"
            } else {
                "stream_unfinished"
            };
            let why = text_of(self.ask.call(), "reason")?;
            stream_error(&self.sent.client_protocol(), &why, &code.into())?
        };
        self.pass(last.as_bytes())
    }
}

// Passes the open answer ``answer`` on to the client as it arrives, and accounts for it from its own events, once.
pub fn relay<'py>(ask: &mut Ask<'py>, sent: &Sent<'py>, answer: Any<'py>) -> Flow<()> {
    let py = ask.py;
    let mut relay = Relay {
        status: answer.getattr("status")?.extract()?,
        headers: answer.getattr("headers")?,
        tally: StreamTally::new(&sent.protocol),
        ask,
        sent,
        answer,
        accounted: false,
        client: None,
        broke: Text::default(),
    };
    relay.head()?;
    let ran = relay.run();
    crate::data::quiet(py, relay.answer.call_method0("close"))?;
    relay.account()?;
    Ok(ran?)
}
