# T-NOTES: notes/cli.py is a skeleton.

<!-- haskap-ticket v2 -->

## Problem

notes/cli.py is a skeleton. Build a small note-taking command line in three increments: add a note, list the notes, search them.

## Expected files

- notes/cli.py

## Protected files

- tests/test_acceptance.py

## Definition of done

1. `notes add <text>` stores a note.
2. `notes list` prints every note, numbered.
3. `notes search <word>` prints the matching notes, case-insensitively.

## Acceptance criteria

- AC1: `notes add <text>` appends the note to the store (tests/test_acceptance.py::test_ac1_add_appends_a_note)
- AC2: `notes list` prints every note as '<n>. <text>' in the order added (tests/test_acceptance.py::test_ac2_list_prints_every_note_numbered)
- AC3: `notes search <word>` prints the matching notes with their numbers, case-insensitively (tests/test_acceptance.py::test_ac3_search_prints_matching_notes_case_insensitively)

## Constraints

- C1: No third-party dependencies: pyproject.toml's dependencies stay empty.
- C2: Storage stays JSON Lines: one JSON object per line in $NOTES_FILE.

## Notes

(none)
