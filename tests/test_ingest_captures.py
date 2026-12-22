"""Offline artifact-first ingestion contracts (invented text only)."""

import json
import sqlite3
from pathlib import Path

import pytest

from scripts import ingest_captures as ingest

ROOT = Path(__file__).resolve().parents[1]
DETAIL = (ROOT / "examples/replay/detail.html").read_bytes()
BODY = (ROOT / "examples/replay/candidate.html").read_bytes()


def card(path, data, role="pdf", **fields):
    return {
        "act": "EA1893",
        "edition": "2026-01-01",
        "role": role,
        "origin": "synthetic",
        "path": path,
        "sha256": ingest.digest(data),
        "bytes": len(data),
    } | fields


def manifest(tmp_path, entries):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 1, "artifacts": entries}))
    return path


def test_mixed_batch_retains_all_before_parser_and_preserves_exact_link(tmp_path, monkeypatch):
    pdf = b"fake pdf"
    detail = DETAIL.replace(b'href="#Sc1-"', b'href="?ProvIds=Sc1-#Sc1-"')
    data = {"detail.html": detail, "body.html": BODY, "bad.pdf": pdf, "changed.pdf": b"changed"}
    for name, blob in data.items():
        (tmp_path / name).write_bytes(blob)
    entries = [
        card("detail.html", detail, "detail", source_url="https://sso.agc.gov.sg/Act/EA1893"),
        card("body.html", BODY, "whole_document"),
        card("bad.pdf", pdf),
        card("changed.pdf", b"original"),
        {
            "act": "PC1871",
            "role": "pdf",
            "origin": "capture",
            "status": "failed",
            "error": "timeout",
        },
    ]
    target = tmp_path / "stage.sqlite"

    def bad_parse(db, n, item, data):
        assert db.execute("SELECT count(*) FROM artifacts").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM blobs").fetchone() == (4,)
        raise ValueError("synthetic parser failed")

    monkeypatch.setattr(ingest, "parse_pdf", bad_parse)
    result = ingest.run(manifest(tmp_path, entries), tmp_path, target)
    assert result["artifacts"] == 5
    assert result["retained"] == {"quarantined-mismatch": 1, "unavailable": 1, "verified-bytes": 3}
    assert result["parsed"]["parser-error"] == 1
    assert result["html_fragments"] > 0
    with sqlite3.connect(target) as db:
        assert db.execute(
            "SELECT content FROM blobs WHERE sha256=?", (ingest.digest(pdf),)
        ).fetchone() == (pdf,)
        assert db.execute(
            "SELECT content FROM blobs WHERE sha256=?", (ingest.digest(b"changed"),)
        ).fetchone() == (b"changed",)
        assert db.execute(
            "SELECT href,resolved_url FROM html_links WHERE target_anchor='Sc1-' AND artifact_id=1"
        ).fetchone() == (
            "?ProvIds=Sc1-#Sc1-",
            "https://sso.agc.gov.sg/Act/EA1893?ProvIds=Sc1-#Sc1-",
        )
        assert db.execute("SELECT count(*) FROM pdf_pages WHERE artifact_id=4").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT state FROM batches").fetchone() == ("finished-review",)
    with pytest.raises(ValueError, match="existing output"):
        ingest.run(tmp_path / "manifest.json", tmp_path, target)


def test_printed_range_repeals_and_missing_unit_preserved():
    pages = ["""ARRANGEMENT OF SECTIONS
1. Short title
2. to 4. [Repealed]
5. Something missing
6. Another
An Act for a synthetic example
Short title
1. This is imaginary.
2. to 4. [Repealed by Act 1 of 2099]
Another
6. Text.
SECOND SCHEDULE
Synthetic schedule content
LEGISLATIVE HISTORY
revisions here"""]
    toc, body, units = ingest.infer_units(pages)
    assert toc and body
    by_label = {u[0]: u for u in units}
    assert set(by_label) == {"1", "2", "3", "4", "5", "6", "SECOND SCHEDULE"}
    for label in ("2", "3", "4"):
        assert by_label[label][6] == "printed-repeal-range"
        assert "Another" not in by_label[label][5]
    assert by_label["5"][6] == "not-extracted"
    assert by_label["5"][5] is None
    assert "revisions here" not in by_label["SECOND SCHEDULE"][5]


