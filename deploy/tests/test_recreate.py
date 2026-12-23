"""deploy/recreate.sh leaves the terminals' service alone while a session is at
work: when its container goes, every session goes with it (seen on an update,
2026-12-23). The script runs; the daemon is a stand-in."""

import os
import subprocess
from pathlib import Path

import pytest

RECREATE = Path(__file__).resolve().parents[1] / "recreate.sh"
UP = "docker compose up -d --no-build"

_DOCKER = """#!/bin/sh
case "$*" in
    "compose ps -q tmux") [ "$T_TERMINALS" = none ] || echo 7e57ab1e ;;
    "exec -u 1000:1000 7e57ab1e tmux list-sessions"*)
        [ "$T_TERMINALS" != broken ] || exit 1
        printf '%b' "$T_TERMINALS" ;;
    "compose config --services") [ -z "$T_CONFIG" ] || exit 1; printf 'tmux\\ndashboard\\ndispatcher\\n' ;;
    *) echo "docker $*" >>"$T_LOG" ;;
esac
"""


def _run(tmp_path, terminals, *args, config="", fails=False):
    (tmp_path / "bin").mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text(_DOCKER)
    docker.chmod(0o755)
    volume = tmp_path / "app"
    (volume / "deploy").mkdir(parents=True)
    (volume / ".env").write_text("")
    script = volume / "deploy" / "recreate.sh"
    script.write_text(RECREATE.read_text())
    log = tmp_path / "log"
    result = subprocess.run(["sh", str(script), *args], capture_output=True, text=True, timeout=30,
                            env=dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", T_LOG=str(log), T_TERMINALS=terminals, T_CONFIG=config))
    assert (result.returncode != 0) == fails, result.stderr
    return log.read_text().splitlines() if log.exists() else [], result.stdout


@pytest.mark.parametrize("terminals", ["none", ""])
def test_with_nobody_at_work_everything_is_recreated(tmp_path, terminals):
    calls, said = _run(tmp_path, terminals, "--quiet-pull")
    assert calls == [f"{UP} --quiet-pull"] and said == ""


@pytest.mark.parametrize("terminals,number", [("auto-1", "1"), ("auto-1\\nhost-2\\n", "2"), ("broken", "an unknown number of")])
def test_at_work_every_other_service_is_recreated_by_name(tmp_path, terminals, number):
    calls, said = _run(tmp_path, terminals, "--quiet-pull")
    assert calls == [f"{UP} --no-deps --quiet-pull dashboard dispatcher"]
    assert f"The terminals stay as they are: {number} session(s) at work." in said


def test_without_a_list_of_services_nothing_is_recreated(tmp_path):
    """`up` without a name would renew every service, the terminals too."""
    calls, _said = _run(tmp_path, "auto-1", config="broken", fails=True)
    assert calls == []


def test_with_a_service_named_it_does_just_that(tmp_path):
    calls, _said = _run(tmp_path, "auto-1", "tmux")
    assert calls == [f"{UP} tmux"]


def test_the_terminals_service_is_the_one_in_the_compose_file():
    """Its name, its project and its user, which the script and the installer name."""
    root = RECREATE.parents[1]
    compose = (root / "docker-compose.yml").read_text()
    assert "\nname: autonomy\n" in compose and '\n    command: ["tmux", "-D"]\n' in compose[compose.index("\n  tmux:\n"):]
    assert "/tmux-1000/default" in compose


def test_an_update_renews_every_service_but_the_terminals_at_work(tmp_path):
    """The updater's own command: options only, for a service's name would make
    the script do just that one without asking whether a session is at work."""
    from tools.dashboard import software_update, software_update_apply

    shell, script, *options = software_update_apply.COMMANDS[software_update.RECREATE]
    assert (shell, script) == ("sh", "deploy/recreate.sh")
    assert options and all(option.startswith("-") for option in options)
    calls, _said = _run(tmp_path, "auto-1", *options)
    assert calls == [f"{UP} --no-deps --force-recreate dashboard dispatcher"]
