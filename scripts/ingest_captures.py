#!/usr/bin/env python3
"""Artifact-first offline statutes ingestion. Never fetch or publish anything."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from resources.parse_provisions import parse_provisions
from scripts import first_50_offline as gate
from scripts.private_staging_io import object_pairs, read_bytes

LIMIT = 64 * 1024 * 1024
ROLES = {"detail", "whole_document", "series", "pdf"}
SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE batches (id INTEGER PRIMARY KEY CHECK(id=1), manifest_sha256 TEXT NOT NULL,
 manifest_json TEXT NOT NULL, state TEXT NOT NULL);
CREATE TABLE blobs (sha256 TEXT PRIMARY KEY, byte_count INTEGER NOT NULL, content BLOB NOT NULL);
CREATE TABLE artifacts (
 id INTEGER PRIMARY KEY, act TEXT NOT NULL, title TEXT, edition TEXT, rank INTEGER,
 role TEXT NOT NULL, path TEXT, claimed_sha256 TEXT, claimed_bytes INTEGER,
 actual_sha256 TEXT REFERENCES blobs, actual_bytes INTEGER, source_url TEXT, final_url TEXT,
 retrieved_at TEXT, http_status INTEGER, content_type TEXT, origin TEXT NOT NULL,
 capture_status TEXT NOT NULL, receipt_status TEXT NOT NULL, retained_status TEXT NOT NULL, parse_status TEXT NOT NULL,
 issue TEXT, receipt_json TEXT NOT NULL
);
CREATE INDEX artifacts_act ON artifacts(act,edition,role);
CREATE TABLE pdf_pages (
 artifact_id INTEGER REFERENCES artifacts, page INTEGER NOT NULL, layout_text TEXT NOT NULL,
 linear_text TEXT, layout_sha256 TEXT NOT NULL, linear_sha256 TEXT,
 PRIMARY KEY(artifact_id,page)
);
CREATE TABLE pdf_metadata (
 artifact_id INTEGER PRIMARY KEY REFERENCES artifacts, physical_pages INTEGER,
 imprint_dates_json TEXT NOT NULL, edition_status TEXT NOT NULL, toc_found INTEGER NOT NULL,
 body_found INTEGER NOT NULL
);
CREATE TABLE pdf_units (
 artifact_id INTEGER REFERENCES artifacts, ordinal INTEGER NOT NULL, label TEXT NOT NULL,
 kind TEXT NOT NULL, heading TEXT, first_page INTEGER, last_page INTEGER,
 candidate_text TEXT, status TEXT NOT NULL, evidence_json TEXT NOT NULL,
 PRIMARY KEY(artifact_id,ordinal)
);
CREATE TABLE html_fragments (
 artifact_id INTEGER REFERENCES artifacts, ordinal INTEGER NOT NULL, anchor TEXT,
 kind TEXT, heading TEXT, provision_id TEXT, content_text TEXT NOT NULL, fragment_json TEXT NOT NULL,
 PRIMARY KEY(artifact_id,ordinal)
);
CREATE TABLE html_links (
 artifact_id INTEGER REFERENCES artifacts, ordinal INTEGER NOT NULL, href TEXT NOT NULL,
 resolved_url TEXT, target_anchor TEXT, label TEXT NOT NULL,
 PRIMARY KEY(artifact_id,ordinal)
);
CREATE TABLE html_metadata (
 artifact_id INTEGER PRIMARY KEY REFERENCES artifacts, title TEXT,
 expected_json TEXT, placeholders INTEGER NOT NULL, issue TEXT
);
-- Links are observed in saved HTML, never synthesized as publisher URLs.
-- Printed label mapping is only a candidate join, not confirmation of parity.
CREATE VIEW unit_link_candidates AS
SELECT p.act,p.edition,u.artifact_id AS pdf_artifact,u.ordinal,u.label,u.kind,
 h.artifact_id AS html_artifact,h.href,h.resolved_url,h.target_anchor
FROM pdf_units u JOIN artifacts p ON p.id=u.artifact_id
JOIN artifacts a ON a.act=p.act AND a.edition=p.edition
JOIN html_links h ON h.artifact_id=a.id
WHERE ((u.kind='section' AND lower(h.target_anchor)=lower('pr'||u.label||'-'))
 OR (u.kind='schedule' AND lower(h.target_anchor)=CASE upper(u.label)
 WHEN 'SCHEDULE' THEN 'sc-' WHEN 'THE SCHEDULE' THEN 'sc-'
 WHEN 'FIRST SCHEDULE' THEN 'sc1-' WHEN 'SECOND SCHEDULE' THEN 'sc2-'
 WHEN 'THIRD SCHEDULE' THEN 'sc3-' WHEN 'FOURTH SCHEDULE' THEN 'sc4-'
 WHEN 'FIFTH SCHEDULE' THEN 'sc5-' WHEN 'SIXTH SCHEDULE' THEN 'sc6-'
 WHEN 'SEVENTH SCHEDULE' THEN 'sc7-' WHEN 'EIGHTH SCHEDULE' THEN 'sc8-'
 WHEN 'NINTH SCHEDULE' THEN 'sc9-' WHEN 'TENTH SCHEDULE' THEN 'sc10-'
 WHEN 'ELEVENTH SCHEDULE' THEN 'sc11-' WHEN 'TWELFTH SCHEDULE' THEN 'sc12-'
 WHEN 'THIRTEENTH SCHEDULE' THEN 'sc13-' WHEN 'FOURTEENTH SCHEDULE' THEN 'sc14-'
 WHEN 'FIFTEENTH SCHEDULE' THEN 'sc15-' WHEN 'SIXTEENTH SCHEDULE' THEN 'sc16-'
 WHEN 'SEVENTEENTH SCHEDULE' THEN 'sc17-' WHEN 'EIGHTEENTH SCHEDULE' THEN 'sc18-'
 WHEN 'NINETEENTH SCHEDULE' THEN 'sc19-' WHEN 'TWENTIETH SCHEDULE' THEN 'sc20-' END))
 AND (h.resolved_url LIKE 'https://sso.agc.gov.sg/Act/'||p.act||'?%'
 OR h.resolved_url LIKE 'https://sso.agc.gov.sg/Act/'||p.act||'#%');
"""
RANGE = re.compile(r"^(\d+)\.\s+to\s+(\d+)\.\s+\[Repealed(?:[^]]*)\]", re.I)
SECTION = re.compile(r"^(\d+[A-Z]*)\s*\.(?=\s|[—–]|$)")
SCHEDULE = re.compile(
    r"^(?:(?:THE|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|ELEVENTH|TWELFTH|THIRTEENTH|FOURTEENTH|FIFTEENTH|SIXTEENTH|SEVENTEENTH|EIGHTEENTH|NINETEENTH|TWENTIETH|[0-9]+(?:ST|ND|RD|TH)?)\s+)?SCHEDULE$"
)
FOOTER = re.compile(r"Informal Consolidation\s*[–—-]\s*version in force from\s*(\d+/\d+/\d{4})")
BODY = re.compile(r"^An Act(?:\s|$)", re.I)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def packed(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def load_manifest(path: Path):
    raw = read_bytes(path, path.parent, LIMIT)
    doc = json.loads(raw, object_pairs_hook=object_pairs)
    if (
        not isinstance(doc, dict)
        or doc.get("version") != 1
        or not isinstance(doc.get("artifacts"), list)
    ):
        raise ValueError("manifest requires version=1 and artifacts list")
    if not doc["artifacts"]:
        raise ValueError("empty manifest")
    for item in doc["artifacts"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("act"), str)
            or not gate.SHORTHAND.fullmatch(item["act"])
        ):
            raise ValueError("invalid Act identifier")
        if item.get("role") not in ROLES or item.get("origin") not in {
            "manual",
            "capture",
            "synthetic",
        }:
            raise ValueError("invalid role/origin")
        for field in (
            "title",
            "edition",
            "path",
            "source_url",
            "final_url",
            "retrieved_at",
            "content_type",
        ):
            if item.get(field) is not None and not isinstance(item[field], str):
                raise ValueError("invalid receipt field: " + field)
        for field in ("rank", "http_status"):
            if item.get(field) is not None and type(item[field]) is not int:
                raise ValueError("invalid receipt field: " + field)
        status = item.get("status", "saved")
        if status not in {"saved", "missing", "failed"}:
            raise ValueError("invalid artifact status")
        if status == "saved":
            file = item.get("path")
            if (
                not isinstance(file, str)
                or not file
                or Path(file).is_absolute()
                or ".." in Path(file).parts
            ):
                raise ValueError("saved artifact requires safe relative path")
            pin = item.get("sha256")
            length = item.get("bytes")
            if (
                not isinstance(pin, str)
                or not gate.SHA256.fullmatch(pin)
                or type(length) is not int
                or not 0 < length <= LIMIT
            ):
                raise ValueError("saved artifact requires valid size and SHA-256")
    return raw, doc["artifacts"]


