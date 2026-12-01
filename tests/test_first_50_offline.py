"""Invented HTML and explicit provenance: these tests need no downloaded fixtures."""

import hashlib
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "first_50_offline.py"
IDS = json.loads(CLI.with_name("first_50_manifest.json").read_text())["acts"]
FIRST_50 = (
    "WC1961 PC1871 CPC2010 EA1893 IRDA2018 IAA1994 CoA1967 RTA1961 MDA1973 SCJA1969 "
    "EmA1968 LPA1966 LA1959 CDTOSCCBA1992 GIA1934 SCTA1984 AJPA2016 CYPA1993 CLA1909 "
    "PHA2014 IA1965 FJA2014 SFA2001 ECA2016 EA1968 MCA2008 PCA1960 SGA1979 CMA1993 "
    "MA2008 PSA2019 SIA1979 TA1967 WSHA2006 MA1967 MVTPRCA1960 SCA1970 AA2001 BSMA2004 "
    "BCISPA2004 CDRA2015 CPFTA2003 CRTPA2001 CLPA1886 DA1957 EFMA1990 LTA1993 PA1933 "
    "TMA1998 AMLA1966"
).split()
SCHEDULE_TAG = (
    '<div class="schedule"><table><tr><td class="sHdr" id="Sc1-">First Schedule</td>'
    '</tr></table><table><tr><td class="sPara">Invented schedule payload.</td></tr></table></div>'
)


def section(n):
    if n == 10:
        return (
            '<div class="prov1Rep" id="pr10-"><table><tr><td class="prov1RepText">'
            "10. [Repealed by fictional Act]</td></tr></table></div>"
        )
    return (
        f'<div class="prov1"><table><tr><td class="prov1Hdr" id="pr{n}-">Invented heading'
        f'</td></tr></table><table><tr><td class="prov1Txt">{n}. Invented provision payload.'
        "</td></tr></table></div>"
    )


def html(
    act, whole, n=2, with_schedule=False, date="20260407", row="sample-version", as_at="8 Jun 2026"
):
    data = json.dumps(
        {
            "currUrlPath": f"/Act/{act}",
            "currViewFilter": {
                "DocType": "Act",
                "DocNo": act,
                "DocStatus": "Current",
                "WholeDoc": "1" if whole else None,
            },
        }
    )
    toc = "".join(
        f'<a class="nav-link" data-part="" href="#pr{i}-">Section {i}</a>' for i in range(1, n + 1)
    )
    sch = '<a class="nav-link" href="#Sc1-">First Schedule</a>' if with_schedule else ""
    if whole:
        pieces = "".join(section(i) for i in range(1, n + 1)) + (
            SCHEDULE_TAG if with_schedule else ""
        )
    else:
        pieces = '<div class="dms" data-field="seriesId" data-term="invented-series"></div>'
    return (
        f"<div class=\"global-vars\" data-json='{data}'></div>"
        f'<div class="status-value">Current version as at {as_at}</div>'
        f'<nav id="toc">{toc}{sch}</nav><div id="docTimeline"><ul><li data-id="{row}" class="selected">'
        f'<a href="/Act/{act}?ValidDate={date}">Version date</a></li></ul></div>'
        f'<div id="legis">{pieces}</div>'
    )


def stage(inputs, act, *, reference=None, candidate=None, edit=None):
    room = inputs / act
    room.mkdir(exist_ok=True)
    data = {}
    for role, file, body, url in (
        (
            "detail",
            "detail.html",
            reference or html(act, False),
            f"https://sso.agc.gov.sg/Act/{act}",
        ),
        (
            "whole_document",
            "whole-document.html",
            candidate or html(act, True),
            f"https://sso.agc.gov.sg/Act/{act}?WholeDoc=1",
        ),
    ):
        raw = body.encode()
        (room / file).write_bytes(raw)
        data[role] = {
            "source_url": url,
            "retrieved_at": "2026-06-10T20:13:00Z",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "http_status": 200,
        }
    if edit:
        edit(data)
    (room / "capture.json").write_text(json.dumps(data))


