"""Under WSL the installers offer an entry among Windows' start-up programs that
keeps the Linux, and the node in it, running without an open window."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
SCRIPTS = [DEPLOY / "quickstart.sh", DEPLOY / "install-published.sh"]
ENTRY = "conhost.exe --headless wsl.exe -d Ubuntu --exec sleep infinity"
each_script = pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)


def _run(script: Path, tmp_path: Path, *, answer: str = "", yes: int = 0, have: str = "",
         refuses: bool = False, distro: str = "Ubuntu",
         system: str = "ubuntu", holds: bool = True, hangs: bool = False) -> tuple[str, list[str]]:
    text = script.read_text()
    parts = [re.search(rf"^{name}\(\) \{{(?:[^\n]*\}}$|.*?^\}}$)", text, re.M | re.S).group(0)
             for name in ("is_wsl", "wsl_powershell", "run_windows", "ask_windows", "confirm", "windows_keep_running")]
    parts.append(re.search(r"^WINDOWS_RUN_KEY=.*$", text, re.M).group(0))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    log.touch()
    shell = bindir / "powershell.exe"
    shell.write_text(
        "#!/usr/bin/env bash\ncat >/dev/null\nprintf '%s\\n' \"${!#}\" >> \"" + str(log) + "\"\n"
        "case \"${!#}\" in\n"
        f"  '(Get-ItemProperty'*) printf '%s\\r\\n' '{have}' ;;\n"
        f"  *Set-ItemProperty*) exit {int(refuses)} ;;\n"
        f"  Start-Process*) {'exec sleep 300' if hangs else ':'} ;;\nesac\n")
    shell.chmod(0o755)
    pgrep = bindir / "pgrep"  # is this Linux held open already?
    pgrep.write_text(f"#!/bin/sh\nexit {int(not holds)}\n")
    pgrep.chmod(0o755)
    release = tmp_path / "os-release"
    release.write_text(f"NAME=x\nID={system}\n")
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "WSL_DISTRO_NAME": distro, "OS_RELEASE_FILE": str(release),
           "WINDOWS_LIMIT": "2"}
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", "\n".join([f"YES={yes}", *parts, "windows_keep_running", "echo went on"])],
        input=answer, capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("went on\n")
    return result.stdout + result.stderr, log.read_text().splitlines()


@each_script
def test_after_a_yes_the_entry_is_written_and_started(script, tmp_path):
    said, calls = _run(script, tmp_path, answer="y\n")
    assert "An entry named Autonomy" in said and "keeps running when you close this window" in said
    assert "Windows Settings, Apps, Startup" in said
    written = [c for c in calls if "Set-ItemProperty" in c]
    assert len(written) == 1 and f"Autonomy '{ENTRY}'" in written[0]
    assert "Start-Process" in calls[-1]


@each_script
def test_without_a_yes_windows_is_not_changed(script, tmp_path):
    said, calls = _run(script, tmp_path, answer="\n")
    assert "Not added" in said
    assert not [c for c in calls if "Set-ItemProperty" in c or "Start-Process" in c]


@each_script
def test_a_second_install_neither_asks_nor_writes_again(script, tmp_path):
    said, calls = _run(script, tmp_path, have=ENTRY)
    assert "Add it?" not in said
    assert not [c for c in calls if "Set-ItemProperty" in c]


@each_script
def test_a_second_install_starts_it_only_when_nothing_holds_the_linux(script, tmp_path):
    _said, calls = _run(script, tmp_path, have=ENTRY)
    assert not [c for c in calls if "Start-Process" in c]
    (tmp_path / "again").mkdir()
    _said, calls = _run(script, tmp_path / "again", have=ENTRY, holds=False)
    assert len([c for c in calls if "Start-Process" in c]) == 1


@each_script
def test_a_windows_that_never_answers_does_not_freeze_the_last_step(script, tmp_path):
    said, _calls = _run(script, tmp_path, answer="y\n", hangs=True)
    assert "keeps running when you close this window" in said


@each_script
def test_a_refusal_by_windows_is_said_and_does_not_stop_the_install(script, tmp_path):
    said, _calls = _run(script, tmp_path, yes=1, refuses=True)
    assert "WARNING: Windows did not take the entry" in said
    assert "keeps running" not in said


@each_script
def test_a_name_that_would_need_quoting_is_not_passed_to_windows(script, tmp_path):
    said, calls = _run(script, tmp_path, yes=1, distro="My 'Linux'")
    assert "Windows stops Ubuntu" in said and calls == []


@each_script
def test_another_linux_is_not_called_ubuntu(script, tmp_path):
    said, _calls = _run(script, tmp_path, answer="\n", distro="Debian", system="debian")
    assert "Windows stops this Linux" in said and "Ubuntu" not in said
