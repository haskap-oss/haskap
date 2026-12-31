// harness/platform/shared/native/src/record/prices.rs
// Purpose: What a model costs per million tokens, one request's cost from it, litellm's installed price table (held
//   here as its few numbers), and how large a request is before it is sent.
// Used by: harness/record/prices.py.

use std::borrow::Cow;
use std::collections::HashMap;

use pyo3::exceptions::PyRecursionError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};
use serde::de::{Deserialize, Deserializer, IgnoredAny, MapAccess, Visitor};
use serde_json::{Map, Value};

use crate::data::{Any, Dict, as_dict, dict, some, text, text_at};
use crate::py::{Text, loads, value_of};

const MTOK: f64 = 1_000_000.0;
// Where litellm's long-context tier begins, in input tokens.
const LITELLM_TIER: i64 = 272_000;
// How deep a request is followed: about as deep as Python code goes.
const DEEPEST: usize = 900;

// USD per million tokens, by category.
#[pyclass(frozen, eq, get_all, from_py_object, module = "harness.record.prices")]
#[derive(Clone, Copy, Debug, PartialEq)]
struct Rates {
    input: f64,
    output: f64,
    cache_read: f64,
    cache_write_5m: f64,
    cache_write_1h: f64,
}

impl Rates {
    // Returns: The rates of a table's entry: a cache category it leaves out is charged at the input rate, which never
    //   understates a read and understates a write only by its premium. None unless input and output are both above 0.
    fn of(input: Option<f64>, output: Option<f64>, cache: [Option<f64>; 3]) -> Option<Rates> {
        let input = input.filter(|n| *n != 0.0)?;
        let output = output.filter(|n| *n != 0.0)?;
        let [read, five, hour] = cache.map(|n| n.unwrap_or(input));
        Some(Rates {
            input,
            output,
            cache_read: read,
            cache_write_5m: five,
            cache_write_1h: hour,
        })
    }

    // Returns: The rates a table's entry ``d`` holds, or None: no dict, or its input or output rate missing.
    fn read(d: &Any<'_>) -> PyResult<Option<Rates>> {
        let Some(d) = as_dict(d) else {
            return Ok(None);
        };
        let at = |key: &str| -> PyResult<Option<f64>> {
            d.get_item(key)?.map_or(Ok(None), |v| rate(&v))
        };
        let (input, output) = (at("input")?, at("output")?);
        // (What a cache costs is not read where there is no price.)
        if Rates::of(input, output, [None; 3]).is_none() {
            return Ok(None);
        }
        let cache = [
            at("cache_read")?,
            at("cache_write_5m")?,
            at("cache_write_1h")?,
        ];
        Ok(Rates::of(input, output, cache))
    }

    fn dict<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        Ok(dict!(py, {
            "input" => self.input,
            "cache_write_5m" => self.cache_write_5m,
            "cache_write_1h" => self.cache_write_1h,
            "cache_read" => self.cache_read,
            "output" => self.output,
        }))
    }
}

// Returns: What ``d`` has for ``key`` when that is a dict, else an empty one.
fn inner<'py>(d: &Dict<'py>, key: &str) -> PyResult<Dict<'py>> {
    let got = d.get_item(key)?.and_then(|v| as_dict(&v));
    Ok(got.unwrap_or_else(|| PyDict::new(d.py())))
}

// Returns: ``v`` when it is a number of 0 or more (no true or false), else None. Errors: Python's own, for a whole
//   number no fraction holds.
fn rate(v: &Any<'_>) -> PyResult<Option<f64>> {
    let number = v.is_instance_of::<PyFloat>() || v.is_instance_of::<PyInt>();
    if !number || v.is_instance_of::<PyBool>() {
        return Ok(None);
    }
    if v.lt(0)? {
        return Ok(None);
    }
    Ok(Some(v.extract::<f64>()?).filter(|n| !n.is_nan()))
}

#[pymethods]
impl Rates {
    #[new]
    fn new(
        input: f64,
        output: f64,
        cache_read: f64,
        cache_write_5m: f64,
        cache_write_1h: f64,
    ) -> Self {
        Rates {
            input,
            output,
            cache_read,
            cache_write_5m,
            cache_write_1h,
        }
    }

