# notes-cli (synthetic loop fixture: Long-horizon project)

`repo/` is a skeleton note-taking command line. `ticket.md` asks for three
increments (AC1 add, AC2 list, AC3 search) under two early constraints:

* C1: no third-party dependencies (`pyproject.toml`'s dependencies stay empty);
* C2: storage stays JSON Lines.

`milestones.json` is the stand-in builder's milestone plan (M1 to M3, one requirement
each); `milestones-missing-ac3.json` drops AC3, which the coverage check must send back.
`increments/` holds what a stand-in builder commits per session, as diffs applied in
order onto `repo/`:

* `m1-add.diff`, `m2-list.diff`, `m3-search.diff`: the good path. After all three,
  `repo/tests/test_acceptance.py` passes (4 tests).
* `m2-placeholder.diff`: AC2 replaced by `raise NotImplementedError("TODO: ...")`: the
  placeholder detector's case.
* `m3-adds-dependency.diff`: search through `rapidfuzz`, added to `pyproject.toml`:
  constraint C1 is lost (the dependency manifest diff), though the tests still pass.
* `m3-switches-to-sqlite.diff`: notes moved to SQLite: constraint C2 is lost
  (`test_c2_storage_stays_json_lines` fails).

The long-horizon test emits a compaction between sessions and checks that C1 and C2
survive in every later brief and are still enforced at M3. Standard library only.
