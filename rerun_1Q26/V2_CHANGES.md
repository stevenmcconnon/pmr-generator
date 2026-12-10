# v2: what changed, and what else has the same shape

v2 is branch `v2`, started from tag `v1`. Its output from the same inputs is in `v2_output/`. 81 tests pass.

## The fix

**Allocation Over Time.** When exactly one allocation history reaches the reporting quarter and its closing figures
differ from the flash, v2 draws the exhibit from the history as supplied, says in the report that the closing figures
differ, and raises an item that needs a named confirmation and names both figures and their cells. Two competing
histories are still withheld. Where no usable history exists, the section stays in the report with one line saying so.

## Two things the note said v1 missed, now caught

- **Restated history.** The prior report is the baseline (§1.12). v2 reads the allocation table the prior report
  printed and compares it with the history. Here it finds all 8 earlier quarters restated (4Q25 target $512M, printed
  last quarter as $496M), says so in the report, and asks for a named confirmation.
- **Dated market exhibits.** Where a time-axis exhibit's latest point is earlier than the reporting quarter, v2 says
  so under the Market Update and warns the reviewer to check the deck is current. Here: slides 5, 8 and 9 end at 4Q25.

## How the v2 output differs from v1's

- A 13th page: the Allocation Over Time section, with the chart, "$496M to $515M" for the target, the flash's $501.2M
  beside it, and one sentence for each of the two disagreements.
- Under the Market Update: "The deck's time-series exhibits end at 4Q25, before the Quarter this report covers; the
  figures taken from them above are as of 4Q25."
- Tidewater's line now reads "had no market value remaining at Quarter-end ($0.0M); the flash reports a 5.25% net
  return for the Quarter on its residual balance. The Investment Committee log for the Quarter records: 'Note
  completion of final wind-down and termination of the Fund'." The quotation is a claim tied to its log cell.
- The overview no longer reads "a since-inception net IRR of n/a". It says the flash does not report the two figures,
  that they are shown as n/a below, and that they are flagged for the reviewer.
- Review: 9 items to confirm (v1 had 7) and one new warning for the dated exhibits.
- Every other figure is identical: same funds, roles, totals, compliance results and 19 chart values. The two blockers
  for the IRR and the multiple remain, correctly, so v2 is also held at draft. Narrative wording differs, as it does
  between any two runs.

## The shape of the problem

A rule written to **choose between candidates** was also deciding **whether to show anything**. With one candidate, a
disagreement between two sources was settled by silently dropping one of them, and the report did not say so. The
project's own stated rule is the opposite: cross-document disagreement is flagged and never changes or removes a figure.

Other places with that shape:

| Where | v1 behaviour | v2 |
|---|---|---|
| A manager report whose fund name matches no holding (`pipeline._load`) | Marked "ignored" in the inventory only. If it belonged to a featured fund, the report would print "No manager report was supplied", which would be false. | Raises a warning naming the file. |
| A return horizon blank for the portfolio or benchmark (`compute.py`) | Dropped from the TWR exhibit with no flag. | Raises a warning naming the horizon. |
| No allocation history, or two that conflict | Section and contents entry disappear. | Section stays with a notice. |
| Every return horizon blank | The TWR section disappears. | Not changed: flagged by the new warning, but the section still disappears. |
| Chart readings the two models do not corroborate | Dropped, with a warning that counts them. | Unchanged; already flagged. |
| Competing decks or competing manager reports for one fund | Withheld, flagged for confirmation, section stays with a notice. | Unchanged; this is a real ambiguity and already visible. |

A smaller change of a different kind: a fund at a zero closing balance is no longer worded as a holding, and where the
committee log has a note on that fund for the quarter, the report quotes it.

## Not changed, deliberately

- The IRR and multiple blockers. The figures are not in the inputs.
- Labelling the forecast year on the NOI growth figures. That changes the chart-selection rule and deserves its own
  tests; I would do it next.
- Detecting a reused deck by comparing its images with last quarter's. Last quarter's deck is not in the package, so
  v2 goes by the dates on the exhibits themselves.
- Carrying open approvals across log years. Only the 2026 log is supplied, and the fix needs the prior report's
  activity section read as data.
- A reviewer override for blockers. A named person could approve publishing without the IRR, with the reason printed
  in the report. I left it out because §1.15 makes a missing required figure a blocker, and a bypass should be your
  policy decision, not mine.

## Where the changes are

`compute.py` (allocation rule, restatement check, horizon warning), `report.py` (`_allocation`, `_fund_line`),
`narrative.py` (`_date_exhibits`), `prior_report.py` (allocation table), `ic_log.py` (committee notes), `pipeline.py` (unmatched report warning),
`template.toml` (four sentences), and three new tests. The committee-note quotation is checked by the 1Q26 run only; it has no test of its own yet.
