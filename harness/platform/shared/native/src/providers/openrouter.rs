// harness/platform/shared/native/src/providers/openrouter.rs
// Purpose: What an OpenRouter request may cost at Haskap's pinned prices, how many web searches it may make, and the
//   request as it is sent: held to the model it names and to those prices.
// Used by: harness/providers/openrouter.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::SystemTime;

use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList};
use serde_json::{Map, Value};

use crate::data::{Any, Dict, as_dict, below, dict, int, is, items, string, text};
use crate::py::{Text, get, object, str_of, string as str_value};

const MTOK: f64 = 1_000_000.0;
// Model suffixes that keep the model and change only how OpenRouter routes or searches (":online" adds its web
// plugin); the model's own prices apply.
const SUFFIXES: [&str; 4] = [":online", ":nitro", ":floor", ":exacto"];
const DEFAULT_RESULTS: i64 = 5;
// Content parts whose charges this connection does not price, so their cost cannot be bounded.
const UNPRICED_PARTS: [&str; 5] = ["input_audio", "audio", "file", "input_file", "video_url"];
// OpenRouter's own server tools a request may name: its web search (counted and charged per search) and its clock
// (free).
const SEARCH_TOOL: &str = "openrouter:web_search";
const SERVER_TOOLS: [&str; 2] = [SEARCH_TOOL, "openrouter:datetime"];
const USED_UP: &str = "this run's web searches are used up; not sent";

// What one web search costs at most on one of OpenRouter's search engines (its web search pages, read 2026-11-20):
// the most per search, each result beyond the included ones, how many are included.
fn engine(name: &str) -> Option<(f64, f64, i64)> {
    Some(match name {
        "exa" => (0.015, 0.001, 10),
        "parallel" => (0.005, 0.001, 10),
        "perplexity" => (0.005, 0.0, 0),
        "firecrawl" => (0.005, 0.0125, 0),
        _ => return None,
    })
}

// ---- the pinned price list

type Row = Map<String, Value>;

#[derive(Default)]
struct List {
    pinned: Value,
    models: HashMap<String, Value>,
}

impl List {
    // Returns: The list in ``file``; an empty one when it cannot be read.
    fn read(file: &str) -> List {
        let doc = std::fs::read(file)
            .ok()
            .and_then(|raw| serde_json::from_slice(&raw).ok());
        let Some(Value::Object(mut doc)) = doc else {
            return List::default();
        };
        let models = match doc.remove("models") {
            Some(Value::Object(models)) => models.into_iter().collect(),
            _ => HashMap::new(),
        };
        let pinned = doc.remove("pinned").unwrap_or_default();
        List { pinned, models }
    }

    // Returns: The list in ``file``, read again when the file changes.
    fn of(file: &str) -> Arc<List> {
        type Last = Option<(String, SystemTime, Arc<List>)>;
        static LAST: Mutex<Last> = Mutex::new(None);
        let Ok(changed) = std::fs::metadata(file).and_then(|m| m.modified()) else {
            return Arc::default();
        };
        let mut last = LAST.lock().unwrap_or_else(PoisonError::into_inner);
        match &*last {
            Some((path, when, list)) if path == file && *when == changed => list.clone(),
            _ => {
                let list = Arc::new(List::read(file));
                *last = Some((file.into(), changed, list.clone()));
                list
            }
        }
    }

    // Returns: ``model`` without a routing suffix when the list has it only so.
    fn base<'a>(&self, model: &'a str) -> &'a str {
        if self.models.contains_key(model) {
            return model;
        }
        SUFFIXES
            .iter()
            .find_map(|suffix| model.strip_suffix(suffix))
            .unwrap_or(model)
    }

    // Returns: The row of ``model`` (with or without "openrouter/" before it or a routing suffix after it), or None:
    //   not listed, or one of OpenRouter's routers (openrouter/*), which choose the model themselves.
    fn row(&self, model: &str) -> Option<&Row> {
        let model = match model.strip_prefix("openrouter/") {
            Some(inner) if inner.contains('/') => inner,
            _ => model,
        };
        if model.starts_with("openrouter/") {
            return None;
        }
        self.models.get(self.base(model))?.as_object()
    }

    fn searches_by_itself(&self, model: &str) -> bool {
        model.ends_with(":online") || self.base(model).starts_with("perplexity/sonar")
    }
}

