// harness/platform/shared/native/src/ui/words.rs
// Purpose: The server's own words in the person's language: the catalogues of translations, each held as
//   one piece of text with a table to look a sentence up in one step, and a sentence said from one
//   (its translation, the plural form its number takes, its {placeholders} filled). One answer to the page
//   says hundreds. And the sentences the other parts of the pages say (Sentences).
// Used by: harness/ui/words.py, ui/run_events.rs; runtime/language.rs says which language is in force.

use std::collections::HashMap;
use std::collections::hash_map::DefaultHasher;
use std::fs;
use std::hash::{Hash, Hasher};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Instant, SystemTime};

use pyo3::exceptions::{PyException, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};
use serde_json::{Map, Value};

use crate::py::{self, Text};
use crate::runtime::recent;

// The plural categories a translation may give forms for (CLDR's, for whole numbers), "other" always.
const CATEGORIES: [&str; 6] = ["zero", "one", "two", "few", "many", "other"];
// How deep a saying is said (one inside another).
const DEEPEST: usize = 4;

// A piece of a catalogue's text: where it starts and ends.
#[derive(Clone, Copy)]
struct Piece(u32, u32);

// What a sentence is translated to: a text, or a text for each plural category it gives (by its place in
// CATEGORIES).
enum Said {
    One(Piece),
    Forms(Box<[(u8, Piece)]>),
}

// A catalogue: {English: translation}.
pub struct Catalogue {
    text: Box<str>,
    rows: Box<[(Piece, Said)]>,
    // Where each English is in ``rows``, plus one (0: no row), by its hash; at least half are free.
    slots: Box<[u32]>,
}

fn hash(text: &str) -> usize {
    let mut h = DefaultHasher::new();
    text.hash(&mut h);
    h.finish() as usize
}

impl Catalogue {
    // Returns: The usable translations of ``doc``: a text, or a text's plural forms with "other" among them
    //   (only a text where not ``plurals``).
    fn of(doc: &Map<String, Value>, plurals: bool) -> Self {
        let mut text = String::new();
        let mut keep = |more: &str| {
            let start = text.len() as u32;
            text.push_str(more);
            Piece(start, text.len() as u32)
        };
        let mut rows = Vec::new();
        for (english, said) in doc {
            let said = match said {
                Value::String(s) if !s.is_empty() => Said::One(keep(s)),
                Value::Object(all)
                    if plurals && matches!(all.get("other"), Some(Value::String(_))) =>
                {
                    let forms: Option<Vec<_>> = all
                        .iter()
                        .map(|(category, form)| {
                            let n = CATEGORIES.iter().position(|c| c == category)?;
                            let form = form.as_str().filter(|f| !f.is_empty())?;
                            Some((n as u8, form))
                        })
                        .collect();
                    let Some(forms) = forms else { continue };
                    Said::Forms(forms.into_iter().map(|(n, f)| (n, keep(f))).collect())
                }
                _ => continue,
            };
            rows.push((keep(english), said));
        }
        let mut slots = vec![0u32; (rows.len() * 2).next_power_of_two()];
        for (n, (english, _)) in rows.iter().enumerate() {
            let last = slots.len() - 1;
            let mut at = hash(&text[english.0 as usize..english.1 as usize]) & last;
            while slots[at] != 0 {
                at = (at + 1) & last;
            }
            slots[at] = n as u32 + 1;
        }
        Catalogue {
            text: text.into(),
            rows: rows.into(),
            slots: slots.into(),
        }
    }

    fn piece(&self, at: Piece) -> &str {
        &self.text[at.0 as usize..at.1 as usize]
    }

    fn is_empty(&self) -> bool {
        self.rows.is_empty()
    }

    fn get(&self, english: &str) -> Option<&Said> {
        let last = self.slots.len() - 1;
        let mut at = hash(english) & last;
        loop {
            let (key, said) = self.rows.get((self.slots[at] as usize).checked_sub(1)?)?;
            if self.piece(*key) == english {
                return Some(said);
            }
            at = (at + 1) & last;
        }
    }

