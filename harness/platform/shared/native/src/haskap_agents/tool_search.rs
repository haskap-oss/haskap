// harness/platform/shared/native/src/haskap_agents/tool_search.rs
// Purpose: The two indexes Haskap's tool search ranks skills with: by their words (BM25) and by their meaning (a
//   vector each, made by the search model, in the index file).
// Used by: harness/haskap_agents/tool_search.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use base64::Engine;
use base64::prelude::BASE64_STANDARD;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::py::str_of;
use crate::runtime::text_words::{latin_folded, words_of};

// ---- by words

static STOP: LazyLock<HashSet<&str>> = LazyLock::new(|| {
    "a an the and or of to in on for with my me i we our you your it is are be can could would should please want \
     need help this that these those some any from by at as so do does did have has just like make get into about up \
     out how what when which who people ask"
        .split(' ')
        .collect()
});
const SUFFIXES: &[&str] = &[
    "ization", "ational", "fulness", "iveness", "ations", "ation", "ments", "ingly", "ness",
    "ment", "ings", "ing", "ies", "ied", "ers", "est", "ed", "er", "ly", "es", "s",
];

// Returns: ``word`` without a common English ending ("testing", "tests" and "tested" become "test"), when at least
//   three letters stay.
fn stem(word: Cow<'_, str>) -> Cow<'_, str> {
    let ending = SUFFIXES
        .iter()
        .find(|end| word.len() >= end.len() + 3 && word.ends_with(*end));
    let Some(ending) = ending else {
        return word;
    };
    let base = &word[..word.len() - ending.len()];
    if matches!(*ending, "ies" | "ied") {
        format!("{base}y").into()
    } else {
        base.to_owned().into()
    }
}

// Gives each word of ``text`` that is searched by, as it is compared, to ``each``.
fn tokens_of(text: &str, mut each: impl FnMut(Cow<'_, str>)) {
    words_of(text, |word| {
        if !STOP.contains(word) {
            let folded = latin_folded(word);
            each(if folded.is_ascii() {
                stem(folded)
            } else {
                word.into()
            });
        }
    });
}

#[pyfunction]
fn tokens(text: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    tokens_of(&str_of(text)?, |token| out.push(token.into_owned()));
    Ok(out)
}

const K1: f64 = 1.5;
const B: f64 = 0.75;
const EPSILON: f64 = 0.25;

// A word: how much it tells apart, and the documents it is in, each with how often.
#[derive(Default)]
struct Word {
    idf: f64,
    found: Vec<(u32, u32)>,
}

// BM25 (Okapi) over documents' tokens, with rank_bm25's floor for common words' idf.
#[pyclass(frozen)]
struct Keywords {
    words: HashMap<String, Word>,
    // Each document's length, in words, as BM25 weighs it.
    weight: Vec<f64>,
}

#[pymethods]
impl Keywords {
    #[new]
    fn new(py: Python<'_>, docs: Vec<Bound<'_, PyAny>>) -> PyResult<Self> {
        let docs: Vec<String> = docs.iter().map(str_of).collect::<PyResult<_>>()?;
        Ok(py.detach(|| Self::of(&docs)))
    }

    // Returns: Each document's score for the request ``text``.
    fn scores(&self, text: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
        Ok(self.scored(&str_of(text)?))
    }
}

impl Keywords {
    fn of(docs: &[String]) -> Self {
        let mut words: HashMap<String, Word> = HashMap::new();
        let mut sizes = Vec::with_capacity(docs.len());
        for (n, doc) in (0u32..).zip(docs) {
            let mut size = 0u32;
            tokens_of(doc, |token| {
                size += 1;
                if !words.contains_key(token.as_ref()) {
                    words.insert(token.as_ref().to_owned(), Word::default());
                }
                let Some(word) = words.get_mut(token.as_ref()) else {
                    return;
                };
                match word.found.last_mut() {
                    Some((doc, times)) if *doc == n => *times += 1,
                    _ => word.found.push((n, 1)),
                }
            });
            sizes.push(f64::from(size));
        }
        let all = docs.len() as f64;
        for word in words.values_mut() {
            word.found.shrink_to_fit();
            let found = word.found.len() as f64;
            word.idf = (all - found + 0.5).ln() - (found + 0.5).ln();
        }
        // (Added up in one order, so that a search answers the same each time.)
        let mut all_idf: Vec<f64> = words.values().map(|word| word.idf).collect();
        all_idf.sort_by(f64::total_cmp);
        let floor = EPSILON * all_idf.iter().sum::<f64>() / all_idf.len().max(1) as f64;
        for word in words.values_mut().filter(|word| word.idf < 0.0) {
            word.idf = floor;
        }
        let average = sizes.iter().sum::<f64>() / all.max(1.0);
        let average = if average == 0.0 { 1.0 } else { average };
        let weight = sizes.iter().map(|n| K1 * (1.0 - B + B * n / average));
        Keywords {
            weight: weight.collect(),
            words,
        }
    }

    fn scored(&self, text: &str) -> Vec<f64> {
        let mut out = vec![0.0; self.weight.len()];
        tokens_of(text, |token| {
            if let Some(word) = self.words.get(token.as_ref()) {
                for (doc, times) in &word.found {
                    let (doc, times) = (*doc as usize, f64::from(*times));
                    out[doc] += word.idf * times * (K1 + 1.0) / (times + self.weight[doc]);
                }
            }
        });
        out
    }

    // Returns: Each document's score for ``text``; with ``request``, the whole request it is a need of, weighed by how
    //   well the document fits that: up to (1 + ``weight``) times its score for the one that fits it best.
    fn in_context(&self, text: &str, request: &str, weight: f64) -> Vec<f64> {
        let scores = self.scored(text);
        if request.is_empty() {
            return scores;
        }
        let context = self.scored(request);
        let top = context.iter().copied().fold(0.0, f64::max);
        if top <= 0.0 {
            return scores;
        }
        let weighed = |(score, fit): (&f64, &f64)| score * (1.0 + weight * fit.max(0.0) / top);
        scores.iter().zip(&context).map(weighed).collect()
    }
}

// Returns: The positions in ``of``, those of the highest score first (of equal ones, the earlier first).
fn ranked(of: impl Iterator<Item = usize>, scores: &[f64]) -> Vec<usize> {
    let mut order: Vec<usize> = of.collect();
    order.sort_by(|a, b| {
        scores[*b]
            .partial_cmp(&scores[*a])
            .unwrap_or(Ordering::Equal)
    });
    order
}

// Returns: The ``k`` documents that fit ``text`` best by their words, each with its score.
#[pyfunction]
fn by_words(
    words: &Keywords,
    text: &Bound<'_, PyAny>,
    request: &Bound<'_, PyAny>,
    weight: f64,
    k: usize,
) -> PyResult<Vec<(usize, f64)>> {
    let scores = words.in_context(&str_of(text)?, &str_of(request)?, weight);
    let order = ranked((0..scores.len()).filter(|i| scores[*i] > 0.0), &scores);
    Ok(order.into_iter().take(k).map(|i| (i, scores[i])).collect())
}

// ---- by meaning

const FORMAT: i64 = 1;

// One skill in the index: its entry's pinned commit, the digest of the text its vector was made from, the vector.
#[derive(Clone)]
struct Row {
    pinned: String,
    digest: String,
    vector: Arc<[f32]>,
}

#[derive(Serialize, Deserialize)]
struct StoredRow {
    #[serde(default)]
    pinned: Value,
    #[serde(default)]
    digest: Value,
    vector: String,
}

#[derive(Serialize, Deserialize)]
struct Stored {
    format: Value,
    #[serde(default)]
    model: Value,
    #[serde(default)]
    dim: Value,
    // (Each read on its own: one that is not as written is left out.)
    #[serde(default)]
    rows: Option<BTreeMap<String, Value>>,
}

#[pyclass(frozen)]
struct Meanings {
    #[pyo3(get)]
    model: String,
    rows: HashMap<String, Row>,
}

fn unpacked(bytes: &[u8]) -> Option<Arc<[f32]>> {
    let (parts, rest) = bytes.as_chunks::<4>();
    rest.is_empty()
        .then(|| parts.iter().map(|b| f32::from_le_bytes(*b)).collect())
}

impl Meanings {
    fn read(raw: &[u8]) -> Option<Meanings> {
        let stored: Stored = serde_json::from_slice(raw).ok()?;
        if stored.format.as_i64() != Some(FORMAT) {
            return None;
        }
        let row = |value: Value| {
            let row: StoredRow = serde_json::from_value(value).ok()?;
            Some(Row {
                pinned: row.pinned.as_str().unwrap_or_default().into(),
                digest: row.digest.as_str().unwrap_or_default().into(),
                vector: unpacked(&BASE64_STANDARD.decode(row.vector).ok()?)?,
            })
        };
        let rows = stored.rows.unwrap_or_default().into_iter();
        Some(Meanings {
            model: stored.model.as_str().unwrap_or_default().into(),
            rows: rows
                .filter_map(|(id, value)| Some((id, row(value)?)))
                .collect(),
        })
    }
}

// Returns: The index in ``file``, None when it is missing, unreadable or of another format. (Kept, and read again when
//   the file changes.)
#[pyfunction]
fn load(py: Python<'_>, file: PathBuf) -> PyResult<Option<Py<Meanings>>> {
    type Last = Option<(PathBuf, u64, SystemTime, Py<Meanings>)>;
    static LAST: Mutex<Last> = Mutex::new(None);
    let held = || LAST.lock().unwrap_or_else(PoisonError::into_inner);
    let Ok(about) = fs::metadata(&file) else {
        return Ok(None);
    };
    let (size, changed) = (about.len(), about.modified()?);
    if let Some((path, s, c, index)) = &*held()
        && (path, *s, *c) == (&file, size, changed)
    {
        return Ok(Some(index.clone_ref(py)));
    }
    let read = py.detach(|| Meanings::read(&fs::read(&file).ok()?));
    let Some(index) = read else {
        return Ok(None);
    };
    let index = Py::new(py, index)?;
    *held() = Some((file, size, changed, index.clone_ref(py)));
    Ok(Some(index))
}

#[pymethods]
impl Meanings {
    #[new]
    fn new(model: String) -> Self {
        let rows = HashMap::new();
        Meanings { model, rows }
    }

    fn __len__(&self) -> usize {
        self.rows.len()
    }

    // Returns: Which of ``skills`` (id, pinned, digest) have no row, or one made of another commit or text.
    fn out_of_date(&self, skills: Vec<(String, String, String)>) -> Vec<usize> {
        let is_old = |(id, pinned, digest): &(String, String, String)| match self.rows.get(id) {
            Some(row) => row.pinned != *pinned || row.digest != *digest,
            None => true,
        };
        let old = skills.iter().enumerate().filter(|(_, skill)| is_old(skill));
        old.map(|(n, _)| n).collect()
    }

    // Returns: The index with ``new`` (id, pinned, digest, the vector's 32-bit floats as this computer keeps them) put
    //   in and only the rows of ``ids`` kept, or None when that changes nothing.
    fn updated(
        &self,
        new: Vec<(String, String, String, Vec<u8>)>,
        ids: HashSet<String>,
    ) -> Option<Meanings> {
        if new.is_empty() && self.rows.keys().all(|id| ids.contains(id)) {
            return None;
        }
        let kept = self.rows.iter().filter(|(id, _)| ids.contains(*id));
        let mut rows: HashMap<String, Row> =
            kept.map(|(id, row)| (id.clone(), row.clone())).collect();
        for (id, pinned, digest, vector) in new {
            let vector = floats(&vector).into();
            rows.insert(
                id,
                Row {
                    pinned,
                    digest,
                    vector,
                },
            );
        }
        let model = self.model.clone();
        Some(Meanings { model, rows })
    }

    // Returns: The index file's bytes.
    fn stored<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let made = py.detach(|| {
            let row = |row: &Row| {
                let bytes: Vec<u8> = row.vector.iter().flat_map(|x| x.to_le_bytes()).collect();
                StoredRow {
                    pinned: row.pinned.as_str().into(),
                    digest: row.digest.as_str().into(),
                    vector: BASE64_STANDARD.encode(bytes),
                }
            };
            #[derive(Serialize)]
            struct Out<'a> {
                format: i64,
                model: &'a str,
                dim: Option<usize>,
                rows: BTreeMap<&'a str, StoredRow>,
            }
            serde_json::to_vec(&Out {
                format: FORMAT,
                model: &self.model,
                dim: self.rows.values().next().map(|row| row.vector.len()),
                rows: self
                    .rows
                    .iter()
                    .map(|(id, r)| (id.as_str(), row(r)))
                    .collect(),
            })
        });
        let made = made.map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new(py, &made))
    }
}

