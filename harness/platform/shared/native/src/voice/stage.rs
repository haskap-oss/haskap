// harness/platform/shared/native/src/voice/stage.rs
// Purpose: The words Haskap puts on a voice call's stage, checked: anchors (never coordinates), ink actions, cue
//   marks in its speech, and a deck's Markdown outline.
// Used by: harness/voice/stage.py, whose header says what an anchor names.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::pyre::{Halves, Lazy, Re, is_space, len, lower, strip};

const SHAPES: [&str; 6] = ["circle", "box", "underline", "arrow", "point", "label"];
const REGIONS: [&str; 10] = [
    "top",
    "bottom",
    "left",
    "right",
    "center",
    "top-left",
    "top-right",
    "bottom-left",
    "bottom-right",
    "title",
];
const EMBEDS: [&str; 3] = ["plan", "change", "run"];

macro_rules! patterns {
    ($($name:ident = $pattern:expr, $flags:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| Re::new($pattern, $flags));)*
    };
}

patterns! {
    ANCHOR = &format!(
        concat!(
            r"node:[\w.-]{{1,60}}|lines:(?:[\w./-]{{1,200}}:)?\d{{1,6}}-\d{{1,6}}",
            r"|line:(?:[\w./-]{{1,200}}:)?\d{{1,6}}|file:[\w./-]{{1,200}}|source:\d{{1,2}}",
            r"|block:\d{{1,3}}|region:(?:{})|slide:\d{{1,2}}"
        ),
        REGIONS.join("|")
    ), "";
    CUE = r"\[\[\s*([^\[\]]{1,300}?)\s*\]\]", "";
    DRAW = r"^draw\s+", "i";
    SLIDE = r"slide\s+(\d{1,2})", "i";
    INK = concat!(
        r"(\w+)\s+(?:from\s+)?(\S+)(?:\s+to\s+(\S+))?",
        r#"(?:\s+(?:labell?ed\s+|saying\s+)?["'“‘](.{1,80}?)["'”’])?"#
    ), "i";
    SPACES = r"[ \t]{2,}", "";
    SPACE_BEFORE_MARK = r" +([.,!?;:])", "";
    TITLE = r"^#\s+\S", "";
    HEADING = r"^##\s+\S", "";
    CUT = r"^\s*---\s*\Z", "";
    EMBED = r"\[\[\s*embed\s+(\w+)(?:\s+(\w+))?\s*\]\]", "i";
}

// Why the stage does not take something Haskap gave.
enum Wrong {
    Anchor(String),
    Said(String),
}

impl Wrong {
    fn told(self, py: Python<'_>, halves: Halves) -> PyResult<PyErr> {
        let words = match self {
            Wrong::Said(words) => words,
            Wrong::Anchor(text) => {
                let shown = halves.back(py, &text)?.repr()?.to_string();
                format!(
                    "{shown} is not an anchor: name a plan node (node:gitleaks or node:2), lines of the \
                     change (lines:12-18 or lines:<file>:12-18), a file of the change (file:<path>), a source \
                     of the Sources card (source:3), a block of the deliverable shown (block:3), a region \
                     (region:{}) or a slide (slide:3); never coordinates",
                    REGIONS.join("|")
                )
            }
        };
        Ok(PyValueError::new_err(words))
    }
}

fn anchor(text: &str) -> Result<String, Wrong> {
    let text = strip(text);
    match ANCHOR.whole(text) {
        Some(_) => Ok(text.into()),
        None => Err(Wrong::Anchor(text.into())),
    }
}

// An ink action.
struct Ink {
    shape: String,
    at: String,
    label: String,
    // Where an arrow goes.
    to: Option<String>,
}

// Returns: An ink action, checked. Errors: A shape it does not draw, a bad anchor, an arrow with no ``to``, a label
//   with no words.
fn ink(shape: &str, at: &str, to: &str, label: &str) -> Result<Ink, Wrong> {
    let shape = lower(strip(shape));
    if !SHAPES.contains(&shape.as_str()) {
        return Err(Wrong::Said(format!("draw one of: {}", SHAPES.join(", "))));
    }
    let at = anchor(at)?;
    let label: String = strip(label).chars().take(80).collect();
    let mut arrow = None;
    if shape == "arrow" {
        if to.is_empty() {
            let why = "an arrow goes from an anchor to another (to)";
            return Err(Wrong::Said(why.into()));
        }
        arrow = Some(anchor(to)?);
    }
    if shape == "label" && label.is_empty() {
        return Err(Wrong::Said("a label needs its words".into()));
    }
    Ok(Ink {
        shape,
        at,
        label,
        to: arrow,
    })
}

enum Cue {
    Slide(usize),
    Clear,
    Ink(Ink),
}