def normalized_utc(value):
    """Accept either ISO T or ledger-space separator without changing the instant."""
    if not isinstance(value, str):
        return None
    value = value.replace(" ", "T", 1)
    if not gate.UTC_CAPTURE.fullmatch(value):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def normalized_edition(value):
    if not isinstance(value, str):
        return None
    try:
        if re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value, "%Y%m%d").date().isoformat()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    return None


def receipt_status(item):
    # Missing fields are unknown, not contradictions. Preserve original receipt JSON.
    if item["origin"] != "capture":
        return "manual-unattested" if item["origin"] == "manual" else "synthetic"
    if item.get("status", "saved") != "saved":
        return "capture-not-saved"
    fields = ("source_url", "final_url", "http_status", "retrieved_at", "content_type")
    missing = any(item.get(k) is None or item.get(k) == "" for k in fields)
    try:
        for key in ("source_url", "final_url"):
            if item.get(key):
                url = urlsplit(item[key])
                if url.scheme != "https" or url.netloc != gate.ORIGIN:
                    return "conflicting-receipt"
                if item["role"] == "pdf":
                    dates = parse_qs(url.query).get("ValidDate", [])
                    if url.path != "/Act/" + item["act"] or len(dates) != 1:
                        return "conflicting-receipt"
                    requested = normalized_edition(dates[0])
                    if requested is None or (
                        item.get("edition") and requested != normalized_edition(item["edition"])
                    ):
                        return "conflicting-receipt"
        if item.get("http_status") is not None and item["http_status"] != 200:
            return "conflicting-receipt"
        if item.get("retrieved_at") and normalized_utc(item["retrieved_at"]) is None:
            return "conflicting-receipt"
        if item.get("edition") and normalized_edition(item["edition"]) is None:
            return "conflicting-receipt"
        if item.get("content_type"):
            mime = item["content_type"].split(";")[0].strip().lower()
            if mime != ("application/pdf" if item["role"] == "pdf" else "text/html"):
                return "conflicting-receipt"
    except ValueError:
        return "conflicting-receipt"
    return "incomplete-receipt" if missing else "recorded-response"


