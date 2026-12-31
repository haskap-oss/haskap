// harness/platform/shared/native/src/runtime/proxy_media.rs
// Purpose: The requests at Haskap's model proxy that a key pays for as a whole, not by a model's tokens: pictures,
//   speech, transcriptions, embeddings, and a tool's own requests to Gemini. Each goes one way (runtime/proxy_ask.rs):
//   admitted on its entry's grant, its paying connection asked, read and priced, refused unsent without a pinned
//   price, counted against the run's request limit, held at its worst case inside the run's spending limit and the
//   day's cap on keys, sent with that connection's key whatever the grant's own route is, charged from its answer (its
//   worst case where that does not say), recorded, and answered. How each is read, priced and charged is the module's
//   of harness/runtime named after it.
// Used by: runtime/proxy_request.rs.

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};

use crate::data::{Any, Dict, as_dict, call, dict, int, is_bool};
use crate::py::{Text, get, or};
use crate::runtime::proxy::{Body, Raw, unreadable, written};
use crate::runtime::proxy_answer::document;
use crate::runtime::proxy_ask::{
    Ask, DAY, Flow, Hold, LIMIT, Lost, PROXY, SEARCHES, answer, content_length, dollars, flag,
    get_from, head, json_kind, kind_in, lost, none, number, refuse, rounded, say, text_of, tokens,
    unless, unless_raised, unprocessed, whole, without_key, words_of,
};
use crate::runtime::proxy_state::{counted, token_hex};

const IMAGES: &str = "harness.runtime.images";
const OPENROUTER_IMAGES: &str = "harness.runtime.openrouter_images";
const EMBEDDINGS: &str = "harness.runtime.embeddings";
const SPEECH: &str = "harness.runtime.speech";
const TRANSCRIPTION: &str = "harness.runtime.transcription";
const NATIVE: &str = "harness.runtime.native_media";
const GOOGLE_SPEECH: &str = "harness.runtime.cloud_tts";
const GEMINI: &str = "harness.runtime.gemini";

// Returns: Name ``name`` of module ``module``, as text.
fn said_by(py: Python<'_>, module: &str, name: &str) -> PyResult<Text> {
    text_of(py.import(module)?.as_any(), name)
}

// Returns: What ``got`` read of a request; one its module cannot read is refused with why, after ``before`` and before
//   ``after``.
fn readable<T>(
    py: Python<'_>,
    got: PyResult<T>,
    module: &str,
    error: &str,
    before: &str,
    after: &str,
) -> Flow<T> {
    match unless_raised(py, got, module, error)? {
        Ok(read) => Ok(read),
        Err(e) => refuse(400, say![before, words_of(py, &e)?, after]),
    }
}

const UNREAD: &str = "the request could not be read: ";

fn no_price<T>(what: &str, model: &Text, place: &str) -> Flow<T> {
    let end = ", so its cost cannot be bounded; not sent";
    refuse(
        400,
        say![
            "no price is pinned for the ",
            what,
            " model ",
            model,
            place,
            end
        ],
    )
}

// Returns: Why ``provider`` may not pay for a request now, or None: ``connect`` without its key.
fn payer_refusal<'py>(
    ask: &Ask<'py>,
    provider: &Any<'py>,
    connect: &Text,
) -> PyResult<Option<Text>> {
    if !ask.key(provider)?.is_truthy()? || ask.dropped(provider)? {
        return Ok(Some(connect.clone()));
    }
    let decision = match ask.decision(provider)? {
        Ok(decision) => decision,
        Err(unknown) => return Ok(Some(say![words_of(ask.py, &unknown)?, "; not sent"])),
    };
    if flag(&decision, "ok")? {
        return Ok(None);
    }
    let reason: Text = decision.getattr("reason")?.extract()?;
    Ok(Some(say![reason.cut_end('.'), ". Not sent."]))
}

fn check_payer<'py>(ask: &Ask<'py>, provider: &Any<'py>, connect: &Text) -> Flow<()> {
    match payer_refusal(ask, provider, connect)? {
        Some(why) => refuse(403, why),
        None => Ok(()),
    }
}

fn named<'py>(ask: &Ask<'py>) -> Dict<'py> {
    PyDict::new(ask.py)
}

// Returns: ``spent`` where the answer said it, else its worst case.
fn or_worst<'py>(spent: Any<'py>, worst: &Any<'py>) -> Any<'py> {
    if spent.is_none() {
        worst.clone()
    } else {
        spent
    }
}

// Returns: What a request that was not answered with 200 cost: nothing where its provider refused it.
fn cost_of_failure<'py>(status: i64, worst: &Any<'py>) -> PyResult<Any<'py>> {
    if (400..500).contains(&status) || unprocessed(status) {
        dollars(worst.py(), 0.0)
    } else {
        Ok(worst.clone())
    }
}

// What a kind of request paid as a whole says of itself once it was read.
struct Priced<'py> {
    provider: Any<'py>,
    // The path it is sent on, where that is not the one it came on.
    path: Option<Text>,
    // What its row in requests.jsonl says of it.
    what: Dict<'py>,
    hold: Hold<'py>,
    // What _forward is told beyond that it is no stream.
    sending: Dict<'py>,
    // The type of its answer: its own headers' or this, and this alone where they are not asked.
    kind: &'static str,
    own_kind: bool,
}

