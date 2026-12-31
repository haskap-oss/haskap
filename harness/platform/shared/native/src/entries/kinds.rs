// harness/platform/shared/native/src/entries/kinds.rs
// Purpose: One registry of output kinds: what each is, which store carries it, who may make it, and
//   what the run-time check of a file a step says it made decides. The file itself is opened by
//   harness/entries/kinds.py, with Python's own readers.
//
//   One vocabulary for what work hands on: the built-in workflows' artifacts, then the generic kinds
//   agent steps and catalog entries add (files, document, data, review findings, scanner findings,
//   images, audio, video, PDFs, slide decks, games, 3D, a CAD model). Compatibility is by kind,
//   never by label (satisfies). No model, network or SDK is involved.
// Used by: harness/entries/kinds.py, through harness/platform/shared/native/src/lib.rs.

use indexmap::IndexMap;
use serde::Serialize;

// One artifact kind.
#[derive(Debug, Clone, Serialize)]
pub struct Kind {
    id: &'static str,
    name: &'static str,
    // Its carrier, an existing store only:
    //   candidate  files in the candidate commit (identity: commit and tree);
    //   record     JSON under the run's loop/artifacts, with its sha256;
    //   evidence   what Haskap itself produced (measurements, check results, rendered views),
    //              bound to the commit and tree it is about;
    //   task       the checked task.
    carrier: &'static str,
    // Who may make it: "agent" (an agent step may declare it as an output), "workflow" (only a
    // built-in workflow makes it), "haskap" (only a Haskap check makes it; an agent can never supply
    // it) or "task".
    produced_by: &'static str,
    description: &'static str,
    // The file formats it accepts (extensions without the dot); empty: any file.
    formats: &'static [&'static str],
    // How it is shown and followed, all data rather than workflow identity. Empty media means Files
    // only; a kind in a registered viewer format is viewable without new UI code.
    media: &'static str,
    // part | drawing | text-range | none
    anchor: &'static str,
    live: bool,
    // The kind it is made from.
    from_: &'static str,
    follows: bool,
    element_map: &'static str,
    // The shared reviewer a writing step's kind asks for ("code": the code review).
    reviewer: &'static str,
}

// What a kind that says nothing more is.
const KIND: Kind = Kind {
    id: "",
    name: "",
    carrier: "",
    produced_by: "",
    description: "",
    formats: &[],
    media: "",
    anchor: "none",
    live: false,
    from_: "",
    follows: false,
    element_map: "",
    reviewer: "",
};

