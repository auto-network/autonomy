"""The plan selects a changed file by path only when pytest collects it.

A helper module under a ``tests`` directory (``org_vault_harness.py``) was
recommended as "the test file itself changed". Run by path, pytest imported it
as a test module under its rootdir-based name beside the name its importers
use, so it executed twice and its schema collided with itself: an
order-dependent failure in whichever importer ran after it in that worker.

Kept outside ``tools/agent_test/tests`` on purpose, like
``test_agent_test_hang_watchdog.py``: pytest names a module there
``agent_test.tests.*``, and in a launched session the agent-test plugin has
already imported top-level ``agent_test`` from the capability mount
(``/opt/agent_test``, the host master's copy), so a module there resolves to
the mount, and a test new on a branch is not collected at all. Here it imports
the repository's ``tools.agent_test.planning``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools.agent_test.planning import build_plan


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    tests = repo / "pkg" / "tests"
    tests.mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("")
    (tests / "__init__.py").write_text("")
    (tests / "harness.py").write_text("VALUE = 1\n")
    (tests / "conftest.py").write_text("")
    (tests / "test_uses_harness.py").write_text(
        "from pkg.tests.harness import VALUE\n\ndef test_it():\n    assert VALUE\n")
    (tests / "test_other.py").write_text("def test_other():\n    pass\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    return repo


def _selectors(repo: Path, tmp_path: Path) -> dict:
    plan = build_plan(repo, tmp_path / "state")
    return {r["selector"]: r for r in plan["recommendations"]}


def test_a_changed_helper_is_planned_through_its_importers_not_by_path(tmp_path):
    repo = _repo(tmp_path)
    (repo / "pkg" / "tests" / "harness.py").write_text("VALUE = 2\n")
    selectors = _selectors(repo, tmp_path)
    assert "pkg/tests/harness.py" not in selectors
    assert "pkg/tests/test_uses_harness.py" in selectors
    assert "pkg/tests/test_other.py" not in selectors


def test_a_changed_test_file_is_selected_itself(tmp_path):
    repo = _repo(tmp_path)
    (repo / "pkg" / "tests" / "test_other.py").write_text("def test_other():\n    assert 1\n")
    selectors = _selectors(repo, tmp_path)
    assert selectors["pkg/tests/test_other.py"]["reasons"] == ["the test file itself changed"]


def test_a_changed_conftest_selects_the_directory_that_loads_it(tmp_path):
    repo = _repo(tmp_path)
    (repo / "pkg" / "tests" / "conftest.py").write_text("X = 1\n")
    selectors = _selectors(repo, tmp_path)
    assert "pkg/tests/conftest.py" not in selectors
    assert "pkg/tests" in selectors
