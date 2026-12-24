"""deploy/remove.sh deletes for good, so it may only take this installation's.

A stand-in daemon with real filter rules; the script itself runs.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REMOVE = Path(__file__).resolve().parents[1] / "remove.sh"
PROJECT = "com.docker.compose.project"

_DOCKER = r"""#!PYTHON
import json, os, sys
a = sys.argv[1:]; state = json.load(open(os.environ["T_STATE"]))
filters = [a[i + 1] for i, x in enumerate(a) if x == "--filter"]
def fits(o):
    by = {}
    for f in filters:
        kind, _, want = f.partition("=")
        by.setdefault(kind, []).append(
            o["labels"].get(want.partition("=")[0]) is not None and want.partition("=")[2] in ("", o["labels"][want.partition("=")[0]])
            if kind == "label" else want in o.get(kind + "s", []))
    return all(any(v) for v in by.values())  # one kind: OR; different kinds: AND
def out(kind): print("\n".join(o["name"] for o in state[kind] if fits(o)))
if a[0] == "info": sys.exit(0)
if a[0] == "ps" and "{{.Names}} {{.Image}}" in a: print("\n".join(o["name"] + " " + o.get("image", "x") for o in state["containers"]))
elif a[0] == "ps": out("containers")
elif a[:2] == ["volume", "ls"]: out("volumes")
elif a[:2] == ["network", "ls"]: out("networks")
elif a[1] == "inspect":
    if not any(o["name"] == a[-1] for o in state[a[0] + "s"]): print(); sys.exit(1)  # as the real one: an empty line
    print(a[-1])
elif a[:3] == ["images", "--filter", "dangling=true"]: print(os.environ.get("T_UNNAMED", ""), end="")
elif a[:2] == ["system", "df"]: print("Images=9GB\nBuild Cache=" + os.environ.get("T_CACHE", "0B"))
elif a[0] == "images":
    for o in state["images"]: print(*o["name"].rsplit(":", 1), "<none>")
else:
    kind = {"rm": "containers", "volume": "volumes", "network": "networks", "rmi": "images"}[a[0]]
    assert kind == "containers" or "-f" not in a, a
    if a[-1] == os.environ.get("T_IN_USE"): sys.exit("in use")
    state[kind] = [o for o in state[kind] if o["name"] != a[-1]]
    json.dump(state, open(os.environ["T_STATE"], "w"))