// Returns: The cue a mark's words give, or None for words that are not one: "slide 3", "clear", "point node:x",
//   "circle node:x", "box lines:3-9", "underline lines:12-18", "label node:x 'words'", "arrow [from] node:a to
//   node:b ['words']", each also after "draw".
fn cue(words: &str) -> Option<Cue> {
    let words = DRAW.swap(strip(words), "");
    if let Some(m) = SLIDE.whole(&words) {
        return Some(Cue::Slide(crate::checks::whole(m.text(1))));
    }
    if words.eq_ignore_ascii_case("clear") {
        return Some(Cue::Clear);
    }
    let m = INK.whole(&words)?;
    let ink = ink(m.text(1), m.text(2), m.text(3), m.text(4));
    ink.ok().map(Cue::Ink)
}

// Returns: ``text`` without its cue marks (what is said and what the chat keeps).
fn without_cues(text: &str) -> String {
    let text = SPACES.swap(&CUE.swap(text, " "), " ");
    strip(&SPACE_BEFORE_MARK.put(&text, |m| m.text(1).into())).into()
}

// Returns: ``text`` cut at its cue marks; each part's cues fire when its words start to be said. Marks that are not
//   cues are dropped.
fn split_cues(text: &str) -> Vec<(Vec<Cue>, &str)> {
    let (mut out, mut pending, mut at) = (vec![], vec![], 0);
    for m in CUE.all(text) {
        let (start, end) = m.span();
        let words = &text[at..start];
        if !strip(words).is_empty() {
            out.push((std::mem::take(&mut pending), words));
        }
        pending.extend(cue(m.text(1)));
        at = end;
    }
    let rest = &text[at..];
    if !strip(rest).is_empty() || !pending.is_empty() {
        out.push((pending, rest));
    }
    out
}

// Returns: The kinds an embed in ``form`` shows: "" a simple diagram (the gist); "card" a picture of the real chat
//   card, made once when the deck is shown (the detail); "graph" the plan's real graph, as vector.
fn embeds(form: &str) -> Option<&'static [&'static str]> {
    match form {
        "" | "card" => Some(&EMBEDS),
        "graph" => Some(&EMBEDS[..1]),
        _ => None,
    }
}

// Errors: An embed in a slide's ``text`` that names nothing a slide can show.
fn check_embeds(text: &str) -> Result<(), String> {
    for m in EMBED.all(text) {
        let (kind, form) = (lower(m.text(1)), lower(m.text(2)));
        if !EMBEDS.contains(&kind.as_str()) {
            return Err(format!("a slide embeds one of: {}", EMBEDS.join(", ")));
        }
        let Some(kinds) = embeds(&form) else {
            return Err(format!(
                "[[embed {kind}]] is the simple diagram, [[embed {kind} card]] the real card; \
                 [[embed plan graph]] the plan's graph"
            ));
        };
        if !kinds.contains(&kind.as_str()) {
            return Err("only the plan has a graph: [[embed plan graph]]".into());
        }
    }
    Ok(())
}

struct Slide {
    markdown: String,
    notes: String,
}

// Returns: The title and the slides of a Markdown outline: a "# Title" line, then slides, each starting with a
//   "## heading" line or after a "---" line; a slide's lines starting "Note:" are its speaker notes; "[[embed
//   plan]]" (or change, run) puts that item of the chat in the slide as a simple diagram, "[[embed plan card]]" as a
//   picture of its real card, "[[embed plan graph]]" as the plan's graph.
// Errors: No title or slide, more slides than ``most``, or a slide too long.
fn deck(markdown: &str, most: i64) -> Result<(String, Vec<Slide>), String> {
    let text = markdown.replace("\r\n", "\n");
    let has_words = |lines: &[&str]| lines.iter().any(|l| !strip(l).is_empty());
    let (mut title, mut slides) = (String::new(), vec![]);
    let mut open: Option<Vec<&str>> = None;
    for line in text.split('\n') {
        if title.is_empty() && TITLE.is_in(line) {
            title = strip(line.trim_start_matches('#'))
                .chars()
                .take(120)
                .collect();
            continue;
        }
        let cut = CUT.is_in(line);
        if (cut || HEADING.is_in(line))
            && let Some(done) = open.take_if(|open| has_words(open))
        {
            slides.push(done);
            open = Some(vec![]);
        }
        if cut {
            open = Some(vec![]);
        } else if open.is_some() || !strip(line).is_empty() {
            open.get_or_insert_default().push(line);
        }
    }
    slides.extend(open.filter(|open| has_words(open)));
    if title.is_empty() {
        return Err("a deck starts with its title: a line '# Title'".into());
    }
    if slides.is_empty() {
        return Err("a deck has at least one slide ('## heading' and its lines)".into());
    }
    if slides.len() as i64 > most {
        return Err(format!(
            "a deck has at most {most} slides (this one has {}): keep it short",
            slides.len()
        ));
    }
    let mut out = vec![];
    for lines in slides {
        let is_note = |l: &&str| lower(l.trim_start_matches(is_space)).starts_with("note:");
        let (notes, body): (Vec<&str>, Vec<&str>) = lines.into_iter().partition(is_note);
        let body = body.join("\n");
        let body = strip(&body);
        if len(body) > 900 {
            let why = "each slide holds at most about 900 characters: a slide is a few short lines";
            return Err(why.into());
        }
        check_embeds(body)?;
        let notes = notes
            .iter()
            .map(|n| strip(n.split_once(':').map_or("", |n| n.1)));
        let notes = notes.collect::<Vec<_>>().join(" ");
        out.push(Slide {
            markdown: body.into(),
            notes: notes.chars().take(600).collect(),
        });
    }
    Ok((title, out))
}