// Sends a priced request, charges what ``cost`` finds in its answer (its status, and its body) and answers it.
fn pay<'py>(
    ask: &Ask<'py>,
    priced: Priced<'py>,
    body: &Raw<'py>,
    cost: impl FnOnce(i64, &Raw<'py>) -> PyResult<Any<'py>>,
) -> Flow<()> {
    ask.take_one()?;
    let what = priced.what;
    let held = ask.hold(priced.hold, |_| Ok(what), || ask.uncount())?;
    priced.sending.set_item("stream", false)?;
    let path = priced.path.as_ref();
    let (status, out, headers) = ask.send(
        &held,
        &held.worst,
        path,
        &priced.provider,
        body,
        &priced.sending,
    )?;
    let spent = cost(status.extract()?, &out)?;
    ask.charge(&held, &status, &spent)?;
    let kind = if priced.own_kind {
        kind_in(&headers, priced.kind)?
    } else {
        PyString::new(ask.py, priced.kind).into_any()
    };
    Ok(ask.answer(&status, kind, &out)?)
}

// ---- pictures

// An image request, paid by the first connection that makes images and may send now, whatever the grant's own route. A
// streamed answer is read whole and passed on as it came.
pub fn pictures(ask: &mut Ask<'_>) -> Flow<()> {
    ask.admit("<images>")?;
    let py = ask.py;
    if !flag(ask.grant(), "images")? {
        return refuse(
            403,
            "this entry does not make images (its manifest's network.images); not sent",
        );
    }
    let images = py.import(IMAGES)?;
    let (mut payer, mut why) = (None, None);
    for route in images.getattr("PAYERS")?.try_iter()? {
        let route = route?;
        if !ask.key(&route)?.is_truthy()? || ask.dropped(&route)? {
            continue;
        }
        let Ok(decision) = ask.decision(&route)? else {
            continue;
        };
        if flag(&decision, "ok")? {
            payer = Some(route);
            break;
        }
        if why.is_none() {
            why = Some(text_of(&decision, "reason")?);
        }
    }
    let Some(provider) = payer else {
        let connect = said_by(py, IMAGES, "CONNECT")?;
        return refuse(403, because(connect, why.unwrap_or_default().cut_end('.')));
    };
    ask.set("provider", &provider)?;
    ask.set("billing", "api")?;
    let raw = ask.read()?;
    let kind: Text = crate::data::string(&or(&ask.header("Content-Type")?, "application/json")?)?;
    if kind.contains("\r") || kind.contains("\n") {
        return refuse(400, "the request's Content-Type is not one line");
    }
    let got = images.getattr("read")?.call1((raw, &kind));
    let req = readable(py, got, IMAGES, "ImageError", UNREAD, "")?;
    if crate::data::is(&provider, "openrouter") {
        return openrouter_pictures(ask, &req);
    }
    let model = req.getattr("model")?;
    let price = images.getattr("price_of")?.call1((&provider, &model))?;
    let model = crate::data::string(&model)?;
    ask.set("model", say![crate::data::string(&provider)?, "/", model])?;
    if price.is_none() {
        return no_price("image", &model, "");
    }
    let worst = images.getattr("worst_usd")?.call1((&price, &req))?;
    let stream = req.getattr("stream")?;
    let priced = Priced {
        provider,
        path: Some(ask.route.clone()),
        what: dict!(py, {
            "kind" => "images", "images_asked" => req.getattr("n")?, "images_given" => req.getattr("given")?,
        }),
        hold: Hold::at(worst.clone())?,
        sending: dict!(py, {"content_type" => req.getattr("content_type")?}),
        kind: if stream.is_truthy()? {
            "text/event-stream"
        } else {
            "application/json"
        },
        own_kind: true,
    };
    let body = req.getattr("body")?.cast_into().map_err(PyErr::from)?;
    pay(ask, priced, &body, |status, out| {
        let usage = images.getattr("usage_of")?.call1((out, stream))?;
        if usage.is_none() {
            return if unprocessed(status) {
                dollars(py, 0.0)
            } else {
                Ok(worst)
            };
        }
        let (input, output) = (
            number(&usage, "input_tokens")?,
            number(&usage, "output_tokens")?,
        );
        ask.set("usage", tokens(&input, &output)?)?;
        images.getattr("cost")?.call1((price, usage))
    })
}

// Returns: ``connect``, with why the connection that is there may not pay.
fn because(connect: Text, why: Text) -> Text {
    if why.is_empty() {
        connect
    } else {
        say![connect, " (", why, ")"]
    }
}