// Returns: The number under ``key``, 0 for none or one below 0.
fn at(row: Option<&Row>, key: &str) -> f64 {
    row.and_then(|row| row.get(key))
        .filter(|value| value.is_number())
        .and_then(|value| value.to_string().parse().ok())
        .filter(|value| *value >= 0.0)
        .unwrap_or(0.0)
}

// Returns: Whether the list ``row`` has under ``key`` (["text"] where it has none) names ``one``.
fn offers(row: Option<&Row>, key: &str, one: &str) -> bool {
    match row.and_then(|row| row.get(key)).and_then(Value::as_array) {
        Some(list) if !list.is_empty() => list.iter().any(|x| x == one),
        _ => one == "text",
    }
}

fn output_rate(row: Option<&Row>) -> f64 {
    at(row, "completion").max(at(row, "internal_reasoning"))
}

// US dollars per million tokens: input, output, read from the cache, written to it for 5 minutes, for an hour
// (harness/record/prices.py, Rates).
type Rates = (f64, f64, f64, f64, f64);

fn rates(row: &Row) -> Rates {
    let row = Some(row);
    let or = |value: f64, other: f64| if value == 0.0 { other } else { value };
    let prompt = at(row, "prompt");
    let write = or(at(row, "input_cache_write"), prompt);
    let read = if row.is_some_and(|r| r.contains_key("input_cache_read")) {
        at(row, "input_cache_read")
    } else {
        prompt
    };
    (
        prompt * MTOK,
        output_rate(row) * MTOK,
        read * MTOK,
        write * MTOK,
        or(at(row, "input_cache_write_1h"), write) * MTOK,
    )
}

#[pyfunction]
fn base<'a>(file: &str, model: &'a str) -> &'a str {
    List::of(file).base(model)
}

#[pyfunction]
fn listed<'py>(py: Python<'py>, file: &str, model: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    match List::of(file).row(&name(model)?) {
        Some(row) => Ok(Some(object(py, &Value::Object(row.clone()))?)),
        None => Ok(None),
    }
}

// Returns: ``str(model or "")``.
fn name(model: &Any<'_>) -> PyResult<String> {
    if model.is_truthy()? {
        str_of(model)
    } else {
        Ok(String::new())
    }
}

// A model's price: its rates, those of a long prompt, the prompt's length they start above, where they are from.
type Priced = (Rates, Option<Rates>, i64, String);

#[pyfunction]
fn price_of(file: &str, model: &Any<'_>) -> PyResult<Option<Priced>> {
    let list = List::of(file);
    let Some(row) = list.row(&name(model)?) else {
        return Ok(None);
    };
    let day = match str_value(Some(&list.pinned))? {
        day if day.is_empty() || list.pinned.is_null() => "?".into(),
        day => day,
    };
    let source = format!("OpenRouter's published price list, pinned {day}");
    let starts = |o: &Row| o.get("min_prompt_tokens").and_then(Value::as_i64);
    let over: Vec<(&Row, i64)> = row
        .get("overrides")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .filter_map(|o| Some((o, starts(o)?)))
        .collect();
    let Some(from) = over.iter().map(|(_, from)| *from).min() else {
        return Ok(Some((rates(row), None, 0, source)));
    };
    let mut top = row.clone();
    for (o, _) in &over {
        for (key, value) in *o {
            // (The dearest of all the lengths': a long prompt is never priced below what it costs.)
            if key != "min_prompt_tokens"
                && value.is_number()
                && at(Some(o), key) >= at(Some(&top), key)
            {
                top.insert(key.clone(), value.clone());
            }
        }
    }
    let above = from.saturating_sub(1).max(0);
    Ok(Some((rates(row), Some(rates(&top)), above, source)))
}

// ---- a request's web searches

