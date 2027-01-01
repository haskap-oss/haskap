// harness/platform/shared/native/src/ui/theme.rs
// Purpose: A described theme's answer from the model read and checked: the JSON in it, a theme's or a background's keys and
//   values, its shader as text, and its colours, made readable where a text is not and its graph colours told apart.
// Used by: harness/ui/theme_maker.py, through harness/platform/shared/native/src/lib.rs.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString};

use super::data::{Any, Dict, dict, string};
use super::words::{Sentences, say};
use crate::chars;
use crate::py::{self, Text};
use crate::pyre::{Lazy, Re};
use crate::subscription::soft;
use crate::sum::Sum;

// The names the page gives every shader (the noise functions of page/noise3D.glsl), which none may define again.
const NOISE: [&str; 4] = ["snoise", "mod289", "permute", "taylorInvSqrt"];
// A name's longest (characters).
const MAX_NAME: usize = 40;
// How many steps a colour takes on its way to black or white.
const STEPS: u32 = 20;
const TO_READ: f64 = 4.5;

// ---- colours

// A colour's red, green and blue, 0 to 255.
type Rgb = [u8; 3];
// Linear light, 0 to 1.
type Light = [f64; 3];

const BLACK: Rgb = [0; 3];
const WHITE: Rgb = [255; 3];

// Returns: What "#RRGGBB" ``text`` is.
fn rgb(text: &[u8]) -> Option<Rgb> {
    let mut out = BLACK;
    for (i, part) in out.iter_mut().enumerate() {
        let two = text.get(2 * i + 1..2 * i + 3)?;
        *part = u8::from_str_radix(std::str::from_utf8(two).ok()?, 16).ok()?;
    }
    Some(out)
}

fn hex(c: Rgb) -> Text {
    format!("#{:02X}{:02X}{:02X}", c[0], c[1], c[2]).into()
}

fn light(c: Rgb) -> Light {
    c.map(|part| {
        let x = f64::from(part) / 255.0;
        if x <= 0.04045 {
            x / 12.92
        } else {
            ((x + 0.055) / 1.055).powf(2.4)
        }
    })
}

fn luminance(c: Rgb) -> f64 {
    let [r, g, b] = light(c);
    0.2126 * r + 0.7152 * g + 0.0722 * b
}

// Returns: The WCAG 2.x contrast ratio of two colours.
fn contrast(a: Rgb, b: Rgb) -> f64 {
    let (a, b) = (luminance(a), luminance(b));
    (a.max(b) + 0.05) / (a.min(b) + 0.05)
}

// Returns: Colour ``a`` ``step`` of STEPS on its way to ``b``.
fn mix(a: Rgb, b: Rgb, step: u32) -> Rgb {
    let t = f64::from(step) / f64::from(STEPS);
    let part = |i: usize| {
        let (p, q) = (f64::from(a[i]), f64::from(b[i]));
        (p + (q - p) * t).round_ties_even() as u8
    };
    [part(0), part(1), part(2)]
}

// Returns: The text colour the page puts on ``accent`` (page/appearance_studio.js onAccent).
fn on_accent(accent: Rgb) -> Rgb {
    if luminance(accent) > 0.179 {
        [0x11; 3]
    } else {
        WHITE
    }
}

// Returns: ``fg`` moved toward black or white (whichever needs fewer steps) until it reads on every one of ``grounds``, or as it is
//   when neither ever does; None when it reads as it is.
fn readable(fg: Rgb, grounds: &[Rgb]) -> Option<Rgb> {
    let reads = |c: Rgb| grounds.iter().all(|g| contrast(c, *g) >= TO_READ);
    if reads(fg) {
        return None;
    }
    let to = |end: Rgb| (1..=STEPS).find(|step| reads(mix(fg, end, *step)));
    let at = |end: Rgb, step: u32| Some(mix(fg, end, step));
    match (to(BLACK), to(WHITE)) {
        (Some(dark), Some(white)) if white < dark => at(WHITE, white),
        (Some(dark), _) => at(BLACK, dark),
        (None, Some(white)) => at(WHITE, white),
        (None, None) => None,
    }
}

