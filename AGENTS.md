# Project context for a coding agent

Read this before changing anything. `README.md` has the run instructions; this file has the rules
and the decisions that are easy to undo by accident.

## What this is

An agent that generates a client's quarterly real-estate Performance Measurement Report (PMR) as a
PDF from a folder of source documents. The supplied sample is client CPERS, quarter 4Q25.

Read these first, in this order:

1. `assignment/README.md` and `assignment/SPEC.md`: the brief and the rulebook. Where the SPEC and
   the sample report disagree, the SPEC wins.
2. `README.md`: how to run it, what it produces, where each module is.
3. `docs/WRITEUP.md`: the design write-up.
4. `pmr/__init__.py`: the module map, in the order a run uses the modules.

## Set up and run

Windows 11 with Python 3.12 (on macOS or Linux use `python3.12` and `.venv/bin/python`):

```
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pytest               # 78 tests, about 50 seconds, no network or key needed
.venv\Scripts\python.exe -m pmr CPERS 4Q25       # generate a draft and print the review issues
.venv\Scripts\python.exe -m pmr                  # open the review page (port 8765, or the next free one)
```

API keys are optional and come from the environment: `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`.
`python -m pmr --check` confirms each key can reach its model. With no key the run still completes:
the model-written narrative and the chart readings are marked unavailable. A live run costs about $0.40.
Never print or commit a key.

## Hard requirements from the brief

- The run takes a client and a quarter and nothing else; it finds its own files in the inputs folder.
- It must run on Windows 11 with Python 3.12, with no code edits, on an unseen quarter and possibly a
  different client. Nothing may be hardcoded to CPERS or 4Q25.
- It must work with no API key (reduced output, never a crash).
- PDF parsing only with docling, PyMuPDF or pdfplumber. Model calls only to the Anthropic or OpenAI APIs.
- Under 15 minutes and a few dollars per run.
- Every figure is computed by code and traceable to a file and cell, page or slide. Models write
  narrative and read chart images only.
- No dependency beyond `pip install -r requirements.txt`; no Docker.

## How it works, in one paragraph

`python -m pmr CPERS 4Q25` runs a LangGraph pipeline: discover files → load → compute → write
narrative → render PDF → pause for human review → finalize. The draft is data: sections of blocks,
with every printed figure tied to a claim in `manifest.json`. Narrative paragraphs are written by one
model, checked by a deterministic gate (every number and name must be in the cited passage), then
judged by the other provider's model. Chart images are read by both models and a value is kept only
if they agree; code chooses which readings the Market Update prose states and prints their values
(the model only places them); readings not stated stay in `chart-evidence.json`; every chart value
that reaches the report needs a named human confirmation. Blockers stop finalization; warnings do not.

## Test data

- `inputs/`: the supplied CPERS 4Q25 package. `tests/test_golden.py` pins its answers.
- Generated packages: `tools/make_package.py` writes whole packages for five other invented clients
  (three sleeves, a guideline breach, a five-fund book, two log files) with an independently computed
  answer key. `tests/test_generated.py` runs all five.
- A real portfolio: `tools/real_flash.py` rebuilds a flash workbook from publicly posted pension-board
  reports. The downloaded reports are not redistributed, so `real_samples/` and `real_inputs/` are
  gitignored; see the README to rebuild them.

## Known limits (deliberate; do not "fix" without asking)

- Guideline limits are read from the prior report's compliance table, or failing that from sentences
  ("may not exceed 40%", "the 35% limit"), which then need a named confirmation. A limit stated as a
  formula ("the greater of 40% or the index plus 10%") is flagged and not applied, so that check blocks.
- No OCR: a scanned PDF is reported with a warning and not read. Do not use a model to transcribe
  scans: SPEC §1.21 limits PDF reading to docling, PyMuPDF and pdfplumber, and §1.16 treats
  model-transcribed numbers as ungrounded. docling OCR is the permitted route.
- A deck exported to PDF is accepted (landscape pages plus outlook wording); pages holding a picture
  or vector drawing are rendered whole and read like chart images. A native PowerPoint chart is read
  by code from its stored data (no model), and still asks for confirmation.
- Chart readings can differ by a tenth between clean runs; that is why they need confirmation.
- The benchmark row is found by the word "benchmark" in its label.

## Conventions

- Make the smallest complete change; keep each module explainable on its own.
- Every new figure in the report must be a claim with a source locator; add a test that pins it.
- A final report is confirmed and finalized by a named person, never by the agent on its own.
