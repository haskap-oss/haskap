// harness/platform/shared/native/src/subscription/acp.rs
// Purpose: The Agent Client Protocol's updates that come most often, a piece of the model's text or thought, read from
//   their line without making Python's objects of them.
// Used by: subscription/antigravity_runtime.rs, kimi_runtime.rs.

use std::borrow::Cow;

use memchr::memmem;
use serde::Deserialize;

use crate::subscription::{Keyed, there};

pub const MESSAGE: &str = "agent_message_chunk";
pub const THOUGHT: &str = "agent_thought_chunk";

#[derive(Deserialize)]
struct Line<'a> {
    #[serde(borrow)]
    method: Cow<'a, str>,
    #[serde(borrow)]
    params: Keyed<Params<'a>>,
    #[serde(default, deserialize_with = "there")]
    id: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Params<'a> {
    #[serde(borrow)]
    session_id: Cow<'a, str>,
    #[serde(borrow)]
    update: Keyed<Update<'a>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Update<'a> {
    #[serde(borrow)]
    session_update: Cow<'a, str>,
    #[serde(borrow, default)]
    message_id: Option<Cow<'a, str>>,
    #[serde(borrow)]
    content: Keyed<Content<'a>>,
}

#[derive(Deserialize)]
struct Content<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow, default)]
    text: Option<Cow<'a, str>>,
}

// A piece of what the model says or thinks in session ``session``.
pub struct Piece {
    pub session: String,
    // The message it belongs to ("" when the client names none), and its text; None for a thought, which only says that
    // the client is alive.
    pub message: String,
    pub text: Option<String>,
}

// Returns: The piece ``line`` holds; None when it is anything else or an odd one, for Python's json to read.
pub fn piece(line: &str) -> Option<Piece> {
    memmem::find(line.as_bytes(), b"_chunk\"")?;
    let Keyed(read) = serde_json::from_str::<Keyed<Line<'_>>>(line).ok()?;
    let Keyed(params) = read.params;
    let Keyed(update) = params.update;
    if read.id || read.method != "session/update" {
        return None;
    }
    let text = match &*update.session_update {
        MESSAGE if update.content.0.kind == "text" => Some(update.content.0.text?.into_owned()),
        THOUGHT => None,
        _ => return None,
    };
    Some(Piece {
        session: params.session_id.into_owned(),
        message: update.message_id.unwrap_or_default().into_owned(),
        text,
    })
}
