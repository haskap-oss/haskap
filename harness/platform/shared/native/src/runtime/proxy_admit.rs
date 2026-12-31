// harness/platform/shared/native/src/runtime/proxy_admit.rs
// Purpose: What a model's request at Haskap's proxy is counted, limited and reserved at before it is sent: on a plan,
//   against its call's request bound; on a key, at its worst case within the run's spending limit and the day's cap on
//   keys, with the output limit that reservation covers written into it. Either is held to its model's context window,
//   and written to requests.jsonl first.
// Used by: runtime/proxy_request.rs, harness/runtime/proxy.py (_Handler._day_cap).

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use crate::data::{Any, Dict, call, dict, int, is, string};
use crate::py::{self, Text};
use crate::runtime::proxy::Body;
use crate::runtime::proxy_answer::grouped;
use crate::runtime::proxy_ask::{
    Ask, DAY, Hold, LIMIT, PROXY, dollars, flag, none, rounded, say, text_of, words_of,
};
use crate::runtime::proxy_request::{Model, OPENROUTER};

const PRICES: &str = "harness.record.prices";
const TOKENS: &str = "harness.subscription.token_enforcement";

// What a request was admitted as.
pub struct Admitted<'py> {
    // Why it may not be sent, "" when it may.
    pub refusal: Text,
    // Its input as it was measured.
    pub input: i64,
    // Its model's price (None: not known, or a plan's), and an OpenRouter request's charges beyond its tokens.
    pub price: Any<'py>,
    pub charges: Any<'py>,
}

// Checks a request's measured input against its model's context window, leaving room for the ``requested`` output, and
// the run's input token limit (harness.subscription.token_enforcement); an unknown window is not checked. Within the
// limit it is held for the request, one check and hold under the ledger's lock, until its tokens are noted or it ends, so
// requests sent at once cannot pass the limit together. A plan's use is not capped by Haskap (the owner's decision).
// Returns: Its input in tokens, and the refusal or "".
fn check_tokens<'py>(
    ask: &mut Ask<'py>,
    size: &Any<'py>,
    requested: &Any<'py>,
    plan: bool,
) -> PyResult<(i64, Text)> {
    let py = ask.py;
    let of = |name: &str| int(&size.getattr(name)?, 0)?.extract::<i64>();
    let each: i64 = py
        .import("harness.context.observe")?
        .getattr("CHARS_PER_TOKEN")?
        .extract()?;
    let (chars, pictures) = (of("text_chars")?, of("image_tokens")?);
    let input = chars.div_euclid(each) + i64::from(chars.rem_euclid(each) != 0) + pictures;
    let rules = py.import(TOKENS)?;
    let grant = ask.grant().clone();
    let mut model = ask.call().getattr("model")?;
    if !model.is_truthy()? {
        model = size.getattr("model")?;
    }
    let mut route = grant.getattr("adapter")?;
    if !route.is_truthy()? {
        route = ask.call().getattr("provider")?;
    }
    let limit = rules
        .getattr("context_limit")?
        .call1((route, &model, requested))?;
    let (code, detail) = if !limit.is_none() && limit.lt(input)? {
        let why = say![
            "a request of the ",
            text_of(&grant, "role")?,
            " call would carry about ",
            grouped(input),
            " input tokens, more than ",
            string(&model)?,
            " can take with room for its answer (",
            grouped(limit.extract()?),
            "); it was not sent, and nothing was cut"
        ];
        ("CONTEXT_CODE", why)
    } else if plan {
        return Ok((input, Text::default()));
    } else {
        let allowed = rules.getattr("run_input_limit")?.call0()?;
        let got = call(
            py,
            LIMIT,
            "hold_tokens",
            (ask.call().getattr("request_id")?, input, &allowed),
        )?;
        if got.is_none() {
            ask.holds_tokens = true;
            return Ok((input, Text::default()));
        }
        let of = |name: &str| int(&py::get(&got, name)?, 0);
        let named = dict!(py, {
            "before" => got.get_item("before")?, "unknown" => of("unknown")?, "held" => of("held")?,
        });
        let given = (got.get_item("input")?, allowed, input);
        let why = rules
            .getattr("run_input_words")?
            .call(given, Some(&named))?
            .extract()?;
        ("RUN_INPUT_CODE", why)
    };
    ask.note_failure(
        rules
            .getattr("failure")?
            .call1((rules.getattr(code)?, &detail))?,
    )?;
    Ok((input, detail))
}