"""


def _o(name, labels=None, **more):
    return {"name": name, "labels": labels or {}, **more}


OURS, SECOND = {PROJECT: "autonomy"}, {PROJECT: "autonomy-trial"}
MINE = {
    "containers": [_o("autonomy-dashboard-1", OURS, volumes=["autonomy-data"]), _o("autonomy-dolt-1", OURS, volumes=["autonomy_dolt-data"]),
                   _o("auto-1223-1", volumes=["autonomy-data", "auto-1223-1-dind"]), _o("lease-7", networks=["autonomy_leases"]),
                   _o("autonomy-signin-0a1b2c3d4e5f", image="autonomy-session:latest")],   # SEEN on Windows: it held the image
    "volumes": [_o("autonomy-code"), _o("autonomy-data", OURS), _o("autonomy_dolt-data", OURS), _o("auto-1223-1-dind", {"autonomy.session": "auto-1223-1"})],
    "networks": [_o("autonomy_default", OURS), _o("autonomy_leases")],
    "images": [_o("autonomy-node:local"), _o("autonomy-session:latest"), _o("ghcr.io/auto-network/autonomy-node:1")],
}
OTHERS = {
    "containers": [_o("autonomy-signin-0a1b2c3d", image="somebody/tool"), _o("autonomy-signin-page", image="autonomy-session:latest"),
                   _o("autonomy-music", volumes=["autonomy-music"]), _o("autonomy-trial-dashboard-1", SECOND, volumes=["autonomy-trial_data"])],
    "volumes": [_o("autonomy-music"), _o("autonomy-trial_data", SECOND)],
    "networks": [_o("autonomy-music"), _o("autonomy-trial_default", SECOND), _o("bridge")],
    "images": [_o("autonomy-music:1"), _o("autonomy-session-shop:1"), _o("myorg/workspace:latest"), _o("ghcr.io/somebody/autonomy-node:1")],
}
BOTH = {kind: MINE[kind] + OTHERS[kind] for kind in MINE}


def _run(tmp_path, state, *args, answer="", in_use=""):
    (tmp_path / "bin").mkdir(exist_ok=True)
    docker = tmp_path / "bin" / "docker"
    docker.write_text(_DOCKER.replace("PYTHON", sys.executable))
    docker.chmod(0o755)
    file = tmp_path / "state.json"
    file.write_text(json.dumps(state))
    result = subprocess.run(["bash", str(REMOVE), *args], input=answer, capture_output=True, text=True, timeout=60,
                            env=dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", T_STATE=str(file), T_IN_USE=in_use))
    return result, json.loads(file.read_text())


def test_it_takes_all_of_this_installation_and_nothing_else(tmp_path):
    result, left = _run(tmp_path, BOTH, answer="remove\n")
    assert result.returncode == 0, result.stderr
    assert left == OTHERS


def test_what_it_shows_is_what_it_deletes(tmp_path):
    result, left = _run(tmp_path, BOTH, "--list")
    assert left == BOTH
    shown = {line.strip() for line in result.stdout.splitlines() if line.startswith("  ")}
    assert shown == {o["name"] for objects in MINE.values() for o in objects}  # and no empty line


@pytest.mark.parametrize("answer", ["", "\n", "y\n", "yes\n", "Remove\n"])
def test_only_the_word_itself_deletes(tmp_path, answer):
    result, left = _run(tmp_path, BOTH, answer=answer)
    assert result.returncode == 1 and "Nothing was deleted." in result.stdout
    assert left == BOTH


def test_what_something_else_uses_stays_and_is_named(tmp_path):
    result, left = _run(tmp_path, BOTH, answer="remove\n", in_use="autonomy-data")
    assert [o["name"] for o in left["volumes"]] == ["autonomy-data"] + [o["name"] for o in OTHERS["volumes"]]
    assert result.returncode == 1 and "Not everything could be removed" in result.stdout and "Done." not in result.stdout
    assert "stays: autonomy-data" in result.stdout and "run this again" in result.stdout
    assert left["images"] == OTHERS["images"]


def test_without_autonomy_it_says_so(tmp_path):
    result, left = _run(tmp_path, OTHERS)
    assert result.returncode == 0 and "Nothing of Autonomy's" in result.stdout and left == OTHERS


@pytest.mark.parametrize("unnamed, cache, says, lines", [
    ("1.2GB\n800MB\n", "3.7GB", "Docker still holds up to 6 GB from building.", ["docker image prune", "docker builder prune"]),
    ("5.3GB\n", "0B", "Docker still holds up to 5 GB from building.", ["docker image prune"]),
    ("", "12MB", "Docker still holds something from building.", ["docker builder prune"]),
    ("", "0B", None, []),
])
def test_what_builds_left_without_a_name_is_told_and_not_deleted(tmp_path, monkeypatch, unnamed, cache, says, lines):
    """SEEN on Windows: 'Done.', and 10 GB stayed. Another project's can be among it."""
    monkeypatch.setenv("T_UNNAMED", unnamed)
    monkeypatch.setenv("T_CACHE", cache)
    result, left = _run(tmp_path, BOTH, answer="remove\n")        # the stand-in knows no prune: one would fail
    assert result.returncode == 0 and "Done." in result.stdout and left == OTHERS, result.stderr
    assert (says in result.stdout) if says else ("from building" not in result.stdout)
    assert [line.strip() for line in result.stdout.splitlines() if line.endswith(" prune")] == lines