    // Returns: Translation ``said`` as one text: the form of ``category``, or "other"'s.
    fn form(&self, said: &Said, category: &str) -> &str {
        let forms = match said {
            Said::One(text) => return self.piece(*text),
            Said::Forms(forms) => forms,
        };
        let of = |c: &str| forms.iter().find(|f| CATEGORIES[f.0 as usize] == c);
        of(category)
            .or_else(|| of("other"))
            .map_or("", |f| self.piece(f.1))
    }

    // Returns: The whole catalogue as JSON data.
    fn doc(&self) -> Map<String, Value> {
        let value = |at: &Piece| Value::String(self.piece(*at).into());
        self.rows
            .iter()
            .map(|(english, said)| {
                let said = match said {
                    Said::One(text) => value(text),
                    Said::Forms(forms) => forms
                        .iter()
                        .map(|(n, f)| (CATEGORIES[*n as usize].to_string(), value(f)))
                        .collect(),
                };
                (self.piece(*english).into(), said)
            })
            .collect()
    }
}

// A catalogue's file as it was when it was read, when it was last looked at, and what was read from it.
struct Read {
    at: Instant,
    path: PathBuf,
    size: u64,
    changed: Option<SystemTime>,
    // (Whether it has any words, which is all that is kept of one only asked for that.)
    any: bool,
    words: Option<Arc<Catalogue>>,
    dict: Option<Py<PyDict>>,
}

// One kind of catalogues (a folder of <code>.json), by language, each read again when its file changes.
#[pyclass(frozen)]
pub struct Catalogues {
    plurals: bool,
    read: Mutex<HashMap<String, Read>>,
}

impl Catalogues {
    // Returns: What ``of`` finds in catalogue ``code`` of ``folder``, read first where it is not or where its
    //   file changed (kept whole unless only ``any``); None for English, and where there is no file.
    fn look<T>(
        &self,
        folder: &Bound<'_, PyAny>,
        code: &str,
        any: bool,
        of: impl FnOnce(&mut Read) -> T,
    ) -> PyResult<Option<T>> {
        let named = |c: char| c.is_ascii_alphanumeric() || c == '-';
        if code.is_empty() || code == "en" || !code.chars().all(named) {
            return Ok(None);
        }
        let path = folder.extract::<PathBuf>()?.join(format!("{code}.json"));
        // (Never held while Python runs, so it cannot wait on itself.)
        let lock = || self.read.lock().unwrap_or_else(|e| e.into_inner());
        let last = lock().get(code).map(|r| r.at);
        let sure = last.map_or(Ok(false), |at| recent(folder.py(), at))?;
        let now = if sure {
            None
        } else {
            let Ok(now) = fs::metadata(&path) else {
                return Ok(None);
            };
            Some((now.len(), now.modified().ok()))
        };
        if let Some(read) = lock().get_mut(code)
            && now.is_none_or(|now| now == (read.size, read.changed))
            && read.path == path
            && (any || read.words.is_some())
        {
            if now.is_some() {
                read.at = Instant::now();
            }
            return Ok(Some(of(read)));
        }
        let now = now.map_or_else(
            || fs::metadata(&path).map(|m| (m.len(), m.modified().ok())),
            Ok,
        );
        let Ok((size, changed)) = now else {
            return Ok(None);
        };
        let text = fs::read(&path).ok().and_then(|b| String::from_utf8(b).ok());
        // (One past 4 GB is no catalogue: a piece of it is found by two u32.)
        let text = text.filter(|t| u32::try_from(t.len()).is_ok());
        let doc = text.map_or(Ok(None), |t| py::row(&t))?;
        let words = Catalogue::of(&doc.unwrap_or_default(), self.plurals);
        let mut read = Read {
            at: Instant::now(),
            path,
            size,
            changed,
            any: !words.is_empty(),
            words: (!any).then(|| Arc::new(words)),
            dict: None,
        };
        let found = of(&mut read);
        lock().insert(code.into(), read);
        Ok(Some(found))
    }

