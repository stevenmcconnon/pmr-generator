# PMR generator

Generates a client's quarterly Performance Measurement Report from the files in `inputs/`. You give it
a client and a quarter; it finds the right files, computes every figure in code, drafts the report as a
PDF in the house format, and stops for a person to review and approve.

The generated 4Q25 report for CPERS is in [`output/`](output/), with its source manifest. The write-up
is [`docs/WRITEUP.md`](docs/WRITEUP.md). The original brief is in [`assignment/`](assignment/).

## Run it (Windows 11, Python 3.12)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

python -m pmr CPERS 4Q25          # generate the draft; prints the issues and the run folder
python -m pmr                     # or: open the review page and type the client and quarter there
```

On macOS or Linux use `python3.12 -m venv .venv` and `source .venv/bin/activate`; the rest is the same.

The inputs folder defaults to `inputs/`. To point at another package: `python -m pmr CPERS 1Q26 --inputs D:\unseen`.
Nothing in the code names a client, a quarter, a fund or a file.

**API keys.** Set `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` in the environment. Neither is required:

| Keys set | What you get |
|---|---|
| none | Every figure, the fund selection, compliance, all exhibits and the appendix. The manager commentary, strategy descriptions and market commentary are each replaced by one italic line saying they were not generated. |
| one of the two | The narrative as well, written and checked by that provider's model. Charts are read by one model. Without the OpenAI key, passage search is keyword-only. |
| both | Claude writes; charts are read by both models and only agreed values are used; the OpenAI model judges what Claude wrote; passage search adds embeddings. |

No docling is used, so nothing is downloaded on first run.

## What a run produces

Everything goes to `runs/<CLIENT>_<QUARTER>/`:

| File | What it is |
|---|---|
| `<CLIENT>_<QUARTER>_PMR_DRAFT.pdf` | The draft, marked DRAFT in the footer. |
| `<CLIENT>_<QUARTER>_PMR.pdf` | The final report, written only when a reviewer finalizes. |
| `manifest.json` | One entry per printed figure and per model-written sentence: file, sheet and cell (or page, or slide), the formula if computed, whether it was re-checked, and the page of the PDF it is on. Also the entity-resolution trace and every footing and cross-document check. |
| `review.json` | Blockers, warnings, who confirmed what, whether the report can be finalized, and the history of review actions. |
| `inventory.json` | Every file found in the inputs folder and why it was used or ignored. |
| `run.json` | SHA-256 of every input, package versions, models called, tokens, estimated cost, time, and how each narrative paragraph was written. |
| `checkpoint.sqlite` | The paused run, so review can continue later or from another process. |

## Review and approve

In the browser (`python -m pmr`): click any underlined figure to see its source; confirm warnings; edit
or remove a narrative paragraph; ask the assistant about the run; finalize. The Finalize button stays
locked while there is a blocker or an unconfirmed item.

From the command line:

```powershell
python -m pmr CPERS 4Q25 --preflight                       # which files would be used, and why
python -m pmr CPERS 4Q25 --status
python -m pmr CPERS 4Q25 --ack all --by "Your Name"         # confirm the items that need a person
python -m pmr CPERS 4Q25 --finalize --by "Your Name"
```

## Tests

```powershell
python -m pytest
```

50 tests, about 20 seconds, no network and no API key. They cover the 4Q25 answers, each rule on its
own, the narrative checks with a scripted model, damaged or unfamiliar input packages, and three whole
packages for other clients written by `tools/make_package.py` with an independently computed answer key. One test
runs the report twice in clean folders and compares the PDF and manifest byte for byte.

**Other clients.** `python tools/make_package.py lakeshore generated\lakeshore` writes a complete package
(flash, committee log, prior report, manager reports, a deck with chart images) for an invented client;
`harbor` and `ridgemont` are the other two. Run one with `python -m pmr LMEPF 2Q26 --inputs generated\lakeshore`.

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