// How a colour is seen with no red cones and with no green ones (Vienot, Brettel and Mollon 1999, on linear light).
const BLIND: [[Light; 3]; 2] = [
    [
        [0.11238, 0.88762, 0.0],
        [0.11238, 0.88762, 0.0],
        [0.00401, -0.00401, 1.0],
    ],
    [
        [0.29275, 0.70725, 0.0],
        [0.29275, 0.70725, 0.0],
        [-0.02234, 0.02234, 1.0],
    ],
];

fn seen(by: &[Light; 3], c: Light) -> Light {
    by.map(|row| (0..3).map(|i| row[i] * c[i]).collect::<Sum>().total())
}

// Returns: How different two colours look: their distance in OKLab.
fn apart(a: Light, b: Light) -> f64 {
    let lab = |c: Light| {
        let [r, g, b] = c.map(|x| x.max(0.0));
        let [l, m, s] = [
            0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
            0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
            0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b,
        ]
        .map(|x| x.powf(1.0 / 3.0));
        [
            0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
        ]
    };
    let (a, b) = (lab(a), lab(b));
    let all: Sum = (0..3).map(|i| (a[i] - b[i]) * (a[i] - b[i])).collect();
    all.total().sqrt()
}

// How far apart two graph colours must look at least: to anyone, to red-green colour blind people, and an ordinary step's from those of
// the other ways (it is drawn fainter too, so it may be a quiet grey).
#[derive(Clone, Copy)]
struct Least {
    anyone: f64,
    blind: f64,
    step: f64,
}

// Returns: Whether graph colours ``colours`` (four states, three lines and, when it is there, an ordinary step's) are told apart: the
//   states from each other and the lines from each other, by anyone and with red-green colour blindness; and the states that colour a
//   card (all but the second, done, which is a mark on it) from the lines', whose cards have them too. (A state also has its mark and
//   word, so that need not hold with colour blindness.) The last needs only to look different from the other lines.
fn told_apart(colours: &[Rgb], least: Least) -> bool {
    let all: Vec<Light> = colours.iter().map(|c| light(*c)).collect();
    let (states, others) = all.split_at(all.len().min(4));
    let (lines, step) = others.split_at(others.len().min(3));
    let near = |one: &Light, limit: f64| lines.iter().any(|line| apart(*one, *line) < limit);
    if step.iter().any(|s| near(s, least.step)) {
        return false;
    }
    let on_card = states.iter().enumerate().filter(|(i, _)| *i != 1);
    if on_card.into_iter().any(|(_, s)| near(s, least.anyone)) {
        return false;
    }
    [states, lines].iter().all(|group| {
        group.iter().enumerate().all(|(i, a)| {
            group[i + 1..].iter().all(|b| {
                let blind = |by| apart(seen(by, *a), seen(by, *b)) >= least.blind;
                apart(*a, *b) >= least.anyone && BLIND.iter().all(blind)
            })
        })
    })
}

// ---- the answer

static FENCE: Lazy = Lazy::new(|| Re::new(r"```(?:json)?\s*(\{.*\})\s*```", "s"));
static COMMENT: Lazy = Lazy::new(|| Re::new(r"//[^\n]*|/\*.*?\*/", "s"));
static MAIN: Lazy = Lazy::new(|| Re::new(r"\bvoid\s+main\s*\(|\bmainImage\s*\(", ""));
static DIRECTIVE: Lazy = Lazy::new(|| Re::new(r"^\s*#\s*(version|extension|include)\b", "m"));
static TEXTURE: Lazy = Lazy::new(|| {
    let names = "sampler2D|samplerCube|texture2D|textureCube|texture";
    Re::new(&format!(r"\b({names})\s*[\(\w]"), "")
});
static MOUSE: Lazy = Lazy::new(|| Re::new("mouse|touch", "i"));
static DEFINES: Lazy = Lazy::new(|| {
    let names = NOISE.join("|");
    Re::new(&format!(r"\b(?:float|vec[234]|void)\s+({names})\s*\("), "")
});

