# research-site (synthetic loop fixture: Evidence-based research)

Three synthetic pages about a fictional "Lumen" file format (`pages/`), served by the
research stand-in (`tests/support/research_standin.py`, `serve_site`) behind a staged
public address, so `fetch_url` reads them as it would a real page.

* `lumen-spec.html` answers Q1 (UTF-8, one record per line) and states a 4096-byte
  record limit (Q2).
* `lumen-field-notes.html` contradicts it (1024 bytes in practice): Q2 is contested and
  must be reported unresolved, with both sources, not settled by the model.
* `lumen-faq.html` answers Q3 (gzip, detected from the first two bytes).

`answers/` holds the stand-in agents' answers: the lead's questions
(`QuestionsOut`), the helpers' findings per question (`ResearchFindingsOut`; claim ids
are `<question>-<n>`), the Evaluator's support verdicts (`SupportOut`) and the lead's
report (`ReportOut`). One Q3 claim ("zstd") quotes words no page contains: the
citations check must drop it as unverifiable. `expected.json` lists what must be
verified, dropped, answered and left unresolved. All content is invented for tests.