fn is_type(value: &Any<'_>, kind: &str) -> PyResult<bool> {
    match as_dict(value) {
        Some(held) => Ok(is(&get(&held, "type")?, kind)),
        None => Ok(false),
    }
}

fn is_web_plugin(plugin: &Any<'_>) -> PyResult<bool> {
    match as_dict(plugin) {
        Some(plugin) => Ok(is(&get(&plugin, "id")?, "web")),
        None => Ok(false),
    }
}

fn web_plugin<'py>(doc: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    for plugin in items(&get(doc, "plugins")?)? {
        if is_web_plugin(&plugin)? {
            return Ok(as_dict(&plugin));
        }
    }
    Ok(None)
}

fn has_search_tool(doc: &Dict<'_>) -> PyResult<bool> {
    for tool in items(&get(doc, "tools")?)? {
        if is_type(&tool, SEARCH_TOOL)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
fn searches_by_itself(file: &str, model: &Any<'_>) -> PyResult<bool> {
    Ok(List::of(file).searches_by_itself(&name(model)?))
}

#[pyfunction]
fn asks_search(file: &str, doc: &Any<'_>) -> PyResult<bool> {
    let Some(doc) = as_dict(doc) else {
        return Ok(false);
    };
    Ok(web_plugin(&doc)?.is_some()
        || has_search_tool(&doc)?
        || doc.contains("web_search_options")?
        || List::of(file).searches_by_itself(&name(&get(&doc, "model")?)?))
}

// Returns: ``value`` when it is a whole number above 0 (one too large for a request counts as the largest).
fn above_zero(value: &Any<'_>) -> PyResult<Option<i64>> {
    if !value.is_instance_of::<PyInt>() || !value.gt(0)? {
        return Ok(None);
    }
    Ok(Some(value.extract().unwrap_or(i64::MAX)))
}

// Returns: The most one search costs on model row ``row`` with these options of the search (none for the defaults).
fn per_search(row: Option<&Row>, options: Option<&Dict<'_>>) -> PyResult<f64> {
    let (mut asked, mut results) = (Text::default(), DEFAULT_RESULTS);
    if let Some(options) = options {
        asked = text(&get(options, "engine")?)?;
        results = above_zero(&get(options, "max_results")?)?.unwrap_or(results);
    }
    let native = at(row, "web_search");
    let priced = |(most, each, included): (f64, f64, i64)| {
        most + each * results.saturating_sub(included).max(0) as f64
    };
    if asked.is("native") {
        return Ok(native);
    }
    let asked = std::str::from_utf8(asked.as_ref()).unwrap_or_default();
    // ("auto": the model's own search where it has one, else Exa.)
    Ok(engine(asked).map_or_else(|| native.max(engine("exa").map_or(0.0, priced)), priced))
}

// What a request's searches are planned as: the request to send, its searches at most, the most one costs, and why
// it is refused ("" when it is not).
type Plan<'py> = (Any<'py>, i64, f64, &'static str);

// ``deep``: the models that decide how many searches they make, and the searches one of their requests is reserved at.
#[pyfunction]
fn plan_searches<'py>(
    file: &str,
    doc: &Dict<'py>,
    left: i64,
    run_left: Option<i64>,
    deep: (Vec<String>, i64),
) -> PyResult<Plan<'py>> {
    let py = doc.py();
    let refused = |why| Ok((doc.clone().into_any(), 0, 0.0, why));
    let model = name(&get(doc, "model")?)?;
    let list = List::of(file);
    let row = list.row(&model);
    let native = at(row, "web_search");
    // What a search costs on a model that searches by itself.
    let own = if native == 0.0 {
        engine("perplexity").map_or(0.0, |(most, ..)| most)
    } else {
        native
    };
    if deep.0.iter().any(|one| one == list.base(&model)) {
        // It decides how many searches it makes, with no documented bound and no parameter that sets one: reserved at
        // Haskap's stated ceiling, charged at what OpenRouter reports, every search it made recorded.
        let n = run_left.map_or(deep.1, |left| left.min(deep.1));
        if n <= 0 {
            return refused(USED_UP);
        }
        return Ok((doc.clone().into_any(), n, own, ""));
    }
    let plugin = web_plugin(doc)?;
    let options = doc.contains("web_search_options")?;
    let by_itself = list.searches_by_itself(&model);
    let online = model.ends_with(":online");
    let once = i64::from(plugin.is_some() || options || by_itself);
    let mut price: f64 = 0.0;
    if plugin.is_some() || online {
        price = per_search(row, plugin.as_ref())?;
    }
    if by_itself && !online {
        price = price.max(own);
    }
    if options {
        price = price.max(if native == 0.0 {
            per_search(row, None)?
        } else {
            native
        });
    }
    let (mut doc_out, mut uses) = (doc.clone(), 0);
    if has_search_tool(doc)? {
        let room = left.saturating_sub(once).max(0);
        if room == 0 {
            return refused(USED_UP);
        }
        let tools = PyList::empty(py);
        for tool in items(&get(doc, "tools")?)? {
            if !is_type(&tool, SEARCH_TOOL)? {
                tools.append(tool)?;
                continue;
            }
            let given = get(&tool, "parameters")?;
            let params: Dict<'_> = if given.is_truthy()? {
                py.get_type::<PyDict>().call1((given,))?.cast_into()?
            } else {
                PyDict::new(py)
            };
            let uses = above_zero(&get(&params, "max_uses")?)?;
            params.set_item("max_uses", uses.map_or(room, |uses| uses.min(room)))?;
            let mut priced = params.clone();
            if let Some(total) = above_zero(&get(&params, "max_total_results")?)? {
                let each = int(&get(&params, "max_results")?, 0)?;
                priced = params.copy()?;
                priced.set_item("max_results", total.max(above_zero(&each)?.unwrap_or(0)))?;
            }
            price = price.max(per_search(row, Some(&priced))?);
            let made = tool.cast::<PyDict>()?.copy()?;
            made.set_item("parameters", params)?;
            tools.append(made)?;
        }
        doc_out = doc.copy()?;
        doc_out.set_item("tools", tools)?;
        uses = room;
    }
    if once > left {
        return refused(USED_UP);
    }
    Ok((doc_out.into_any(), once.saturating_add(uses), price, ""))
}

