"""Read-only integrity/readback receipt for a private artifact-first snapshot."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from scripts.ingest_captures import LIMIT, digest, packed
from scripts.private_staging_io import read_bytes

TABLES = (
    "batches",
    "blobs",
    "artifacts",
    "pdf_pages",
    "pdf_metadata",
    "pdf_units",
    "html_metadata",
    "html_fragments",
    "html_links",
)


def verify(database: Path, root: Path | None = None):
    """Verify evidence identity, not the legal accuracy of candidate text."""
    root = root.resolve(strict=True) if root is not None else None
    issues = []
    checked = 0
    logical = hashlib.sha256()
    with closing(
        sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            issues.append("sqlite-integrity-failed")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            issues.append("foreign-key-violations")
        batch = db.execute("SELECT manifest_sha256,manifest_json,state FROM batches").fetchall()
        if len(batch) != 1:
            issues.append("missing-or-duplicate-batch")
            return {"integrity_ok": False, "issues": issues}
        pin, manifest, state = batch[0]
        if digest(manifest.encode()) != pin:
            issues.append("manifest-digest-mismatch")
        entries = json.loads(manifest)["artifacts"]
        actual = db.execute(
            """SELECT id,receipt_json,actual_sha256,actual_bytes,claimed_sha256,claimed_bytes,
               retained_status,path,parse_status FROM artifacts ORDER BY id"""
        ).fetchall()
        if len(entries) != len(actual):
            issues.append("manifest-row-count-mismatch")
        if state != "finished-review":
            issues.append("batch-not-finished")
        for row in actual:
            (
                n,
                receipt,
                actual_pin,
                actual_size,
                expected_pin,
                expected_size,
                retained,
                path,
                parsed,
            ) = row
            if n > len(entries) or json.loads(receipt) != entries[n - 1]:
                issues.append(f"receipt-row-mismatch:{n}")
            if retained == "verified-bytes" and (actual_pin, actual_size) != (
                expected_pin,
                expected_size,
            ):
                issues.append(f"verified-pin-mismatch:{n}")
            if retained != "verified-bytes" and parsed not in {"not-run"}:
                issues.append(f"unverified-artifact-parsed:{n}")
            if actual_pin is None:
                continue
            content = db.execute(
                "SELECT byte_count,content FROM blobs WHERE sha256=?", (actual_pin,)
            ).fetchone()
            if content is None or content[0] != actual_size:
                issues.append(f"artifact-blob-mismatch:{n}")
                continue
            if root is not None:
                try:
                    if read_bytes(root / path, root, LIMIT) != content[1]:
                        issues.append(f"source-readback-mismatch:{n}")
                    else:
                        checked += 1
                except (OSError, ValueError, TypeError):
                    issues.append(f"source-readback-unavailable:{n}")
        for sha, size, contents in db.execute("SELECT sha256,byte_count,content FROM blobs"):
            if sha != digest(contents) or size != len(contents):
                issues.append(f"stored-blob-corrupt:{sha}")
        for n, page, text, alt, text_hash, alt_hash in db.execute("SELECT * FROM pdf_pages"):
            if (
                digest(text.encode()) != text_hash
                or (digest(alt.encode()) if alt is not None else None) != alt_hash
            ):
                issues.append(f"stored-page-corrupt:{n}:{page}")
        for n, physical in db.execute("SELECT artifact_id,physical_pages FROM pdf_metadata"):
            pages = [
                p[0]
                for p in db.execute(
                    "SELECT page FROM pdf_pages WHERE artifact_id=? ORDER BY page", (n,)
                )
            ]
            if pages != list(range(1, len(pages) + 1)):
                issues.append(f"noncontiguous-page-evidence:{n}")
            # A mismatch with pdfinfo is an existing extraction review condition,
            # not silent corruption of the retained raw source.
            if physical is not None and physical != len(pages):
                (stored_status,) = db.execute(
                    "SELECT parse_status FROM artifacts WHERE id=?", (n,)
                ).fetchone()
                if stored_status == "parsed-review":
                    issues.append(f"unflagged-physical-page-mismatch:{n}")
        for table in TABLES:
            logical.update(table.encode() + b"\n")
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            order = ",".join(str(i) for i in range(1, len(columns) + 1))
            for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
                # Hash bytes rather than serialising raw publisher content in the receipt.
                normalized = [
                    {"sha256": digest(v), "bytes": len(v)} if isinstance(v, bytes) else v
                    for v in row
                ]
                logical.update(packed(normalized).encode() + b"\n")
        status = dict(
            db.execute("SELECT retained_status, count(*) FROM artifacts GROUP BY retained_status")
        )
        parse = dict(
            db.execute("SELECT parse_status, count(*) FROM artifacts GROUP BY parse_status")
        )
        units = dict(db.execute("SELECT status, count(*) FROM pdf_units GROUP BY status"))
        return {
            "integrity_ok": not issues,
            "issues": issues,
            "batch_state": state,
            "artifact_count": len(actual),
            "source_readbacks": checked,
            "logical_sha256": logical.hexdigest(),
            "manifest_sha256": pin,
            "retained": status,
            "receipts": dict(
                db.execute("SELECT receipt_status,count(*) FROM artifacts GROUP BY receipt_status")
            ),
            "parse": parse,
            "pdf_unit_status": units,
            "pdf_pages": db.execute("SELECT count(*) FROM pdf_pages").fetchone()[0],
            "pdf_units": db.execute("SELECT count(*) FROM pdf_units").fetchone()[0],
            "html_fragments": db.execute("SELECT count(*) FROM html_fragments").fetchone()[0],
            "html_links": db.execute("SELECT count(*) FROM html_links").fetchone()[0],
            "observed_link_candidates": db.execute(
                "SELECT count(*) FROM unit_link_candidates"
            ).fetchone()[0],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument(
        "--root", type=Path, help="Optional private input directory for byte-for-byte readback"
    )
    args = parser.parse_args()
    result = verify(args.database, args.root)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["integrity_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
