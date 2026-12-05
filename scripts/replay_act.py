#!/usr/bin/env python3
"""Rehearse review of one Act from a saved detail and candidate HTML file, entirely offline."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from resources.parse_provisions import parse_provisions  # noqa: E402
from scripts import first_50_offline as gate  # noqa: E402

MODE = "local-fixture-replay"
LIMIT = 32 * 1024 * 1024


def private_file(path):
    return os.fdopen(gate.open_private_file(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb")


def write_json(path, value):
    # The verdict and provenance are readable only after the whole JSON is written.
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save_inputs(detail, candidate, raw, context, event):
    sources, manifest = {}, {}
    for role, path in (("detail", detail), ("candidate", candidate)):
        gate.require(path.is_file(), "input-must-be-a-local-file")
        with path.open("rb") as handle:
            data = handle.read(LIMIT + 1)
        gate.require(len(data) <= LIMIT, "offline-input-size-limit")
        name = f"{role}.html"
        with private_file(raw / name) as handle:
            handle.write(data)
        sources[role] = data
        manifest[role] = {"file": name, "bytes": len(data), "sha256": gate.digest(data)}
        write_json(raw / "provenance.json", context | {"inputs": manifest})
        event("save-input", "saved", role=role, bytes=len(data))
    return sources


def difference(left, right):
    """Ordered evidence gaps. None means that side could not be inspected."""
    if left is None or right is None:
        return None
    known = set(right)
    return [anchor for anchor in left if anchor not in known]


def coverage_by_kind(expected, units, fragments):
    coverage = {}
    for kind in ("section", "schedule"):
        wanted = [a for a, k in expected if k == kind] if expected is not None else None
        seen = text = heading_only = omissions = parsed = None
        if units is not None:
            rows = [(a, e) for a, k, e in units if k == kind]
            seen = [a for a, _ in rows]
            text = [a for a, e in rows if e == "text"]
            heading_only = [a for a, e in rows if e == "missing-body"]
            omissions = [a for a, e in rows if e == "explicit-omission"]
            extracted = {
                f["source_anchor"]
                for f in fragments
                if f["unit_kind"] == kind
                and f["content_text"].strip()
                and f["content_text"].strip() != f["heading"]
            }
            # A split section counts once. Heading-only fragments never satisfy the TOC.
            parsed = list(dict.fromkeys(a for a in text if a in extracted))
        coverage[kind] = {
            "expected": wanted,
            "observed": seen,
            "parsed": parsed,
            "missing": difference(wanted, seen),
            "extra": difference(seen, wanted),
            "heading_only": heading_only,
            "explicit_omissions": omissions,
            "unextracted_text": difference(text, parsed),
        }
    return coverage


def review(act, sources, replay_date):
    reasons, versions, tocs = [], {}, {}
    units, fragments = None, []
    for role, data in sources.items():
        try:
            soup = BeautifulSoup(data.decode("utf-8-sig"), "lxml")
        except UnicodeError:
            reasons.append(f"{role}:saved-html-must-be-utf8")
            continue
        try:
            versions[role] = gate.identity(
                soup, act, "whole_document" if role == "candidate" else role, None, replay_date
            )
        except gate.Rejected as e:
            reasons.append(f"{role}:{e}")
        try:
            tocs[role] = gate.expected_units(soup)
        except gate.Rejected as e:
            reasons.append(f"{role}:{e}")
        if role == "candidate":
            try:
                body = gate.unique(soup.select("#legis"), "missing-or-ambiguous-legislation-body")
                fragments = parse_provisions(str(body), act, include_anchors=True)
                if body.select(".dms[data-field=seriesId]"):
                    reasons.append("unresolved-legislation-placeholder")
                units = gate.body_units(body)
            except gate.Rejected as e:
                reasons.append(str(e))
    if len(versions) == 2 and versions["detail"] != versions["candidate"]:
        reasons.append("reference-candidate-version-mismatch")
    if len(tocs) == 2 and tocs["detail"] != tocs["candidate"]:
        reasons.append("reference-candidate-toc-mismatch")
    expected = tocs.get("detail")
    if expected is not None and units is not None:
        try:
            gate.check_units(units, expected)
        except gate.Rejected as e:
            reasons.append(str(e).split(":")[0])  # full ID lists go in the coverage receipt
    coverage = coverage_by_kind(expected, units, fragments)
    if any(row["unextracted_text"] for row in coverage.values()):
        reasons.append("extractor-missing-substantive-body")
    return versions, coverage, fragments, reasons


def run(args):
    gate.require(gate.SHORTHAND.fullmatch(args.act) and len(args.act) <= 64, "invalid-act-id")
    out = args.output.resolve()
    gate.require(
        not any((p / ".git").exists() for p in (out, *out.parents)),
        "output-must-be-outside-git",
    )
    out.mkdir(mode=0o700)  # Exclusive run directory. The final verdict is written last.
    trace = private_file(out / "trace.jsonl") if args.verbose else None
    start = time.monotonic()
    now = datetime.now(UTC)
    context = {
        "run_id": uuid.uuid4().hex,
        "act": args.act,
        "mode": MODE,
        "replayed_at": now.isoformat(),
        "original_live_capture": False,
    }

    def event(stage, outcome, **fields):
        if trace is not None:
            row = {
                "run_id": context["run_id"],
                "act": args.act,
                "mode": MODE,
                "utc": datetime.now(UTC).isoformat(),
                "elapsed_ms": round((time.monotonic() - start) * 1000),
                "stage": stage,
                "outcome": outcome,
                **fields,
            }
            trace.write((json.dumps(row) + "\n").encode())
            trace.flush()

    try:
        event("replay", "started")
        raw = out / "raw"
        raw.mkdir(mode=0o700)
        sources = save_inputs(args.detail, args.candidate, raw, context, event)
        event("extract", "started")
        versions, coverage, fragments, reasons = review(
            args.act, sources, now.astimezone(gate.SGT).date()
        )
        event("extract", "finished", fragments=len(fragments))
        write_json(out / "coverage.json", context | {"units": coverage})
        counts = {}
        for kind, row in coverage.items():
            counts[kind] = {
                key: len(row[key]) if row[key] is not None else None
                for key in ("expected", "observed", "parsed", "explicit_omissions", "missing")
            }
        event("coverage", "recorded", counts=counts, receipt="coverage.json")
        results = out / "review"
        results.mkdir(mode=0o700)
        write_json(results / "fragments.json", context | {"fragments": fragments})
        status = "requires-review" if reasons else "fixture-complete"
        verdict = {"status": status, "reasons": reasons, "page_versions": versions}
        write_json(results / "validation.json", context | verdict)
        event("review", status, reasons=reasons)
        print(f"{args.act} {MODE}: {status}" + (f" ({', '.join(reasons)})" if reasons else ""))
        return int(bool(reasons))
    except (gate.Rejected, OSError) as e:
        event(
            "replay",
            "stopped",
            reason=str(e) if isinstance(e, gate.Rejected) else "local-file-error",
        )
        raise
    finally:
        if trace is not None:
            trace.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--act", required=True)
    parser.add_argument("--detail", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument(
        "--output", required=True, type=Path, help="new private directory outside Git"
    )
    parser.add_argument(
        "--verbose", action="store_true", help="write private trace.jsonl in the run directory"
    )
    try:
        return run(parser.parse_args(argv))
    except gate.Rejected as e:
        parser.exit(2, f"Replay stopped: {e}\n")
    except FileExistsError:
        parser.exit(2, "Replay stopped: output already exists; choose a new directory\n")
    except OSError:
        parser.exit(2, "Replay stopped: local file error\n")


if __name__ == "__main__":
    raise SystemExit(main())
