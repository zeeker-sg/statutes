# Offline artifact-first statutes batch ingestion

Use one manifest for all the already-acquired PDF, detail, Whole Document and series
responses. This is an offline, private SQLite staging tool, not an SSO fetcher or a
Zeeker publication adapter. Original bytes are the primary record; schema and
parsers can evolve without needing another request to the publisher.

```sh
python -m scripts.ingest_captures --manifest /private/capture-manifest.json \
  --root /private/artifact-directory --output /private/stage.sqlite
```

The output must be a new file outside Git. All paths in the manifest are relative
to `--root`. Poppler `pdftotext` and `pdfinfo` must already be installed. There is
no download fallback or deployment. The result is mode 0600. Keep the manifest
and resulting SQLite private: the database embeds the original source bytes.

## Manifest v1

Illustrative invented entries (replace hash, size and metadata with actual
receipts; don't invent a capture timestamp for manually supplied files):

```json
{
  "version": 1,
  "artifacts": [
    {
      "act": "EA1893", "title": "Evidence Act 1893",
      "edition": "2026-01-01", "rank": 1, "role": "pdf",
      "origin": "capture", "status": "saved", "path": "EA1893/edition.pdf",
      "sha256": "<actual 64 hex SHA-256>", "bytes": 12345,
      "source_url": "https://sso.agc.gov.sg/Act/EA1893?ValidDate=20260101&ViewType=Pdf",
      "final_url": "https://sso.agc.gov.sg/Act/EA1893?ValidDate=20260101&ViewType=Pdf",
      "retrieved_at": "2026-01-02T00:00:00Z",
      "http_status": 200, "content_type": "application/pdf"
    },
    {
      "act": "EA1893", "edition": "2026-01-01", "role": "whole_document",
      "origin": "capture", "status": "failed", "error": "timeout"
    }
  ]
}
```

Use `origin: manual` for a local PDF without original exchange receipt,
`synthetic` for fixtures. `receipt_status` distinguishes a recorded response
from unconfirmed provenance; it is not independent network attestation.
Roles are `pdf`, `detail`, `whole_document`, `series`. Keep missing and failed
artifacts in the manifest; they are rows, not silently dropped. Preserve actual
publisher edition URLs including query and anchor. A manually assigned edition
is independent from the printed PDF imprint.

## Greedy but evidence-aware

1. Commit **all bytes first**, deduplicated by SHA-256 in `blobs`. A receipt
   mismatch is retained as quarantined (not parsed); unavailable inputs have
   explicit outcomes. A later parser crash cannot erase previously retained
   inputs. The original manifest is embedded with its digest.
2. Extract physical PDF page texts with two Poppler modes. Persist layout and raw
   text and their digests before section inference. Compare physical page count
   independently with pdfinfo. Preserve printed imprint and review reasons.
3. Locate the arrangement and operative body, retain printed unit candidates,
   ranges of explicit repeal, missing units, ambiguous numbered candidates,
   section/schedule labels and physical pages. Candidates may include running
   headers and adjacent navigation; a TOC-heading match is **not a verified
   transcription**. Preserve all page text, even if candidates cannot be
   located. Every candidate is private review material.
4. For HTML, retain the exact href and resolved URL based on the saved source,
   plus independently extracted body fragments, TOC evidence and unresolved
   placeholders. `unit_link_candidates` joins a printed PDF label to an
   **observed** same-Act, same-edition HTML link when available. It never
   manufactures a URL for a missing publisher link. The join is a candidate,
   not confirmation of equivalent text or edition.
5. Record parser failures and partial results, never publish. Build a fresh
   snapshot from the aggregate manifest to reprocess a changed adapter; logical
   results should be repeatable for identical inputs and extractor versions.

Exit 0: all artifact bytes match and all returned parsed-review; still private
candidate evidence. Exit 1: partial/missing/quarantined/parser-error rows retained.
A fatal manifest/schema/setup problem stops with a nonzero exit. If interrupted,
`batches.state` remains retaining or parsing, not finished-review. SQLite integrity
and foreign keys are checked before completion.

```sql
SELECT act, edition, role, retained_status, receipt_status, parse_status, issue
FROM artifacts ORDER BY id;

SELECT a.act, u.kind, u.status, count(*) FROM pdf_units u
JOIN artifacts a ON a.id=u.artifact_id GROUP BY 1,2,3 ORDER BY 1,2,3;

SELECT * FROM unit_link_candidates ORDER BY act,label;
```

The snapshot is not a public Statutes database. Final Zeeker schema, currency,
HTML/PDF content agreement, exact navigation and complex layout remain review
gates. The objective is to make the raw source and whatever was extracted
available immediately, while preserving the evidence needed to improve it.

## Independent readback of a finished snapshot

```sh
python -m scripts.verify_capture_stage --database /private/stage.sqlite \
  --root /private/artifact-directory
```

This read-only receipt recomputes manifest, raw BLOB and page-text SHA-256s,
checks the manifest row inventory, SQLite integrity and foreign keys, optionally
compares every retained artifact to its local original, and reports a logical
snapshot digest plus aggregate parse/coverage counters. It emits no raw text
or BLOBs. Compare the logical digest across repeat builds; an integrity pass
does not imply complete parsing or legal accuracy. A partial-review snapshot can
pass integrity without becoming publishable.

### Runner receipt reconciliation

Existing captures may lack the original response MIME or final URL. Preserve
the fields actually present: `incomplete-receipt` means missing evidence,
whereas `conflicting-receipt` means a supplied field contradicts the expected
response. Neither is a verified publisher exchange. Hash/size-verified bytes
are retained and reviewed in both cases. Ledger timestamps using a space
separator are normalized to UTC ISO T only after validation; the original
receipt JSON remains unchanged.

Editions accept ISO or compact date form; an Act identifier accidentally copied
into an edition is not a date. Historical receipt adapters must reconcile the
recorded URL's actual ValidDate rather than copy swapped legacy field names.
Invalid edition claims are preserved but not promoted to normalized keys.

Keep every failed attempt as a separate manifest row (timestamp/attempt evidence
and error if available), even if the URL is repeated. Exact repeated saved
receipts share their BLOB and preserve their receipt row, marked
`duplicate-receipt` rather than multiplying extracted text. Partial HTML TOCs
retain all recognized entries, including the observed singular `Sc-` schedule
anchor and query-plus-fragment links; malformed neighbor links remain review
issues rather than invalidating the whole inventory.
