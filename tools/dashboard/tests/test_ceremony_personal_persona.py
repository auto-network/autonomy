"""Cross-language acceptance for persona_personal (auto-r2lpw.16).

Python (tools/network/idkit/persona.py) generates the vectors; the committed
personal-persona-vector.json must be exactly what it generates today, and
Node (ceremony/ledger-event.js) must reproduce every byte of it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CEREMONY_TESTS = (
    REPO_ROOT / "tools" / "dashboard" / "static" / "js"
    / "ceremony" / "tests"
)
VECTOR_GENERATOR = CEREMONY_TESTS / "generate_personal_persona_vectors.py"
VECTOR_FILE = CEREMONY_TESTS / "personal-persona-vector.json"
NODE_TEST = CEREMONY_TESTS / "personal-persona.test.mjs"


def test_the_committed_vectors_are_what_python_generates(tmp_path):
    fresh = tmp_path / "personal-persona-vector.json"
    subprocess.run(
        [sys.executable, str(VECTOR_GENERATOR), str(fresh)],
        cwd=REPO_ROOT,
        check=True,
    )
    assert fresh.read_text(encoding="utf-8") == VECTOR_FILE.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_personal_persona_matches_python():
    subprocess.run(
        ["node", str(NODE_TEST), str(VECTOR_FILE)],
        cwd=REPO_ROOT,
        check=True,
    )
