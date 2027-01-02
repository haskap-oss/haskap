// harness/platform/shared/native/src/runtime/mod.rs
// Purpose: The parts of harness/runtime that are in Rust.
// Used by: harness/platform/shared/native/src/lib.rs.

pub mod browser_relay;
pub mod changed;
pub mod chrome_files;
pub mod flushed;
#[cfg(unix)]
pub mod git_index;
pub mod language;
pub mod licences;
pub mod own_data;
pub mod person_places;
pub mod plain_copy;
pub mod processes;
pub mod profile_defaults;
pub mod provider_keys;
pub mod proxy;
pub mod proxy_admit;
pub mod proxy_answer;
pub mod proxy_ask;
pub mod proxy_media;
pub mod proxy_request;
pub mod proxy_send;
pub mod proxy_state;
pub mod recommend;
pub mod rounds;
pub mod saved;
pub mod saved_json;
pub mod text_words;

use std::time::{Duration, Instant};

use pyo3::prelude::*;

// How long what a small file says is taken as it was last read: hundreds of sentences are said for one answer
// to the page, and nobody notices a change a hundredth of a second later.
const RECENT: Duration = Duration::from_millis(10);

// Returns: Whether ``at`` was just now. Under a test never: it may change any file between two calls.
pub fn recent(py: Python<'_>, at: Instant) -> PyResult<bool> {
    Ok(at.elapsed() < RECENT && !crate::paths::tested(py)?)
}
