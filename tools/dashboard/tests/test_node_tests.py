"""All node tests of the dashboard run with every pass of the Python tests."""
import os
import shutil
import subprocess

import pytest

from tools.dashboard.tests import node_tests

# A pass of the whole suite must not read green because node was missing: only a run by hand may skip.
pytestmark = pytest.mark.skipif(shutil.which("node") is None and os.environ.get("AGENT_TEST_INTERNAL") != "1", reason="needs node")


def test_every_node_test_passes_and_none_is_left_out():
    got = node_tests.run()
    assert not got["unnamed"], f"these use node's test runner, but nothing runs them: {got['unnamed']}"
    assert got["code"] == 0 and got["failed"] == 0, node_tests.failures(got["output"]) or got["output"][-4000:]
    assert got["files"] >= 150 and got["passed"] == got["tests"] > 1000, {k: v for k, v in got.items() if k != "output"}


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "tools/dashboard/static/new").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    def add(name, body):
        (tmp_path / "tools/dashboard" / name).write_text(body)
        subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    add.path = tmp_path
    return add


def test_a_new_folder_is_found_and_a_failure_is_told(repo):
    repo("static/new/a.test.mjs", "import test from 'node:test'; test('fine', () => {});")
    repo("static/new/test_b.js", "require('node:test')('broken one', () => { throw new Error('as it should') });")
    got = node_tests.run(repo.path)
    assert (got["files"], got["tests"], got["failed"], got["code"]) == (2, 2, 1, 1)
    told = node_tests.failures(got["output"])
    assert "broken one" in told and "as it should" in told and "fine" not in told


def test_one_under_a_name_nothing_runs_is_named(repo):
    repo("static/new/checks.mjs", "import { test } from 'node:test'; test('lost', () => {});")
    repo("static/new/page.js", "console.log('node:test is only mentioned');")
    assert node_tests.run(repo.path)["unnamed"] == ["tools/dashboard/static/new/checks.mjs"]
