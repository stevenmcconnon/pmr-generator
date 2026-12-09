# Engineering write-up

## Deterministic code and model judgment

The line is "would two careful analysts get the same answer?" If yes, it is code. Python owns file
selection, contribution rankings, IC approval and reversal logic, reconciliation, compliance, and
every exhibit built from structured data. Each figure is a typed value carrying its source cells and
formula: the $456.8M committed-or-approved figure is the flash total plus two open IC approvals.

Models summarize manager reports, strategy documents, and the house-view deck. The writer cites
numbered passages per sentence. Code checks every number and proper name against those passages,
then a model judges whether they support the sentence. With both keys, Claude writes and OpenAI
judges. Unsupported wording is retried twice, then withheld. Without keys, the portfolio report still
runs and says which narrative is unavailable.

Chart values exist only in pixels. With both keys, both models read each chart and code keeps a value
only when they agree. Code, not the model, chooses which readings the Market Update states: the latest point of each
series over time, or the first series across categories. The writer places each one by reference and
code prints the value, so the prose reads like the prior report's and still states the same figures
on every run. Each stated reading is a claim with its slide and waits for a named reviewer; the other
readings stay in `chart-evidence.json` and never reach the report.

## Verification and repeatability

The pipeline checks cash roll-forwards, fund-to-sleeve and sleeve-to-portfolio sums, cross-sheet
market values, and that diversification weights sum to 100%. A separate pass re-reads every workbook
claim from its cell, recomputes each derived figure from its operand cells, parses each printed figure back, and reads the PDF text inside the rectangle
where that figure was drawn. Cross-document checks flag disagreement between the flash and supporting
documents; they never change a figure.

Regressions: golden tests pin the 4Q25 rankings, contributions, commitment activity, and compliance
to worked answers. Five generated clients with separately computed answer keys cover three sleeves, a
breach, shifted layouts, a zero-NAV holding, and approvals across years. Other tests damage the
inputs: a missing prior report, a renamed column, 200 extra files, an input changed after review. One
run used a 32-fund flash rebuilt from a public pension board packet.

Two no-key runs produce byte-identical PDFs and manifests. Model answers are cached by request, so
a re-run repeats its wording. With an empty cache the wording can differ, but not the figures. Eight
fresh readings of every chart gave the same 38 values; one unit label varied, and code now reduces a
unit to its symbol. Two fresh two-provider runs in empty folders then matched on every figure,
including the 19 in the market prose. Such a run takes one to two minutes and costs under $0.50.

## Human review

The run stops at a LangGraph checkpoint in SQLite, so review can resume later or from another
process. A reviewer opens any figure to see its source, views a chart beside its reading, corrects a
reading with a reason, and edits or removes narrative, each under a name. An edit that adds a figure
or name its sources do not state is refused. Portfolio figures cannot be
edited; the source is corrected and the report regenerated.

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
- **Missing evidence.** Meridian, the largest detractor, has no manager report. It appears with its
  figures and a notice.
- **Where the sample and the SPEC differ.** The sample's Market Update sets the Portfolio's quarter
  beside the deck's market return. §1.10 warns that deck indices and the client benchmark are distinct
  series, so this report keeps market and portfolio returns apart: a cautious reading, not a rule the
  SPEC states. The sample rounds fund dollars to thousands; this report prints exact dollars.
- **Judgment calls.** If the market prose cannot be verified, code still states the chosen chart
  readings in one plain sentence, so the figures do not depend on the model. A blank cash movement counts as zero
  only when the row still reconciles. Competing decks, manager reports, or allocation histories are
  withheld and flagged, never chosen silently.
- **Beyond the sample.** Three small readers handle inputs the sample lacks, each ending in a named
  confirmation: limits written as sentences, a deck exported to PDF, and native PowerPoint charts.
- **Deliberately left out.** Reading scanned reports: a model as OCR would breach §1.21 and yield
  ungrounded figures, and docling's first-run download is a risk on a live call. A model-proposed
  mapping for a renamed header: a blocker is safer. Word output. A vector database.
- **With more time.** Deterministic extraction for common chart layouts, and a visual diff of each
  PDF against the prior quarter.
