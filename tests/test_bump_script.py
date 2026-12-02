"""Release-script invariants.

The bump script derives the release-notes range from `git describe`. Unmatched,
that returns the nearest tag of *any* kind — so the non-release `validation` tag
(issue #191) became the range base and silently truncated a release's notes to
the commits since the last validation build. Nothing fails; the notes are just
quietly incomplete, which is only noticeable by reading them.

The assertion is on the script text, because that is where the mistake lives.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "bump_version_and_release.ps1"


def test_previous_tag_lookup_matches_only_release_tags():
    """`git describe` must ignore non-release tags such as `validation`."""
    code = [
        line for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    describes = [
        match.group(0)
        for line in code
        for match in [re.search(r"git describe[^\r\n)]*", line)]
        if match
    ]

    assert describes, "expected the script to derive the previous tag from git describe"
    for call in describes:
        assert "--match" in call, f"git describe without --match picks up any tag: {call}"
        assert re.search(r'--match\s+"v\[0-9\]\*"', call), (
            f"--match must be restricted to vN* release tags: {call}"
        )


# ---------------------------------------------------------------------------
# Releases are cut from an up-to-date main only
# ---------------------------------------------------------------------------
# The script commits, tags and pushes whatever is checked out. v0.54.0 was cut
# from a feature branch left checked out in the shared checkout, and its tag,
# release and Docker images had to be deleted and redone. These tests run the
# real script against a throwaway repo and its bare origin.
PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="PowerShell 7 (pwsh) not installed")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def _clone_identity(repo: Path) -> None:
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "tag.gpgsign", "false")


@pytest.fixture()
def release_repo(tmp_path: Path) -> Path:
    """A checkout of main, in step with its bare origin, holding the script."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _clone_identity(work)
    shutil.copy(SCRIPT, work / SCRIPT.name)
    (work / "flutter_client").mkdir()
    (work / "flutter_client" / "pubspec.yaml").write_text("version: 0.1.0+1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "initial")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "-u", "origin", "main")
    return work


def _release(work: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-File", str(work / SCRIPT.name)],
        cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120,
    )


def _assert_nothing_released(work: Path, head_before: str) -> None:
    assert _git(work, "rev-parse", "HEAD") == head_before
    assert _git(work, "tag", "--list") == ""
    assert "version: 0.1.0+1" in (work / "flutter_client" / "pubspec.yaml").read_text(encoding="utf-8")


@needs_pwsh
def test_a_feature_branch_is_refused(release_repo):
    _git(release_repo, "switch", "-q", "-c", "feat/something")
    head = _git(release_repo, "rev-parse", "HEAD")

    result = _release(release_repo)

    assert result.returncode != 0
    assert "Releases are cut from main, but branch 'feat/something'" in result.stdout
    _assert_nothing_released(release_repo, head)


@needs_pwsh
def test_a_main_behind_origin_is_refused(release_repo, tmp_path):
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    _clone_identity(other)
    (other / "later.txt").write_text("merged elsewhere\n", encoding="utf-8")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "merged elsewhere")
    _git(other, "push", "-q", "origin", "main")
    head = _git(release_repo, "rev-parse", "HEAD")

    result = _release(release_repo)

    assert result.returncode != 0
    assert "is not origin/main" in result.stdout
    _assert_nothing_released(release_repo, head)


@needs_pwsh
def test_an_up_to_date_main_gets_past_the_check(release_repo):
    """The guard lets a proper release through. The throwaway repo has no
    release_notes.py, so the run stops right after, before anything is written."""
    head = _git(release_repo, "rev-parse", "HEAD")

    result = _release(release_repo)

    assert "Writing release notes" in result.stdout, result.stdout + result.stderr
    assert "Releases are cut from main" not in result.stdout
    assert "is not origin/main" not in result.stdout
    _assert_nothing_released(release_repo, head)