    // Returns: Catalogue ``code`` of ``folder``, or None for one with no words.
    fn of(&self, folder: &Bound<'_, PyAny>, code: &str) -> PyResult<Option<Arc<Catalogue>>> {
        let found = self.look(folder, code, false, |read| read.words.clone())?;
        Ok(found.flatten().filter(|c| !c.is_empty()))
    }
}

#[pymethods]
impl Catalogues {
    #[new]
    fn new(plurals: bool) -> Self {
        Catalogues {
            plurals,
            read: Mutex::default(),
        }
    }

    // Returns: Catalogue ``code`` of ``folder`` as a dict, the same one until its file changes; {} for none.
    fn dict<'py>(
        &self,
        folder: &Bound<'py, PyAny>,
        code: Option<&str>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = folder.py();
        let code = code.unwrap_or_default();
        let found = self.look(folder, code, false, |read| {
            let made = read.dict.as_ref().map(|d| d.clone_ref(py));
            (made, read.words.clone())
        })?;
        let words = match found {
            None => return Ok(PyDict::new(py)),
            Some((Some(made), _)) => return Ok(made.into_bound(py)),
            Some((None, words)) => words,
        };
        let doc = words.map(|w| w.doc()).unwrap_or_default();
        let made = py::object(py, &Value::Object(doc))?.cast_into::<PyDict>()?;
        let kept = made.clone().unbind();
        self.look(folder, code, false, |read| read.dict = Some(kept))?;
        Ok(made)
    }

    // Returns: Whether catalogue ``code`` of ``folder`` has words.
    fn any(&self, folder: &Bound<'_, PyAny>, code: &str) -> PyResult<bool> {
        Ok(self.look(folder, code, true, |read| read.any)? == Some(true))
    }

    // Returns: Catalogue ``code`` of ``folder`` as JSON a page's script may hold ("</", which would end the
    //   script, written "<\/"), or None for one with no words.
    fn script(&self, folder: &Bound<'_, PyAny>, code: Option<&str>) -> PyResult<Option<String>> {
        let Some(words) = self.of(folder, code.unwrap_or_default())? else {
            return Ok(None);
        };
        let json = serde_json::to_string(&Value::Object(words.doc()))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Some(json.replace("</", "<\\/")))
    }

    // Forgets every catalogue read.
    fn clear(&self) {
        let old = std::mem::take(&mut *self.read.lock().unwrap_or_else(|e| e.into_inner()));
        drop(old);
    }
}

// Returns: ``text`` without its closing hint for translators ("Medium{#weight}": "Medium"), a line end after
//   the hint kept.
fn unhinted(text: &[u8]) -> Option<Vec<u8>> {
    let end = text.len() - usize::from(text.ends_with(b"\n"));
    let mut from = 0;
    while let Some(at) = find(&text[from..], b"{#") {
        let at = from + at;
        // (Where its first } is the text's last character. The line end itself may be in the hint.)
        let close = at + text[at..].iter().position(|b| *b == b'}')?;
        if close + 1 == end || close + 1 == text.len() {
            return Some([&text[..at], &text[close + 1..]].concat());
        }
        from = at + 1;
    }
    None
}

fn find(text: &[u8], part: &[u8]) -> Option<usize> {
    text.windows(part.len()).position(|w| w == part)
}

// Returns: ``name`` when Python's re reads it whole as \w+.
fn word<'a>(py: Python<'_>, name: &'a [u8]) -> PyResult<Option<&'a [u8]>> {
    let one = if name.is_ascii() {
        !name.is_empty() && name.iter().all(|b| b.is_ascii_alphanumeric() || *b == b'_')
    } else {
        // (Letters beyond ASCII: Python's own table of them, which is not Rust's.)
        let plain = Text::part(name).into_pyobject(py)?;
        plain
            .call_method1("replace", ("_", "a"))?
            .call_method0("isalnum")?
            .extract()?
    };
    Ok(one.then_some(name))
}