// Returns: What a request's own searches, its provider's image tool and its other charges may add to its cost.
fn extras<'py>(
    searches: Option<&Any<'py>>,
    pictures: Option<&Any<'py>>,
    charges: &Any<'py>,
) -> PyResult<[f64; 4]> {
    let at = |held: Option<&Any<'py>>, key: &str| match held {
        Some(held) => {
            let value = py::get(held, key)?;
            if value.is_truthy()? {
                value.extract::<f64>()
            } else {
                Ok(0.0)
            }
        }
        None => Ok(0.0),
    };
    let more = if charges.is_none() {
        0.0
    } else {
        charges.getattr("extra_usd")?.extract()?
    };
    Ok([
        at(searches, "taken")? * at(searches, "price")?,
        at(searches, "content_usd")?,
        at(pictures, "taken")? * at(pictures, "price")?,
        more,
    ])
}

fn times<'py>(count: &Any<'py>, rate: &Any<'py>) -> PyResult<f64> {
    Ok(count.extract::<f64>()? * rate.extract::<f64>()?)
}

// Asks the day's cap on keys (harness.runtime.key_spend_cap) for a request at ``price`` (None: not known) at its worst
// case: its input bound at ``rate_in``, the ``requested`` output at ``rate_out``, and what else it may start.
// Returns: The refusal, or "" (also when no cap is set).
#[pyfunction]
#[pyo3(signature = (price, size, rates, requested, searches=None, pictures=None, charges=None))]
pub fn day_cap<'py>(
    price: &Any<'py>,
    size: &Any<'py>,
    rates: (Any<'py>, Any<'py>),
    requested: &Any<'py>,
    searches: Option<&Any<'py>>,
    pictures: Option<&Any<'py>>,
    charges: Option<&Any<'py>>,
) -> PyResult<Text> {
    let py = price.py();
    let refusal = py.import(DAY)?.getattr("refusal")?;
    if price.is_none() {
        return refusal.call1((price,))?.extract();
    }
    let mut worst =
        times(&size.getattr("bound_tokens")?, &rates.0)? + times(&int(requested, 0)?, &rates.1)?;
    for more in extras(searches, pictures, charges.unwrap_or(&none(py)))? {
        worst += more;
    }
    let own = searches
        .map(|s| py::get(s, "own_row")?.is_truthy())
        .transpose()?;
    refusal
        .call(
            (worst,),
            Some(&dict!(py, {"estimate" => own.unwrap_or(false)})),
        )?
        .extract()
}

impl<'py> Model<'py> {
    // Returns: What it asks for as its provider counts it (harness.record.prices.measure), and that.
    fn measured(&mut self, provider: &Any<'py>) -> PyResult<(Any<'py>, Any<'py>)> {
        let py = provider.py();
        let doc = self
            .body
            .read()?
            .unwrap_or_else(|| PyDict::new(py).into_any());
        let size = call(py, PRICES, "measure", (provider, &doc))?;
        Ok((doc, size))
    }