// The keys and the values a theme may have, in order, as harness/ui/theme_maker.py has them.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Allowed {
    // Every scheme's colours, and those of graphs, all or none of a scheme's.
    colors: Vec<String>,
    graph: Vec<String>,
    // Each setting that is one of a list, with the list ("background" last: the ready-made ones).
    choices: Vec<(String, Vec<String>)>,
    weights: Vec<i64>,
    // Least's.
    apart: (f64, f64, f64),
}

// A scheme's colours, by their names, in order: each as its text and what it is.
struct Palette(Vec<(String, Text, Rgb)>);

impl Palette {
    fn of(&self, key: &str) -> Rgb {
        let found = self.0.iter().find(|(k, ..)| k == key);
        found.map_or(BLACK, |x| x.2)
    }

    fn text(&self, key: &str) -> Text {
        let found = self.0.iter().find(|(k, ..)| k == key);
        found.map(|x| x.1.clone()).unwrap_or_default()
    }

    fn put(&mut self, key: &str, c: Rgb) {
        if let Some(one) = self.0.iter_mut().find(|(k, ..)| k == key) {
            (one.1, one.2) = (hex(c), c);
        }
    }

    fn has(&self, key: &str) -> bool {
        self.0.iter().any(|(k, ..)| k == key)
    }
}

// Reads the model's answers, and says what is wrong with one in the person's language.
#[pyclass(frozen)]
struct Themes {
    said: Py<Sentences>,
    allowed: Allowed,
}

fn refused(why: Any<'_>) -> PyErr {
    let class = why.py().import("harness.ui.theme_maker");
    let class = class.and_then(|m| m.getattr("ThemeError"));
    class
        .and_then(|c| c.call1((why,)))
        .map_or_else(|e| e, PyErr::from_value)
}

// Refuses an answer, saying the sentence named.
macro_rules! refuse {
    ($self:ident, $py:expr, $name:literal $(, $key:ident = $value:expr)* $(,)?) => {
        return Err(refused(say!($self.all(), $py, $name $(, $key = $value)*)?))
    };
}

// Returns: The keys of ``doc`` that are not in ``known``, sorted.
fn unknown<'a>(doc: &Dict<'_>, known: impl Fn(&Text) -> bool + 'a) -> PyResult<Vec<Text>> {
    let mut out = Vec::new();
    for key in doc.keys() {
        let key = string(&key)?;
        if !known(&key) {
            out.push(key);
        }
    }
    out.sort();
    Ok(out)
}

fn listed(all: &[impl AsRef<[u8]>]) -> Text {
    let all: Vec<&[u8]> = all.iter().map(AsRef::as_ref).collect();
    Text::part(&all.join(&b", "[..]))
}

// Returns: ``doc[key]``, which was seen to be there.
fn held<'py>(doc: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    doc.as_any().get_item(key)
}

fn text_of(value: &Any<'_>) -> Option<Text> {
    value.cast::<PyString>().ok()?.extract().ok()
}

fn is_control(c: u32) -> bool {
    c < 32 || c == 127
}

impl Themes {
    fn all(&self) -> &Sentences {
        self.said.get()
    }