// Returns: ``text`` with each {placeholder} that ``values`` has filled with the value as text.
fn filled(text: &[u8], values: &Bound<'_, PyDict>) -> PyResult<Text> {
    let py = values.py();
    let mut out = Text::default();
    let mut rest = text;
    while let Some(open) = rest.iter().position(|b| *b == b'{') {
        let after = &rest[open + 1..];
        // (Up to the next brace: a name holds none.)
        let stop = after.iter().position(|b| matches!(b, b'{' | b'}'));
        let named = match stop {
            Some(n) if after[n] == b'}' => word(py, &after[..n])?.map(|name| (name, n)),
            _ => None,
        };
        let value = match named {
            Some((name, _)) => values.get_item(Text::part(name))?,
            None => None,
        };
        let used = match (named, value) {
            (Some((_, n)), Some(value)) => {
                out.push(&rest[..open]);
                let said = value.str()?;
                match said.to_str() {
                    Ok(sound) => out.push(sound),
                    Err(_) => out.push(said.extract::<Text>()?),
                }
                open + 1 + n + 1
            }
            _ => {
                out.push(&rest[..open + 1]);
                open + 1
            }
        };
        rest = &rest[used..];
    }
    out.push(rest);
    Ok(out)
}

// Returns: The CLDR plural category of the whole number ``n`` in language ``code``, as the page's
//   Intl.PluralRules gives it, for the languages Haskap is translated into; "other" for no number.
//   (French, Portuguese and Hindi's "one" covers 0 too; Chinese, Japanese, Korean, Indonesian and Vietnamese
//   have no "one"; Russian and Polish have "few" and "many" too. Any other, Arabic and Hebrew among them,
//   uses "one" for 1 alone: their other forms are written to read right for every count above one.)
#[pyfunction]
fn plural_category(code: &str, n: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    let py = n.py();
    // (The number itself where it is a small one, and its last two digits.)
    let small = n
        .extract::<i64>()
        .ok()
        .filter(|_| n.is_instance_of::<PyInt>());
    let (count, last2) = if let Some(n) = small {
        (Some(n.unsigned_abs()), n.unsigned_abs() % 100)
    } else {
        let whole = py.get_type::<PyInt>().call1((n,));
        let whole = match whole {
            Err(e)
                if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) =>
            {
                return Ok("other");
            }
            whole => whole?.abs()?,
        };
        (whole.extract::<u64>().ok(), whole.rem(100)?.extract()?)
    };
    let last = last2 % 10;
    Ok(match code {
        "zh" | "ja" | "ko" | "id" | "vi" => "other",
        "fr" | "pt" | "hi" if matches!(count, Some(0 | 1)) => "one",
        "ru" | "uk" if last == 1 && last2 != 11 => "one",
        "pl" if count == Some(1) => "one",
        "ru" | "uk" | "pl" if (2..=4).contains(&last) && !(12..=14).contains(&last2) => "few",
        "ru" | "uk" | "pl" => "many",
        "fr" | "pt" | "hi" => "other",
        _ if count == Some(1) => "one",
        _ => "other",
    })
}

// Returns: What ``answer`` gives, or None where Python raised one of its everyday errors.
fn unless_raised<T>(py: Python<'_>, answer: PyResult<T>) -> PyResult<Option<T>> {
    match answer {
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
        answer => answer.map(Some),
    }
}