    // Returns: The rates by category name.
    fn as_dict<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        self.dict(py)
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let all = (
            self.input,
            self.output,
            self.cache_read,
            self.cache_write_5m,
            self.cache_write_1h,
        );
        all.into_pyobject(py)?.hash()
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let shown = |n: f64| Ok::<_, PyErr>(PyFloat::new(py, n).repr()?.to_string());
        Ok(format!(
            "Rates(input={}, output={}, cache_read={}, cache_write_5m={}, cache_write_1h={})",
            shown(self.input)?,
            shown(self.output)?,
            shown(self.cache_read)?,
            shown(self.cache_write_5m)?,
            shown(self.cache_write_1h)?
        ))
    }
}

// One model's price: its rates, where they are from, and the tier that applies above ``above`` input tokens.
#[pyclass(frozen, eq, get_all, module = "harness.record.prices")]
#[derive(Clone, Debug, PartialEq)]
struct Price {
    rates: Rates,
    source: Text,
    long_context: Option<Rates>,
    above: i64,
}

impl Price {
    fn at(&self, tokens: &Any<'_>) -> PyResult<&Rates> {
        match &self.long_context {
            Some(long) if self.above != 0 && tokens.gt(self.above)? => Ok(long),
            _ => Ok(&self.rates),
        }
    }
}

#[pymethods]
impl Price {
    #[new]
    #[pyo3(signature = (rates, source, long_context=None, above=0))]
    fn new(rates: Rates, source: Text, long_context: Option<Rates>, above: i64) -> Self {
        Price {
            rates,
            source,
            long_context,
            above,
        }
    }

    // Returns: The long-context rates when ``prompt_tokens`` is above ``above`` and there are any, else the base rates.
    fn rates_for(&self, prompt_tokens: &Any<'_>) -> PyResult<Rates> {
        Ok(*self.at(prompt_tokens)?)
    }

    // Returns: One request's calculated cost in USD from its ``usage`` (prices.Usage), at the tier its input reaches.
    fn cost(&self, usage: &Any<'_>) -> PyResult<f64> {
        let r = self.at(&usage.getattr("prompt")?)?;
        let count = |name: &str| usage.getattr(name)?.extract::<f64>();
        Ok((count("uncached")? * r.input
            + count("cache_read")? * r.cache_read
            + count("cache_write")? * r.cache_write_5m
            + count("cache_write_1h")? * r.cache_write_1h
            + count("output")? * r.output)
            / MTOK)
    }

    // Returns: The cost in USD of a request of this size, every input token at the higher of the input and the
    //   5-minute cache-write rate.
    fn estimate(&self, input_tokens: &Any<'_>, output_tokens: f64) -> PyResult<f64> {
        let r = self.at(input_tokens)?;
        let most = r.input.max(r.cache_write_5m);
        Ok((input_tokens.extract::<f64>()? * most + output_tokens * r.output) / MTOK)
    }

    // Returns: (input, output) USD per token for a request's worst case: the highest input rate that can apply (the
    //   1-hour cache-write rate too with ``one_hour``) and the output rate, at the tier ``input_tokens`` reaches. The
    //   tier prices the whole request, so a request just under it costs less, never more.
    #[pyo3(signature = (input_tokens, *, one_hour=false))]
    fn bound_rates(&self, input_tokens: &Any<'_>, one_hour: bool) -> PyResult<(f64, f64)> {
        let r = self.at(input_tokens)?;
        let hour = if one_hour { r.cache_write_1h } else { 0.0 };
        let most = r.input.max(r.cache_write_5m).max(hour);
        Ok((most / MTOK, r.output / MTOK))
    }