// The same where an OpenRouter key pays: one of its chat requests for each picture asked for, answered in the Images
// API's shape.
fn openrouter_pictures<'py>(ask: &Ask<'py>, req: &Any<'py>) -> Flow<()> {
    let py = ask.py;
    let images = py.import(OPENROUTER_IMAGES)?;
    let asked = text_of(req, "model")?;
    let model = images.getattr("model_for")?.call1((&asked,))?;
    let named = if model.is_truthy()? {
        crate::data::string(&model)?
    } else {
        asked.clone()
    };
    ask.set("model", say!["openrouter/", named])?;
    if !model.is_truthy()? {
        return no_price("image", &asked, " on OpenRouter");
    }
    let given = (
        req,
        req.getattr("body")?,
        req.getattr("content_type")?,
        &model,
    );
    let plan = match images.getattr("plan")?.call1(given) {
        // (Its ImageError is a ValueError.)
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => {
            return refuse(400, say![words_of(py, &e)?, "; not sent"]);
        }
        plan => plan?,
    };
    let stream = req.getattr("stream")?;
    let worst = plan.getattr("worst_each")?;
    let bodies = plan
        .getattr("requests")?
        .try_iter()?
        .map(|b| Ok(b?.cast_into()?));
    let bodies: Vec<Raw<'py>> = bodies.collect::<PyResult<_>>()?;
    paid_pictures(ask, &worst, &bodies, "/chat/completions", req, |outs| {
        let docs = pyo3::types::PyList::empty(py);
        let (mut spent, mut failed) = (dollars(py, 0.0)?, None);
        for (status, out) in outs {
            let doc = as_dict(&document(&out)?);
            let mut cost = none(py);
            if let Some(doc) = &doc {
                cost = images.getattr("cost_of")?.call1((&model, doc))?;
            }
            let code: i64 = status.extract()?;
            if let (200, Some(doc)) = (code, doc) {
                docs.append(doc)?;
                cost = or_worst(cost, &worst);
            } else {
                failed = failed.or(Some((status, out)));
                if cost.is_none() {
                    cost = if unprocessed(code) {
                        dollars(py, 0.0)?
                    } else {
                        worst.clone()
                    };
                }
            }
            spent = spent.add(cost)?;
        }
        if let Some((status, out)) = failed.filter(|_| docs.is_empty()) {
            return Ok(Made {
                status,
                out,
                kind: json_kind(py),
                spent,
            });
        }
        let kind = if stream.is_truthy()? {
            "text/event-stream"
        } else {
            "application/json"
        };
        Ok(Made {
            status: 200i64.into_pyobject(py)?.into_any(),
            out: images
                .getattr("answer")?
                .call1((docs, stream))?
                .cast_into()?,
            kind: PyString::new(py, kind).into_any(),
            spent,
        })
    })
}

// OpenRouter's own Image API, from a tool whose openrouter.ai is intercepted: passed on as sent, charged at the cost
// OpenRouter reports.
pub fn openrouter_native(ask: &mut Ask<'_>) -> Flow<()> {
    ask.admit("openrouter")?;
    let py = ask.py;
    let provider = PyString::new(py, "openrouter").into_any();
    check_payer(ask, &provider, &said_by(py, IMAGES, "CONNECT")?)?;
    let raw = ask.read()?;
    let images = py.import(OPENROUTER_IMAGES)?;
    let got = images.getattr("read_native")?.call1((&raw,));
    let req = readable(py, got, OPENROUTER_IMAGES, "ImageError", "", "; not sent")?;
    ask.set("model", say!["openrouter/", text_of(&req, "model")?])?;
    let worst = req.getattr("worst")?;
    let route = said_by(py, OPENROUTER_IMAGES, "NATIVE_ROUTE")?;
    paid_pictures(ask, &worst, &[raw], &route.seen(), &req, |outs| {
        let (status, out) = outs.into_iter().next().expect("one was answered");
        let mut spent = images.getattr("native_cost")?.call1((&out,))?;
        if spent.is_none() {
            let free = unprocessed(status.extract()?);
            spent = if free {
                dollars(py, 0.0)?
            } else {
                worst.clone()
            };
        }
        Ok(Made {
            status,
            out,
            kind: json_kind(py),
            spent,
        })
    })
}

// What the answers to picture requests are to their client, and cost.
struct Made<'py> {
    status: Any<'py>,
    out: Raw<'py>,
    kind: Any<'py>,
    spent: Any<'py>,
}

// Sends picture requests ``bodies`` to OpenRouter's ``path``, in order, until one fails: each counted against the run's
// request limit, all held together at ``worst`` apiece. ``made`` turns the answers into one. A request sent with no
// answer is charged at its worst case.
fn paid_pictures<'py>(
    ask: &Ask<'py>,
    worst: &Any<'py>,
    bodies: &[Raw<'py>],
    path: &str,
    req: &Any<'py>,
    made: impl FnOnce(Vec<(Any<'py>, Raw<'py>)>) -> PyResult<Made<'py>>,
) -> Flow<()> {
    let py = ask.py;
    let provider = PyString::new(py, "openrouter").into_any();
    ask.set("provider", &provider)?;
    ask.set("billing", "api")?;
    ask.number()?;
    let mut ids = vec![ask.call().getattr("request_id")?];
    for _ in bodies.iter().skip(1) {
        let id = format!("req-{}", token_hex(py, 6)?);
        ids.push(PyString::new(py, &id).into_any());
    }
    let give_back = |from: usize, to: usize| -> PyResult<()> {
        for id in ids.iter().take(to).skip(from) {
            call(py, LIMIT, "untake", (id,))?;
        }
        Ok(())
    };
    for (taken, id) in ids.iter().enumerate() {
        let why = ask.count(id)?;
        if !why.is_empty() {
            give_back(0, taken)?;
            return refuse(400, why);
        }
    }
    let what = dict!(py, {
        "kind" => "images", "images_asked" => req.getattr("n")?, "images_given" => req.getattr("given")?,
    });
    let all = ids.len();
    let hold = Hold::at(worst.mul(bodies.len())?)?;
    let held = ask.hold(hold, |_| Ok(what), || give_back(0, all))?;
    let key = or(&ask.key(&provider)?, "")?;
    let (mut outs, mut unanswered) = (Vec::new(), 0);
    let path = Text::from(path);
    for body in bodies {
        let sending = dict!(py, {"stream" => false});
        let e = match ask.forward(Some(&path), &provider, &key, body, &sending) {
            Ok((status, out, _headers)) => {
                let good = status.eq(200)?;
                outs.push((status, whole(&out)?));
                if good {
                    continue;
                }
                break;
            }
            Err(e) => e,
        };
        let how = lost(py, &e)?;
        if let Lost::Unanswered = how {
            unanswered = 1;
        }
        if !outs.is_empty() {
            break;
        }
        match how {
            Lost::NotSent { unknown } => {
                give_back(0, all)?;
                ask.tell_ledger(&dollars(py, 0.0)?)?;
                let status = if unknown { 503 } else { 403 };
                return refuse(status, say![words_of(py, &e)?, "; not sent"]);
            }
            Lost::Unanswered => {
                ask.tell_ledger(&none(py))?;
                call(py, DAY, "add", (worst,))?;
                give_back(1, all)?;
                return refuse(502, say!["upstream unreachable: ", words_of(py, &e)?]);
            }
        }
    }
    give_back(outs.len() + unanswered, all)?;
    let mut made = made(outs)?;
    if unanswered > 0 {
        made.spent = made.spent.add(worst)?;
    }
    ask.charge(&held, &made.status, &made.spent)?;
    Ok(ask.answer(&made.status, made.kind, &made.out)?)
}

