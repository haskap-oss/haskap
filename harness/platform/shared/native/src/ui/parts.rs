// harness/platform/shared/native/src/ui/parts.rs
// Purpose: A JSON answer with a mark of each of its parts, and what of a later answer is new to the browser that has
//   the one before: only that is sent of a long conversation that goes on.
// Used by: ui/kept.rs. The page puts the parts together (harness/ui/index.html, withParts).

use std::ops::Range;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::hash::Marks;
use crate::py::Text;
use crate::{data, val};

// The smallest dict or list, in bytes of JSON, whose own parts are told apart.
const SMALLEST: usize = 1024;

// A value of an answer: its mark, where it is in the answer's bytes, and the parts of a large one.
pub struct Part {
    pub mark: u128,
    at: Range<usize>,
    of: Of,
}

enum Of {
    // Looked at as a whole.
    One,
    // Each name's mark, where its JSON is, and its value.
    Dict(Vec<(u128, Range<usize>, Part)>),
    List(Vec<Part>),
}

// Where in an answer the time it was made is, a name a level: it alone makes no answer another one.
type Clock<'a> = Option<&'a [String]>;

impl Part {
    // Returns: How many parts are held for it, itself with them.
    pub fn many(&self) -> usize {
        1 + match &self.of {
            Of::One => 0,
            Of::Dict(all) => all.iter().map(|(.., p)| p.many()).sum(),
            Of::List(all) => all.iter().map(Part::many).sum(),
        }
    }
}

struct Writer<'a> {
    out: Vec<u8>,
    marks: &'a Marks,
}

// Returns: ``answer`` as json.dumps(answer, default=str) writes it, but no space after a "," or ":", and its parts.
// Errors: ValueError for a dict with a name that is no text; RecursionError for one nested too deep.
pub fn written(
    answer: &Bound<'_, PyAny>,
    clock: Clock<'_>,
    marks: &Marks,
) -> PyResult<(Vec<u8>, Part)> {
    let mut to = Writer {
        out: Vec::new(),
        marks,
    };
    let part = to.write(answer, clock, 0)?;
    Ok((to.out, part))
}

impl Writer<'_> {
    fn write(&mut self, any: &Bound<'_, PyAny>, clock: Clock<'_>, deep: usize) -> PyResult<Part> {
        let start = self.out.len();
        let (mark, of) = if let Ok(d) = any.cast::<PyDict>() {
            self.dict(d, clock, data::below(deep)?)?
        } else if let Ok(l) = any.cast::<PyList>() {
            self.list(l.iter(), data::below(deep)?)?
        } else if let Ok(t) = any.cast::<PyTuple>() {
            self.list(t.iter(), data::below(deep)?)?
        } else {
            self.one(any)?;
            (self.marks.of(&self.out[start..]), Of::One)
        };
        let at = start..self.out.len();
        let of = if at.len() < SMALLEST { Of::One } else { of };
        Ok(Part { mark, at, of })
    }

    fn one(&mut self, any: &Bound<'_, PyAny>) -> PyResult<()> {
        if any.is_none() {
            self.out.extend(b"null");
        } else if let Ok(s) = any.cast::<PyString>() {
            self.text(s)?;
        } else if let Ok(b) = any.cast::<PyBool>() {
            self.out
                .extend(if b.is_true() { "true" } else { "false" }.bytes());
        } else if any.is_instance_of::<PyInt>() {
            match any.extract::<i64>() {
                Ok(i) => self.out.extend(i.to_string().bytes()),
                Err(_) => self.out.extend(val::int_text(any)?.bytes()),
            }
        } else if let Ok(f) = any.cast::<PyFloat>() {
            self.out
                .extend(val::dumps(&val::Val::Float(f.value()), val::PLAIN));
        } else {
            self.text(&any.str()?)?;
        }
        Ok(())
    }

    fn text(&mut self, s: &Bound<'_, PyString>) -> PyResult<()> {
        match s.to_str() {
            Ok(sound) => val::quoted(&mut self.out, sound.as_bytes(), true),
            Err(_) => val::quoted(&mut self.out, s.extract::<Text>()?.as_ref(), true),
        }
        Ok(())
    }

    fn list<'py>(
        &mut self,
        all: impl Iterator<Item = Bound<'py, PyAny>>,
        deep: usize,
    ) -> PyResult<(u128, Of)> {
        let mut parts = Vec::new();
        self.out.push(b'[');
        for (i, v) in all.enumerate() {
            if i > 0 {
                self.out.push(b',');
            }
            parts.push(self.write(&v, None, deep)?);
        }
        self.out.push(b']');
        let marks: Vec<u128> = parts.iter().map(|p| p.mark).collect();
        Ok((self.marks.of((0_u8, marks)), Of::List(parts)))
    }

    fn dict(
        &mut self,
        all: &Bound<'_, PyDict>,
        clock: Clock<'_>,
        deep: usize,
    ) -> PyResult<(u128, Of)> {
        let (mut parts, mut marks) = (Vec::new(), Vec::new());
        let (mut whole, clock) = (false, clock.and_then(<[String]>::split_first));
        self.out.push(b'{');
        for (i, (k, v)) in all.iter().enumerate() {
            if i > 0 {
                self.out.push(b',');
            }
            let start = self.out.len();
            let name = k.cast::<PyString>();
            self.text(name.map_err(|_| PyValueError::new_err("a name that is no text"))?)?;
            let at = start..self.out.len();
            // (The page cannot give an object a part of this name.)
            whole |= &self.out[at.clone()] == b"\"__proto__\"";
            self.out.push(b':');
            let clock = clock
                .filter(|(name, _)| data::is(&k, name))
                .map(|(_, rest)| rest);
            let (name, part) = (
                self.marks.of(&self.out[at.clone()]),
                self.write(&v, clock, deep)?,
            );
            marks.push((name, if clock == Some(&[]) { 0 } else { part.mark }));
            parts.push((name, at, part));
        }
        self.out.push(b'}');
        let of = if whole { Of::One } else { Of::Dict(parts) };
        Ok((self.marks.of((1_u8, marks)), of))
    }
}

