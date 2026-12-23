"""Two halves of a release, one per processor, become one lock, or nothing does."""

import os
import subprocess
from pathlib import Path

import pytest

JOIN = Path(__file__).resolve().parents[2] / "deploy" / "join-images.sh"
COMMIT = "c" * 40
JOINT = "f" * 64
DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >>"$T_LOG"
last="${*: -1}"
case "$1 ${2:-}" in
  "image inspect") [[ "$last" == *@sha256:a* ]] && echo linux/amd64 || echo "${T_SECOND:-linux/arm64}" ;;
  "create --platform") echo "box-$3" ;;
  "cp -q") [[ "$3" == box-linux/amd64:* ]] && c="$T_COMMIT" || c="${T_OTHER_COMMIT:-$T_COMMIT}"
           printf 'commit=%s\n' "$c" >"$4" ;;
  "buildx imagetools") if [[ "$3" == inspect && "$4" != --format ]]; then [[ "$last" == "${T_EXISTS:-}" ]]; exit; fi
        if [[ "$3" == inspect ]]; then
        [[ "$*" == *Manifest.Digest* ]] && echo "sha256:$T_JOINT" \
          || printf 'linux/amd64\n%s\nunknown/unknown\n\n' "${T_HAS:-linux/arm64}"; fi ;;
esac
"""


def _half(path: Path, arch: str, fill: str, **changed) -> Path:
    lines = {"AUTONOMY_IMAGE_LOCK_VERSION": "1", "AUTONOMY_RELEASE_TAG": f"v1-{arch}",
             "AUTONOMY_PLATFORMS": f"linux/{arch}", "AUTONOMY_PYTHON": "3.14t",
             "AUTONOMY_NODE_IMAGE": f"reg/x/autonomy-node@sha256:{fill * 64}",
             "AUTONOMY_SERVICE_GATEWAY_IMAGE": f"reg/x/autonomy-service-gateway@sha256:{fill * 64}", **changed}
    path.write_text("".join(f"{k}={v}\n" for k, v in lines.items() if v is not None))
    return path


def _join(tmp_path, second=None, **env):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text(DOCKER)
    (fake / "docker").chmod(0o755)
    lock = tmp_path / "image-lock.env"
    halves = [_half(tmp_path / "a", "amd64", "a"), _half(tmp_path / "b", "arm64", "b", **(second or {}))]
    done = subprocess.run(["bash", str(JOIN), "v1", *map(str, halves)], capture_output=True, text=True, env={
        **os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "T_LOG": str(tmp_path / "log"), "T_COMMIT": COMMIT,
        "T_JOINT": JOINT, "AUTONOMY_IMAGE_LOCK": str(lock), **env})
    return done, lock, (tmp_path / "log").read_text() if (tmp_path / "log").exists() else ""


def test_two_halves_of_one_commit_become_one_lock(tmp_path):
    done, lock, calls = _join(tmp_path)
    assert done.returncode == 0, done.stderr
    assert lock.read_text().splitlines() == [
        "AUTONOMY_IMAGE_LOCK_VERSION=1", "AUTONOMY_RELEASE_TAG=v1", "AUTONOMY_PLATFORMS=linux/amd64 linux/arm64",
        "AUTONOMY_PYTHON=3.14t", f"AUTONOMY_NODE_IMAGE=reg/x/autonomy-node@sha256:{JOINT}",
        f"AUTONOMY_SERVICE_GATEWAY_IMAGE=reg/x/autonomy-service-gateway@sha256:{JOINT}"]
    # What was checked is what is joined: by digest, never by tag. Nothing is run or signed.
    for image in ("autonomy-node", "autonomy-service-gateway"):
        assert f"create --tag reg/x/{image}:v1 reg/x/{image}@sha256:{'a' * 64} reg/x/{image}@sha256:{'b' * 64}" in calls
    assert "docker run" not in calls and "docker start" not in calls


@pytest.mark.parametrize("second,env,why", [
    ({}, {"T_OTHER_COMMIT": "d" * 40}, "different commits"),
    ({"AUTONOMY_PLATFORMS": "linux/amd64"}, {}, "both halves are for linux/amd64"),
    ({"AUTONOMY_PLATFORMS": "linux/amd64 linux/arm64"}, {}, "not the half of one processor"),
    ({"AUTONOMY_PYTHON": None}, {}, "different Pythons"),
    ({"AUTONOMY_SERVICE_GATEWAY_IMAGE": None}, {}, "different images"),
    ({"AUTONOMY_NODE_IMAGE": "reg/x/autonomy-node:latest"}, {}, "is not a digest"),
    ({"AUTONOMY_NODE_IMAGE": f"reg/y/autonomy-node@sha256:{'b' * 64}"}, {}, "lies in two places"),
    ({}, {"T_SECOND": "linux/amd64"}, "is not for linux/arm64"),
    ({}, {"T_HAS": "linux/riscv64"}, "holds linux/amd64 linux/riscv64"),
    ({}, {"T_EXISTS": "reg/x/autonomy-service-gateway:v1"}, "exists already"),
])
def test_what_does_not_belong_together_leaves_no_lock(tmp_path, second, env, why):
    done, lock, _ = _join(tmp_path, second, **env)
    assert done.returncode != 0 and why in done.stderr, done.stderr
    assert not lock.exists()


def test_nothing_is_joined_when_the_tag_of_one_image_exists(tmp_path):
    _, _, calls = _join(tmp_path, T_EXISTS="reg/x/autonomy-service-gateway:v1")
    assert "imagetools create" not in calls
