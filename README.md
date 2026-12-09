# PMR generator

Generates a client's quarterly Performance Measurement Report from the files in `inputs/`. You give it
a client and a quarter. It locates the inputs, computes the portfolio figures in code, drafts the
report in the prior quarter's style, and pauses for review. Models summarize cited passages and
read market chart images. A reviewer confirms those chart readings before approval.

Start with the [final 4Q25 CPERS report](output/CPERS_4Q25_PMR.pdf), its
[review status](output/review.json), and the [source manifest](output/manifest.json).
The [engineering write-up](docs/WRITEUP.md) covers the design and verification.

## Run it (Windows 11, Python 3.12)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

.venv\Scripts\python.exe -m pmr --check      # optional: confirm each API key can reach its model
.venv\Scripts\python.exe -m pmr CPERS 4Q25   # generate the draft and print review issues
.venv\Scripts\python.exe -m pmr              # open the local review page
```

The remaining examples use `python` for the virtual environment's interpreter. On macOS or Linux,
create it with `python3.12 -m venv .venv` and use `.venv/bin/python` for those commands.

The inputs folder defaults to `inputs/`. To point at another package: `python -m pmr CPERS 1Q26 --inputs D:\unseen`.
Client-specific report values and file selections are resolved at runtime.

**API keys.** Set `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` in the environment. Neither is required:

| Keys set | What you get |
|---|---|
| none | Portfolio figures, fund selection, compliance, portfolio exhibits and appendix. Manager commentary, strategy descriptions and the market update (including chart readings) are marked unavailable. |
| one of the two | The narrative as well, written and checked by that provider's model. Charts are read by one model. Without the OpenAI key, passage search is keyword-only. |
| both | Claude writes; charts are read by both models and only agreed values are used; the OpenAI model judges what Claude wrote; passage search adds embeddings. |

The Market Update states chart figures inline, as the prior report does. Code chooses which readings
are stated and prints their values; the model only places them. Readings that are not stated stay in
`chart-evidence.json` and do not reach the report.

No docling is used, so nothing is downloaded on first run. A scanned manager report (no text layer) is
reported and skipped.
The market deck may be a PowerPoint file or slides exported to PDF; a native PowerPoint chart is read from
its stored data without a model.

## What a run produces

The command line writes to `runs/<CLIENT>_<QUARTER>/`. The browser uses the same location for the
first run and adds `.2`, `.3`, and so on for later runs for that client and quarter.

| File | What it is |
|---|---|
| `<CLIENT>_<QUARTER>_PMR_DRAFT.pdf` | The draft, marked DRAFT in the footer. |
| `<CLIENT>_<QUARTER>_PMR.pdf` | The final report, written only when a reviewer finalizes. |
| `manifest.json` | One entry per printed figure and per model-written sentence: file, sheet and cell (or page, or slide), the formula if computed, whether it was re-checked, and the page of the PDF it is on. Also the entity-resolution trace and every footing and cross-document check. |
| `review.json` | Blockers, warnings, who confirmed what, whether the report can be finalized, and the history of review actions. |
| `inventory.json` | Every file found in the inputs folder and why it was used or ignored. |
| `run.json` | SHA-256 of every input, package versions, models called, tokens, estimated cost, time, and how each narrative paragraph was written. |
| `chart-evidence.json` | Portable chart readings, model provenance, and the selected deck's SHA-256. Exported when the report has chart readings. |
| `checkpoint.sqlite` | The paused run, so review can continue later or from another process. |

## Review and approve

In the browser (`python -m pmr`), the page opens at `http://127.0.0.1:8765`, or the next free port if
that one is taken. The Input folder field starts at `inputs/` or the folder supplied with `--inputs`;
enter another local folder path to switch packages. The Report list offers every client and quarter
found in that folder, so neither has to be typed. Generate draft rescans the folder and keeps earlier
browser runs available under Runs. Open Input files to see the files used and skipped, with the reason
for each decision. Select a section to jump to it and its related issues.

- **Sources.** Every sourced figure and statement is underlined, and in the prose carries a numbered
  chip. Hover for the file and cell, page or slide; click for the evidence inspector.
- **What a model produced is orange:** AI-written paragraphs, values read off chart images, and the
  assistant's answers and suggested wording.
- **Editing.** Select any text to ask the assistant about it, have it propose new wording, or edit the
  paragraph in place. An edit that adds a figure or name the paragraph's sources do not state is refused.
  A paragraph can also be removed.
- **Undo, redo and change history.** Any review change (an edit, a removal, a confirmation, a chart correction)
  can be undone and redone until the report is finalized. Change history lists every action with the reviewer's
  name and time; an undone change stays in the list, struck through. Nothing is erased from the record.
- **Charts.** The report's charts are drawn from the same data as the PDF: hover a mark for its exact
  value, click a legend entry to hide a series, or open the chart as drawn in the PDF.
- **Finalizing.** The tiles count blockers, items to confirm, warnings and confirmations. The Finalize
  button stays locked while there is a blocker or an unconfirmed item. Finalization checks the selected
  input hashes and verifies the candidate PDF before publishing it.