// Adds to ``out`` what makes ``new``, a part of answer ``body``, of ``old``, which the browser has. One of:
//   [0, value]                the value itself
//   [1, [[name, part], ...]]  the object with these parts of it made anew
//   [2, from, many, [...]]    the list with these values in the place of ``many`` from ``from`` on
//   [3, [[index, part], ...]] the list with these parts of it made anew
pub fn changed(out: &mut Vec<u8>, old: &Part, new: &Part, body: &[u8], clock: Clock<'_>) {
    let start = out.len();
    let raw = |part: &Range<usize>| &body[part.clone()];
    let comma = |out: &mut Vec<u8>, first: &mut bool| {
        if !std::mem::take(first) {
            out.push(b',');
        }
    };
    let mut first = true;
    match (&old.of, &new.of) {
        (Of::Dict(a), Of::Dict(b)) if a.iter().map(|x| x.0).eq(b.iter().map(|x| x.0)) => {
            let clock = clock.and_then(<[String]>::split_first);
            out.extend(b"[1,[");
            for ((_, _, was), (_, name, now)) in a.iter().zip(b) {
                let quoted = clock.map(|(name, _)| val::dumps(&val::Val::str(name), val::PLAIN));
                let clock = clock
                    .filter(|_| quoted.as_deref() == Some(raw(name)))
                    .map(|(_, rest)| rest);
                if was.mark == now.mark && clock.is_none() {
                    continue;
                }
                comma(out, &mut first);
                out.push(b'[');
                out.extend(raw(name));
                out.push(b',');
                changed(out, was, now, body, clock);
                out.push(b']');
            }
            out.extend(b"]]");
        }
        (Of::List(a), Of::List(b)) if a.len() == b.len() => {
            out.extend(b"[3,[");
            for (i, (was, now)) in a
                .iter()
                .zip(b)
                .enumerate()
                .filter(|(_, (a, b))| a.mark != b.mark)
            {
                comma(out, &mut first);
                out.extend(format!("[{i},").bytes());
                changed(out, was, now, body, None);
                out.push(b']');
            }
            out.extend(b"]]");
        }
        (Of::List(a), Of::List(b)) => {
            let same = |x: &(&Part, &Part)| x.0.mark == x.1.mark;
            let from = a.iter().zip(b).take_while(same).count();
            let end = a[from..]
                .iter()
                .rev()
                .zip(b[from..].iter().rev())
                .take_while(same)
                .count();
            out.extend(format!("[2,{from},{},[", a.len() - from - end).bytes());
            for part in &b[from..b.len() - end] {
                comma(out, &mut first);
                out.extend(raw(&part.at));
            }
            out.extend(b"]]");
        }
        _ => {
            out.extend(b"[0,");
            out.extend(raw(&new.at));
            out.push(b']');
        }
    }
    if out.len() - start > new.at.len() + 4 {
        out.truncate(start);
        out.extend(b"[0,");
        out.extend(raw(&new.at));
        out.push(b']');
    }
}