// Returns: ``bytes``, 32-bit floats as this computer keeps them.
fn floats(bytes: &[u8]) -> Vec<f32> {
    let parts = bytes.as_chunks::<4>().0.iter();
    parts.map(|b| f32::from_ne_bytes(*b)).collect()
}

// Returns: The dot product of two vectors (32-bit floats).
#[pyfunction]
fn likeness(a: &[u8], b: &[u8]) -> f64 {
    dot(&floats(a), &floats(b))
}

fn dot(a: &[f32], b: &[f32]) -> f64 {
    a.iter()
        .zip(b)
        .map(|(x, y)| f64::from(*x) * f64::from(*y))
        .sum()
}

// How the two rankings and a request weigh (harness/haskap_agents/tool_search.py says how each was chosen): the
// semantic ranking to the keyword one, the fusion's K, the request's similarity, its words,
// and how many skills are wanted.
type Weights = (f64, f64, f64, f64, usize);

// Returns: The ``k`` skills of ``ids`` that fit ``text`` best, each with its cosine similarity: by the rank of that
//   similarity (with ``request``, the whole request it is a need of, and the request's) fused with the rank by words.
// Inputs: ``vectors``, those of the text and of the request (32-bit floats).
#[pyfunction]
fn by_meaning(
    py: Python<'_>,
    index: &Meanings,
    words: &Keywords,
    ids: Vec<String>,
    asked: (Bound<'_, PyAny>, Bound<'_, PyAny>),
    vectors: Vec<Vec<u8>>,
    weights: Weights,
) -> PyResult<Vec<(usize, f64)>> {
    let (text, request) = (str_of(&asked.0)?, str_of(&asked.1)?);
    let (semantic, rrf, similar, context, k) = weights;
    Ok(py.detach(|| {
        let vectors: Vec<Vec<f32>> = vectors.iter().map(|v| floats(v)).collect();
        let rows: Vec<Option<&Row>> = ids.iter().map(|id| index.rows.get(id)).collect();
        let fit = |n: usize| -> Vec<f64> {
            let to = vectors.get(n).map_or(&[][..], Vec::as_slice);
            rows.iter()
                .map(|row| row.map_or(0.0, |row| dot(to, &row.vector)))
                .collect()
        };
        let cos = fit(0);
        let mut sim = cos.clone();
        if !request.is_empty() {
            for (sim, whole) in sim.iter_mut().zip(fit(1)) {
                *sim += similar * whole;
            }
        }
        let known = || (0..rows.len()).filter(|i| rows[*i].is_some());
        let mut fused = vec![0.0; rows.len()];
        for (rank, i) in ranked(known(), &sim).into_iter().enumerate() {
            fused[i] += semantic / (rrf + rank as f64);
        }
        let by_words = words.in_context(&text, &request, context);
        let matched = (0..rows.len()).filter(|i| by_words[*i] > 0.0);
        for (rank, i) in ranked(matched, &by_words).into_iter().enumerate() {
            if rows[i].is_some() {
                fused[i] += 1.0 / (rrf + rank as f64);
            }
        }
        let best = ranked(known(), &fused).into_iter().take(k);
        best.map(|i| (i, cos[i])).collect()
    }))
}

// What harness/haskap_agents/tool_search.py calls.
#[pymodule(name = "tool_search")]
pub mod part {
    #[pymodule_export]
    use super::{Keywords, Meanings, by_meaning, by_words, likeness, load, tokens};
}