@pytest.fixture
def offline(tmp_path):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    state = tmp_path / "private-state"
    guard = tmp_path / "guard"
    guard.mkdir()
    marker = guard / "attempt"
    (guard / "sitecustomize.py").write_text(
        "import os, socket, subprocess\n"
        "from pathlib import Path\n"
        "def forbidden(*args, **keywords):\n"
        "    Path(os.environ['OFFLINE_MARKER']).write_text('attempt')\n"
        "    raise AssertionError('unexpected network or child process')\n"
        "socket.socket = socket.create_connection = socket.getaddrinfo = forbidden\n"
        "subprocess.Popen = forbidden\n"
        "os.environ['OFFLINE_GUARD_ACTIVE'] = 'yes'\n"
    )
    env = dict(os.environ, PYTHONPATH=str(guard), OFFLINE_MARKER=str(marker))
    argv = ["--input-dir", str(incoming), "--state-dir", str(state)]
    # Verify that sitecustomize loaded in the same interpreter/environment.
    subprocess.run(
        [sys.executable, "-c", "import os; assert os.environ['OFFLINE_GUARD_ACTIVE']=='yes'"],
        env=env,
        check=True,
    )

    def call(exit_code=1):
        result = subprocess.run(
            [sys.executable, str(CLI), *argv],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
        )
        assert not marker.exists()
        assert result.returncode == exit_code, result.stdout + result.stderr
        return result

    return incoming, state, call


def report(state):
    return json.loads((state / "report.json").read_text())


def test_rank_short_and_long_without_private_fixtures(offline):
    inputs, state, call = offline
    stage(inputs, "WC1961")
    stage(
        inputs,
        "EA1893",
        reference=html("EA1893", False, 177, True),
        candidate=html("EA1893", True, 177, True),
    )
    # Extra input directory is ignored, not read, even if invalid.
    (inputs / "AA1928").mkdir()
    (inputs / "AA1928" / "capture.json").symlink_to("/does-not-exist")
    result = call()
    assert "2 validated, 48 pending, 0 rejected" in result.stdout
    data = report(state)
    assert data["checked_prefix"] == 50 and data["scan_complete"] is True
    assert data["all_50_validated"] is False
    rows = data["acts"]
    assert [r["act"] for r in rows] == FIRST_50 == IDS
    assert [r["rank"] for r in rows] == list(range(1, 51))
    assert rows[0]["version"] == {
        "selected_timeline_id": "sample-version",
        "effective_date": "2026-04-07",
        "current_as_at": "2026-06-08",
    }
    assert rows[0]["captures"]["detail"]["retrieved_at"] == "2026-06-10T20:13:00Z"
    assert len(rows[3]["units"]) == 178
    assert rows[3]["units"][9]["evidence"] == "explicit-omission"
    assert rows[3]["units"][-2]["anchor"] == "pr177-"
    assert rows[3]["units"][-1] == {"anchor": "Sc1-", "kind": "schedule", "evidence": "text"}
    assert (state.stat().st_mode & 0o777) == 0o700
    assert ((state / "report.json").stat().st_mode & 0o777) == 0o600
    assert "Invented provision payload" not in (state / "report.json").read_text()
    assert "Invented provision payload" not in result.stdout


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda t: t.replace(section(12), ""), "body-toc-mismatch:missing=1:pr12-"),
        (lambda t: t.replace(SCHEDULE_TAG, ""), "body-toc-mismatch:missing=1:Sc1-"),
        (lambda t: t.replace("Invented schedule payload.", ""), "schedule-body-missing:Sc1-"),
        (lambda t: t.replace(section(12), section(11)), "duplicate-body-unit"),
        (lambda t: t.replace("pr12-", "pr99-", 1), "reference-candidate-toc-mismatch"),
        (
            lambda t: t.replace("Current version as at", "Historical version as at"),
            "not-current-banner",
        ),
        (lambda t: t.replace("20260407", "20260408"), "reference-candidate-version-mismatch"),
        (
            lambda t: t.replace("sample-version", "different-id"),
            "reference-candidate-version-mismatch",
        ),
        (lambda t: t.replace("8 Jun 2026", "9 Jun 2026"), "reference-candidate-version-mismatch"),
        (lambda t: t.replace("WC1961", "PC1871"), "wrong-act-in-page"),
        (
            lambda t: t.replace('"WholeDoc": "1"', '"WholeDoc": null'),
            "whole-document-mode-not-confirmed",
        ),
        (
            lambda t: t.replace(
                'id="legis">', 'id="legis"><div class="dms" data-field="seriesId"></div>'
            ),
            "unresolved-legislation-placeholder",
        ),
        (
            lambda t: t.replace("12. Invented provision payload.", "12."),
            "section-body-missing:pr12-",
        ),
    ],
)
def test_fail_closed_candidate(offline, mutate, reason):
    inputs, state, call = offline
    stage(
        inputs,
        "WC1961",
        reference=html("WC1961", False, 12, True),
        candidate=mutate(html("WC1961", True, 12, True)),
    )
    assert reason in call().stdout
    row = report(state)["acts"][0]
    assert row["status"] == "rejected" and "units" not in row


