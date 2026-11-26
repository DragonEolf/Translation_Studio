# Release verification — October 29, 2026

## November 25: reusable blank-space allocation

Added an automatic local pass for overflowing and shrunken translated regions.
It tests the full eligible adjacent rectangle at the original font size, then
uses bounded search if necessary. Used wrapping areas are remeasured, reserved
with spacing, and subtracted from a shared blank pool; unused portions stay
available to other blocks. Existing page render/check rollback covers the pass.

- **367 Python tests passed**, including 13 blank-space cases covering font
  restoration, shared reservations, cells/gutters, retained text, images, unknown
  scan ink, RTL styled runs, allocation above/left, budgets and rollback.
- **37 mocked browser scenarios passed** after updating layout guidance.
- Ruff lint/formatting, pinned Prettier formatting and Git whitespace passed.
- Seven-run synthetic timing samples: median **8.59 ms** for one overflowing
  region on a 400×300 pt page, and **156.44 ms** for 16 cramped regions on a
  600×800 pt page. The latter used 63 measurements and improved four regions
  within the 64-measurement page budget. These are local examples, not universal
  latency or recovery guarantees.

No live translation, OCR or AI repair requests were made. Source documents and
translation text are unchanged by the allocator; its rectangles and acceptance
details are recorded in `layout-report.json`.

## November 25: automatic mirroring and image-backed text correction

Removed the mirror checkboxes and request overrides. Every translation and render
now derives mirroring from the target script: native Urdu, Kashmiri and
Arabic-script Sindhi mirror automatically; other scripts retain their arrangement.

The reported overlapping/backwards output exposed image-backed visible letters
with hidden native text, including pages with a few visible bullets. Inspection
now detects that structure and routes the whole page through OCR without duplicate
native blocks. Replaced OCR regions also remove the old hidden text. Previously
misclassified digital extractions require fresh OCR rather than rendering again.

- **354 Python tests passed**, including pixel comparisons between image-only
  scans and identical pages with opacity-zero or invisible searchable text.
- **37 mocked browser scenarios passed** with no mirroring controls.
- Ruff lint/formatting (139 Python files), pinned Prettier formatting, Git
  whitespace and maintained documentation link checks passed.
- Read-only inspection confirmed that all four pages of the reported PDF now
  select OCR. Existing source and output files were not overwritten, and no live
  OCR or translation requests were made.

## November 25: Arabic-script mirrored layout

Added default mirrored page arrangement for native Urdu, Kashmiri and Sindhi,
with initial opt-out and render-only layout toggles. Source coordinates remain
unchanged; images retain orientation, translated text remains readable, and review
and selected repair use the appropriate reflected geometry. Scans are experimental;
unrecognized scan text can reverse. Stored PDF rotation is rejected before
translation calls or layout-state changes.

- **342 Python tests passed**, including seven new mirrored-layout regressions.
- **37 mocked browser scenarios passed**, including render-only toggles and
  opposite-direction horizontal review scrolling. Removed one remaining browser
  assertion for the retired vision controls.
- Ruff lint/formatting, pinned Prettier formatting, Git whitespace and maintained
  documentation link checks passed.
- Inspected synthetic source/output PDF renders; positions reflect correctly,
  Urdu is readable, and an asymmetric image retains its orientation.

No live translation, OCR or AI repair calls were made. Existing dependency
deprecation warnings remain.

## November 25: retired repair cleanup

Removed the ignored reasoning/vision injection arguments, unused provider
protocols, disabled per-block revise endpoint and historical repair modules.
Removed 20 obsolete test cases for those retired paths, retaining current
translation, rendering, review and selected-region AI repair coverage.

- **335 Python tests passed**; existing dependency deprecation warnings remain.
- Ruff lint and formatting checks passed across all 136 Python files.
- Dependency consistency and Git whitespace checks passed.
- Updated the DocLayNet caller, flowchart and maintained file inventories.

The removed revise endpoint now returns 404 rather than its former 410 response.
No live provider calls were made. Browser assets were unchanged; the browser
suite was not rerun for this cleanup.

## October 31: complete repository publication

The complete update includes the initial UI and real English-to-Hindi review
screenshots, job timing instrumentation, project flow and file notes, and the
22-document example collection. Setup now follows the default `main` branch.

- **355 Python tests passed**, including timing, interruption recovery, provider
  retries, rendering, and existing feature regressions.
- **36 mocked browser scenarios passed** using headless Brave (Chromium), with
  browser selection supported through `CHROME_PATH`.
- Ruff 0.17.3 lint and formatting checks passed across all 144 Python files.
- Dependency consistency, Git whitespace, documentation link targets, and
  timing JSON/CSV validation passed.

The example batch is separate from these mocked checks: 20 outputs completed
with review findings and two runs produced source-only drafts. Timing coverage
and the mid-run request-policy change are documented with the examples. No
additional live model calls were made for this verification. No human linguistic
validation is claimed.

## October 31: code quality and repository cleanup

Repository-wide Python lint and formatting checks pass with Ruff 0.17.3.
Frontend JavaScript, HTML, CSS, browser tests, and the benchmark browser renderer
pass Prettier 3.9.10 formatting checks. The full Python suite passes **352 tests**;
all **36 mocked browser scenarios** pass in Chromium headless shell. Dependency
consistency (`pip check`), Git whitespace, local Markdown links, and JSON parsing
also pass. Existing dependency deprecation warnings remain.

