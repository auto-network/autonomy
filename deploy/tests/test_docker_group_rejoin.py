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
SECRET = "an invitation's \"words\""
ARGUMENTS = ["--org-invite", SECRET, "--lock", "/tmp/it's a lock.env", "--yes", "$HOME;`id`"]
GIVEN = [f"invite={SECRET}", *[f"<{a}>" for a in ARGUMENTS]]
SAID = "Going on as a member of the docker group (your password may be asked for)."


def _installer(tmp_path: Path, script: Path) -> Path:
    """The real function in a script that says how it was started."""
    body = re.search(r"^rejoin_in_docker_group\(\) \{.*?^\}\n", script.read_text(), re.M | re.S).group(0)
    path = tmp_path / "my installer.sh"
    path.write_text(
        "set -euo pipefail\n" + body
        + 'echo "run group=${AUTONOMY_IN_DOCKER_GROUP:-no}"; echo "invite=$AUTONOMY_FLEET_INVITE"; printf "<%s>\\n" "$@"\n'
        + 'rejoin_in_docker_group "$@"\necho "by hand"\n')
    return path


def _run(tmp_path: Path, script: Path, sudo_works: bool, groups: str = "person docker",
         window: str = "person") -> list[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "sudo.log"
    sudo = bindir / "sudo"
    # Like the real one: another environment, and its arguments in a log.
    sudo.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n[ "$1 $2" = "-u person" ] || exit 9\nshift 2\n'
                    + ('[ "$1" = docker ] && exit 0\nexec env -i PATH="$PATH" "$@"\n' if sudo_works else "exit 1\n"))
    sudo.chmod(0o755)
    who = bindir / "id"
    who.write_text(f'#!/bin/sh\ncase "$*" in -un) echo person ;; -nG) echo "{window}" ;; *) echo "{groups}" ;; esac\n')
    who.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "HOME": str(tmp_path),
           "TMPDIR": str(tmp_path), "AUTONOMY_FLEET_INVITE": SECRET}
    result = subprocess.run(["bash", str(_installer(tmp_path, script)), *ARGUMENTS],
                            capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.glob("tmp.*")), "the settings file stays behind"
    assert not log.exists() or not re.search("invit|words", log.read_text())
    return result.stdout.splitlines()


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_it_starts_again_once_with_the_same_arguments(script, tmp_path):
    assert _run(tmp_path, script, True) == ["run group=no", *GIVEN, SAID, "run group=1", *GIVEN, "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_where_the_group_cannot_be_entered_the_person_is_told(script, tmp_path):
    assert _run(tmp_path, script, False) == ["run group=no", *GIVEN, SAID, "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_somebody_outside_the_group_is_not_asked_for_a_password(script, tmp_path):
    out = _run(tmp_path, script, True, groups="person docker-users")
    assert out == ["run group=no", *GIVEN, "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_a_window_that_has_the_group_is_not_asked_when_docker_is_down(script, tmp_path):
    out = _run(tmp_path, script, True, window="person docker")
    assert out == ["run group=no", *GIVEN, "by hand"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_a_window_from_before_goes_on_too(script):
    text = script.read_text()
    again = text.index("docker ps >/dev/null 2>&1 || rejoin_in_docker_group")
    assert again < text.index('require_docker_api "$DOCKER_API_FLOOR" ||')
    assert "docker is installed but" not in text[:again]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_group_is_tried_before_the_person_is_asked(script):
    text = script.read_text()
    assert text.index('rejoin_in_docker_group ${ARGS') < text.index("Open a new shell (docker group membership)")


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_old_window_is_told_that_docker_needs_a_new_one(script):
    lines = script.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('if [[ -n "${AUTONOMY_IN_DOCKER_GROUP:-}"'))
    block = "\n".join(lines[start:start + 3])
    for value, said in (("1", True), ("", False)):
        out = subprocess.run(["bash", "-euc", block], capture_output=True, text=True, timeout=30,
                             env={"PATH": os.environ["PATH"], "AUTONOMY_IN_DOCKER_GROUP": value})
        assert out.returncode == 0 and ("new terminal window" in out.stdout) is said