// ---- speech and transcriptions

// An entry's speech with OpenAI's voices.
pub fn speech(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    let module = py.import(SPEECH)?;
    let provider = module.getattr("PAYER")?;
    ask.admit(&provider)?;
    if !flag(ask.grant(), "speech")? {
        let why = "this entry does not make speech with OpenAI's voices (its manifest's network.speech); not sent";
        return refuse(403, why);
    }
    check_payer(ask, &provider, &said_by(py, SPEECH, "CONNECT")?)?;
    ask.set("billing", "api")?;
    let raw = ask.read()?;
    let req = readable(
        py,
        module.getattr("read")?.call1((&raw,)),
        SPEECH,
        "SpeechError",
        UNREAD,
        "",
    )?;
    let model = text_of(&req, "model")?;
    let price = module.getattr("price_of")?.call1((&model,))?;
    ask.set("model", say![crate::data::string(&provider)?, "/", model])?;
    if price.is_none() {
        return no_price("speech", &model, "");
    }
    let worst = module.getattr("worst_usd")?.call1((&price, &req))?;
    let priced = Priced {
        provider,
        path: Some(ask.route.clone()),
        what: dict!(py, {"kind" => "speech", "characters" => req.getattr("chars")?}),
        hold: Hold::at(worst.clone())?,
        sending: named(ask),
        kind: "application/octet-stream",
        own_kind: true,
    };
    pay(ask, priced, &raw, |status, out| {
        if status != 200 {
            return cost_of_failure(status, &worst);
        }
        let got = module.getattr("cost")?.call1((price, req, out))?;
        let usage = got.get_item(1)?;
        ask.set(
            "usage",
            tokens(&number(&usage, "prompt")?, &number(&usage, "output")?)?,
        )?;
        Ok(or_worst(got.get_item(0)?, &worst))
    })
}

// An entry's speech recognised through OpenRouter, reserved at the length of the audio it holds.
pub fn transcription(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    let module = py.import(TRANSCRIPTION)?;
    let provider = module.getattr("PAYER")?;
    ask.admit(&provider)?;
    if !flag(ask.grant(), "transcription")? {
        return refuse(
            403,
            "this entry does not have speech recognised through OpenRouter (its manifest's network.transcription); \
             not sent",
        );
    }
    check_payer(ask, &provider, &said_by(py, TRANSCRIPTION, "CONNECT")?)?;
    ask.set("billing", "api")?;
    let most = module.getattr("MAX_BYTES")?;
    if content_length(&ask.handler.getattr("headers")?)?.gt(&most)? {
        let most = crate::data::string(&most)?;
        return refuse(
            400,
            say![
                "a transcription request is at most ",
                most,
                " bytes; not sent"
            ],
        );
    }
    let raw = ask.read()?;
    let kind = or(&ask.header("Content-Type")?, "")?;
    let got = module.getattr("read")?.call1((&raw, kind));
    let req = readable(
        py,
        got,
        TRANSCRIPTION,
        "TranscriptionError",
        UNREAD,
        "; not sent",
    )?;
    let model = text_of(&req, "model")?;
    let price = module.getattr("price_of")?.call1((&model,))?;
    ask.set("model", say![crate::data::string(&provider)?, "/", model])?;
    if price.is_none() {
        return no_price("transcription", &model, "");
    }
    let worst = module.getattr("worst_usd")?.call1((&price, &req))?;
    let seconds = rounded(&req.getattr("seconds")?, 3)?;
    let priced = Priced {
        provider,
        path: Some(ask.route.clone()),
        what: dict!(py, {"kind" => "transcription", "seconds" => seconds}),
        hold: Hold::small(worst.clone())?,
        sending: named(ask),
        kind: "application/json",
        own_kind: true,
    };
    pay(ask, priced, &raw, |status, out| {
        if status != 200 {
            return cost_of_failure(status, &worst);
        }
        let got = module.getattr("cost")?.call1((price, req, out))?;
        let spent = got.get_item(0)?;
        if spent.is_none() {
            ask.set("usage_unknown", true)?;
        }
        // Its audio's billed seconds, where a text request records its prompt tokens.
        let billed = module
            .getattr("billed_seconds")?
            .call1((got.get_item(1)?,))?;
        ask.set("usage", counted(py, billed, 0, 0)?)?;
        Ok(or_worst(spent, &worst))
    })
}