// What harness/voice/stage.py calls.
#[pymodule(name = "voice_stage")]
pub mod part {
    use super::*;

    // Returns: ``ink`` as {"shape", "at", "label", "to" (arrow)}, after what ``out`` has.
    fn told_ink<'py>(
        out: Bound<'py, PyDict>,
        halves: Halves,
        ink: Ink,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = out.py();
        out.set_item("shape", ink.shape)?;
        out.set_item("at", halves.back(py, &ink.at)?)?;
        out.set_item("label", halves.back(py, &ink.label)?)?;
        if let Some(to) = ink.to {
            out.set_item("to", halves.back(py, &to)?)?;
        }
        Ok(out)
    }

    // Returns: ``cue`` as {"do": "slide", "slide"}, {"do": "clear"} or {"do": "ink", ...}.
    fn told_cue<'py>(py: Python<'py>, halves: Halves, cue: Cue) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        match cue {
            Cue::Slide(number) => {
                out.set_item("do", "slide")?;
                out.set_item("slide", number)?;
            }
            Cue::Clear => out.set_item("do", "clear")?,
            Cue::Ink(ink) => {
                out.set_item("do", "ink")?;
                return told_ink(out, halves, ink);
            }
        }
        Ok(out)
    }

    #[pyfunction]
    fn anchor<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([text])?;
        match super::anchor(&read) {
            Ok(anchor) => halves.back(text.py(), &anchor),
            Err(wrong) => Err(wrong.told(text.py(), halves)?),
        }
    }

    #[pyfunction]
    fn ink<'py>(
        shape: &Bound<'py, PyAny>,
        at: &Bound<'py, PyAny>,
        to: &Bound<'py, PyAny>,
        label: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = shape.py();
        let (halves, [shape, at, to, label]) = Halves::of([shape, at, to, label])?;
        match super::ink(&shape, &at, &to, &label) {
            Ok(ink) => told_ink(PyDict::new(py), halves, ink),
            Err(wrong) => Err(wrong.told(py, halves)?),
        }
    }

    #[pyfunction]
    fn cue<'py>(words: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let (halves, [read]) = Halves::of([words])?;
        let cue = super::cue(&read);
        cue.map(|cue| told_cue(words.py(), halves, cue)).transpose()
    }

    #[pyfunction]
    fn has_mark(text: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(CUE.is_in(&Halves::of([text])?.1[0]))
    }

    #[pyfunction]
    fn strip_cues<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([text])?;
        halves.back(text.py(), &without_cues(&read))
    }

    type Part<'py> = (Vec<Bound<'py, PyDict>>, Bound<'py, PyAny>);

    #[pyfunction]
    fn split_cues<'py>(text: &Bound<'py, PyAny>) -> PyResult<Vec<Part<'py>>> {
        let py = text.py();
        let (halves, [read]) = Halves::of([text])?;
        let parts = super::split_cues(&read).into_iter().map(|(cues, words)| {
            let cues = cues.into_iter().map(|cue| told_cue(py, halves, cue));
            Ok((cues.collect::<PyResult<_>>()?, halves.back(py, words)?))
        });
        parts.collect()
    }

    // Returns: The deck as {"title", "slides": [{"markdown", "notes"}], "markdown"}.
    #[pyfunction]
    fn deck<'py>(markdown: &Bound<'py, PyAny>, most: i64) -> PyResult<Bound<'py, PyDict>> {
        let py = markdown.py();
        let (halves, [read]) = Halves::of([markdown])?;
        let made = super::deck(&read, most).map_err(PyValueError::new_err)?;
        let (title, slides) = made;
        let mut whole = format!("# {title}\n\n");
        let told = PyList::empty(py);
        for (i, slide) in slides.iter().enumerate() {
            if i > 0 {
                whole.push_str("\n\n---\n\n");
            }
            whole.push_str(&slide.markdown);
            if !slide.notes.is_empty() {
                whole.push_str(&format!("\n\nNote: {}", slide.notes));
            }
            let one = PyDict::new(py);
            one.set_item("markdown", halves.back(py, &slide.markdown)?)?;
            one.set_item("notes", halves.back(py, &slide.notes)?)?;
            told.append(one)?;
        }
        let out = PyDict::new(py);
        out.set_item("title", halves.back(py, &title)?)?;
        out.set_item("slides", told)?;
        out.set_item("markdown", halves.back(py, &whole)?)?;
        Ok(out)
    }
}
