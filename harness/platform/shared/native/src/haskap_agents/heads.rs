// harness/platform/shared/native/src/haskap_agents/heads.rs
// Purpose: What the lists of conversations need of each conversation's record, and no more: a record holds every
//   message, and the lists are asked for again and again. Each is read once and then only when its file
//   changed; its messages are passed over, not built.
// Used by: harness/haskap_agents/conversation.py (heads, listing), ui/conversation_list.rs.

use std::cmp::Ordering;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};
use std::{fs, io};

use pyo3::exceptions::PyException;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyFloat, PyList, PyRange, PyString};
use serde::de::{DeserializeSeed, Deserializer, Error, IgnoredAny, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};

use crate::chars;
use crate::data::{Any, Dict, as_dict, dict, items_at, some, text_at};
use crate::py::{self, Text};
use crate::record::tail::{Id, number};

// The most characters of a request that are its title until it has one.
const TITLE: usize = 80;

// What is read of a value: all of it, some keys of an object, or a part of each item of a list.
enum Part {
    Whole,
    Keys(&'static [(&'static str, Part)]),
    Each(&'static Part),
}

use Part::{Each, Keys, Whole};

// A conversation's head (harness/haskap_agents/conversation.py says what each is for).
const HEAD: Part = Keys(&[
    ("id", Whole),
    ("kind", Whole),
    ("state", Whole),
    ("connection", Whole),
    ("created", Whole),
    ("updated", Whole),
    ("request", Whole),
    ("started_on_call", Whole),
    ("stop", Whole),
    ("pending", Keys(&[])),
    ("task", Keys(&[("title", Whole)])),
    ("workflow", Keys(&[("name", Whole)])),
    ("project", Keys(&[("path", Whole)])),
    ("runs", Each(&Keys(&[("run_id", Whole), ("at", Whole)]))),
    ("guests", Each(&Keys(&[("id", Whole)]))),
    ("messages", Each(&Keys(&[("guest", Whole)]))),
]);

impl<'de> DeserializeSeed<'de> for &'static Part {
    type Value = Value;

    fn deserialize<D: Deserializer<'de>>(self, from: D) -> Result<Value, D::Error> {
        match self {
            Whole => serde::Deserialize::deserialize(from),
            _ => from.deserialize_any(self),
        }
    }
}

impl<'de> Visitor<'de> for &'static Part {
    type Value = Value;

    fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("JSON")
    }

    fn visit_unit<E: Error>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }

    fn visit_bool<E: Error>(self, v: bool) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_str<E: Error>(self, v: &str) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut all: A) -> Result<Value, A::Error> {
        let part = if let Each(part) = self { part } else { &Whole };
        let mut out = Vec::new();
        while let Some(one) = all.next_element_seed(part)? {
            out.push(one);
        }
        Ok(out.into())
    }

    fn visit_map<A: MapAccess<'de>>(self, mut all: A) -> Result<Value, A::Error> {
        let keys = if let Keys(keys) = self { keys } else { &[][..] };
        let mut is_empty = true;
        let mut out = Map::new();
        while let Some(key) = all.next_key::<String>()? {
            // (How serde_json gives a number; head() has seen that no object has this name.)
            if key == "$serde_json::private::Number" {
                let number: String = all.next_value()?;
                return serde_json::from_str(&number).map_err(Error::custom);
            }
            is_empty = false;
            match keys.iter().find(|(k, _)| *k == key) {
                Some((_, part)) => {
                    let value = all.next_value_seed(part)?;
                    out.insert(key, value);
                }
                None => {
                    all.next_value::<IgnoredAny>()?;
                }
            }
        }
        // (An object where a list belongs: whether it has anything, for mend to take it out.)
        if let Each(_) = self {
            return Ok((!is_empty).into());
        }
        Ok(out.into())
    }
}

// Returns: The head of the record ``text`` is; None for one Python has to read (a NaN, half of an emoji, a very
//   deep one, or no JSON at all).
fn head(text: &str) -> Option<Value> {
    if py::long_number(text) || text.contains("$serde_json::private") {
        return None;
    }
    let mut from = serde_json::Deserializer::from_str(text);
    let head = (&HEAD).deserialize(&mut from).ok()?;
    from.end().is_ok().then_some(head)
}

// The latest time a page can show, in seconds (the most milliseconds a JavaScript Date takes).
const LAST: f64 = 8.64e12;