def retain(db, root, n, item):
    """Commit original bytes before any parser is called. Store mismatches as quarantine."""
    status = item.get("status", "saved")
    actual = data = issue = None
    if status == "saved":
        try:
            path = root / item["path"]
            # Reject symlinks and nonlocal/nonregular files, including FIFO/device inputs.
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError("not-local-regular-file")
            data = read_bytes(path, root, LIMIT)
            actual = digest(data)
            db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?,?)", (actual, len(data), data))
            if (actual, len(data)) == (item["sha256"], item["bytes"]):
                retained, parse = "verified-bytes", "pending"
            else:
                retained, parse, issue = (
                    "quarantined-mismatch",
                    "not-run",
                    "hash-or-length-mismatch",
                )
        except (OSError, ValueError) as exc:
            retained, parse, issue = "unavailable", "not-run", type(exc).__name__ + ": " + str(exc)
    else:
        retained, parse, issue = "unavailable", "not-run", str(item.get("error", status))
    db.execute(
        """INSERT INTO artifacts(id,act,title,edition,rank,role,path,claimed_sha256,claimed_bytes,
                 actual_sha256,actual_bytes,source_url,final_url,retrieved_at,http_status,content_type,
                 origin,capture_status,receipt_status,retained_status,parse_status,issue,receipt_json)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            n,
            item["act"],
            item.get("title"),
            normalized_edition(item.get("edition")),
            item.get("rank"),
            item["role"],
            item.get("path"),
            item.get("sha256"),
            item.get("bytes"),
            actual,
            len(data) if data is not None else None,
            item.get("source_url"),
            item.get("final_url"),
            normalized_utc(item.get("retrieved_at")),
            item.get("http_status"),
            item.get("content_type"),
            item["origin"],
            status,
            receipt_status(item),
            retained,
            parse,
            issue,
            packed(item),
        ),
    )


def poppler(data, mode):
    return (
        subprocess.run(
            ["pdftotext", mode, "-enc", "UTF-8", "-", "-"],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            check=True,
        )
        .stdout.decode("utf-8")
        .removesuffix("\f")
        .split("\f")
    )


def infer_units(pages):
    """Greedy *candidate* units from the printed TOC + numbered body; not verified law."""
    all_lines = [
        (p, i, s)
        for p, page in enumerate(pages, 1)
        for i, s in enumerate(page.splitlines(), 1)
        if s.strip()
    ]
    lines = [r for r in all_lines if not FOOTER.search(r[2])]
    toc = next(
        (i for i, r in enumerate(lines) if r[2].strip().upper() == "ARRANGEMENT OF SECTIONS"), None
    )
    body = next(
        (i for i, r in enumerate(lines) if (toc is None or i > toc) and BODY.match(r[2].strip())),
        None,
    )
    expected = {}
    expected_schedules = {}
    if toc is not None and body is not None:
        for p, _, s in lines[toc + 1 : body]:
            schedule_label = re.split(r"\s*[—–]\s*|\s+-\s+", s.strip(), maxsplit=1)[0].upper()
            if SCHEDULE.fullmatch(schedule_label):
                expected_schedules.setdefault(schedule_label, (s.strip(), p))
                continue
            if group := RANGE.match(s.strip()):
                first, last = map(int, group.groups())
                if 0 < first <= last <= first + 200:
                    for label in range(first, last + 1):
                        expected.setdefault(str(label), ("[Repealed]", p))
                    continue
            if match := SECTION.match(s.strip()):
                expected.setdefault(match[1], (s.strip()[match.end() :].strip(), p))
    scan = lines[body:] if body is not None else []
    end = next(
        (i for i, r in enumerate(scan) if r[2].strip().upper() == "LEGISLATIVE HISTORY"), len(scan)
    )
    scan = scan[:end]
    hits = []
    in_schedule = False
    for i, (p, line, text) in enumerate(scan):
        s = text.strip()
        if SCHEDULE.fullmatch(s):
            in_schedule = True
            title = expected_schedules.get(s, (None, None))[0]
            hits.append(
                (
                    i,
                    s,
                    "schedule",
                    title,
                    "schedule-heading" if title else "schedule-heading-no-toc",
                )
            )
        elif not in_schedule and (group := RANGE.match(s)):
            first, last = map(int, group.groups())
            if 0 < first <= last <= first + 200:
                for label in range(first, last + 1):
                    hits.append((i, str(label), "section", "[Repealed]", "printed-repeal-range"))
        elif not in_schedule and (m := SECTION.match(s)):
            label = m[1]
            if label in expected or not expected:
                title = expected.get(label, (None, None))[0]
                preceding = " ".join(" ".join(r[2].split()) for r in scan[max(0, i - 4) : i])
                matches = bool(title and " ".join(title.split()).casefold() in preceding.casefold())
                hits.append(
                    (
                        i,
                        label,
                        "section",
                        title,
                        "toc-heading-match" if matches else "numbered-candidate",
                    )
                )
    counts = Counter((h[1], h[2]) for h in hits)
    results = []
    for k, (i, label, kind, heading, signal) in enumerate(hits):
        stop = next((h[0] for h in hits[k + 1 :] if h[0] > i), len(scan))
        # A range supplies the same explicit marker for each included label;
        # it must never inherit subsequent operative text.
        rows = scan[i : i + 1] if signal == "printed-repeal-range" else scan[i:stop]
        reason = "ambiguous-candidate" if counts[(label, kind)] > 1 else signal
        text = "\n".join(r[2] for r in rows)
        if (
            signal != "printed-repeal-range"
            and kind == "section"
            and re.search(r"\[Repealed by [^]]+\]", rows[0][2])
            and len(rows) == 1
        ):
            reason = "printed-repeal-marker"
        results.append(
            (
                label,
                kind,
                heading,
                rows[0][0],
                rows[-1][0],
                text,
                reason,
                {
                    "first_line": rows[0][1],
                    "last_line": rows[-1][1],
                    "signal": signal,
                    "toc_page": (expected_schedules if kind == "schedule" else expected).get(
                        label, (None, None)
                    )[1],
                },
            )
        )
    for label, (title, page) in expected.items():
        if (label, "section") not in counts:
            results.append(
                (label, "section", title, None, None, None, "not-extracted", {"toc_page": page})
            )
    for label, (title, page) in expected_schedules.items():
        if (label, "schedule") not in counts:
            results.append(
                (label, "schedule", title, None, None, None, "not-extracted", {"toc_page": page})
            )
    return toc is not None, body is not None, results


def parse_pdf(db, n, item, data):
    layout = poppler(data, "-layout")
    if not layout:
        raise ValueError("no-pages")
    linear = None
    issues = []
    # Raw evidence survives if the alternative extractor fails.
    try:
        linear = poppler(data, "-raw")
        if len(linear) != len(layout):
            issues.append("linear-page-count-mismatch")
            linear = None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        issues.append("linear-extraction-failed:" + type(exc).__name__)
    db.executemany(
        "INSERT INTO pdf_pages VALUES(?,?,?,?,?,?)",
        [
            (
                n,
                i,
                text,
                alt,
                digest(text.encode()),
                digest(alt.encode()) if alt is not None else None,
            )
            for i, text in enumerate(layout, 1)
            for alt in [linear[i - 1] if linear is not None else None]
        ],
    )
    # Commit page text independently of the optional candidate parser below.
    db.commit()
    try:
        info = subprocess.run(
            ["pdfinfo", "-"],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=30,
            env=dict(os.environ, LC_ALL="C"),
        ).stdout
        match = re.search(rb"^Pages:\s+(\d+)\s*$", info, re.M)
        physical = int(match[1]) if match else None
    except (OSError, subprocess.SubprocessError):
        physical = None
    if physical != len(layout):
        issues.append("physical-page-count-unconfirmed")
    dates = set()
    for page in layout:
        for match in FOOTER.finditer(page):
            try:
                dates.add(datetime.strptime(match[1], "%d/%m/%Y").date().isoformat())
            except ValueError:
                issues.append("invalid-printed-imprint")
    edition = normalized_edition(item.get("edition"))
    edition_status = (
        "printed-date-match"
        if edition and dates == {edition}
        else "printed-date-conflict" if dates and edition else "unverified"
    )
    toc, body, units = infer_units(layout)
    db.execute(
        "INSERT INTO pdf_metadata VALUES(?,?,?,?,?,?)",
        (n, physical, packed(sorted(dates)), edition_status, int(toc), int(body)),
    )
    db.executemany(
        "INSERT INTO pdf_units VALUES(?,?,?,?,?,?,?,?,?,?)",
        [(n, i, *u[:-1], packed(u[-1])) for i, u in enumerate(units)],
    )
    if not toc or not body:
        issues.append("unlocated-toc-or-body")
    if edition_status != "printed-date-match":
        issues.append(edition_status)
    if any(
        u[6]
        in {"not-extracted", "ambiguous-candidate", "numbered-candidate", "schedule-heading-no-toc"}
        for u in units
    ):
        issues.append("candidate-coverage-needs-review")
    if not any(p.strip() for p in layout):
        issues.append("empty-text")
    return "partial-review" if issues else "parsed-review", "; ".join(issues) or None


def observed_toc(soup, act):
    """Keep recognizable TOC anchors even when neighboring links are malformed."""
    navs = soup.select("nav#toc")
    if len(navs) != 1:
        return None, ["missing-or-ambiguous-toc"]
    rows, issues, seen = [], [], set()
    for link in navs[0].select("a.nav-link"):
        href = link.get("href", "")
        try:
            target = urlsplit(href)
        except ValueError:
            issues.append("invalid-toc-link")
            continue
        anchor = target.fragment
        if (
            (target.scheme and target.scheme != "https")
            or (target.netloc and target.netloc != gate.ORIGIN)
            or (target.path and target.path != "/Act/" + act)
        ):
            if anchor.startswith(("pr", "Sc")) or link.has_attr("data-part"):
                issues.append("unrecognized-toc-link-origin")
            continue
        if re.fullmatch(r"Sc(?:[0-9]+[A-Za-z]*)?-", anchor):
            kind = "schedule"
        elif gate.SECTION.fullmatch(anchor):
            kind = "section"
            if not link.has_attr("data-part"):
                issues.append("unexpected-provision-toc-markup")
        else:
            if anchor.startswith("Sc"):
                issues.append("unrecognized-schedule-toc-anchor")
            elif link.has_attr("data-part") or anchor.startswith("pr"):
                issues.append("unrecognized-provision-toc-anchor")
            continue
        key = (anchor, kind)
        if key in seen:
            issues.append("duplicate-toc-unit")
        else:
            rows.append(key)
            seen.add(key)
    if not any(k == "section" for _, k in rows):
        issues.append("no-sections-in-toc")
    return rows, list(dict.fromkeys(issues))


def parse_html(db, n, item, data):
    soup = BeautifulSoup(data, "lxml")
    expected, issues = observed_toc(soup, item["act"])
    placeholders = len(soup.select(".dms[data-field=seriesId]"))
    base = item.get("final_url") or item.get("source_url")
    for ordinal, link in enumerate(soup.select("a[href]")):
        href = link["href"]
        try:
            resolved = urljoin(base, href) if base else (href if urlsplit(href).scheme else None)
            fragment = urlsplit(href).fragment or None
        except ValueError:
            resolved = fragment = None
            issues.append("invalid-html-link")
        db.execute(
            "INSERT INTO html_links VALUES(?,?,?,?,?,?)",
            (n, ordinal, href, resolved, fragment, link.get_text(" ", strip=True)),
        )
    db.execute(
        "INSERT INTO html_metadata VALUES(?,?,?,?,?)",
        (
            n,
            soup.title.get_text(" ", strip=True) if soup.title else None,
            packed(expected) if expected is not None else None,
            placeholders,
            "; ".join(issues) or None,
        ),
    )
    db.commit()
    fragments = parse_provisions(
        str(soup.select_one("#legis") or soup), item["act"], include_anchors=True
    )
    for i, f in enumerate(fragments):
        db.execute(
            "INSERT INTO html_fragments VALUES(?,?,?,?,?,?,?,?)",
            (
                n,
                i,
                f.get("source_anchor"),
                f.get("unit_kind"),
                f.get("heading"),
                f.get("provision_id"),
                f.get("content_text", ""),
                packed(f),
            ),
        )
    if placeholders:
        issues.append("unresolved-html-placeholders")
    if not fragments:
        issues.append("no-html-fragments")
    return "partial-review" if issues else "parsed-review", "; ".join(issues) or None


def run(manifest: Path, root: Path, output: Path):
    manifest, root, output = (
        manifest.resolve(strict=True),
        root.resolve(strict=True),
        output.absolute(),
    )
    if (
        not root.is_dir()
        or output.exists()
        or output.resolve() != output
        or not output.parent.is_dir()
    ):
        raise ValueError("unsafe or existing output")
    if any((p / ".git").exists() for p in (output.parent, *output.parent.parents)):
        raise ValueError("private output must be outside Git")
    raw, items = load_manifest(manifest)
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with sqlite3.connect(output) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO batches VALUES(1,?,?,?)", (digest(raw), raw.decode(), "retaining"))
        db.commit()
        for n, item in enumerate(items, 1):
            with db:
                retain(db, root, n, item)
        with db:
            # Exact repeated saved rows retain their receipt and BLOB reference, but
            # do not multiply candidate text. Separate failed attempts remain rows.
            db.execute("""UPDATE artifacts SET parse_status='duplicate-receipt',
                issue='identical earlier saved receipt'
                WHERE parse_status='pending' AND EXISTS(
                SELECT 1 FROM artifacts e WHERE e.id < artifacts.id
                AND e.receipt_json=artifacts.receipt_json
                AND e.actual_sha256=artifacts.actual_sha256
                AND e.retained_status='verified-bytes')""")
            db.execute("UPDATE batches SET state='parsing' WHERE id=1")
        for n, item in enumerate(items, 1):
            row = db.execute(
                "SELECT b.content FROM artifacts a JOIN blobs b ON a.actual_sha256=b.sha256 "
                "WHERE a.id=? AND a.parse_status='pending'",
                (n,),
            ).fetchone()
            if row is None:
                continue
            try:
                with db:
                    state, issue = (parse_pdf if item["role"] == "pdf" else parse_html)(
                        db, n, item, row[0]
                    )
                    db.execute(
                        "UPDATE artifacts SET parse_status=?,issue=? WHERE id=?", (state, issue, n)
                    )
            except (ValueError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
                with db:
                    db.execute(
                        "UPDATE artifacts SET parse_status='parser-error',issue=? WHERE id=?",
                        (type(exc).__name__ + ": " + str(exc)[:400], n),
                    )
        if (
            db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchall()
        ):
            raise RuntimeError("database integrity check failed")
        with db:
            db.execute("UPDATE batches SET state='finished-review' WHERE id=1")
        summary = dict(
            db.execute("SELECT retained_status,count(*) FROM artifacts GROUP BY retained_status")
        )
        parsed = dict(
            db.execute("SELECT parse_status,count(*) FROM artifacts GROUP BY parse_status")
        )
        return {
            "artifacts": len(items),
            "retained": summary,
            "receipts": dict(
                db.execute("SELECT receipt_status,count(*) FROM artifacts GROUP BY receipt_status")
            ),
            "parsed": parsed,
            "pdf_pages": db.execute("SELECT count(*) FROM pdf_pages").fetchone()[0],
            "pdf_units": db.execute("SELECT count(*) FROM pdf_units").fetchone()[0],
            "html_fragments": db.execute("SELECT count(*) FROM html_fragments").fetchone()[0],
            "html_links": db.execute("SELECT count(*) FROM html_links").fetchone()[0],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.manifest, args.root, args.output)
    print(json.dumps(result, sort_keys=True))
    return int(
        result["retained"].get("verified-bytes", 0) != result["artifacts"]
        or result["parsed"].get("parsed-review", 0) != result["artifacts"]
    )


if __name__ == "__main__":
    raise SystemExit(main())
