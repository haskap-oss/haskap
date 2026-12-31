// harness/platform/shared/native/src/entries/packed.rs
// Purpose: The archives a pinned download holds, opened to be read as they come, however large they are once
//   decompressed: a gzip, xz, bzip2 or zstd file (gzip in Rust, the others by Python's own decompressors), an archive
//   that is a member of a zip, and the data archive of a Debian package, whose control files and scripts are never read.
// Used by: entries/unpack.rs.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Take};
use std::path::{Path, PathBuf};

use flate2::bufread::GzDecoder;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use super::archive::{Held, Opening, damaged};
use crate::disk::refused_at;

// How an archive is compressed.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Packing {
    Plain,
    Gzip,
    Xz,
    Bzip2,
    Zstd,
}

impl Packing {
    // Returns: How archive ``name`` says it is compressed (its last ending), gzip when it says none of these.
    pub fn named(name: &str) -> Self {
        let ends = |end: &str| name.ends_with(end);
        if ends("xz") {
            Packing::Xz
        } else if ends("bz2") {
            Packing::Bzip2
        } else if ends("zst") {
            Packing::Zstd
        } else {
            Packing::Gzip
        }
    }

    // Returns: How the file at ``path`` is compressed, by its first bytes.
    pub fn of(path: &Path) -> io::Result<Self> {
        let mut head = Vec::new();
        File::open(path)?.take(6).read_to_end(&mut head)?;
        let kinds: [(&[u8], Packing); 4] = [
            (b"\x1f\x8b", Packing::Gzip),
            (b"\xfd7zXZ\0", Packing::Xz),
            (b"BZh", Packing::Bzip2),
            (b"\x28\xb5\x2f\xfd", Packing::Zstd),
        ];
        let of = kinds.iter().find(|(start, _)| head.starts_with(start));
        Ok(of.map_or(Packing::Plain, |(_, kind)| *kind))
    }
}

// Where the compressed bytes are: a part of a file (the whole of it, or a package's member), or a member of a zip.
#[derive(Clone)]
pub enum Place {
    File { path: PathBuf, from: u64, long: u64 },
    Zipped { path: PathBuf, member: String },
}

impl Place {
    pub fn whole(path: &Path) -> Self {
        Place::File {
            path: path.into(),
            from: 0,
            long: u64::MAX,
        }
    }
}

fn part(path: &Path, from: u64, long: u64) -> io::Result<Take<File>> {
    let mut file = File::open(path)?;
    file.seek(SeekFrom::Start(from))?;
    Ok(file.take(long))
}

// A part of a file, for Python's decompressors to read.
#[pyclass]
struct Part(Take<File>);

#[pymethods]
impl Part {
    #[pyo3(signature = (many = -1))]
    fn read<'py>(&mut self, py: Python<'py>, many: i64) -> PyResult<Bound<'py, PyBytes>> {
        let most = u64::try_from(many).unwrap_or(u64::MAX);
        let mut out = Vec::new();
        py.detach(|| (&mut self.0).take(most).read_to_end(&mut out))
            .map_err(|e| crate::files::unnamed(py, &e))?;
        Ok(PyBytes::new(py, &out))
    }

    fn close(&self) {}
}

// What a gzip file holds: its members one after the other, zeros after the last left out, as Python's gzip reads it.
struct Gunzip<R: BufRead> {
    // None once all is read.
    now: Option<GzDecoder<R>>,
}

impl<R: BufRead> Read for Gunzip<R> {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        while let Some(member) = &mut self.now {
            match member.read(into) {
                Ok(0) if !into.is_empty() => {}
                other => return other,
            }
            let Some(member) = self.now.take() else {
                break;
            };
            let mut rest = member.into_inner();
            loop {
                let held = rest.fill_buf()?;
                let zeros = held.iter().take_while(|b| **b == 0).count();
                if held.is_empty() {
                    return Ok(0);
                }
                let all = zeros == held.len();
                rest.consume(zeros);
                if !all {
                    break;
                }
            }
            self.now = Some(GzDecoder::new(rest));
        }
        Ok(0)
    }
}

// Returns: What the gzip file at ``path`` holds, to be read.
pub fn gunzip(path: &Path, from: u64, long: u64) -> io::Result<impl Read + Send + use<>> {
    let held = BufReader::with_capacity(128 * 1024, part(path, from, long)?);
    Ok(Gunzip {
        now: Some(GzDecoder::new(held)),
    })
}

