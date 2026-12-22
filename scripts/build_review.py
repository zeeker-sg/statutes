"""Run actual Zeeker CLI against a private staged snapshot, never the serving project."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVIEW_DB = "statutes-review.db"


def build(stage: Path, output: Path, previous: Path | None = None, zeeker: Path | None = None):
    stage = stage.resolve(strict=True)
    output = output.absolute()
    if (
        output.exists()
        or output.resolve() != output
        or not output.parent.is_dir()
        or any((p / ".git").exists() for p in (output, *output.parents))
    ):
        raise ValueError("new private review directory outside Git required")
    output.mkdir(mode=0o700)
    shutil.copytree(
        ROOT / "resources",
        output / "resources",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    text = (ROOT / "zeeker.toml").read_text()
    text = (
        text.replace('name = "statutes"', 'name = "statutes-review"', 1)
        .replace('database = "statutes.db"', 'database = "statutes-review.db"', 1)
        .replace(
            'title = "Singapore Statutes"', 'title = "PRIVATE REVIEW ONLY: Singapore Statutes"', 1
        )
    )
    text = re.sub(
        r'^description = ".*"$',
        'description = "PRIVATE candidate projection for review. Text, coverage and currency are unverified; never deploy."',
        text,
        count=1,
        flags=re.M,
    )
    (output / "zeeker.toml").write_text(text)
    shutil.copyfile(ROOT / "pyproject.toml", output / "pyproject.toml")
    if previous is not None:
        previous = previous.resolve(strict=True)
        if previous.name != REVIEW_DB:
            raise ValueError("previous DB must be a private statutes-review.db")
        with closing(sqlite3.connect(previous.as_uri() + "?mode=ro", uri=True)) as source:
            if source.execute("SELECT count(*) FROM acts WHERE status!='review'").fetchone()[0]:
                raise ValueError("previous DB contains non-review Acts")
            source.execute("SELECT count(*) FROM review_acts").fetchone()
            with closing(sqlite3.connect(output / REVIEW_DB)) as dest:
                source.backup(dest)
    cli = zeeker or Path(sys.executable).with_name("zeeker")
    # No .env file, S3 credentials, proxy configuration, sync, deploy or post-hook.
    env = {
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "STATUTES_REVIEW_STAGE": str(stage),
    }
    proc = subprocess.run(
        [str(cli), "build", "--setup-fts", "--json"],
        cwd=output,
        env=env,
        capture_output=True,
        text=True,
    )
    (output / "build-report.json").write_text(proc.stdout)
    print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="")
    if (output / REVIEW_DB).exists():
        (output / REVIEW_DB).chmod(0o600)
    return proc.returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--previous-review", type=Path)
    p.add_argument("--zeeker", type=Path)
    a = p.parse_args()
    return build(a.stage, a.output, a.previous_review, a.zeeker)


if __name__ == "__main__":
    raise SystemExit(main())
