"""--help prints the text at the top of each script: all of it, and no code."""

import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["quickstart.sh", "install-published.sh", "remove.sh"])
def test_help_is_the_whole_text_at_the_top(name):
    lines = (DEPLOY / name).read_text(encoding="utf-8").splitlines()[1:]
    text = lines[:next(i for i, line in enumerate(lines) if not line.startswith("#"))]
    said = subprocess.run(["bash", str(DEPLOY / name), "--help"], capture_output=True, text=True, timeout=30)
    assert said.returncode == 0 and said.stdout.splitlines() == text
