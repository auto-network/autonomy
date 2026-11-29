"""fc-build-golden (auto-2uxol.11) runs in the builder VM as soon as the
guest agent says hello, which can be before the VM's dockerd answers: the
build must wait for the daemon, not fail on it. The script runs here with
a fake docker on PATH and its paths moved into a temporary directory."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "guest" / "fc-build-golden"
COMMON = Path(__file__).resolve().parents[1] / "guest" / "fc-init-common"

# A docker whose daemon answers from the Nth `docker info` on (or never), and
# whose `build` reports the defect: it was called before the daemon answered.
FAKE_DOCKER = """#!/bin/sh
n=$(cat "$STATE/info" 2>/dev/null || echo 0)
case "$1" in
  info) n=$((n + 1)); echo $n > "$STATE/info"
        [ "$UP_AT" -gt 0 ] && [ $n -ge "$UP_AT" ] && { echo up >> "$STATE/log"; exit 0; }
        exit 1 ;;
  build) if grep -q up "$STATE/log" 2>/dev/null; then echo build-after-up >> "$STATE/log"
         else echo build-before-up >> "$STATE/log"; fi
         exit 7 ;;          # stop the script here: the rest needs a real VM
esac
exit 0
"""


def run(tmp_path, up_at):
    tmp_path.mkdir(parents=True)
    state = tmp_path / "state"; state.mkdir()
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "docker").write_text(FAKE_DOCKER); (bindir / "docker").chmod(0o755)
    build = tmp_path / "build"; build.mkdir()
    (build / "image").write_text("autonomy/autonomy-developer")
    (build / "recipe.Dockerfile").write_text("FROM autonomy-session-platform\n")
    # The init library with its 60 s bound cut to 6 s, so the never-answers
    # case does not cost a minute; the defect observed is the order, not the bound.
    common = tmp_path / "common.sh"
    common.write_text(COMMON.read_text().replace("[ $_i -gt 60 ]", "[ $_i -gt 6 ]"))
    script = (SCRIPT.read_text().replace("/build/", f"{build}/")
              .replace('"$(dirname "$(readlink -f "$0")")/fc-init-common"', str(common)))
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "STATE": str(state),
           "UP_AT": str(up_at)}
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    log = (state / "log").read_text().split() if (state / "log").exists() else []
    return r, log


def test_the_build_waits_for_the_vms_dockerd_and_fails_when_it_never_answers(tmp_path):
    # Positive: the daemon answers on the 4th poll; the build runs after it.
    r, log = run(tmp_path / "late", up_at=4)
    assert log == ["up", "build-after-up"], (log, r.stdout, r.stderr)
    # Negative: the daemon never answers; the build fails saying so and never builds.
    r, log = run(tmp_path / "never", up_at=0)
    assert r.returncode != 0 and log == [], (log, r.stdout)
    assert "dockerd" in r.stdout + r.stderr
