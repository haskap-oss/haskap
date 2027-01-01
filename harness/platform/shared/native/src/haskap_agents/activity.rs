// harness/platform/shared/native/src/haskap_agents/activity.rs
// Purpose: What a conversation's agents did, call by call, for its page: its record (activity.jsonl) is read once and
//   then only what was added, of each line only where it is and whose it is are held, and what the page shows is
//   read from there.
// Used by: lib.rs (harness/haskap_agents/activity.py, whose header says what the record has).

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::Arc;
use std::time::SystemTime;

use crate::py::Text;
use crate::record::kept::Kept;
use crate::record::tail::{Id, number};
use crate::val::{self, Key, Val, same};
use crate::{chars, files};

// How much of the bytes before where the record was read to is held, to tell one that grew from one written anew.
const END: usize = 256;
// How many bytes of calls that held a secret are held of one record as they are shown, by what their lines take.
const CLEANED: usize = 1 << 20;

// What a line says.
enum Says {
    // A turn began: who, name, t0.
    Turn(Val, Val, Val),
    // A call ended: its id, its t0.
    Act(Val, Val),
    // A turn ended: t1, state.
    End(Val, Val),
}

struct Line {
    at: u64,
    long: usize,
    turn: Text,
    says: Says,
    // Whether it was gone over for secrets since it was read, and held none.
    sound: bool,
    // What it says without the secrets it held, where it is held.
    clean: Option<Arc<val::Dict>>,
}

impl Line {
    // Returns: What the ``long`` bytes ``text`` at ``at`` of the record say, None for what says nothing of a turn.
    fn of(text: &[u8], at: u64) -> Option<Line> {
        let mut d = parsed(text)?;
        let turn = match val::get(&d, "turn") {
            Some(Val::Str(t)) => t.clone(),
            other => val::word(other).ok()?,
        };
        if turn.is_empty() {
            return None;
        }
        let e = d.shift_remove(&Key(b"e"))?;
        let mut take = |name: &str| d.swap_remove(&Key(name.as_bytes())).unwrap_or_default();
        let says = if e.is("turn") {
            Says::Turn(take("who"), take("name"), take("t0"))
        } else if e.is("act") {
            Says::Act(take("id"), take("t0"))
        } else if e.is("end") {
            Says::End(take("t1"), take("state"))
        } else {
            return None;
        };
        let long = text.len();
        Some(Line {
            at,
            long,
            turn,
            says,
            sound: false,
            clean: None,
        })
    }
}

// Returns: The object ``text`` holds, None for what is none (a line that cannot be read is that line's trouble only).
fn parsed(text: &[u8]) -> Option<val::Dict> {
    let sound = String::from_utf8_lossy(text);
    match val::parse(sound.as_bytes()) {
        Ok(Val::Dict(d)) => Some(d),
        _ => None,
    }
}

// Runs ``each`` with every line of ``text``, which is at ``at`` of the record, and where that line is.
fn each_line(text: &[u8], at: u64, mut each: impl FnMut(&[u8], u64)) {
    let mut from = 0;
    for part in chars::split(text, b'\n') {
        // (Python ends a line at some other characters, too.)
        if part.iter().all(|b| (0x20..0x7f).contains(b)) {
            each(part, at + from);
        } else {
            for line in chars::lines(part) {
                let in_part = line.as_ptr() as u64 - part.as_ptr() as u64;
                each(line, at + from + in_part);
            }
        }
        from += part.len() as u64 + 1;
    }
}

// What is held of a conversation's record.
#[derive(Default)]
pub struct Record {
    // Which reading of it this is: another number for one read anew.
    made: u64,
    file: Option<Id>,
    changed: Option<SystemTime>,
    size: u64,
    // The end of its last whole line, and the bytes just before that.
    at: u64,
    end: Vec<u8>,
    lines: Vec<Line>,
    // A last line that has no newline yet.
    rest: Vec<Line>,
}