// ---- what else a request may cost

// Beyond its tokens (extra_usd), what a token of its output may cost, whether its output is reserved whole, and the
// model's largest output (harness/providers/openrouter.py, Charges).
type Charges = (f64, f64, bool, i64);

fn charged(row: Option<&Row>, doc: &Dict<'_>, images: f64) -> PyResult<Charges> {
    let asked = get(doc, "modalities")?;
    let asks = |one: &str| Ok::<_, PyErr>(asked.is_truthy()? && asked.contains(one)?);
    let offers = |one: &str| offers(row, "output_modalities", one);
    let pictures = asks("image")? || (offers("image") && !offers("text"));
    let mut out = output_rate(row);
    if pictures {
        out = out.max(at(row, "image_output")).max(at(row, "image_token"));
    }
    if asks("audio")? {
        out = out.max(at(row, "audio_output"));
    }
    let top = row
        .and_then(|row| row.get("max_completion")?.as_i64())
        .map_or(0, |top| top.max(0));
    let extra = at(row, "request") + images * at(row, "image");
    Ok((extra, out, pictures, top))
}

#[pyfunction]
fn charges(file: &str, doc: &Dict<'_>, images: u32) -> PyResult<Charges> {
    let list = List::of(file);
    let row = list.row(&name(&get(doc, "model")?)?);
    charged(row, doc, images.into())
}

// ---- the request as it is sent

fn refuse<T>(why: impl Into<String>) -> PyResult<T> {
    Err(PyValueError::new_err(why.into()))
}

