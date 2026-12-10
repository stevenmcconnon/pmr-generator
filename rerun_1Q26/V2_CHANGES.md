# v2: what changed, and what else has the same shape

v2 is branch `v2`, started from tag `v1`. Its output from the same inputs is in `v2_output/`. 79 tests pass.

## The fix

**Allocation Over Time.** When exactly one allocation history reaches the reporting quarter and its closing figures
differ from the flash, v2 draws the exhibit from the history as supplied, says in the report that the closing figures
differ, and raises an item that needs a named confirmation and names both figures and their cells. Two competing
histories are still withheld. Where no usable history exists, the section stays in the report with one line saying so.
(`compute.py`, `report._allocation`, `template.toml`, one new test.)

## How the v2 output differs from v1's

- A 13th page: the Allocation Over Time section, with the chart, "$496M to $515M" for the target, the flash's $501.2M
  beside it, and the sentence flagging the difference. One more item to confirm (8 instead of 7).
- Tidewater's line now reads "had no market value remaining at Quarter-end ($0.0M); the flash reports a 5.25% net
  return for the Quarter on its residual balance."
- Every other figure is identical: same funds, roles, totals, compliance results and 19 chart values. The two blockers
  for the IRR and the multiple remain, correctly. Narrative wording differs, as it does between any two runs.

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

A second, smaller change of a different kind: a fund at a zero closing balance is no longer worded as a holding.

## Not changed, deliberately

- The IRR and multiple blockers. The figures are not in the inputs.
- Dating the market figures and labelling the forecast year. That changes the chart-selection rule and deserves its
  own tests; I would do it next.
- Comparing restated history against the prior report, and carrying open approvals across log years.
- A reviewer override for blockers. A named person could approve publishing without the IRR, with the reason printed
  in the report. I left it out because §1.15 makes a missing required figure a blocker, and a bypass should be your
  policy decision, not mine.
