# Engineering write-up

## Deterministic code and model judgment

An analyst should be able to reproduce the portfolio results from the source files. Python owns file
selection, contribution rankings, IC approval and reversal logic, reconciliation, compliance, and
exhibits from structured data. It builds numerical statements from typed values that carry their
source cells and any formula. For example, the $456.8M committed-or-approved figure comes from the
flash commitment total plus two open IC approvals. Approvals already reflected in funded holdings
are excluded from that addition.

Models summarize manager reports, commitment strategy documents, and the house-view deck. The
writer cites numbered passages per sentence. Code checks numeric tokens and likely proper names
against those passages. A model then judges whether the evidence supports each sentence. When both
providers are configured, Claude writes and OpenAI judges. Unsupported wording is retried up to
twice and can be withheld. This is a filter for unsupported prose, and the reviewer still owns the
judgment. Without keys, the portfolio report still runs and identifies which narrative is unavailable.

Market chart readings are model estimates or transcriptions from images. With both readers
configured, code requires corroboration before keeping a value. It selects every point in a short
series or the endpoints in a longer series and prints them in a source-linked table. The market
writer summarizes context in words. The table marks estimates and routes each exhibit's values
to a reviewer for confirmation against the deck.

## Verification and repeatability

The pipeline checks cash roll-forwards, fund-to-sleeve sums, sleeve-to-portfolio sums, cross-sheet
market values, and whether diversification weights sum to 100%. A blank cash movement can represent
zero if it still reconciles, as can a blank income, fee, or appreciation cell. Balances require
explicit numbers. A separate
pass re-reads direct workbook claims, checks numerical formatting, and compares PDF text within
the rendered bounds of table figures and prose blocks. Cross-document comparisons flag disagreements
between the flash and supporting documents for review.

Golden tests assert the 4Q25 rankings, dollar contributions, commitment activity, and compliance
against worked answers. Tests cover five generated clients with separate expected answers, including
shifted workbook layouts, a zero-NAV holding, and approvals that cross reporting periods.
Other tests exercise missing evidence and an input that changes after review.
The suite also reads its own output as next quarter's prior report. A separate real-data smoke test
used a reconstructed flash with 32 funds from a public pension board packet.

Two no-key runs in separate output folders produce identical PDFs and manifests. The portfolio
figures, roles, compliance, and structure are deterministic. The model cache reuses exact request
results locally. An initial pair of fresh two-provider CPERS runs matched all 545 structured
numeric claims but differed on which market figures appeared. The table now fixes the selection
rule and removes numerical claims from model-written market commentary. A fresh image reading
can still vary, especially where the value must be estimated from the chart axis. In a second
pair of fresh two-provider CPERS runs, all 38 selected market figures and 545 portfolio figures
matched in both value and order. The run exports chart readings with the source deck's SHA-256.
Replay rebuilds those readings against the same deck without model calls for chart extraction.
It requires fresh confirmation and does not freeze the narrative.

A fresh two-provider CPERS run makes 28 model calls, takes about 40 seconds, and costs under $0.50.
A run without keys takes a few seconds.

## Human review

The report stops at a LangGraph review checkpoint in SQLite. A reviewer can inspect claims and
their locators, view the source chart, correct and reconfirm a reading, and edit or remove narrative.
The audit history keeps the original chart value, replacement, reviewer, and reason. Portfolio figures are corrected
in the source and regenerated. The reviewer supplies a name for each action, which is recorded
with a timestamp. The optional assistant can look up evidence and propose wording for the reviewer.

A failed reconciliation, missing required data, or changed source file blocks finalization. A
missing manager report permits a draft with the gap disclosed. Chart readings and other flagged
judgment calls require named confirmation. Approval rechecks the selected input hashes and verifies
the candidate PDF before publishing it under the final filename.

## Running the next quarter

Give the program the client code and quarter. Discovery uses workbook headers and document
text, with filename fallbacks for some identifiers. The workbook supplies the client and
benchmark. The prior report supplies policy and compliance limits. Tables are read by labels
within the supported layout, so changing the number of funds or shifting rows within the tables
does not require a code change. A renamed required field can block the report rather than silently
fill in a value.

`template.toml` controls section order, style, and standing copy. A new exhibit type or an
unsupported compliance layout requires code. The format and scope were chosen around the supplied
PMR. Where the prior report puts portfolio performance beside the house-view return series, this
report keeps the two series distinct as directed by the spec.

## Architecture and limits

The structured draft drives the PDF, manifest, and review page. The manifest records claim
locators, formulas where applicable, recheck status, and output pages. Fund matching uses explicit
normalization rules. For example, “Fund 3” matches “Fund III,” while a near-match stays unresolved.
Conflicting manager reports and competing market decks are withheld and surfaced for review.
Allocation histories must match both closing NAV and target, and conflicting histories are withheld.
Meridian still appears as the largest detractor, with a notice that no manager commentary was
available.

Three inputs outside the sample's shape are handled with a named confirmation, not a failure. Guideline
limits written as sentences are read where the prior report has no compliance table. A scanned manager
report is transcribed by a model and used for wording only, because a transcribed figure is ungrounded.
A deck exported to PDF has its pages rendered so charts drawn as vectors are read like images, and a
native PowerPoint chart is read by code from its stored data. Scans are not read without a key. A limit
stated as a formula is flagged and not applied, so that check blocks.
A next improvement would be a deterministic extraction method for
common chart layouts so re-created market figures are less dependent on model readings.