def test_page_evidence_committed_before_candidate_failure(tmp_path, monkeypatch):
    data = b"synthetic-byte-stream"
    (tmp_path / "one.pdf").write_bytes(data)
    monkeypatch.setattr(ingest, "poppler", lambda *_: ["PDF page 1", "PDF page 2"])

    def fail(_):
        raise ValueError("unrecognised structure")

    monkeypatch.setattr(ingest, "infer_units", fail)
    path = tmp_path / "stage.sqlite"
    result = ingest.run(manifest(tmp_path, [card("one.pdf", data)]), tmp_path, path)
    assert result["parsed"] == {"parser-error": 1}
    assert result["pdf_pages"] == 2
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT layout_text FROM pdf_pages ORDER BY page").fetchall() == [
            ("PDF page 1",),
            ("PDF page 2",),
        ]
        assert db.execute("SELECT content FROM blobs").fetchone() == (data,)


def test_receipt_state_not_same_as_byte_identity():
    item = card(
        "doc.pdf",
        b"fake",
        origin="capture",
        http_status=200,
        source_url="https://sso.agc.gov.sg/Act/EA1893?ValidDate=20260101&ViewType=Pdf",
        final_url="https://sso.agc.gov.sg/Act/EA1893?ValidDate=20260101&ViewType=Pdf",
        content_type="application/pdf",
        retrieved_at="2026-01-01T00:00:00Z",
    )
    assert ingest.receipt_status(item) == "recorded-response"
    assert ingest.receipt_status(item | {"http_status": 403}) == "conflicting-receipt"
    assert (
        ingest.receipt_status(item | {"final_url": None, "content_type": None})
        == "incomplete-receipt"
    )
    assert (
        ingest.receipt_status(item | {"final_url": None, "http_status": 403})
        == "conflicting-receipt"
    )
    assert (
        ingest.receipt_status(item | {"retrieved_at": "2026-01-01 00:00:00Z"})
        == "recorded-response"
    )
    assert ingest.receipt_status(item | {"edition": "EA1893"}) == "conflicting-receipt"
    assert ingest.receipt_status(item | {"edition": "20260101"}) == "recorded-response"
    assert ingest.normalized_edition("EA1893") is None
    assert ingest.normalized_utc("2026-02-30 00:00:00Z") is None
    assert ingest.receipt_status(item | {"origin": "manual"}) == "manual-unattested"


def test_reject_traversal_and_keep_repeated_receipts(tmp_path):
    data = b"x"
    with pytest.raises(ValueError, match="safe relative path"):
        ingest.load_manifest(manifest(tmp_path, [card("../secret.pdf", data)]))
    data = b"<html><title>sample</title></html>"
    (tmp_path / "good.html").write_bytes(data)
    entry = card("good.html", data, "detail")
    failed = {
        "act": "EA1893",
        "edition": "2026-01-01",
        "role": "pdf",
        "origin": "capture",
        "status": "failed",
        "source_url": "https://sso.agc.gov.sg/Act/EA1893",
    }
    path = tmp_path / "stage.sqlite"
    ingest.run(
        manifest(
            tmp_path,
            [
                entry,
                entry,
                failed | {"error": "timeout"},
                failed | {"error": "transport"},
                failed | {"error": "404"},
            ],
        ),
        tmp_path,
        path,
    )
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM artifacts").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM blobs").fetchone() == (1,)
        assert db.execute("SELECT parse_status FROM artifacts WHERE id=2").fetchone() == (
            "duplicate-receipt",
        )
        assert db.execute(
            "SELECT issue FROM artifacts WHERE capture_status='failed' ORDER BY id"
        ).fetchall() == [("timeout",), ("transport",), ("404",)]