    // Returns: The JSON object in the model's answer: the whole answer, or the one object inside a code fence or prose around it.
    // Errors: ThemeError when there is none.
    fn object<'py>(&self, py: Python<'py>, answer: &Text) -> PyResult<Dict<'py>> {
        let text = Text::part(chars::strip(answer.as_ref()));
        let fenced = FENCE.search(&soft(&text)).and_then(|m| m.group(1));
        let raw = text.as_ref();
        let text = if let Some((start, end)) = fenced {
            &raw[start..end]
        } else if raw.starts_with(b"{") {
            raw
        } else {
            let start = raw.iter().position(|b| *b == b'{');
            let end = raw.iter().rposition(|b| *b == b'}');
            match (start, end) {
                (Some(start), Some(end)) if end > start => &raw[start..=end],
                _ => b"",
            }
        };
        let doc = match py::loads(Text::part(text).into_pyobject(py)?.as_any()) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => refuse!(self, py, "not_json"),
            doc => doc?,
        };
        match doc.cast_into() {
            Ok(doc) => Ok(doc),
            Err(_) => refuse!(self, py, "not_one"),
        }
    }

    // Returns: ``text`` as a background shader the page may compile: stripped, plain characters only (tabs and new lines allowed), with
    //   a main function and no directive, texture or mouse. Its length is never refused.
    // Errors: ThemeError naming the first thing that is not allowed.
    fn shader<'py>(&self, text: &Any<'py>) -> PyResult<Text> {
        let py = text.py();
        let text = text_of(text).filter(|t| !chars::strip(t.as_ref()).is_empty());
        let Some(text) = text else {
            refuse!(self, py, "shader_no_text");
        };
        let ends = chars::one_of("\n\r ");
        let src = Text::part(chars::rstrip(chars::lstrip(text.as_ref(), &ends), &ends));
        let mut all = src.as_ref().iter().map(|b| u32::from(*b));
        if all.any(|c| is_control(c) && !matches!(c, 9 | 10 | 13)) {
            refuse!(self, py, "shader_control");
        }
        let code = COMMENT.swap(&soft(&src), "");
        if !MAIN.is_in(&code) {
            refuse!(self, py, "shader_no_main");
        }
        if DIRECTIVE.is_in(&code) {
            refuse!(self, py, "shader_directive");
        }
        if TEXTURE.is_in(&code) {
            refuse!(self, py, "shader_texture");
        }
        if MOUSE.is_in(&code) {
            refuse!(self, py, "shader_mouse");
        }
        let defined: Vec<String> = DEFINES
            .all(&code)
            .iter()
            .map(|m| m.text(1).to_owned())
            .collect();
        if let Some(name) = NOISE.iter().find(|name| defined.iter().any(|d| d == *name)) {
            refuse!(self, py, "shader_defines", name = *name);
        }
        Ok(src)
    }

    // Returns: ``doc`` (the model's background object) as (its name, its shader); ``other`` names it when the model did not.
    // Errors: ThemeError naming the first thing that is not allowed.
    fn background<'py>(&self, doc: &Dict<'py>, other: &Text) -> PyResult<(Text, Text)> {
        let py = doc.py();
        let extra = unknown(doc, |key| key.is("name") || key.is("shader"))?;
        if !extra.is_empty() {
            refuse!(self, py, "background_extra", keys = listed(&extra));
        }
        let Some(shader) = doc.get_item("shader")? else {
            refuse!(self, py, "background_no_shader");
        };
        let name = match doc.get_item("name")? {
            Some(name) => text_of(&name).unwrap_or_default(),
            None => other.clone(),
        };
        let name = chars::flat(name.as_ref());
        let is_odd = chars::len(&name) > MAX_NAME || name.iter().any(|b| is_control((*b).into()));
        if name.is_empty() || is_odd {
            refuse!(self, py, "background_name");
        }
        Ok((Text::part(&name), self.shader(&shader)?))
    }

    // Returns: The colours of scheme ``scheme`` of theme ``doc``.
    // Errors: ThemeError naming the first thing that is not allowed.
    fn palette(&self, doc: &Dict<'_>, scheme: &str) -> PyResult<Palette> {
        let py = doc.py();
        let (colors, graph) = (&self.allowed.colors, &self.allowed.graph);
        let all = || colors.iter().chain(graph);
        let given = held(doc, scheme)?;
        let given = given.cast::<PyDict>().ok();
        // (The graph colours all or none: the page picks them for a theme without.)
        let is_right = |given: &&Dict<'_>| -> PyResult<bool> {
            let none_else = unknown(given, |key| all().any(|k| key.is(k)))?.is_empty();
            let n = given.len();
            let mut has = true;
            for key in colors {
                has &= given.contains(key)?;
            }
            Ok(none_else && has && (n == colors.len() || n == colors.len() + graph.len()))
        };
        let Some(given) = given.filter(|g| is_right(g).unwrap_or(false)) else {
            let keys = listed(&all().collect::<Vec<_>>());
            refuse!(self, py, "colours_keys", scheme = scheme, keys = keys);
        };
        let mut out = Palette(Vec::new());
        for (key, value) in given {
            let text = text_of(&value).unwrap_or_default();
            // (One that ends in a new line is one, as Python's "$" has it.)
            let raw = text.as_ref().strip_suffix(b"\n").unwrap_or(text.as_ref());
            let digits = raw.strip_prefix(b"#").unwrap_or_default();
            let is_hex = digits.len() == 6 && digits.iter().all(u8::is_ascii_hexdigit);
            let Some(c) = rgb(raw).filter(|_| is_hex) else {
                refuse!(self, py, "colour_hex", scheme = scheme, key = key);
            };
            let upper = Text::part(&text.as_ref().to_ascii_uppercase());
            out.0.push((string(&key)?.seen().into_owned(), upper, c));
        }
        out.0
            .sort_by_key(|(key, ..)| all().position(|k| k == key).unwrap_or(usize::MAX));
        Ok(out)
    }

    // Makes the colours ``p`` of the scheme said as ``label`` readable: every text at 4.5 to 1 on what it is on, and the graph's told
    //   apart (or none, and the page picks them).
    // Returns: What was changed, each in the person's language.
    fn readable<'py>(&self, p: &mut Palette, label: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
        let py = label.py();
        let least = self.least();
        let mut told = Vec::new();
        let (background, panel) = (p.of("background"), p.of("panel"));
        for (key, name) in [("ink", "fixed_text"), ("dim", "fixed_dim")] {
            let grounds = [background, panel];
            let grounds = if key == "ink" {
                &grounds[..]
            } else {
                &grounds[..1]
            };
            if let Some(c) = readable(p.of(key), grounds) {
                let (old, new) = (p.text(key), hex(c));
                told.push(say!(
                    self.all(),
                    py,
                    name,
                    scheme = label,
                    old = old,
                    new = new
                )?);
                p.put(key, c);
            }
        }
        let accent = p.of("accent");
        let reads =
            |c: Rgb| contrast(c, background) >= TO_READ && contrast(on_accent(c), c) >= TO_READ;
        if !reads(accent) {
            let ends = if luminance(background) > 0.4 {
                [BLACK, WHITE]
            } else {
                [WHITE, BLACK]
            };
            let on_the_way = (1..=STEPS).flat_map(|step| ends.map(|end| mix(accent, end, step)));
            let old = p.text("accent");
            if let Some(c) = on_the_way.into_iter().find(|c| reads(*c)) {
                p.put("accent", c);
            }
            let new = p.text("accent");
            told.push(say!(
                self.all(),
                py,
                "fixed_accent",
                scheme = label,
                old = old,
                new = new
            )?);
        }
        let graph = &self.allowed.graph;
        let Some((step, others)) = graph.split_last().filter(|_| p.has(&graph[0])) else {
            return Ok(told);
        };
        for key in graph {
            if let Some(c) = readable(p.of(key), &[background, panel]) {
                p.put(key, c);
            }
        }
        let colours = |p: &Palette| graph.iter().map(|k| p.of(k)).collect::<Vec<_>>();
        let now = colours(p);
        if told_apart(&now[..others.len()], least) && !told_apart(&now, least) {
            let (old, dim) = (p.text(step), p.of("dim"));
            match readable(dim, &[background, panel]) {
                Some(c) => p.put(step, c),
                None => {
                    let text = p.text("dim");
                    p.put(step, dim);
                    if let Some(one) = p.0.iter_mut().find(|(k, ..)| k == step) {
                        one.1 = text;
                    }
                }
            }
            let new = p.text(step);
            told.push(say!(
                self.all(),
                py,
                "fixed_step",
                scheme = label,
                old = old,
                new = new
            )?);
        }
        if !told_apart(&colours(p), least) {
            p.0.retain(|(key, ..)| !graph.contains(key));
            told.push(say!(self.all(), py, "fixed_alike", scheme = label)?);
        }
        Ok(told)
    }

    fn least(&self) -> Least {
        let (anyone, blind, step) = self.allowed.apart;
        Least {
            anyone,
            blind,
            step,
        }
    }
}