// A turn of the record, and which of the lines are its calls; no state for one that did not end.
#[derive(Clone)]
struct Turn<'a> {
    who: &'a Val,
    name: &'a Val,
    t0: &'a Val,
    t1: &'a Val,
    state: Option<&'a Val>,
    acts: Vec<&'a Line>,
}

// A turn as the page shows it.
pub struct Shown {
    pub id: Text,
    pub who: Val,
    pub name: Val,
    pub t0: Val,
    pub t1: Val,
    pub state: Val,
    pub acts: Vec<Act>,
}

// A call, where its line is, and whether it is known to hold no secret (any more).
pub struct Act {
    pub says: val::Dict,
    pub at: u64,
    pub sound: bool,
}

fn whole(file: &mut File, from: u64, most: u64) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    file.seek(SeekFrom::Start(from))?;
    file.take(most).read_to_end(&mut data)?;
    Ok(data)
}

impl Record {
    // Reads what is new in the record open as ``file``, of which the last ``most`` bytes count. Errors: ``file``'s.
    fn read(&mut self, file: &mut File, most: u64) -> io::Result<()> {
        let now = file.metadata()?;
        let (id, changed, size) = (Some(number(&now)), now.modified().ok(), now.len());
        let grew = self.file == id && size >= self.size;
        if grew && size == self.size && changed == self.changed && changed.is_some() {
            return Ok(());
        }
        let back = self.at - self.end.len() as u64;
        let first = size.saturating_sub(most);
        let mut data = Vec::new();
        // (One of the same size and another time was written over: it is read whole again, as is one that grew by more
        // than what counts.)
        let mut anew = !grew || size == self.size || back < first;
        if !anew {
            data = whole(file, back, size - back)?;
            anew = !data.starts_with(&self.end);
        }
        let (mut from, mut new) = (back, self.end.len());
        if anew {
            *self = Record {
                made: self.made + 1,
                ..Record::default()
            };
            data = whole(file, first, most)?;
            (from, new) = (first, 0);
            // (The first line may be cut.)
            if first > 0 {
                new = memchr::memchr(b'\n', &data).map_or(0, |i| i + 1);
            }
        }
        let last = memchr::memrchr(b'\n', &data).map_or(new, |i| (i + 1).max(new));
        let take = |to: &mut Vec<Line>, part: std::ops::Range<usize>| {
            let at = from + part.start as u64;
            each_line(&data[part], at, |line, at| to.extend(Line::of(line, at)));
        };
        self.rest.clear();
        take(&mut self.lines, new..last);
        take(&mut self.rest, last..data.len());
        (self.file, self.changed, self.size) = (id, changed, from + data.len() as u64);
        self.at = from + last as u64;
        self.end = data[last.saturating_sub(END)..last].to_vec();
        // What the record has grown past counts no more: a line whose newline before it is out of it.
        let out = self.size.saturating_sub(most);
        if out > 0 {
            self.lines.retain(|line| line.at > out);
        }
        Ok(())
    }

    fn every(&self) -> impl DoubleEndedIterator<Item = &Line> {
        self.lines.iter().chain(&self.rest)
    }

    fn weight(&self) -> usize {
        // (As values, a line takes some five times what it does as text.)
        self.lines.len() * (size_of::<Line>() + 48) + 5 * self.cleaned()
    }

    // Returns: How many bytes the lines take whose calls are held as they are shown.
    fn cleaned(&self) -> usize {
        let held = self.lines.iter().filter(|line| line.clean.is_some());
        held.map(|line| line.long).sum()
    }