// Every kind: the built-in workflows' artifacts first, then those agent steps and catalog entries add.
const KINDS: &[Kind] = &[
    Kind {
        id: "task",
        name: "Checked task",
        carrier: "task",
        produced_by: "task",
        description: "The task as Haskap checked it: description, definition of done and protected inputs.",
        media: "text/markdown",
        anchor: "text-range",
        ..KIND
    },
    Kind {
        id: "plan",
        name: "Plan",
        carrier: "record",
        produced_by: "workflow",
        description: "Approaches with trade-offs, risks and the sources each relies on.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "acceptance-tests",
        name: "Acceptance tests",
        carrier: "candidate",
        produced_by: "workflow",
        description: "The acceptance contract and behavioural tests.",
        live: true,
        reviewer: "code",
        ..KIND
    },
    Kind {
        id: "candidate",
        name: "Candidate",
        carrier: "candidate",
        produced_by: "agent",
        description: "A committed candidate change, one per builder.",
        live: true,
        reviewer: "code",
        ..KIND
    },
    Kind {
        id: "browser-results",
        name: "Browser results",
        carrier: "evidence",
        produced_by: "haskap",
        description: "What browser acceptance asserted on the running application, with Haskap's reproduction of failures.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "visual-findings",
        name: "Appearance findings (advisory)",
        carrier: "evidence",
        produced_by: "haskap",
        description: "Layout, readability and appearance problems at each screen size.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "verdict",
        name: "Review decision",
        carrier: "evidence",
        produced_by: "haskap",
        description: "Each reviewer's verdict and the decision made from them.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "revision",
        name: "Revision instructions",
        carrier: "record",
        produced_by: "haskap",
        description: "What the next round must change.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "report",
        name: "Sourced report",
        carrier: "record",
        produced_by: "workflow",
        description: "Questions with the verified claims that answer them (each with its source and quotation), interpretation and uncertainty labelled apart, and what is still unresolved.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "preregistration",
        name: "Preregistration",
        carrier: "record",
        produced_by: "workflow",
        description: "Hypotheses with what would falsify them, the primary metric, datasets with their sha256, the protocol, seeds and analysis plan, frozen before any measurement.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "measurements",
        name: "Measurements",
        carrier: "evidence",
        produced_by: "haskap",
        description: "Raw outputs, metrics, seeds, environment identity and the code version of every run, failed and negative ones included.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "analysis",
        name: "Analysis",
        carrier: "record",
        produced_by: "workflow",
        description: "Confirmatory results for the preregistered hypotheses and exploratory results, labelled apart.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "assessment",
        name: "Reproduction assessment",
        carrier: "record",
        produced_by: "workflow",
        description: "Each claim reproduced, not reproduced or not run, with measurements and deviations.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "evaluator",
        name: "Fixed evaluator",
        carrier: "task",
        produced_by: "task",
        description: "A command, its metric and direction and the files it needs, with their sha256: what measures every candidate, protected from them.",
        ..KIND
    },
    Kind {
        id: "comparison",
        name: "Comparison",
        carrier: "evidence",
        produced_by: "haskap",
        description: "The baseline and every candidate with scores and spread, verified or not, and why each was kept or rejected.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "milestones",
        name: "Milestones",
        carrier: "record",
        produced_by: "workflow",
        description: "The approved scope in increments, each with its requirements and the evidence that verified it.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "scores",
        name: "Scores",
        carrier: "evidence",
        produced_by: "haskap",
        description: "Each version's score on each rubric criterion, with the evidence for it.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "latex-source",
        name: "LaTeX source",
        carrier: "candidate",
        produced_by: "agent",
        description: "LaTeX sources and bibliography for an offline paper build.",
        formats: &["tex", "bib"],
        media: "text/x-tex",
        live: true,
        ..KIND
    },
    Kind {
        id: "diagram-source",
        name: "Diagram source",
        carrier: "candidate",
        produced_by: "agent",
        description: "Graphviz or Mermaid source with stable node and edge ids.",
        formats: &["dot", "mmd"],
        media: "text/plain",
        live: true,
        ..KIND
    },
    Kind {
        id: "figure-source",
        name: "Figure source",
        carrier: "candidate",
        produced_by: "agent",
        description: "A figure specification that names recorded run outputs and their fields.",
        formats: &["json"],
        media: "application/json",
        live: true,
        ..KIND
    },
    Kind {
        id: "paper",
        name: "Paper",
        carrier: "evidence",
        produced_by: "haskap",
        description: "A paper Haskap compiles offline with sources and exact source-line mapping.",
        formats: &["pdf"],
        media: "application/pdf",
        anchor: "drawing",
        live: true,
        from_: "latex-source",
        follows: true,
        element_map: "synctex",
        ..KIND
    },
    Kind {
        id: "figure",
        name: "Figure",
        carrier: "evidence",
        produced_by: "haskap",
        description: "A plot made from recorded run outputs, with point provenance.",
        formats: &["svg", "pdf"],
        media: "image/svg+xml",
        anchor: "drawing",
        live: true,
        from_: "figure-source",
        follows: true,
        element_map: "figure",
        ..KIND
    },
    Kind {
        id: "diagram",
        name: "Diagram",
        carrier: "evidence",
        produced_by: "haskap",
        description: "A rendered diagram whose nodes and edges map back to its source.",
        formats: &["svg", "pdf"],
        media: "image/svg+xml",
        anchor: "drawing",
        live: true,
        from_: "diagram-source",
        follows: true,
        element_map: "diagram",
        ..KIND
    },
    Kind {
        id: "files",
        name: "Files",
        carrier: "candidate",
        produced_by: "agent",
        description: "Files in the candidate, named by path or pattern.",
        live: true,
        reviewer: "code",
        ..KIND
    },
    Kind {
        id: "document",
        name: "Document",
        carrier: "record",
        produced_by: "agent",
        description: "Text the step writes in its answer: findings, a plan, notes.",
        media: "text/markdown",
        anchor: "text-range",
        live: true,
        ..KIND
    },
    Kind {
        id: "data",
        name: "Data",
        carrier: "record",
        produced_by: "agent",
        description: "A JSON object or list the step gives in its answer.",
        media: "application/json",
        ..KIND
    },
    Kind {
        id: "review-findings",
        name: "Review findings",
        carrier: "record",
        produced_by: "agent",
        description: "A reviewer's verdict with findings and change requests.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "scan-findings",
        name: "Scanner findings",
        carrier: "evidence",
        produced_by: "agent",
        description: "What a pinned scanner found in the working copy, as a SARIF 2.1.0 log.",
        formats: &["json"],
        ..KIND
    },
    Kind {
        id: "game-build",
        name: "Playable build",
        carrier: "evidence",
        produced_by: "agent",
        description: "A playable web build of a game: its index.html and the files it loads beside it.",
        formats: &["html"],
        media: "text/html",
        ..KIND
    },
    Kind {
        id: "3d-model",
        name: "3D model",
        carrier: "evidence",
        produced_by: "agent",
        description: "A 3D model or scene: glTF binary (.glb) or a Blender file (.blend).",
        formats: &["glb", "blend"],
        media: "model/gltf-binary",
        ..KIND
    },
    Kind {
        id: "image",
        name: "Image",
        carrier: "evidence",
        produced_by: "agent",
        description: "A picture the step made: a render, a screenshot or a drawing (PNG, JPEG, WebP, GIF or SVG).",
        formats: &["png", "jpg", "jpeg", "webp", "gif", "svg"],
        media: "image/png",
        ..KIND
    },
    Kind {
        id: "pdf",
        name: "PDF",
        carrier: "evidence",
        produced_by: "agent",
        description: "A PDF document the step made, such as a translated or rendered document.",
        formats: &["pdf"],
        media: "application/pdf",
        ..KIND
    },
    Kind {
        id: "deck",
        name: "Slide deck",
        carrier: "evidence",
        produced_by: "agent",
        description: "A presentation the step made, as a PowerPoint file (.pptx).",
        formats: &["pptx"],
        media: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ..KIND
    },
    Kind {
        id: "word",
        name: "Word document",
        carrier: "evidence",
        produced_by: "agent",
        description: "A document the step made, as a Word file (.docx).",
        formats: &["docx"],
        media: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ..KIND
    },
    Kind {
        id: "audio",
        name: "Audio",
        carrier: "evidence",
        produced_by: "agent",
        description: "Sound the step made, such as speech read aloud (WAV, MP3, Ogg, FLAC or M4A).",
        formats: &["wav", "mp3", "ogg", "flac", "m4a"],
        media: "audio/wav",
        ..KIND
    },
    Kind {
        id: "video",
        name: "Video",
        carrier: "evidence",
        produced_by: "agent",
        description: "A video the step made (MP4, WebM or QuickTime).",
        formats: &["mp4", "webm", "mov"],
        media: "video/mp4",
        ..KIND
    },
    Kind {
        id: "security-findings",
        name: "Security findings",
        carrier: "record",
        produced_by: "agent",
        description: "Weaknesses the step found in the started application, each with an executable proof, as JSON.",
        media: "application/json",
        from_: "candidate",
        follows: true,
        ..KIND
    },
    Kind {
        id: "cad-model",
        name: "CAD model",
        carrier: "candidate",
        produced_by: "agent",
        description: "Exact geometry exported for interchange (STEP).",
        formats: &["step", "stp"],
        media: "model/step",
        anchor: "part",
        live: true,
        ..KIND
    },
    Kind {
        id: "browser-screenshots",
        name: "Screenshots",
        carrier: "evidence",
        produced_by: "haskap",
        description: "Page screenshots and their recorded page-element boxes.",
        formats: &["png"],
        media: "image/png",
        anchor: "drawing",
        live: true,
        from_: "candidate",
        follows: true,
        element_map: "screenshot",
        ..KIND
    },
    Kind {
        id: "annotations",
        name: "Annotations",
        carrier: "record",
        produced_by: "haskap",
        description: "Notes anchored to exact artifact versions, with marks, crops and resolution status.",
        media: "application/json",
        live: true,
        ..KIND
    },
];

