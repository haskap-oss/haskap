// harness/platform/shared/native/src/entries/overlaps.rs
// Purpose: The needs more than one catalog entry serves, chosen by hand: an entry's manifest names
//   the ones it serves (choose.for) with what tells it apart from the others that do, so Haskap can
//   choose between entries whose summaries read alike (Strix and ARTEX both test a running app).
// Used by: harness/entries/overlaps.py, through harness/platform/shared/native/src/lib.rs.

use indexmap::IndexMap;

// Each need, and what a person asks for when they have it (read by a model: English).
const NEEDS: &[(&str, &str)] = &[
    ("change-code", "make a change to a project's code"),
    ("build-by-method", "plan a change and build it by a method"),
    ("review-change", "review a change to code"),
    ("agent-team", "put several agents on one task"),
    ("design-interface", "design or polish an app's interface"),
    ("use-browser", "do or test something in a browser"),
    ("video-from-code", "make a video from code"),
    ("edit-footage", "edit recorded video"),
    ("slides", "make slides"),
    ("diagram", "draw a diagram"),
    ("design-print", "design a poster, flyer or printed page"),
    ("office-file", "make a Word, PowerPoint or PDF file"),
    ("site-reach", "make a site convert or be found"),
    ("make-game", "make a game"),
    ("model-3d", "make something in 3D"),
    ("answer-question", "answer a question from sources"),
    ("write-paper", "write or check a scientific paper"),
    ("run-experiments", "improve a result by experiments"),
    ("product-work", "do a product manager's work"),
    ("critique-plan", "find what is wrong with a plan"),
    ("read-documents", "read or convert documents"),
    ("ask-data", "answer a question from data"),
    ("code-security", "find security bugs in source code"),
    (
        "dependency-security",
        "find risks in a project's dependencies",
    ),
    ("find-secrets", "find leaked secrets"),
    ("app-security", "attack-test a running app"),
    ("check-writing", "check docs and their writing"),
    ("check-pages", "check web pages"),
];

// Returns: Every need with its words, in order.
pub fn needs() -> Result<IndexMap<String, String>, String> {
    Ok(NEEDS
        .iter()
        .map(|(need, words)| (need.to_string(), words.to_string()))
        .collect())
}

// Returns: The entries of ``entries`` ({id: the needs it serves}) that serve one of ``mine`` too, in
//   catalog order, without ``own`` itself; empty for an entry with nothing like it.
pub fn near(
    own: String,
    mine: Vec<String>,
    entries: IndexMap<String, Vec<String>>,
) -> Result<Vec<String>, String> {
    let close = |theirs: &[String]| theirs.iter().any(|need| mine.contains(need));
    Ok(entries
        .into_iter()
        .filter(|(id, theirs)| *id != own && close(theirs))
        .map(|(id, _)| id)
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn near_names_those_that_share_a_need_in_catalog_order() {
        let entries: IndexMap<String, Vec<String>> = [
            ("b", "slides"),
            ("own", "slides"),
            ("a", "slides"),
            ("c", "diagram"),
            ("d", ""),
        ]
        .map(|(id, need)| (id.to_string(), vec![need.to_string()]))
        .into();
        let near = |mine: &[&str]| {
            near(
                "own".into(),
                mine.iter().map(|n| n.to_string()).collect(),
                entries.clone(),
            )
        };
        assert_eq!(
            near(&["slides"]),
            Ok(vec!["b".to_string(), "a".to_string()])
        );
        assert_eq!(near(&[]), Ok(vec![]));
    }

    #[test]
    fn each_need_is_named_once() {
        assert_eq!(needs().map(|n| n.len()), Ok(NEEDS.len()));
    }
}
