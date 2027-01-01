// harness/platform/shared/native/src/documents/file_kinds.rs
// Purpose: What a file is, by its first bytes and its name: the kind it is attached as, and the label and family a list
//   of files shows it with. The bytes decide; a name only tells office files from other ZIP archives, and text from
//   binary data.
// Used by: harness/documents/attachments.py, haskap_agents/workspace.rs.

use pyo3::prelude::*;

use crate::py::Text;
use crate::{chars, files};

// Plain text: prose, data and configuration formats, logs, and source code.
#[rustfmt::skip]
const TEXT: &[&str] = &[
    ".txt", ".text", ".md", ".markdown", ".rst", ".adoc", ".log", ".csv", ".tsv", ".tab", ".json", ".jsonl", ".ndjson",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env.example", ".xml", ".html", ".htm", ".css", ".scss", ".svg",
    ".sql", ".diff", ".patch", ".tex", ".bib", ".py", ".pyi", ".ipynb", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".vue", ".svelte", ".java", ".kt", ".kts", ".scala", ".groovy", ".gradle", ".c", ".h", ".cc", ".cpp", ".cxx",
    ".hpp", ".hh", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".m", ".mm", ".r", ".jl", ".lua", ".pl", ".pm", ".sh",
    ".bash", ".zsh", ".fish", ".ps1", ".bat", ".dart", ".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".tf", ".proto",
    ".graphql", ".scad", ".cmake",
];
// Plain text files known by their whole name.
const TEXT_NAMES: &[&str] = &[
    "makefile",
    "dockerfile",
    "readme",
    "license",
    "changelog",
    "cmakelists.txt",
];
// Returns: Whether a file named ``name`` is plain text, by its name alone.
pub fn named_text(name: &str) -> bool {
    let low = name.rsplit('/').next().unwrap_or(name).to_lowercase();
    TEXT.iter().any(|end| low.ends_with(end)) || TEXT_NAMES.contains(&low.as_str())
}

// Office files (ZIP containers).
const DOCUMENTS: &[&str] = &[".docx", ".odt", ".xlsx", ".xlsm", ".ods"];
const ZIP: &[u8] = b"PK\x03\x04";
// Tar archives that may be attached: each compression's first bytes and the names it goes by (a plain tar is told by
// "ustar" at byte 257).
const TARS: &[(&[u8], [&str; 2])] = &[
    (b"\x1f\x8b", [".tar.gz", ".tgz"]),
    (b"BZh", [".tar.bz2", ".tbz2"]),
    (b"\xfd7zXZ\x00", [".tar.xz", ".txz"]),
];
// How much of a file's start is held to be text.
const START: usize = 65536;

// A file's name as it is looked at: its last part in lower case, and that one's suffix.
struct Name {
    low: Vec<u8>,
    dot: usize,
}

impl Name {
    fn of(name: &Text) -> PyResult<Name> {
        let low = chars::lowered(files::name(name)?.as_ref());
        let dot = memchr::memrchr(b'.', &low).filter(|i| *i > 0 && i + 1 < low.len());
        let dot = dot.unwrap_or(low.len());
        Ok(Name { low, dot })
    }

    fn suffix(&self) -> &[u8] {
        &self.low[self.dot..]
    }

    fn ends(&self, any: &[&str]) -> bool {
        any.iter().any(|end| self.low.ends_with(end.as_bytes()))
    }
}

fn starts(data: &[u8], any: &[&[u8]]) -> bool {
    any.iter().any(|start| data.starts_with(start))
}

// Returns: Whether ``data`` starts like a WebP file.
fn is_webp(data: &[u8]) -> bool {
    data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP")
}

// Returns: Whether the start of a file whose name says so is text: no NUL in it, and UTF-8 (but for a character cut at
//   its end).
fn is_text(data: &[u8]) -> bool {
    let start = &data[..data.len().min(START)];
    !start.contains(&0)
        && std::str::from_utf8(start).map_or_else(|e| e.valid_up_to() >= START - 4, |_| true)
}

// Returns: Whether it is a tar archive that is not compressed.
fn plain_tar(name: &Name, data: &[u8]) -> bool {
    name.ends(&[".tar"]) && data.get(257..262) == Some(b"ustar")
}