The cleanup removes unused imports/bindings, expands compressed statements,
documents module responsibilities, removes three superseded scripts tied to one
local document ID, and moves historical repair implementations into
`benchmarks/legacy/`. Benchmarks remain outside the installed application. Manual
live utilities now require explicit opt-in, and importing the font downloader no
longer downloads files or writes a manifest. Two new regressions cover the
ForMaT live guard and import-safe font downloader.

No live translation, OCR, transliteration, or AI repair calls were made for this
cleanup. These checks do not establish linguistic quality or eliminate the need
for visual review of real translated documents. See the
[development guide](development.md), [benchmark index](../benchmarks/README.md),
and [script index](../scripts/README.md) for maintenance and reproduction commands.

## Original release verification

Verification used a temporary copy of the release files, with no production
`.env`, database, uploaded documents or generated outputs copied into it. A fresh
Python 3.13 virtual environment installed dependencies using the README command.
Only the committed example configuration was used for startup checks.

| Check | Result |
| --- | --- |
| `python -m pip install -e '.[test]'` | Passed in a fresh environment |
| `python -m pip check` | No broken requirements |
| `python -m pytest -q` | 318 passed |
| Browser suite in `tests/web/studio.spec.cjs` | All checks passed |
| Home page and interactive API documentation | HTTP 200 |
| Native font availability | 26 of 26 supported target languages |
| README and implementation-guide local links | No missing targets |
| Staged files checked against configured secret values | No matches |
| Git whitespace check | Passed |

The unrestricted dependency range initially installed PyMuPDF 2.0 and produced
five table-detection/alignment regression failures. The release now requires
`pymupdf>=1.28,<2`. Verification was repeated in a second fresh virtual environment
with PyMuPDF 1.28.2; all 318 tests passed. Other resolved dependencies included
FastAPI 0.162.0, SQLAlchemy 2.1.6 and pytest 9.2.0.

The tests use mocked external providers and synthetic documents. No live
translation, OCR or AI repair calls were made for this release verification.
Passing tests do not establish translation accuracy on arbitrary user documents
or production hosting readiness. Live demonstration cases still need visual and
linguistic inspection.

Browser coverage includes responsive layouts, paired review highlights,
triaging either decision out of pending findings, the changes queue, selected AI
repair, invalid/rejected requests, connection/reload recovery and final/previous
PDF download controls. See the [browser guide](../tests/web/README.md).

## Deterministic layout policy follow-up

The follow-up layout change passes **338 Python tests**, including preservation of
saved full/partial translations, source-paragraph reconstruction across extraction
blocks, resume/form/list/column boundaries, bounded joint fitting and Tamil shaped
text measurement. No external model calls were used in this verification.

A source-only audit of 100 single-page benchmark PDFs found no lost or duplicated
source spans. A paired render comparison against commit `79f062e` covered the
first six pages of the pinned DocLayNet suite (one per document category), three
layout modes and identity/expanded profiles: **36 cases per implementation**.

- All 12 preserve-layout cases had identical layout records, retention, issue
  counts and rendered pixels at the default rendering resolution.
- No paired case gained a hard rendering issue or retained more source spans.
- Across the 36 cases, retained-source span instances decreased by 100. These
  are per-case counts across repeated mode/profile inputs, not 100 distinct pages.
- Tiny fitted-block counts decreased by 14; grouping changes the number of blocks,
  so this is a diagnostic count rather than a comparable visual-quality rate.

Reports and visual outputs are saved under the ignored directories
`output/benchmarks/layout-policy-baseline-20261029/`,
`output/benchmarks/layout-policy-final-20261029/`, and
`output/layout-policy-review-final/`. The latter includes a layout-only Tamil
replay using already saved translations. No production database or original
output was modified. Both replay pages were visually inspected; this checks
layout, not linguistic translation accuracy.

The six-page render sample is a regression diagnostic. It does not establish
correctness for every PDF or replace visual review of dense/ambiguous documents.
Reproduce the source audit with `python -m scripts.audit_layout_policy --sources
PATH_TO_PDFS --output NEW_REPORT.json`, and see [the policy guide](layout-policy.md)
for the optimization rules and limits.

## October 30: transliteration and running-server verification

The dedicated Bodhan `/transliterate` route returned HTTP 404 in a synthetic live
check. A chat-route probe returned a meaning translation for the word `computer`,
so that route is deliberately not used as a pronunciation workaround. The
configured phonetic fallback (`openai/gpt-4.1-mini` through OpenRouter) was tested
on synthetic words/letter names in Tamil and Hindi. It returned native-script
pronunciations; no private document text or images were sent for these checks.

The regression suite passes **344 Python tests** and all browser checks, including
terminal-preview retries with fresh request IDs, preserved PDF downloads after
preview failure, and a notice for outputs from the earlier layout version.
Automatic transliteration failure now leaves the translation downloadable with
a warning and applies no partial pronunciation replacements.

The local server was found to predate the layout-policy update. It was restarted
while no jobs were active, then checked through its live API. A synthetic PDF
containing three separate extraction blocks was translated to Hindi in Automatic
mode: the running app produced one paragraph region, recorded all three source
blocks, completed without issues, and served the final PDF. Health reports layout
policy version 1 and configured phonetic fallback. Existing source files, outputs
and translation history were retained.

A separate local Hindi layout replay preserved all saved translation text and
rendered eight body paragraphs at 11 pt. This is fitting evidence only; it makes
no claim that the saved wording is linguistically correct.