// Errors: ValueError for a part of a conversation whose cost is not known.
fn only_priced_parts(value: &Any<'_>, depth: usize) -> PyResult<()> {
    let depth = below(depth)?;
    if let Ok(list) = value.cast::<PyList>() {
        for item in list {
            only_priced_parts(&item, depth)?;
        }
    } else if let Some(held) = as_dict(value) {
        let kind = get(&held, "type")?;
        if UNPRICED_PARTS.iter().any(|part| is(&kind, part)) {
            return refuse(
                "OpenRouter audio, file and video charges are not modelled by this allowance",
            );
        }
        for (_, item) in held {
            only_priced_parts(&item, depth)?;
        }
    }
    Ok(())
}

// Returns: Whether ``wanted`` (a request's modalities) is ["text"].
fn text_only(wanted: &Any<'_>) -> PyResult<bool> {
    let Ok(wanted) = wanted.cast::<PyList>() else {
        return Ok(false);
    };
    Ok(wanted.len() == 1 && is(&wanted.get_item(0)?, "text"))
}

// ``bound``: the most a token of the request and of its answer cost at the model's pinned price, None without one.
#[pyfunction]
fn bound_request<'py>(
    file: &str,
    doc: &Dict<'py>,
    bound: Option<(f64, f64)>,
    searches: bool,
) -> PyResult<Dict<'py>> {
    let py = doc.py();
    let model = name(&get(doc, "model")?)?;
    if model.starts_with("openrouter/") {
        return refuse(format!(
            "{model} is one of OpenRouter's routers, which choose the model themselves; name the model itself"
        ));
    }
    let Some((input, mut output)) = bound else {
        let model = if model.is_empty() {
            "this model"
        } else {
            &model
        };
        return refuse(format!(
            "no price is pinned for {model} on OpenRouter (Haskap's copy of OpenRouter's price list), so its cost \
             cannot be bounded; not sent"
        ));
    };
    for key in ["models", "route", "preset"] {
        if get(doc, key)?.is_truthy()? {
            return refuse(format!(
                "OpenRouter {key} lets OpenRouter choose another model, which this run's allowance does not cover; \
                 name one model"
            ));
        }
    }
    if get(doc, "transforms")?.is_truthy()? {
        return refuse("OpenRouter transforms would change the conversation sent; not sent");
    }
    let mut others = Vec::new();
    for plugin in items(&get(doc, "plugins")?)? {
        if !is_web_plugin(&plugin)? {
            others.push(match as_dict(&plugin) {
                Some(held) => str_of(&get(&held, "id")?)?,
                None => str_of(&plugin)?,
            });
        }
    }
    if !others.is_empty() {
        return refuse(format!(
            "the OpenRouter plugins {} are not priced by this run's allowance; not sent",
            others.join(", ")
        ));
    }
    if !searches && asks_search(file, doc)? {
        return refuse(
            "this request makes OpenRouter search the web, which this entry may not do (its searches would not be \
             counted or recorded); not sent",
        );
    }
    let list = List::of(file);
    let row = list.row(&model);
    let wanted = get(doc, "modalities")?;
    let plain = wanted.is_none() || text_only(&wanted)?;
    if !plain {
        let offered = |one: Any<'_>| {
            one.extract::<String>()
                .is_ok_and(|one| offers(row, "output_modalities", &one))
        };
        let all = wanted
            .cast::<PyList>()
            .is_ok_and(|w| !w.is_empty() && w.iter().all(offered));
        if !all {
            let wanted = str_of(wanted.repr()?.as_any())?;
            return refuse(format!(
                "OpenRouter does not list {wanted} output for {model}; not sent"
            ));
        }
    }
    for tool in items(&get(doc, "tools")?)? {
        let kind = match as_dict(&tool) {
            Some(tool) => get(&tool, "type")?,
            None => py.None().into_bound(py),
        };
        if !is(&kind, "function") && !SERVER_TOOLS.iter().any(|known| is(&kind, known)) {
            let kind = str_of(kind.repr()?.as_any())?;
            return refuse(format!(
                "the tool {kind} is not covered by this allowance (function tools and OpenRouter's web search and \
                 clock are)"
            ));
        }
    }
    match only_priced_parts(&get(doc, "messages")?, 0) {
        Err(e) if e.is_instance_of::<PyRecursionError>(py) => {
            return refuse("the conversation is nested too deeply to be read; not sent");
        }
        checked => checked?,
    }
    let (_, rate, whole, _) = charged(row, doc, 0.0)?;
    if !plain || whole {
        // Pictures or speech out: OpenRouter's ceiling on output covers their rate.
        output = output.max(rate);
    }
    let most = dict!(py, {
        "prompt" => input * MTOK,
        "completion" => output * MTOK,
        "request" => at(row, "request"),
        "image" => at(row, "image"),
    });
    let provider = dict!(py, {
        "require_parameters" => true,
        "allow_fallbacks" => true,
        "max_price" => most,
    });
    let out = doc.copy()?;
    out.set_item("provider", provider)?;
    // Preserve the complete history; no automatic middle-out transformation.
    out.set_item("transforms", PyList::empty(py))?;
    Ok(out)
}

