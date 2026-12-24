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


def _joined(repo, base: str, **own: str) -> str:
    """Two lines joined on *base*, with what *own* writes into the joining commit itself."""
    _git(repo, "checkout", "-q", "--detach", base)
    side = _commit(repo, "one line", side="side\n")
    _git(repo, "checkout", "-q", "--detach", base)
    _commit(repo, "the other", other="other\n")
    _git(repo, "merge", "-q", "--no-ff", "-m", "They join", side)
    if own:
        for name, text in own.items():
            (repo / name).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--amend", "-m", "They join")
    return _git(repo, "rev-parse", "HEAD")


def test_what_is_written_into_a_joining_commit_changes_its_key(repo):
    """Git's patch id is the same for every such text."""
    base = _commit(repo, "the desk", desk="drill\n")
    clean, one, two = (scan_key(repo, _joined(repo, base, **own)) for own in ({}, {"extra": "one\n"}, {"extra": "two\n"}))
    assert len({clean, one, two}) == 3 and clean.startswith(EMPTY_DIFF)
    assert all(KEY_RE.fullmatch(key) for key in (clean, one, two))
    assert one == scan_key(repo, _joined(repo, base, extra="one\n"))               # the same again has its verdict


def test_a_picture_only_the_joining_commit_holds_is_told_from_another(repo):
    """Of a binary file the diff says only that it differs."""
    base = _commit(repo, "the desk", desk="drill\n")
    assert scan_key(repo, _joined(repo, base, shot="\0one")) != scan_key(repo, _joined(repo, base, shot="\0two"))


@pytest.mark.parametrize("shown", ["off", "first-parent", "combined", "remerge"])
def test_the_machines_way_of_showing_a_joining_commit_does_not_change_its_key(repo, shown):
    joined = _joined(repo, _commit(repo, "the desk", desk="drill\n"), extra="one\n")
    key = scan_key(repo, joined)
    _git(repo, "config", "log.diffMerges", shown)
    assert scan_key(repo, joined) == key


def test_the_machines_diff_settings_do_not_change_the_key(repo):
    change = _commit(repo, "change", b="new\n")
    before = scan_key(repo, change)
    _git(repo, "config", "diff.noprefix", "true")
    _git(repo, "config", "color.ui", "always")
    assert scan_key(repo, change) == before


def test_an_unknown_commit_raises(repo):
    with pytest.raises(subprocess.CalledProcessError):
        scan_key(repo, "0" * 39 + "1")
