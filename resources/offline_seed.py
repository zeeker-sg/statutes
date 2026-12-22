"""Private Zeeker build projection of retained statute evidence, not a public release."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tomllib
from collections import defaultdict
from contextlib import closing
from pathlib import Path

import ids
import parse_detail

STAGE_ENV = "STATUTES_REVIEW_STAGE"
REVIEW_NAME = "statutes-review"
REVIEW_DB = "statutes-review.db"
SCHEDULES = [
    "FIRST",
    "SECOND",
    "THIRD",
    "FOURTH",
    "FIFTH",
    "SIXTH",
    "SEVENTH",
    "EIGHTH",
    "NINTH",
    "TENTH",
    "ELEVENTH",
    "TWELFTH",
    "THIRTEENTH",
    "FOURTEENTH",
    "FIFTEENTH",
    "SIXTEENTH",
    "SEVENTEENTH",
    "EIGHTEENTH",
    "NINETEENTH",
    "TWENTIETH",
]


def enabled():
    # Even an accidentally omitted env variable in the copied review project
    # must not fall through into the live collector.
    if os.environ.get(STAGE_ENV):
        return True
    config = Path("zeeker.toml")
    return (
        config.exists()
        and tomllib.loads(config.read_text()).get("project", {}).get("name") == REVIEW_NAME
    )


def guard():
    """Refuse to run the provisional projection in a normal project or Git checkout."""
    config = tomllib.loads(Path("zeeker.toml").read_text())
    project = config.get("project", {})
    cwd = Path.cwd().resolve()
    if project.get("name") != REVIEW_NAME or project.get("database") != REVIEW_DB:
        raise RuntimeError("offline candidate mode requires isolated statutes-review project")
    if any((p / ".git").exists() for p in (cwd, *cwd.parents)):
        raise RuntimeError("review project must be outside Git")
    if not os.environ.get(STAGE_ENV):
        raise RuntimeError("review project requires a retained staging DB")
    stage = Path(os.environ[STAGE_ENV]).resolve(strict=True)
    if stage == (cwd / REVIEW_DB).resolve():
        raise RuntimeError("review destination is the staging DB")
    return stage


def pdf_key(kind, label):
    if kind == "section":
        return ("section", label)
    name = label.upper().removesuffix(" SCHEDULE")
    if name in SCHEDULES:
        return ("schedule", str(SCHEDULES.index(name) + 1))
    if label.upper() in {"SCHEDULE", "THE SCHEDULE"}:
        return ("schedule", "1")
    return ("schedule", label)


def html_key(kind, anchor):
    if kind == "longtitle":
        return ("longtitle", "")
    if not anchor:
        return None
    if match := re.fullmatch(r"pr([0-9]+[A-Za-z]*)-", anchor):
        return ("section", match[1])
    if match := re.fullmatch(r"Sc([0-9]*[A-Za-z]*)-", anchor):
        return ("schedule", match[1] or "1")
    return None


def natural_key(key):
    kind, label = key
    m = re.match(r"(\d+)(.*)", label)
    return (
        {"longtitle": 0, "section": 1, "schedule": 2}.get(kind, 3),
        int(m[1]) if m else 0,
        m[2] if m else label,
    )


def get_plan():
    path = guard()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT state FROM batches").fetchone()[0] != "finished-review":
            raise RuntimeError("incomplete staging batch")
        metas = defaultdict(list)
        for r in db.execute(
            "SELECT * FROM artifacts WHERE retained_status='verified-bytes' ORDER BY id"
        ):
            metas[r["act"]].append(dict(r))
        plans = {}
        for act, items in metas.items():
            dates = [i["edition"] for i in items if i["edition"]]
            edition = max(dates) if dates else None
            items = [i for i in items if i["edition"] == edition]
            a_id = ids.act_id(act)
            source = next((i for i in items if i["role"] == "detail"), None)
            pdf = next((i for i in items if i["role"] == "pdf"), None)
            title = next((i["title"] for i in items if i["title"]), act)
            detail = {}
            versions = []
            if source:
                blob = db.execute(
                    "SELECT content FROM blobs WHERE sha256=?", (source["actual_sha256"],)
                ).fetchone()
                if blob:
                    try:
                        detail = parse_detail.parse_detail_page(blob[0].decode("utf-8-sig"))
                        versions = detail.get("versions", [])
                    except (ValueError, UnicodeError):
                        pass
            if not versions and edition:
                versions = [
                    dict(
                        valid_date=edition,
                        doc_date=None,
                        amended_by=None,
                        historical_url=None,
                        pdf_url=pdf["source_url"] if pdf else None,
                        is_current=False,
                    )
                ]
            alternatives = defaultdict(list)
            for item in items:
                if item["role"] != "pdf":
                    grouped = defaultdict(list)
                    for f in db.execute(
                        "SELECT * FROM html_fragments WHERE artifact_id=? ORDER BY ordinal",
                        (item["id"],),
                    ):
                        key = html_key(f["kind"], f["anchor"])
                        if (
                            key
                            and f["content_text"].strip()
                            and f["content_text"].strip() != (f["heading"] or "").strip()
                        ):
                            grouped[key].append(dict(f))
                    for key, group in grouped.items():
                        # Pick one observed HTML representation, retaining all source evidence in staging.
                        alternatives[key].append((item, group))
            rows, evidence = [], []
            used = set()
            for key in sorted(alternatives, key=natural_key):
                item, group = max(
                    alternatives[key],
                    key=lambda g: (
                        sum(len(f["content_text"]) for f in g[1]),
                        g[0]["role"] == "whole_document",
                        -g[0]["id"],
                    ),
                )
                for f in group:
                    raw = json.loads(f["fragment_json"])
                    pid = f["provision_id"]
                    if not pid or pid in used:
                        continue
                    used.add(pid)
                    content = f["content_text"]
                    row = {
                        k: raw.get(k)
                        for k in (
                            "provision_num",
                            "unit_kind",
                            "heading",
                            "part_num",
                            "part_heading",
                            "structure_json",
                            "source_notes",
                        )
                    }
                    row.update(
                        id=ids.fragment_id(a_id, pid),
                        parent_id=a_id,
                        provision_id=pid,
                        seq=0,
                        content_text=content,
                    )
                    rows.append((key, row))
                    observed = db.execute(
                        """SELECT DISTINCT h.resolved_url FROM html_links h JOIN artifacts a ON a.id=h.artifact_id
                           WHERE a.act=? AND a.edition IS ? AND h.target_anchor=?
                           AND (h.resolved_url LIKE ? OR h.resolved_url LIKE ?)""",
                        (
                            act,
                            edition,
                            f["anchor"],
                            "https://sso.agc.gov.sg/Act/" + act + "?%",
                            "https://sso.agc.gov.sg/Act/" + act + "#%",
                        ),
                    ).fetchall()
                    evidence.append(
                        dict(
                            fragment_id=row["id"],
                            act=act,
                            edition=edition,
                            artifact_sha256=item["actual_sha256"],
                            source_kind="html",
                            source_anchor=f["anchor"],
                            status="unverified-structured-candidate",
                            source_url=observed[0][0] if len(observed) == 1 else item["source_url"],
                            first_page=None,
                            last_page=None,
                        )
                    )
            htmlkeys = {k for k, _ in rows}
            if pdf:
                for u in db.execute(
                    "SELECT * FROM pdf_units WHERE artifact_id=? ORDER BY ordinal", (pdf["id"],)
                ):
                    key = pdf_key(u["kind"], u["label"])
                    if (
                        key in htmlkeys
                        or u["status"]
                        in (
                            "not-extracted",
                            "ambiguous-candidate",
                            "printed-repeal-marker",
                            "printed-repeal-range",
                        )
                        or not u["candidate_text"]
                    ):
                        continue
                    pid = act + ("/s" if key[0] == "section" else "/sch") + key[1]
                    if pid in used:
                        continue
                    used.add(pid)
                    row = dict(
                        id=ids.fragment_id(a_id, pid),
                        parent_id=a_id,
                        provision_id=pid,
                        provision_num=key[1] if key[0] == "section" else None,
                        unit_kind=key[0],
                        heading=u["heading"] or u["label"],
                        part_num=None,
                        part_heading=None,
                        seq=0,
                        content_text=u["candidate_text"],
                        structure_json=None,
                        source_notes="Private review: PDF-derived candidate, not verified text.",
                    )
                    rows.append((key, row))
                    links = db.execute(
                        "SELECT DISTINCT resolved_url FROM unit_link_candidates WHERE pdf_artifact=? AND ordinal=?",
                        (pdf["id"], u["ordinal"]),
                    ).fetchall()
                    evidence.append(
                        dict(
                            fragment_id=row["id"],
                            act=act,
                            edition=edition,
                            artifact_sha256=pdf["actual_sha256"],
                            source_kind="pdf",
                            source_anchor=None,
                            status=u["status"],
                            source_url=links[0][0] if len(links) == 1 else pdf["source_url"],
                            first_page=u["first_page"],
                            last_page=u["last_page"],
                        )
                    )
            rows = [r for _, r in sorted(rows, key=lambda r: natural_key(r[0]))]
            for i, r in enumerate(rows):
                r["seq"] = i
            stamp = hashlib.sha256(
                json.dumps(
                    [edition, [i["actual_sha256"] for i in items], rows],
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            catalog = dict(
                id=a_id,
                shorthand=act,
                title=title,
                year=int(act[-4:]) if re.search(r"\d{4}$", act) else None,
                status="review",
                subtype=None,
                current_as_at=detail.get("current_as_at"),
                listing_stamp=stamp,
                source_url=source["source_url"] if source else None,
                pdf_url=pdf["source_url"] if pdf else None,
                rss_url=None,
                has_sl=None,
                long_title=detail.get("long_title"),
                content_text="\n\n".join(r["content_text"] for r in rows) or None,
                has_content=bool(rows),
                fragment_count=len(rows),
                extracted_at=None,
                created_at=None,
            )
            plans[act] = (catalog, rows, evidence, versions, edition)
        return plans


def ensure_review(db):
    db["review_acts"].create(
        {"act": str, "edition": str, "stamp": str}, pk="act", if_not_exists=True
    )
    db["review_fragments"].create(
        {
            "fragment_id": str,
            "act": str,
            "edition": str,
            "artifact_sha256": str,
            "source_kind": str,
            "source_anchor": str,
            "status": str,
            "source_url": str,
            "first_page": int,
            "last_page": int,
        },
        pk="fragment_id",
        if_not_exists=True,
    )


def _insert_rows(conn, table, rows):
    if rows:
        fields = list(rows[0])
        conn.executemany(
            f"INSERT INTO [{table}] ("
            + ",".join("[" + f + "]" for f in fields)
            + ") VALUES ("
            + ",".join("?" for _ in fields)
            + ")",
            [[r[f] for f in fields] for r in rows],
        )


def update_catalog(db, plans):
    ensure_review(db)
    new = []
    for act, (catalog, rows, evidence, versions, edition) in plans.items():
        previous = list(db["review_acts"].rows_where("act=?", [act]))
        existing = list(db["acts"].rows_where("id=?", [catalog["id"]]))
        if (
            previous
            and previous[0]["edition"]
            and (not edition or edition < previous[0]["edition"])
        ):
            continue
        if (
            previous
            and previous[0]["edition"] == edition
            and existing
            and (existing[0]["fragment_count"] or 0) > len(rows)
        ):
            continue
        if existing:
            if existing[0]["status"] != "review":
                raise RuntimeError("refusing to change non-review Act")
            # Zeeker skips its fragment callback for a resource returning zero
            # new main rows. Existing-only updates therefore replace affected
            # fragments and their evidence here, in the same private transaction.
            fields = {k: v for k, v in catalog.items() if k != "id"}
            with db.conn:
                db.conn.execute(
                    "UPDATE acts SET "
                    + ",".join("[" + k + "] = ?" for k in fields)
                    + " WHERE id=?",
                    [*fields.values(), catalog["id"]],
                )
                db.conn.execute("DELETE FROM acts_fragments WHERE parent_id=?", [catalog["id"]])
                db.conn.execute("DELETE FROM review_fragments WHERE act=?", [act])
                _insert_rows(db.conn, "acts_fragments", rows)
                _insert_rows(db.conn, "review_fragments", evidence)
                db.conn.execute(
                    "INSERT INTO review_acts(act,edition,stamp) VALUES(?,?,?) ON CONFLICT(act) DO UPDATE SET edition=excluded.edition,stamp=excluded.stamp",
                    (act, edition, catalog["listing_stamp"]),
                )
        else:
            new.append(catalog)
            db["review_acts"].upsert(
                dict(act=act, edition=edition, stamp=catalog["listing_stamp"]), pk="act"
            )
    return new


def fragments(db, plans):
    ensure_review(db)
    result = []
    for act, (catalog, rows, evidence, versions, edition) in plans.items():
        state = list(db["review_acts"].rows_where("act=?", [act]))
        if not state or state[0]["stamp"] != catalog["listing_stamp"]:
            continue
        db["acts_fragments"].delete_where("parent_id=?", [catalog["id"]])
        db["review_fragments"].delete_where("act=?", [act])
        db["review_fragments"].insert_all(evidence, pk="fragment_id")
        result.extend(rows)
    return result


def version_rows(db, plans):
    ensure_review(db)
    result = []
    for act, (catalog, rows, evidence, versions, edition) in plans.items():
        state = list(db["review_acts"].rows_where("act=?", [act]))
        if not state or state[0]["stamp"] != catalog["listing_stamp"]:
            continue
        for v in versions:
            if not v.get("valid_date"):
                continue
            # Same IDs/schema as the normal build; not an independently attested current edition.
            vid = ids.version_id(catalog["id"], v["valid_date"])
            row = dict(
                id=vid,
                act_id=catalog["id"],
                shorthand=act,
                valid_date=v["valid_date"],
                doc_date=v.get("doc_date"),
                amended_by=v.get("amended_by"),
                historical_url=v.get("historical_url"),
                pdf_url=v.get("pdf_url"),
                is_current=bool(v.get("is_current")),
                created_at=None,
            )
            if list(db["act_versions"].rows_where("id=?", [vid])):
                db.execute(
                    "UPDATE act_versions SET is_current=? WHERE id=?", [row["is_current"], vid]
                )
            else:
                result.append(row)
    return result
