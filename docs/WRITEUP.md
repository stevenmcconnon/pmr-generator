# Write-up

## 1. What is model-driven and what is code

**Code produces every figure, ranking, filter and compliance result.** Selection, contributions, the
committee-log filters, the committed-or-approved total, compliance and 86 footing checks are ordinary
functions with tests. Sentences that carry figures are templates filled by code. With no API key the
report is complete except for three kinds of paragraph, each replaced by one line saying so.

**Models do three things, all in `narrative.py`:**

| Task | Why a model | How it is constrained |
|---|---|---|
| Manager commentary and strategy descriptions | Choosing the material passage and writing connecting prose is judgment | The writer sees numbered passages and must cite them per sentence |
| Market Update | Condensing a deck for this portfolio is judgment | Same, over slide text and chart readings |
| Reading chart images | The numbers exist only in pixels | Two models read each chart; code keeps the points on which they agree |

I drew the line at "would two careful analysts get the same answer?" If yes, it is code. A model is
never asked to compute: differences between chart points are computed by code and handed to the writer
as evidence. Passages of long documents are chosen by a hybrid search (BM25 plus embeddings, fused by
rank), which falls back to BM25 alone without an OpenAI key.

## 2. How correctness is verified

Four independent layers, each able to block finalization:

1. **Footing** (`compute._checks`): the per-fund roll-forward, sleeve and portfolio sums, cross-sheet agreement, mixes summing to 100%.
2. **Source re-read** (`verify.py`): each figure taken straight from a cell is read again from that cell by separate code and compared (509 figures on 4Q25).
3. **Display fidelity and output presence**: each printed figure is parsed back and must equal its value within half a unit of its last digit, and must be found in the rendered PDF on the page where its own paragraph or table was drawn.
4. **Narrative grounding**: a deterministic gate requires every number and proper name in a sentence to appear in the passages it cites; then a second model (OpenAI when available, so it is independent of the writer) judges whether the passages support it. A sentence is revised up to twice, then dropped. If nothing survives, the paragraph is withheld and says so.

Cross-document checks compare the flash workbook with the flash PDF, manager-reported NAV with the
flash, and one-pager commitments with the committee log. A disagreement warns; it never changes a figure.

**Regressions.** `tests/test_golden.py` pins the 4Q25 answers, worked out by hand from the SPEC.
`tests/test_surprises.py` runs damaged and unfamiliar packages: 200 extra files, a missing prior report,
two candidate flashes, an unknown committee action, a scanned report, the next quarter, and a different
client (no trace of CPERS may appear). One test plants a wrong number and expects the verifier to catch it;
another reads this system's own PDF back as next quarter's prior report.

**Data it was not built on.** `tools/make_package.py` writes whole packages for three other invented
clients (three sleeves, a guideline breach, a five-fund book, a log split across two years) with an
answer key computed separately; all three match. `tools/real_flash.py` rebuilds a flash from the printed
flash pages of a real consultant's report that a public pension board posts: 32 real funds ran end to
end, and the contributors picked agree with that board's own staff memo. Between them these runs exposed
six defects the sample could not (for example, two models naming a chart's only series differently, so
identical readings were discarded). Each is fixed and has a test.

## 3. Human review, warnings and blockers

The run is a LangGraph graph that pauses at a `review` node, checkpointed to SQLite in the run folder.
The reviewer works in a browser page or the command line, in the same or a later session: click any
figure to see its source, confirm a warning, rewrite or remove a narrative paragraph, finalize. Every
action records a name and time, and the draft is rendered and verified again after each one.

- A **blocker** means a required figure or check cannot be trusted: no flash, a failed footing check, a figure that does not match its source, no prior report (so no guideline limits). It cannot be confirmed away; the inputs must be fixed.
- A **warning** is safe to draft through: a missing manager report, a missing deck, a tie in ranking. The report states the gap in its own text.
- Some warnings **need a named confirmation** before finalizing: every chart-read value that reached the report, an unrecognised committee action, an ambiguous fund match, any figure a reviewer typed.

Flash-derived text cannot be edited in review: if a figure is wrong, the source file is wrong. The
page's assistant answers questions from the run's records and can draft wording, but has no tool to
confirm, change figures or finalize.

## 4. Next quarter, and when the inputs change

**Same contract, new data:** nothing to do. Files are classified by content, not name; the client name,
code, benchmark label, guideline limits and policy range are read from the flash and the prior report;
sleeves, funds and section titles come from the data. The tests run 1Q26 and a second client unedited.

**When the contract shifts:** a moved column or reordered rows are tolerated because tables are read by
label. A third sleeve gets its own section. A renamed label becomes a blocker naming the figure that
could not be read; nothing prints as a guess or a silent "n/a". The labels the code depends on are in one place, `contracts.py`;
changes to the report's format go in `template.toml`.

## Shorter points

- **Architecture.** A plain pipeline of typed stages. The draft is data, and every figure carries a claim id, so the PDF, the manifest and the review page are three views of one object. LangGraph is used where it earns its place: the review pause and the write–check–judge loop.
- **Traceability.** `manifest.json`: 562 claims for 4Q25, each with file and sheet/cell, page or slide, the formula if computed, a verified flag and the output page.
- **Entity resolution.** Explicit rules in `entities.py` (legal suffixes, numerals as words or Roman, abbreviations, punctuation). Equal canonical keys merge; near matches are reported and never merged; the trace is in the manifest. The Ironwood report, labelled "Fund 3", resolves to Fund III.
- **Missing evidence.** Meridian Opportunity Fund V is the largest detractor and has no manager report. The report says so in the same words the prior report used for the same situation.
- **Where the sample and the SPEC pull apart, the SPEC won.** The prior report's Market Update sets the Portfolio's quarter beside the deck's market return; §1.10 says not to mix the series, so this report keeps them apart and says why. The prior report rounds fund dollars to thousands; this one prints exact dollars, since the top bar is exact reconciliation.
- **Reproducibility.** Figures, selection, roles, compliance and structure are identical across clean runs, and the PDF is byte-identical (tested). Prose is identical on re-runs because model answers are cached by a hash of the request; current Claude models do not accept a temperature setting, so a clean run can word a sentence differently. Chart readings are the one soft spot: two clean runs could read 7.7 and 7.8. Agreement between two models, rounding to one decimal and mandatory human confirmation narrow that but do not remove it.
- **Deliberately left out.** OCR for scanned reports (a warning instead). A model-proposed mapping when a label is renamed (a blocker is safer). Word output. A vector database.
- **Time and cost.** 4Q25 with both providers: 39 seconds and about $0.36 of Claude usage (OpenAI tokens are counted but not priced); with no key, 4 seconds.
- **With more time.** A prior-report reader for limits stated in prose; a visual diff of the PDF against the prior quarter; correcting a single chart value in review.
