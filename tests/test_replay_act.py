"""One-Act CLI rehearsal with invented pages. No database or live service is needed."""

import hashlib
import json
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from resources.parse_provisions import parse_provisions
from tests.test_first_50_offline import section

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "replay"
FIXTURE = ROOT / "tests" / "fixtures" / "act_EA1893_rendered.html"
SECRET = "synthetic-secret-34bc"


def partial_evidence_act(directory):
    # 177 numbered + 14 lettered sections, with two schedules in the independent TOC.
    numbers = [str(i) for i in range(1, 178)] + [f"{i}A" for i in range(1, 15)]
    numbers.sort(key=lambda n: (int(n.rstrip("A")), n.endswith("A")))
    toc = "".join(f'<a class="nav-link" data-part="" href="#pr{n}-">Sample</a>' for n in numbers)
    toc += "".join(f'<a class="nav-link" href="#Sc{i}-">Sample</a>' for i in (1, 2))
    for role in ("detail", "candidate"):
        soup = BeautifulSoup((EXAMPLE / f"{role}.html").read_text(), "lxml")
        soup.select_one("#toc").clear()
        soup.select_one("#toc").append(BeautifulSoup(toc, "html.parser"))
        if role == "candidate":
            body = soup.select_one("#legis")
            body.clear()
            body.append(BeautifulSoup("".join(section(n) for n in numbers[:62]), "html.parser"))
            soup.select_one("#docTimeline li")["data-id"] = "other-version"
        (directory / f"{role}.html").write_text(str(soup))


@pytest.fixture
def offline_guard(tmp_path, monkeypatch):
    guard = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "def forbid(event, args):\n"
        "    if event in ('socket.connect', 'socket.getaddrinfo', 'sqlite3.connect', 'subprocess.Popen'):\n"
        "        Path(__file__).with_name('attempt').touch()\n"
        "        raise RuntimeError('offline replay attempted external I/O')\n"
        "sys.addaudithook(forbid)\n"
        "Path(__file__).with_name('active').touch()\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(guard))
    yield
    assert (guard / "active").exists()
    assert not (guard / "attempt").exists()


def invoke(directory, output, *, verbose=True):
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/replay_act.py"),
            "--act",
            "EA1893",
            "--detail",
            str(directory / "detail.html"),
            "--candidate",
            str(directory / "candidate.html"),
            "--output",
            str(output),
            *(["--verbose"] if verbose else []),
        ],
        text=True,
        capture_output=True,
    )


def read(path):
    return json.loads(path.read_bytes())


def test_extractor_keeps_a_lone_section_heading_out_of_the_body():
    html = '<div class="prov1"><table><tr><td class="prov1Hdr" id="pr3-">Heading only</td></tr></table></div>'
    (fragment,) = parse_provisions(html, "EA1893")
    assert fragment["heading"] == "Heading only" and fragment["content_text"] == ""


def test_complete_cli_separates_bytes_coverage_and_review(tmp_path, offline_guard):
    out = tmp_path / "run"
    for file in EXAMPLE.glob("*.html"):
        raw = file.read_bytes().replace(b"Invented first sentence.", SECRET.encode())
        (tmp_path / file.name).write_bytes(raw + f"<!-- Cookie: session={SECRET} -->".encode())
    result = invoke(tmp_path, out)
    assert result.returncode == 0, result.stderr
    proof = read(out / "raw/provenance.json")
    assert proof["mode"] == "local-fixture-replay" and proof["original_live_capture"] is False
    for role, item in proof["inputs"].items():
        raw = (tmp_path / f"{role}.html").read_bytes()
        assert (out / "raw" / item["file"]).read_bytes() == raw
        assert item["sha256"] == hashlib.sha256(raw).hexdigest() and item["bytes"] == len(raw)
        assert "http_status" not in item and "retrieved_at" not in item
    details = read(out / "coverage.json")["units"]
    for kind, expected in (("section", ["pr3-"]), ("schedule", ["Sc1-"])):
        assert (
            details[kind]["expected"]
            == details[kind]["observed"]
            == details[kind]["parsed"]
            == expected
        )
    fragments = read(out / "review/fragments.json")["fragments"]
    assert (
        SECRET in fragments[0]["content_text"]
        and "Invented second sentence." in fragments[0]["content_text"]
    )
    assert "Sample section" not in fragments[0]["content_text"]
    assert "Invented schedule entry." in fragments[1]["content_text"]
    assert read(out / "review/validation.json")["status"] == "fixture-complete"
    trace = (out / "trace.jsonl").read_text()
    assert SECRET not in trace + result.stdout + result.stderr
    assert "Invented second sentence." not in trace and "http_status" not in trace
    entries = [json.loads(line) for line in trace.splitlines()]
    assert {r["run_id"] for r in entries} == {proof["run_id"]}
    assert all(r["mode"] == proof["mode"] and r["act"] == "EA1893" for r in entries)
    assert all(datetime.fromisoformat(r["utc"]).utcoffset().total_seconds() == 0 for r in entries)
    assert [r["elapsed_ms"] for r in entries] == sorted(r["elapsed_ms"] for r in entries)
    assert [r["stage"] for r in entries] == [
        "replay",
        "save-input",
        "save-input",
        "extract",
        "extract",
        "coverage",
        "review",
    ]
    for p in [out, *out.rglob("*")]:
        assert stat.S_IMODE(p.stat().st_mode) == (0o700 if p.is_dir() else 0o600)
    assert invoke(tmp_path, out).returncode == 2
    assert trace == (out / "trace.jsonl").read_text()


