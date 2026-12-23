"""After installing Docker for an ordinary user, both installers go on by
themselves inside the docker group instead of asking for a new window."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
SCRIPTS = [DEPLOY / "quickstart.sh", DEPLOY / "install-published.sh"]
ARGUMENTS = ["--lock", "/tmp/it's a lock.env", "--yes", "$HOME;`id`"]


def _installer(tmp_path: Path, script: Path) -> Path:
    """The real function in a script that says how it was started."""
    body = re.search(r"^rejoin_in_docker_group\(\) \{.*?^\}\n", script.read_text(), re.M | re.S).group(0)
    path = tmp_path / "my installer.sh"
    path.write_text(
        "set -euo pipefail\n" + body
        + 'echo "run group=${AUTONOMY_IN_DOCKER_GROUP:-no}"; printf "<%s>\\n" "$@"\n'
        + 'rejoin_in_docker_group "$@"\necho "by hand"\n')
    return path


def _run(tmp_path: Path, script: Path, sg_works: bool) -> list[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sg = bindir / "sg"
    sg.write_text('#!/bin/sh\n[ "$2" = -c ] || exit 9\n'
                  + ('[ "$3" = "docker ps" ] && exit 0\nexec /bin/sh -c "$3"\n' if sg_works else "exit 1\n"))
    sg.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    result = subprocess.run(["bash", str(_installer(tmp_path, script)), *ARGUMENTS],
                            capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_it_starts_again_once_with_the_same_arguments(script, tmp_path):
    given = [f"<{a}>" for a in ARGUMENTS]
    assert _run(tmp_path, script, True) == ["run group=no", *given, "run group=1", *given, "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_where_the_group_cannot_be_entered_the_person_is_told(script, tmp_path):
    assert _run(tmp_path, script, False) == ["run group=no", *[f"<{a}>" for a in ARGUMENTS], "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_group_is_tried_before_the_person_is_asked(script):
    text = script.read_text()
    assert text.index('rejoin_in_docker_group ${ARGS') < text.index("Open a new shell (docker group membership)")
