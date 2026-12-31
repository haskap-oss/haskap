// harness/platform/shared/native/src/entries/mod.rs
// Purpose: What Haskap's catalog decides about its entries, in Rust: one file for each Python module
//   of harness/entries whose rules are here.
// Used by: harness/platform/shared/native/src/lib.rs.

pub mod archive;
pub mod broker;
pub mod kinds;
pub mod overlaps;
pub mod pins;
pub mod rehost;
pub mod shared;
pub mod signals;
pub mod steps;
pub mod target;
pub mod unpack;
