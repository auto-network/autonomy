"""tools.disclosure.scan_key names a change, not a commit (auto-o90p7)."""

from __future__ import annotations

import subprocess

import pytest

from tools.disclosure.scan_key import EMPTY_DIFF, scan_key
from tools.graph.schemas.disclosure_verdict import KEY_RE


def _git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _commit(repo, message: str, **files: str) -> str:
    for name, text in files.items():
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "master", str(tmp_path)], check=True)
    _commit(tmp_path, "base", a="".join(f"line {n}\n" for n in range(20)))
    return tmp_path


def _reset(repo, to: str = "HEAD~1") -> None:
    _git(repo, "reset", "-q", "--hard", to)


def test_a_cherry_pick_onto_another_parent_keeps_the_key(repo):
    change = _commit(repo, "change", b="new\n")
    _reset(repo)
    _commit(repo, "someone else's", c="other\n")
    _git(repo, "cherry-pick", change)
    landed = _git(repo, "rev-parse", "HEAD")

    assert landed != change
    assert scan_key(repo, landed) == scan_key(repo, change)
    assert KEY_RE.fullmatch(scan_key(repo, change))


def test_a_changed_neighbouring_line_means_a_new_scan(repo):
    lines = [f"line {n}\n" for n in range(20)]
    change = _commit(repo, "change", a="".join(lines[:10] + ["added\n"] + lines[10:]))
    _reset(repo)
    _commit(repo, "neighbour", a="".join(lines[:8] + ["moved on\n"] + lines[9:]))
    _git(repo, "cherry-pick", change)

    assert scan_key(repo, "HEAD") != scan_key(repo, change)


def test_the_key_changes_with_the_diff_and_with_the_message(repo):
    first = _commit(repo, "change", b="new\n")
    _reset(repo)
    other_line = _commit(repo, "change", b="newer\n")
    _reset(repo)
    other_message = _commit(repo, "change it", b="new\n")

    assert len({scan_key(repo, sha) for sha in (first, other_line, other_message)}) == 3


def test_an_empty_commit_is_named_by_its_message(repo):
    one, two = _commit(repo, "one"), _commit(repo, "two")
    assert scan_key(repo, one).startswith(f"{EMPTY_DIFF}.")
    assert KEY_RE.fullmatch(scan_key(repo, one))
    assert scan_key(repo, one) != scan_key(repo, two)


def test_the_machines_diff_settings_do_not_change_the_key(repo):
    change = _commit(repo, "change", b="new\n")
    before = scan_key(repo, change)
    _git(repo, "config", "diff.noprefix", "true")
    _git(repo, "config", "color.ui", "always")
    assert scan_key(repo, change) == before


def test_an_unknown_commit_raises(repo):
    with pytest.raises(subprocess.CalledProcessError):
        scan_key(repo, "0" * 39 + "1")