// A wanted kind that another kind also satisfies (a CAD model is files in the candidate; a report is
// a document). Nothing else is compatible: equal kinds only.
const ACCEPTS: &[(&str, &[&str])] = &[
    (
        "files",
        &[
            "acceptance-tests",
            "cad-model",
            "candidate",
            "diagram-source",
            "figure-source",
            "latex-source",
        ],
    ),
    (
        "candidate",
        &[
            "cad-model",
            "diagram-source",
            "figure-source",
            "files",
            "latex-source",
        ],
    ),
    ("document", &["analysis", "assessment", "plan", "report"]),
    ("data", &[]),
];

// Viewer formats with one shared viewer each. Unknown formats are Files only.
const VIEWER_FORMATS: &[&str] = &[
    "application/pdf",
    "audio/wav",
    "image/png",
    "image/svg+xml",
    "model/step",
    "text/markdown",
    "video/mp4",
];

// The leading bytes of each binary format the game, 3D, image and PDF kinds take. A .blend is
// uncompressed ("BLENDER") or, since Blender 3.0, Zstandard-compressed.
const MAGIC: &[(&str, &[&[u8]])] = &[
    ("glb", &[b"glTF"]),
    ("blend", &[b"BLENDER", b"\x28\xb5\x2f\xfd"]),
    ("png", &[b"\x89PNG\r\n\x1a\n"]),
    ("jpg", &[b"\xff\xd8\xff"]),
    ("jpeg", &[b"\xff\xd8\xff"]),
    ("pdf", &[b"%PDF-"]),
    ("flac", &[b"fLaC"]),
    ("ogg", &[b"OggS"]),
    ("webm", &[b"\x1a\x45\xdf\xa3"]),
    ("gif", &[b"GIF87a", b"GIF89a"]),
];