// A picture or speech on the own API of its grant's provider (Z.ai's, DashScope's), paid by that provider's key in its
// saved region.
pub fn native(ask: &mut Ask<'_>, kind: &Any<'_>) -> Flow<()> {
    let py = ask.py;
    let provider = ask.grant().getattr("adapter")?;
    ask.admit(&provider)?;
    let decision = match ask.decision(&provider)? {
        Ok(decision) => decision,
        Err(unknown) => return refuse(503, say![words_of(py, &unknown)?, "; not sent"]),
    };
    if !flag(&decision, "ok")? {
        let adapter = call(py, "harness.providers", "adapter", (&provider,))?;
        return ask.turned_down(&adapter, &decision);
    }
    let key = ask.key(&provider)?;
    if !key.is_truthy()? || ask.dropped(&provider)? {
        return refuse(
            502,
            say!["no upstream key for ", crate::data::string(&provider)?],
        );
    }
    ask.set("billing", "api")?;
    let raw = ask.read()?;
    let saved = ask.state.call_method1("settings_of", (&provider, key))?;
    let region = crate::data::text(&get(&saved, "region")?)?;
    let module = py.import(NATIVE)?;
    let got = module
        .getattr("read")?
        .call1((&provider, kind, &raw, region));
    let req = readable(py, got, NATIVE, "MediaError", "", "; not sent")?;
    ask.set(
        "model",
        say![
            crate::data::string(&provider)?,
            "/",
            text_of(&req, "model")?
        ],
    )?;
    let headers = get_from(&module.getattr("HEADERS")?, &provider)?;
    let headers = if headers.is_none() {
        pyo3::types::PyTuple::empty(py).into_any()
    } else {
        headers
    };
    let chars = req.getattr("chars")?;
    let priced = Priced {
        path: None,
        what: dict!(py, {
            "kind" => req.getattr("kind")?, "images_asked" => req.getattr("images")?, "characters" => &chars,
        }),
        hold: Hold::at(req.getattr("worst")?)?,
        sending: dict!(py, {
            "strip_base" => module.getattr("STRIP")?.get_item(&provider)?, "extra_headers" => headers,
        }),
        provider,
        kind: "application/json",
        own_kind: true,
    };
    pay(ask, priced, &raw, |status, out| {
        ask.set("usage", counted(py, chars, 0, 0)?)?;
        module.getattr("cost")?.call1((req, status, out))
    })
}

// Google Cloud Text-to-Speech, on the Gemini API key.
pub fn google_speech(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    let module = py.import(GOOGLE_SPEECH)?;
    let provider = module.getattr("PAYER")?;
    ask.admit(&provider)?;
    if !flag(ask.grant(), "gemini")? && ask.grant().getattr("adapter")?.ne(&provider)? {
        return refuse(
            403,
            "this entry does not use Google's services itself (its manifest's network.gemini); not sent",
        );
    }
    check_payer(ask, &provider, &said_by(py, GOOGLE_SPEECH, "CONNECT")?)?;
    ask.set("billing", "api")?;
    let raw = ask.read()?;
    let req = readable(
        py,
        module.getattr("read")?.call1((&raw,)),
        GOOGLE_SPEECH,
        "TTSError",
        UNREAD,
        "",
    )?;
    let model = req.getattr("model")?;
    let mut voice = or(&model, "")?;
    if !voice.is_truthy()? {
        voice = or(&req.getattr("voice")?, "default")?;
    }
    ask.set(
        "model",
        say!["google-cloud-tts/", crate::data::string(&voice)?],
    )?;
    let worst = module.getattr("worst_usd")?.call1((&req,))?;
    if worst.is_none() {
        return no_price("speech", &crate::data::string(&model)?, "");
    }
    let chars = req.getattr("chars")?;
    let priced = Priced {
        provider,
        path: Some(without_key(py, &ask.path, false)?),
        what: dict!(py, {"kind" => "speech", "characters" => &chars}),
        hold: Hold::at(worst.clone())?,
        sending: dict!(py, {
            "key_header" => "x-goog-api-key", "base_url" => py.import(PROXY)?.getattr("CLOUD_TTS_BASE")?,
        }),
        kind: "application/json",
        own_kind: false,
    };
    pay(ask, priced, &raw, |status, out| {
        if status != 200 {
            // Google bills only the speech it made.
            return dollars(py, 0.0);
        }
        ask.set("usage", counted(py, chars, 0, 0)?)?;
        Ok(or_worst(module.getattr("cost")?.call1((req, out))?, &worst))
    })
}

// ---- embeddings