fn is_dict_text(d: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<Py<PyAny>>> {
    let found = d.get_item(key)?.filter(|v| v.is_instance_of::<PyString>());
    Ok(found.map(Bound::unbind))
}

// What says a sentence. It asks harness.ui.words for the folder of the catalogues and
// harness.runtime.language for the language at every sentence, as either may change.
#[pyclass(frozen)]
pub struct Words {
    module: Py<PyModule>,
    language: PyOnceLock<Py<PyModule>>,
    mac: PyOnceLock<Py<PyModule>>,
    // Whether sentences are kept as sayings now, and whether in English (each a ContextVar's get).
    sayings: Py<PyAny>,
    english: Py<PyAny>,
    // A text with its saying (a class: harness.ui.words.SaidStr).
    said: Py<PyAny>,
    server: Py<Catalogues>,
    catalog: Py<Catalogues>,
}

impl Words {
    fn is(&self, py: Python<'_>, which: &Py<PyAny>) -> PyResult<bool> {
        which.bind(py).call0()?.is_truthy()
    }

    // Returns: The code of the language in force. Errors: Python's own.
    fn current<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let language = self.language.get_or_try_init(py, || {
            py.import("harness.runtime.language").map(Bound::unbind)
        })?;
        language.bind(py).call_method0(intern!(py, "current"))
    }

    // Returns: Catalogue ``code`` the module's folder ``name`` has, or None for one with no words.
    fn catalogue(
        &self,
        name: &Bound<'_, PyString>,
        kind: &Py<Catalogues>,
        code: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Arc<Catalogue>>> {
        let py = name.py();
        let Some(code) = code.cast::<PyString>().ok().and_then(|c| c.to_str().ok()) else {
            return Ok(None);
        };
        if code.is_empty() || code == "en" {
            return Ok(None);
        }
        kind.get().of(&self.module.bind(py).getattr(name)?, code)
    }

    // Returns: The server catalogue of the language to say a sentence in, and its code; None for English.
    fn in_force(&self, py: Python<'_>) -> PyResult<Option<(Arc<Catalogue>, String)>> {
        let code = if self.is(py, &self.english)? {
            None
        } else {
            unless_raised(py, self.current(py))?
        };
        let Some(code) = code else { return Ok(None) };
        let found = self.catalogue(intern!(py, "SERVER"), &self.server, &code)?;
        found.map(|c| Ok((c, code.extract()?))).transpose()
    }

    // Returns: ``english`` with its saying ``say``.
    fn kept<'py>(
        &self,
        english: &Bound<'py, PyAny>,
        say: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let out = self.said.bind(english.py()).call1((english,))?;
        out.setattr(intern!(english.py(), "say"), say)?;
        Ok(out)
    }

    // Returns: A value for a saying: a text's own saying where it was kept with one, a number as it is,
    //   anything else as text.
    fn value<'py>(&self, value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let py = value.py();
        if value.is_instance(self.said.bind(py))? {
            return value.getattr(intern!(py, "say"));
        }
        let number = value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>();
        if number && !value.is_instance_of::<PyBool>() {
            return Ok(value.clone());
        }
        Ok(value.str()?.into_any())
    }

    fn values<'py>(
        &self,
        into: &Bound<'py, PyDict>,
        from: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<()> {
        for (k, v) in from.into_iter().flatten() {
            into.set_item(k, self.value(&v)?)?;
        }
        Ok(())
    }

    // Returns: The saying ``say`` as its English that keeps it.
    fn recorded<'py>(&self, say: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyAny>> {
        self.kept(&self.say(say, true, 0)?, say)
    }

    // Returns: ``text`` in the language in force, its placeholders filled from ``values``.
    fn tell<'py>(
        &self,
        text: &Bound<'py, PyAny>,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = text.py();
        if self.is(py, &self.sayings)? {
            let held = PyDict::new(py);
            self.values(&held, values)?;
            let say = PyDict::new(py);
            say.set_item("t", text)?;
            say.set_item("v", held)?;
            return self.recorded(&say);
        }
        let words = self.in_force(py)?;
        let Ok(english) = text.cast::<PyString>() else {
            return Err(PyTypeError::new_err(format!(
                "expected string or bytes-like object, got '{}'",
                text.get_type().name()?
            )));
        };
        let Some((words, code)) = &words else {
            return plain(english, values);
        };
        let mac = self.mac.get_or_try_init(py, || {
            py.import("harness.ui.platform_text").map(Bound::unbind)
        })?;
        let mut found = None;
        if mac
            .bind(py)
            .call_method0(intern!(py, "native_mac"))?
            .is_truthy()?
        {
            let own = mac
                .bind(py)
                .call_method1(intern!(py, "mac_text"), (text,))?;
            found = own.extract::<&str>().ok().and_then(|own| words.get(own));
        }
        let found = found.or_else(|| words.get(english.to_str().ok()?));
        let Some(said) = found else {
            return plain(english, values);
        };
        let n = match (said, values) {
            (Said::Forms(_), Some(values)) => values.get_item("n")?.filter(|n| !n.is_none()),
            _ => None,
        };
        let category = n.map_or(Ok("other"), |n| plural_category(code, &n))?;
        let said = words.form(said, category);
        Ok(match values.filter(|v| !v.is_empty()) {
            None => PyString::new(py, said).into_any(),
            Some(values) => filled(said.as_bytes(), values)?
                .into_pyobject(py)?
                .into_any(),
        })
    }

    // Returns: Saying ``s`` as words, in the language in force or in English (see saying_text).
    fn say<'py>(
        &self,
        s: &Bound<'py, PyAny>,
        english: bool,
        depth: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = s.py();
        if s.is_instance_of::<PyString>() {
            return Ok(s.clone());
        }
        let none = || Ok(PyString::new(py, "").into_any());
        let Ok(s) = s.cast::<PyDict>() else {
            return none();
        };
        let Some(text) = is_dict_text(s, "t")?.filter(|_| depth <= DEEPEST) else {
            return none();
        };
        let text = text.bind(py);
        let given = s.get_item("v")?;
        let values = PyDict::new(py);
        if let Some(given) = given.as_ref().and_then(|v| v.cast::<PyDict>().ok()) {
            for (k, v) in given {
                let said = if v.is_instance_of::<PyDict>() {
                    self.say(&v, english, depth + 1)?
                } else if let Ok(all) = v.cast::<PyList>() {
                    let mut out = Text::default();
                    for (i, one) in all.iter().enumerate() {
                        if i > 0 {
                            out.push(" ");
                        }
                        out.push(self.say(&one, english, depth + 1)?.extract::<Text>()?);
                    }
                    out.into_pyobject(py)?.into_any()
                } else {
                    v.str()?.into_any()
                };
                values.set_item(k.str()?, said)?;
            }
        }
        // (A plural: its one and other forms, chosen by n in the language said in.)
        if let Some(other) = is_dict_text(s, "o")? {
            let n = match given.filter(|v| v.is_truthy().unwrap_or(false)) {
                Some(given) => given.call_method1(intern!(py, "get"), ("n",))?,
                None => py.None().into_bound(py),
            };
            if n.is_instance_of::<PyInt>() {
                let other = other.bind(py);
                if english {
                    let one = n.abs()?.eq(1)?;
                    let text = if one { text } else { other };
                    return plain(text.cast()?, Some(&values));
                }
                if values.contains("n")? {
                    values.del_item("n")?;
                }
                return self.count(&n, text, other, Some(&values));
            }
        }
        if english {
            return plain(text.cast()?, Some(&values));
        }
        self.tell(text, Some(&values))
    }

    // Returns: ``one`` or ``other``, as ``n`` takes it in the language in force, said (see tr_n).
    fn count<'py>(
        &self,
        n: &Bound<'py, PyAny>,
        one: &Bound<'py, PyAny>,
        other: &Bound<'py, PyAny>,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = n.py();
        if self.is(py, &self.sayings)? {
            let held = PyDict::new(py);
            held.set_item("n", n)?;
            self.values(&held, values)?;
            let say = PyDict::new(py);
            say.set_item("t", one)?;
            say.set_item("o", other)?;
            say.set_item("v", held)?;
            return self.recorded(&say);
        }
        let look = |py| {
            let code = self.current(py)?;
            let found = self.catalogue(intern!(py, "SERVER"), &self.server, &code)?;
            Ok(found.map(|_| code))
        };
        let code = unless_raised(py, look(py))?.flatten();
        let code = code.map_or(Ok("en".into()), |c| c.extract::<String>())?;
        let held = PyDict::new(py);
        held.set_item("n", n)?;
        if let Some(values) = values {
            held.update(values.as_mapping())?;
        }
        let is_one = plural_category(&code, n)? == "one";
        self.tell(if is_one { one } else { other }, Some(&held))
    }
}

