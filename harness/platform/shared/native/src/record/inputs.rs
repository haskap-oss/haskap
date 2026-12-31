// harness/platform/shared/native/src/record/inputs.rs
// Purpose: The Library's items as a run is given them: what kind of file each is, those a few words name, and
//   the read-only copies made of them, each checked to be the item's own bytes.
// Used by: lib.rs (harness/record/library_inputs.py, whose header says how an item reaches a step).

use std::borrow::Cow;
use std::collections::HashMap;
use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

use indexmap::IndexMap;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use crate::py::{Text, said};
use crate::sre::pattern;
use crate::{chars, files};

// The kind of a file by its extension, for the kinds an entry point can take as an input.
const KINDS: &[(&str, &[&str])] = &[
    ("pdf", &["pdf"]),
    ("image", &["png", "jpg", "jpeg", "webp", "gif", "svg"]),
    ("deck", &["pptx"]),
    ("word", &["docx"]),
    ("audio", &["wav", "mp3", "ogg", "flac", "m4a"]),
    ("video", &["mp4", "webm", "mov"]),
    ("3d-model", &["glb", "blend"]),
    ("document", &["md", "markdown", "txt", "rst"]),
    ("data", &["json", "jsonl", "csv", "tsv"]),
    ("scan-findings", &["sarif"]),
    ("latex-source", &["tex", "bib"]),
    ("cad-model", &["step", "stp"]),
    ("diagram-source", &["dot", "mmd"]),
];
// What a file with no kind is called, by its extension.
const PLAIN: &[(&str, &[&str])] = &[
    ("spreadsheet", &["xlsx", "xlsm", "xls", "ods"]),
    ("archive", &["zip", "tar", "gz", "tgz", "bz2", "xz", "7z"]),
    ("database", &["sqlite", "sqlite3", "db"]),
    ("text document", &["odt", "doc", "rtf"]),
    ("web page", &["html", "htm"]),
    (
        "code file",
        &[
            "py", "js", "ts", "css", "yaml", "yml", "sh", "c", "h", "rs", "go", "java",
        ],
    ),
];
// Kinds an item recorded by a run keeps as its own (a run's report is a report).
const KEPT: &[&str] = &[
    "report",
    "plan",
    "analysis",
    "assessment",
    "pdf",
    "image",
    "deck",
    "word",
    "audio",
    "video",
    "3d-model",
    "document",
    "data",
    "scan-findings",
    "latex-source",
    "cad-model",
    "diagram-source",
    "figure",
    "diagram",
    "paper",
];
// Words a search for an item ignores: they say nothing of its name or kind.
const STOP: &[&str] = &[
    "a",
    "an",
    "the",
    "my",
    "our",
    "your",
    "of",
    "from",
    "for",
    "to",
    "in",
    "on",
    "last",
    "this",
    "that",
    "week",
    "weeks",
    "week's",
    "month",
    "month's",
    "year",
    "year's",
    "yesterday",
    "today",
    "recent",
    "latest",
    "new",
    "old",
    "file",
    "files",
    "use",
    "with",
    "and",
    "or",
    "me",
    "it",
];
const PIECE: usize = 1 << 20;

type Row<'py> = Bound<'py, PyAny>;

// Returns: ``str(row.get(key) or "")``.
fn field(row: &Row<'_>, key: &str) -> PyResult<Text> {
    said(Some(&row.call_method1("get", (key,))?))
}