// An entry's embeddings: one of OpenAI's own models with an OpenAI key connected goes there; anything else is answered
// by Haskap's own embedding model in its confined worker, at $0, nothing sent.
pub fn embeddings(ask: &mut Ask<'_>) -> Flow<()> {
    let py = ask.py;
    let module = py.import(EMBEDDINGS)?;
    let own = module.getattr("LOCAL_PROVIDER")?;
    ask.admit(&own)?;
    if !flag(ask.grant(), "embeddings")? {
        let why =
            "this entry does not make embeddings (its manifest's network.embeddings); not sent";
        return refuse(403, why);
    }
    let raw = ask.read()?;
    let req = readable(
        py,
        module.getattr("read")?.call1((&raw,)),
        EMBEDDINGS,
        "EmbeddingError",
        UNREAD,
        "",
    )?;
    let model = req.getattr("model")?;
    let price = module.getattr("price_of")?.call1((&model,))?;
    let provider = module.getattr("PAYER")?;
    let inputs = req.getattr("count")?;
    if price.is_none() || payer_refusal(ask, &provider, &"no key".into())?.is_some() {
        ask.number()?;
        let refusal: Text = module.getattr("local_refusal")?.call1((&req,))?.extract()?;
        let mut used = module.getattr("local_model")?.call0()?;
        if !used.is_truthy()? {
            used = model;
        }
        ask.set(
            "model",
            say![crate::data::string(&own)?, "/", crate::data::string(&used)?],
        )?;
        unless(400, refusal)?;
        ask.count_one()?;
        let what = dict!(py, {"kind" => "embeddings", "inputs" => inputs});
        ask.note_sent(&what, &dollars(py, 0.0)?, &Text::default())?;
        let got = match unless_raised(
            py,
            module.getattr("answer_locally")?.call1((req,)),
            EMBEDDINGS,
            "EmbeddingError",
        )? {
            Ok(got) => got,
            Err(e) => {
                return refuse(
                    502,
                    say![
                        "Haskap's embedding model gave no answer: ",
                        words_of(py, &e)?
                    ],
                );
            }
        };
        let (out, used) = got.extract::<(Raw<'_>, Any<'_>)>()?;
        ask.set("status", 200)?;
        ask.set("calculated_usd", 0.0)?;
        ask.set("usage", counted(py, used, 0, 0)?)?;
        ask.record()?;
        return Ok(answer(&ask.handler, 200, json_kind(py), &out)?);
    }
    ask.set("provider", &provider)?;
    ask.set("billing", "api")?;
    ask.set(
        "model",
        say![
            crate::data::string(&provider)?,
            "/",
            crate::data::string(&model)?
        ],
    )?;
    let worst = module.getattr("worst_usd")?.call1((&price, &raw, &req))?;
    let priced = Priced {
        provider,
        path: Some("/embeddings".into()),
        what: dict!(py, {"kind" => "embeddings", "inputs" => inputs}),
        hold: Hold::small(worst.clone())?,
        sending: named(ask),
        kind: "application/json",
        own_kind: true,
    };
    pay(ask, priced, &raw, |status, out| {
        if status != 200 {
            return cost_of_failure(status, &worst);
        }
        let got = module.getattr("cost")?.call1((price, out))?;
        let prompt = number(&got.get_item(1)?, "prompt")?;
        ask.set("usage", counted(py, prompt, 0, 0)?)?;
        Ok(or_worst(got.get_item(0)?, &worst))
    })
}

// ---- Gemini's own API

// Refuses a request of an entry that does not use Gemini itself, or without the Gemini key's connection allowed to send.
// Returns: The key.
fn gemini_key<'py>(ask: &Ask<'py>, provider: &Any<'py>) -> Flow<Any<'py>> {
    let py = ask.py;
    if !flag(ask.grant(), "gemini")? && ask.grant().getattr("adapter")?.ne(provider)? {
        return refuse(
            403,
            "this entry does not use Gemini itself (its manifest's network.gemini); not sent",
        );
    }
    let key = ask.key(provider)?;
    let mut why = Text::default();
    if key.is_truthy()?
        && !ask.dropped(provider)?
        && let Ok(decision) = ask.decision(provider)?
    {
        if flag(&decision, "ok")? {
            return Ok(key);
        }
        why = decision.getattr("reason")?.extract::<Text>()?.cut_end('.');
    }
    refuse(403, because(said_by(py, GEMINI, "CONNECT")?, why))
}

fn gemini_sending<'py>(py: Python<'py>) -> PyResult<Dict<'py>> {
    Ok(dict!(py, {"strip_base" => "/v1beta/openai", "key_header" => "x-goog-api-key"}))
}