// Returns: ``text`` as it is written: without its closing hint, its placeholders filled from ``values``.
fn plain<'py>(
    text: &Bound<'py, PyString>,
    values: Option<&Bound<'py, PyDict>>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = text.py();
    let odd;
    let bytes = match text.to_str() {
        Ok(sound) => sound.as_bytes(),
        Err(_) => {
            odd = text.extract::<Text>()?;
            odd.as_ref()
        }
    };
    let short = unhinted(bytes);
    let values = values.filter(|v| !v.is_empty());
    if values.is_none() && short.is_none() && text.is_exact_instance_of::<PyString>() {
        return Ok(text.clone().into_any());
    }
    let bytes = short.as_deref().unwrap_or(bytes);
    Ok(match values {
        Some(values) => filled(bytes, values)?.into_pyobject(py)?.into_any(),
        None => Text::part(bytes).into_pyobject(py)?.into_any(),
    })
}

#[pymethods]
impl Words {
    #[new]
    fn new(
        module: Py<PyModule>,
        sayings: Py<PyAny>,
        english: Py<PyAny>,
        said: Py<PyAny>,
        server: Py<Catalogues>,
        catalog: Py<Catalogues>,
    ) -> Self {
        Words {
            module,
            language: PyOnceLock::new(),
            mac: PyOnceLock::new(),
            sayings,
            english,
            said,
            server,
            catalog,
        }
    }