fn is_time(value: &Any<'_>) -> bool {
    value.extract::<f64>().is_ok_and(|at| at.abs() <= LAST)
}

fn is_text(value: &Any<'_>) -> bool {
    value.is_instance_of::<PyString>()
}

fn is_dict(value: &Any<'_>) -> bool {
    value.is_instance_of::<PyDict>()
}

fn is_list(value: &Any<'_>) -> bool {
    value.is_instance_of::<PyList>()
}

// Whether a value is of the type that Haskap writes there.
type Is = fn(&Any<'_>) -> bool;

// What a head has to be made of, where it has something.
const RIGHT: [(&str, Is); 12] = [
    ("kind", is_text),
    ("state", is_text),
    ("connection", is_text),
    ("request", is_text),
    ("created", is_time),
    ("updated", is_time),
    ("task", is_dict),
    ("workflow", is_dict),
    ("project", is_dict),
    ("runs", is_list),
    ("guests", is_list),
    ("messages", is_list),
];

// Takes out of ``head``, the head of the record in file ``path``, what is of another type than Haskap writes there (somebody
//   wrote over it, a disk failed), and says so in its "damaged": one such record never takes the lists of all away.
fn mend(head: &Dict<'_>, path: &Path) -> PyResult<()> {
    let wrong = |held: &Dict<'_>, key: &str, is_right: Is| -> PyResult<bool> {
        let is_wrong = some(held, key)?.is_some_and(|v| !is_right(&v));
        if is_wrong {
            held.del_item(key)?;
        }
        Ok(is_wrong)
    };
    let mut is_damaged = wrong(head, "id", is_text)?;
    if is_damaged {
        head.set_item(
            "id",
            crate::files::named(path.file_stem().unwrap_or_default()),
        )?;
    }
    for (key, is_right) in RIGHT {
        is_damaged |= wrong(head, key, is_right)?;
    }
    for (key, name) in [("task", "title"), ("workflow", "name"), ("project", "path")] {
        if let Some(held) = some(head, key)?.as_ref().and_then(as_dict) {
            is_damaged |= wrong(&held, name, is_text)?;
        }
    }
    for run in items_at(head, "runs")? {
        is_damaged |= match as_dict(&run) {
            Some(run) => wrong(&run, "at", is_time)?,
            None => true,
        };
    }
    if is_damaged {
        head.set_item("damaged", true)
    } else if head.contains("damaged")? {
        // (One Python read has all its record has.)
        head.del_item("damaged")
    } else {
        Ok(())
    }
}

type Stamp = (Id, u64, Option<std::time::SystemTime>);

// What was read of the records asked about: when each was written, and its head (None: no record).
type Heads = HashMap<PathBuf, (Stamp, Option<Py<PyDict>>)>;
static HEADS: Mutex<Option<Heads>> = Mutex::new(None);

fn lock(py: Python<'_>) -> MutexGuard<'static, Option<Heads>> {
    HEADS
        .lock_py_attached(py)
        .unwrap_or_else(|e| e.into_inner())
}

// What was found of one record.
enum Found {
    // Not there, or not text.
    Gone,
    Kept(Option<Py<PyDict>>),
    // (Its text, for one Python has to read.)
    Read(Stamp, Result<Value, String>),
}

fn stamp(path: &PathBuf) -> Option<Stamp> {
    let m = fs::metadata(path).ok()?;
    Some((number(&m), m.len(), m.modified().ok()))
}

// Returns: The head of the record of a conversation in each of ``paths``, None for one that cannot be read. Nobody
//   changes them: they are the ones kept.
pub fn heads<'py>(
    py: Python<'py>,
    paths: Vec<PathBuf>,
) -> PyResult<Vec<Option<Bound<'py, PyDict>>>> {
    let mut had: Heads = {
        let mut all = HEADS
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        let all = all.get_or_insert_default();
        let kept = paths.iter().filter_map(|p| Some((p.clone(), all.get(p)?)));
        kept.map(|(p, (s, h))| (p, (*s, h.as_ref().map(|h| h.clone_ref(py)))))
            .collect()
    };
    let found: Vec<(PathBuf, Found)> = py.detach(|| {
        let look = |path: PathBuf| {
            let found = match (stamp(&path), had.remove(&path)) {
                (None, _) => Found::Gone,
                (Some(now), Some((was, head))) if now == was => Found::Kept(head),
                (Some(now), _) => match crate::files::bytes(&path).map(String::from_utf8) {
                    Ok(Ok(text)) => Found::Read(now, head(&text).ok_or(text)),
                    _ => Found::Gone,
                },
            };
            (path, found)
        };
        paths.into_iter().map(look).collect()
    });
    let mut out = Vec::new();
    for (path, found) in found {
        let head = match found {
            Found::Gone => {
                if let Some(all) = lock(py).as_mut() {
                    all.remove(&path);
                }
                None
            }
            Found::Kept(head) => head,
            Found::Read(stamp, head) => {
                let head = match head {
                    Ok(head) => Some(py::object(py, &head)?),
                    Err(text) => match py::loads(PyString::new(py, &text).as_any()) {
                        // (None, or one too deep for Python: that one is left out, not all.)
                        Err(e) if e.is_instance_of::<PyException>(py) => None,
                        read => Some(read?),
                    },
                };
                let head = head.and_then(|h| h.cast_into::<PyDict>().ok());
                if let Some(head) = &head {
                    mend(head, &path)?;
                }
                let head = head.map(Bound::unbind);
                let mut all = HEADS
                    .lock_py_attached(py)
                    .unwrap_or_else(|e| e.into_inner());
                let kept = head.as_ref().map(|h| h.clone_ref(py));
                all.get_or_insert_default().insert(path, (stamp, kept));
                head
            }
        };
        out.push(head.map(|h| h.into_bound(py)));
    }
    Ok(out)
}

