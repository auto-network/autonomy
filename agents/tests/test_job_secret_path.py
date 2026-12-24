"""A job's or a bead's secret, all the way: the dispatcher's process starts it, asks the
dashboard's process over HTTP, and that one opens its vault and writes the
file into the container (auto-atkxk, auto-sp5wy). Only ``docker`` and ``bd``
are replaced, and which clone holds the commits. On 2026-12-23 the first real scan found no file,
because every test before this one had replaced the launch."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.disclosure.scan_key import scan_key

REPO = Path(__file__).resolve().parents[2]
WORD = "quill" + "feather"         # never whole in this file: a launch copies the repository
TERMS = f"{WORD}-one\n{WORD}-two\n"
FILE, PLACE = "vault.disclosure.denylist", "/home/agent/disclosure.denylist"
CONTAINER = "c" * 64

DOCKER = r'''#!/bin/bash
printf '%s\0' "$@" >> "$WORLD/docker.log"; printf '\n' >> "$WORLD/docker.log"
case "$*" in
  *nsenter*) printf '%s' "${@: -1}" > "$WORLD/script"; cat > "$WORLD/stdin" ;;
  "run -d"*) while [ "$1" != --name ]; do shift; done; echo "$2" > "$WORLD/name"; echo "$CONTAINER" ;;
  *.Name}}*) echo "$CONTAINER /$(cat "$WORLD/name")" ;;
  *State.Running*) echo true ;;
  *State.Pid*) echo 4242 ;;
  *Config.Image*) echo autonomy-agent ;;
  *.Mounts*) echo "[$(for d in "$WORLD" "$REPO"; do printf "%s{\"Type\":\"bind\",\"Source\":\"$d\",\"Destination\":\"$d\"}" "$c"; c=,; done)]" ;;
  *Config.Entrypoint*) echo '["/entrypoint.sh"]' ;;
  *) echo '[]' ;;
esac
'''


BD = r'''#!/bin/bash
printf '%s\n' "$*" >> "$WORLD/bd.log"
case "$*" in
  "config get issue_prefix"*) case "$BEADS_DIR" in */orgs/widgets) echo wid ;; *) echo auto ;; esac ;;
  "show wid-1 --json"*) echo '[{"id":"wid-1","title":"a task","status":"open","labels":["shop","readiness:approved"]}]' ;;
  *) exit 1 ;;
esac
'''


@pytest.fixture
def world(tmp_path):
    (tmp_path / "bin").mkdir()
    for name, text in (("docker", DOCKER), ("bd", BD)):
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)
    clone = tmp_path / "clone"
    for args in (["init", "-q", str(clone)], ["-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                                              "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "one"]):
        subprocess.run(["git", *args], check=True)
    sha = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True,
                         check=True).stdout.strip()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # Nothing else of this process's environment: it names the stores that all tests share.
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "PYTHONPATH": str(REPO), "WORLD": str(tmp_path), "REPO": str(REPO),
            "CONTAINER": CONTAINER, "CLONE": str(clone), "HOME": str(tmp_path),
            "COMMITS": json.dumps([{"sha": sha, "key": scan_key(clone, sha)}]),
            "AUTONOMY_DATA_ROOT": str(tmp_path / "data"), "AUTONOMY_ORGS_DIR": str(tmp_path / "data" / "orgs"),
            "AUTONOMY_DISPATCH_TOKEN_FILE": str(tmp_path / "token")}
    (tmp_path / "data" / "orgs").mkdir(parents=True)
    tracker = tmp_path / "data" / ".beads" / "orgs" / "widgets"
    tracker.mkdir(parents=True)
    (tracker / "metadata.json").write_text('{"dolt_database": "widgets", "backend": "dolt"}')
    script, processes = str(Path(__file__).with_name("job_secret_world.py")), []

    def dashboard(terms: str) -> None:
        log = open(tmp_path / "dashboard.log", "w")
        processes.append(subprocess.Popen([sys.executable, script, "dashboard", str(port), terms], env=env, cwd=REPO,
                                          stdout=log, stderr=log))
        for _ in range(600):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    return
            assert processes[0].poll() is None, (tmp_path / "dashboard.log").read_text()[-3000:]
            time.sleep(0.1)
        pytest.fail("the dashboard did not start")

    def dispatch(what: str = "dispatcher") -> str:
        done = subprocess.run([sys.executable, script, what], cwd=REPO, capture_output=True, text=True, timeout=90,
                              env={**env, "GRAPH_API": f"http://127.0.0.1:{port}"})
        (tmp_path / "dispatcher.log").write_text(done.stdout + done.stderr)
        return done.stdout + done.stderr

    yield tmp_path, dashboard, dispatch
    for process in processes:
        process.terminate()
        process.wait(10)


def _written(world: Path) -> dict[str, str]:
    """What the delivery's script writes from its input: path to content."""
    data, out = (world / "stdin").read_bytes(), {}
    for size, path in re.findall(r'head -c (\d+) > "([^"]+)\.tmp"', (world / "script").read_text()):
        out[path], data = data[:int(size)].decode(), data[int(size):]
    return out


def test_the_file_reaches_the_container_and_its_words_nothing_else(world):
    root, dashboard, dispatch = world
    dashboard(TERMS)
    said = dispatch()
    assert f"LAUNCHED {CONTAINER}" in said, said[-3000:] + (root / "dashboard.log").read_text()[-3000:]
    assert _written(root)[f"/run/secrets/{FILE}"] == TERMS
    started = next(line for line in (root / "docker.log").read_text().split("\n") if line.startswith("run\0-d"))
    assert f"{FILE}:{PLACE}" in started             # it waits for the file and links it where the job reads it
    # In nothing docker was told, no log, no error, no run record, no prompt: not in any other file.
    assert {"auth.db", "dispatch.db", "http.log", ".prompt.md"} <= {file.name for file in root.rglob("*")}
    for file in root.rglob("*"):
        if file.is_file() and file != root / "stdin":
            assert WORD.encode() not in file.read_bytes(), file


def test_a_job_whose_organization_has_no_such_secret_does_not_run(world):
    root, dashboard, dispatch = world
    dashboard("")
    said = dispatch()
    assert "LAUNCHED None" in said and "widgets:disclosure.denylist could not be opened" in said
    assert "rm\0-f\0" in (root / "docker.log").read_text()      # and its container is removed


def test_a_beads_container_gets_what_its_workspace_names(world):
    root, dashboard, dispatch = world
    dashboard(TERMS)
    said = dispatch("bead")
    assert "EXIT 0" in said, said[-3000:] + (root / "dashboard.log").read_text()[-3000:]
    written = _written(root)
    assert written[f"/run/secrets/{FILE}"] == written["/run/secrets/env.TOKEN"] == TERMS
    started = next(line for line in (root / "docker.log").read_text().split("\n") if line.startswith("run\0-d"))
    assert f"{FILE}:/home/agent/license" in started and "env.TOKEN" in started and "\0MODE=fast\0" in started
    for file in root.rglob("*"):
        if file.is_file() and file != root / "stdin":
            assert WORD.encode() not in file.read_bytes(), file


def test_a_bead_whose_secret_is_not_there_is_not_started_and_blocked_once(world):
    root, dashboard, dispatch = world
    dashboard("")
    said = dispatch("bead")
    assert "NOT STARTED (0, 0)" in said and "widgets:disclosure.denylist" in said, said[-3000:]
    assert "run\0-d" not in ((root / "docker.log").read_text() if (root / "docker.log").exists() else "")
    assert "set-state wid-1 readiness=blocked" in (root / "bd.log").read_text()