fn python_file<'py>(py: Python<'py>, at: &Place) -> PyResult<Bound<'py, PyAny>> {
    match at {
        Place::File { path, from, long } => {
            let part = part(path, *from, *long).map_err(|e| refused_at(&e, path))?;
            Ok(Bound::new(py, Part(part))?.into_any())
        }
        Place::Zipped { path, member } => {
            let zip = py.import("zipfile")?.getattr("ZipFile")?;
            let zip = zip.call1((path.as_os_str(),))?;
            let own = zip.call_method1("getinfo", (member,))?;
            let kind = own.getattr("external_attr")?.extract::<u32>()? >> 28;
            if own.call_method0("is_dir")?.is_truthy()? || ![0, 0o10].contains(&kind) {
                return Err(damaged("it is not a plain file"));
            }
            zip.call_method1("open", (own,))
        }
    }
}

fn open(at: &Place, packing: Packing) -> PyResult<Held> {
    if let (Place::File { path, from, long }, Packing::Gzip | Packing::Plain) = (at, packing) {
        let made: io::Result<Box<dyn Read + Send + Sync>> = match packing {
            Packing::Gzip => gunzip(path, *from, *long).map(|r| Box::new(r) as _),
            _ => part(path, *from, *long).map(|r| Box::new(r) as _),
        };
        return made.map(Held::own).map_err(|e| refused_at(&e, path));
    }
    Python::attach(|py| {
        let file = python_file(py, at)?;
        let read = PyDict::new(py);
        read.set_item("mode", "rb")?;
        let made = match packing {
            Packing::Plain => file,
            Packing::Gzip => {
                read.set_item("fileobj", file)?;
                py.import("gzip")?
                    .getattr("GzipFile")?
                    .call((), Some(&read))?
            }
            Packing::Xz => py.import("lzma")?.getattr("LZMAFile")?.call1((file,))?,
            Packing::Bzip2 => py.import("bz2")?.getattr("BZ2File")?.call1((file,))?,
            Packing::Zstd => py
                .import("zstandard")?
                .call_method0("ZstdDecompressor")?
                .call_method1("stream_reader", (file,))?,
        };
        Ok(Held::python(&made))
    })
}

// Returns: How to open what is at ``at``, compressed as ``packing`` says, from its start. ``most``: how many bytes a
//   zstd one may decompress to, and what is said of one that is longer.
pub fn opening(at: Place, packing: Packing, most: (u64, String)) -> Opening {
    Box::new(move || {
        let held = open(&at, packing)?;
        Ok(match packing {
            Packing::Zstd => held.at_most(most.0, most.1.clone()),
            _ => held,
        })
    })
}

// Returns: Where the data archive of the Debian package at ``path`` is and how it is compressed, or what is wrong with
//   the package. (A .deb is an ar archive.)
pub fn package_data(path: &Path) -> io::Result<Result<(Place, Packing), &'static str>> {
    let mut file = File::open(path)?;
    let mut head = [0; 60];
    let mut at = 8;
    if !filled(&mut file, &mut head[..8])? || &head[..8] != b"!<arch>\n" {
        return Ok(Err("is not a Debian package"));
    }
    loop {
        file.seek(SeekFrom::Start(at))?;
        if !filled(&mut file, &mut head)? {
            return Ok(Err("holds no data archive"));
        }
        let text = |of: &[u8]| String::from_utf8_lossy(of).trim().to_owned();
        let name = text(&head[..16]);
        let Ok(long) = text(&head[48..58]).parse::<u64>() else {
            return Ok(Err("has a damaged member header"));
        };
        let packing = match name.trim_end_matches('/') {
            "data.tar" => Some(Packing::Plain),
            "data.tar.gz" => Some(Packing::Gzip),
            "data.tar.xz" => Some(Packing::Xz),
            "data.tar.zst" => Some(Packing::Zstd),
            _ => None,
        };
        if let Some(packing) = packing {
            let (path, from) = (path.to_path_buf(), at + 60);
            return Ok(Ok((Place::File { path, from, long }, packing)));
        }
        at = at.saturating_add(60 + long + long % 2);
    }
}

// Fills ``into`` from ``file``. Returns: Whether there was enough.
fn filled(file: &mut File, into: &mut [u8]) -> io::Result<bool> {
    match file.read_exact(into) {
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => Ok(false),
        other => other.map(|()| true),
    }
}