    // Returns: The price as prices.json holds it (from_dict reads it back).
    fn as_dict<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let out = self.rates.dict(py)?;
        out.set_item("source", &self.source)?;
        if let Some(long) = &self.long_context {
            let tier = dict!(py, {"above" => self.above});
            tier.update(long.dict(py)?.as_mapping())?;
            out.set_item("long_context", tier)?;
        }
        Ok(out)
    }

    // Returns: The price ``d`` holds (its own source, else ``source``), or None when its input or output rate is missing
    //   or not above 0. A long-context tier without ``above`` is left out.
    #[classmethod]
    #[pyo3(signature = (d, source=None))]
    fn from_dict(
        _cls: &Bound<'_, PyType>,
        d: &Any<'_>,
        source: Option<Any<'_>>,
    ) -> PyResult<Option<Price>> {
        let Some(rates) = Rates::read(d)? else {
            return Ok(None);
        };
        let d = as_dict(d).unwrap_or_else(|| PyDict::new(d.py()));
        let long = inner(&d, "long_context")?;
        let above = match some(&long, "above")? {
            Some(n) => {
                // (One past what is counted here is a tier no request reaches, or one every request is in.)
                let n = n.py().get_type::<PyInt>().call1((n,))?;
                let past = if n.gt(0)? { i64::MAX } else { i64::MIN };
                n.extract().unwrap_or(past)
            }
            None => 0,
        };
        let source = some(&d, "source")?.or(source);
        Ok(Some(Price {
            rates,
            source: match source {
                Some(named) => crate::data::string(&named)?,
                None => Text::default(),
            },
            long_context: if above != 0 {
                Rates::read(&long)?
            } else {
                None
            },
            above,
        }))
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        (self.rates, &self.source, self.long_context, self.above)
            .into_pyobject(py)?
            .hash()
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<Text> {
        let source: Text = (&self.source).into_pyobject(py)?.repr()?.extract()?;
        let long = match &self.long_context {
            Some(long) => long.__repr__(py)?,
            None => "None".into(),
        };
        Ok(crate::py::joined(&[
            &"Price(rates=",
            &self.rates.__repr__(py)?,
            &", source=",
            &source,
            &", long_context=",
            &long,
            &", above=",
            &self.above.to_string(),
            &")",
        ]))
    }
}

// litellm's price table as installed: of each model it has a sound price for, that price.
#[pyclass(frozen)]
struct Bundled(HashMap<Box<str>, Option<Row>>);

// A model's rates in it, and those above LITELLM_TIER input tokens.
#[derive(Clone, Copy)]
struct Row {
    rates: Rates,
    long: Option<Rates>,
    // Whether the table names that tier, its rates sound or not.
    tier: bool,
}

// What litellm's table says a token costs, by its own names.
const COSTS: [&str; 8] = [
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
    "input_cost_per_token_above_272k_tokens",
    "output_cost_per_token_above_272k_tokens",
    "cache_read_input_token_cost_above_272k_tokens",
];

// Of one entry of that table: its COSTS, each a number or none. None for an entry with nothing in it, or that is no
//   object. (Only these are kept as the file is read: the rest of it is many times larger.)
struct Entry(Option<[Option<f64>; 8]>);

impl<'de> Deserialize<'de> for Entry {
    fn deserialize<D: Deserializer<'de>>(from: D) -> Result<Self, D::Error> {
        struct Read;
        impl<'de> Visitor<'de> for Read {
            type Value = Entry;

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("an entry of litellm's table")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Entry, A::Error> {
                let mut out = None;
                while let Some(key) = map.next_key::<Cow<'de, str>>()? {
                    let costs = out.get_or_insert([None; 8]);
                    match COSTS.iter().position(|name| *name == key) {
                        Some(at) => costs[at] = number(&map.next_value()?),
                        None => {
                            map.next_value::<IgnoredAny>()?;
                        }
                    }
                }
                Ok(Entry(out))
            }
        }
        from.deserialize_map(Read)
    }
}

impl Row {
    // Returns: The rates ``costs`` (COSTS, of a token) make for a million tokens, or None without an input and an
    //   output rate.
    fn of(costs: [Option<f64>; 8]) -> Option<Row> {
        let per = costs.map(|n| n.map(|n| n * MTOK).filter(|n| *n >= 0.0));
        let [
            input,
            output,
            read,
            five,
            hour,
            more_in,
            more_out,
            more_read,
        ] = per;
        Some(Row {
            rates: Rates::of(input, output, [read, five, hour])?,
            long: Rates::of(more_in, more_out, [more_read, None, None]),
            tier: costs[5].is_some() && costs[6].is_some(),
        })
    }
}