// Returns: Every kind, in order.
pub fn rows() -> Result<Vec<Kind>, String> {
    Ok(KINDS.to_vec())
}

// Returns: For each kind that takes others, those it takes.
pub fn accepts() -> Result<IndexMap<String, Vec<String>>, String> {
    let owned = |have: &[&str]| have.iter().map(|k| k.to_string()).collect();
    Ok(ACCEPTS
        .iter()
        .map(|(want, have)| (want.to_string(), owned(have)))
        .collect())
}

// Returns: The media types that have a viewer.
pub fn viewer_formats() -> Result<Vec<String>, String> {
    Ok(VIEWER_FORMATS.iter().map(|f| f.to_string()).collect())
}

// Returns: The kind of id ``kid``.
fn get(kid: &str) -> Option<&'static Kind> {
    KINDS.iter().find(|k| k.id == kid)
}

// Returns: Whether ``kid`` is a kind Haskap knows.
pub fn is_known(kid: &str) -> bool {
    get(kid).is_some()
}

// Returns: The kind's name in lower case for a sentence ("a CAD model"), or the id.
pub fn words(kid: String) -> Result<String, String> {
    Ok(in_words(&kid))
}

fn in_words(kid: &str) -> String {
    let name = get(kid).map_or(kid, |k| k.name);
    let first: String = name.chars().take(1).collect();
    let low = if is_upper(name) || is_upper(&name.chars().take(3).collect::<String>()) {
        name.to_string()
    } else {
        first.to_lowercase() + &name[first.len()..]
    };
    if low.ends_with('s') && !low.ends_with("ss") && kid != "analysis" || kid == "data" {
        return low;
    }
    let start: String = low.chars().take(1).collect();
    let article = if "aeiou".contains(&start.to_lowercase()) {
        "an"
    } else {
        "a"
    };
    format!("{article} {low}")
}

// Returns: Whether ``text`` has a letter with a case and every such letter is a capital.
fn is_upper(text: &str) -> bool {
    text.chars().any(char::is_uppercase) && !text.chars().any(|c| c.is_lowercase() || is_title(c))
}

