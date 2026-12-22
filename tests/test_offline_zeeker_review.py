"""Exercise the real Zeeker CLI with saved, invented HTML and no network."""

import json
import sqlite3
from pathlib import Path

from scripts import build_review, ingest_captures

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "examples/replay/candidate.html").read_bytes()


def stage(tmp, name, entries):
    cards = []
    for act, text in entries:
        path = name + "-" + act + ".html"
        (tmp / path).write_bytes(text)
        cards.append(
            dict(
                act=act,
                title="Fictional " + act,
                edition="2026-01-01",
                role="whole_document",
                origin="synthetic",
                path=path,
                sha256=ingest_captures.digest(text),
                bytes=len(text),
                source_url="https://sso.agc.gov.sg/Act/" + act,
            )
        )
    manifest = tmp / (name + ".json")
    manifest.write_text(json.dumps({"version": 1, "artifacts": cards}))
    output = tmp / (name + ".sqlite")
    ingest_captures.run(manifest, tmp, output)
    return output


def rows(db, sql, params=()):
    with sqlite3.connect(db) as c:
        return c.execute(sql, params).fetchall()


def test_real_cli_existing_only_update_preserves_unaffected_act(tmp_path):
    first = stage(tmp_path, "first", [("EA1893", HTML), ("PC1871", HTML)])
    first_dir = tmp_path / "review1"
    assert build_review.build(first, first_dir) == 0
    db = first_dir / "statutes-review.db"
    assert rows(db, "SELECT shorthand,status FROM acts ORDER BY shorthand") == [
        ("EA1893", "review"),
        ("PC1871", "review"),
    ]
    assert rows(db, "SELECT count(*) FROM acts_fragments") == [(4,)]
    assert rows(db, "SELECT count(*) FROM review_fragments") == [(4,)]
    assert rows(db, "SELECT count(*) FROM act_versions") == [(2,)]
    assert rows(
        db, "SELECT count(*) FROM acts_fragments_fts WHERE acts_fragments_fts MATCH 'Invented'"
    ) == [(4,)]

    changed = HTML.replace(b"Invented first sentence.", b"Changed review sentence.")
    second = stage(tmp_path, "second", [("EA1893", changed)])
    second_dir = tmp_path / "review2"
    assert build_review.build(second, second_dir, previous=db) == 0
    db2 = second_dir / "statutes-review.db"
    assert rows(db2, "SELECT count(*) FROM acts") == [(2,)]
    assert rows(db2, "SELECT count(*) FROM acts_fragments") == [(4,)]
    assert rows(db2, "SELECT count(*) FROM review_fragments") == [(4,)]
    assert rows(
        db2, "SELECT count(*) FROM acts_fragments_fts WHERE acts_fragments_fts MATCH 'Changed'"
    ) == [(1,)]
    assert rows(db2, "SELECT count(*) FROM act_versions") == [(2,)]
    assert rows(db2, "PRAGMA integrity_check") == [("ok",)]
    assert rows(
        db, "SELECT count(*) FROM acts_fragments_fts WHERE acts_fragments_fts MATCH 'Changed'"
    ) == [(0,)]

    third_dir = tmp_path / "review3"
    assert build_review.build(second, third_dir, previous=db2) == 0
    db3 = third_dir / "statutes-review.db"
    for table in ("acts", "acts_fragments", "act_versions", "review_acts", "review_fragments"):
        assert rows(db3, f"SELECT * FROM {table} ORDER BY 1") == rows(
            db2, f"SELECT * FROM {table} ORDER BY 1"
        )


def test_review_mode_cannot_fall_through_to_network(monkeypatch, tmp_path):
    from resources import offline_seed

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STATUTES_REVIEW_STAGE", raising=False)
    (tmp_path / "zeeker.toml").write_text(
        '[project]\nname="statutes-review"\ndatabase="statutes-review.db"\n'
    )
    assert offline_seed.enabled()
    import pytest

    with pytest.raises(RuntimeError, match="requires a retained staging DB"):
        offline_seed.guard()
    monkeypatch.setenv("STATUTES_REVIEW_STAGE", str(tmp_path / "missing.sqlite"))
    (tmp_path / "zeeker.toml").write_text('[project]\nname="statutes"\ndatabase="statutes.db"\n')
    with pytest.raises(RuntimeError, match="isolated statutes-review"):
        offline_seed.guard()


def test_cli_html_primary_pdf_gap_and_evidence(tmp_path, monkeypatch):
    html = HTML.replace(
        b"</nav>",
        b'<a class="nav-link" data-part="P15-" href="?ProvIds=P15-#pr4-">4. Missing</a></nav>',
    )
    pdf = b"fictional PDF artifact"
    (tmp_path / "source.html").write_bytes(html)
    (tmp_path / "source.pdf").write_bytes(pdf)
    manifest = tmp_path / "mixed.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "artifacts": [
                    dict(
                        act="EA1893",
                        title="Fictional Act",
                        edition="2026-01-01",
                        role="whole_document",
                        origin="synthetic",
                        path="source.html",
                        sha256=ingest_captures.digest(html),
                        bytes=len(html),
                        source_url="https://sso.agc.gov.sg/Act/EA1893",
                    ),
                    dict(
                        act="EA1893",
                        title="Fictional Act",
                        edition="2026-01-01",
                        role="pdf",
                        origin="synthetic",
                        path="source.pdf",
                        sha256=ingest_captures.digest(pdf),
                        bytes=len(pdf),
                    ),
                ],
            }
        )
    )
    monkeypatch.setattr(
        ingest_captures,
        "poppler",
        lambda *_: [
            "ARRANGEMENT OF SECTIONS\n3. Sample section\n4. Missing\nFirst Schedule — Sample schedule\nAn Act for teaching\nSample section\n3. PDF alternative.\nMissing\n4. PDF-only candidate.\nFIRST SCHEDULE\nPDF schedule alternative."
        ],
    )
    staged = tmp_path / "mixed.sqlite"
    ingest_captures.run(manifest, tmp_path, staged)
    output = tmp_path / "hybrid-review"
    assert build_review.build(staged, output) == 0
    db = output / "statutes-review.db"
    assert rows(db, "SELECT count(*) FROM acts_fragments") == [(3,)]
    assert (
        rows(db, "SELECT content_text FROM acts_fragments WHERE provision_num='3'")[0][0].find(
            "Invented first sentence"
        )
        >= 0
    )
    assert (
        "PDF-only candidate"
        in rows(db, "SELECT content_text FROM acts_fragments WHERE provision_num='4'")[0][0]
    )
    assert rows(
        db,
        "SELECT r.source_kind,r.source_url FROM review_fragments r JOIN acts_fragments f ON r.fragment_id=f.id WHERE f.provision_num='4'",
    ) == [("pdf", "https://sso.agc.gov.sg/Act/EA1893?ProvIds=P15-#pr4-")]