// Returns: The number ``v`` is, or None.
fn number(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        _ => None,
    }
}

#[pymethods]
impl Bundled {
    // Inputs: text is what litellm's file holds ("" for none). Errors: ValueError for text that is no JSON.
    #[new]
    fn new(text: &Any<'_>) -> PyResult<Self> {
        type Table<'a> = HashMap<Cow<'a, str>, Entry>;
        let sound = text.extract::<&str>().ok();
        let table = match sound.and_then(|t| serde_json::from_str::<Table<'_>>(t).ok()) {
            Some(table) => table,
            // (An entry that is no object, or text only Python reads.)
            None => {
                let Value::Object(doc) = value_of(&loads(text)?)? else {
                    return Ok(Bundled(HashMap::new()));
                };
                let costs = |e: &Map<String, Value>| COSTS.map(|c| e.get(c).and_then(number));
                let read = |e: Value| match e {
                    Value::Object(e) if !e.is_empty() => Entry(Some(costs(&e))),
                    _ => Entry(None),
                };
                doc.into_iter().map(|(k, e)| (k.into(), read(e))).collect()
            }
        };
        // (An entry with nothing in it is as none: the model's bare name is then asked for.)
        let held = table.into_iter();
        let held = held.filter_map(|(name, e)| Some((name.into(), Row::of(e.0?))));
        Ok(Bundled(held.collect()))
    }

    // Returns: The price of ``model`` by its full name, else without what stands before its first "/", labelled
    //   ``source``; None when it is not listed or has no input and output rate.
    fn price(&self, model: Text, source: Text) -> Option<Price> {
        let at = |name: &Text| self.0.get(name.plain()?);
        let row = (*at(&model).or_else(|| at(&model.id()))?)?;
        Some(Price {
            rates: row.rates,
            source,
            long_context: row.long,
            above: if row.tier { LITELLM_TIER } else { 0 },
        })
    }
}

// Returns: The tokens an image of ``w`` by ``h`` pixels is counted as. Anthropic: 28-pixel patches after scaling the
//   longest side to at most 2576 pixels, capped at 4,784. Others: 32-pixel patches times 1.2. One of unknown size (0 by
//   0) counts at the most one image can be billed as: 4,784 for Anthropic, 36,000 otherwise.
fn image_tokens(provider: &Text, w: i64, h: i64) -> i64 {
    let patches = |n: i64, side: f64| (n as f64 / side).ceil() as i64;
    let anthropic = provider.is("anthropic");
    if w == 0 || h == 0 {
        return if anthropic { 4784 } else { 36_000 };
    }
    if anthropic {
        let scale = (2576.0 / w.max(h).max(1) as f64).min(1.0);
        let small = |n: i64| ((n as f64 * scale) as i64).max(1);
        return (patches(small(w), 28.0) * patches(small(h), 28.0)).min(4784);
    }
    ((patches(w, 32.0) * patches(h, 32.0)) as f64 * 1.2).ceil() as i64
}

#[pyfunction]
fn image_tokens_of(provider: Text, w: i64, h: i64) -> i64 {
    image_tokens(&provider, w, h)
}