    // Writes it to requests.jsonl, before it is sent: its size as measured, then ``more``.
    fn note_sent(&self, ask: &Ask<'py>, size: &Any<'py>, more: &Dict<'py>) -> PyResult<()> {
        let py = ask.py;
        let (grant, record) = (ask.grant(), ask.call());
        let row = dict!(py, {
            "request_id" => record.getattr("request_id")?, "call_id" => grant.getattr("call_id")?,
            "grant_id" => grant.getattr("grant_id")?, "role" => grant.getattr("role")?,
            "provider" => &self.provider, "model" => record.getattr("model")?,
        });
        if let Some(billing) = more.get_item("billing")? {
            row.set_item("billing", billing)?;
        }
        let pictures = PyList::empty(py);
        for picture in size.getattr("images")?.try_iter()? {
            pictures.append(PyList::new(
                py,
                picture?.try_iter()?.collect::<PyResult<Vec<_>>>()?,
            )?)?;
        }
        row.update(dict!(py, {
            "input_tokens_est" => size.getattr("input_tokens")?, "input_tokens_bound" => size.getattr("bound_tokens")?,
            "images" => pictures, "image_tokens" => size.getattr("image_tokens")?,
            "max_output_tokens" => size.getattr("max_output")?,
        }).as_mapping())?;
        row.update(more.as_mapping())?;
        ask.state.call_method1("record_sent", (row,))?;
        Ok(())
    }