// ---- what an answer reports

// Returns: ``value`` when it is a number (True and False are none).
fn number(value: &Any<'_>) -> PyResult<Option<f64>> {
    let is_number = value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>();
    if !is_number || value.is_instance_of::<PyBool>() {
        return Ok(None);
    }
    value.extract().map(Some)
}

#[pyfunction]
fn reported_cost(doc: &Any<'_>) -> PyResult<Option<f64>> {
    let Some(usage) = answer_usage(doc)? else {
        return Ok(None);
    };
    let Some(cost) = number(&get(&usage, "cost")?)?.filter(|cost| cost.is_nan() || *cost >= 0.0)
    else {
        return Ok(None);
    };
    let upstream = match as_dict(&get(&usage, "cost_details")?) {
        Some(details) => number(&get(&details, "upstream_inference_cost")?)?,
        None => None,
    };
    let billed = get(&usage, "is_byok")?.is_truthy()?;
    Ok(Some(match upstream {
        Some(upstream) if billed && upstream > 0.0 => cost + upstream,
        _ => cost,
    }))
}

fn answer_usage<'py>(doc: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    match as_dict(doc) {
        Some(doc) => Ok(as_dict(&get(&doc, "usage")?)),
        None => Ok(None),
    }
}

// Returns: (how many searches the answer reports, None when it does not say; the addresses it cites, each once).
#[pyfunction]
fn searches_of<'py>(doc: &Any<'py>) -> PyResult<(Option<Any<'py>>, Vec<Text>)> {
    let Some(held) = as_dict(doc) else {
        return Ok((None, Vec::new()));
    };
    let mut n = doc.py().None().into_bound(doc.py());
    if let Some(usage) = answer_usage(doc)? {
        if let Some(details) = as_dict(&get(&usage, "server_tool_use_details")?) {
            n = get(&details, "web_search_requests")?;
        }
        if n.is_none() {
            // Perplexity's own count, as its models report it.
            n = get(&usage, "num_search_queries")?;
        }
    }
    let mut urls: Vec<Text> = Vec::new();
    for choice in items(&get(&held, "choices")?)? {
        let Some(choice) = as_dict(&choice) else {
            continue;
        };
        let Some(message) = as_dict(&get(&choice, "message")?) else {
            continue;
        };
        for note in items(&get(&message, "annotations")?)? {
            if !is_type(&note, "url_citation")? {
                continue;
            }
            let url = match as_dict(&get(&note, "url_citation")?) {
                Some(citation) => get(&citation, "url")?,
                None => get(&note, "url")?,
            };
            if url.is_truthy()? {
                let url = string(&url)?;
                if !urls.contains(&url) {
                    urls.push(url);
                }
            }
        }
    }
    let counted = n.is_instance_of::<PyInt>() && !n.is_instance_of::<PyBool>();
    Ok((counted.then_some(n), urls))
}

// What harness/providers/openrouter.py calls.
#[pymodule(name = "openrouter")]
pub mod part {
    #[pymodule_export]
    use super::{
        asks_search, base, bound_request, charges, listed, plan_searches, price_of, reported_cost,
        searches_by_itself, searches_of,
    };
}
