# Validate the first 50 Acts offline

This is a finite validation queue, not a crawler, an ingestion job, or a populated
database. It uses the exact priority order in [the manifest](../scripts/first_50_manifest.json);
the ranking is a proxy from judgment-summary title mentions, not a claim about citation
frequency in full judgments or an Act's present status. The command never connects to SSO
or other services, reads no credentials, and does not run Zeeker build, S3, or deployment.
It neither imports data nor decides the public database schema, gazette policy, website or
MCP interface.

## Prepare saved input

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
the receipt. Restart with an empty private state directory if the ruleset or
manifest changes.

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