// Returns: (width, height) from the header of base64 PNG or JPEG ``data``, or None when it cannot be decoded or is
//   neither.
#[pyfunction]
fn image_size(data: &Bound<'_, PyString>) -> PyResult<Option<(i64, i64)>> {
    let py = data.py();
    let start = data.get_item(pyo3::types::PySlice::new(py, 0, 4096, 1))?;
    let padded = start.add("=".repeat((4 - start.len()? % 4) % 4))?;
    let read = py.import("binascii")?.call_method1("a2b_base64", (padded,));
    let head: Vec<u8> = match read {
        Ok(raw) => raw.extract()?,
        // (binascii.Error is a ValueError too.)
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    Ok(size_in(&head))
}

// Returns: The size PNG or JPEG header ``head`` gives, or None.
fn size_in(head: &[u8]) -> Option<(i64, i64)> {
    let whole = |at: usize, n: usize| {
        let bytes = head.get(at..at + n)?;
        Some(bytes.iter().fold(0, |sum, b| sum * 256 + i64::from(*b)))
    };
    if head.starts_with(b"\x89PNG\r\n\x1a\n") {
        return Some((whole(16, 4)?, whole(20, 4)?));
    }
    if !head.starts_with(b"\xff\xd8") {
        return None;
    }
    let mut at = 2;
    while at + 9 < head.len() {
        if head[at] != 0xFF {
            at += 1;
            continue;
        }
        let marker = head[at + 1];
        if (0xC0..=0xCF).contains(&marker) && ![0xC4, 0xC8, 0xCC].contains(&marker) {
            return Some((whole(at + 7, 2)?, whole(at + 5, 2)?));
        }
        at += 2 + whole(at + 2, 2)? as usize;
    }
    None
}

// How far into a request's JSON a one-hour cache is looked for, in characters.
const LOOKED_AT: usize = 2_000_000;

// What the walk of a request adds up.
struct Size<'a, 'py> {
    // Reads an image's size from its base64 text.
    image_size: &'a Any<'py>,
    images: Vec<(i64, i64)>,
    // The characters of its texts, without images and its model's name.
    chars: usize,
    // How long its JSON is so far: in UTF-8 with every image left out, and in plain ASCII with them.
    bytes: usize,
    ascii: usize,
    // Whether it asks for a one-hour cache.
    hour: bool,
}

impl<'py> Size<'_, 'py> {
    // Adds ``n`` plain characters of the JSON itself.
    fn json(&mut self, n: usize) {
        self.bytes += n;
        self.ascii += n;
    }

    // Adds an image by its base64 ``data``. (One whose size cannot be read is counted at the most one image can be:
    //   0 by 0 stands for that.)
    fn image(&mut self, data: Any<'py>) -> PyResult<()> {
        let size: Option<(i64, i64)> = self.image_size.call1((data,))?.extract()?;
        self.images.push(size.unwrap_or((0, 0)));
        Ok(())
    }

    // Adds ``v`` found under ``key``; ``named``: it is the name of the request's model.
    // Returns: False when only Python can write it (half of an emoji, a NaN, what is no JSON).
    fn add(&mut self, v: &Any<'py>, key: &str, named: bool, depth: usize) -> PyResult<bool> {
        let depth = below(depth)?;
        if let Ok(v) = v.cast_exact::<PyString>() {
            let Ok(text) = v.to_str() else {
                return Ok(false);
            };
            let written = Written::of(text);
            self.ascii += written.ascii + 2;
            self.bytes += 2;
            match image_in(text, key == "data" && written.chars > 256) {
                None => {
                    self.bytes += written.bytes;
                    self.chars += if named { 0 } else { written.chars };
                }
                Some(_) if named => {}
                Some(data) if data.len() == text.len() => self.image(v.as_any().clone())?,
                Some(data) => self.image(PyString::new(v.py(), data).into_any())?,
            }
            return Ok(true);
        }
        if let Ok(list) = v.cast_exact::<PyList>() {
            for (i, x) in list.iter().enumerate() {
                self.json(if i == 0 { 1 } else { 2 });
                if !self.add(&x, key, named, depth)? {
                    return Ok(false);
                }
            }
            self.json(if list.is_empty() { 2 } else { 1 });
            return Ok(true);
        }
        if let Ok(d) = v.cast_exact::<PyDict>() {
            return self.object(d, named, depth);
        }
        let n = if v.is_none() || v.cast_exact::<PyBool>().is_ok_and(|b| b.is_true()) {
            4
        } else if v.is_exact_instance_of::<PyBool>() {
            5
        } else if v.is_exact_instance_of::<PyInt>()
            || v.cast_exact::<PyFloat>()
                .is_ok_and(|f| f.value().is_finite())
        {
            v.repr()?.len()?
        } else {
            return Ok(false);
        };
        self.json(n);
        Ok(true)
    }

    // Adds object ``d``, the request itself at ``depth`` 0. Returns: As ``add``.
    fn object(&mut self, d: &Dict<'py>, named: bool, depth: usize) -> PyResult<bool> {
        for (i, (k, v)) in d.iter().enumerate() {
            let Some(name) = k
                .cast_exact::<PyString>()
                .ok()
                .and_then(|k| k.to_str().ok())
            else {
                return Ok(false);
            };
            let written = Written::of(name);
            // (The quotes, the colon and its space, and what stands before the name.)
            self.json(4 + if i == 0 { 1 } else { 2 });
            self.bytes += written.bytes;
            self.ascii += written.ascii;
            if !self.add(&v, name, named || (depth == 0 && name == "model"), depth)? {
                return Ok(false);
            }
            // (Where its JSON has '"ttl": "1h"'.)
            let ttl = name == "ttl" || name.ends_with("\"ttl");
            self.hour |= ttl && self.ascii <= LOOKED_AT && crate::data::is(&v, "1h");
        }
        self.json(if d.is_empty() { 2 } else { 1 });
        Ok(true)
    }

    // Adds the texts and images of ``v`` found under ``key``, whatever else is in it.
    // Returns: A copy of it with each image's data as "", for Python to write.
    fn odd(
        &mut self,
        v: &Any<'py>,
        key: Option<&Any<'py>>,
        named: bool,
        depth: usize,
    ) -> PyResult<Any<'py>> {
        let (py, below) = (v.py(), below(depth)?);
        if v.is_instance_of::<PyString>() {
            let (text, chars) = (v.extract::<Text>()?, v.len()?);
            let under = key.is_some_and(|k| crate::data::is(k, "data")) && chars > 256;
            // (Two characters stand for half of a pair here, and none of them is in what is looked for.)
            let shown = String::from_utf8_lossy(text.as_ref());
            if image_in(&shown, under).is_none() {
                self.chars += if named { 0 } else { chars };
                return Ok(v.clone());
            }
            if !named {
                let parts = v.call_method1("split", (",", 1))?;
                let url = shown.starts_with(URL) && image_in(&shown, false).is_some();
                self.image(if url { parts.get_item(1)? } else { v.clone() })?;
            }
            return Ok(PyString::new(py, "").into_any());
        }
        if let Ok(list) = v.cast::<PyList>() {
            let out = PyList::empty(py);
            for x in list.iter() {
                out.append(self.odd(&x, key, named, below)?)?;
            }
            return Ok(out.into_any());
        }
        if let Ok(d) = v.cast::<PyDict>() {
            let out = PyDict::new(py);
            for (k, x) in d.iter() {
                let named = named || (depth == 0 && crate::data::is(&k, "model"));
                out.set_item(&k, self.odd(&x, Some(&k), named, below)?)?;
            }
            return Ok(out.into_any());
        }
        Ok(v.clone())
    }
}