def test_resume_retries_pending_invalidates_changed_digest_and_can_finish(offline):
    inputs, state, call = offline
    stage(inputs, "WC1961")
    call()
    receipt = report(state)["acts"][0]
    stage(inputs, "PC1871")
    call()
    assert report(state)["acts"][0] == receipt
    candidate = inputs / "WC1961" / "whole-document.html"
    candidate.write_bytes(candidate.read_bytes() + b"\n")
    assert "capture-hash-mismatch" in call().stdout
    assert report(state)["acts"][0]["status"] == "rejected"
    candidate.unlink()
    assert "1 validated, 49 pending, 0 rejected" in call().stdout
    assert report(state)["acts"][0]["status"] == "pending"
    for act in IDS:
        stage(inputs, act)
    assert "50 validated, 0 pending, 0 rejected" in call(0).stdout
    assert report(state)["all_50_validated"] is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example/Act/WC1961?WholeDoc=1",
        "https://sso.agc.gov.sg/Act/WC1961/Historical/20260407?WholeDoc=1",
        "https://sso.agc.gov.sg/Act/WC1961?ViewType=Print",
        "https://sso.agc.gov.sg/Act/WC1961?WholeDoc=1&ValidDate=20260408",
    ],
)
def test_capture_url_is_evidence_not_a_fetch_target(offline, bad_url):
    inputs, state, call = offline
    stage(inputs, "WC1961", edit=lambda m: m["whole_document"].update(source_url=bad_url))
    call()
    assert report(state)["acts"][0]["status"] == "rejected"


def test_does_not_accept_public_state_directory(offline):
    _, state, call = offline
    state.mkdir(mode=0o755)
    assert "owner-only" in call(2).stderr
    assert not (state / "report.json").exists()


def test_empty_input_scans_but_does_not_validate_seed(offline):
    _, state, call = offline
    assert "0 validated, 50 pending, 0 rejected" in call().stdout
    assert report(state)["scan_complete"] is True
    assert report(state)["all_50_validated"] is False


@pytest.mark.parametrize(
    ("stem", "units", "tail"),
    [
        ("act_IA1965_rendered", 69, ["pr55-"]),
        ("act_EA1893_rendered", 193, ["pr177-", "Sc1-", "Sc2-"]),
    ],
)
def test_optional_real_saved_rendered_body_structure(stem, units, tail):
    from bs4 import BeautifulSoup

    from scripts.first_50_offline import Rejected, expected_units, identity, inspect_body

    fixture = ROOT / "tests" / "fixtures" / f"{stem}.html"
    if not fixture.is_file():
        pytest.skip("private saved rendered fixture not supplied")
    soup = BeautifulSoup(fixture.read_bytes(), "lxml")
    act = stem.split("_")[1]
    observed = date(2026, 6, 11)
    assert identity(soup, act, "detail", None, observed)["current_as_at"] == "2026-06-11"
    with pytest.raises(Rejected, match="whole-document-mode-not-confirmed"):
        identity(soup, act, "whole_document", None, observed)
    results = inspect_body(soup, expected_units(soup))
    assert len(results) == units
    assert [r["anchor"] for r in results[-len(tail) :]] == tail
    if act == "EA1893":
        assert sum(r["evidence"] == "explicit-omission" for r in results) == 10
        assert all(r["evidence"] == "text" for r in results[-3:])