// Returns: Colour "#RRGGBB" ``text``. Errors: ValueError for one that is none.
fn colour(text: &str) -> PyResult<Rgb> {
    rgb(text.as_bytes()).ok_or_else(|| PyValueError::new_err("no colour"))
}

#[pymethods]
impl Themes {
    #[new]
    fn new(said: Py<Sentences>, allowed: Allowed) -> Self {
        Themes { said, allowed }
    }

    // Returns: Whether the answer is a background alone: a shader and perhaps its name, none of a theme's keys. Errors: ThemeError
    //   when it is no JSON object.
    fn is_background(&self, py: Python<'_>, answer: Text) -> PyResult<bool> {
        let doc = self.object(py, &answer)?;
        let extra = unknown(&doc, |key| key.is("name") || key.is("shader"))?;
        Ok(doc.contains("shader")? && extra.is_empty())
    }

    // Returns: The background the answer is, alone: {name, source}. Errors: ThemeError naming the first thing that is not allowed.
    #[pyo3(name = "background")]
    fn background_alone<'py>(&self, py: Python<'py>, answer: Text) -> PyResult<Dict<'py>> {
        let (name, source) = self.background(&self.object(py, &answer)?, &Text::default())?;
        Ok(dict!(py, {"name" => name, "source" => source}))
    }

    #[pyo3(name = "shader_text")]
    fn shader_text(&self, text: &Any<'_>) -> PyResult<Text> {
        self.shader(text)
    }

    // Returns: (theme, fixed) of the answer: {name, colors: {light, dark}, style, text, background}, and what was changed for its
    //   colours to be readable. The background is {effect} for a ready-made one or {effect: "shader", name, source} for one written
    //   for the theme. ``fonts``: the ids of the fonts it may name.
    // Errors: ThemeError naming the first thing that is not allowed.
    fn theme<'py>(
        &self,
        py: Python<'py>,
        answer: Text,
        fonts: Vec<String>,
    ) -> PyResult<(Dict<'py>, Vec<Any<'py>>)> {
        let doc = self.object(py, &answer)?;
        let others = [
            "name",
            "light",
            "dark",
            "body_font",
            "heading_font",
            "heading_weight",
        ];
        let choices = || self.allowed.choices.iter().map(|(key, _)| key.as_str());
        let required = || others.into_iter().chain(choices());
        let mut missing = Vec::new();
        for key in required() {
            if !doc.contains(key)? {
                missing.push(key);
            }
        }
        if !missing.is_empty() {
            missing.sort_unstable();
            refuse!(self, py, "left_out", keys = listed(&missing));
        }
        let extra = unknown(&doc, |key| required().any(|k| key.is(k)))?;
        if !extra.is_empty() {
            refuse!(self, py, "extra", keys = listed(&extra));
        }
        let name = text_of(&held(&doc, "name")?).unwrap_or_default();
        let name = Text::part(chars::strip(name.as_ref()));
        if name.is_empty() || chars::len(name.as_ref()) > MAX_NAME {
            refuse!(self, py, "name");
        }
        let mut light = self.palette(&doc, "light")?;
        let mut dark = self.palette(&doc, "dark")?;
        if luminance(light.of("background")) < 0.35 {
            refuse!(self, py, "light_is_dark");
        }
        if luminance(dark.of("background")) > 0.2 {
            refuse!(self, py, "dark_is_light");
        }
        let background = held(&doc, "background")?;
        let background = background.cast::<PyDict>().ok();
        for (key, allowed) in &self.allowed.choices {
            if key == "background" && background.is_some() {
                continue;
            }
            let value = held(&doc, key)?;
            let given = text_of(&value).unwrap_or_default();
            if !allowed.iter().any(|a| given.is(a)) {
                let (value, choices) = (value.repr()?, listed(allowed));
                refuse!(
                    self,
                    py,
                    "choice",
                    key = key,
                    value = value,
                    choices = choices
                );
            }
        }
        for key in ["body_font", "heading_font"] {
            let value = held(&doc, key)?;
            let given = text_of(&value).unwrap_or_default();
            if !fonts.iter().any(|f| given.is(f)) {
                let key = key.replace('_', " ");
                refuse!(self, py, "font", key = key, value = value.repr()?);
            }
        }
        let weight = held(&doc, "heading_weight")?;
        let mut is_weight = false;
        for one in &self.allowed.weights {
            is_weight |= weight.eq(one)?;
        }
        if !is_weight || weight.is_instance_of::<PyBool>() {
            refuse!(self, py, "weight");
        }
        let behind = PyDict::new(py);
        if let Some(own) = background {
            let (name, source) = self.background(own, &name)?;
            behind.set_item("effect", "shader")?;
            behind.set_item("name", name)?;
            behind.set_item("source", source)?;
        } else {
            behind.set_item("effect", held(&doc, "background")?)?;
        }
        let mut fixed = self.readable(&mut light, &say!(self.all(), py, "light")?)?;
        fixed.extend(self.readable(&mut dark, &say!(self.all(), py, "dark")?)?);
        let colours = |p: Palette| -> PyResult<Dict<'py>> {
            let out = PyDict::new(py);
            for (key, text, _) in p.0 {
                out.set_item(key, text)?;
            }
            Ok(out)
        };
        let theme = dict!(py, {
            "name" => name,
            "colors" => dict!(py, {"light" => colours(light)?, "dark" => colours(dark)?}),
            "style" => dict!(py, {
                "material" => held(&doc, "material")?,
                "corners" => held(&doc, "corners")?,
                "borders" => held(&doc, "borders")?,
                "shadows" => held(&doc, "shadows")?,
            }),
            "text" => dict!(py, {
                "bodyFont" => held(&doc, "body_font")?,
                "displayFont" => held(&doc, "heading_font")?,
                "displayWeight" => weight,
                "density" => held(&doc, "density")?,
            }),
            "material" => PyDict::new(py),
            "background" => behind,
        });
        Ok((theme, fixed))
    }

    // Returns: Whether the graph colours ``colours``, in their order (an ordinary step's may be left out), are told apart.
    #[pyo3(name = "told_apart")]
    fn are_told_apart(&self, colours: Vec<String>) -> PyResult<bool> {
        let colours: Vec<Rgb> = colours.iter().map(|c| colour(c)).collect::<PyResult<_>>()?;
        Ok(told_apart(&colours, self.least()))
    }
}