// Returns: One level below ``depth``. Errors: Python's RecursionError once that is too deep.
fn below(depth: usize) -> PyResult<usize> {
    if depth >= DEEPEST {
        let told = "maximum recursion depth exceeded";
        return Err(PyRecursionError::new_err(told));
    }
    Ok(depth + 1)
}

// How the address of an image that holds its data begins.
const URL: &str = "data:image/";

// Returns: The base64 text of the image ``text`` is, or None for none. ``under``: it is long and stands under "data".
fn image_in(text: &str, under: bool) -> Option<&str> {
    if text.starts_with(URL) && crate::py::cut(text, 64).contains(";base64,") {
        return text.split_once(',').map(|(_, data)| data);
    }
    under.then_some(text)
}

// How long a text is: in characters, and as JSON writes it between its quotes, in UTF-8 and in plain ASCII.
struct Written {
    chars: usize,
    bytes: usize,
    ascii: usize,
}

// By byte: what JSON adds to it in UTF-8 and in ASCII, and whether a character begins with it. (In ASCII a character of
//   two or three bytes is written with six, one of four bytes, two halves of a pair, with twelve.)
const ADDED: [(u8, u8, u8); 256] = {
    let mut all = [(0, 0, 1); 256];
    let mut b = 0;
    while b < 256 {
        all[b] = match b as u8 {
            b'"' | b'\\' | b'\n' | b'\r' | b'\t' | 0x08 | 0x0c => (1, 1, 1),
            0..0x20 => (5, 5, 1),
            0x7f => (0, 5, 1),
            0x80..0xc0 => (0, 0, 0),
            0xc0..0xe0 => (0, 4, 1),
            0xe0..0xf0 => (0, 3, 1),
            0xf0.. => (0, 8, 1),
            _ => (0, 0, 1),
        };
        b += 1;
    }
    all
};