// Returns: The records of the conversations of ``kind`` in folder ``store``, as the folder has them; none where there is
//   no such folder, or it may not be read. (Crews keeps translations beside a record, under its name with
//   ".translations" before ".json".) Errors: OSError.
fn files(store: &Path, kind: &str) -> io::Result<Vec<PathBuf>> {
    if !store.is_dir() {
        return Ok(Vec::new());
    }
    let all = match fs::read_dir(store) {
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => return Ok(Vec::new()),
        all => all?,
    };
    let (start, mut out) = (format!("{kind}-"), Vec::new());
    for one in all {
        let name = one?.file_name();
        // (Windows: whatever their case.)
        let as_told = name.as_encoded_bytes();
        let told = if cfg!(windows) {
            as_told.to_ascii_lowercase()
        } else {
            as_told.to_vec()
        };
        let rest = told.strip_prefix(start.as_bytes());
        if rest.is_some_and(|r| r.ends_with(b".json")) && !as_told.ends_with(b".translations.json")
        {
            out.push(store.join(name));
        }
    }
    Ok(out)
}

fn files_of(py: Python<'_>, store: &Path, kind: &str) -> PyResult<Vec<PathBuf>> {
    let found = py.detach(|| files(store, kind));
    found.map_err(|e| crate::files::raised(py, &e, store))
}

// Returns: (file, head) of every conversation of ``kind`` in folder ``store`` whose record can be read.
pub fn of_kind<'py>(
    py: Python<'py>,
    store: &Path,
    kind: &str,
) -> PyResult<Vec<(PathBuf, Dict<'py>)>> {
    let files = files_of(py, store, kind)?;
    let all = files.iter().cloned().zip(heads(py, files.clone())?);
    Ok(all.filter_map(|(file, head)| Some((file, head?))).collect())
}

// Returns: ``(head.get(key) or {}).get(name)``, None where Python takes it for false.
pub fn within<'py>(head: &Dict<'py>, key: &str, name: &str) -> PyResult<Option<Any<'py>>> {
    match some(head, key)?.as_ref().and_then(as_dict) {
        Some(held) => some(&held, name),
        None => Ok(None),
    }
}