// What harness/ui/theme_maker.py calls.
#[pymodule(name = "theme_maker")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Themes;

    #[pyfunction]
    fn contrast(a: &str, b: &str) -> PyResult<f64> {
        Ok(super::contrast(colour(a)?, colour(b)?))
    }

    // Returns: The text colour the page puts on ``accent``.
    #[pyfunction]
    fn on_accent(accent: &str) -> PyResult<Text> {
        Ok(hex(super::on_accent(colour(accent)?)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_pattern_is_one_that_is_read() {
        for (re, text) in [
            (&FENCE, "```json {} ```"),
            (&COMMENT, "/* a */"),
            (&MAIN, "void main()"),
            (&DIRECTIVE, " #version"),
            (&TEXTURE, "texture("),
            (&MOUSE, "Mouse"),
            (&DEFINES, "vec3 permute("),
        ] {
            assert!(re.is_in(text), "{text}");
        }
    }

    #[test]
    fn a_text_that_cannot_be_read_goes_the_shorter_way() {
        let (grey, white) = ([0x99; 3], [WHITE]);
        let moved = readable(grey, &white).expect("it does not read");
        assert!(contrast(moved, WHITE) >= TO_READ && moved[0] < grey[0]);
        assert!(readable(BLACK, &white).is_none());
    }
}