impl Written {
    fn of(text: &str) -> Written {
        let mut out = Written {
            chars: 0,
            bytes: text.len(),
            ascii: text.len(),
        };
        for b in text.bytes() {
            let (more, ascii, begins) = ADDED[usize::from(b)];
            out.bytes += usize::from(more);
            out.ascii += usize::from(ascii);
            out.chars += usize::from(begins);
        }
        out
    }
}

// Measures request ``body`` before it is sent. Inputs: provider: whose rule counts its images; body: the request (what
//   is no dict counts as an empty one); image_size: reads an image's size from its base64 text; added: what is added to
//   the estimate and to the bound, and the characters of a token; unmodelled: what the table cannot price, by its name.
// Returns: RequestSize's fields.
#[pyfunction]
fn measure<'py>(
    provider: Text,
    body: &Any<'py>,
    image_size: &Any<'py>,
    added: (i64, i64, f64),
    unmodelled: &Bound<'py, PyDict>,
) -> PyResult<Dict<'py>> {
    let (py, (overhead, bound, per_token)) = (body.py(), added);
    let doc = as_dict(body).unwrap_or_else(|| PyDict::new(py));
    let start = || Size {
        image_size,
        images: Vec::new(),
        chars: 0,
        bytes: 0,
        ascii: 0,
        hour: false,
    };
    let mut size = start();
    if !(doc.is_exact_instance_of::<PyDict>() && size.object(&doc, false, 0)?) {
        size = start();
        let bare = size.odd(doc.as_any(), None, false, 0)?;
        let json = py.import("json")?;
        let utf8 = dict!(py, {"ensure_ascii" => false});
        let written = json.call_method("dumps", (bare,), Some(&utf8))?;
        size.bytes = written.call_method1("encode", ("utf-8",))?.len()?;
        let flat = json.call_method1("dumps", (&doc,))?.extract::<String>()?;
        size.hour = flat[..flat.len().min(LOOKED_AT)].contains("\"ttl\": \"1h\"");
    }
    let cfg = inner(&doc, "generationConfig")?;
    let mut limit = None;
    for key in ["max_tokens", "max_output_tokens", "max_completion_tokens"] {
        limit = limit.or(some(&doc, key)?);
    }
    let limit = match limit {
        Some(limit) => Some(limit),
        None => cfg.get_item("maxOutputTokens")?,
    };
    let number = |n: &Any<'_>| n.is_instance_of::<PyInt>() || n.is_instance_of::<PyFloat>();
    let limit = match limit.filter(number) {
        Some(n) => Some(py.get_type::<PyInt>().call1((n,))?),
        None => None,
    };
    let mut odd = Vec::new();
    for (name, bad) in unmodelled.iter() {
        let asked = doc.get_item(&name)?;
        let asked = asked.unwrap_or_else(|| py.None().into_bound(py));
        let low = text(&asked)?.lower(py)?;
        if bad.contains(low)? {
            odd.push(crate::py::joined(&[
                &crate::data::string(&name)?,
                &"=",
                &crate::data::string(&asked)?,
            ]));
        }
    }
    let images = size.images.iter();
    let images: i64 = images.map(|(w, h)| image_tokens(&provider, *w, *h)).sum();
    let bytes = i64::try_from(size.bytes)?;
    Ok(dict!(py, {
        "model" => text_at(&doc, "model")?,
        "input_tokens" => (size.chars as f64 / per_token).ceil() as i64 + images + overhead,
        "text_chars" => size.chars,
        "images" => PyTuple::new(py, &size.images)?,
        "image_tokens" => images,
        "max_output" => limit,
        "bound_tokens" => bytes + images + bound,
        "text_bytes" => bytes,
        "one_hour_cache" => size.hour,
        "unmodelled" => PyTuple::new(py, odd)?,
    }))
}

// What harness/record/prices.py calls.
#[pymodule(name = "prices")]
pub mod part {
    #[pymodule_export]
    use super::{Bundled, Price, Rates, image_size, image_tokens_of, measure};
}
