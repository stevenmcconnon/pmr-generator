# Engineering write-up

## Deterministic code and model judgment

The line is "would two careful analysts get the same answer?" If yes, it is code. Python owns file
selection, contribution rankings, IC approval and reversal logic, reconciliation, compliance, and
every exhibit built from structured data. Each figure is a typed value carrying its source cells and
formula. For example, the $456.8M committed-or-approved figure is the flash commitment total plus two
open IC approvals, excluding approvals already funded.

Models summarize manager reports, commitment strategy documents, and the house-view deck. The writer
cites numbered passages per sentence. Code checks every number and likely proper name against those
passages, then a model judges whether the passages support the sentence. With both keys, Claude
writes and OpenAI judges, so the check is independent. Unsupported wording is retried twice, then
withheld. Without keys, the portfolio report still runs and says which narrative is unavailable.

Chart values exist only in pixels. Both models read each chart and code keeps a value only when they
agree. Code selects every point of a short series or the endpoints of a longer one and prints them in
a source-linked table; the market commentary is words only. Each exhibit waits for a named reviewer.

## Verification and repeatability

The pipeline checks cash roll-forwards, fund-to-sleeve and sleeve-to-portfolio sums, cross-sheet
market values, and that diversification weights sum to 100%. A separate pass re-reads every workbook
claim from its cell, parses each printed figure back, and reads the PDF text inside the rectangle
where that figure was drawn. Cross-document checks flag disagreement between the flash and supporting
documents; they never change a figure.

Regressions: golden tests pin the 4Q25 rankings, dollar contributions, commitment activity, and
compliance to worked answers. Five generated clients with separately computed answer keys cover three
sleeves, a breach, shifted layouts, a zero-NAV holding, and approvals across years. Other tests damage
the inputs: a missing prior report, a renamed column, 200 extra files, an input changed after review.
The suite also reads its own PDF back as next quarter's prior report. A smoke test ran a 32-fund
flash rebuilt from a public pension board packet.

Two no-key runs in separate folders produce byte-identical PDFs and manifests. Figures, roles,
compliance, and structure are deterministic. Model answers are cached by request, so a re-run
repeats its wording. With an empty cache the wording can differ, and a chart value estimated from an
axis can move by a tenth; that is why chart values need confirmation. A fresh clone with an
empty cache, run with both providers, reproduced all 545 portfolio figures and all 38 market figures
of the submitted report. That run made 28 model calls, took about a minute, and cost under $0.50.

## Human review

The run stops at a LangGraph checkpoint in SQLite, so review can resume later or from another
process. On the review page a reviewer opens any figure to see its source, views a chart beside its
reading, corrects a reading with a reason, and edits or removes narrative. Portfolio figures cannot
be edited; the source is corrected and the report regenerated. Every action records a name and time.

A blocker means a required figure cannot be trusted: a failed reconciliation, missing required data,
a changed source file. A warning is safe to draft and is stated in the report, such as a missing
manager report. Chart readings and other judgment calls need a named confirmation. Finalization
re-hashes the inputs used and verifies the candidate PDF before publishing it.

## Running the next quarter

Give it the client and quarter. Discovery classifies files by content: workbook headers, document
text, and the client named inside. The workbook supplies the client and benchmark; the prior report
supplies limits, policy range, and standing text. Tables are read by label, so a different fund
count, a third sleeve, or shifted rows need no code change. A renamed required header blocks instead
of printing a guess.

`template.toml` controls section order, style, and standing copy. A new exhibit type or a new
compliance guideline requires code.

## In brief

- **Architecture.** A pipeline of typed stages. The draft is data, so the PDF, manifest, and review
  page are three views of one object.
- **Tool choices.** PyMuPDF, not docling: the PDFs have text layers, PyMuPDF gives the positions the
  output check needs, and a cold run downloads nothing. LangGraph for the two places with real
  control flow: the review pause and the bounded write-check-judge loop. ReportLab because it can
  write byte-identical PDFs.
- **Traceability.** `manifest.json` holds one entry per printed figure and model-written sentence:
  file, cell, page or slide, formula, recheck status, and output page.
- **Entity resolution.** Explicit rules in `entities.py`. "Fund 3" matches "Fund III"; a near-match
  stays unresolved and is flagged. The trace is in the manifest.
- **Missing evidence.** Meridian is the largest detractor and has no manager report. It appears with
  its figures and a notice, and no invented commentary.
- **Where the sample and the SPEC disagree, the SPEC won.** The sample's Market Update compares the
  Portfolio's quarter with the deck's market return; §1.10 says not to mix the series, so this report
  keeps them apart. The sample rounds fund dollars to thousands; this report prints exact dollars.
- **Judgment calls.** Market figures sit in a table, not in the prose as the sample has them: a
  fixed selection rule repeats, model-chosen figures did not. A blank cash movement counts as zero
  only when the row still reconciles. Competing decks, manager reports, or allocation histories are
  withheld and flagged, never chosen silently.
- **Beyond the sample.** Three small readers handle inputs the sample does not contain, each ending in
  a named confirmation: limits written as sentences, a deck exported to PDF, and native PowerPoint
  charts. Chart readings can also be replayed against the identical deck.
- **Deliberately left out.** Reading scanned reports: a scan is reported and skipped. Using a model as
  OCR would breach §1.21 and yield ungrounded figures (§1.16); docling's OCR is the permitted route,
  and its first-run download is a risk on a live call for an input the sample does not contain. A model-proposed mapping for a renamed header: a blocker is safer. Word
  output. A vector database: one document's passages fit in memory. Limits stated as a formula are
  flagged, not applied.
- **With more time.** Deterministic extraction for common chart layouts, and a visual diff of each
  PDF against the prior quarter.
