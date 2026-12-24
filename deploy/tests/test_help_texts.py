"""--help prints the text at the top of each script: all of it, and no code."""

import re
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


@pytest.mark.parametrize("name", ["quickstart.sh", "install-published.sh", "remove.sh", "recreate.sh"])
def test_a_list_that_can_be_empty_is_never_unbound(name):
    """macOS has bash 3.2. There "${X[@]}" of an empty list ends a script under `set -u`:
    `quickstart.sh --bare`, the README's own command, stopped at it (SEEN in 3.2.57)."""
    text = (DEPLOY / name).read_text(encoding="utf-8")
    for empty in set(re.findall(r"\b(\w+)=\(\)", text)) | {"ARGS"} & set(re.findall(r"^(\w+)=\(", text, re.M)):
        plain = text.replace(f'${{{empty}[@]+"${{{empty}[@]}}"}}', "")
        assert f"{empty}[@]" not in plain, empty