// A request on Gemini's native API (``model`` and whether it streams, from its path), its Google searches counted
// against the run's search limit. A streamed answer is passed on as it arrives.
pub fn gemini<'py>(ask: &mut Ask<'py>, model: &Any<'py>, streamed: bool) -> Flow<()> {
    let py = ask.py;
    let module = py.import(GEMINI)?;
    let provider = module.getattr("PAYER")?;
    ask.admit(&provider)?;
    let key = gemini_key(ask, &provider)?;
    ask.set("billing", "api")?;
    let name = crate::data::string(model)?;
    ask.set("model", say![crate::data::string(&provider)?, "/", name])?;
    let mut body = Body::new(ask.read()?);
    if crate::data::is(&ask.grant().getattr("client")?, "gemini") {
        // Its own model's requests (Gemini CLI on a Gemini API key): its step's steering notes put in, as on every
        // other route.
        ask.steer("gemini_generate", &mut body)?;
    }
    let got = module.getattr("read")?.call1((model, body.bytes()?));
    let req = readable(py, got, GEMINI, "GeminiError", UNREAD, "")?;
    let price = module.getattr("price_of")?.call1((model,))?;
    if price.is_none() {
        return no_price("Gemini", &name, "");
    }
    let bounds = module.getattr("bounds")?.call1((&price, &req))?;
    let (input, rate_in, rate_out, each, mut searches) =
        bounds.extract::<(Any<'_>, Any<'_>, Any<'_>, Any<'_>, Any<'_>)>()?;
    if searches.is_truthy()? {
        let counter = call(py, SEARCHES, "counter_of", (&ask.state,))?;
        let left = counter.getattr("left")?;
        if !left.is_none() && left.lt(&searches)? {
            searches = left;
        }
        if searches.le(0)? || !counter.call_method1("take", (&searches,))?.is_truthy()? {
            return refuse(400, "this run's web searches are used up; not sent");
        }
        let held = dict!(py, {
            "taken" => &searches, "protocol" => module.getattr("PROTOCOL")?, "sent" => false, "price" => &each,
        });
        ask.searches = Some(held.into_any());
    }
    ask.take_one()?;
    let mut requested = req.getattr("max_output")?;
    if !requested.is_truthy()? {
        let known = get(&module.getattr("extras")?.call0()?, "default_max_output")?;
        requested = int(&known, 65536)?;
    }
    let input_usd = input.mul(&rate_in)?.add(searches.mul(&each)?)?;
    let worst = input_usd.add(requested.mul(&rate_out)?)?;
    let hold = Hold {
        worst: worst.clone(),
        input_usd,
        output_rate: rate_out,
        requested,
        minimum: py.import("harness.record.prices")?.getattr("MIN_OUTPUT")?,
        counts: false,
        reserved_only: true,
        places: 6,
    };
    let what = |limit: Option<&Any<'py>>| {
        let limit = limit.map_or_else(
            || Ok(0i64.into_pyobject(py)?.into_any()),
            |l| PyResult::Ok(l.clone()),
        )?;
        ask.set("forwarded_output", &limit)?;
        Ok(dict!(py, {
            "kind" => "gemini", "input_tokens_bound" => input, "forwarded_output" => limit,
            "searches_reserved" => searches,
        }))
    };
    let held = ask.hold(hold, what, || ask.uncount())?;
    let body = module
        .getattr("with_output_limit")?
        .call1((&req, &held.limit))?;
    let body: Raw<'py> = body.cast_into().map_err(PyErr::from)?;
    // Its worst case, where its answer says nothing.
    let most = if held.reserved.is_truthy()? {
        held.reserved.clone()
    } else {
        worst
    };
    let sending = gemini_sending(py)?;
    sending.set_item("stream", streamed)?;
    let path = without_key(py, &ask.path, true)?;
    if let Some(searches) = &ask.searches {
        searches.set_item("sent", true)?;
    }
    let got = ask.forward(Some(&path), &provider, &key, &body, &sending);
    if let (Some(searches), Err(e)) = (&ask.searches, &got)
        && matches!(lost(py, e)?, Lost::NotSent { .. })
    {
        searches.set_item("sent", false)?;
    }
    let (status, out, _headers) = ask.sent(&held, &most, got)?;
    ask.set("status", &status)?;
    let (mut doc, out) = match out.cast_into::<PyBytes>() {
        Ok(out) => (document(&out)?, Some(out)),
        Err(e) => (gemini_stream(ask, &status, &e.into_inner())?, None),
    };
    let usage = module.getattr("usage_of")?.call1((&doc,))?;
    let mut spent = if usage.is_truthy()? {
        let (answered, thought) = (
            number(&usage, "candidatesTokenCount")?,
            number(&usage, "thoughtsTokenCount")?,
        );
        let (prompt, cached) = (
            number(&usage, "promptTokenCount")?,
            number(&usage, "cachedContentTokenCount")?,
        );
        ask.set(
            "usage",
            counted(py, prompt, cached, answered.add(thought)?)?,
        )?;
        module.getattr("cost")?.call1((price, model, usage))?
    } else if unprocessed(status.extract()?) {
        dollars(py, 0.0)?
    } else {
        most
    };
    if let Some(searches) = &ask.searches {
        if let Some(said) = as_dict(&doc)
            && model.is_truthy()?
            && !get(&said, "modelVersion")?.is_truthy()?
        {
            let said = said.copy()?;
            said.set_item("modelVersion", model)?;
            doc = said.into_any();
        }
        let said = if doc.is_none() {
            PyBytes::new(py, b"")
        } else {
            written(&doc)?
        };
        call(
            py,
            SEARCHES,
            "settle_hosted",
            (&ask.state, searches, ask.call(), said),
        )?;
        spent = spent.add(ask.call().getattr("searches")?.mul(each)?)?;
    }
    ask.charge(&held, &status, &spent)?;
    if let Some(out) = out {
        ask.answer(&status, json_kind(py), &out)?;
    }
    Ok(())
}

// Passes a streamed answer of Gemini's on as it arrives. Returns: What it said as a whole.
fn gemini_stream<'py>(ask: &Ask<'py>, status: &Any<'py>, stream: &Any<'py>) -> PyResult<Any<'py>> {
    let py = ask.py;
    let read = call(py, GEMINI, "StreamRead", ())?;
    let pass = || {
        let kinds = ["text/event-stream", "no-cache"].map(|k| PyString::new(py, k).into_any());
        let [kind, fresh] = kinds;
        head(
            &ask.handler,
            status,
            &[("Content-Type", kind), ("Cache-Control", fresh)],
        )?;
        let client = ask.handler.getattr("wfile")?;
        loop {
            let data = stream.call_method1("read1", (65536,))?;
            if !data.is_truthy()? {
                return Ok(());
            }
            read.call_method1("feed", (&data,))?;
            let write = || {
                client.call_method1("write", (&data,))?;
                client.call_method0("flush")
            };
            match write() {
                Err(e) if !e.is_instance_of::<pyo3::exceptions::PyOSError>(py) => return Err(e),
                _ => {}
            }
        }
    };
    let passed = pass();
    crate::data::quiet(py, stream.call_method0("close"))?;
    passed?;
    read.call_method0("answer")
}