def test_partial_cli_keeps_raw_and_all_gaps(tmp_path, offline_guard):
    partial_evidence_act(tmp_path)
    out = tmp_path / "partial"
    result = invoke(tmp_path, out)
    assert result.returncode == 1
    coverage = read(out / "coverage.json")["units"]
    sections, schedules = coverage["section"], coverage["schedule"]
    assert len(sections["expected"]) == 191 and len(sections["parsed"]) == 62
    assert "pr177-" in sections["missing"] and len(sections["missing"]) == 129
    assert schedules["missing"] == ["Sc1-", "Sc2-"] and schedules["parsed"] == []
    result = read(out / "review/validation.json")
    assert result["status"] == "requires-review"
    assert set(result["reasons"]) == {"body-toc-mismatch", "reference-candidate-version-mismatch"}
    assert (out / "raw/candidate.html").read_bytes() == (tmp_path / "candidate.html").read_bytes()
    coverage_event, last = [
        json.loads(line) for line in (out / "trace.jsonl").read_text().splitlines()
    ][-2:]
    assert coverage_event["counts"]["section"]["missing"] == 129
    assert last["outcome"] == "requires-review" and last["reasons"] == result["reasons"]


@pytest.mark.parametrize(
    "change,reason",
    [
        ("heading-only", "section-body-missing"),
        ("empty-schedule", "schedule-body-missing"),
        ("unknown-version", "candidate:missing-selected-timeline-version"),
        ("secret-query", "candidate:unexpected-current-detail-query"),
        ("malformed-link", "candidate:invalid-selected-version-link"),
        ("explicit-omission", None),
    ],
)
def test_controls(tmp_path, change, reason, offline_guard):
    for file in EXAMPLE.glob("*.html"):
        data = file.read_text()
        if change == "explicit-omission":
            data = data.replace(
                "</nav>", '<a class="nav-link" data-part="" href="#pr10-">10</a></nav>'
            )
            if file.stem == "candidate":
                data = data[: data.rindex("</div>")] + section(10) + "</div>"
        elif file.stem == "candidate":
            if change == "heading-only":
                data = data.replace("Invented first sentence.", "").replace(
                    "(2) Invented second sentence.", "(2)"
                )
            elif change == "empty-schedule":
                data = data.replace(
                    'class="sPara">Invented schedule entry.',
                    'class="sRef">Caption only</td><td class="sPara">(a)',
                )
            elif change == "secret-query":
                data = data.replace("ValidDate=20260101", f"ValidDate=20260101&amp;token={SECRET}")
            elif change == "malformed-link":
                data = data.replace("/Act/EA1893?ValidDate=20260101", f"https://[{SECRET}")
            else:
                data = data.replace('class="selected"', 'class="unknown"')
        (tmp_path / file.name).write_text(data)
    out = tmp_path / "control"
    result = invoke(tmp_path, out, verbose=change != "explicit-omission")
    assert result.returncode == int(bool(reason)), result.stdout + result.stderr
    if reason:
        assert reason in read(out / "review/validation.json")["reasons"]
        assert SECRET not in (out / "trace.jsonl").read_text() + result.stdout + result.stderr
        if change == "heading-only":
            sections = read(out / "coverage.json")["units"]["section"]
            assert sections["heading_only"] == ["pr3-"] and sections["parsed"] == []
    else:
        assert read(out / "coverage.json")["units"]["section"]["explicit_omissions"] == ["pr10-"]
        assert not (out / "trace.jsonl").exists()


def test_missing_local_input_records_safe_stop(tmp_path, offline_guard):
    out = tmp_path / "failed"
    source = tmp_path / SECRET
    source.mkdir()
    (source / "detail.html").write_bytes((EXAMPLE / "detail.html").read_bytes())
    result = invoke(source, out)
    assert result.returncode == 2
    trace = (out / "trace.jsonl").read_text()
    assert SECRET not in trace + result.stdout + result.stderr
    assert json.loads(trace.splitlines()[-1])["reason"] == "input-must-be-a-local-file"
    assert list(read(out / "raw/provenance.json")["inputs"]) == ["detail"]
    assert not (out / "review/validation.json").exists()


@pytest.mark.skipif(not FIXTURE.exists(), reason="private rendered fixture not supplied")
def test_rendered_evidence_act_section_three_has_body():
    soup = BeautifulSoup(FIXTURE.read_bytes(), "lxml")
    unit = soup.select_one("td#pr3-").find_parent("div", class_="prov1")
    definitions = unit.select("td.def")
    fragments = parse_provisions(str(unit), "EA1893")
    for end in (definitions[0], definitions[-1]):
        words = end.get_text(" ", strip=True).split()[:3]
        assert any(all(word in row["content_text"] for word in words) for row in fragments)
