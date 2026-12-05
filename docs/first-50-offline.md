# Validate the first 50 Acts offline

This is a finite validation queue, not a crawler, an ingestion job, or a populated
database. It uses the exact priority order in [the manifest](../scripts/first_50_manifest.json);
the ranking is a proxy from judgment-summary title mentions, not a claim about citation
frequency in full judgments or an Act's present status. The command never connects to SSO
or other services, reads no credentials, and does not run Zeeker build, S3, or deployment.
It neither imports data nor decides the public database schema, gazette policy, website or
MCP interface.

## Prepare saved input

### Rehearse one Act with fixtures

Run the example from the checkout with the project environment active. Both
HTML files contain invented text and version metadata. Use a new directory for
each run. The command prints the verdict and returns a shell exit code.

```sh
work=$(mktemp -d)
python scripts/replay_act.py --act EA1893 \
  --detail examples/replay/detail.html --candidate examples/replay/candidate.html \
  --output "$work/run" --verbose
cat "$work/run/trace.jsonl"
```

Supply two local HTML paths to replay another saved pair. The CLI copies their
exact bytes into `raw/` before parsing. Its `provenance.json` records file roles,
lengths, hashes and replay time. Every receipt identifies the run and marks its
source as local replay. HTTP status and retrieval time require separate capture
evidence. Store runs on private local disk outside Git and synced folders.

* `coverage.json` lists expected TOC anchors from the detail page, observed body
  anchors and substantively extracted anchors, separately for sections and
  schedules. It lists explicit omissions, heading-only entries, extra anchors
  and gaps. An unreadable inventory is `null`. Split sections count once.
* `review/fragments.json` contains the extracted candidate text even for partial
  inputs. `review/validation.json` records the verdict, reasons and displayed
  versions. Exit **0** means the fixture passed the structural checks. Exit **1**
  calls for review, including missing text or uncertain version. Exit **2**
  means the run could not finish. A run interrupted before the verdict can
  retain its inputs. Use a fresh output directory to retry.
* `--verbose` writes `trace.jsonl` inside that run directory. Each line carries
  the run ID, Act, mode, UTC timestamp, elapsed milliseconds and stage outcome.
  Look for the two input sizes, parsed and expected counts, and final reasons.
  Full missing-ID lists are in the coverage receipt. Raw source bytes and
  extracted text belong in their respective private files. Directories are
  owner-only (0700) and files are 0600.

The one-Act rehearsal compares page metadata with the replay date as an upper
bound. It cannot establish original retrieval, publisher delivery or currency.
Its outputs use a separate format from the first-50 capture inputs below.

### Validate saved original responses

Use a private local input directory outside Git and synced folders. For each ranked Act
you have separately obtained evidence for, give it a folder named for its exact Act ID.
The three fixed inputs for the Evidence Act, for example:

```text
incoming/
  EA1893/
    detail.html
    whole-document.html
    capture.json
```

* `detail.html`: the saved current Act detail response, used as the independent
  reference for its selected version and table of contents. It can be an initial
  lazy-loaded page; only its identity and navigation are used.
* `whole-document.html`: the saved response for the documented Whole Document view,
  not a browser-rendered fallback, print picker, PDF, or reconstructed HTML. The
  provenance URL must be the same current Act path with `WholeDoc=1`. If present,
  `ValidDate=YYYYMMDD` must match the selected timeline date. The page must itself
  confirm Whole Document mode. If actual delivery uses different markup, do not
  alter the saved bytes to force a pass.
* `capture.json`: a local record from the capture process, with exactly these two
  top-level roles. For each, record the actual URL and HTTP code, the UTC retrieval
  timestamp, and the lowercase SHA-256 of the original saved UTF-8 HTML bytes
  (for example, compute each with `shasum -a 256`, without normalising the bytes).

Illustrative metadata shape only; the placeholders must be replaced with facts
from the capture, not reconstructed guesses:

```json
{
  "detail": {
    "source_url": "https://sso.agc.gov.sg/Act/EA1893",
    "retrieved_at": "<actual UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form>",
    "sha256": "<actual SHA-256>",
    "http_status": 200
  },
  "whole_document": {
    "source_url": "https://sso.agc.gov.sg/Act/EA1893?WholeDoc=1",
    "retrieved_at": "<actual UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form>",
    "sha256": "<actual SHA-256>",
    "http_status": 200
  }
}
```

## Run or resume

From the checkout, with the project's dependencies already installed (no
dependency installation is part of this procedure):

```sh
/path/to/existing/venv/bin/python scripts/first_50_offline.py \
  --input-dir /private/local/path/incoming \
  --state-dir /private/local/path/first-50-state
```

Do not pass the same directory or nest the directories. The command creates a
missing state directory (its parent must exist), or requires an existing owner-only
0700 directory outside the checkout; its receipt and lock are mode 0600. It
scans only manifest IDs, in order. There is no Act selector, discovery, recurrence,
network fallback, or expansion beyond 50. The receipt `report.json` contains
ranks, statuses, separate effective/as-at/retrieval dates, capture URLs and hashes,
and typed evidence for each provision or schedule anchor. It does not copy source
text. A single writer atomically checkpoints after each Act. On rerun, unchanged
validated captures are reused only after checking all three input hashes;
pending, rejected, changed, and missing captures are reconsidered. Do not edit
the receipt. The revised body checks use ruleset 2. Keep a ruleset 1 receipt
in place and use a fresh private state directory to revalidate the same inputs.
Use a fresh directory when the manifest changes as well.

* Exit **0** and `all_50_validated: true`: all 50 passed this offline gate.
* Exit **1**: at least one ranked Act is pending (missing inputs) or rejected.
  `scan_complete: true` means only that all 50 were checked, not that any passed.
* Exit **2**: the command could not proceed (for example, invalid state or a
  concurrent writer). An interrupted scan may keep old rows beyond
  `checked_prefix`; do not treat them as revalidated in that scan.

## What the receipt can and cannot prove

It checks that the two captures name the same Act, current selected timeline row,
effective date, and displayed as-at date, with dates consistent with the saved
retrieval. It checks the candidate's ordered section and schedule anchors against
the independent TOC and requires body text rather than heading-only entries.
Recognised explicit repeals/omissions are accounted for as markers, not in-force
text. Missing tail, schedule text, unknown modes, duplicates, and unresolved
legislation placeholders fail closed. It is structural evidence, not a
line-by-line accuracy check: truncated text inside an otherwise populated unit or
omissions present in both TOCs may not be detected. Source URLs, HTTP statuses
and timestamps are operator-recorded provenance, not online attestations.
Validation is against the captured version, not proof that it remains current.

Saved rendered long examples can check the structure, but are not real Whole
Document responses: the documented live route, its exact current-version
delivery, and the 50 real inputs are not verified by this offline work. No
collection was scheduled, and actual saved HTML belongs outside Git.
