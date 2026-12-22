# Zeeker CLI private seed/rebuild

The retained artifact stage is reusable input to the existing Zeeker resource
interfaces. This review-only adapter does not replace the normal production
crawler or authorize publishing provisional text.

```sh
uv run python -m scripts.build_review \
  --stage /private/finished-stage.sqlite --output /private/review-1
```

This creates a separate private project (not a Git checkout), copies the
resource modules and a review-labelled configuration, and executes the **actual**
`zeeker build --setup-fts` command. The inherited normal `acts`,
`acts_fragments`, `act_versions` schemas and deterministic IDs are reused.
`gazette_stream` is skipped in review mode. The normal live paths are unchanged;
review mode refuses a normal project or a review project missing the stage DB.
No `.env`, S3 sync, deployment, or live collection. The result is
`statutes-review.db`, not `statutes.db`.

For a new batch:

```sh
uv run python -m scripts.build_review \
  --stage /private/next-finished-stage.sqlite --output /private/review-2 \
  --previous-review /private/review-1/statutes-review.db
```

A SQLite backup of the prior private review DB is updated in the new directory;
the previous snapshot and source stage remain untouched. Only Acts in the new
stage are considered. Older editions and same-edition smaller candidate sets
are not allowed to replace the previous review projection. The normal CLI
skips the fragment callback when there are zero new main rows, so existing-only
updates replace the review catalog, fragments and evidence in one local
transaction. Repeated identical input does not duplicate rows.

Within an Act/edition, available structured HTML candidates are preferred per
anchor; PDF supplies candidate text for unmatched numbered units and schedules.
Observed source links are reused, never fabricated. Missing, ambiguous and
explicit-repeal rows stay in the source stage; they are not promoted to
operative candidate fragments. PDF prose/layout remains unverified, including
tables and formulae. `review_fragments` records the evidence digest, source kind,
exact observed source URL when uniquely available, status and physical PDF pages.
`review_acts` records selected edition and projection stamp. Captured detail
timeline metadata uses the same existing parser; if only a PDF's edition is
available, it is a review version, not an asserted current timeline entry.

## Operation once released

1. Keep the existing catalog and gazette change discovery as the rolling queue.
2. During the approved SSO window, retain every original detail, HTML series and
   edition-specific PDF response with the same manifest/receipt contract.
   Do not use the review adapter as a reason for extra SSO calls.
3. Rebuild or increment the private stage from the retained artifacts; validate
   source identity, version, TOC, assembled HTML and PDF parity; retain partial
   evidence even if coverage is unresolved.
4. Run this actual CLI review build from the stage. Inspect the canonical tables,
   provenance and FTS. Missing content is a review decision, not verified law.
5. A separate release gate must establish complete/current lawful text, reconcile
   direct links, retain the previous public version when a new capture fails,
   and approve the public projection. The existing live discovery and publication
   workflow has not been migrated to this input contract yet.

This proves the integration boundary, not production readiness. Never deploy
the review DB.