    // Returns: The last ``most`` turns (0: all) that did something, oldest first, those in ``running`` left out.
    fn turns(&self, running: &HashSet<Text>, most: usize) -> Vec<(&Text, Turn<'_>)> {
        static NONE: Val = Val::None;
        let mut by: HashMap<&Text, Turn<'_>> = HashMap::new();
        let mut order: Vec<&Text> = Vec::new();
        for line in self.every().filter(|l| !running.contains(&l.turn)) {
            match &line.says {
                Says::Turn(who, name, t0) => {
                    let turn = Turn {
                        who,
                        name,
                        t0,
                        t1: &NONE,
                        state: None,
                        acts: Vec::new(),
                    };
                    by.insert(&line.turn, turn);
                    order.push(&line.turn);
                }
                Says::Act(id, _) => {
                    if let Some(turn) = by.get_mut(&line.turn) {
                        let other =
                            |was: &&Line| !matches!(&was.says, Says::Act(i, _) if same(i, id));
                        turn.acts.retain(other);
                        turn.acts.push(line);
                    }
                }
                Says::End(t1, state) => {
                    if let Some(turn) = by.get_mut(&line.turn) {
                        (turn.t1, turn.state) = (t1, Some(state));
                    }
                }
            }
        }
        order.retain(|id| by.get(id).is_some_and(|t| !t.acts.is_empty()));
        if most > 0 {
            order.drain(..order.len().saturating_sub(most));
        }
        let turn = |id| Some((id, by.get(id)?.clone()));
        order.into_iter().filter_map(turn).collect()
    }
}

// Returns: The call that line ``line`` of ``file`` has, None where it is another now. ``rules``: those for secrets; a line says
//   which it was cleaned by.
fn act(file: &mut File, line: &Line, rules: &str) -> Option<Act> {
    let text = whole(file, line.at, line.long as u64).ok()?;
    let mut says = parsed(&text)?;
    says.shift_remove(&Key(b"e"))?;
    let by = says.shift_remove(&Key(b"rules"));
    Some(Act {
        says,
        at: line.at,
        sound: line.sound || by.is_some_and(|by| by.is(rules)),
    })
}

// What a call began at, for the order of a turn's calls.
fn began(line: &Line) -> f64 {
    match &line.says {
        Says::Act(_, t0) => t0.number().unwrap_or(0.0),
        _ => 0.0,
    }
}

// The records looked at last: of 8 conversations, and no more than 4 MB of what is held of them.
static RECORDS: Kept<Record> = Kept::within(8, 4 << 20);

// Runs ``see`` with the record ``path`` as it is now, of which the last ``bytes`` count.
// Returns: What it gives, None where the record cannot be read.
fn with<T>(
    py: pyo3::Python<'_>,
    path: &Path,
    bytes: u64,
    see: impl FnOnce(&mut Record, &mut File) -> T + Send,
) -> Option<T>
where
    T: Send,
{
    let one = RECORDS.of(py, path);
    let (got, weight) = py.detach(|| {
        let mut record = one.lock().unwrap_or_else(|e| e.into_inner());
        let read = files::open(path).and_then(|mut file| {
            if !file.metadata()?.is_file() {
                return Err(io::ErrorKind::InvalidInput.into());
            }
            record.read(&mut file, bytes)?;
            Ok(file)
        });
        let got = match read {
            Ok(mut file) => Some(see(&mut record, &mut file)),
            Err(_) => {
                *record = Record {
                    made: record.made + 1,
                    ..Record::default()
                };
                None
            }
        };
        (got, record.weight())
    });
    RECORDS.weighs(py, path, weight);
    got
}