def test_the_exact_names_are_those_the_code_gives():
    """A new volume or image in the code belongs into the script too."""
    import re
    root, script = REMOVE.parents[1], REMOVE.read_text()
    listed = {name: set(re.search(rf'^{name}="([^"]+)"', script, re.M)[1].split()) for name in ("VOLUMES", "IMAGES")}
    compose = (root / "docker-compose.yml").read_text()
    volumes = compose[compose.index("\nvolumes:"):]
    assert set(re.findall(r"^    name: (autonomy-[\w-]+)$", volumes, re.M)) == listed["VOLUMES"]
    images = set(re.findall(r":-(autonomy-[\w-]+):local\}", compose)) | set(
        re.findall(r"-t (autonomy-[\w-]+) context/", (root / "agents" / "build.sh").read_text()))
    assert images and images <= listed["IMAGES"]
    signin = (root / "tools" / "dashboard" / "harness_signin.py").read_text()
    assert set(re.findall(r'"autonomy-signin-\{([^}]*)\}"', signin)) == {"secrets.token_hex(4)", "secrets.token_hex(6)"}
    assert re.search(r'^IMAGE = "autonomy-session"$', signin, re.M) and "autonomy-signin-[0-9a-f]{8,12}" in script


# ── the entry among Windows' start-up programs ────────────────────────────

ENTRY = "conhost.exe --headless wsl.exe -d Ubuntu --exec sleep infinity"
NOTHING = {kind: [] for kind in MINE}


def _windows(tmp_path, monkeypatch, entry, removing=None):
    """Under WSL, with a PowerShell that keeps the one entry in a file. `removing`
    is what it does, in bash, when it is told to delete; by default it does."""
    (tmp_path / "bin").mkdir()
    value = tmp_path / "entry"
    value.write_text(entry)
    shell = tmp_path / "bin" / "powershell.exe"
    shell.write_text('#!/bin/bash\ncat >/dev/null\ncase "${!#}" in\n'
                     f"  '(Get-ItemProperty'*) printf '%s\\r\\n' \"$(cat '{value}')\" ;;\n"
                     f"  Remove-ItemProperty*) {removing or f": > '{value}'; printf 'gone\\r\\n'"} ;;\nesac\n")
    shell.chmod(0o755)
    kernel = tmp_path / "osrelease"
    kernel.write_text("6.18.33.2-microsoft-standard-WSL2\n")
    monkeypatch.setenv("WSL_OSRELEASE_FILE", str(kernel))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    return value


def test_the_windows_entry_is_shown_and_goes_too(tmp_path, monkeypatch):
    value = _windows(tmp_path, monkeypatch, ENTRY)
    listed, _ = _run(tmp_path, BOTH, "--list")
    assert "programs Windows starts when you sign in:\n  Autonomy\n" in listed.stdout and value.read_text() == ENTRY
    result, left = _run(tmp_path, BOTH, answer="remove\n")
    assert result.returncode == 0 and value.read_text() == "" and left == OTHERS


def test_the_windows_entry_goes_when_docker_holds_nothing_any_more(tmp_path, monkeypatch):
    value = _windows(tmp_path, monkeypatch, ENTRY)
    result, _ = _run(tmp_path, NOTHING, answer="remove\n")
    assert result.returncode == 0 and value.read_text() == ""


@pytest.mark.parametrize("entry", ["", r"C:\Tools\autonomy.exe", ENTRY.replace("Ubuntu", "Debian")])
def test_an_entry_that_is_not_the_installers_for_this_linux_stays(tmp_path, monkeypatch, entry):
    value = _windows(tmp_path, monkeypatch, entry)
    result, _ = _run(tmp_path, BOTH, answer="remove\n")
    assert result.returncode == 0 and "Windows starts" not in result.stdout and value.read_text() == entry


@pytest.mark.parametrize("removing", ["true", "exit 1", "echo Access is denied"], ids=["silent", "fails", "refuses"])
def test_an_entry_windows_does_not_call_gone_is_named(tmp_path, monkeypatch, removing):
    _windows(tmp_path, monkeypatch, ENTRY, removing=removing)
    result, _ = _run(tmp_path, BOTH, answer="remove\n")
    assert result.returncode == 1 and "stays: Autonomy" in result.stdout


def test_the_entry_is_the_one_the_installers_write():
    line = 'conhost.exe --headless wsl.exe -d $distro --exec sleep infinity"'
    for script in ("remove.sh", "quickstart.sh", "install-published.sh"):
        assert line in (REMOVE.parent / script).read_text(), script