// A request on Google's Interactions or Voices API: making one (a POST to the collection) is paid for, charged from the
// usage its answer reports; reading, listing, cancelling or deleting one runs no model and is passed on as it is.
pub fn gemini_resource<'py>(ask: &mut Ask<'py>, made: &Any<'py>) -> Flow<()> {
    let py = ask.py;
    let module = py.import(GEMINI)?;
    let (kind, id, cancel) = made.extract::<(Any<'py>, Any<'py>, Any<'py>)>()?;
    let method = ask.handler.getattr("command")?;
    let makes = crate::data::is(&method, "POST") && !id.is_truthy()? && !cancel.is_truthy()?;
    let provider = module.getattr("PAYER")?;
    ask.start(&provider)?;
    ask.check_grant()?;
    if makes {
        ask.check_cap()?;
    }
    let key = gemini_key(ask, &provider)?;
    ask.set("billing", "api")?;
    let raw = ask.read()?;
    let mut paid = None;
    if makes {
        paid = Some(hold_made(ask, &provider, &kind, &raw)?);
    }
    let path = without_key(py, &ask.path, true)?;
    let sending = gemini_sending(py)?;
    sending.set_item("method", &method)?;
    let (status, out, _headers) = match ask.forward(Some(&path), &provider, &key, &raw, &sending) {
        Ok(got) => got,
        Err(e) => {
            let how = lost(py, &e)?;
            if let Some(paid) = &paid {
                // (What may have been sent is charged at its worst.)
                let spent = matches!(how, Lost::Unanswered).then_some(&paid.worst);
                call(
                    py,
                    DAY,
                    "settle",
                    (
                        &paid.day,
                        spent.map_or_else(|| dollars(py, 0.0), |w| Ok(w.clone()))?,
                    ),
                )?;
                ask.uncount()?;
                ask.tell_ledger(&dollars(py, 0.0)?)?;
            }
            return refuse(502, say!["not sent: ", words_of(py, &e)?]);
        }
    };
    ask.set("status", &status)?;
    let out = match out.cast_into::<PyBytes>() {
        Ok(out) => out,
        Err(e) => e
            .into_inner()
            .call_method0("read")?
            .cast_into()
            .map_err(PyErr::from)?,
    };
    if let Some(paid) = &paid {
        let used = module.getattr("made_usage")?.call1((document(&out)?,))?;
        let spent = if used.is_truthy()? {
            let (input, output) = (used.get_item(0)?, used.get_item(1)?);
            ask.set("usage", tokens(&input, &output)?)?;
            input.mul(&paid.rate_in)?.add(output.mul(&paid.rate_out)?)?
        } else if unprocessed(status.extract()?) || !paid.reserved.is_truthy()? {
            dollars(py, 0.0)?
        } else {
            paid.reserved.clone()
        };
        ask.set("calculated_usd", rounded(&spent, 6)?)?;
        ask.charge_ledger(&spent)?;
        call(py, DAY, "settle", (&paid.day, spent))?;
    }
    ask.record()?;
    Ok(ask.answer(&status, json_kind(py), &out)?)
}

// What a new interaction or voice is held at.
struct MadeHold<'py> {
    rate_in: Any<'py>,
    rate_out: Any<'py>,
    worst: Any<'py>,
    reserved: Any<'py>,
    day: Any<'py>,
}

fn hold_made<'py>(
    ask: &Ask<'py>,
    provider: &Any<'py>,
    kind: &Any<'py>,
    raw: &Raw<'py>,
) -> Flow<MadeHold<'py>> {
    let py = ask.py;
    let module = py.import(GEMINI)?;
    let read = || {
        let error = |why: &str| crate::py::error_of(GEMINI, "GeminiError", why);
        let doc = Body::new(raw.clone()).loaded()?;
        let doc = as_dict(&doc).ok_or_else(|| error("not a JSON object"))?;
        if is_bool(&get(&doc, "stream")?, true) {
            return Err(error("a streamed interaction is not offered yet"));
        }
        module.getattr("made_bounds")?.call1((kind, doc))
    };
    let bounds = match read() {
        Ok(bounds) => bounds,
        Err(e)
            if e.get_type(py)
                .is_subclass(&module.getattr("GeminiUnbounded")?)? =>
        {
            return refuse(403, words_of(py, &e)?);
        }
        Err(e) if unreadable(&e, py) && !e.is_instance_of::<pyo3::exceptions::PyTypeError>(py) => {
            return refuse(400, say![UNREAD, words_of(py, &e)?]);
        }
        Err(e) => return Err(e.into()),
    };
    let (model, chars, most) = bounds.extract::<(Any<'py>, Any<'py>, Any<'py>)>()?;
    let name = crate::data::string(&model)?;
    ask.set("model", say![crate::data::string(provider)?, "/", name])?;
    let price = module.getattr("price_of")?.call1((model,))?;
    if price.is_none() {
        return no_price("Gemini", &name, "");
    }
    let rates = price.call_method1("rates_for", (&chars,))?;
    let rate_in = rates.getattr("input")?.div(1e6)?;
    let rate_out = rates.getattr("output")?.div(1e6)?;
    let input_usd = chars.add(1000)?.mul(&rate_in)?;
    let worst = input_usd.add(most.mul(&rate_out)?)?;
    ask.take_one()?;
    let got = call(py, DAY, "hold", (&worst,))?;
    let (day, mut why) = got.extract::<(Any<'py>, Text)>()?;
    let mut reserved = none(py);
    let ledger = ask.ledger()?;
    if let Some(ledger) = ledger.as_ref().filter(|_| why.is_empty()) {
        let hold = Hold {
            input_usd,
            output_rate: rate_out.clone(),
            requested: most,
            ..Hold::at(worst.clone())?
        };
        (_, reserved, why, _) = ask.reserve(ledger, &hold)?;
    }
    ask.set("reserved_usd", rounded(&reserved, 6)?)?;
    if !why.is_empty() {
        call(py, DAY, "settle", (day, 0.0))?;
        ask.uncount()?;
        if let Some(ledger) = ledger {
            ledger.call_method1("refuse", (ask.grant().getattr("call_id")?, &why))?;
        }
        return refuse(400, why);
    }
    Ok(MadeHold {
        rate_in,
        rate_out,
        worst,
        reserved,
        day,
    })
}
