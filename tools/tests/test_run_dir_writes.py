"""What the dashboard writes in a session's run directory stays there: the
session writes in it as well, links included."""
import os
import stat

import pytest

from tools.data_paths import open_session_file, write_in_run_dir


@pytest.fixture
def run(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "kept").write_text("kept")
    (tmp_path / "agent-runs" / "auto-1").mkdir(parents=True)
    return tmp_path / "agent-runs" / "auto-1"


def _untouched(run):
    elsewhere = run.parents[1] / "elsewhere"
    return [(p.name, p.read_text()) for p in elsewhere.iterdir()] == [("kept", "kept")]


def test_it_writes_and_replaces(run):
    assert write_in_run_dir(run, "a/b/c.txt", "one") == run / "a/b/c.txt"
    write_in_run_dir(run, "a/b/c.txt", b"two", mode=0o755)
    assert (run / "a/b/c.txt").read_bytes() == b"two" and stat.S_IMODE((run / "a/b/c.txt").stat().st_mode) == 0o755
    with pytest.raises(FileExistsError):
        write_in_run_dir(run, "a/b/c.txt", "three", new=True)


def test_a_folder_that_is_a_link_is_refused(run):
    (run / "a").symlink_to(run.parents[1] / "elsewhere")
    (run / "b").mkdir()
    (run / "b" / "c").symlink_to("../../../elsewhere")
    for rel in ("a/kept", "a/new", "b/c/kept", "b/c/d/new"):
        with pytest.raises(OSError):
            write_in_run_dir(run, rel, "x")
    assert _untouched(run)


@pytest.mark.parametrize("target", ["../../elsewhere/kept", "../../elsewhere/new", "nowhere"])
def test_a_file_that_is_a_link_is_replaced_and_not_followed(run, target):
    (run / "f").symlink_to(target)
    with pytest.raises(FileExistsError):
        write_in_run_dir(run, "f", "x", new=True)
    write_in_run_dir(run, "f", "x")
    assert not (run / "f").is_symlink() and (run / "f").read_text() == "x" and _untouched(run)


def test_a_pipe_doesnt_hold_it_up(run):
    os.mkfifo(run / "f")
    write_in_run_dir(run, "f", "x")
    assert (run / "f").read_text() == "x"


@pytest.mark.parametrize("rel", ["../x", "a/../../x", "/x"])
def test_a_place_is_inside(run, rel):
    with pytest.raises(ValueError):
        write_in_run_dir(run, rel, "x")


def test_the_data_folder_may_be_behind_a_link_of_ours(run, tmp_path):
    (tmp_path / "data").symlink_to(tmp_path / "agent-runs")
    write_in_run_dir(tmp_path / "data" / "auto-1", "a/f", "x")
    assert (run / "a/f").read_text() == "x"


# ── reading ──────────────────────────────────────────────────────────


def test_a_file_of_the_run_directory_is_read(run, tmp_path):
    (run / "a").mkdir()
    (run / "a" / "f").write_text("one\ntwo\n")
    (run / "inside").symlink_to("a/f")
    (tmp_path / "data").symlink_to(tmp_path)
    for path in (run / "a/f", str(run / "a/f"), run / "inside", tmp_path / "data/agent-runs/auto-1/a/f"):
        with open_session_file(path) as f:
            assert f.readline() == "one\n"
    with open_session_file(run / "a/f", "rb") as f:
        f.seek(4)
        assert f.read() == b"two\n"


def test_what_a_link_leads_to_elsewhere_is_not(run, tmp_path):
    (tmp_path / "agent-runs" / "auto-1-2").mkdir()
    (tmp_path / "agent-runs" / "auto-1-2" / "f").write_text("another run's")
    (run / "file").symlink_to(tmp_path / "elsewhere" / "kept")
    (run / "folder").symlink_to("../../elsewhere")
    (run / "other").symlink_to("../auto-1-2/f")
    (run / "twice").symlink_to("file")
    os.mkfifo(run / "pipe")
    (run / "dir").mkdir()
    for name in ("file", "folder/kept", "other", "twice", "pipe", "dir", "../auto-1-2/../../elsewhere/kept", "not-there"):
        with pytest.raises(OSError):
            open_session_file(run / name)


def test_other_files_open_as_usual(run, tmp_path):
    (tmp_path / "link").symlink_to(tmp_path / "elsewhere" / "kept")
    with open_session_file(tmp_path / "link") as f:
        assert f.read() == "kept"