    #[pyo3(signature = (text, /, **values))]
    fn tr<'py>(
        &self,
        text: &Bound<'py, PyAny>,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.tell(text, values)
    }

    #[pyo3(signature = (n, one, other, /, **values))]
    fn tr_n<'py>(
        &self,
        n: &Bound<'py, PyAny>,
        one: &Bound<'py, PyAny>,
        other: &Bound<'py, PyAny>,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.count(n, one, other, values)
    }

    #[pyo3(signature = (s, english=false))]
    fn saying_text<'py>(
        &self,
        s: &Bound<'py, PyAny>,
        english: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.say(s, english, 0)
    }

    // Returns: ``text``, a table's, without its closing hint or as tr says it where it is translated.
    fn known<'py>(&self, text: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
        let words = self.in_force(text.py())?;
        let has = |c: &Catalogue| text.to_str().is_ok_and(|t| c.get(t).is_some());
        match words {
            Some((c, _)) if has(&c) => self.tell(text, None),
            _ => plain(text, None),
        }
    }

    // Returns: A catalog entry's text, its spaces as one, in the language in force (see catalog_text).
    fn catalog_text<'py>(&self, text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let py = text.py();
        let text = py::or(text, "")?.str()?;
        let folded = match text.to_str() {
            Ok(sound) => {
                let mut folded = String::with_capacity(sound.len());
                for word in py::words(sound) {
                    if !folded.is_empty() {
                        folded.push(' ');
                    }
                    folded.push_str(word);
                }
                if folded == sound && text.is_exact_instance_of::<PyString>() {
                    text.clone()
                } else {
                    PyString::new(py, &folded)
                }
            }
            Err(_) => {
                let parts = text.call_method0("split")?;
                PyString::new(py, " ")
                    .call_method1("join", (parts,))?
                    .cast_into()?
            }
        };
        if folded.is_empty()? || self.is(py, &self.english)? {
            return Ok(folded.into_any());
        }
        let Some(code) = unless_raised(py, self.current(py))? else {
            return Ok(folded.into_any());
        };
        let words = self.catalogue(intern!(py, "CATALOG"), &self.catalog, &code)?;
        let said = words
            .as_ref()
            .and_then(|w| Some((w, w.get(folded.to_str().ok()?)?)));
        Ok(match said {
            Some((words, said)) => PyString::new(py, words.form(said, "other")).into_any(),
            None => folded.into_any(),
        })
    }

    // Returns: ``said`` (a saying) as its English that keeps it, each part that is a saying kept as one too.
    fn keep<'py>(&self, said: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let py = said.py();
        let held = PyDict::new(py);
        let given = said.call_method1(intern!(py, "get"), ("v",))?;
        if given.is_truthy()? {
            for pair in given.call_method0("items")?.try_iter()? {
                let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair?.extract()?;
                let part = match v.cast::<PyDict>() {
                    Ok(d) if is_dict_text(d, "t")?.is_some() => {
                        self.keep(&v)?.getattr(intern!(py, "say"))?
                    }
                    _ => self.value(&v)?,
                };
                held.set_item(k, part)?;
            }
        }
        let say = PyDict::new(py);
        say.set_item("t", said.get_item("t")?)?;
        say.set_item("v", held)?;
        self.recorded(&say)
    }
}

