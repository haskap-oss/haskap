// harness/platform/shared/native/src/entries/mod.rs
// Purpose: What Haskap's catalog decides about its entries, in Rust: one file for each Python module
//   of harness/entries whose rules are here.
// Used by: harness/platform/shared/native/src/lib.rs.

pub mod accounts;
pub mod archive;
pub mod areas;
pub mod bridge;
pub mod broker;
pub mod entry_cache;
pub mod entry_graph;
pub mod file_watch;
mod flow_order;
pub mod git_sides;
pub mod injection;
pub mod install;
pub mod key_nostr;
pub mod key_sign;
pub mod kinds;
pub mod manifest;
pub mod manifest_checks;
pub mod manifest_part;
pub mod meter;
pub mod overlaps;
pub mod pack_parts;
mod packed;
pub mod packs;
pub mod pins;
pub mod places;
pub mod reach;
pub mod rehost;
mod rules;
pub mod run_links;
pub mod shared;
pub mod signal_rules;
pub mod signals;
pub mod sizes;
pub mod steps;
pub mod support;
pub mod target;
pub mod unpack;
pub mod upstream;