// Returns: Whether ``c`` is one of Unicode's title-case letters ("ǅ"), neither capital nor small.
fn is_title(c: char) -> bool {
    matches!(c, '\u{1C5}' | '\u{1C8}' | '\u{1CB}' | '\u{1F2}' | '\u{1F88}'..='\u{1F8F}'
        | '\u{1F98}'..='\u{1F9F}' | '\u{1FA8}'..='\u{1FAF}' | '\u{1FBC}' | '\u{1FCC}' | '\u{1FFC}')
}

// Returns: Whether an artifact of kind ``have`` satisfies an input that wants kind ``want``.
pub fn satisfies(have: String, want: String) -> Result<bool, String> {
    let also = ACCEPTS
        .iter()
        .find(|(w, _)| *w == want)
        .map_or(&[][..], |(_, h)| h);
    Ok(have == want || also.contains(&have.as_str()))
}

// Returns: Whether a kind has a registered viewer.
pub fn viewable(kid: String) -> Result<bool, String> {
    Ok(get(&kid).is_some_and(|k| VIEWER_FORMATS.contains(&k.media)))
}

// Returns: Why an agent cannot declare the kind ``kid`` as an output it makes, or "": Haskap's own
//   evidence and the task's inputs never come from an agent.
pub fn agent_output_problem(kid: String) -> Result<String, String> {
    Ok(match get(&kid) {
        Some(k) if k.produced_by == "haskap" => {
            format!(
                "{} come from Haskap's own checks; an agent cannot supply them.",
                k.name
            )
        }
        Some(k) if k.produced_by == "task" => {
            format!(
                "The {} comes from the task; no step makes it.",
                k.name.to_lowercase()
            )
        }
        _ => String::new(),
    })
}

// Returns: Why a file with the extension ``ext`` (lower case, without the dot) is not a ``kid``
//   artifact, or "": the kind takes other formats.
pub fn format_problem(kid: String, ext: String) -> Result<String, String> {
    let formats = get(&kid).map_or(&[][..], |k| k.formats);
    if formats.is_empty() || formats.contains(&ext.as_str()) {
        return Ok(String::new());
    }
    let wanted: Vec<String> = formats.iter().map(|f| format!(".{f}")).collect();
    Ok(format!(
        "is not {} (expected {})",
        in_words(&kid),
        wanted.join(", ")
    ))
}

// Returns: Why a file is not what kind ``kid`` and its extension ``ext`` say it is, or "", from its
//   first 4096 bytes ``head`` and, for a deck or a Word file, the names in its ZIP container ``parts``
//   (None: it is no ZIP container): a STEP file has its header; a game build's page is an HTML page;
//   an SVG picture is an SVG document; a deck and a Word file hold their main part; a model, another
//   image, sound, video and a PDF start as their format does.
pub fn content_problem(
    kid: String,
    ext: String,
    head: Vec<u8>,
    parts: Option<Vec<String>>,
) -> Result<String, String> {
    let step = matches!(ext.as_str(), "step" | "stp");
    if step && !holds(&head[..head.len().min(200)], b"ISO-10303-21") {
        return Ok("is not a STEP file (no ISO-10303-21 header)".to_string());
    }
    let low = head.to_ascii_lowercase();
    Ok(match kid.as_str() {
        "game-build" if !holds(&low, b"<html") && !holds(&low, b"<!doctype html") => {
            "is not an HTML page".to_string()
        }
        "image" if ext == "svg" => {
            if is_svg(&head) {
                String::new()
            } else {
                "is not an SVG picture (no <svg element)".to_string()
            }
        }
        "deck" => office_problem(parts, "a PowerPoint deck", "ppt/presentation.xml"),
        "word" => office_problem(parts, "a Word document", "word/document.xml"),
        "3d-model" | "image" | "pdf" | "audio" | "video" if !starts_as(&ext, &head) => {
            format!("is not a .{ext} file (its first bytes are not that format's)")
        }
        _ => String::new(),
    })
}