    // Admits a request a plan pays for: no dollars are reserved and its output limit is not changed, but its call's
    // request bound (HASKAP_PLAN_MAX_REQUESTS) and its model's window hold, and it is written down before it is sent.
    pub fn count(&mut self, ask: &mut Ask<'py>) -> PyResult<Admitted<'py>> {
        let py = ask.py;
        let (_, size) = self.measured(&self.adapter.getattr("id")?)?;
        let model = text_of(&size, "model")?;
        let named = if model.is_empty() {
            model
        } else {
            say![text_of(&self.adapter, "serves")?, "/", model]
        };
        ask.set("model", named)?;
        let limit = int(&size.getattr("max_output")?, 0)?;
        let mut refusal = past_bound(ask, &self.adapter)?;
        let mut input = 0;
        if refusal.is_empty() {
            (input, refusal) = check_tokens(ask, &size, &limit, true)?;
        }
        if refusal.is_empty() {
            let call_id = ask.grant().getattr("call_id")?;
            ask.state.call_method1("sent_on_plan", (call_id, true))?;
        }
        self.note_sent(ask, &size, &dict!(py, {
            "billing" => "subscription", "forwarded_output" => &limit, "bound_usd" => py.None(), "waited_s" => 0.0,
            "refused" => &refusal,
        }))?;
        ask.set("forwarded_output", limit)?;
        Ok(Admitted {
            refusal,
            input,
            price: none(py),
            charges: none(py),
        })
    }

    // Admits a request a key pays for: priced, held to the smallest output limit of its own (else its model's on this
    // connection), the person's bound and its call's allowance, checked against its model's window, the run's tokens and
    // the day's cap on keys, and reserved at its worst case with the ledger, which may lower its output limit further to
    // what the allowance covers. That limit is the one it is sent with, in the field its provider enforces.
    pub fn reserve(&mut self, ask: &mut Ask<'py>) -> PyResult<Admitted<'py>> {
        let py = ask.py;
        let prices = py.import(PRICES)?;
        let provider = self.provider.clone();
        let (mut doc, size) = self.measured(&provider)?;
        let grant = ask.grant().clone();
        let ledger = ask.ledger()?;
        let table = match &ledger {
            Some(ledger) => ledger.getattr_opt("prices")?.filter(|t| !t.is_none()),
            None => None,
        };
        let asked = text_of(&size, "model")?;
        let route = grant.getattr("adapter")?;
        let (mut price, mut full);
        if route.is_truthy()? {
            // Priced as that adapter's model, never by a bare name another provider's model could also have.
            let serves = say![text_of(&self.adapter, "serves")?, "/"];
            full = if asked.as_ref().starts_with(serves.as_ref()) {
                asked.clone()
            } else {
                say![serves, asked]
            };
            let pinned = || prices.getattr("price_of")?.call1((&full,));
            price = match &table {
                Some(table) => table.getattr("models")?.call_method1("get", (&full,))?,
                None => pinned()?,
            };
            if price.is_none() && is(&grant.getattr("purpose")?, "search") {
                // A paid search's own small model, which the run did not name: its pinned price.
                price = pinned()?;
            }
            if price.is_none() && is(&self.adapter.getattr("id")?, "local") {
                // The person's own server bills nobody: $0 a token, and still every request counted and held to the
                // run's limits.
                price = prices.getattr("OWN_SERVER")?;
            }
        } else if let Some(table) = &table {
            price = table.call_method1("price", (&asked, &provider))?;
            full = table
                .call_method1("full_name", (&asked, &provider))?
                .extract()?;
        } else {
            price = prices
                .getattr("price_of")?
                .call1((say![string(&provider)?, "/", asked],))?;
            full = Text::default();
        }
        ask.set("model", if full.is_empty() { &asked } else { &full })?;

        let bound = size.getattr("bound_tokens")?;
        let hour = size.getattr("one_hour_cache")?;
        let (mut unroutable, mut charges) = (Text::default(), none(py));
        if is(&provider, "openrouter") {
            // Any model on OpenRouter's pinned price list (an entry's own tools name their own), its per-request, picture
            // and search charges reserved with its tokens.
            let router = py.import(OPENROUTER)?;
            if price.is_none() {
                price = router.getattr("price_of")?.call1((&asked,))?;
                if !price.is_none() {
                    full = say![
                        "openrouter/",
                        string(&router.getattr("_base")?.call1((&asked,))?)?
                    ];
                    ask.set("model", &full)?;
                }
            }
            let named = dict!(py, {
                "input_tokens" => &bound, "one_hour" => &hour, "searches" => ask.searches.is_some(),
            });
            let mut bounded = || {
                doc = router
                    .getattr("bound_request")?
                    .call((&doc, &price), Some(&named))?;
                self.body = Body::of(doc.clone());
                router
                    .getattr("charges")?
                    .call1((&doc, size.getattr("images")?.len()?))
            };
            match bounded() {
                Ok(more) => charges = more,
                Err(e) if e.is_instance_of::<PyValueError>(py) => unroutable = words_of(py, &e)?,
                Err(e) => return Err(e),
            }
        }

        let named = if full.is_empty() { &asked } else { &full };
        let mut requested = size.getattr("max_output")?;
        if !requested.is_truthy()? {
            let route = if route.is_truthy()? {
                &route
            } else {
                &provider
            };
            requested = call(py, PROXY, "_model_output_limit", (route, named))?;
        }
        if !requested.is_truthy()? && !charges.is_none() {
            requested = charges.getattr("max_output")?;
        }
        if !requested.is_truthy()? {
            requested = prices.getattr("DEFAULT_OUTPUT_LIMIT")?;
        }
        let owner = prices.getattr("owner_output_bound")?.call0()?;
        if !owner.is_none() && owner.lt(&requested)? {
            requested = owner.clone();
        }
        let allowance = call(
            py,
            "harness.runtime.output_allowance",
            "of_grant",
            (grant.getattr("grant_id")?,),
        )?;
        if !allowance.is_none() {
            requested = allowance.call_method1("limit", (requested,))?;
        }
        let (mut rate_in, mut rate_out) = (dollars(py, 0.0)?, dollars(py, 0.0)?);
        if !price.is_none() {
            let rates = price.call_method(
                "bound_rates",
                (&bound,),
                Some(&dict!(py, {"one_hour" => &hour})),
            )?;
            (rate_in, rate_out) = rates.extract()?;
        }
        let mut minimum = prices.getattr("MIN_OUTPUT")?;
        if !charges.is_none() {
            // Pictures (or speech) out at their own rate, and a request that may make pictures reserved at its whole
            // output limit.
            let rate = charges.getattr("output_rate")?;
            if rate.gt(&rate_out)? {
                rate_out = rate;
            }
            if flag(&charges, "whole")? {
                minimum = requested.clone();
            }
        }

        let (input, too_long) = check_tokens(ask, &size, &requested, false)?;
        let unmodelled = size.getattr("unmodelled")?;
        let (searches, pictures) = (ask.searches.as_ref(), self.pictures.as_ref());
        let (mut limit, mut reserved, mut waited) =
            (requested.clone(), none(py), dollars(py, 0.0)?);
        let mut refusal;
        if !unroutable.is_empty() {
            refusal = unroutable;
        } else if !too_long.is_empty() {
            refusal = too_long.clone();
        } else if ledger.is_some() && price.is_none() {
            refusal = say![
                "no price is known for ",
                asked,
                " in this run's price table, so the request was not sent"
            ];
        } else if ledger.is_some() && unmodelled.is_truthy()? {
            let names: Text = PyString::new(py, ", ")
                .call_method1("join", (unmodelled,))?
                .extract()?;
            let end = ", which the run's price table does not model, so its cost cannot be bounded; not sent";
            refusal = say!["this request asks for ", names, end];
        } else {
            let rates = (rate_in.clone(), rate_out.clone());
            refusal = day_cap(
                &price,
                &size,
                rates,
                &requested,
                searches,
                pictures,
                Some(&charges),
            )?;
            if let Some(ledger) = ledger.as_ref().filter(|_| refusal.is_empty()) {
                let mut input_usd = times(&bound, &rate_in)?;
                for more in extras(searches, pictures, &charges)? {
                    input_usd += more;
                }
                let hold = Hold {
                    output_rate: rate_out,
                    requested,
                    minimum,
                    ..Hold::at(dollars(py, input_usd)?)?
                };
                (limit, reserved, refusal, waited) = ask.reserve(ledger, &hold)?;
            }
        }
        let forwarded = if refusal.is_empty() {
            limit.clone()
        } else {
            0i64.into_pyobject(py)?.into_any()
        };
        let bound_usd = rounded(&reserved, 6)?;
        self.note_sent(ask, &size, &dict!(py, {
            "forwarded_output" => &forwarded, "bound_usd" => &bound_usd, "waited_s" => rounded(&waited, 2)?,
            "refused" => &refusal, "output_bound" => owner,
        }))?;
        ask.set("reserved_usd", bound_usd)?;
        ask.set("forwarded_output", forwarded)?;
        if !refusal.is_empty() {
            if let Some(ledger) = ledger.filter(|_| too_long.is_empty()) {
                ledger.call_method1("refuse", (grant.getattr("call_id")?, &refusal))?;
            }
            return Ok(Admitted {
                refusal,
                input,
                price,
                charges,
            });
        }
        if doc.is_truthy()? {
            let own = self.adapter.getattr("output_limit_field")?;
            if own.is_truthy()? {
                // One that documents its own field for the limit (Z.ai: ``max_tokens``, not the ``max_completion_tokens``
                // the client library sends) has it in that alone, so it is the one the provider enforces.
                for name in ["max_tokens", "max_completion_tokens", "max_output_tokens"] {
                    doc.call_method1("pop", (name, py.None()))?;
                }
                doc.set_item(own, &limit)?;
                self.body = Body::of(doc);
            } else if limit.ne(size.getattr("max_output")?)? {
                call(
                    py,
                    "harness.providers.wire",
                    "set_output_limit",
                    (&provider, &doc, &limit),
                )?;
                self.body = Body::of(doc);
            }
        }
        Ok(Admitted {
            refusal,
            input,
            price,
            charges,
        })
    }
}

// Counts a request on its call's plan. Returns: Why it may not be sent: the call reached its bound, or "".
pub fn past_bound<'py>(ask: &Ask<'py>, adapter: &Any<'py>) -> PyResult<Text> {
    let counted = ask.state.call_method1(
        "count_subscription_request",
        (ask.grant().getattr("call_id")?,),
    )?;
    let (n, bound) = counted.extract::<(Any<'py>, Any<'py>)>()?;
    if bound.is_none() || !n.gt(&bound)? {
        return Ok(Text::default());
    }
    let bound = string(&bound)?;
    Ok(say![
        "this call reached its bound of ",
        bound,
        " requests on ",
        text_of(adapter, "name")?,
        "; not sent"
    ])
}