#[pyo3::pymodule(name = "activity")]
pub mod part {
    use std::collections::{HashMap, HashSet};
    use std::path::PathBuf;
    use std::sync::Arc;

    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyList};

    use crate::data::dict;
    use crate::py::Text;
    use crate::record::redaction::Redactor;
    use crate::val::{self, Names, Val};

    // Returns: The turns of record ``path`` (of which the last ``bytes`` count) as the page shows them, oldest first: the
    //   last ``turns`` that did something (0: all of them), those with an id in ``running`` left out. A call that waits
    //   for a yes nobody can give any more (its id is not in ``waiting``) was not answered. Each is cleaned by ``clean``
    //   where the record does not say that it was by the same rules.
    #[pyfunction]
    fn turns<'py>(
        py: Python<'py>,
        path: PathBuf,
        bytes: u64,
        turns: usize,
        running: HashSet<Text>,
        waiting: HashSet<Text>,
        clean: &Redactor,
    ) -> PyResult<Bound<'py, PyList>> {
        let rules = clean.rules();
        let shown = super::with(py, &path, bytes, |record, file| {
            let mut out = Vec::new();
            for (id, mut turn) in record.turns(&running, turns) {
                turn.acts.sort_by(|a, b| {
                    let (a, b) = (super::began(a), super::began(b));
                    a.partial_cmp(&b).unwrap_or(std::cmp::Ordering::Equal)
                });
                let state = match turn.state {
                    // (It never ended here: Haskap was stopped.)
                    None => Val::str("stopped"),
                    Some(s) if s.is("working") => Val::str("stopped"),
                    Some(s) if s.truthy() => s.clone(),
                    Some(_) => Val::str("done"),
                };
                let mut acts = Vec::new();
                for line in &turn.acts {
                    let held = line.clean.as_ref().map(|clean| super::Act {
                        says: val::Dict::clone(clean),
                        at: line.at,
                        sound: true,
                    });
                    let Some(mut read) = held.or_else(|| super::act(file, line, rules)) else {
                        continue;
                    };
                    let act = &mut read.says;
                    let asks = val::get(act, "state").is_some_and(|s| s.is("waiting"));
                    let still = |id: &Val| matches!(id, Val::Str(id) if waiting.contains(id));
                    if asks && !val::get(act, "id").is_some_and(still) {
                        act.insert("state".into(), Val::str("stopped"));
                        act.insert("meta".into(), Val::str("not answered"));
                    }
                    acts.push(read);
                }
                let or = |v: &Val| if v.truthy() { v.clone() } else { Val::str("") };
                out.push(super::Shown {
                    id: id.clone(),
                    who: or(turn.who),
                    name: or(turn.name),
                    t0: turn.t0.clone(),
                    t1: turn.t1.clone(),
                    state,
                    acts,
                });
            }
            (out, record.made)
        });
        let (out, mut names) = (PyList::empty(py), Names::default());
        let (shown, made) = shown.unwrap_or_default();
        let (mut sound, mut cleaned) = (HashSet::new(), HashMap::new());
        for turn in shown {
            let acts = PyList::empty(py);
            for act in turn.acts {
                let mut says = names.python(py, &Val::Dict(act.says))?;
                if !act.sound {
                    let new = clean.free_text(&says)?;
                    if new.eq(&says)? {
                        sound.insert(act.at);
                    } else if let Val::Dict(new) = new.extract()? {
                        cleaned.insert(act.at, Arc::new(new));
                    }
                    says = new;
                }
                acts.append(says)?;
            }
            out.append(dict!(py, {
                "id" => turn.id, "who" => turn.who, "name" => turn.name, "t0" => turn.t0, "t1" => turn.t1,
                "state" => turn.state, "actions" => acts,
            }))?;
        }
        if !(sound.is_empty() && cleaned.is_empty()) {
            super::with(py, &path, bytes, |record, _| {
                let same = record.made == made;
                let mut room = super::CLEANED.saturating_sub(record.cleaned());
                for line in record.lines.iter_mut().rev().filter(|_| same) {
                    line.sound |= sound.contains(&line.at);
                    let Some(new) = cleaned.remove(&line.at) else {
                        continue;
                    };
                    if line.long <= room {
                        room -= line.long;
                        line.clean = Some(new);
                    }
                }
            });
        }
        Ok(out)
    }

    // Returns: Call ``id`` as record ``path`` (of which the last ``bytes`` count) has it last, or None.
    #[pyfunction]
    fn last(
        py: Python<'_>,
        path: PathBuf,
        bytes: u64,
        id: Text,
    ) -> PyResult<Option<Bound<'_, PyDict>>> {
        let id = Val::Str(id);
        let got = super::with(py, &path, bytes, |record, file| {
            let is = |line: &&super::Line| matches!(&line.says, super::Says::Act(i, _) if *i == id);
            let line = record.every().rev().find(is)?;
            super::act(file, line, "")
        });
        got.flatten()
            .map(|act| crate::val::as_dict(py, &act.says))
            .transpose()
    }
}
