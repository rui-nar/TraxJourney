"""A failed rail extract build is run again on fresh runners (#698).

Some runners cannot reach Geofabrik at all, and one missing region is enough
for the publish job to refuse the month's release. The in-job backoff retries
on the same runner, which cannot help; ``rail-extract-retry.yml`` asks GitHub
to re-run the failed jobs, which puts each on a new one.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.test_rail_extract_workflow import BASH

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
STEP = "Re-run the build jobs that failed"


@pytest.fixture(scope="module")
def retry() -> dict:
    return yaml.safe_load(
        (WORKFLOWS / "rail-extract-retry.yml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def job(retry) -> dict:
    return retry["jobs"]["rerun"]


def test_it_follows_the_rail_extract_workflow_by_name(retry):
    """`workflow_run` matches on the workflow's `name:`; a rename on one side
    alone would leave this workflow waiting for runs that never come."""
    extract = yaml.safe_load(
        (WORKFLOWS / "rail-extract.yml").read_text(encoding="utf-8"))
    # PyYAML reads the key `on` as the boolean True.
    trigger = retry[True]["workflow_run"]
    assert trigger["workflows"] == [extract["name"]]
    assert trigger["types"] == ["completed"]


def test_only_a_failed_run_is_looked_at(job):
    """A cancelled run is someone's decision, and a green one needs nothing."""
    assert job["if"] == "github.event.workflow_run.conclusion == 'failure'"


def test_it_can_re_run_jobs_and_nothing_else(retry, job):
    """It never touches the release or the issues: it only asks for the jobs
    that do to be run again."""
    assert retry["permissions"] == {"contents": "read"}
    assert job["permissions"] == {"actions": "write"}
    assert not any("uses" in step for step in job["steps"])


def test_no_expression_is_interpolated_into_a_shell(job):
    for step in job["steps"]:
        assert "${{" not in step.get("run", "")


def test_the_artifacts_of_the_first_attempt_are_what_publish_reads():
    """Re-running the failed jobs only works because publish takes every
    `rail-*` artifact of the run, whichever attempt uploaded it."""
    extract = yaml.safe_load(
        (WORKFLOWS / "rail-extract.yml").read_text(encoding="utf-8"))
    download = [step for step in extract["jobs"]["publish"]["steps"]
                if step.get("uses", "").startswith("actions/download-artifact")]
    assert [step["with"]["pattern"] for step in download] == ["rail-*"]
    assert "run-id" not in download[0]["with"]


def _run(tmp_path, job, attempt: str, failed_jobs: list[str]):
    """Run the step for real against a fake `gh`; return (exit code, output,
    every gh invocation)."""
    step = next(s for s in job["steps"] if s.get("name") == STEP)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "gh.log"
    # `--jq` is real gh's job; the fake prints what the filter would: the
    # names of the failed jobs.
    (fake_bin / "gh").write_text(
        "\n".join([
            "#!/bin/sh",
            f'printf "%s\\n" "$*" >> "{log.as_posix()}"',
            'if [ "$1" = api ]; then',
            '  printf "%s" "$FAKE_FAILED"',
            "fi",
            "exit 0",
            "",
        ]),
        encoding="utf-8", newline="\n",
    )
    (fake_bin / "gh").chmod(0o755)
    result = subprocess.run(
        [BASH, "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
             "GH_REPO": "owner/repo", "RUN_ID": "42", "ATTEMPT": attempt,
             "MAX_ATTEMPTS": job["env"]["MAX_ATTEMPTS"],
             "FAKE_FAILED": "".join(f"{name}\n" for name in failed_jobs)},
        capture_output=True, text=True,
    )
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return result.returncode, result.stdout + result.stderr, calls


@pytest.mark.skipif(BASH is None, reason="needs a working POSIX shell")
@pytest.mark.parametrize("attempt", ["1", "3"], ids=["first run", "last retry"])
def test_a_failed_build_job_is_re_run(job, tmp_path, attempt):
    code, output, calls = _run(
        tmp_path, job, attempt, ["build (europe/italy)", "publish", "notify"])
    assert code == 0, output
    assert f"repos/owner/repo/actions/runs/42/attempts/{attempt}/jobs" in calls
    assert "run rerun 42 --failed" in calls


@pytest.mark.skipif(BASH is None, reason="needs a working POSIX shell")
def test_the_retries_end(job, tmp_path):
    """Each failed attempt fires this workflow again; without a ceiling a
    region Geofabrik no longer serves would be rebuilt for ever."""
    assert job["env"]["MAX_ATTEMPTS"] == "4"
    code, output, calls = _run(tmp_path, job, "4", ["build (europe/italy)"])
    assert code == 0, output
    assert "rerun" not in calls
    assert "::warning::attempt 4 of 4 failed" in output


@pytest.mark.skipif(BASH is None, reason="needs a working POSIX shell")
@pytest.mark.parametrize("failed_jobs", [["publish"], ["plan"], []],
                         ids=["publish alone", "plan", "nothing listed"])
def test_a_failure_outside_the_build_jobs_is_not_re_run(job, tmp_path, failed_jobs):
    """A refused manifest or a failing corpus with every region built says the
    same thing on any runner."""
    code, output, calls = _run(tmp_path, job, "1", failed_jobs)
    assert code == 0, output
    assert "rerun" not in calls
