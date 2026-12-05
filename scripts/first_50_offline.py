#!/usr/bin/env python3
"""Finite offline first-50 validation. Reads fixed local files; never fetches or publishes."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

MANIFEST = Path(__file__).with_name("first_50_manifest.json")
RULESET = 2  # Bump when changing validation or receipt semantics.
ORIGIN = "sso.agc.gov.sg"
SGT = ZoneInfo("Asia/Singapore")
SECTION = re.compile(r"pr[0-9]+[A-Za-z]*-")
SCHEDULE = re.compile(r"Sc[0-9]+[A-Za-z]*-")
SHORTHAND = re.compile(r"[A-Za-z][A-Za-z0-9]+")
SHA256 = re.compile(r"[a-f0-9]{64}")
UTC_CAPTURE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z")
INPUTS = {"detail": "detail.html", "whole_document": "whole-document.html"}


class Rejected(ValueError):
    """Controlled evidence failure; never include source text in the error."""


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def unique(nodes, reason):
    require(len(nodes) == 1, reason)
    return nodes[0]


def compact_date(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{8}", value), "invalid-effective-date")
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        raise Rejected("invalid-effective-date") from None


def inspect_url(url, act, role):
    require(isinstance(url, str) and url == url.strip(), "invalid-source-url")
    try:
        p = urlsplit(url)
    except ValueError:
        raise Rejected("invalid-source-url") from None
    require(
        (p.scheme, p.netloc, p.path) == ("https", ORIGIN, f"/Act/{act}") and not p.fragment,
        "source-url-does-not-match-current-act",
    )
    params = parse_qs(p.query, keep_blank_values=True)
    if role == "whole_document":
        require(set(params) <= {"WholeDoc", "ValidDate"}, "unexpected-whole-document-query")
        require(params.get("WholeDoc") == ["1"], "whole-document-url-required")
    else:
        require(set(params) <= {"ValidDate"}, "unexpected-current-detail-query")
    raw_dates = params.get("ValidDate")
    require(raw_dates is None or len(raw_dates) == 1, "ambiguous-url-effective-date")
    return compact_date(raw_dates[0]) if raw_dates else None


def inspect_capture(metadata, blob, act, role):
    require(isinstance(metadata, dict), "invalid-capture-metadata")
    require(metadata.get("http_status") == 200, "capture-http-status-not-200")
    url = metadata.get("source_url")
    explicit_date = inspect_url(url, act, role)
    captured = metadata.get("retrieved_at")
    require(
        isinstance(captured, str) and UTC_CAPTURE.fullmatch(captured),
        "capture-time-must-be-utc",
    )
    try:
        retrieved = datetime.fromisoformat(captured)
    except ValueError:
        raise Rejected("invalid-capture-time") from None
    claimed = metadata.get("sha256")
    require(
        isinstance(claimed, str) and SHA256.fullmatch(claimed) and claimed == digest(blob),
        "capture-hash-mismatch",
    )
    return (
        {
            "source_url": url,
            "retrieved_at": captured,
            "sha256": claimed,
            "http_status": 200,
        },
        explicit_date,
        retrieved.astimezone(SGT).date(),
    )


def has_version_date(href):
    try:
        return "ValidDate" in parse_qs(urlsplit(href).query, keep_blank_values=True)
    except ValueError:
        raise Rejected("invalid-selected-version-link") from None


def identity(soup, act, role, explicit_date, capture_date):
    filters = []
    for node in soup.select("div.global-vars[data-json]"):
        try:
            obj = json.loads(node["data-json"])
        except ValueError:
            continue
        if isinstance(obj, dict) and "currViewFilter" in obj:
            filters.append(obj)
    page = unique(filters, "missing-or-ambiguous-page-identity")
    view = page.get("currViewFilter")
    require(
        isinstance(view, dict) and view.get("DocType") == "Act" and view.get("DocNo") == act,
        "wrong-act-in-page",
    )
    require(page.get("currUrlPath") == f"/Act/{act}", "wrong-current-path-in-page")
    require(view.get("DocStatus") == "Current", "not-current-in-page")
    require(
        not any(
            view.get(k)
            for k in (
                "QueryDate1",
                "DocDate",
                "TransactionDate",
                "ViewType",
                "CompareDate",
                "ShowDiff",
                "PrintType",
                "ProvIds",
                "GetPartialView",
                "Phrase",
                "Exact",
                "Any",
                "Without",
                "RefinePhrase",
                "CustomSearchId",
            )
        ),
        "non-current-or-filtered-page-mode",
    )
    whole = view.get("WholeDoc")
    if role == "whole_document":
        require(whole in (True, 1, "1"), "whole-document-mode-not-confirmed")
    else:
        require(whole in (None, False, 0, "", "0"), "reference-is-not-current-detail")
    banners = soup.select(".status-value")
    require(banners, "missing-current-banner")
    dates = set()
    # The saved SSO markup repeats the current banner in mobile, desktop
    # and modal layouts. All copies must agree; ignore only the known tooltip.
    for banner in banners:
        for tooltip in banner.select("#statusInfo, .show-status-info"):
            tooltip.decompose()
        match = re.fullmatch(
            r"Current version as at\s+(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})",
            " ".join(banner.get_text(" ", strip=True).split()),
        )
        require(match, "not-current-banner")
        dates.add(match[1])
    banner_date = unique(list(dates), "ambiguous-current-as-at")
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    try:
        day, mon, yr = banner_date.split()
        as_at = date(int(yr), months.index(mon) + 1, int(day))
    except ValueError:
        raise Rejected("invalid-current-as-at") from None

    selected = soup.select("#docTimeline li.selected")
    require(selected, "missing-selected-timeline-version")
    evidence = set()
    for node in selected:
        row_id = node.get("data-id")
        require(
            isinstance(row_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row_id),
            "missing-or-invalid-selected-version-id",
        )
        # SSO repeats the exact date href in the timeline popover. Compare
        # distinct values, and do not mistake amending links for date anchors.
        href = unique(
            list(
                {
                    tag["href"]
                    for tag in node.find_all("a", href=True)
                    if has_version_date(tag["href"]) and "file-download" not in tag.get("class", [])
                }
            ),
            "missing-or-ambiguous-selected-version-link",
        )
        require(
            href.startswith(f"/Act/{act}?") or href.startswith(f"https://{ORIGIN}/Act/{act}?"),
            "selected-timeline-link-is-not-current-act",
        )
        full = f"https://{ORIGIN}{href}" if href.startswith("/") else href
        effective = inspect_url(full, act, "detail")
        require(effective is not None, "missing-selected-effective-date")
        evidence.add((row_id, effective))
    version_id, effective = unique(list(evidence), "ambiguous-selected-version")
    for key in ("ValidDate", "ValidDt"):
        if view.get(key) not in (None, ""):
            require(compact_date(view[key]) == effective, "page-effective-date-mismatch")
    require(explicit_date is None or explicit_date == effective, "url-effective-date-mismatch")
    require(effective <= as_at <= capture_date, "invalid-version-date-order")
    return {
        "selected_timeline_id": version_id,
        "effective_date": effective.isoformat(),
        "current_as_at": as_at.isoformat(),
    }


def expected_units(soup):
    toc = unique(soup.select("nav#toc"), "missing-or-ambiguous-toc")
    result = []
    for link in toc.select("a.nav-link"):
        target = link.get("href", "")
        if target.startswith("#"):
            anchor = target[1:]
            if SCHEDULE.fullmatch(anchor):
                result.append((anchor, "schedule"))
                continue
            if anchor.startswith("Sc"):
                raise Rejected("unrecognized-schedule-toc-anchor")
            if SECTION.fullmatch(anchor):
                require(link.has_attr("data-part"), "unexpected-provision-toc-markup")
                result.append((anchor, "section"))
                continue
        require(not link.has_attr("data-part"), "unrecognized-provision-toc-anchor")
    require(any(kind == "section" for _, kind in result), "no-sections-in-toc")
    require(len(set(result)) == len(result), "duplicate-toc-unit")
    return result


def payload_text(node):
    for unwanted in node.select("script, style, template, [hidden], .amendNote, td.prov1Hdr"):
        unwanted.decompose()
    return node.get_text(" ", strip=True)


def substantive(text):
    # Section numbers, nested paragraph labels, and punctuation can survive an empty body.
    text = re.sub(r"^\s*\d+[A-Za-z]*\.?\s*", "", text)
    text = re.sub(r"[—–-]?\(\s*(?:\d+[a-z]?|[a-z]|[ivxlcdm]+)\s*\)", " ", text, flags=re.I)
    return bool(re.search(r"\w", text))


def body_units(body):
    """Inventory recognised anchors, including headings whose payload is missing."""
    units = []
    for unit in body.select("div.prov1, div.prov1Rep, div.schedule"):
        if unit.find_parent("div", class_="schedule") is not None:
            continue
        classes = unit.get("class", [])
        if "schedule" in classes:
            header = unique(unit.select("td.sHdr[id]"), "missing-or-ambiguous-schedule-anchor")
            anchor = header["id"]
            require(SCHEDULE.fullmatch(anchor), "unrecognized-schedule-body-anchor")
            # Use payload cells themselves. Captions, headers and reference rows
            # can contain words even when every data cell is empty.
            cells = unit.select(
                "td.sProv, td.sPara, td.sSubPara, td.sTxt, td.prov1Txt, td.pTxt, td.pIndentTxt, "
                "td.s1Txt, td.def, table.tbl td"
            )
            cells.extend(unit.find_all("td", class_=re.compile(r"^(sBody|sProv|sPara)")))
            has_text = any(
                substantive(payload_text(cell)) for cell in cells if not cell.find_parent("thead")
            )
            units.append((anchor, "schedule", "text" if has_text else "missing-body"))
            continue
        if "prov1Rep" in classes:
            anchor = unit.get("id", "")
            require(SECTION.fullmatch(anchor), "unrecognized-repealed-section-anchor")
            mark = unique(unit.select("td.prov1RepText"), f"missing-repeal-marker:{anchor}")
            require(
                re.search(r"\b(repealed|deleted|omitted)\b", payload_text(mark), re.I),
                f"missing-repeal-marker:{anchor}",
            )
            units.append((anchor, "section", "explicit-omission"))
            continue
        headers = [h for h in unit.select("td.prov1Hdr[id]") if SECTION.fullmatch(h["id"])]
        anchor = unique(headers, "missing-or-ambiguous-section-anchor")["id"]
        tables = unit.find_all("table", recursive=False)
        # Strip heading cells, including nested headings, without discarding their siblings.
        words = " ".join(payload_text(t) for t in tables)
        units.append((anchor, "section", "text" if substantive(words) else "missing-body"))
    return units


def check_units(units, expected):
    for anchor, kind, evidence in units:
        require(evidence != "missing-body", f"{kind}-body-missing:{anchor}")
    keys = [(a, k) for a, k, _ in units]
    require(len(keys) == len(set(keys)), "duplicate-body-unit")
    missing = sorted(set(expected) - set(keys))
    extra = sorted(set(keys) - set(expected))
    if missing or extra:
        # Limit diagnostic size for a completely unexpanded Act.
        raise Rejected(
            f"body-toc-mismatch:missing={len(missing)}:{','.join(a for a, _ in missing[:12])};"
            f"extra={len(extra)}:{','.join(a for a, _ in extra[:12])}"
        )
    require(keys == expected, "body-toc-order-mismatch")
    require(
        any(k == "section" and status == "text" for _, k, status in units),
        "no-substantive-section-text",
    )
    return [{"anchor": a, "kind": k, "evidence": status} for a, k, status in units]


def inspect_body(soup, expected):
    body = unique(soup.select("#legis"), "missing-or-ambiguous-legislation-body")
    require(not body.select(".dms[data-field=seriesId]"), "unresolved-legislation-placeholder")
    return check_units(body_units(body), expected)


def validate_act(act, blobs):
    try:
        meta = json.loads(blobs["capture"])
    except (ValueError, UnicodeError):
        raise Rejected("invalid-capture-json") from None
    require(isinstance(meta, dict) and set(meta) == set(INPUTS), "invalid-capture-fields")
    evidence, versions, tocs = {}, {}, {}
    for role in INPUTS:
        blob = blobs[role]
        try:
            html = blob.decode("utf-8-sig")
        except UnicodeError:
            raise Rejected("saved-html-must-be-utf8") from None
        require(html.strip(), "empty-saved-html")
        proof, explicit, capture_date = inspect_capture(meta[role], blob, act, role)
        soup = BeautifulSoup(html, "lxml")
        versions[role] = identity(soup, act, role, explicit, capture_date)
        tocs[role] = expected_units(soup)
        evidence[role] = proof
    require(
        versions["detail"] == versions["whole_document"], "reference-candidate-version-mismatch"
    )
    require(tocs["detail"] == tocs["whole_document"], "reference-candidate-toc-mismatch")
    units = inspect_body(soup, tocs["detail"])
    return {"version": versions["detail"], "captures": evidence, "units": units}


def read_inputs(root, act):
    directory = root / act
    if not directory.exists():
        return {}, ["detail", "whole_document", "capture"]
    require(directory.is_dir() and not directory.is_symlink(), "unsafe-act-input-directory")
    sources, missing = {}, []
    for key, name in (INPUTS | {"capture": "capture.json"}).items():
        path = directory / name
        require(not path.is_symlink(), "unsafe-input-file")
        if not path.exists():
            missing.append(key)
            continue
        require(path.is_file(), "unsafe-input-file")
        limit = 64 * 1024 if key == "capture" else 32 * 1024 * 1024
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        require(len(data) <= limit, "offline-input-size-limit")
        sources[key] = data
    return sources, missing


def assess(root, act, rank, previous):
    row = {"rank": rank, "act": act}
    try:
        blobs, missing = read_inputs(root, act)
        if missing:
            return row | {"status": "pending", "missing": missing}
        hashes = {k: digest(b) for k, b in blobs.items()}
        if previous and previous.get("status") == "validated" and previous.get("inputs") == hashes:
            return previous
        return row | {"status": "validated", "inputs": hashes, **validate_act(act, blobs)}
    except Rejected as e:
        return row | {"status": "rejected", "reason": str(e)}
    except OSError:
        return row | {"status": "rejected", "reason": "offline-input-read-error"}


def private_directory(path):
    if not path.exists():
        path.mkdir(mode=0o700)
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "state-directory-must-be-owner-only-0700-and-not-a-symlink",
    )


def open_private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1,
            "state-file-must-be-owner-only-0600-regular-file",
        )
    except BaseException:
        os.close(fd)
        raise
    return fd


def load_report(path, header, acts):
    if not path.exists():
        require(not path.is_symlink(), "unsafe-state-report")
        return []
    with os.fdopen(open_private_file(path, os.O_RDONLY), "r", encoding="utf-8") as handle:
        try:
            report = json.load(handle)
        except ValueError:
            raise Rejected("invalid-state-report") from None
    require(isinstance(report, dict), "invalid-state-report")
    require(
        all(report.get(k) == v for k, v in header.items()), "state-manifest-or-ruleset-mismatch"
    )
    rows = report.get("acts")
    require(isinstance(rows, list) and len(rows) <= len(acts), "invalid-state-rows")
    for rank, row in enumerate(rows, 1):
        require(
            isinstance(row, dict)
            and row.get("rank") == rank
            and row.get("act") == acts[rank - 1]
            and row.get("status") in ("pending", "rejected", "validated"),
            "invalid-state-row",
        )
        if row["status"] == "validated":
            require(
                isinstance(row.get("inputs"), dict)
                and isinstance(row.get("version"), dict)
                and isinstance(row.get("captures"), dict)
                and isinstance(row.get("units"), list)
                and row["units"],
                "invalid-state-receipt",
            )
    return rows


def write_report(path, header, rows, checked_prefix):
    scan_complete = checked_prefix == 50
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".report-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                header
                | {
                    "scan_complete": scan_complete,
                    "all_50_validated": scan_complete
                    and all(row["status"] == "validated" for row in rows),
                    "checked_prefix": checked_prefix,
                    "acts": rows,
                },
                handle,
                indent=2,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def run(inputs, state):
    require(inputs.is_dir() and not inputs.is_symlink(), "input-root-must-be-local-directory")
    roots = inputs.resolve(), state.resolve()
    require(
        roots[0] != roots[1] and not any(a.is_relative_to(b) for a, b in (roots, roots[::-1])),
        "input-and-state-directories-must-be-separate",
    )
    manifest_bytes = MANIFEST.read_bytes()
    manifest = json.loads(manifest_bytes)
    acts = manifest["acts"]
    require(
        manifest["version"] == 1
        and len(acts) == len(set(acts)) == 50
        and all(SHORTHAND.fullmatch(a) for a in acts),
        "invalid-fixed-manifest",
    )
    checkout = MANIFEST.parent.parent.resolve()
    require(not roots[1].is_relative_to(checkout), "state-directory-must-be-outside-checkout")
    private_directory(state)
    header = {
        "ruleset": RULESET,
        "manifest_sha256": digest(manifest_bytes),
        "scope": "first-50-offline",
    }
    report = state / "report.json"
    with os.fdopen(open_private_file(state / ".lock", os.O_RDWR | os.O_CREAT), "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("state-directory-is-in-use") from None
        previous = load_report(report, header, acts)
        rows = []
        write_report(report, header, previous, 0)
        for rank, act in enumerate(acts, 1):
            old = previous[rank - 1] if rank <= len(previous) else None
            rows.append(assess(inputs, act, rank, old))
            # Keep the unvisited tail: an interruption cannot erase prior receipts.
            write_report(report, header, rows + previous[rank:], rank)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        rows = run(args.input_dir, args.state_dir)
    except (Rejected, OSError) as e:
        parser.exit(2, f"Offline validation could not run: {e}\n")
    statuses = ("validated", "pending", "rejected")
    print(
        "offline first-50: "
        + ", ".join(f"{sum(r['status'] == s for r in rows)} {s}" for s in statuses)
    )
    for row in rows:
        if row["status"] == "rejected":
            print(f"{row['rank']:02} {row['act']}: {row['reason']}")
    return 0 if all(row["status"] == "validated" for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