// Returns: Why a file whose ZIP container holds ``parts`` (None: it is none) is not ``what``, or "": it
//   has [Content_Types].xml and its main part ``main``.
fn office_problem(parts: Option<Vec<String>>, what: &str, main: &str) -> String {
    let has = |parts: &[String], name: &str| parts.iter().any(|p| p == name);
    match parts {
        None => format!("is not {what} (not a ZIP container)"),
        Some(all) if has(&all, "[Content_Types].xml") && has(&all, main) => String::new(),
        Some(_) => format!("is not {what} (no {main})"),
    }
}

// Returns: Whether ``head`` starts as a file of format ``ext`` does: its magic bytes (MAGIC); a RIFF
//   container of the right form for .wav and .webp; an ISO media file (an "ftyp" box at byte 4) for
//   .mp4, .m4a and .mov; an ID3 tag or an MPEG audio frame sync for .mp3.
fn starts_as(ext: &str, head: &[u8]) -> bool {
    let at =
        |from: usize, bytes: &[u8]| head.get(from..).is_some_and(|rest| rest.starts_with(bytes));
    match ext {
        "wav" => at(0, b"RIFF") && at(8, b"WAVE"),
        "webp" => at(0, b"RIFF") && at(8, b"WEBP"),
        "mp4" | "m4a" => at(4, b"ftyp"),
        // (An older QuickTime file may start with its movie, data or padding atom instead.)
        "mov" => [b"ftyp", b"moov", b"mdat", b"wide", b"free"]
            .iter()
            .any(|atom| at(4, *atom)),
        "mp3" => at(0, b"ID3") || matches!(head, [0xFF, second, ..] if second & 0xE0 == 0xE0),
        _ => MAGIC
            .iter()
            .find(|(e, _)| *e == ext)
            .is_none_or(|(_, all)| all.iter().any(|m| at(0, m))),
    }
}

// Returns: Whether ``head`` (a file's first bytes) starts as an SVG document does: markup (after an
//   optional byte-order mark and white space) with an <svg element in it.
fn is_svg(head: &[u8]) -> bool {
    let text = head.strip_prefix(b"\xef\xbb\xbf").unwrap_or(head);
    let blank = text
        .iter()
        .take_while(|b| b.is_ascii_whitespace() || **b == 0x0B)
        .count();
    text[blank..].starts_with(b"<") && holds(&text.to_ascii_lowercase(), b"<svg")
}

// Returns: Whether ``part`` is somewhere in ``bytes``.
fn holds(bytes: &[u8], part: &[u8]) -> bool {
    bytes.windows(part.len()).any(|w| w == part)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_kind_reads_as_a_sentence_says_it() {
        for (kid, said) in [
            ("cad-model", "a CAD model"),
            ("analysis", "an analysis"),
            ("data", "data"),
            ("files", "files"),
            ("pdf", "a PDF"),
            ("not-one", "a not-one"),
            ("", "an "),
        ] {
            assert_eq!(in_words(kid), said);
        }
    }

    #[test]
    fn every_id_is_named_once_and_accepts_only_kinds() {
        for (at, kind) in KINDS.iter().enumerate() {
            assert!(
                KINDS[..at].iter().all(|k| k.id != kind.id),
                "{} twice",
                kind.id
            );
        }
        assert!(
            ACCEPTS
                .iter()
                .all(|(want, have)| get(want).is_some() && have.iter().all(|k| get(k).is_some()))
        );
    }

    #[test]
    fn haskaps_own_evidence_never_comes_from_an_agent() {
        let why = |kid: &str| agent_output_problem(kid.to_string()).unwrap_or_default();
        assert_eq!(
            why("figure"),
            "Figure come from Haskap's own checks; an agent cannot supply them."
        );
        assert_eq!(
            why("task"),
            "The checked task comes from the task; no step makes it."
        );
        assert_eq!(why("image"), "");
    }

    #[test]
    fn formats_are_told_by_their_first_bytes() {
        assert!(starts_as("webp", b"RIFF1234WEBP") && !starts_as("webp", b"RIFF1234WAVE"));
        assert!(
            starts_as("mp3", b"\xff\xe3")
                && !starts_as("mp3", b"\xff")
                && !starts_as("mp4", b"ftyp")
        );
        assert!(is_svg(b"\xef\xbb\xbf \x0b<?xml?><SVG>") && !is_svg(b"x<svg>") && !is_svg(b""));
    }
}
