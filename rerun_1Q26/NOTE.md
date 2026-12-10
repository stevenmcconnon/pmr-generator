# 1Q26 re-run of v1: what happened

**The run.** v1 is tag `v1` (commit `1b9f2d2`). I cloned the tag into an empty folder, installed it, and ran
`python -m pmr CPERS 1Q26 --inputs <supplied inputs folder>` with both keys set. Nothing was edited. It finished in
67 seconds for about $0.32 and wrote a 12-page draft that cannot be finalized: 2 blockers, 7 chart confirmations,
3 warnings. Everything it produced is in `v1_output/`.

## What worked

- **Files and the committee log.** It chose the right flash, log, deck, prior report and nine manager reports. It found
  the three CPERS approvals of the quarter ($35M, $30M, $18M) and ignored the same funds approved for other clients and
  the two CPERS approvals dated after quarter-end: $539.8M across 17 positions (14 in the flash plus 3).
- **Selection and figures.** I recomputed the roles by hand: Cornerstone +$1,825,000 (largest contributor and
  position), Kestrel +$1,147,000, Redwood −$950,000 (also second-largest position), Silverline −$316,000. All 92
  footing checks and 9 cross-document checks pass and all 600 claims carry a source (`manifest.json`).
- **Missing evidence.** Kestrel is featured and has no manager report; the report says so and invents nothing.
- **Charts.** The deck's seven images are byte-identical to 4Q25's, and the 19 values v1 stated equal the 19 it stated in its own 4Q25 run.

## What did not, and why

1. **Since-inception IRR and equity multiple print "n/a", with two blockers.** The root cause is the input: both
   columns are blank on every row of the 1Q26 flash, workbook and PDF. v1 behaved as designed (§1.15). It did not
   compute them or carry forward last quarter's 9.3% and 1.45x.
2. **The Allocation Over Time section is missing. Here v1 was too strict.** v1 accepts an allocation history only if its
   closing target and NAV both match the flash. The history gives a 1Q26 target of $515M; the flash gives $501.2M. The
   rule was written to choose between competing files. With one file it acted as a gate: the exhibit and its heading
   were dropped, and the only trace was a warning that named neither figure.

## What I think is wrong or unsupported in the output

- **Tidewater** reads "returned 5.25% net … with a market value of $0.0M". That is the flash, but the fund was
  terminated in the quarter (log item 7908) and its manager presents no percentage. The report does not say so.
- **Market figures are undated.** The exhibits are last quarter's, labelled 25Q4, under a 1Q26 title, and the report
  states them as current. The NOI growth figures are the chart's 2025 series, not labelled as such.
- **The allocation history restates earlier quarters** against the 4Q25 report (4Q25 target $512M, printed last
  quarter as $496M). v1 does not compare the two.
- **Prose varies between runs; figures do not.** One run could not corroborate eight forecast readings on slide 6;
  none of them reaches the report.
- **Approvals older than the supplied log.** Only the 2026 log is supplied. Both 4Q25 approvals are now in the flash,
  so the totals are right here, but v1 reads approvals only from the logs it is given.