The review page is a local, single-user tool. It listens only on this computer (`127.0.0.1`) and has no
sign-in: the reviewer's name is recorded as typed, not verified. Do not expose it on a network as it is.

Chart figures open the original exhibit beside the reading. A reviewer can correct a numeric
reading in its existing unit, with a name and reason. The draft and manifest retain the correction
history, the exhibit needs confirmation again, and commentary that cited the changed exhibit is
withheld. Downloaded chart evidence preserves the original readings, independent of review edits.

To rebuild the same chart figures on another machine, use **Download chart evidence** in the run
or copy its `chart-evidence.json`. For example, use the [CPERS sample evidence](output/chart-evidence.json)
to generate in a separate output folder:

```powershell
python -m pmr CPERS 4Q25 --chart-replay output/chart-evidence.json --out runs_replay
```

Replay uses the saved values with the identical deck, even if the deck was renamed or there are
no API keys. It does not reuse approvals or freeze the narrative. Treat replay files as run
artifacts from a trusted source. The SHA-256 identifies the deck, and the reviewer still checks the
saved values against it. If the deck changed, generate without replay and confirm the new readings.

When competing outlook decks or manager reports match, identical copies are deduplicated. Distinct
candidates are withheld and flagged. Allocation history has to match both the target and NAV at
quarter-end within the workbook's rounding scale. If different histories satisfy both checks,
the report withholds the exhibit and lists the competing sources.

From the command line:

```powershell
python -m pmr CPERS 4Q25 --preflight                       # which files would be used, and why
python -m pmr CPERS 4Q25 --status
python -m pmr CPERS 4Q25 --ack ISSUE_ID --by "Your Name"    # after checking that issue against its source
python -m pmr CPERS 4Q25 --finalize --by "Your Name"
```

## Tests

```powershell
python -m pytest
```

The suite needs no network or API key. It covers the supplied CPERS 4Q25 package, five complete
synthetic packages, individual rules, and narrative checks with a scripted model. The synthetic
packages each have a separately computed answer key. A repeatability test compares the no-key PDF
and manifest byte for byte across separate run folders.

Run all five synthetic packages with `python -m pytest tests/test_generated.py`, or select one with
`python -m pytest tests/test_generated.py -k cedar`.

| Scenario | Client and quarter | Distinct test case |
|---|---|---|
| `lakeshore` | `LMEPF 2Q26` | Three sleeves and a manager NAV disagreement |
| `harbor` | `HCTRA 1Q27` | Reversals across two annual committee logs and a sector-limit breach |
| `ridgemont` | `RFRPF 3Q26` | Five funds with overlapping attribution roles |
| `cedar` | `CVPWF 4Q26` | Shifted workbook rows and columns, a liquidated fund with zero NAV, and explicit zero ex-US exposure |
| `summit` | `SCTPT 2Q27` | A carried approval, an approval already in the flash, and a leverage-limit breach |

To generate a package for the browser or command line, use `python tools/make_package.py cedar
generated/cedar`. Then enter `generated/cedar` in the app's Input folder field, or run
`python -m pmr CVPWF 4Q26 --inputs generated/cedar`.

**A real portfolio.** `tools/real_flash.py` rebuilds a flash workbook from the "Performance Flash Report"
pages of a consultant's report that a public pension board has posted, so the generator can be run on
real funds and figures (test tooling only; the PDFs are not kept in this repository):

```powershell
python tools/real_flash.py board_packet.pdf real_inputs\SCERS\flash_2Q26.xlsx
python -m pmr SCERS 2Q26 --inputs real_inputs\SCERS --out runs_real
```

## Where things are

| Path | What it does |
|---|---|
| `pmr/template.toml` | The report's format: section order, standing text, colours, selection rule, model names. Change the report here. |
| `pmr/discover.py` | Classifies every file by its content and picks the ones for this client and quarter. |
| `pmr/flash.py`, `ic_log.py`, `prior_report.py`, `documents.py` | Readers for the workbook, the committee log, last quarter's report, manager reports and the deck. |
| `pmr/entities.py` | The rules for deciding two labels are the same fund. |
| `pmr/compute.py` | Selection, contributions, commitments, compliance, footing checks. |
| `pmr/report.py`, `render.py`, `fmt.py` | Builds the draft with a source claim for every figure, and renders the PDF. |
| `pmr/llm.py`, `search.py`, `narrative.py` | Model calls, passage search, and the write → check → judge loop. |
| `pmr/verify.py`, `consistency.py` | Checks on the finished draft and between documents. |
| `pmr/pipeline.py`, `cli.py` | The run as a LangGraph graph with a checkpointed review pause; the command line. |
| `pmr/review_app.py`, `review.html`, `assistant.py` | The review page and its assistant. |

Model names are set in `pmr/template.toml` and can be overridden with `PMR_ANTHROPIC_MODEL`,
`PMR_OPENAI_MODEL` and `PMR_EMBEDDING_MODEL`. Model answers are cached in `.pmr_cache/`; delete the
folder to force fresh calls.