// Returns: "pdf", "image", "text", "document", "sqlite" or "archive", "" for what is none of these.
fn kind(py: Python<'_>, name: &Name, data: &[u8]) -> PyResult<&'static str> {
    if data.starts_with(b"%PDF-") {
        return Ok("pdf");
    }
    let images: &[&[u8]] = &[b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"];
    if starts(data, images) || is_webp(data) {
        return Ok("image");
    }
    if data.starts_with(b"SQLite format 3\x00") {
        return Ok("sqlite");
    }
    if data.starts_with(ZIP) && DOCUMENTS.iter().any(|d| d.as_bytes() == name.suffix()) {
        return Ok("document");
    }
    let is_tar = plain_tar(name, data)
        || TARS
            .iter()
            .any(|(magic, names)| data.starts_with(magic) && name.ends(names));
    if data.starts_with(ZIP) && name.suffix() == b".zip" || is_tar {
        return Ok("archive");
    }
    let is_named = |low: &[u8]| {
        TEXT.iter().any(|end| low.ends_with(end.as_bytes()))
            || TEXT_NAMES.iter().any(|n| n.as_bytes() == low)
    };
    // (Keep both can turn README into README (1) and .env.example into .env (1).example.)
    let named = if chars::has(&name.low, " (") {
        let same = py.import("harness.record.same_name")?;
        let low: Text = same
            .call_method1("unnumbered", (Text::part(&name.low),))?
            .extract()?;
        is_named(low.as_ref())
    } else {
        is_named(&name.low)
    };
    Ok(if named && is_text(data) { "text" } else { "" })
}

// Returns: (what a file is called in a list, by its start ``data`` and its name; what family of files it is of): also one
//   that cannot be attached.
pub fn file_type(py: Python<'_>, name: &Text, data: &[u8]) -> PyResult<(Text, &'static str)> {
    let name = Name::of(name)?;
    let suffix = name.suffix();
    let is = |any: &[&str]| any.iter().any(|s| s.as_bytes() == suffix);
    let tar_or = |which: usize, plain: &'static str, tar: &'static str| {
        if name.ends(&TARS[which].1) {
            tar
        } else {
            plain
        }
    };
    // (Its suffix as a label.)
    let large = || {
        let end = std::str::from_utf8(suffix.get(1..).unwrap_or_default()).unwrap_or_default();
        end.to_uppercase()
    };
    let mut label = if data.starts_with(b"%PDF-") {
        "PDF".into()
    } else if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        "PNG".into()
    } else if data.starts_with(b"\xff\xd8\xff") {
        "JPEG".into()
    } else if starts(data, &[b"GIF87a", b"GIF89a"]) {
        "GIF".into()
    } else if is_webp(data) {
        "WEBP".into()
    } else if data.starts_with(ZIP) {
        if is(&[".3mf"]) || is(DOCUMENTS) {
            large()
        } else {
            "ZIP".into()
        }
    } else if data.starts_with(b"\x1f\x8b") {
        tar_or(0, "GZ", "TAR.GZ").into()
    } else if data.starts_with(b"BZh") {
        tar_or(1, "BZ2", "TAR.BZ2").into()
    } else if data.starts_with(b"\xfd7zXZ\x00") {
        tar_or(2, "XZ", "TAR.XZ").into()
    } else if plain_tar(&name, data) {
        // (Before what its first file holds is looked at.)
        "TAR".into()
    } else if chars::has(&data[..data.len().min(1024)].to_ascii_lowercase(), "<svg") {
        "SVG".into()
    } else {
        match kind(py, &name, data)? {
            "sqlite" => "SQLITE".into(),
            "text" if is(&[".yml"]) => "YAML".into(),
            "text" => large(),
            _ => String::new(),
        }
    };
    if label.is_empty() && name.ends(&[".tar"]) {
        label = "TAR".into();
    }
    if label.is_empty() && is(&[".step", ".stp", ".scad", ".fcstd"]) {
        label = large();
    }
    if label.is_empty() {
        label = large().chars().take(8).collect();
    }
    if label.is_empty() {
        label = "FILE".into();
    }
    let family = match &*label {
        "ZIP" | "TAR" | "TAR.GZ" | "TAR.BZ2" | "TAR.XZ" | "GZ" | "BZ2" | "XZ" => "archive",
        "PNG" | "JPEG" | "GIF" | "WEBP" | "SVG" => "image",
        "STEP" | "STP" | "SCAD" | "FCSTD" | "3MF" => "cad",
        "PY" | "JS" | "TS" | "HTML" | "CSS" | "YAML" => "code",
        "CSV" | "JSON" | "JSONL" | "SQLITE" => "data",
        "PDF" | "MD" | "TEX" | "TXT" | "DOC" | "DOCX" | "ODT" | "XLSX" | "XLS" => "document",
        _ => "other",
    };
    Ok((label.into(), family))
}

#[pymodule(name = "file_kinds")]
pub mod part {
    use super::*;

    // Returns: The suffixes of the text files that may be attached.
    #[pyfunction]
    fn text_suffixes() -> Vec<&'static str> {
        TEXT.to_vec()
    }

    // Returns: The kind file ``name`` with the bytes ``data`` is attached as ("" for none).
    #[pyfunction]
    fn kind_of(py: Python<'_>, name: Text, data: &[u8]) -> PyResult<&'static str> {
        kind(py, &Name::of(&name)?, data)
    }

    #[pyfunction]
    fn file_type(py: Python<'_>, name: Text, data: &[u8]) -> PyResult<(Text, &'static str)> {
        super::file_type(py, &name, data)
    }
}