// Returns: Which of ``all`` has ``ext`` in its list.
fn by_ext(all: &[(&'static str, &[&str])], ext: &[u8]) -> Option<&'static str> {
    let hit = all
        .iter()
        .find(|(_, exts)| exts.iter().any(|e| e.as_bytes() == ext));
    hit.map(|(kind, _)| *kind)
}

// Returns: The extension of file name ``name``, in lower case, "" for none.
fn extension(name: &Text) -> PyResult<Vec<u8>> {
    let low = chars::lowered(files::name(name)?.as_ref());
    let dot = memchr::memrchr(b'.', &low);
    Ok(dot.map_or_else(Vec::new, |i| low[i + 1..].into()))
}

// What a Library item's file is.
pub enum What {
    // A kind of Haskap's (harness.entries.kinds).
    Kind(&'static str),
    // One it has no name for, as people call it.
    Plain(&'static str),
}

impl What {
    pub fn of(row: &Row<'_>) -> PyResult<What> {
        let recorded = field(row, "kind")?;
        if let Some(kind) = KEPT.iter().find(|k| recorded.is(k)) {
            return Ok(What::Kind(kind));
        }
        What::by_name(&field(row, "name")?)
    }

    // Returns: What a file named ``name`` is.
    pub fn by_name(name: &Text) -> PyResult<What> {
        let ext = extension(name)?;
        Ok(match by_ext(KINDS, &ext) {
            Some(kind) => What::Kind(kind),
            None => What::Plain(by_ext(PLAIN, &ext).unwrap_or("file")),
        })
    }

    pub fn id(&self) -> &'static str {
        match self {
            What::Kind(id) => id,
            What::Plain(_) => "",
        }
    }

    // Returns: Its short name, for a filter or a chip ("PDF", "Spreadsheet", "Image").
    pub fn name(&self, py: Python<'_>) -> PyResult<Text> {
        match self {
            What::Kind(id) => Ok(named(py, id)?.0),
            What::Plain(plain) => {
                let mut name = plain.to_string();
                name[..1].make_ascii_uppercase();
                Ok(name.into())
            }
        }
    }

    // Returns: It as a noun with its article for a sentence ("a PDF", "a spreadsheet", "data").
    fn words(&self, py: Python<'_>) -> PyResult<Text> {
        match self {
            What::Kind(id) => Ok(named(py, id)?.1),
            What::Plain(plain) => {
                let an = plain.starts_with(['a', 'e', 'i', 'o', 'u']);
                Ok(format!("{} {plain}", if an { "an" } else { "a" }).into())
            }
        }
    }
}

// Returns: Kind ``id``'s name, and it in words (harness.entries.kinds), each asked once.
fn named(py: Python<'_>, id: &'static str) -> PyResult<(Text, Text)> {
    static NAMES: PyOnceLock<HashMap<&'static str, (Text, Text)>> = PyOnceLock::new();
    let names = NAMES.get_or_try_init(py, || {
        let kinds = py.import("harness.entries.kinds")?;
        let all = KEPT.iter().chain(KINDS.iter().map(|(id, _)| id));
        all.map(|id| {
            let kind = kinds.call_method1("get", (id,))?;
            let name = if kind.is_none() {
                Text::from(*id)
            } else {
                kind.getattr("name")?.extract()?
            };
            Ok((*id, (name, kinds.call_method1("words", (id,))?.extract()?)))
        })
        .collect::<PyResult<_>>()
    })?;
    Ok(names
        .get(id)
        .cloned()
        .unwrap_or_else(|| (id.into(), id.into())))
}

// ------------------------------------------------------------------ finding

// Returns: Searchable text in the same form for the query and the Library's records.
fn folded(py: Python<'_>, text: &Text) -> PyResult<Vec<u8>> {
    if text.as_ref().is_ascii() {
        return Ok(text.as_ref().to_ascii_lowercase());
    }
    let low = text.into_pyobject(py)?.call_method0("casefold")?;
    let one = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", low))?;
    let one: Text = one.extract()?;
    Ok(chars::replace(one.as_ref(), "’".as_bytes(), b"'"))
}

// Returns: The words that identify an item. Combining marks stay with their letters, and punctuation inside file
//   names; one character can be a whole word, as in 猫.
fn terms(py: Python<'_>, words: &Text) -> PyResult<Vec<Vec<u8>>> {
    let folded = folded(py, words)?;
    let mut text = Vec::with_capacity(folded.len());
    for (at, c) in chars::each(&folded) {
        let kept = chars::is_alnum(c)
            || chars::one_of("._'-")(c)
            || c > 127 && {
                let c = Text::part(&folded[at..at + chars::first(&folded[at..]).1]);
                let kind = py.import("unicodedata")?.call_method1("category", (c,))?;
                kind.extract::<String>()?.starts_with('M')
            };
        chars::push(&mut text, if kept { c } else { 0x20 });
    }
    let strip = |w| {
        chars::lstrip(
            chars::rstrip(w, chars::one_of("._'-")),
            chars::one_of("._'-"),
        )
    };
    let mut out = Vec::new();
    for term in chars::words(&text).map(strip) {
        if term.is_empty() || STOP.iter().any(|s| s.as_bytes() == term) || term.len() == 1 {
            continue;
        }
        // Match "Alex's" and "reports" without shortening "CSS" to "c" or "class" to "cla".
        let plain = term.len() > 3 && term.iter().all(u8::is_ascii_alphabetic);
        let term = match term.strip_suffix(b"'s") {
            Some(owner) => owner,
            None if plain && !term.ends_with(b"ss") => term.strip_suffix(b"s").unwrap_or(term),
            None => term,
        };
        out.push(term.into());
    }
    Ok(out)
}

// Returns: The item's searchable names, type and sources.
fn haystack(row: &Row<'_>, what: &What) -> PyResult<Vec<u8>> {
    let py = row.py();
    let mut all = Text::default();
    let mut add = |part: Text| {
        if !all.is("") || part.is("") {
            all.push(" ");
        }
        all.push(part);
    };
    add(field(row, "name")?);
    add(field(row, "kind")?);
    add(what.name(py)?);
    add(what.words(py)?);
    add(field(row, "label")?);
    let uses = row.call_method1("get", ("uses",))?;
    if uses.is_truthy()? {
        for key in ["title", "run_id", "conversation_id"] {
            for used in uses.try_iter()? {
                add(field(&used?, key)?);
            }
        }
    }
    folded(py, &all)
}

// Returns: How many days before ``now`` item ``row`` is from, None where it does not say.
fn age_days(row: &Row<'_>, now: f64) -> PyResult<Option<f64>> {
    let py = row.py();
    let of = py.import("datetime")?.getattr("datetime")?;
    let read = of
        .call_method1("fromisoformat", (field(row, "date")?,))
        .and_then(|at| at.call_method0("timestamp")?.extract::<f64>());
    match read {
        Ok(at) => Ok(Some((now - at) / 86400.0)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// ------------------------------------------------------------------ copies

pattern!(ITEM_ID, r"^[0-9a-f]{64}$");
pattern!(UNSAFE, r"[\x00-\x1f\x7f/\\]");

// Returns: ``name`` as a plain file name: its last part, no control characters, never "." or ".." or starting
//   with a dot, at most 120 characters ("item" when nothing is left).
fn safe_name(name: &Text) -> PyResult<Text> {
    let base = UNSAFE.put(files::name(name)?.as_ref(), "");
    let base = chars::lstrip(chars::strip(&base), chars::one_of("."));
    Ok(match chars::cut(base, 120) {
        b"" => "item".into(),
        base => Text::part(base),
    })
}

// Copies ``src`` to new file ``dest`` (never through a link) and makes the copy read-only.
// Returns: The sha256 of its bytes. Errors: Python's own OSError.
fn copy(py: Python<'_>, src: &Path, dest: &Path) -> PyResult<Text> {
    let at = |path: &Path| {
        let path = path.to_owned();
        move |e: std::io::Error| files::raised(py, &e, &path)
    };
    let mut from = OpenOptions::new();
    from.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut from, libc::O_NOFOLLOW);
    let mut from = from.open(src).map_err(at(src))?;
    let mut to = OpenOptions::new();
    let mut to = to
        .write(true)
        .create_new(true)
        .open(dest)
        .map_err(at(dest))?;
    let digest = py.import("hashlib")?.call_method0("sha256")?;
    let mut piece = vec![0; PIECE];
    loop {
        let n = py
            .detach(|| {
                let n = from.read(&mut piece)?;
                to.write_all(&piece[..n]).map(|()| n)
            })
            .map_err(|e| files::unnamed(py, &e))?;
        if n == 0 {
            break;
        }
        digest.call_method1("update", (PyBytes::new(py, &piece[..n]),))?;
    }
    drop(to);
    py.import("os")?.call_method1("chmod", (dest, 0o444))?;
    digest.call_method0("hexdigest")?.extract()
}

// Returns: Whether ``path`` is a file, itself and not a link to one.
fn is_own_file(path: &Path) -> bool {
    path.symlink_metadata().is_ok_and(|m| m.is_file())
}

fn new_folder(py: Python<'_>, path: &Path, parents: bool) -> PyResult<()> {
    if parents && let Some(above) = path.parent() {
        std::fs::create_dir_all(above).map_err(|e| files::raised(py, &e, above))?;
    }
    std::fs::create_dir(path).map_err(|e| files::raised(py, &e, path))
}

fn remove_tree(py: Python<'_>, path: &Path) -> PyResult<()> {
    let how = PyDict::new(py);
    how.set_item("ignore_errors", true)?;
    let lock = py.import("harness.runtime.file_lock")?;
    lock.call_method("rmtree", (path,), Some(&how)).map(drop)
}

// The Library's items by id.
struct Items<'py>(HashMap<Text, Row<'py>>);

impl<'py> Items<'py> {
    fn of(rows: &Row<'py>) -> PyResult<Self> {
        let mut out = HashMap::new();
        for row in rows.try_iter()? {
            let row = row?;
            out.insert(row.get_item("id")?.extract()?, row);
        }
        Ok(Items(out))
    }

    // Returns: Item ``id`` and its file, None for one that is no longer there.
    fn file(&self, id: &Text) -> PyResult<Option<PathBuf>> {
        let Some(row) = self.0.get(id) else {
            return Ok(None);
        };
        let path = field(row, "path")?;
        let path: PathBuf = (&path).into_pyobject(row.py())?.extract()?;
        Ok(Some(path).filter(|p| is_own_file(p)))
    }
}

// Returns: ``said`` with ``name`` where its {} is.
fn about(sentence: &str, name: &Text) -> PyErr {
    let (before, after) = sentence.split_once("{}").unwrap_or((sentence, ""));
    let mut out = Text::from(before);
    out.push(name);
    out.push(after);
    PyValueError::new_err(out)
}

// Returns: Item ``row`` as a conversation keeps it (harness.record.library_inputs.brief).
fn brief<'py>(row: &Row<'py>) -> PyResult<Bound<'py, PyDict>> {
    let (py, what) = (row.py(), What::of(row)?);
    let uses = row.call_method1("get", ("uses",))?;
    let from = if uses.is_truthy()? {
        field(&uses.get_item(0)?, "title")?
    } else {
        Text::default()
    };
    let size = row.call_method1("get", ("size",))?;
    let size = if size.is_truthy()? {
        py.get_type::<pyo3::types::PyInt>().call1((size,))?
    } else {
        0i64.into_pyobject(py)?.into_any()
    };
    let out = PyDict::new(py);
    out.set_item("id", row.get_item("id")?.str()?)?;
    out.set_item("name", field(row, "name")?)?;
    out.set_item("kind", what.id())?;
    out.set_item("kind_name", what.name(py)?)?;
    out.set_item("words", what.words(py)?)?;
    out.set_item("size", size)?;
    out.set_item("date", field(row, "date")?)?;
    out.set_item("from", from)?;
    Ok(out)
}

#[pymodule(name = "library_inputs")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn kind_of(row: &Row<'_>) -> PyResult<&'static str> {
        Ok(What::of(row)?.id())
    }

    #[pyfunction]
    fn words_of(row: &Row<'_>) -> PyResult<Text> {
        What::of(row)?.words(row.py())
    }

    #[pyfunction]
    fn kind_name(row: &Row<'_>) -> PyResult<Text> {
        What::of(row)?.name(row.py())
    }

    #[pyfunction]
    fn brief<'py>(row: &Row<'py>) -> PyResult<Bound<'py, PyDict>> {
        super::brief(row)
    }

    #[pyfunction]
    fn size_words(n: f64) -> String {
        let (mut v, mut i) = (n, 0);
        let units = ["B", "KB", "MB", "GB", "TB"];
        while v >= 1024.0 && i < units.len() - 1 {
            v /= 1024.0;
            i += 1;
        }
        let digits = usize::from(!(v >= 10.0 || i == 0));
        let v = match v {
            v if v.is_nan() => Cow::from("nan"),
            v if v.is_infinite() => Cow::from(if v > 0.0 { "inf" } else { "-inf" }),
            v => format!("{v:.digits$}").into(),
        };
        format!("{v} {}", units[i])
    }

    // Returns: The items of ``rows`` found by ``words``, of kind ``kind`` when given, from the last ``days`` days
    //   when given: those with the most of the words first, then the newest, at most ``limit``.
    #[pyfunction]
    fn find<'py>(
        rows: &Bound<'py, PyAny>,
        words: Option<&Bound<'py, PyAny>>,
        kind: Option<&Bound<'py, PyAny>>,
        days: Option<f64>,
        limit: i64,
        now: f64,
    ) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let py = rows.py();
        let want = chars::lowered(chars::strip(said(kind)?.as_ref()));
        let terms = terms(py, &said(words)?)?;
        let mut found = Vec::new();
        for row in rows.try_iter()? {
            let row = row?;
            let what = What::of(&row)?;
            if !want.is_empty() && want != what.id().as_bytes() {
                let words = what.words(py)?;
                let words = words.as_ref();
                let bare = memchr::memchr(b' ', words).map_or(words, |i| &words[i + 1..]);
                if want != chars::lowered(what.name(py)?.as_ref()) && want != bare {
                    continue;
                }
            }
            if let Some(days) = days
                && age_days(&row, now)?.is_none_or(|age| age > days)
            {
                continue;
            }
            let mut hits = 0;
            if !terms.is_empty() {
                let hay = haystack(&row, &what)?;
                hits = terms.iter().filter(|t| chars::has(&hay, t)).count();
                if hits == 0 {
                    continue;
                }
            }
            found.push(((hits, field(&row, "date")?), row));
        }
        found.sort_by(|a, b| b.0.cmp(&a.0));
        found.truncate(usize::try_from(limit.max(1)).unwrap_or(1));
        found.iter().map(|(_, row)| super::brief(row)).collect()
    }

    // Returns: The items of ``ids``, each once, in that order. Errors: ValueError for one that is gone.
    #[pyfunction]
    fn lookup<'py>(ids: Vec<Text>, rows: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let items = Items::of(rows)?;
        let ids: IndexMap<Text, ()> = ids.into_iter().map(|id| (id, ())).collect();
        ids.keys()
            .map(|id| match items.0.get(id).filter(|_| ITEM_ID.begins(id.as_ref())) {
                Some(row) => super::brief(row),
                None => Err(PyValueError::new_err(
                    "A Library item is gone: it was deleted or changed. Remove it, then try again.",
                )),
            })
            .collect()
    }

    #[pyfunction]
    fn safe_name(name: Option<&Bound<'_, PyAny>>) -> PyResult<Text> {
        super::safe_name(&said(name)?)
    }

    // Returns: The plain sentence for ``refused`` items no step takes, "" for none.
    #[pyfunction]
    fn refusal(refused: Vec<Bound<'_, PyAny>>) -> PyResult<Text> {
        let mut by_words: IndexMap<Text, Vec<Text>> = IndexMap::new();
        for item in &refused {
            let words = match field(item, "words")? {
                w if w.is("") => "a file".into(),
                w => w,
            };
            let name = item.call_method1("get", ("name",))?.str()?.extract()?;
            by_words.entry(words).or_default().push(name);
        }
        let mut out = Text::from("Nothing in this plan takes ");
        let last = match by_words.len() {
            0 => return Ok(Text::default()),
            n => n - 1,
        };
        for (i, (words, names)) in by_words.into_iter().enumerate() {
            out.push(match i {
                0 => "",
                _ if i == last => " or ",
                _ => ", ",
            });
            out.push(words);
            out.push(" (");
            for (i, name) in names.iter().enumerate() {
                out.push(if i == 0 { "" } else { ", " });
                out.push(name);
            }
            out.push(")");
        }
        out.push(". Ask Haskap to change the plan, or remove ");
        out.push(if refused.len() == 1 { "it." } else { "them." });
        Ok(out)
    }

    // Copies each of ``items`` from the Library into new folder ``dest`` for a run
    //   (harness.record.library_inputs.copy_for_run).
    #[pyfunction]
    fn copy_for_run(
        items: Vec<Bound<'_, PyAny>>,
        dest: PathBuf,
        rows: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let py = rows.py();
        let library = Items::of(rows)?;
        new_folder(py, &dest, true)?;
        let made = items.iter().try_for_each(|item| {
            let id: Text = item.get_item("id")?.extract()?;
            let name = item.get_item("name")?;
            let Some(src) = library.file(&id)? else {
                return Err(about(
                    "{} is no longer in your Library. Remove it, then start again.",
                    &name.str()?.extract()?,
                ));
            };
            let folder = files::within(py, &dest, &id)?;
            new_folder(py, &folder, false)?;
            let to = super::safe_name(&said(Some(&name))?)?;
            if copy(py, &src, &files::within(py, &folder, &to)?)?
                != item.get_item("id")?.extract()?
            {
                return Err(about(
                    "{} changed in your Library since it was added. Remove it and add it again.",
                    &name.str()?.extract()?,
                ));
            }
            Ok(())
        });
        if made.is_err() {
            remove_tree(py, &dest)?;
        }
        made
    }

    type Copied<'py> = (Bound<'py, PyList>, Bound<'py, PyList>);

    // Copies each of ``items`` that Haskap's document readers read into ``dest``
    //   (harness.record.library_inputs.copy_for_reading).
    #[pyfunction]
    fn copy_for_reading<'py>(
        items: Vec<Bound<'py, PyAny>>,
        dest: PathBuf,
        rows: &Bound<'py, PyAny>,
    ) -> PyResult<Copied<'py>> {
        let py = rows.py();
        let library = Items::of(rows)?;
        let attachments = py.import("harness.documents.attachments")?;
        let refusal = attachments.getattr("AttachmentError")?;
        let limits = attachments.call_method0("Limits")?;
        let most: u64 = limits.getattr("max_bytes")?.extract()?;
        let (done, refused) = (PyList::empty(py), PyList::empty(py));
        for item in &items {
            let id: Text = item.get_item("id")?.extract()?;
            let name = super::safe_name(&said(Some(&item.get_item("name")?))?)?;
            let gone = |why: &Bound<'py, PyAny>| refused.append((&name, why));
            let no = |why: &str| gone(PyString::new(py, why).as_any());
            let Some(src) = library.file(&id)? else {
                no("it is no longer in the Library")?;
                continue;
            };
            let size = src
                .metadata()
                .map_err(|e| files::raised(py, &e, &src))?
                .len();
            if size > most {
                let most = most / (1024 * 1024);
                no(&format!(
                    "it is larger than {most} MB, the most an attached file may be"
                ))?;
                continue;
            }
            let read = || -> PyResult<Text> {
                let mut head = Vec::new();
                std::fs::File::open(&src)
                    .and_then(|f| f.take(65536).read_to_end(&mut head))
                    .map_err(|e| files::raised(py, &e, &src))?;
                let head = PyBytes::new(py, &head);
                attachments
                    .call_method1("kind_of", (&name, head, &limits))?
                    .extract()
            };
            let kind = match read() {
                Ok(kind) => kind,
                Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance(py, &refusal) => {
                    gone(e.value(py).str()?.as_any())?;
                    continue;
                }
                Err(e) => return Err(e),
            };
            if kind.is("image") || kind.is("archive") {
                no(if kind.is("image") {
                    "the readers read no picture"
                } else {
                    "the readers read no archive"
                })?;
                continue;
            }
            let mut fid = Text::from("lib-");
            fid.push(chars::cut(id.as_ref(), 16));
            let folder = files::within(py, &dest, &fid)?;
            let new_folder =
                || std::fs::create_dir_all(&folder).map_err(|e| files::raised(py, &e, &folder));
            let copied = || -> PyResult<bool> {
                let target = match files::within(py, &folder, &name) {
                    Ok(target) => target,
                    Err(e) => return new_folder().and(Err(e)),
                };
                let sha = if target.is_file() {
                    files::sha(py, &target)?
                } else {
                    new_folder()?;
                    copy(py, &src, &target)?
                };
                if sha != id {
                    std::fs::remove_file(&target).map_err(|e| files::raised(py, &e, &target))?;
                }
                Ok(sha == id)
            };
            match copied() {
                Ok(true) => {}
                Ok(false) => {
                    no("it changed in the Library since it was added")?;
                    continue;
                }
                Err(e) if e.is_instance_of::<PyOSError>(py) => {
                    let kind = e.get_type(py).name()?;
                    no(&format!("it could not be copied ({kind})"))?;
                    continue;
                }
                Err(e) => return Err(e),
            }
            let mut path: Text = attachments.getattr("VIEW_PREFIX")?.extract()?;
            path.push(&fid);
            path.push("/");
            path.push(&name);
            let row = PyDict::new(py);
            row.set_item("id", fid)?;
            row.set_item("name", &name)?;
            row.set_item("kind", kind)?;
            row.set_item("path", path)?;
            row.set_item("picture", "")?;
            row.set_item("library", id)?;
            done.append(row)?;
        }
        Ok((done, refused))
    }

    // Copies a step's Library items from the run's copies in ``source`` into ``dest``, one folder per input
    //   (harness.record.library_inputs.stage). Returns: {input name: its folder}.
    #[pyfunction]
    fn stage(
        library: Vec<Bound<'_, PyAny>>,
        source: PathBuf,
        dest: PathBuf,
    ) -> PyResult<Vec<(Text, PathBuf)>> {
        let mut out: IndexMap<Text, PathBuf> = IndexMap::new();
        let Some(first) = library.first() else {
            return Ok(Vec::new());
        };
        let py = first.py();
        if dest.exists() {
            remove_tree(py, &dest)?;
        }
        new_folder(py, &dest, true)?;
        for one in &library {
            let (item, name, port) = (
                field(one, "item")?,
                field(one, "name")?,
                field(one, "port")?,
            );
            if !ITEM_ID.begins(item.as_ref())
                || name != super::safe_name(&name)?
                || port.is("")
                || port != super::safe_name(&port)?
            {
                return Err(PyValueError::new_err(
                    "a Library input of this step is not one",
                ));
            }
            let missing = || about("the run's copy of {} from your Library is missing", &name);
            // (No file has a name that is no text.)
            let src = files::within(py, &source, &item)
                .and_then(|folder| files::within(py, &folder, &name))
                .map_err(|_| missing())?;
            if !is_own_file(&src) {
                return Err(missing());
            }
            let folder = files::within(py, &dest, &port)?;
            if !folder.is_dir() {
                new_folder(py, &folder, false)?;
            }
            let mut target = files::within(py, &folder, &name)?;
            if target.exists() {
                let mut other = Text::part(chars::cut(item.as_ref(), 8));
                other.push("-");
                other.push(&name);
                target = files::within(py, &folder, &other)?;
            }
            if copy(py, &src, &target)? != item {
                return Err(about(
                    "the run's copy of {} from your Library is not the item's",
                    &name,
                ));
            }
            out.insert(port, folder);
        }
        Ok(out.into_iter().collect())
    }
}