// Puts ``rows`` in the order of what they are ``updated``, the last first (sorted(key=-updated)).
fn newest_first<'py>(rows: Vec<(Option<Any<'py>>, Dict<'py>)>) -> PyResult<Vec<Dict<'py>>> {
    let is_plain = |v: &Any<'_>| v.cast_exact::<PyFloat>().is_ok_and(|f| !f.value().is_nan());
    if rows.iter().all(|(at, _)| at.as_ref().is_none_or(is_plain)) {
        let at = |v: &Option<Any<'_>>| v.as_ref().map_or(0.0, |v| v.extract().unwrap_or(0.0));
        let mut rows: Vec<(f64, Dict<'py>)> = rows.into_iter().map(|(v, r)| (at(&v), r)).collect();
        rows.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(Ordering::Equal));
        return Ok(rows.into_iter().map(|(_, row)| row).collect());
    }
    let Some((_, first)) = rows.first() else {
        return Ok(Vec::new());
    };
    let py = first.py();
    let keys = PyList::empty(py);
    for (at, _) in &rows {
        match at {
            Some(at) => keys.append(at.neg()?)?,
            None => keys.append(0)?,
        }
    }
    let by = dict!(py, {"key" => keys.getattr("__getitem__")?});
    let order = py.import("builtins")?.call_method(
        "sorted",
        (PyRange::new(py, 0, rows.len() as isize)?,),
        Some(&by),
    )?;
    let order: Vec<usize> = order.extract()?;
    Ok(order.into_iter().map(|i| rows[i].1.clone()).collect())
}

// What harness/haskap_agents/conversation.py calls.
#[pymodule(name = "heads")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn heads<'py>(py: Python<'py>, paths: Vec<PathBuf>) -> PyResult<Vec<Option<Dict<'py>>>> {
        super::heads(py, paths)
    }

    // Returns: The files of files_of.
    #[pyfunction]
    fn files(py: Python<'_>, store: PathBuf, kind: &str) -> PyResult<Vec<PathBuf>> {
        files_of(py, &store, kind)
    }

    #[pyfunction]
    fn of_kind<'py>(
        py: Python<'py>,
        store: PathBuf,
        kind: &str,
    ) -> PyResult<Vec<(PathBuf, Dict<'py>)>> {
        super::of_kind(py, &store, kind)
    }

    // Returns: The rows of the lists of conversations (harness/haskap_agents/conversation.py, listing). ``speaking`` says
    //   which of them someone speaks in, asked once the records were read: a turn holds its conversation before it writes
    //   there that it began.
    #[pyfunction]
    fn rows<'py>(
        py: Python<'py>,
        store: PathBuf,
        kind: &str,
        speaking: &Any<'py>,
    ) -> PyResult<Vec<Dict<'py>>> {
        let heads = super::of_kind(py, &store, kind)?;
        let speaking: Vec<Text> = speaking.call0()?.extract()?;
        let mut rows = Vec::with_capacity(heads.len());
        for (_, head) in heads {
            let id = text_at(&head, "id")?;
            let speaks = speaking.contains(&id);
            let title = match within(&head, "task", "title")? {
                Some(title) => Some(title),
                None => within(&head, "workflow", "name")?,
            };
            let title = match title {
                Some(title) => title,
                None => {
                    let asked = text_at(&head, "request")?;
                    let asked = match chars::cut(asked.as_ref(), TITLE) {
                        // (One a voice call started, until the person says something.)
                        b"" if some(&head, "started_on_call")?.is_some() => b"Voice call",
                        asked => asked,
                    };
                    Text::part(asked).into_pyobject(py)?.into_any()
                }
            };
            let of = |key: &str| head.get_item(key);
            let stop = of("stop")?
                .and_then(|s| as_dict(&s))
                .filter(|s| !s.is_empty());
            let is_cut =
                || Ok::<_, PyErr>(!speaks && of("pending")?.is_some_and(|p| as_dict(&p).is_some()));
            let stop = match stop {
                Some(stop) => text_at(&stop, "kind")?,
                // (Cut off by a restart: Conversation._cut_off.)
                None if is_cut()? => "failed".into(),
                None => Text::default(),
            };
            let runs = PyList::empty(py);
            for run in items_at(&head, "runs")? {
                if let Some(run) = as_dict(&run) {
                    let at = run.get_item("at")?;
                    runs.append(dict!(py, {"run_id" => text_at(&run, "run_id")?, "at" => at}))?;
                }
            }
            let row = dict!(py, {
                intern!(py, "id") => id,
                intern!(py, "kind") => of("kind")?,
                intern!(py, "title") => title,
                intern!(py, "state") => of("state")?,
                intern!(py, "connection") => of("connection")?,
                intern!(py, "created") => of("created")?,
                intern!(py, "updated") => of("updated")?,
                intern!(py, "speaking") => speaks,
                intern!(py, "stop") => stop,
                intern!(py, "runs") => runs,
            });
            if head.contains("damaged")? {
                row.set_item("damaged", true)?;
            }
            rows.push((some(&head, "updated")?, row));
        }
        newest_first(rows)
    }
}