def test_observed_html_link_candidates_only(tmp_path, monkeypatch):
    data = b"synthetic pdf"
    detail = b'<nav><a href="?ProvIds=P15-#pr177-">177. Example</a><a href="?ProvIds=Sc2-#Sc2-">Second Schedule</a></nav>'
    (tmp_path / "one.pdf").write_bytes(data)
    (tmp_path / "detail.html").write_bytes(detail)
    monkeypatch.setattr(
        ingest,
        "poppler",
        lambda *_: [
            "ARRANGEMENT OF SECTIONS\n177. Example\nAn Act for teaching\nExample\n177. Text\nSECOND SCHEDULE\nSome text"
        ],
    )
    entries = [
        card("one.pdf", data),
        card("detail.html", detail, "detail", source_url="https://sso.agc.gov.sg/Act/EA1893"),
    ]
    path = tmp_path / "stage.sqlite"
    ingest.run(manifest(tmp_path, entries), tmp_path, path)
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT label,href FROM unit_link_candidates ORDER BY label").fetchall()
        assert rows == [("177", "?ProvIds=P15-#pr177-"), ("SECOND SCHEDULE", "?ProvIds=Sc2-#Sc2-")]


def test_verifier_readback_and_corruption(tmp_path):
    from scripts.verify_capture_stage import verify

    data = b"<html><title>synthetic</title></html>"
    (tmp_path / "detail.html").write_bytes(data)
    path = tmp_path / "stage.sqlite"
    ingest.run(manifest(tmp_path, [card("detail.html", data, "detail")]), tmp_path, path)
    a = verify(path, tmp_path)
    assert a["integrity_ok"] and a["source_readbacks"] == 1
    assert len(a["logical_sha256"]) == 64
    assert verify(path)["logical_sha256"] == a["logical_sha256"]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE blobs SET content=?", (b"changed",))
    b = verify(path)
    assert not b["integrity_ok"]
    assert any(i.startswith("stored-blob-corrupt:") for i in b["issues"])


def test_partial_toc_keeps_known_and_singular_schedule():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(
        '<nav id="toc"><a class="nav-link" data-part="" href="?ProvIds=P15-#pr177-">177. Example</a><a class="nav-link" href="?ProvIds=Sc-#Sc-">Schedule</a><a class="nav-link" href="#ScBad">Malformed</a><a class="nav-link" data-part="" href="#bad">Malformed</a></nav>',
        "lxml",
    )
    units, issues = ingest.observed_toc(soup, "EA1893")
    assert units == [("pr177-", "section"), ("Sc-", "schedule")]
    assert set(issues) == {"unrecognized-schedule-toc-anchor", "unrecognized-provision-toc-anchor"}


def test_schedule_toc_missing_body_is_retained():
    page = """ARRANGEMENT OF SECTIONS
1. Short title
First Schedule — Examples
Second Schedule — More examples
An Act for a synthetic example
Short title
1. Imaginary text.
FIRST SCHEDULE
Example content"""
    _, _, units = ingest.infer_units([page])
    schedules = {u[0]: u for u in units if u[1] == "schedule"}
    assert schedules["FIRST SCHEDULE"][6] == "schedule-heading"
    assert schedules["SECOND SCHEDULE"][6] == "not-extracted"
    assert schedules["SECOND SCHEDULE"][7]["toc_page"] == 1
    _, _, units = ingest.infer_units([page + "\nSECOND SCHEDULE\nMore text"])
    schedules = {u[0]: u for u in units if u[1] == "schedule"}
    assert schedules["SECOND SCHEDULE"][6] == "schedule-heading"


def test_unspaced_schedule_title_and_higher_ordinal_seen():
    page = """ARRANGEMENT OF SECTIONS
1. Short title
Seventh Schedule— More examples
Eleventh Schedule        — [Repealed]
An Act for a synthetic example
Short title
1. Imaginary text.
SEVENTH SCHEDULE
Example content"""
    _, _, units = ingest.infer_units([page])
    schedules = {u[0]: u for u in units if u[1] == "schedule"}
    assert schedules["SEVENTH SCHEDULE"][6] == "schedule-heading"
    assert schedules["SEVENTH SCHEDULE"][2] == "Seventh Schedule— More examples"
    assert schedules["ELEVENTH SCHEDULE"][6] == "not-extracted"
    assert schedules["ELEVENTH SCHEDULE"][7]["toc_page"] == 1
