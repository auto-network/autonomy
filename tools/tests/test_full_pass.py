"""The full pass takes every test file, or says why not."""
import json
import subprocess

import pytest

from tools.tests import full_pass


def test_every_test_file_is_in_it_or_named_with_a_reason():
    files, picked = full_pass.test_files(full_pass.REPO), {s.split("::")[0] for s in full_pass.selectors(full_pass.REPO)}
    assert len(files) > 1400
    runners = {f for f in files if f.startswith(full_pass.RUNNERS)}
    assert runners, "the runner's own tests have moved: full_pass runs them by their folder"
    assert set(files) - picked == set(full_pass.LEFT_OUT) | runners
    assert all(why.strip() for why in full_pass.LEFT_OUT.values())


def test_what_is_left_out_still_exists():
    files = set(full_pass.test_files(full_pass.REPO))
    assert set(full_pass.LEFT_OUT) | set(full_pass.PARTLY) | set(full_pass.MAY_GIVE_NONE) <= files
    for path, tests in full_pass.PARTLY.items():
        text = (full_pass.REPO / path).read_text()
        assert all(f"def {name}(" in text for name in tests), path


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    def add(path, text="def test_it():\n    pass\n"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
        subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    add.path = tmp_path
    return add


def test_a_new_folder_is_in_it_and_a_partly_taken_file_gives_its_other_tests(repo):
    repo("tools/brand_new/tests/test_x.py")
    repo("tools/brand_new/helper.py")
    repo("tools/dashboard/tests/test_server.py")
    page = full_pass.SUMMARY + "test_page.py"
    repo(page, "def test_in_chromium():\n    pass\n\ndef test_renamed_since():\n    pass\n\ndef helper():\n    pass\n")
    assert full_pass.selectors(repo.path) == ["tools/brand_new/tests/test_x.py", f"{page}::test_renamed_since"]


def test_its_tests_reach_nothing_but_themselves(tmp_path):
    try:
        python = full_pass.alone(tmp_path)
    except (OSError, SystemExit) as exc:
        pytest.skip(f"no network of its own here: {exc}")
    said = subprocess.run([str(python), "-c", "import os, socket; print(os.getuid(), [i[1] for i in socket.if_nameindex()])"], capture_output=True, text=True)
    assert said.stdout.strip() == f"{__import__('os').getuid()} ['lo']", said.stderr


def test_the_report_counts_a_skip_as_a_skip(tmp_path):
    def line(test, phase, outcome, text=""):
        return json.dumps({"kind": "report", "nodeid": test, "phase": phase, "outcome": outcome, "longrepr": text})
    (tmp_path / "events-gw0.ndjson").write_text("\n".join([
        line("a::one", "setup", "passed"), line("a::one", "call", "passed"), line("a::one", "teardown", "passed"),
        line("a::two", "setup", "skipped"), line("a::three", "call", "failed", "x\nE   assert 1 == 2\n"),
        line("a::four", "call", "passed"), line("a::four", "teardown", "failed", "E   left something"), "not json"]))
    assert full_pass.outcomes(tmp_path) == {"passed": {"a::one": ""}, "skipped": {"a::two": ""},
                                            "failed": {"a::three": "assert 1 == 2", "a::four": "left something"}}


def test_a_file_that_was_not_loaded_is_told_and_one_without_a_test_too(tmp_path):
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "events-gw0.ndjson").write_text(json.dumps({"kind": "collection", "nodes": ["a/test_a.py::one"]}))
    (tmp_path / "pytest.log").write_text("x\nERROR a/test_b.py - import file mismatch:\nERROR a/test_a.py::one - at teardown\n")
    errors, silent = full_pass.unloaded(tmp_path, ["a/test_a.py::one", "a/test_b.py", "a/test_c.py"])
    assert errors == {"a/test_b.py": "import file mismatch:"}
    assert silent == ["a/test_c.py"]


@pytest.mark.parametrize("silent, exit_code, green", [
    ("tools/test_guard.py", 0, True), ("a/test_c.py", 0, False), ("tools/test_guard.py", 1, False)])
def test_only_a_clean_run_without_an_unexplained_silent_file_is_green(tmp_path, monkeypatch, capsys, silent, exit_code, green):
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "events-gw0.ndjson").write_text("\n".join(map(json.dumps, [
        {"kind": "collection", "nodes": ["a/test_a.py::one"]},
        {"kind": "report", "nodeid": "a/test_a.py::one", "phase": "call", "outcome": "passed"}])))
    (tmp_path / "run.json").write_text(json.dumps({"exit_code": exit_code, "selectors": ["a/test_a.py", silent]}))
    (tmp_path / "pass.json").write_text(json.dumps({"sha": "0" * 40, "base": ""}))
    monkeypatch.setattr(full_pass.subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, f"at-1 · passed\nEvidence: {tmp_path}\n", ""))
    assert full_pass.report(tmp_path) == (0 if green else 1)
    said = capsys.readouterr().out
    assert said.strip().endswith("GREEN") and ("NOT GREEN" not in said) == green
    assert ("NOT KNOWN WHY" in said) == (silent == "a/test_c.py")