// The sentences a part of the pages says, kept as they are written in the Python module in front of it
// (where their translators find them), each by a short name.
#[pyclass(frozen)]
pub struct Sentences {
    texts: Py<PyDict>,
    words: Py<Words>,
}

#[pymethods]
impl Sentences {
    #[new]
    fn new(texts: Py<PyDict>, words: Py<Words>) -> Self {
        Sentences { texts, words }
    }
}

impl Sentences {
    fn text<'py>(&self, py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyAny>> {
        self.texts.bind(py).as_any().get_item(name)
    }

    // Returns: The sentence ``name`` in the language in force, its placeholders filled from ``values`` (tr).
    pub fn say<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.words.get().tell(&self.text(py, name)?, values)
    }

    // Returns: The sentence ``one`` or ``other``, as ``n`` takes it (tr_n).
    pub fn count<'py>(
        &self,
        n: &Bound<'py, PyAny>,
        one: &str,
        other: &str,
        values: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = n.py();
        let (one, other) = (self.text(py, one)?, self.text(py, other)?);
        self.words.get().count(n, &one, &other, values)
    }

    // Returns: Saying ``s`` in the language in force (saying_text).
    pub fn saying<'py>(&self, s: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        self.words.get().say(s, false, 0)
    }
}

// The sentence ``$name`` of ``$all`` (Sentences), said with the values given.
macro_rules! say {
    ($all:expr, $py:expr, $name:expr $(,)?) => { $all.say($py, $name, None) };
    ($all:expr, $py:expr, $name:expr, $($key:ident = $value:expr),+ $(,)?) => {{
        let values = pyo3::types::PyDict::new($py);
        $(values.set_item(stringify!($key), $value)?;)+
        $all.say($py, $name, Some(&values))
    }};
}
pub(crate) use say;

trait Empty {
    fn is_empty(&self) -> PyResult<bool>;
}

impl Empty for Bound<'_, PyString> {
    fn is_empty(&self) -> PyResult<bool> {
        Ok(self.len()? == 0)
    }
}

// What harness/ui/words.py calls.
#[pymodule(name = "words")]
pub mod part {
    #[pymodule_export]
    use super::{Catalogues, Sentences, Words, plural_category};
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cut(text: &str) -> String {
        let made = unhinted(text.as_bytes()).unwrap_or(text.into());
        String::from_utf8(made).unwrap()
    }

    #[test]
    fn only_a_closing_hint_is_left_out() {
        assert_eq!(cut("Medium{#weight}"), "Medium");
        assert_eq!(cut("Medium{#weight}\n"), "Medium\n");
        assert_eq!(cut("a{#b} c{#d}"), "a{#b} c");
        assert_eq!(cut("a{#b{#c}"), "a");
        assert_eq!(cut("a{#b}c"), "a{#b}c");
        assert_eq!(cut("a{#b"), "a{#b");
    }

    #[test]
    fn a_catalogue_finds_each_of_its_sentences() {
        let doc = serde_json::json!({"a": "A", "": "none", "b": "", "c": 3,
            "d": {"one": "D1", "other": "D"}, "e": {"one": "E"}, "f": {"other": "F", "some": "x"}});
        let words = Catalogue::of(doc.as_object().unwrap(), true);
        let said = |t| words.get(t).map(|s| words.form(s, "one"));
        assert_eq!(
            (said("a"), said(""), said("d")),
            (Some("A"), Some("none"), Some("D1"))
        );
        assert_eq!(
            (said("b"), said("c"), said("e"), said("f")),
            (None, None, None, None)
        );
        let one = Catalogue::of(doc.as_object().unwrap(), false);
        assert_eq!((one.rows.len(), one.get("d").is_some()), (2, false));
        assert!(Catalogue::of(&Map::new(), true).get("a").is_none());
    }
}
